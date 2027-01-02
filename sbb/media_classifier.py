"""Single authoritative server-side Gold/Green/Purple/Blue media classifier.

v4.4.8: when duration is known, physical duration is authoritative for Quick vs
Extended. This prevents two discovery records for one physical video from being
persisted as contradictory Green and Purple recap tiers.
"""
import re
from datetime import datetime, timezone

COMMENTARY="gold"
QUICK="green"
EXTENDED="extended"
HIGHLIGHT_REEL="blue"

_NON_GAME_PROGRAM_RE=re.compile(r"\b(?:post[- ]?game show|post[- ]?game live|instant reaction|reaction(?:s)?(?: to)?|reacts? to|analysis show|film room|podcast|press conference|presser|interview)\b",re.I)

def _text(item):
    return " ".join(str(item.get(k) or "") for k in ("title","subtitle","description")).lower()

def _source(item):
    return " ".join(str(item.get(k) or "") for k in ("sourceLabel","source","provider")).lower()

def duration_seconds(item):
    try: return float(item.get("durationSeconds", item.get("duration",0)) or 0)
    except Exception: return 0.0

def is_non_game_program(item):
    if not item: return False
    t=_text(item)
    if re.search(r"\b(?:full game highlights|game highlights|full match highlights|match highlights|condensed game|extended highlights)\b",t,re.I): return False
    return bool(_NON_GAME_PROGRAM_RE.search(t))

def is_recap_candidate(item):
    if not item or is_non_game_program(item): return False
    return bool(item.get("overview") or item.get("programType")=="recap" or re.search(r"full game highlights|game recap|game summary|game highlights|match recap|match highlights|condensed game|extended highlights|postgame recap",_text(item)))

def is_commentary(item):
    """Isolated hosted reviews are the only authority for narrated chapters.

    General provider assets never inherit Gold from a network name or from
    their own metadata. Timed chapters are checked by the hosted catalog and
    composed at selection time, outside the whole-video inventory.
    """
    if (not item or item.get("hostedChapter") is not True
            or item.get("verifiedPlayable") is not True or item.get("narrationVerified") is not True
            or item.get("recapTier") != COMMENTARY or not item.get("eventId")
            or (item.get("provider")!="MLB" and not re.fullmatch(r"[a-zA-Z0-9_-]{11}", str(item.get("youtubeId") or "")))):
        return False
    league = item.get("league")
    source, channel = item.get("source"), item.get("channelId")
    if item.get("provider")=="MLB":
        from .premium_sources import _VIDEO_ID, _SLUG
        trusted = (league==channel=="MLB" and source=="MLB.com" and item.get("program")=="MLB FastCast"
                   and item.get("destination")=="MLB" and not item.get("youtubeId")
                   and _VIDEO_ID.fullmatch(str(item.get("mediaId")))
                   and str(item.get("url")).startswith("https://www.mlb.com/video/fastcast-")
                   and _SLUG.fullmatch(str(item.get("url"))[len("https://www.mlb.com/video/"):])
                   and "-s-best-" in item["url"])
    elif channel:
        from .gold_chapters import ESPN, LEAGUES, SILVER_CHANNELS, _CHANNELS
        from .gold_chapters import trusted_program
        expected = ("NFL on ESPN" if channel == _CHANNELS["NFL"] else
                    "NBC Sports" if channel == "UCqZQlzSHbVJrwrn5XvzrzcA" else league)
        trusted = (trusted_program(item)
                   or league in LEAGUES and channel == ESPN and source == "ESPN"
                   and item.get("program") == "SportsCenter with Scott Van Pelt"
                   or channel in SILVER_CHANNELS.get(league, ()) and source == expected)
    else:
        trusted = (league, source) in (("NBA", "NBA"), ("NFL", "NFL on ESPN"))
    if not trusted or item.get("canonicalEventKey") != f"{league}:{item['eventId']}":
        return False
    start, end = item.get("startSeconds"), item.get("endSeconds")
    if type(start) is not int or type(end) is not int or not 0 <= start < end:
        return False
    try:
        until = datetime.fromisoformat(str(item.get("verifiedUntil")).replace("Z", "+00:00"))
        return bool(until.tzinfo and until > datetime.now(timezone.utc))
    except (ValueError, OverflowError):
        return False

def is_extended(item):
    if not is_recap_candidate(item) or is_commentary(item): return False
    d=duration_seconds(item)
    if d:
        return 420<=d<=1500
    objective=str(item.get("mediaObjective") or "").upper()
    if objective=="EXTENDED": return True
    if objective=="QUICK": return False
    t=_text(item)
    return item.get("recapTier")==EXTENDED or bool(re.search(r"\bextended highlights?\b|\bcondensed game\b|\bextended recap\b",t))

def tier(item):
    if is_commentary(item): return COMMENTARY
    if not is_recap_candidate(item): return HIGHLIGHT_REEL
    d=duration_seconds(item)
    if d:
        return EXTENDED if is_extended(item) else QUICK
    objective=str(item.get("mediaObjective") or "").upper()
    if objective=="QUICK": return QUICK
    if objective=="EXTENDED": return EXTENDED
    return EXTENDED if is_extended(item) else QUICK

def annotate(item):
    out=dict(item or {})
    out["recapTier"]=tier(out)
    return out
