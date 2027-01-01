"""Priority work for newly completed events. No network or writes on read paths."""
from contextlib import closing
from datetime import date, timedelta
import re


def final(row):
    """Require explicit completion for current results including yesterday's late games."""
    if not isinstance(row, dict):
        return False
    state = row.get('state') if isinstance(row.get('state'), dict) else {}
    status = row.get('status')
    parts = [state.get(k) for k in ('status', 'report', 'description')]
    if isinstance(status, dict):
        parts.extend(status.get(k) for k in ('status', 'description', 'state'))
    else:
        parts.append(status)
    if str(state.get('status') or '').lower() == 'in':
        return False
    text = ' '.join(str(x or '') for x in parts).lower()
    if re.search(r'cancel|postpon|suspend|abandon|scheduled|pregame|in progress|\b(?:pre|live|delayed|halftime)\b', text):
        return False
    return (row.get('completed') is True or state.get('completed') is True or
            bool(re.search(r'\b(?:final|finished|complete|completed|post|game over)\b', text)))


def recent_days(today):
    return today, (date.fromisoformat(today) - timedelta(days=1)).isoformat()


def candidates(repo, today, now, leagues):
    """Read two indexed dates before applying any archive limit or league affinity.

    The old queue sorts all never-searched games (including future schedules)
    before limiting results and checking completion. Fresh finals can be crowded
    out indefinitely. Only consider explicit finals with no verified recap.
    """
    dates = recent_days(today)
    from sbb.history_repository import _VIDEO_TIER
    with closing(repo._tier_scan()) as conn:
        rows = conn.execute(f"""
            SELECT e.canonical_event_key, e.event_date, e.league, e.event_id, e.event_json,
                   e.last_discovery_at, e.next_retry_at,
                   MAX(CASE WHEN s.asset_key IS NULL THEN 0
                         WHEN {_VIDEO_TIER} IN ('green','extended')
                         THEN 2 ELSE 1 END) AS coverage
              FROM history_catalog_event AS e
              LEFT JOIN history_event_media AS m ON m.canonical_event_key=e.canonical_event_key
                   AND m.association_state='ASSIGNED'
              LEFT JOIN history_source_media AS s ON s.asset_key=m.asset_key
                   AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME'
             WHERE e.event_date IN (?,?) AND (e.claim_owner='' OR e.claim_expires_at<=?)
             GROUP BY e.canonical_event_key
            HAVING coverage<2
             ORDER BY coverage, e.event_date DESC, e.last_discovery_at, e.event_id
        """, (*dates, now)).fetchall()
    for record in rows:
        league = record['league']
        if league not in leagues:
            continue
        row = repo._load_obj(record['event_json'])
        if not final(row):
            continue
        last = float(record['last_discovery_at'] or 0)
        blue = record['coverage'] == 1
        # Revisit newly posted packages promptly, even after a legacy 12 h miss.
        # Once clips exist, give empty games first chance and poll less often.
        ceiling = 3600 if record['event_date'] != today else (1800 if blue else 600)
        if last and now < max(last + 300, min(last + ceiling, float(record['next_retry_at'] or 0))):
            continue
        yield {'date': record['event_date'], 'league': league, 'eventId': record['event_id'],
               'canonicalEventKey': record['canonical_event_key'], 'event': row,
               'bestTier': 'blue' if blue else 'none', 'lastDiscoveryAt': last}
