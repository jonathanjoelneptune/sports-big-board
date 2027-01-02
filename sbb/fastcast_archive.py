"""Pinned MLB dates and a private, short-lived cache of derived projections.

IDs identify publisher pages, never a playable stream or a verified game.
Schedule data, media identity and seek permissions are checked separately.
"""
from datetime import date
import hashlib
import json
import os
import tempfile

from .premium_sources import FASTCAST_ARCHIVE, _CAPTION, _MEDIA, _VIDEO_ID, _DAYS

# Public MLB game dates and the suffix of each publisher's canonical page.
# Never enumerate suffixes. Every new page must be checked against the date
# in its feed, MP4, title and caption before projecting any game candidates.
_PAGES = {
    "2026-09-13": "8085", "2026-06-03": "2631", "2026-09-01": "6739",
    "2026-08-17": "6690", "2026-05-20": "1484", "2026-04-16": "9297",
    "2026-09-21": "9980", "2026-09-18": "4582", "2026-09-15": "4723",
    "2026-09-02": "1784", "2026-08-12": "8495", "2026-08-29": "2106",
    "2026-08-24": "1883", "2026-08-22": "2060", "2026-08-18": "8280",
    "2026-07-29": "3772", "2026-08-16": "3757", "2026-08-14": "7946",
    "2026-08-10": "3330", "2026-08-08": "9948", "2026-07-26": "0767",
    "2026-07-25": "5622", "2026-07-21": "0252", "2026-07-19": "4357",
    "2026-07-16": "0906", "2026-07-05": "5898", "2026-06-26": "8816",
    "2026-06-21": "5575", "2026-06-19": "0925", "2026-06-18": "3269",
    "2026-06-15": "1342", "2026-06-07": "0017", "2026-06-05": "9671",
    "2026-06-04": "8358", "2026-06-01": "1066", "2026-05-24": "5683",
    "2026-05-18": "6213", "2026-05-16": "1204", "2026-05-13": "0976",
    "2026-05-12": "7751", "2026-05-10": "5589", "2026-05-08": "0712",
    "2026-05-07": "9714", "2026-05-06": "1854", "2026-05-02": "4821",
    "2026-04-17": "2278", "2026-04-12": "0520", "2026-04-10": "0695",
    "2026-04-04": "7710",
}
ARCHIVE = dict(zip(("2026-05-19", "2026-06-06", "2026-09-06", "2026-10-06"), FASTCAST_ARCHIVE))
for _day, _suffix in _PAGES.items():
    _weekday = _DAYS[date.fromisoformat(_day).weekday()].lower()
    ARCHIVE[_day] = f"https://www.mlb.com/video/fastcast-{_weekday}-s-best-in-15-minutes-x{_suffix}"

TTL = 24*3600
RECHECK = 18*3600
RETRY = 4*3600
MAX_BYTES = 1_500_000


def schedule_id(games):
    """Includes every event, even nonfinals, to invalidate a new doubleheader."""
    rows = [json.dumps(g, sort_keys=True, separators=(",", ":")) for g in games]
    return hashlib.sha256("\n".join(sorted(rows)).encode()).hexdigest()


def _valid(day, row, now):
    s = row["show"]
    media = _MEDIA.fullmatch(s["mediaUrl"])
    captions = _CAPTION.fullmatch(s["captionUrl"])
    if not (0 <= now-row["checked"] < TTL and s["url"] == ARCHIVE[day]
            and s["gameDate"] == day and _VIDEO_ID.fullmatch(s["id"])
            and s["gameRecap"] is True and 60 <= s["durationSeconds"] <= 1200
            and s["league"] == "MLB" and s["source"] == "MLB.com" and s["program"] == "MLB FastCast"
            and media and f"{media[2]}-{media[3]}" == day
            and captions and captions[1] == day.replace("-", "")
            and 0 <= (date.fromisoformat(s["publishedDate"])-date.fromisoformat(day)).days <= 1
            and isinstance(s["title"], str) and s["period"] == "day"
            and s["standalone"] is False and s["silver"] is True
            and isinstance(row["chapters"], list) and len(row["chapters"]) <= 15):
        return False
    for c in row["chapters"]:
        if not (c["date"] == day and c["league"] == "MLB" and c["url"] == s["url"]
                and c["canonicalEventKey"] == "MLB:"+str(c["eventId"]) and c["away"] and c["home"]
                and 0 <= c["startSeconds"] < c["endSeconds"] <= s["durationSeconds"]
                and 12 <= c["endSeconds"]-c["startSeconds"] <= 100
                and isinstance(c["_transcript"], dict)
                and not ({"recapTier","verifiedPlayable","narrationVerified","quality"} & c.keys())):
            return False
    return True


def restore(path, now):
    """Cold projections still need a fresh schedule check before publication."""
    rows, due = {}, {}
    if path is None:
        return rows, due
    try:
        if path.stat().st_size > MAX_BYTES:
            return rows, due
        raw = json.loads(path.read_bytes())
        if not isinstance(raw, dict) or raw.get("schema") != 1:
            return rows, due
        for day in ARCHIVE:
            try:
                row = raw["rows"].get(day)
                if row and _valid(day, row, now):
                    rows[day] = row
                    due[day] = row["checked"] + RECHECK
                retry = raw["retry"].get(day)
                if retry and now < retry <= now + RETRY:
                    due[day] = retry
            except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
                continue
    except (OSError, ValueError, RecursionError):
        pass
    return rows, due


def save(path, rows, due, now):
    if path is None:
        return
    # Never persist caption bodies, raw scoreboards, audio, video or Gold status.
    active = {d:entry for d,entry in rows.items() if d in ARCHIVE and now-entry["checked"] < TTL}
    retry = {d:t for d,t in due.items() if d in ARCHIVE and now < t <= now+RETRY}
    data = json.dumps(dict(schema=1, rows=active, retry=retry), separators=(",", ":")).encode()
    if len(data)>MAX_BYTES:
        return
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(data)
            f.close()
            os.replace(f.name, path)
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)
