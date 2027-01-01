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

from .gold_chapters import _CHANNELS, _day, chapter_candidates, parse_chapters

_DAY = 86400
_POLL = 3600
_VIDEO = re.compile(r"[\w-]{11}", re.ASCII)
_NIGHTLY = "NBA Nightly Recap"
_PRIME = "NFL PrimeTime"
_FAST = "Boomer’s 3 Fastest Minutes"
_SOURCE = {"NFL": "NFL on ESPN", "NBA": "NBA"}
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
    # The human-curated seed has concise titles independent of uploader wording.
    if league == "NFL" and isinstance(row.get("title"), str):
        normalized = re.fullmatch(r"(NFL PrimeTime|Chris Berman) · Week (1[0-8]|[1-9]) · (\d{4})", row["title"])
        if normalized and int(normalized[3]) == row.get("season"):
            info = (_PRIME if normalized[1] == _PRIME else _FAST, int(normalized[2]))
    if (not info or row.get("program") != info[0] or not target
            or row.get("channelId") != _CHANNELS[league] or not isinstance(row.get("id"), str)
            or not _VIDEO.fullmatch(row["id"])):
        return False
    if league == "NBA":
        return target == info[1]
    first, last = _day(row.get("firstDate")), _day(row.get("lastDate"))
    return (row.get("week") == info[1] and row.get("season") == target.year - (target.month == 1)
            and (("firstDate" not in row and "lastDate" not in row)
                 or first and last and first <= target <= last and 0 <= (last - first).days <= 6))


def _metadata(item, league, now):
    """Retain normalized public data only, including chapter boundaries, never prose."""
    snippet = item.get("snippet") or {}
    status, details = item.get("status") or {}, item.get("contentDetails") or {}
    region = details.get("regionRestriction", {})
    if (snippet.get("channelId") != _CHANNELS[league] or status.get("privacyStatus") != "public"
            or status.get("uploadStatus") != "processed" or snippet.get("liveBroadcastContent", "none") != "none"
            or not isinstance(region, dict) or set(region) - {"allowed", "blocked"}
            or not all(isinstance(v, list) for v in region.values())
            or ("allowed" in region and "US" not in region["allowed"])
            or "US" in region.get("blocked", []) or (details.get("contentRating") or {}).get("ytRating")):
        return None
    info = _series(league, snippet.get("title"))
    published = _timestamp(snippet.get("publishedAt"))
    duration = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", details.get("duration", ""))
    if not info or published is None or published > now or not duration:
        return None
    h, m, s = (int(x or 0) for x in duration.groups())
    seconds = h * 3600 + m * 60 + s
    if not seconds:
        return None
    release = datetime.fromtimestamp(published, _EASTERN).date()
    row = dict(id=item["id"], channelId=snippet["channelId"], title=snippet["title"],
               league=league, program=info[0], durationSeconds=seconds,
               embeddable=status.get("embeddable") is True and not region,
               publishedAt=snippet["publishedAt"])
    if league == "NBA":
        if not 0 <= (release - info[1]).days <= 3:
            return None
        row.update(gameDate=info[1].isoformat())
    else:
        if release.month not in (9, 10, 11, 12, 1):
            return None
        row.update(gameDate=release.isoformat(), season=release.year - (release.month == 1), week=info[1])
    markers = parse_chapters(snippet.get("description"))
    row["description"] = "\n".join(f"{t//3600}:{t//60%60:02}:{t%60:02} {label}"
                                   for t, label in markers) if info[0] != _FAST else ""
    return row


def _approval(entry, owner_until, now, chapter=False):
    reviewed_at = _timestamp(entry.get("checkedAt"))
    current = reviewed_at is not None and reviewed_at <= now < reviewed_at + 7 * _DAY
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

    def __init__(self, state_dir, seed_path, *, load_events, fetch, can_poll, reviews_path, can_project=None):
        self._path = Path(state_dir) / "cache" / "hosted_roundups.json"
        self._seed_path, self._reviews_path = Path(seed_path), Path(reviews_path)
        self._fetch, self._events, self._can_poll = fetch, load_events, can_poll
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
        if cache["calls"] >= 96:
            raise InterruptedError
        cache["calls"] += 1
        response = self._fetch(endpoint, params)
        if not isinstance(response, dict) or "error" in response or not isinstance(response.get("items"), list):
            raise ValueError("Invalid YouTube response")
        return response["items"]

    def _poll(self, now):
        cache = self._cache
        uploads = cache.get("uploads")
        if not uploads or now - cache.get("channelsAt", 0) >= 7 * _DAY:
            channels = self._request("channels", part="contentDetails", id=",".join(_CHANNELS.values()))
            found = {x["id"]: x["contentDetails"]["relatedPlaylists"]["uploads"] for x in channels}
            uploads = {league: found[channel] for league, channel in _CHANNELS.items()}
            if not all(uploads.values()):
                raise ValueError("Missing official uploads")
            cache.update(uploads=uploads, channelsAt=now)
        videos = cache["videos"]
        wanted = {vid: ep["league"] for vid, ep in self._seeds.items()}
        for league, playlist in uploads.items():
            items = self._request("playlistItems", part="snippet,contentDetails",
                                  playlistId=playlist, maxResults=50)
            for item in items[:50]:
                snippet = item.get("snippet") or {}
                vid = (item.get("contentDetails") or {}).get("videoId")
                if isinstance(vid, str) and _VIDEO.fullmatch(vid) and _series(league, snippet.get("title")):
                    wanted.setdefault(vid, league)
        # Revalidate older episodes even after they leave the latest uploads page.
        for vid, saved in videos.items():
            if saved.get("row") and (len(wanted) < 40 or vid in self._seeds):
                wanted.setdefault(vid, saved["row"]["league"])
        due = [vid for vid in wanted if vid not in videos or now - videos[vid]["at"] >= 12 * 3600]
        due.sort(key=lambda vid: videos.get(vid, {}).get("at", 0))
        batch = due[:50]
        if not batch:
            return
        details = self._request("videos", part="snippet,contentDetails,status", id=",".join(batch))
        by_id = {item["id"]: item for item in details}
        checked = {}
        for vid in batch:
            row = _metadata(by_id[vid], wanted[vid], now) if vid in by_id else None
            seed = self._seeds.get(vid)
            if seed and row:
                if (row["program"] != seed["program"] or row.get("week") != seed.get("week")
                        or row.get("season") != seed.get("season")
                        or (row["league"] == "NBA" and row["gameDate"] != seed["gameDate"])):
                    row = None
                else:
                    row.update({key: seed[key] for key in ("gameDate", "firstDate", "lastDate") if key in seed})
            # Missing and private IDs deliberately supersede their local seed.
            checked[vid] = {"at": now, "row": row}
        videos.update(checked)
        # Local IDs only. Never revert to a stale seed after its first API observation.
        cache["observedSeeds"] = sorted((set(cache.get("observedSeeds", [])) | set(batch)) & self._seeds.keys())

    def _project(self, now, events):
        videos = self._cache["videos"]
        records = []
        pending = []
        for vid in dict.fromkeys([*self._seeds, *videos]):
            entry = videos.get(vid, {})
            if not entry and vid in self._cache.get("observedSeeds", []):
                continue
            row = entry.get("row", self._seeds.get(vid))
            if not row or (entry and not 0 <= now - entry["at"] < 7 * _DAY):
                continue
            league = row["league"]
            target = _day(row["gameDate"])
            first = row.get("firstDate") or (target - timedelta(days=6 if league == "NFL" else 0)).isoformat()
            last = row.get("lastDate") or row["gameDate"]
            key = (first, last, league)
            pending.append((vid, row, entry, key))

        # Share one bounded catalog query across nearby episode dates. The loader
        # intentionally declines partial schedules, so keep groups under 14 days.
        targets = {key for vid, row, _, key in pending if row["program"] != _FAST or vid not in self._seeds}
        self._schedule_windows = tuple(targets)
        for league in _SOURCE:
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
            item = dict(row)
            windows = None
            if league == "NFL":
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
                for found in chapter_candidates(item, rows, nfl_windows=windows):
                    game = by_key[found["canonicalEventKey"]]
                    if game.get("completed") is True and game.get("eventId") and game["date"] == found["date"]:
                        chapters.append(dict(found, eventId=game["eventId"], away=game["away"], home=game["home"]))
            timestamp = _timestamp(row.get("publishedAt"))
            published = (datetime.fromtimestamp(timestamp, _EASTERN).date().isoformat() if timestamp
                         else row.get("publishedAt") or row["gameDate"])
            episode = dict(youtubeId=vid, title=row["title"], program=row["program"], league=league,
                           source=_SOURCE[league], destination="YouTube", date=row["gameDate"],
                           publishedDate=published, period="week" if league == "NFL" else "day", url=_WATCH + vid)
            owner_until = 0
            if entry and row.get("embeddable") is True and not self._seeds.get(vid, {}).get("embedBlocked"):
                owner_until = entry["at"] + _DAY
            records.append((episode, chapters, owner_until, entry["at"] + 7 * _DAY if entry else None))
        return sorted(records, key=lambda row: row[0]["date"], reverse=True)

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
            try:
                saved = _read(self._path, {})
                if not isinstance(saved, dict) or saved.get("version") != 1:
                    saved = {}
            except (OSError, ValueError):
                saved = {}
            self._cache = dict({"version": 1, "videos": {}}, **saved)
        cache = self._cache
        events = {}
        if not ready:
            self._snapshot = True, self._project(now, events), reviews
            self._next_projection = now + _POLL
        today = datetime.fromtimestamp(now, _PACIFIC).date().isoformat()
        if cache.get("day") != today:
            cache.update(day=today, calls=0)
        allowed = self._can_poll()
        dirty = False
        changed = False
        if allowed and cache["calls"] < 96 and now >= cache.get("next", 0):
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
        for index, vid in enumerate(retained):
            if index >= 40 or now - videos[vid]["at"] >= 14 * _DAY:
                del videos[vid]
                dirty = True
        if dirty:
            try:
                self._save()
            except OSError:
                pass  # Keep serving memory snapshots if the volume is unavailable.
        self._status = dict(callsToday=cache["calls"], lastSuccessAt=cache.get("lastSuccessAt", 0),
                            failures=cache.get("failures", 0),
                            paused=not allowed or cache["calls"] >= 96 or bool(cache.get("failures")))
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
        while True:
            try:
                self.refresh()
            except Exception:
                # Avoid propagating provider URLs, keys or raw exceptions to viewers.
                self._status = dict(self._status, paused=True, failures=self._status["failures"] + 1)
            time.sleep(60)

    def payload(self, day, period="day", league="ALL"):
        anchor = _day(day)
        if ((day and not anchor) or period not in ("day", "week", "game")
                or league not in ("ALL", "NFL", "NBA") or (period == "game" and not anchor)):
            return dict(ok=False, ready=False, date=day, period=period, episodes=[])
        first = (anchor - timedelta(days=min(6, anchor.toordinal() - 1))).isoformat() if anchor else None
        ready, records, reviews = self._snapshot
        now = time.time()
        output = []
        for episode, chapters, owner_until, expires in records:
            if reviews is None or expires is not None and now >= expires:
                continue
            if (league != "ALL" and episode["league"] != league
                    or period != "game" and episode["period"] != period):
                continue
            if anchor and period == "day" and episode["date"] != day:
                continue
            in_week = period != "week" or not anchor or first <= episode["publishedDate"] <= day
            if not in_week and not any(c["date"] == day for c in chapters):
                continue
            review = reviews.get(episode["youtubeId"], {})
            if not isinstance(review, dict) or review.get("disabled"):
                continue
            whole, segments = review.get("episode", {}), review.get("chapters", {})
            if not isinstance(whole, dict) or whole.get("disabled") or not isinstance(segments, dict):
                continue
            visible = []
            for chapter in chapters:
                if period == "game" and chapter["date"] != day:
                    continue
                key = "{canonicalEventKey}:{startSeconds}:{endSeconds}".format_map(chapter)
                evidence = segments.get(key, {})
                if isinstance(evidence, dict) and not evidence.get("disabled"):
                    candidate = dict(chapter, source=episode["source"], destination="YouTube",
                                     hostedChapter=True, youtubeId=episode["youtubeId"],
                                     **_approval(evidence, owner_until, now, chapter=True))
                    if candidate["verifiedPlayable"] and candidate["narrationVerified"]:
                        candidate["recapTier"] = "gold"
                    visible.append(candidate)
            if period == "game" and not visible:
                continue
            if not in_week and not any(c["date"] == day for c in visible):
                continue
            output.append(dict(episode, chapters=visible, **_approval(whole, owner_until, now)))
            if not day and len(output) >= 12:
                break
        return dict(ok=True, ready=ready, date=day, period=period, episodes=output,
                    status=self._status.copy())
