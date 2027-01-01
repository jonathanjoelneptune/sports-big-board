"""Read-only references to league shows for independent publisher verification.

A Silver collection is a discovery hint. Never inherit its playback status, game
associations, timestamps or classifier decisions in the hosted catalog.
"""
from contextlib import closing
from datetime import date, datetime, timedelta
import json
import re
from zoneinfo import ZoneInfo

from .media_scope import _explicit_day_from_title, silver_eligibility

from .gold_chapters import SILVER_CHANNELS

# Drive the query from exact collection keys, not the 30k+ source assets.
# Exclude conflicting collection or game links even outside the sample.
_CANDIDATES = """
    SELECT c.scope, c.league, c.period_key, c.collection_kind,
           s.provider_media_id, s.channel_id, s.asset_json, s.title
    FROM history_collection AS c INDEXED BY idx_collection_period
    CROSS JOIN history_collection_media AS cm ON cm.collection_key=c.collection_key
    CROSS JOIN history_source_media AS s ON s.asset_key=cm.asset_key
    WHERE c.period_key IN ({keys})
      AND ((c.scope='DAY_LEAGUE' AND c.collection_kind='DAILY_RECAP')
        OR (c.scope='WEEK_LEAGUE' AND c.league='NFL' AND c.collection_kind='WEEKLY_RECAP'))
      AND s.scope=c.scope AND s.catalog_state='ASSIGNED' AND s.runtime_state<>'FAILED'
      AND s.validation_state='VERIFIED' AND s.provider='YOUTUBE'
      AND s.asset_key='yt:'||s.provider_media_id AND length(s.asset_json)<=65536
      AND NOT EXISTS (SELECT 1 FROM history_collection_media AS other
                      WHERE other.asset_key=s.asset_key AND other.collection_key<>cm.collection_key)
      AND NOT EXISTS (SELECT 1 FROM history_event_media AS game
                      WHERE game.asset_key=s.asset_key AND game.association_state='ASSIGNED')
    ORDER BY c.period_key DESC LIMIT 96
"""


def _football_weeks(first, today):
    # Same regular-season calendar as server._nfl_regular_week_for_date.
    # General ISO week numbers and playoff rounds are not interchangeable.
    windows = {}
    for season in (today.year - 1, today.year):
        sept = date(season, 9, 1)
        kickoff = sept + timedelta(days=(-sept.weekday()) % 7 + 3)
        for week in range(1, 19):
            start = kickoff + timedelta(weeks=week - 1)
            end = min(today, start + timedelta(days=6))
            if start <= end and first <= end:
                windows[f'{season}:W{week}'] = (season, week, start, end)
    return windows


def _reference(row, weeks, channels):
    item = json.loads(row['asset_json'])
    if not isinstance(item, dict):
        return None
    lg, vid, key = row['league'], row['provider_media_id'], row['period_key']
    if (not re.fullmatch(r'[A-Za-z0-9_-]{11}', vid) or item.get('youtubeId') != vid
            or item.get('title') != row['title'] or item.get('league') != lg
            or item.get('competitionId', lg) != lg
            or re.search('team|club|operator|user|fan[-_]', str(item.get('sourceType')), re.I)):
        return None
    ids = {value for value in (row['channel_id'], item.get('channelId'), item.get('officialChannelId')) if value}
    if len(ids) != 1:
        return None
    channel = ids.pop()
    extra = channels.get(lg, ())
    if isinstance(extra, str):
        extra = (extra,)
    if channel not in SILVER_CHANNELS.get(lg, ()) and channel not in extra:
        return None
    # The current classifier must still agree with the original collection.
    check = silver_eligibility(dict(item, channelId=channel), league=lg)
    if (not check['eligible'] or check['scope'] != row['scope'] or check['periodKey'] != key
            or check['collectionKind'] != row['collection_kind']):
        return None
    ref = dict(id=vid, channelId=channel, league=lg, title=row['title'],
               kind=row['collection_kind'], periodKey=key)
    if row['scope'] == 'DAY_LEAGUE':
        # Upload date alone is insufficient to identify the covered games.
        if _explicit_day_from_title(item) != key:
            return None
        return dict(ref, period='day', gameDate=key, firstDate=key, lastDate=key)
    if key not in weeks:
        return None
    season, week, first, last = weeks[key]
    return dict(ref, period='week', season=season, week=week, firstDate=first.isoformat(),
                lastDate=last.isoformat(), gameDate=last.isoformat())


def silver_candidates(repo, today=None, *, limit=12, channels=None):
    """At most 12 recent video IDs plus period hints, with no network or writes.

    Pass a board date (ISO string or date) and optional additional pinned
    publishers per league. Verify every ID and host against fresh videos.list
    data before projecting any episode or chapter.
    """
    if today is None:
        today = datetime.now(ZoneInfo('America/Los_Angeles')).date()
    elif isinstance(today, str):
        today = date.fromisoformat(today)
    elif isinstance(today, datetime):
        today = today.date()
    if limit <= 0:
        return []
    weeks = _football_weeks(today - timedelta(days=34), today)
    periods = [(today - timedelta(days=d)).isoformat() for d in range(35)] + list(weeks)
    sql = _CANDIDATES.format(keys=','.join('?' for _ in periods))
    with closing(repo._read_connect()) as conn:
        rows = conn.execute(sql, periods).fetchall()
    found = {}
    for row in rows:
        try:
            ref = _reference(row, weeks, channels or {})
        except (ValueError, TypeError, AttributeError, RecursionError):
            continue  # One malformed historical asset cannot hide the rest.
        if ref:
            found[ref['id']] = ref
    return sorted(found.values(), key=lambda r: (r['gameDate'], r['id']), reverse=True)[:min(12, limit)]
