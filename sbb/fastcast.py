"""Small, independent MLB FastCast poller. Only derived timing hints leave the worker."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import math
from pathlib import Path
import re
import threading
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import fastcast_archive as archive
from .premium_sources import FASTCAST_ARCHIVE, FASTCAST_TOPIC, fastcast_episodes, _CAPTION, _MEDIA

# Club aliases have two purposes. A team outside today's slate must still stop
# the previous segment. A city shared by two teams cannot identify a game.
_CLUBS = ("diamondbacks braves orioles cubs reds guardians rockies tigers astros royals "
          "angels dodgers marlins brewers twins mets yankees athletics phillies pirates "
          "padres giants mariners cardinals rays rangers nationals").split() + [
              "red sox", "white sox", "blue jays"]
_CITIES = {
    "arizona": "diamondbacks", "atlanta": "braves", "baltimore": "orioles", "boston": "red sox",
    "cincinnati": "reds", "cleveland": "guardians", "colorado": "rockies", "detroit": "tigers",
    "houston": "astros", "kansas city": "royals", "miami": "marlins", "milwaukee": "brewers",
    "minnesota": "twins", "philadelphia": "phillies", "pittsburgh": "pirates", "san diego": "padres",
    "san francisco": "giants", "seattle": "mariners", "st. louis": "cardinals", "tampa bay": "rays",
    "texas": "rangers", "toronto": "blue jays", "washington": "nationals", "d-backs": "diamondbacks",
}
_TEAM = re.compile(r"\b(" + "|".join(map(re.escape, _CLUBS+list(_CITIES))) + r")\b", re.I)
_ACTION = re.compile(r"\b(?:swings?|hits?|pitches|hit (?:a|to)|line[ds]?|drive[sn]?|flies|scores?|"
                     r"strikes?|struck|strikeout|ground(?:s|ed| ball)|catches|catch|throws?|"
                     r"singles?|doubles?|triples?|home runs?|homers?|deep|walks?|walk.off|"
                     r"makes (?:it|the play)|takes? the lead|steals?|slams?|base hit)\b", re.I)
_RESULT = re.compile(r"\b(?:w(?:ins?|on)|victory|final score|defeat(?:s|ed)?|walk.off|game over|"
                     r"ball ?game|that (?:ends|does) it|hold on|beat(?:s)?|sweep)\b", re.I)
_CUE = re.compile(r"00:([0-5]\d):([0-5]\d\.\d{3}) --> 00:([0-5]\d):([0-5]\d\.\d{3})")
_STOP = re.compile(r"""[.?!]["']?$""")


def _cues(blob, day, duration):
    if not blob or len(blob)>131072:
        return []
    blocks = re.split(r"\n{2,}", blob.decode("utf-8-sig").replace("\r", "").strip())
    if not blocks[0].startswith("WEBVTT") or len(blocks)>1200:
        return []
    cues = []
    for block in blocks[1:]:
        if block.startswith("NOTE "):
            if "assetName" in block and not re.search(
                    r"\bassetName\s+" + day.replace("-", "") + r"[-_]FASTCAST(?:[-_]|\b)", block):
                return []
            continue
        head, _, words = block.partition("\n")
        clock = _CUE.fullmatch(head)
        if not clock or not words or len(words)>512:
            return []
        start = int(clock[1])*60+float(clock[2])
        end = int(clock[3])*60+float(clock[4])
        # Some publisher tracks contain a one-frame, negative-length
        # cue. Ignore punctuation and single tokens, keep any team as a boundary.
        if -0.04 <= end-start <= 0:
            if not _clubs(words):
                continue
            words, end = "", start+0.001
        if not (0 < end-start <= 30 and end <= duration+1):
            return []
        # A frozen caption can span a transition. Break the run at that
        # point without dropping correctly timed matchups elsewhere.
        if end-start > 12:
            words = ""
        if cues and (start <= cues[-1][0] or start < cues[-1][1]-1):
            return []
        cues.append((start, end, " ".join(words.lower().split())))
    return cues


def _clubs(text):
    return {_CITIES.get(t,t) for t in _TEAM.findall(text.lower())}


def _sentence_bounds(cues, first, last, game):
    """Finish a split phrase without crossing a cut or the next matchup."""
    # Short leads without a confirmed score stay inside the literal mentions.
    if not all(str(game.get(team+"Score", "")).isdigit() for team in ("away","home")):
        return first, last, math.ceil(cues[first][0]), math.floor(cues[last][1])

    for direction in (-1, 1):
        base = i = first if direction == -1 else last
        for _ in range(3):
            j = i + direction
            if not 0 <= j < len(cues):
                break
            left, right = sorted((i, j))
            if (_STOP.search(cues[left][2]) or not cues[j][2] or _clubs(cues[j][2])
                    or not 0 <= cues[right][0]-cues[left][1] <= .4
                    or abs(cues[base][0]-cues[j][0]) > 6
                    or abs(cues[base][1]-cues[j][1]) > 6):
                break
            i = j
            if direction < 0 and (i == 0 or _STOP.search(cues[i-1][2])):
                first = i
                break
            if direction > 0 and _STOP.search(cues[i][2]):
                last = i
                break
    a, b = cues[first][0], cues[last][1]
    # The player consumes integer seconds. Round out only into silence.
    start = math.floor(a) if first and cues[first-1][1] <= math.floor(a)-.15 else math.ceil(a)
    end = math.ceil(b) if last+1 < len(cues) and cues[last+1][0] >= math.ceil(b)+.15 else math.floor(b)
    return first, last, start, end


def caption_candidates(show, blob, events):
    """Return conservative preview windows, never Gold.

    Anchor both ends on mentions of one unique final matchup. Neither the
    next game's first cue nor EOF is an endpoint.
    """
    from .commentary_quality import transcript_evidence

    if not show.get("gameRecap"):
        return []
    day = show["gameDate"]
    try:
        cues = _cues(blob, day, show["durationSeconds"])
    except UnicodeError:
        return []
    games, clubs = {}, defaultdict(list)
    for g in events:
        if g.get("league")!="MLB" or g.get("date")!=day:
            continue
        pair = [_clubs(str(g.get(side) or "")) for side in ("away","home")]
        key = g.get("canonicalEventKey")
        teams = pair[0] | pair[1]
        valid = (len(teams)==2 and all(len(t)==1 for t in pair) and g.get("completed") is True
                 and g.get("eventId") and key=="MLB:"+str(g["eventId"]))
        # Count nonfinal games as possible collisions too (doubleheaders).
        for team in teams:
            clubs[team].append(key if valid else None)
        if valid:
            games[key] = g
    groups, current = [], None
    for i,(start,end,words) in enumerate(cues):
        if not words or i and start-cues[i-1][1]>12:
            current = None
        names = _clubs(words)
        if not names:
            continue
        ids = {clubs[t][0] if len(clubs[t])==1 else None for t in names}
        key = next(iter(ids)) if len(ids)==1 else None
        if not key:
            current = None
            continue
        if current!=key or start-cues[groups[-1][1][-1][0]][1]>65:
            groups.append((key, []))
            current = key
        groups[-1][1].append((i,names))
    counts = Counter(key for key,_ in groups)
    candidates = []
    for key,mentions in groups:
        if counts[key]!=1 or len(mentions)<2 or len(set.union(*(n for _,n in mentions)))!=2:
            continue
        g = games[key]
        first, last, start, end = _sentence_bounds(cues, mentions[0][0], mentions[-1][0], g)
        part = cues[first:last+1]
        if not 12<=end-start<=100 or end>show["durationSeconds"]:
            continue
        if sum(bool(_ACTION.search(text)) for _,_,text in part)<2:
            continue
        candidates.append(dict(canonicalEventKey=key, eventId=g["eventId"], date=day, league="MLB",
                               away=g["away"], home=g["home"], startSeconds=start, endSeconds=end,
                               url=show["url"], lead="transcript", boundarySource="caption-estimate",
                               narrationHint=True, footageHint=False,
                               outcomeHint=bool(_RESULT.search(" ".join(t for _,_,t in part[-6:])))))
        chapter = candidates[-1]
        chapter["_transcript"] = transcript_evidence(cues, g, chapter)
    return candidates


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _read(url):
    video = bool(_MEDIA.fullmatch(url))
    if not (video or url in archive.ARCHIVE.values() or url==FASTCAST_TOPIC or _CAPTION.fullmatch(url)):
        raise ValueError("unrecognized publisher path")
    limit = 4096 if video else 131072 if url.endswith(".vtt") else 2_000_000
    headers = {"User-Agent":"SportsBigBoard/6 (+https://jonathanjoelneptune.github.io/sports-big-board/)"}
    opener = build_opener(_NoRedirect)
    for start in (1_000_000, 2_000_000):
        if video:
            # Some caches serve the entire object despite Range. Close that
            # response without reading a body, then try one independent seek.
            span = f"{start}-{start+limit-1}"
            headers["Range"] = "bytes="+span
        try:
            with opener.open(Request(url, headers=headers), timeout=8) as response:
                if not video:
                    data = response.read(limit+1)
                    if response.status!=200 or len(data)>limit:
                        raise ValueError("invalid metadata response")
                    return data
                if response.status==200:
                    continue
                if (response.status!=206 or response.headers.get_content_type()!="video/mp4" or
                        not re.fullmatch(r"bytes "+span+r"/[1-9]\d{7,}", response.headers.get("Content-Range",""))):
                    raise ValueError("no seekable MP4")
                data = response.read(limit)
                if len(data)!=limit:
                    raise ValueError("truncated range")
                return data
        except TimeoutError:
            if start==2_000_000:
                raise
    raise ValueError("publisher ignored range request")


class FastCast:
    """One background writer. A viewer can prioritize a due page but never start I/O."""
    def __init__(self, load_events, can_poll, fetch=_read, *, state_dir=None):
        self._events, self._allowed, self._fetch = load_events, can_poll, fetch
        self._path = Path(state_dir)/"cache"/"fastcast.json" if state_dir is not None else None
        self._snapshot = ((), dict(episodes=0, captioned=0, candidates=0, failures=0, lastCheck=0))
        self._started = False
        self._next = self._topic_due = self._last_check = 0
        self._rows, self._due, self._captions, self._project_at = {}, {}, {}, {}
        self._errors = set()
        self._lock = threading.Lock()
        self._dirty, self._requested = {}, None

    def snapshot(self):
        with self._lock:
            records, status = self._snapshot
            now = time.time()
            if self._dirty or any(now >= r[3] or now < r[0]["_checked"] for r in records):
                # Don't let a worker or client see a corrected game's old evidence
                # while background work is paused or a recheck is in flight.
                records = tuple((ep, [] if ep["date"] in self._dirty else cc, owner, exp)
                                for ep,cc,owner,exp in records if ep["_checked"] <= now < exp)
                status = dict(status, episodes=len(records), candidates=sum(len(r[1]) for r in records),
                              archiveAvailable=sum(r[0]["date"] in archive.ARCHIVE for r in records))
            return records, status

    def request_date(self, day):
        if day in archive.ARCHIVE:
            with self._lock:
                self._requested = day

    def scores_changed(self,day,league):
        if league == "MLB" and (day in archive.ARCHIVE or day in self._rows):
            with self._lock:
                self._dirty[day] = object()

    def _get(self, url):
        if not self._allowed():
            raise InterruptedError
        return self._fetch(url)

    def _drop(self, day):
        for mapping in (self._rows, self._captions, self._project_at):
            mapping.pop(day, None)

    def _check(self, show, now):
        day = show["gameDate"]
        old = self._rows.get(day)
        if old and old["show"] != show:
            self._drop(day)  # No previous checks survive a replaced stream.
        self._get(show["mediaUrl"])
        captions = b""
        if show["captionUrl"]:
            try:
                captions = self._get(show["captionUrl"])
            except InterruptedError:
                raise
            except Exception:
                # A timeout cannot renew the prior transcript. A new show with
                # seekable video is still useful as a whole Silver program.
                if day in self._rows:
                    raise
        self._rows[day] = dict(show=show, checked=now, chapters=[], schedule=None, captioned=bool(captions))
        self._captions[day] = captions
        self._project_at[day] = 0
        return bool(captions)

    def _topic(self, now, today):
        shows = fastcast_episodes(self._get(FASTCAST_TOPIC), today)
        if not shows:
            raise ValueError("empty FastCast topic")
        # News-only editions do not indicate missing games. Keep new premiere
        # dates separate from the independently rechecked historical series.
        current = [s for s in shows if s["gameRecap"] and s["gameDate"] not in archive.ARCHIVE]
        failed = False
        for show in sorted(current, key=lambda s:s["gameDate"], reverse=True)[:2]:
            try:
                self._check(show, now)
            except InterruptedError:
                raise
            except Exception as exc:
                if self._withdrawn(exc):
                    self._drop(show["gameDate"])
                failed = True
        recent = sorted((d for d in self._rows if d not in archive.ARCHIVE), reverse=True)
        for day in recent[2:]:
            self._drop(day)
        if failed:
            raise ValueError("incomplete premiere checks")

    def _page(self, day, now, today):
        url = archive.ARCHIVE[day]
        shows = [s for s in fastcast_episodes(self._get(url), today)
                 if s["url"] == url and s["gameDate"] == day and s["gameRecap"]]
        if len(shows) != 1:
            raise ValueError("unmatched archive page")
        if not self._check(shows[0], now):
            raise OSError("captions unavailable")

    @staticmethod
    def _withdrawn(exc):
        return (isinstance(exc, ValueError) or
                isinstance(exc, HTTPError) and exc.code in (401,403,404,410,451))

    def _poll(self, now, requested, initial):
        today = datetime.fromtimestamp(now, timezone.utc).date()
        due = [d for d in archive.ARCHIVE if d <= today.isoformat() and self._due.get(d,0) <= now]
        due.sort(key=lambda d:self._due.get(d,0))
        # Keep at least one slot for the oldest due date, even under heavy use.
        if requested in due:
            due.insert(0, due.pop(due.index(requested)))
        todo = ([None] if now >= self._topic_due else []) + due[:4 if initial else 2]
        for day in todo:
            try:
                if day is None:
                    self._topic(now, today)
                else:
                    self._page(day, now, today)
            except InterruptedError:
                break
            except Exception as exc:
                self._errors.add(day)
                # Transport failures keep the original check's expiry. Explicit
                # withdrawal, an invalid page or a failed seek removes it now.
                if self._withdrawn(exc):
                    self._drop(day)
            else:
                self._errors.discard(day)
            self._last_check = int(now)
            if day is None:
                self._topic_due = now+(3600 if day in self._errors else 21600)
            else:
                self._due[day] = now+(archive.RETRY if day in self._errors else archive.RECHECK)
        self._next = now + 60
        return bool(todo)

    def _project(self, day, now):
        row = self._rows[day]
        games = list(self._events(day, day, "MLB"))
        signature = archive.schedule_id(games)
        changed = row["schedule"] != signature
        if changed:
            row["chapters"] = []
            if day in self._captions:
                row["chapters"] = caption_candidates(row["show"], self._captions[day], games)
            else:
                # A restored projection disagrees with the current schedule.
                # Recapture fresh captions in the worker, never on the read path.
                self._due[day] = 0
            row["schedule"] = signature
        self._project_at[day] = now + 3600
        return changed

    def _publish(self, pending):
        records = []
        for day,row in self._rows.items():
            show, checked = row["show"], row["checked"]
            expiry = checked + archive.TTL
            ep = {k:show[k] for k in ("title","league","source","program","durationSeconds",
                                       "period","publishedDate","standalone","silver","url","mediaUrl")}
            ep.update(provider="MLB", mediaId=show["id"], date=day, channelId="MLB",
                      destination="MLB", _reviewExpiry=expiry, rangeVerified=True,
                      _checked=checked, _permission="eligible")
            # A restored row cannot contribute a game until its schedule matches.
            chapters = row["chapters"] if self._project_at.get(day) else []
            records.append((ep,chapters,expiry,expiry))
        status = dict(episodes=len(records), captioned=sum(r.get("captioned") is True for r in self._rows.values()),
                      candidates=sum(len(r[1]) for r in records), failures=len(self._errors),
                      archiveDates=len(archive.ARCHIVE), archiveChecked=len(self._due),
                      archiveAvailable=sum(day in archive.ARCHIVE for day in self._rows),
                      lastCheck=self._last_check)
        with self._lock:
            self._snapshot = tuple(records), status
            for day,token in pending.items():
                if self._dirty.get(day) is token:
                    del self._dirty[day]

    def refresh(self):
        now = time.time()
        with self._lock:
            dirty = self._dirty.copy()
            requested = self._requested
        if (now < self._next and not dirty) or not self._allowed():
            return
        initial = not self._started
        if initial:
            self._rows, self._due = archive.restore(self._path, now)
            self._started = True
        expired = [day for day,row in self._rows.items() if not 0 <= now-row["checked"] < archive.TTL]
        for day in expired:
            self._drop(day)
        changed = bool(expired)
        if now >= self._next:
            with self._lock:
                if self._requested == requested:
                    self._requested = None
            changed |= self._poll(now, requested, initial)
        recheck = [d for d in self._rows if d in dirty or now>=self._project_at.get(d, 0)]
        recheck.sort(key=lambda d:(d not in dirty, d != requested, d not in self._captions,
                                    self._project_at.get(d, 0)))
        done = {d:token for d,token in dirty.items() if d not in self._rows}
        # Amortize cold revalidation, never issue a catalog-wide query.
        for day in recheck[:6]:
            if not self._allowed():
                break
            try:
                changed |= self._project(day, now)
            except Exception:
                self._rows[day]["chapters"] = []
                self._rows[day]["schedule"] = None
                self._project_at[day] = now + 300
                changed = True
            if day in dirty:
                done[day] = dirty[day]
        if changed or initial or dirty or recheck:
            self._publish(done)
        if changed:
            try:
                archive.save(self._path, self._rows, self._due, now)
            except OSError:
                pass  # Memory still serves checked rows when disk is unavailable.
