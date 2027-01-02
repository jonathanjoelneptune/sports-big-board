"""Conservative, game-bound evidence for automatic FastCast chapters.

Only an official CORS-enabled program with synchronized publisher captions
can use this rule. Never infer audio or video from an embed or its title.
"""
from __future__ import annotations

import hashlib
import json
import math
import re

from .premium_sources import _MEDIA

SCHEMA = 1
_NUMBER = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
_SCORE = re.compile(r"\b(\d{1,2}|" + "|".join(_NUMBER) + r")\s*(?:-|–|\bto\b)\s*(\d{1,2}|" +
                    "|".join(_NUMBER) + r")\b")
_FINISH = re.compile(r"\b(?:game (?:is )?over|final out|ball ?game|walk.off|strikes? out the side in the (?:9th|ninth)|"
                     r"(?:win[s]?|won|take[s]?) (?:the |this )?(?:game|one)|(?:defeat|beat)s?\b|final score)\b")
_PLAY = re.compile(r"\b(?:homers?|home runs?|strikeouts?|(?:struck|strikes?) (?:him |her |them )?out|"
                   r"deep (?:to |into )?(?:left|right|cent\w+)|base hit|(?:run|ball|runs?) scores?|"
                   r"swings?|scores|(?:line|drive|hit)s? (?:it |one |the ball )?(?:to|into)|"
                   r"singles?|doubles?|triples?|out of here|makes the (?:play|catch)|walk.off|grand slam)\b")


def _number(value):
    return int(value) if value.isdigit() else _NUMBER.index(value)


def transcript_evidence(cues, game, chapter):
    """Retain offsets and assertions only. Raw caption text stays in this call."""
    from .fastcast import _clubs, _TEAM
    first, end = chapter["startSeconds"], chapter["endSeconds"]
    if (game.get("completed") is not True or game.get("league")!="MLB"
            or game.get("date") != chapter["date"] or not game.get("eventId")
            or game["canonicalEventKey"] != chapter["canonicalEventKey"]
            or chapter["canonicalEventKey"] != "MLB:"+str(game["eventId"])):
        return {}
    names = [_clubs(str(game.get(side) or "")) for side in ("away","home")]
    if any(len(pair)!=1 for pair in names) or names[0]==names[1]:
        return {}
    scores = [str(game.get(side+"Score")) for side in ("away","home")]
    if any(not re.fullmatch(r"\d{1,2}",score) for score in scores) or int(scores[0])==int(scores[1]):
        return {}
    scores = list(map(int,scores))
    winner = names[scores.index(max(scores))]
    loser = names[scores.index(min(scores))]
    part = [(max(x,first)-first,min(y,end)-first,text.lower()) for x,y,text in cues
            if min(y,end)-max(x,first)>.16 and text.strip()]
    if len(part)<4:
        return {}
    text, offsets = "", []
    for x,y,t in part:
        offsets.append((len(text),len(text)+len(t),x,y))
        text+=t+" "
    if _clubs(text) != names[0] | names[1]:
        return {}
    plays=[]
    for match in _PLAY.finditer(text):
        spans=[(x,y) for a,b,x,y in offsets if a<match.end() and b>match.start()]
        if spans and (not plays or spans[0][0]>plays[-1][0]+1.5):
            plays.append([round(spans[0][0],2),round(spans[-1][1],2)])
    length=end-first
    tail=" ".join(t for x,y,t in part if y>length-min(18, length*.55))
    # Match the last spoken score, allowing an earlier lead change. Final
    # scores alone cannot tell us which side won or whether the play ended.
    results=[(_number(m[1]),_number(m[2])) for m in _SCORE.finditer(tail)]
    correct=bool(results and results[-1]==tuple(sorted(scores,reverse=True)))
    finish=bool(_FINISH.search(tail))
    # Check the team attached to the winning verb. An earlier mention of
    # the winner cannot turn an opposing team's win into supporting evidence.
    won=False
    conflict=False
    for m in _TEAM.finditer(tail):
        rest=tail[m.end():]
        if re.match(r"\s+(?:win(?:s)?|won|hold on|walk (?:it )?off|(?:beat|defeat)s?|take (?:this |the )?(?:one|game|[23] out of))\b",rest):
            if _clubs(m[0])==winner:
                won=True
            else:
                conflict=True
        if re.search(r"\b(?:beat|defeat)s?\s+(?:the\s+)?$",tail[:m.start()]):
            if _clubs(m[0])==loser:
                won=True
            else:
                conflict=True
    coverage=len({i for x,y,_ in part for i in range(int(x),math.ceil(y))})
    # No caption text, media bytes or recognized speech are written to disk.
    return dict(plays=plays,coverage=coverage,score=scores,scoreMatch=correct,finish=finish,
                winner=won and not conflict,conflict=conflict,
                track=hashlib.sha256(json.dumps(part).encode()).hexdigest())


def transcript_ready(t,length):
    return bool(t and t.get("scoreMatch") is True and t.get("finish") is True and
                t.get("winner") is True and t.get("conflict") is False and
                t.get("coverage",0)>=length*.60 and len(t.get("plays",()))>=2)


def binding(e,c):
    """A new stream, edited track, corrected game or revised window needs a new test."""
    t=c.get("_transcript")
    first,last=c.get("startSeconds"),c.get("endSeconds")
    if (not isinstance(t,dict) or not t or type(first)!=int or type(last)!=int or
            type(e.get("durationSeconds"))!=int or not 0<=first<last<=e["durationSeconds"]<=1200 or
            not 12<=last-first<=100 or e.get("provider")!="MLB" or e.get("program")!="MLB FastCast"
            or e.get("rangeVerified") is not True or e.get("_permission")!="eligible"
            or not e.get("mediaId") or e.get("date")!=c.get("date") or c.get("league")!="MLB"
            or not c.get("eventId") or c.get("canonicalEventKey")!="MLB:"+str(c.get("eventId"))
            or c.get("url")!=e.get("url") or not _MEDIA.fullmatch(e.get("mediaUrl") or "")):
        return None
    terms=[SCHEMA,e["mediaId"],e["mediaUrl"],e["durationSeconds"],c["canonicalEventKey"],
           c["date"],c["away"],c["home"],first,last,t]
    return hashlib.sha256(json.dumps(terms,sort_keys=True).encode()).hexdigest()


def evaluate(c, sample):
    """Require playback end-to-end, moving field footage during two
    separate narrated plays and a spoken result consistent with the final.
    """
    t=c.get("_transcript") or {}
    duration=c["endSeconds"]-c["startSeconds"]
    rows=sample.get("seconds")
    if sample.get("through") is not True or not isinstance(rows,list) or len(rows)!=duration:
        raise ValueError("incomplete playback")
    voiced,field=set(),set()
    infield=seen=moving=0
    for i,r in enumerate(rows):
        if not isinstance(r,dict) or any(type(r.get(k))!=int or r[k]<0 for k in
                ("views","moving","field","infield","audio","voice","levels")):
            raise ValueError("invalid measurement")
        if not (0<=r["infield"]<=r["field"]<=r["moving"]<=r["views"]<=6 and
                0<=r["voice"]<=r["audio"]<=32 and r["levels"]<2**30):
            raise ValueError("inconsistent measurement")
        if r["views"]>=2 and r["audio"]>=5:
            seen+=1
        if r["moving"]>=2:
            moving+=1
        if r["voice"]>=max(5,.45*r["audio"]) and bin(r["levels"]).count("1")>=3:
            voiced.add(i)
        if r["field"]>=2:
            field.add(i)
        if r["infield"]>=1:
            infield+=1
    if seen<duration*.9 or not rows[0]["views"] or not rows[-1]["views"]:
        raise ValueError("missing playback samples")
    # Caption accuracy varies by a fraction of a second. A common second
    # must contain both signals during each play, with no reused observation.
    matched=[]
    overlap=field & voiced
    for a,b in t.get("plays",()):
        hits=[i for i in overlap if min(i+1,b)-max(i,a)>=.2 and (not matched or i>=matched[-1]+2)]
        if hits:
            matched.append(min(hits))
    transcript=transcript_ready(t,duration)
    video=len(field)>=max(4,duration*.20) and infield>=3 and moving>=duration*.55
    audio=len(voiced)>=duration*.65 and len([i for i in voiced if i>=duration-5])>=3
    return dict(through=True,video=video,audio=audio,transcript=transcript,
                voicedSeconds=len(voiced),fieldSeconds=len(field),alignedPlays=len(matched),
                qualified=bool(transcript and video and audio and len(matched)>=2))
