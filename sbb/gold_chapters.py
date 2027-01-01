"""Offline, metadata-only episode review. No fetching, catalog writes or tier decisions.

Supply the publisher's video ID, channel ID and description, a trusted gameDate
or NFL season/week, and complete audit rows for the relevant dates. Upload dates
and matching team names alone cannot establish which game a program covered.
"""
from collections import Counter
from datetime import date
import re


_CHANNELS = {
    "NBA": "UCWJ2lWNubArHWmf3FIHbfcQ",  # @NBA
    "NFL": "UCiio0ydw439X13KyZgMIcHw",  # @ESPNNFL
}
ESPN = "UCiWLfSweyRNmLpgEHekhoAg"
LEAGUES = ("NBA", "NFL", "NHL", "MLB", "EPL", "MLS", "NCAAF")
# Pin publisher identities separately from program names and display labels.
SILVER_CHANNELS = {
    "NBA": frozenset([_CHANNELS["NBA"]]),
    "NFL": frozenset([_CHANNELS["NFL"], "UCDVYQ4Zhbm3S2dlz7P1GBDg"]),
    "NHL": frozenset(["UCqFMzb-4AUf6WAIbl132QKA"]),
    "MLB": frozenset(["UCoLrcjPV5PbUrUyXq5mjc_A"]),
    "MLS": frozenset(["UCSZbXT5TLLW_i-5W8FZpFsg"]),
    "EPL": frozenset(["UCG5qGWdu8nIRZqJ_GgDwQ-w","UCqZQlzSHbVJrwrn5XvzrzcA"]),
}
_MARKER = re.compile(r"(?:(\d{1,2}):)?(\d{1,2}):([0-5]\d)\s+(?:[-–—]\s+)?(.+)", re.ASCII)
_MATCHUP = re.compile(r"(.+?) (at|vs\.?) (.+)")


def parse_chapters(description):
    """Preserve all boundaries, including interviews, ads, and unknown labels."""
    chapters = []
    if not isinstance(description, str):
        return chapters
    for line in description.splitlines():
        line = line.strip()
        marker = _MARKER.fullmatch(line)
        if not marker:
            # A malformed or unsupported timestamp could hide a boundary.
            if re.search(r"\d\s*:\s*\d", line) or re.match(r"\d+\s*:", line):
                return []
            continue
        hours, minutes, seconds, label = marker.groups()
        if (hours and int(minutes) >= 60) or re.search(r"\d\s*:\s*\d", label):
            return []
        start = 3600 * int(hours or 0) + 60 * int(minutes) + int(seconds)
        if (not chapters and start != 0) or (chapters and start <= chapters[-1][0]):
            return []
        chapters.append((start, label.strip()))
    return chapters


def _day(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    return None


def _window(episode, nfl_windows):
    if "gameDate" in episode:
        day = _day(episode["gameDate"])
        return (day, day) if day and "season" not in episode and "week" not in episode else None
    season, week = episode.get("season"), episode.get("week")
    if (episode["league"] != "NFL" or type(season) is not int or type(week) is not int
            or not 1 <= week <= 18 or not isinstance(nfl_windows, dict)):
        return None
    bounds = nfl_windows.get((season, week))
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
        return None
    first, last = map(_day, bounds)
    if not first or not last or not 0 <= (last - first).days <= 6:
        return None
    if (first.year, first.month) < (season, 9) or (last.year, last.month) > (season + 1, 1):
        return None
    return first, last


def _names(team):
    if not isinstance(team, str) or not team.strip():
        return ()
    full = " ".join(team.casefold().split())
    # Match a full name or the whole nickname, never a city or a partial token.
    if full.endswith((" fc", " sc", " united", " city", " club", " state", " sox", " jackets",
                      " wings", " knights", " leafs", " jays", " blazers", " lightning bolts")):
        suffix = " ".join(full.split()[-2:])
        # A city, United, FC, Sox or a one-word fragment is never enough.
        return full, suffix
    return full, full.split()[-1]


def chapter_candidates(episode, events, *, nfl_windows=None):
    """Return bounded matches for manual review, with a publisher start link.

    nfl_windows is an independent schedule mapping (season, week) to inclusive
    ISO day pairs. The YouTube URL starts at the marker, it cannot enforce the
    end. Do not infer narration, embed permission or playback from this match.
    """
    if not isinstance(episode, dict) or not isinstance(events, (list, tuple)):
        return []
    league, video = episode.get("league"), episode.get("id")
    channel = episode.get("channelId")
    valid_source = ((league in _CHANNELS and channel == _CHANNELS[league])
                    or (channel == ESPN and episode.get("program") == "SportsCenter with Scott Van Pelt")
                    or (episode.get("silver") is True and channel in SILVER_CHANNELS.get(league, ())))
    if (league not in LEAGUES or not valid_source
            or not isinstance(video, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{11}", video)):
        return []
    bounds = _window(episode, nfl_windows)
    markers = parse_chapters(episode.get("description"))
    if not bounds or len(markers) < 2:
        return []
    if "durationSeconds" in episode:
        duration = episode["durationSeconds"]
        if type(duration) is not int or duration <= markers[-1][0]:
            return []
    pool = []
    for row in events:
        if not isinstance(row, dict) or row.get("league") != league:
            continue
        day = _day(row.get("date"))
        if day and bounds[0] <= day <= bounds[1]:
            pool.append((row, _names(row.get("away")), _names(row.get("home"))))

    matches = []
    for index, (start, label) in enumerate(markers):
        label = re.sub(r"^" + league + r"\s*[:|]\s*", "", label, flags=re.I)
        if episode.get("program") == "SportsCenter with Scott Van Pelt":
            label = re.sub(r"^Highlights from\s+", "", label, flags=re.I)
        pair = _MATCHUP.fullmatch(" ".join(label.casefold().split()))
        if not pair:
            continue
        left, joiner, right = pair.groups()
        hits = [row for row, away, home in pool
                if (left in away and right in home)
                or (joiner != "at" and left in home and right in away)]
        if len(hits) != 1:
            continue
        row = hits[0]
        key = row.get("canonicalEventKey")
        if not isinstance(key, str) or not re.fullmatch(league + r":[^:\s]+", key):
            continue
        if "eventId" in row and key != f"{league}:{row['eventId']}":
            continue
        end = markers[index + 1][0] if index + 1 < len(markers) else None
        matches.append(dict(canonicalEventKey=key, date=row["date"], league=league,
                            startSeconds=start, endSeconds=end,
                            url=f"https://www.youtube.com/watch?v={video}&t={start}s"))
    # A repeated match may be a teaser, a second discussion or a labeling error.
    counts = Counter(item["canonicalEventKey"] for item in matches)
    return [item for item in matches if item["endSeconds"] is not None
            and counts[item["canonicalEventKey"]] == 1]
