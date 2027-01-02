"""Official hosted roundups. The worker owns all I/O, readers use a snapshot.

The only discovery inputs are pinned channels and reviewed seed metadata.
Public links are independent of embed permission. Neither a title nor the API
can attest to narration or successful playback on the board.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from zoneinfo import ZoneInfo

from .commentary_sources import (DISCOVERY_IDS, PINNED_DAYS,
                                 classify, extra_series, signals, single_game, timed_lead)
from .commentary_quality import binding, transcript_ready
from .commentary_worker import active as active_check
from .gold_chapters import (FEEDS, GAMEDAY, GOLAZO, SINGLE_PROGRAMS, ESPN, LEAGUES, SILVER_CHANNELS,
                            _CHANNELS, _day, chapter_candidates, parse_chapters)
from .premium_sources import CBS_RECAP, PROGRAM_FEEDS, program_markers, program_metadata

_DAY = 86400
_POLL = 3600
_DAILY_CALLS = 96
_ARCHIVE_CALLS = 12  # included in the same Pacific-day budget
_ARCHIVE_PAGES = 20  # includes the first 50 uploads
_PAGE_TOKEN = re.compile(r"[a-zA-Z0-9_+./=-]{1,512}")
_VIDEO = re.compile(r"[\w-]{11}", re.ASCII)
_NIGHTLY = "NBA Nightly Recap"
_PRIME = "NFL PrimeTime"
_FAST = "Boomer’s 3 Fastest Minutes"
_SVP = "SportsCenter with Scott Van Pelt"
_SOURCE = {**{lg:lg for lg in LEAGUES}, "NFL": "NFL on ESPN"}
_UPLOADS = dict(_CHANNELS, ESPN=ESPN, **{feed: rule[0] for feed, rule in FEEDS.items()})
_SVP_TITLE = re.compile(r"(?:^|[|·:–—-]\s*)(?:SC|SportsCenter) (?:with |w/ *)(?:SVP|Scott Van Pelt)(?:$|\s*[|·:–—-])", re.I)
_SVP_DAY = re.compile(r"\b(?:(?!week\b)[A-Za-z]+ \d{1,2}, 20\d\d|20\d\d-\d\d-\d\d)\b", re.I)
_ARCHIVE = re.compile(r"\b(?:rewind|throwback|classic|flashback|last year|last season|archives?|replay|retrospective)\b", re.I)
_EXCLUDE = re.compile(r"\b(?:preview|promo|trailer|preseason|predictions?|bad beats|picks|winners|interview|odds)\b", re.I)
_LEAGUE_TAG = re.compile(r"\b(" + "|".join(LEAGUES) + r")\b", re.I)

_WATCH = "https://www.youtube.com/watch?v="
_WEEK = re.compile(r"\bweek\s+(1[0-8]|[1-9])\b", re.I)
_EASTERN = ZoneInfo("America/New_York")
_PACIFIC = ZoneInfo("America/Los_Angeles")


def _timestamp(text):
    if not isinstance(text, str):
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.timestamp() if dt.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _series(league, title):
    """A program name by itself, a player clip or a promo is insufficient."""
    if not isinstance(title, str):
        return None
    title = " ".join(title.replace("’", "'").split())
    if league in FEEDS:
        if _EXCLUDE.search(title) or _ARCHIVE.search(title):
            return None
        return extra_series(league, title)
    if (league in ("ESPN", "NFL") and _SVP_TITLE.search(title)
            and not _EXCLUDE.search(title) and not _ARCHIVE.search(title)):
        return _SVP, None
    if league == "ESPN":
        return None
    if league == "NBA":
        found = re.fullmatch(r"NBA(?:'s)? Nightly Recap\s*[|:·-]\s*([a-z]+ \d{1,2}, \d{4})",
                             title, re.I)
        if found:
            try:
                return _NIGHTLY, datetime.strptime(found[1], "%B %d, %Y").date()
            except ValueError:
                pass
    elif league == "NFL":
        weeks = _WEEK.findall(title)
        if len(weeks) != 1 or re.search(r"\b(preview|predictions?|promo|trailer|preseason)\b", title, re.I):
            return None
        if re.search(r"\bNFL Prime\s*Time\s*$", title, re.I) and re.match(r"NFL Week\b", title, re.I):
            return _PRIME, int(weeks[0])
        if re.match(r"Boomer's 3 Fastest Minutes\b", title, re.I):
            return _FAST, int(weeks[0])
    return None


def _seed(row):
    if not isinstance(row, dict) or row.get("league") not in ("NFL", "NBA"):
        return False
    league = row["league"]
    info = _series(league, row.get("title"))
    target = _day(row.get("gameDate"))
    if row.get("channelId") in (ESPN, _CHANNELS["NFL"]) and league == "NFL" and row.get("program") == _SVP:
        info = _series("ESPN", row.get("title"))
        weeks = _WEEK.findall(row.get("title") or "")
        if info and len(weeks) == 1:
            info = _SVP, int(weeks[0])
    # The human-curated seed has concise titles independent of uploader wording.
    if league == "NFL" and isinstance(row.get("title"), str):
        normalized = re.fullmatch(r"(NFL PrimeTime|Chris Berman) · Week (1[0-8]|[1-9]) · (\d{4})", row["title"])
        if normalized and int(normalized[3]) == row.get("season"):
            info = (_PRIME if normalized[1] == _PRIME else _FAST, int(normalized[2]))
    if (not info or row.get("program") != info[0] or not target
            or row.get("channelId") not in ((ESPN, _CHANNELS["NFL"]) if info[0] == _SVP else (_CHANNELS[league],)) or not isinstance(row.get("id"), str)
            or not _VIDEO.fullmatch(row["id"])):
        return False
    if league == "NBA":
        return target == info[1]
    first, last = _day(row.get("firstDate")), _day(row.get("lastDate"))
    return (row.get("week") == info[1] and row.get("season") == target.year - (target.month == 1)
            and (("firstDate" not in row and "lastDate" not in row)
                 or first and last and first <= target <= last and 0 <= (last - first).days <= 6))


def _nfl_opener(day):
    # Use the same Thursday after Labor Day as server._nfl_regular_week_for_date.
    sept = day.replace(year=day.year - (day.month == 1), month=9, day=1)
    return sept + timedelta(days=(-sept.weekday()) % 7 + 3)


def _svp(row, snippet, release, seed=None):
    # Date authority comes from the program's week or a written game day.
    # Upload time alone cannot identify the slate in a replay or rebroadcast.
    header = snippet["title"] + " " + (snippet.get("description") or "").split("0:00")[0][:480]
    if _ARCHIVE.search(header):
        return False
    tags = {s.upper() for s in _LEAGUE_TAG.findall(header)}
    weeks = set(_WEEK.findall(header))
    try:
        dates = {_day(token) or datetime.strptime(token, "%B %d, %Y").date()
                 for token in _SVP_DAY.findall(header)}
    except ValueError:
        return False
    if len(dates) > 1:
        return False
    nfl_feed = row["channelId"] == _CHANNELS["NFL"]
    pinned = PINNED_DAYS.get(row["id"])
    if pinned and row["channelId"] == ESPN and not tags and not dates and not weeks:
        if pinned[1].lower() not in (snippet.get("description") or "").lower():
            return False
        dates, tags = {_day(pinned[0])}, {"NFL"}
    if nfl_feed:
        if tags - {"NFL"}:
            return False
        tags = {"NFL"}
    if tags == {"NFL"}:
        if dates:
            # A publisher game date narrows the schedule to one day. Neither
            # another week nor a pinned date can silently override that date.
            day = dates.pop()
            if (not 0 <= (release - day).days <= 1
                    or (seed and seed.get("gameDate") != day.isoformat())
                    or re.search(r"\b(?:week|20\d\d)\b", _WEEK.sub("", _SVP_DAY.sub("", header)), re.I)):
                return False
            start = _nfl_opener(day)
            week = 1 + (day - start).days // 7
            if not 1 <= week <= 18 or (weeks and weeks != {str(week)}):
                return False
            row.update(league="NFL", period="week", season=start.year, week=week,
                       gameDate=day.isoformat(), firstDate=day.isoformat(), lastDate=day.isoformat(),
                       source="NFL on ESPN" if nfl_feed else "ESPN")
            return True
        if nfl_feed and not weeks:
            # The official NFL feed also publishes overnight shows without
            # week numbers. Use a curated game day, or require corroboration
            # by multiple matchups on the same final slate below.
            if seed and seed.get("program")==_SVP and seed.get("channelId")==row["channelId"]:
                day = _day(seed["gameDate"])
                if not 0 <= (release - day).days <= 1:
                    return False
                row.update(league="NFL", period="week", week=seed["week"], season=seed["season"],
                           gameDate=day.isoformat(), firstDate=day.isoformat(), lastDate=day.isoformat(),
                           source="NFL on ESPN")
                return True
            if (release.month not in (9, 10, 11, 12, 1)
                    or re.search(r"\b(?:week|20\d\d)\b", header, re.I)):
                return False
            start = _nfl_opener(release)
            week = 1 + (release - start).days // 7
            if not 1 <= week <= 18:
                return False
            row.update(league="NFL",period="week",season=start.year,week=week,
                       gameDate=release.isoformat(),firstDate=(release - timedelta(days=1)).isoformat(),
                       lastDate=release.isoformat(),requireSlate=True,source="NFL on ESPN")
            return True
        if len(weeks) != 1 or release.month not in (9, 10, 11, 12, 1):
            return False
        opener, week = _nfl_opener(release), int(weeks.pop())
        start = opener + timedelta(weeks=week - 1)
        if not 0 <= (release - start).days <= 8:
            return False
        last = min(release, start + timedelta(days=6))
        row.update(league="NFL", gameDate=last.isoformat(), firstDate=start.isoformat(),
                   lastDate=last.isoformat(), week=week, season=opener.year, period="week")
    else:
        if len(dates) != 1 or not tags or 'NFL' in tags:
            return False
        date = dates.pop()
        if not 0 <= (release - date).days <= 3:
            return False
        row.update(league=next(iter(tags)) if len(tags)==1 else "ALL", leagues=sorted(tags),
                   gameDate=date.isoformat(), period="day")
    row['source'] = 'ESPN' if row['channelId'] == ESPN else 'NFL on ESPN'
    return True


def _metadata(item, league, now, ref=None, seed=None):
    """Retain normalized public data only, including chapter boundaries, never prose."""
    snippet = item.get("snippet") or {}
    status, details = item.get("status") or {}, item.get("contentDetails") or {}
    region = details.get("regionRestriction", {})
    silver = (ref and ref.get("channelId") in SILVER_CHANNELS.get(league, ()) and
              ref.get("id") == item.get("id") and ref.get("league") == league and
              ref.get("title") == snippet.get("title") and ref.get("channelId") == snippet.get("channelId"))
    if ((not silver and (league not in _UPLOADS or snippet.get("channelId") != _UPLOADS[league])) or status.get("privacyStatus") != "public"
            or status.get("uploadStatus") != "processed" or snippet.get("liveBroadcastContent", "none") != "none"
            or not isinstance(region, dict) or set(region) - {"allowed", "blocked"}
            or not all(isinstance(v, list) for v in region.values())
            or ("allowed" in region and "US" not in region["allowed"])
            or "US" in region.get("blocked", []) or (details.get("contentRating") or {}).get("ytRating")):
        return None
    info = _series(league, snippet.get("title"))
    if silver and info and info[0] in SINGLE_PROGRAMS:
        return None  # A conflicting collection reference cannot prove a single game.
    if silver and not info:
        info = (league + (" weekly recap" if ref["period"] == "week" else " daily recap"), None)
    published = _timestamp(snippet.get("publishedAt"))
    duration = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", details.get("duration", ""))
    if not info or published is None or published > now or not duration:
        return None
    h, m, s = (int(x or 0) for x in duration.groups())
    seconds = h * 3600 + m * 60 + s
    if not seconds:
        return None
    release = datetime.fromtimestamp(published, _EASTERN).date()
    description = snippet.get("description") or ""
    if not isinstance(description, str):
        return None
    markers = parse_chapters(program_markers(league, description))
    row = dict(id=item["id"], channelId=snippet["channelId"], title=snippet["title"],
               feed=league, signals=signals(snippet),
               league=league, program=info[0], durationSeconds=seconds,
               embeddable=status.get("embeddable") is True and not region,
               deviceEligible=status.get("embeddable") is True,
               embedBlocked=status.get("embeddable") is False,
               publishedAt=snippet["publishedAt"])
    if info[0] == _SVP:
        if not _svp(row, snippet, release, seed):
            return None
    elif silver:
        day = _day(ref["gameDate"])
        if (not day or not 0 <= (release-day).days <= 3 or
                ref["period"]=="week" and (ref.get("week") not in range(1,19) or not ref.get("season"))):
            return None
        if info[0] == _NIGHTLY and info[1] != day:
            return None
        if info[0] in (_PRIME, _FAST) and info[1] != ref.get("week"):
            return None
        row.update({k:ref[k] for k in ("gameDate","period","firstDate","lastDate","season","week") if k in ref})
        row.update(silver=True,source=("NFL on ESPN" if snippet["channelId"] == _CHANNELS["NFL"] else
                                       "NBC Sports" if snippet["channelId"] == "UCqZQlzSHbVJrwrn5XvzrzcA" else league))
    elif league in FEEDS:
        _, row["league"], row["source"], _ = FEEDS[league]
        if row["signals"]["negative"] or _ARCHIVE.search(description.split("0:00")[0][:480]):
            return None
        if league in PROGRAM_FEEDS:
            if not program_metadata(row, info, release, description, markers):
                return None
        elif info[0] == GAMEDAY:
            if len(markers) < 2 or release.month not in (9, 10, 11, 12, 1):
                return None
            opener = _nfl_opener(release)
            start = opener + timedelta(weeks=info[1]-1)
            if not 0 <= (release-start).days <= 8:
                return None
            last = min(release, start+timedelta(days=6))
            row.update(week=info[1], season=opener.year, period="week", gameDate=last.isoformat(),
                       firstDate=start.isoformat(), lastDate=last.isoformat())
        elif info[0] == GOLAZO:
            if len(markers)<2:
                return None
            row.update(period="week", requireScore=True, gameDate=release.isoformat(),
                       firstDate=(release-timedelta(days=4)).isoformat(), lastDate=release.isoformat())
        elif not single_game(row, info, release, description, markers):
            return None
    elif league == "NBA":
        if not 0 <= (release - info[1]).days <= 3:
            return None
        row.update(gameDate=info[1].isoformat())
    else:
        if release.month not in (9, 10, 11, 12, 1):
            return None
        row.update(gameDate=release.isoformat(), season=release.year - (release.month == 1), week=info[1])
    if info[0] == _SVP and len(markers)<2:
        return None  # Interviews and unrelated shows cannot become SVP packages.
    row["description"] = "\n".join(f"{t//3600}:{t//60%60:02}:{t%60:02} {label}"
                                   for t, label in markers) if info[0] != _FAST else ""
    return row


_PLAYBACK_REASONS = {
    "eligible": "publisher_allows_embed", "device": "check_on_device",
    "blocked": "embedding_disabled", "revoked": "review_revoked",
    "unknown": "no_current_permission", "stale": "permission_expired",
}


def _playback(checked, permission, now, revoked):
    """Return permission to try the official player, independent of Gold evidence."""
    if checked is None or checked > now:
        checked = None
        if permission != "blocked":
            permission = "unknown"
    elif now >= checked + _DAY and permission in ("eligible", "device"):
        permission = "stale"
    if revoked:
        permission = "revoked"
    return dict(status=permission, reason=_PLAYBACK_REASONS[permission],
                checkedAt=datetime.fromtimestamp(checked, timezone.utc).isoformat() if checked is not None else None,
                expiresAt=datetime.fromtimestamp(checked + _DAY, timezone.utc).isoformat() if checked is not None else None)


def _stream_review(episode, evidence):
    # A native replacement may keep the same catalog ID. It must be reviewed again.
    if (episode.get("provider")=="MLB" and (evidence.get("mediaUrl")!=episode["mediaUrl"]
            or evidence.get("durationSeconds")!=episode["durationSeconds"])):
        return {"revoked": evidence.get("revoked")}
    return evidence


def _approval(entry, owner_until, now, chapter=False):
    reviewed_at = _timestamp(entry.get("checkedAt"))
    current = (not entry.get("revoked") and reviewed_at is not None
               and reviewed_at <= now < reviewed_at + 7 * _DAY)
    commentary = (chapter and current and all(entry.get(k) is True
                  for k in ("narration", "gameFootage", "outcome")))
    allowed = bool(current and (not chapter or commentary) and entry.get("playedThrough") is True
                   and now < owner_until)
    result = dict(verifiedPlayable=allowed)
    if allowed:
        expiry = min(owner_until, reviewed_at + 7 * _DAY)
        result["verifiedUntil"] = datetime.fromtimestamp(expiry, timezone.utc).isoformat()
    if chapter:
        result["narrationVerified"] = commentary
    return result


def _read(path, default):
    try:
        with path.open(encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return default


class HostedRoundups:
    """Poll in one daemon. A viewer request never triggers discovery or catalog work."""

    def __init__(self, state_dir, seed_path, *, load_events, fetch, can_poll, reviews_path, can_project=None,
                 load_silver=None, discover_programs=False, fastcast=None, quality=None):
        self._quality = quality
        self._fastcast = fastcast
        self._path = Path(state_dir) / "cache" / "hosted_roundups.json"
        self._seed_path, self._reviews_path = Path(seed_path), Path(reviews_path)
        self._fetch, self._events, self._can_poll = fetch, load_events, can_poll
        self._load_silver = load_silver
        self._discover_programs = discover_programs
        self._cache = None
        self._lock = threading.Lock()
        self._snapshot = (False, (), {})
        self._status = dict(callsToday=0, lastSuccessAt=0, failures=0, paused=True)
        self._next_projection = 0
        self._can_project = can_project or can_poll
        self._schedule_windows = ()
        self._scores_changed = threading.Event()

    def scores_changed(self, day, league):
        """Coalesce score corrections without pulling the provider poll forward."""
        if self._fastcast:
            self._fastcast.scores_changed(day, league)
        if any(league == lg and start <= day <= end for start, end, lg in self._schedule_windows):
            self._scores_changed.set()

    def _save(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self._path.parent, mode="w", encoding="utf-8",
                                         delete=False) as tmp:
            try:
                json.dump(self._cache, tmp, separators=(",", ":"))
                tmp.close()
                os.replace(tmp.name, self._path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)

    def _request(self, endpoint, **params):
        if not self._can_poll():
            raise InterruptedError
        cache = self._cache
        if cache["calls"] >= _DAILY_CALLS:
            raise InterruptedError
        cache["calls"] += 1
        response = self._fetch(endpoint, params)
        if not isinstance(response, dict) or "error" in response or not isinstance(response.get("items"), list):
            raise ValueError("Invalid YouTube response")
        return response

    def _playlist(self, feed, playlist, token=None):
        page = self._request("playlistItems", part="snippet,contentDetails",
                             playlistId=playlist, maxResults=50, **({"pageToken": token} if token else {}))
        ids = {}
        singles = 0
        for item in page["items"][:50]:
            snippet = item.get("snippet") or {}
            vid = (item.get("contentDetails") or {}).get("videoId")
            if not isinstance(vid, str) or not _VIDEO.fullmatch(vid) or vid in ids:
                continue
            info = _series(feed, snippet.get("title"))
            if not info:
                continue
            if info[0] in SINGLE_PROGRAMS:
                if singles >= 3:
                    continue
                singles += 1
            ids[vid] = feed
        following = page.get("nextPageToken")
        if not isinstance(following, str) or not _PAGE_TOKEN.fullmatch(following) or following == token:
            following = None
        return ids, following

    def _latest_feeds(self, uploads):
        """Check core feeds every 1–2 polls. Leave room for older episodes."""
        if len(uploads) <= 3:
            return list(uploads)
        core = [feed for feed in uploads if feed in _CHANNELS or feed == "ESPN"]
        other = [feed for feed in uploads if feed not in core]
        turn = self._cache.get("playlistPass", 0)
        self._cache["playlistPass"] = turn + 1
        if not turn:
            return (core + other)[:3]
        if len(core) == 3:
            core.pop(turn % 3)
        if turn % 3 or not core:
            i = self._cache.get("secondaryPass", 0)
            core.append(other[i % len(other)])
            self._cache["secondaryPass"] = i + 1
        return core

    def _poll(self, now):
        cache = self._cache
        uploads = cache.get("uploads")
        sources = self._sources
        if not uploads or cache.get("channelMap") != sources or now - cache.get("channelsAt", 0) >= 7 * _DAY:
            channels = self._request("channels", part="contentDetails", id=",".join(sources.values()),
                                     maxResults=50)["items"]
            found = {x["id"]: x.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
                     for x in channels if x.get("id")}
            uploads = {feed: found[channel] for feed, channel in sources.items() if found.get(channel)}
            if not uploads:
                raise ValueError("Missing official uploads")
            cache.update(uploads=uploads, channelMap=dict(sources), checkedSourceMap=dict(sources), channelsAt=now)
            cache["archive"] = {feed: state for feed, state in cache.get("archive", {}).items()
                                if uploads.get(feed) == state["playlist"]}
        videos = cache["videos"]
        wanted = {vid: "ESPN" if ep["channelId"] == ESPN else ep["league"]
                  for vid, ep in self._seeds.items()}
        if self._discover_programs:
            wanted.update(DISCOVERY_IDS)
        references = {}
        if self._load_silver:
            try:
                references = {r["id"]: r for r in self._load_silver(cache["day"])[:12]}
                cache["silverError"] = False
            except Exception:
                cache["silverError"] = True
            for vid, ref in references.items():
                if _VIDEO.fullmatch(vid):
                    wanted.setdefault(vid,ref["league"])
            cache["silverCandidates"] = len(references)
        cursors = cache.setdefault("archive", {})
        for feed in self._latest_feeds(uploads):
            playlist = uploads[feed]
            ids, token = self._playlist(feed, playlist)
            for vid in ids:
                wanted.setdefault(vid, feed)
            # A new scan starts on the next poll. Refreshing page one must not
            # reset the progress made through a busy channel's older uploads.
            state = cursors.get(feed, {})
            if not token:
                cursors.pop(feed, None)
            elif state.get("playlist") != playlist or now >= state.get("expires", 0):
                cursors[feed] = dict(playlist=playlist, token=token, depth=1,
                                     next=now + _POLL, expires=now + 7 * _DAY)
        recent = set(wanted)
        # Revalidate older episodes even after they leave the latest uploads page.
        for vid, saved in videos.items():
            if saved.get("row"):
                row = saved["row"]
                feed = row.get("feed") or ("ESPN" if row["channelId"] == ESPN else row["league"])
                wanted.setdefault(vid, feed)
        due = [vid for vid in wanted if vid not in videos or not 0 <= now - videos[vid]["at"] < 12 * 3600]
        due.sort(key=lambda vid: videos.get(vid, {}).get("at", 0))
        self._check(due[:50], wanted, references, recent, now)
        if len(due) <= 50:
            self._backfill(uploads, wanted, now)

    def _check(self, batch, wanted, references, recent, now):
        if not batch:
            return
        cache = self._cache
        videos = cache["videos"]
        details = self._request("videos", part="snippet,contentDetails,status", id=",".join(batch))["items"]
        by_id = {item["id"]: item for item in details}
        checked = {}
        for vid in batch:
            seed = self._seeds.get(vid)
            row = _metadata(by_id[vid], wanted[vid], now, references.get(vid), seed) if vid in by_id else None
            if seed and row:
                if (row["program"] != seed["program"] or row["channelId"] != seed["channelId"]
                        or row.get("week") != seed.get("week")
                        or row.get("season") != seed.get("season")
                        or (row["league"] == "NBA" and row["gameDate"] != seed["gameDate"])):
                    row = None
                else:
                    row.update({key: seed[key] for key in ("gameDate", "firstDate", "lastDate") if key in seed})
            # Missing and private IDs deliberately supersede their local seed.
            checked[vid] = dict(at=now, row=row,
                                archived=vid not in recent and videos.get(vid, {}).get("archived", True))
        videos.update(checked)
        # Local IDs only. Never revert to a stale seed after its first API observation.
        cache["observedSeeds"] = sorted((set(cache.get("observedSeeds", [])) | set(batch)) & self._seeds.keys())

    def _backfill(self, uploads, wanted, now):
        """Spend spare calls on one older page. The recent poll already succeeded."""
        cache = self._cache
        # Reserve one playlist pass and one metadata batch for every remaining
        # hourly poll. Pacific midnight varies across daylight saving changes.
        tomorrow = datetime.fromtimestamp(now, _PACIFIC).date() + timedelta(days=1)
        midnight = datetime.combine(tomorrow, datetime.min.time(), _PACIFIC).timestamp()
        polls_left = max(0, int((midnight - now - 1) // _POLL))
        reserve = polls_left * (min(3, len(uploads)) + 1)
        if len(uploads) > 3:
            reserve -= polls_left // 3  # one fewer secondary page every three polls
        if cache["channelsAt"] + 7 * _DAY < midnight:
            reserve += 1
        if (cache.get("archiveCalls", 0) + 2 > _ARCHIVE_CALLS or
                cache["calls"] + 2 + reserve > _DAILY_CALLS):
            return
        eligible = [(feed, state) for feed, state in cache["archive"].items()
                    if uploads.get(feed) == state["playlist"] and state.get("token")
                    and state["next"] <= now < state["expires"]]
        if not eligible:
            return
        feed, state = min(eligible, key=lambda pair: pair[1]["next"])
        before = cache["calls"]
        try:
            ids, following = self._playlist(feed, uploads[feed], state["token"])
            # Only new IDs need a second metadata batch. The ordinary poll owns
            # rechecks for known shows and reviewed seeds, including revocations.
            batch = [vid for vid in ids if vid not in wanted
                     and now - cache["videos"].get(vid, {}).get("at", 0) >= 12 * 3600]
            self._check(batch, ids, {}, set(), now)
            state.update(depth=state["depth"] + 1, failures=0, next=now + _POLL,
                         expires=now + 7 * _DAY, token=following)
            if not following or state["depth"] >= _ARCHIVE_PAGES:
                state.update(token=None, expires=now + _DAY)
            cache["archivePages"] = cache.get("archivePages", 0) + 1
        except InterruptedError:
            pass  # Pressure or shutdown. Leave this page uncommitted.
        except Exception as exc:
            failures = state.get("failures", 0) + 1
            retry = max(now + _POLL * 2 ** failures, getattr(exc, "retry_at", 0) or 0)
            state.update(failures=failures, next=retry, expires=max(state["expires"], retry))
            if failures >= 3:  # Expired token. Restart from a fresh first page after backoff.
                state.update(token=None, expires=retry)
        finally:
            cache["archiveCalls"] = cache.get("archiveCalls", 0) + cache["calls"] - before

    def _project(self, now, events):
        videos = self._cache["videos"]
        records = []
        pending = []
        for vid in dict.fromkeys([*self._seeds, *videos]):
            entry = videos.get(vid, {})
            if not entry and (vid in self._cache.get("observedSeeds", []) or self._seeds.get(vid, {}).get("requireProvider")):
                continue
            row = entry.get("row", self._seeds.get(vid))
            if not row or (entry and not 0 <= now - entry["at"] < 7 * _DAY):
                continue
            league = row["league"]
            target = _day(row["gameDate"])
            first = row.get("firstDate") or (target - timedelta(days=6 if league == "NFL" else 0)).isoformat()
            last = row.get("lastDate") or row["gameDate"]
            for lg in (row.get("leagues") or [league]):
                key = (first, last, lg)
                pending.append((vid, row, entry, key))

        # Share one bounded catalog query across nearby episode dates. The loader
        # intentionally declines partial schedules, so keep groups under 14 days.
        targets = {key for vid, row, _, key in pending if row["program"] != _FAST or vid not in self._seeds}
        self._schedule_windows = tuple(targets)
        for league in LEAGUES:
            windows = sorted(k for k in targets if k[2] == league and events.get(k) is None)
            while windows:
                start = windows[0][0]
                group = [windows.pop(0)]
                while windows and (_day(windows[0][1]) - _day(start)).days < 14:
                    group.append(windows.pop(0))
                try:
                    rows = self._events(start, max(k[1] for k in group), league)
                    for key in group:
                        events[key] = [r for r in rows if r.get("league") == league
                                       and key[0] <= r.get("date", "") <= key[1]]
                except Exception:
                    for key in group:
                        events[key] = []
        for vid, row, entry, key in pending:
            first, last, league = key
            rows = events.get(key) or []
            item = dict(row, league=league)
            windows = None
            if league == "NFL" and row.get("week") is not None:
                season, week = row["season"], row["week"]
                trusted = "firstDate" in row and "lastDate" in row
                rows = [r for r in rows if (r.get("season") == season or trusted and r.get("season") is None)
                        and (r.get("week") == week or trusted and r.get("week") is None)]
                windows = {(season, week): (first, last)}
                item.pop("gameDate")
            if not any(r.get("completed") is True for r in rows) and vid not in self._seeds:
                continue
            chapters = []
            if row["program"] != _FAST:
                by_key = {r.get("canonicalEventKey"): r for r in rows}
                item["_markers"] = parse_chapters(item.get("description"))
                for found in chapter_candidates(item, rows, nfl_windows=windows):
                    game = by_key[found["canonicalEventKey"]]
                    if game.get("completed") is True and game.get("eventId") and game["date"] == found["date"]:
                        chapters.append(dict(found, eventId=game["eventId"], away=game["away"], home=game["home"],
                                             **classify(item, found)))
            if row.get("requireSlate") and (len(chapters)<2 or len({c["date"] for c in chapters}) != 1):
                continue
            if (row["program"] in (_SVP, GAMEDAY, GOLAZO, CBS_RECAP) or row.get("standalone")) and not chapters:
                continue
            timestamp = _timestamp(row.get("publishedAt"))
            published = (datetime.fromtimestamp(timestamp, _EASTERN).date().isoformat() if timestamp
                         else row.get("publishedAt") or row["gameDate"])
            episode = dict(youtubeId=vid, channelId=row["channelId"], durationSeconds=row.get("durationSeconds"),
                           standalone=bool(row.get("standalone")),
                           title=row["title"], program=row["program"], league=row["league"],
                           source=row.get("source") or ("ESPN" if row["channelId"] == ESPN else _SOURCE[league]),
                           silver=bool(row.get("silver")), destination="YouTube", date=row["gameDate"],
                           publishedDate=published, period=row.get("period") or ("week" if league == "NFL" else "day"), url=_WATCH + vid)
            owner_until = 0
            # Carry the existing batched videos.list observation into the snapshot.
            # A seed is a discovery hint, never affirmative embedding permission.
            episode["_checked"] = entry.get("at")
            episode["_permission"] = "unknown"
            if self._seeds.get(vid, {}).get("embedBlocked") or row.get("embedBlocked"):
                episode["_permission"] = "blocked"
            elif entry:
                if row.get("embeddable") is True:
                    owner_until = entry["at"] + _DAY
                    episode["_permission"] = "eligible"
                elif row.get("deviceEligible") is True:
                    episode["_permission"] = "device"
                # In allowed regions the official player still has to accept
                # this device. Never grant a global approval for a limited embed.
                if owner_until or row.get("deviceEligible") is True:
                    episode["_reviewExpiry"] = entry["at"] + _DAY
            records.append((episode, chapters, owner_until, entry["at"] + 7 * _DAY if entry else None))
        # A mixed episode is shown once. Discard any segment that matches
        # multiple sports rather than breaking the tie by scan order.
        unique = {}
        for record in records:
            vid = record[0]["youtubeId"]
            if vid in unique:
                unique[vid][1].extend(record[1])
            else:
                unique[vid] = record
        for ep, chapters, _, _ in unique.values():
            if ep["league"] == "ALL":
                from collections import Counter
                counts = Counter(c["startSeconds"] for c in chapters)
                chapters[:] = sorted((c for c in chapters if counts[c["startSeconds"]]==1),
                                     key=lambda c:c["startSeconds"])
        return sorted(unique.values(), key=lambda row: row[0]["date"], reverse=True)

    def refresh(self):
        """Run one bounded iteration. Provider backoff survives a restart."""
        if not self._lock.acquire(blocking=False):
            return
        try:
            self._refresh()
        finally:
            self._lock.release()

    def _refresh(self):
        now = time.time()
        ready, records, _ = self._snapshot
        # Re-read operator revocations even during quota or playback pauses.
        try:
            reviews = _read(self._reviews_path, {})
            if not isinstance(reviews, dict):
                reviews = None
        except (OSError, ValueError):
            reviews = None
        self._snapshot = ready, records, reviews
        if self._cache is None:
            seeds = _read(self._seed_path, [])
            self._seeds = {row["id"]: row for row in seeds[:12] if _seed(row)}
            self._sources = _UPLOADS if self._discover_programs or self._load_silver or any(
                ep["channelId"] == ESPN for ep in self._seeds.values()) else _CHANNELS
            try:
                saved = _read(self._path, {})
                if not isinstance(saved, dict) or saved.get("version") != 1:
                    saved = {}
            except (OSError, ValueError):
                saved = {}
            self._cache = dict({"version": 1, "videos": {}}, **saved)
        cache = self._cache
        # On upgrade, discover new playlists at the next safe opportunity.
        # Preserve outstanding throttles, negative availability and daily usage.
        if (cache.get("uploads") and cache.get("channelMap") != self._sources
                and not cache.get("failures") and cache.get("checkedSourceMap") != self._sources):
            cache.update(next=0, checkedSourceMap=dict(self._sources))
        if (not cache.get("failures") and not cache.get("checkedNflSvp")
                and any(ep.get("requireProvider") and vid not in cache["videos"] for vid,ep in self._seeds.items())):
            cache.update(next=0, checkedNflSvp=True)
        # Look up newly added archive IDs once, even after a rolling deploy.
        # Keep the daily counter, permission checks and any retry delay intact.
        if (self._discover_programs and not cache.get("failures") and
                not cache.get("checkedRecapArchive") and cache.get("videos") and
                any(vid not in cache["videos"] for vid in DISCOVERY_IDS)):
            cache.update(next=0,checkedRecapArchive=True)
        events = {}
        if not ready:
            self._snapshot = True, self._project(now, events), reviews
            self._next_projection = now + _POLL
        today = datetime.fromtimestamp(now, _PACIFIC).date().isoformat()
        if cache.get("day") != today:
            cache.update(day=today, calls=0, archiveCalls=0, archivePages=0)
        allowed = self._can_poll()
        dirty = False
        changed = False
        if allowed and cache["calls"] < _DAILY_CALLS and now >= cache.get("next", 0):
            dirty = True
            try:
                self._poll(now)
                cache.update(next=now + _POLL, failures=0, lastSuccessAt=now)
                changed = True
            except InterruptedError:
                cache.update(next=now + 120)
                allowed = False
            except Exception as exc:
                failures = min(6, cache.get("failures", 0) + 1)
                retry = max(now + min(_POLL, 120 * 2 ** (failures - 1)), getattr(exc, "retry_at", 0) or 0)
                cache.update(next=retry, failures=failures)
        videos = cache["videos"]
        if now - cache.get("channelsAt", now) >= 14 * _DAY and cache.pop("uploads", None):
            dirty = True
        # Bound both provider data lifetime and event queries as the season progresses.
        retained = sorted(videos, key=lambda vid: (vid in self._seeds,
                           (videos[vid].get("row") or {}).get("gameDate", "")), reverse=True)
        # Keep recent and historical rows in separate pools. A backlog cannot
        # evict the current slate, and a busy week cannot evict every old show.
        pools = {False: [], True: []}
        for vid in retained:
            archived = bool(videos[vid].get("archived")) and vid not in self._seeds
            if now - videos[vid]["at"] >= 14 * _DAY:
                del videos[vid]
                dirty = True
            # Fixed discovery IDs share the metadata batch and expiry rules.
            # Keep their small, bounded set out of both rotating pools so an
            # upgrade cannot crowd out today's uploads or cause repeat misses.
            elif not (self._discover_programs and vid in DISCOVERY_IDS):
                pools[archived].append(vid)
        for archived, pool in pools.items():
            # Keep up to eight recent singles competitive with full shows.
            # Extra singles can fill unoccupied slots.
            singles = [vid for vid in pool if (videos[vid].get("row") or {}).get("program") in SINGLE_PROGRAMS]
            overflow = set(singles[8:])
            pool.sort(key=lambda vid: (vid not in self._seeds and not videos[vid]["row"], vid in overflow))
            for vid in pool[32 if archived else 40:]:
                del videos[vid]
                dirty = True
        if dirty:
            try:
                self._save()
            except OSError:
                pass  # Keep serving memory snapshots if the volume is unavailable.
        self._status = dict(callsToday=cache["calls"],silverCandidates=cache.get("silverCandidates",0),
                            channelsConfigured=len(self._sources), channelsResolved=len(cache.get("uploads") or {}),
                            archiveCallsToday=cache.get("archiveCalls", 0),
                            archivePagesToday=cache.get("archivePages", 0),
                            archiveEpisodes=sum(bool(v.get("archived") and v.get("row")) for v in videos.values()),
                            archiveFailures=sum(s.get("failures", 0) for s in cache.get("archive", {}).values()),
                            silverError=cache.get("silverError",False), lastSuccessAt=cache.get("lastSuccessAt", 0),
                            failures=cache.get("failures", 0),
                            paused=not allowed or cache["calls"] >= _DAILY_CALLS or bool(cache.get("failures")))
        recheck = self._scores_changed.is_set() or now >= self._next_projection
        if changed or (recheck and self._can_project()):
            # Clear before taking the snapshot so a concurrent change survives
            # for the next pass. This path only re-reads local matchups.
            if self._scores_changed.is_set():
                self._scores_changed.clear()
                events.clear()
            records = self._project(now, events)
            self._next_projection = now + _POLL
            self._snapshot = True, records, reviews

    def run(self):
        if self._quality:
            self._quality.start(lambda: self._snapshot[2] if self._snapshot[0] else None)
        while True:
            try:
                self.refresh()
            except Exception:
                # Avoid propagating provider URLs, keys or raw exceptions to viewers.
                self._status = dict(self._status, paused=True, failures=self._status["failures"] + 1)
            if self._fastcast:
                try:
                    self._fastcast.refresh()
                except Exception:
                    # Failure of one publisher never pauses another.
                    self._status = dict(self._status, fastcastError=True)
                else:
                    self._status.pop("fastcastError", None)
            time.sleep(60)

    def payload(self, day, period="day", league="ALL"):
        anchor = _day(day)
        if ((day and not anchor) or period not in ("day", "week", "game")
                or league not in ("ALL", *LEAGUES) or (period == "game" and not anchor)):
            return dict(ok=False, ready=False, date=day, period=period, episodes=[])
        first = (anchor - timedelta(days=min(6, anchor.toordinal() - 1))).isoformat() if anchor else None
        ready, records, reviews = self._snapshot
        now = time.time()
        status = self._status.copy()
        results = {}
        if self._quality:
            results,status["commentary"] = self._quality.snapshot()
        if self._fastcast:
            if anchor and period in ("day","game") and league in ("ALL","MLB") and hasattr(self._fastcast,"request_date"):
                self._fastcast.request_date(day)
            native, checks = self._fastcast.snapshot()
            status["fastcast"] = checks.copy()
            records = sorted((*records, *native), key=lambda r:r[0]["date"], reverse=True)
        output = []
        for episode, chapters, owner_until, expires in records:
            if reviews is None or expires is not None and now >= expires:
                continue
            if (league != "ALL" and episode["league"] not in ("ALL",league)
                    or period != "game" and episode["period"] != period):
                continue
            if anchor and period == "day" and episode["date"] != day:
                continue
            in_week = period != "week" or not anchor or first <= episode["publishedDate"] <= day
            if not in_week and not any(c["date"] == day for c in chapters):
                continue
            direct = episode.get("provider")=="MLB"
            review = reviews.get(episode["mediaId"] if direct else episode["youtubeId"], {})
            if not isinstance(review, dict) or review.get("disabled"):
                continue
            whole, segments = review.get("episode", {}), review.get("chapters", {})
            if not isinstance(whole, dict) or whole.get("disabled") or not isinstance(segments, dict):
                continue
            original = episode
            episode = episode.copy()
            checked = episode.pop("_checked", None)
            permission = episode.pop("_permission", "unknown")
            revoked = review.get("revoked") or whole.get("revoked")
            episode["playback"] = _playback(checked, permission, now, revoked)
            if direct and episode["playback"]["status"]=="eligible":
                episode["playback"]["reason"] = "publisher_range_verified"
            review_until = episode.pop("_reviewExpiry", 0)
            identity = (dict(provider="MLB", mediaId=episode["mediaId"]) if direct
                        else dict(youtubeId=episode["youtubeId"]))
            if revoked or (checked is not None and now < checked):
                owner_until = review_until = 0
            visible = []
            for chapter in chapters:
                if league != "ALL" and chapter["league"] != league:
                    continue
                if period == "game" and chapter["date"] != day:
                    continue
                key = "{canonicalEventKey}:{startSeconds}:{endSeconds}".format_map(chapter)
                evidence = segments.get(key, {})
                if isinstance(evidence, dict) and not evidence.get("disabled"):
                    evidence = _stream_review(episode, evidence)
                    candidate = dict(chapter, source=episode["source"], destination=episode["destination"],
                                     channelId=episode["channelId"], program=episode["program"],
                                     hostedChapter=True, **identity,
                                     playback=_playback(checked, permission, now, revoked or evidence.get("revoked")),
                                     **_approval({} if revoked else evidence, owner_until, now, chapter=True))
                    t = candidate.pop("_transcript",None)
                    if direct and candidate["playback"]["status"]=="eligible":
                        candidate["playback"]["reason"] = "publisher_range_verified"
                    if now < review_until and not evidence.get("revoked") and not revoked:
                        if "timedEvidence" in evidence:
                            candidate.update(timed_lead(evidence, chapter, episode))
                        candidate["reviewUntil"] = datetime.fromtimestamp(review_until, timezone.utc).isoformat()
                        if (direct and t and key not in segments and owner_until>now and
                                candidate["playback"]["status"]=="eligible"):
                            # Any explicit private decision wins, including a revocation.
                            # Never mark the parent show or another cut of the same game.
                            span=chapter["endSeconds"]-chapter["startSeconds"]
                            passed=transcript_ready(t,span)
                            result=results.get(binding(original,chapter)) if passed and results else None
                            if active_check(result,now):
                                verified=all(result.get(k) is True for k in
                                    ("qualified","video","audio","transcript","through")) and result.get("alignedPlays",0)>=2
                                candidate["quality"]=dict(status="passed" if verified else "review",
                                    video=result["video"],audio=result["audio"],transcript=True,
                                    alignedPlays=result["alignedPlays"],checkedAt=result["at"])
                                if verified:
                                    expiry=min(owner_until,review_until,result["at"]+7*_DAY)
                                    candidate.update(approvalSource="automatic",verifiedPlayable=True,
                                        narrationVerified=True,verifiedUntil=datetime.fromtimestamp(expiry,timezone.utc).isoformat())
                            elif passed:
                                candidate["quality"]=dict(status="awaiting_media",transcript=True)
                            else:
                                candidate["quality"]=dict(status="review",transcript=False)
                    if candidate["verifiedPlayable"] and candidate["narrationVerified"]:
                        candidate["recapTier"] = "gold"
                    visible.append(candidate)
            if (period == "game" or episode["league"] == "ALL" and league != "ALL") and not visible:
                continue
            if not in_week and not any(c["date"] == day for c in visible):
                continue
            if episode.get("standalone") and not visible:
                continue
            output.append(dict(episode, chapters=visible, **_approval(
                {} if episode.get("standalone") else _stream_review(episode, whole), owner_until, now)))
        counts = {kind: dict.fromkeys(_PLAYBACK_REASONS, 0) for kind in ("episodes", "chapters")}
        for item in output:
            counts["episodes"][item["playback"]["status"]] += 1
            for segment in item["chapters"]:
                counts["chapters"][segment["playback"]["status"]] += 1
        if "commentary" in status:
            status["commentary"]["automaticGold"]=sum(c.get("approvalSource")=="automatic"
                for item in output for c in item["chapters"])
        return dict(ok=True, ready=ready, date=day, period=period, episodes=output,
                    status=dict(status, playbackCounts=counts))
