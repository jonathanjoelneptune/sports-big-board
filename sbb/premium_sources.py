"""Pinned publisher metadata adapters. No I/O, playback approval or Gold decisions.

YouTube rows still need the hosted worker's public/region checks and exact
schedule join. A FastCast is always a whole show here, never a game asset.
"""
from datetime import date, datetime, timedelta
import json
import re


CBS_RECAP = "CBS Sports HQ NFL Postgame Recap"
PROGRAM_FEEDS = {
    "CBSHQ": ("UCja8sZ2T4ylIqjggA1Zuukg", "NFL", "CBS Sports", CBS_RECAP),
    "NBANBC": ("UCFw3-5NBx1XJTaF0TPcK8iQ", "NBA", "NBA on NBC", "NBA on NBC Highlights"),
    "SNP": ("UCnyeF3CUU7ltLgsmDLT5HYw", "NHL", "SportsNet Pittsburgh", "Penguins Condensed Game"),
    "LAC": ("UCUyz_gEY_N-KBU4zjt2s-uQ", "NFL", "Los Angeles Chargers", "Chargers Full Game Highlights"),
    "PADRES": ("UCdhukF6o5_ENjbf_9oNGXNQ", "MLB", "San Diego Padres", "Padres Game Highlights"),
}
PROGRAM_SINGLES = frozenset(info[3] for info in PROGRAM_FEEDS.values() if info[3] != CBS_RECAP)
# Include these IDs in the existing batched revalidation. No trusted local
# titles, game keys, playback permissions or availability are implied by an ID.
PROGRAM_IDS = {
    "qoq9U-akQm0": "CBSHQ", "gU4tKESFvnc": "CBSHQ", "Tx7Z39z8iOk": "CBSHQ", "R_Dxv7ePnUw": "CBSHQ",
    "M3uSxgjo_tI": "NBANBC", "phl5aJ2ZN_s": "NBANBC", "dViBG7d6Cdk": "SNP", "AN3uBiZiSbU": "LAC",
    "SYhy6en9TLA": "PADRES", "Vdg5IZUkFz0": "PADRES",
}
_TITLES = {
    "CBSHQ": r"NFL Week (1[0-8]|[1-9]) Postgame Recap(?:\s*[:|]\s*.+)?",
    "NBANBC": r"(.+) \| (?:Peacock NBA Monday|Coast 2 Coast Tuesday) Highlights \| (\d{1,2}/\d{1,2}/\d\d)",
    "SNP": r"Condensed Game \| (Pittsburgh Penguins vs\. .+) - (\d{1,2}/\d{1,2}/\d\d)",
    "LAC": r"(.+) Full Game Highlights \| (20\d\d) Week (1[0-8]|[1-9])",
    "PADRES": r"(.+) (?:NLDS Game [1-5] |Game )Highlights \((\d{1,2}/\d{1,2}/\d\d)\) \| MLB Highlights",
}
_BAD = re.compile(r"\b(?:preview|predictions?|promo|preseason|archive|interviews?|throwback|"
                  r"no commentary|watch along|podcast|simulation|compilation|rewind|replay|classic)\b", re.I)
_WEEK = re.compile(r"\bweek\s+(\d+)\b", re.I)
_CBS_MARKER = re.compile(r"\((\d{1,2}:\d{2}(?::\d{2})?)\)\s+(.+)")


def program_series(feed, title):
    """Recognize a complete series title. Dateless football is week-bound."""
    if feed not in _TITLES or not isinstance(title, str) or len(title) > 200 or _BAD.search(title):
        return None
    match = re.fullmatch(_TITLES[feed], title, re.I)
    if not match:
        return None
    program = PROGRAM_FEEDS[feed][3]
    if feed == "CBSHQ":
        if len(_WEEK.findall(title)) == 1:
            return program, int(match[1])
        return None
    teams = re.split(r" vs\.? ", match[1], flags=re.I)
    if len(teams) != 2 or not all(re.fullmatch(r"[\w .'-]{2,52}", t) for t in teams):
        return None
    if feed in ("PADRES", "LAC"):
        required = "padres" if feed == "PADRES" else "chargers"
        if not all(team.split() for team in teams) or required not in {
                team.casefold().split()[-1] for team in teams}:
            return None
    if feed == "LAC":
        return program, int(match[3])
    try:
        day = datetime.strptime(match[2], "%m/%d/%y").date()
    except ValueError:
        return None
    if feed == "NBANBC" and day.weekday() != (1 if "tuesday highlights" in title.casefold() else 0):
        return None
    return program, None


def program_markers(feed, description):
    """Preserve non-game boundaries and let parse_chapters reject malformed clocks."""
    if feed != "CBSHQ" or not isinstance(description, str):
        return description
    lines = []
    for line in description.splitlines():
        marker = _CBS_MARKER.fullmatch(line.strip())
        if marker:
            stamp, label = marker.groups()
            # CBS uses both "Titans at Raiders" and "Chiefs-Bengals".
            # A hyphen has no home/away direction. A bare space is ambiguous.
            label = re.sub(r"^([A-Za-z0-9]+)-([A-Za-z0-9]+)$", r"\1 vs \2", label)
            label = re.sub(r"\bBucs\b", "Buccaneers", label, flags=re.I)
            line = f"{stamp} {label}"
        lines.append(line)
    return "\n".join(lines)


def program_metadata(row, info, release, description, markers):
    """Populate bounded search dates, still subject to final-game matching."""
    feed = row.get("feed")
    if feed not in PROGRAM_FEEDS or not isinstance(description, str):
        return False
    channel, league, source, program = PROGRAM_FEEDS[feed]
    if (row.get("channelId") != channel or row.get("program") != program
            or not info or info != program_series(feed, row.get("title"))
            or (row.get("signals") or {}).get("negative")):
        return False
    seconds = row.get("durationSeconds")
    if type(seconds) is not int or not 30 <= seconds <= (10800 if feed == "CBSHQ" else 1500):
        return False
    header = description.split("0:00", 1)[0][:480]
    if _BAD.search(header):
        return False
    match = re.fullmatch(_TITLES[feed], row["title"], re.I)
    fields = dict(league=league, source=source)
    if league == "NFL":
        # Thursday after Labor Day, as in the board's regular-season calendar.
        season = release.year - (release.month == 1)
        sept = date(season, 9, 1)
        week = info[1]
        start = sept + timedelta(days=(-sept.weekday()) % 7 + 3 + 7*(week-1))
        if (not 0 <= (release-start).days <= 7 or set(_WEEK.findall(header)) - {str(week)}
                or (feed == "LAC" and int(match[2]) != season)):
            return False
        last = min(release, start + timedelta(days=6))
        fields.update(period="week", firstDate=start.isoformat(), lastDate=last.isoformat(),
                      gameDate=last.isoformat(), season=season, week=week)
    else:
        day = datetime.strptime(match[2], "%m/%d/%y").date()
        if not 0 <= (release-day).days <= 2:
            return False
        fields.update(period="day", gameDate=day.isoformat())
    if feed == "CBSHQ":
        if (not re.search(r"\bCBS Sports HQ\b", header, re.I) or len(markers) < 3
                or markers[0][0] != 0 or markers[-1][0] >= seconds):
            return False
    else:
        # One official game package can use the entire file. A rundown,
        # mixed upload or malformed marker list cannot use that exception.
        if feed == "LAC":
            # A next-game advertisement often gives a kickoff time. Permit
            # that exact clock format without dropping any chapter lines.
            description = re.sub(r"(?im)^(Be sure to tune in to our next game [^:\n]+ at )"
                                 r"\d{1,2}:\d{2} P[SD]T\b", r"\1", description)
        if markers or re.search(r"\d\s*:\s*\d", description):
            return False
        fields.update(standalone=True, matchup=match[1])
    row.update(fields)
    return True


FASTCAST_TOPIC = "https://www.mlb.com/video/topic/fastcast"
FASTCAST_ARCHIVE = (
    "https://www.mlb.com/video/fastcast-tuesday-s-best-in-15-minutes-x5737",
    "https://www.mlb.com/video/fastcast-saturday-s-best-in-15-minutes-x0045",
    "https://www.mlb.com/video/fastcast-sunday-s-best-in-15-minutes-x8084",
    "https://www.mlb.com/video/fastcast-tuesday-s-best-in-15-minutes-x9402",
)
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_SLUG = re.compile(r"fastcast-[a-z]+-s-(?:news|best)-in-(?:10|15)-minutes(?:-x\d{4})?")
_TITLE = re.compile(r"FastCast: ([A-Za-z]+)'s (news|best) in < (10|15) minutes")
_MEDIA = re.compile(r"https://mlb-cuts-diamond\.mlb\.com/FORGE/(20\d\d)/(\1-\d\d)/(\d\d)/"
                    r"[a-f0-9]{8}(?:-[a-f0-9]{8}){2}-csvm-diamondgcp-asset_"
                    r"\d{3,4}x\d{3,4}_\d{2}_\d{3,5}K\.mp4")
_CAPTION = re.compile(r"https://(?:mlb-cuts-diamond\.mlb\.com/FORGE/WEBVTT/20\d\d/20\d\d-\d\d/\d\d|"
                      r"diamond\.mlb\.com/webvtt_mirror/20\d\d/DIAMOND_CC_JSON/20\d\d-\d\d)/"
                      r"(20\d{6})[-_]FASTCAST(?:[-_][A-Z0-9]+)?_CC\.c3po\.vtt")
_VIDEO_ID = re.compile(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}")


def _fastcast_record(item, today):
    # A topic page also contains ads, navigation and related videos. Only a
    # CMS feed tagged FastCast with a validated publisher path can be used.
    if (item.get("__typename") != "MediaPlayback" or not _VIDEO_ID.fullmatch(item["id"])
            or not _SLUG.fullmatch(item["slug"]) or item.get("canAddToReel") is not True
            or not any(t.get("slug") == "fastcast" for t in item["keywordsDisplay"])):
        return None
    title = _TITLE.fullmatch(item["title"].replace("’", "'"))
    if not title or title[1] not in _DAYS:
        return None
    slug = f"fastcast-{title[1].lower()}-s-{title[2]}-in-{title[3]}-minutes"
    if item["slug"] != slug and not item["slug"].startswith(slug + "-x"):
        return None
    published = date.fromisoformat(item["date"])
    if published > today:
        return None
    feeds = [f for f in item["feeds"] if f.get("type") == "CMS"]
    if len(feeds) != 1:
        return None
    feed = feeds[0]
    length = re.fullmatch(r"00:([0-5]\d):([0-5]\d)", feed["duration"])
    if not length or not 60 <= (seconds := int(length[1])*60 + int(length[2])) <= 1200:
        return None
    urls = {p["url"] for p in feed["playbacks"] if p.get("name") == "mp4Avc" and p.get("mimetype") == "video/mp4"}
    if len(urls) != 1:
        return None
    media = _MEDIA.fullmatch(urls.pop())
    if not media:
        return None
    day = date.fromisoformat(f"{media[2]}-{media[3]}")
    if _DAYS[day.weekday()] != title[1] or not 0 <= (published-day).days <= 1:
        return None
    captions = {url for url in (feed.get("closedCaptions") or []) if isinstance(url, str)
                and (m := _CAPTION.fullmatch(url)) and m[1] == day.strftime("%Y%m%d")}
    return dict(id=item["id"], league="MLB", source="MLB.com", program="MLB FastCast", title=item["title"],
                gameDate=day.isoformat(), publishedDate=published.isoformat(), durationSeconds=seconds,
                url="https://www.mlb.com/video/"+item["slug"], mediaUrl=media[0],
                captionUrl=next(iter(captions)) if len(captions) == 1 else "",
                period="day", standalone=False, silver=True, gameRecap=title[2]=="best")


def fastcast_episodes(html, today):
    """Decode public MLB topic or episode metadata without running page scripts.

    Return at most 20 Silver candidates. Expose no transcript, no inferred
    game associations and no playback attestations. Caller controls polling.
    """
    try:
        if isinstance(today, str):
            today = date.fromisoformat(today)
        if not isinstance(html, (str, bytes)) or len(html) > 2_000_000:
            return []
        if isinstance(html, bytes):
            html = html.decode("utf-8")
        match = re.search(r"\bwindow\.__VIDEO_INIT_STATE__\s*=\s*", html)
        if not match:
            return []
        raw, _ = json.JSONDecoder().raw_decode(html, match.end())
        state = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(state, dict) or not isinstance(state.get("ROOT_QUERY"), dict):
            return []
        refs = []
        for key, value in state["ROOT_QUERY"].items():
            if (key.startswith("topicPlayList(") and isinstance(value, dict)
                    and value.get("modelVersion") == "fastcast" and value.get("title") == "FastCast"):
                refs.extend(value.get("mediaPlayback") or [])
            elif key.startswith("mediaPlayback(") and isinstance(value, list):
                refs.extend(value)
    except (TypeError, ValueError, RecursionError):
        return []
    shows = {}
    for ref in refs[:20]:
        try:
            key = ref["__ref"]
            item = state[key]
            if key != "MediaPlayback:" + item["id"]:
                continue
            record = _fastcast_record(item, today)
            if record:
                shows.setdefault(record["id"], record)
        except (KeyError, AttributeError, TypeError, ValueError, IndexError, OverflowError):
            continue
    return list(shows.values())
