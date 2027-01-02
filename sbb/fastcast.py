"""Small, independent MLB FastCast poller. Only derived timing hints leave the worker."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import math
import re
import threading
import time
from urllib.request import HTTPRedirectHandler, Request, build_opener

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


def _cues(blob, day, duration):
    if not blob or len(blob)>131072:
        return []
    blocks = re.split(r"\n{2,}", blob.decode("utf-8-sig").replace("\r", "").strip())
    if not blocks[0].startswith("WEBVTT") or len(blocks)>1200:
        return []
    cues = []
    for block in blocks[1:]:
        if block.startswith("NOTE "):
            if "assetName" in block and (day.replace("-", "") + "_FASTCAST") not in block:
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
        if not (0 < end-start <= 12 and end <= duration+1):
            return []
        if cues and (start <= cues[-1][0] or start < cues[-1][1]-1):
            return []
        cues.append((start, end, " ".join(words.lower().split())))
    return cues


def _clubs(text):
    return {_CITIES.get(t,t) for t in _TEAM.findall(text.lower())}


def caption_candidates(show, blob, events):
    """Return conservative, inward-rounded preview windows, never Gold.

    Limit a window to the first and last actual mentions of one unique
    final matchup. Neither the next game's first cue nor EOF is an endpoint.
    """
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
        part = cues[mentions[0][0]:mentions[-1][0]+1]
        start, end = math.ceil(part[0][0]), math.floor(part[-1][1])
        if not 12<=end-start<=100 or end>show["durationSeconds"]:
            continue
        if sum(bool(_ACTION.search(text)) for _,_,text in part)<2:
            continue
        g = games[key]
        candidates.append(dict(canonicalEventKey=key, eventId=g["eventId"], date=day, league="MLB",
                               away=g["away"], home=g["home"], startSeconds=start, endSeconds=end,
                               url=show["url"], lead="transcript", boundarySource="caption-estimate",
                               narrationHint=True, footageHint=False,
                               outcomeHint=bool(_RESULT.search(" ".join(t for _,_,t in part[-6:])))))
    return candidates


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _read(url):
    video = bool(_MEDIA.fullmatch(url))
    if not (video or url in FASTCAST_ARCHIVE or url==FASTCAST_TOPIC or _CAPTION.fullmatch(url)):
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
    """One writer, immutable snapshots for readers, no score or network I/O per viewer."""
    def __init__(self, load_events, can_poll, fetch=_read):
        self._events, self._allowed, self._fetch = load_events, can_poll, fetch
        self._snapshot = ((), dict(episodes=0, captioned=0, candidates=0, failures=0, lastCheck=0))
        self._next = self._project_at = 0
        self._dirty = threading.Event()
        self._shows = ()

    def snapshot(self):
        return self._snapshot

    def scores_changed(self,day,league):
        if league=="MLB" and any(s["gameDate"]==day for s,_,_ in self._shows):
            self._dirty.set()

    def _poll(self,now):
        today = datetime.fromtimestamp(now, timezone.utc).date()
        failures, indexed = 0, {}
        for url in (FASTCAST_TOPIC, *FASTCAST_ARCHIVE):
            if not self._allowed():
                raise InterruptedError()
            try:
                shows = fastcast_episodes(self._fetch(url), today)
                if url!=FASTCAST_TOPIC:
                    shows = [s for s in shows if s["url"]==url]
                if not shows:
                    failures += 1
                # Prefer actual games. At most two current shows and four pilot dates.
                for show in sorted(shows,key=lambda s:s["gameDate"],reverse=True)[:2]:
                    if show["gameRecap"]:
                        indexed[show["id"]] = show
            except Exception:
                failures += 1
        checked = []
        for show in indexed.values():
            if not self._allowed():
                raise InterruptedError()
            try:
                self._fetch(show["mediaUrl"])
            except Exception:
                failures += 1
                continue
            captions = b""
            if show["captionUrl"]:
                try:
                    captions = self._fetch(show["captionUrl"])
                except Exception:
                    failures += 1
            checked.append((show,captions,now+86400))
        self._shows = tuple(checked)
        self._next = now+(3600 if failures else 21600)
        return dict(lastCheck=int(now), failures=failures)

    def refresh(self):
        now = time.time()
        if now < min(self._next,self._project_at) and not self._dirty.is_set():
            return
        if not self._allowed():
            return
        status = self._snapshot[1].copy()
        if now>=self._next:
            try:
                status.update(self._poll(now))
            except InterruptedError:
                self._next = now+300
                return
        records = []
        self._dirty.clear()
        for show,captions,expiry in self._shows:
            if now>=expiry:
                continue
            day = show["gameDate"]
            try:
                games = self._events(day,day,"MLB")
                chapters = caption_candidates(show, captions, games)
            except Exception:
                continue
            ep = {k:show[k] for k in ("title","league","source","program","durationSeconds",
                                       "period","publishedDate","standalone","silver","url","mediaUrl")}
            ep.update(provider="MLB", mediaId=show["id"], date=day, channelId="MLB",
                      destination="MLB", _reviewExpiry=expiry, rangeVerified=True,
                      _checked=expiry-86400, _permission="eligible")
            records.append((ep,chapters,expiry,expiry))
        status.update(episodes=len(records),captioned=sum(bool(c) for _,c,_ in self._shows),
                      candidates=sum(len(r[1]) for r in records))
        self._snapshot = tuple(records),status
        self._project_at = now+3600
