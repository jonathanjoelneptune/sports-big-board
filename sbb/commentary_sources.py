"""Publisher rules for review leads. Nothing in this module awards Gold."""
from datetime import datetime
import re

from .gold_chapters import FEEDS, GAMEDAY, GOLAZO
from .premium_sources import CBS_RECAP, PROGRAM_FEEDS, PROGRAM_IDS, program_series

# Probe IDs, not episodes. Nothing displays without independent API checks.
DISCOVERY_IDS = {
    "rhqSKuwglNg": "NFLNETWORK", "gjWLxYbbG8k": "GOLAZO",
    "hv-e8fOPA-o": "NFLNETWORK", "EU3LdtlFoXY": "NFLNETWORK", "x_AZJr8BdFU": "NFLNETWORK",
    "pFeTcNb4ccw": "ESPN", "O9Q62Ry3lh0": "NHL", "sukH5oBkow0": "SPORTSNET",
    "1-G_ZhydOd4": "NBC", "9HJ0cYeRsRs": "MLB",
    # Older published shows. Resolve the publisher, date and chapter list
    # through the same gated metadata batch as the latest uploads.
    "4b3yLT_ZXaw":"CBSHQ", "rE_7Xy6AoQM":"CBSHQ",
    "RER5Ohhhavk":"CBSHQ", "-dZ-GVBGIys":"CBSHQ",
    "p2ojR73CIZM":"CBSHQ", "MbTRAFadz6A":"CBSHQ",
    "epUwcIo-JE4":"NFL", "FM9KCHA66qs":"NFL",
    "BU3BDM6yPQ4":"NBA", "3D3W9K5H_YY":"NBA", "OeoQIJn6bl8":"NBA",
    **PROGRAM_IDS,
}
# Verified game dates for overnight shows whose publisher omitted the week.
# Also require the exact matchup in the publisher chapter list.
PINNED_DAYS = {"pFeTcNb4ccw": ("2026-10-04", "Lions vs. Panthers")}
_TITLES = {
    "SPORTSNET": r"NHL Highlights \| (.+) - ([A-Za-z]+ \d{1,2}, 20\d\d)",
    "NHL": r"(.+) \| NHL Highlights \| ([A-Za-z]+ \d{1,2}, 20\d\d)",
    "MLB": r"(.+) Game Highlights \((\d{1,2}/\d{1,2}/(?:20)?\d\d)\) \| MLB Highlights",
    "NBC": r"(.+) \| Premier League Highlights \| (\d{1,2}/\d{1,2}/20\d\d) \| NBC Sports",
    "MLS": r"(?:Highlights: )?(.+) \| (?:MLS )?(?:Full )?Match Highlights \| ([A-Za-z]+ \d{1,2}, 20\d\d)",
}
_JOIN = re.compile(r" (?:vs?\.?|at|@) ", re.I)


def extra_series(feed, title):
    if feed in PROGRAM_FEEDS:
        return program_series(feed, title)
    if feed == "GOLAZO":
        if re.search(r"\| MLS Matchday [1-9]\d?$", title, re.I):
            return GOLAZO, None
        return None
    if feed == "NFLNETWORK":
        weeks = re.findall(r"\bweek\s+(1[0-8]|[1-9])\b", title, re.I)
        if len(weeks) == 1 and re.search(r"\| (?:NFL )?GameDay Final$", title, re.I):
            return GAMEDAY, int(weeks[0])
        return None
    match = re.fullmatch(_TITLES[feed], title, re.I)
    if not match or len(_JOIN.split(match[1])) != 2 or re.search(r"[|&+]", match[1]):
        return None
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%m/%d/%y", "%m/%d/%Y"):
        try:
            return FEEDS[feed][3], (datetime.strptime(match[2], fmt).date(), match[1])
        except ValueError:
            continue
    return None


def single_game(row, info, release, description, markers):
    day, matchup = info[1]
    if not 0 <= (release-day).days <= 2 or not 30 <= row["durationSeconds"] <= 1500:
        return False
    # One whole publisher file is a valid boundary only for a single game.
    # Reject mixed rundowns and malformed timestamps, allow period breaks.
    if (not markers and re.search(r"\d\s*:\s*\d", description)) or any(
            t >= row["durationSeconds"] or not re.fullmatch(
                r"(?:(?:1st|2nd|3rd|first|second|third) (?:period|half)|overtime|ot|shootout)", label, re.I)
            for t, label in markers):
        return False
    row.update(standalone=True, matchup=matchup, gameDate=day.isoformat(), period="day")
    return True


def signals(snippet):
    # Retain only signals from the editorial header, never a transcript, social
    # links or another game's chapter text. These are leads, not confirmations.
    header = re.split(r"(?m)^\s*(?:\d+:)?\d+:\d+|\n\s*\n|\bsubscribe\b",
                      (snippet.get("description") or "")[:600], maxsplit=1, flags=re.I)[0]
    return {
        "analysis": bool(re.search(r"\b(?:break(?:s|ing)? down|recaps?|narrates?|analy[sz]es?|walks? (?:us )?through|discuss(?:es)?)\b", header, re.I)),
        "highlights": bool(re.search(r"\b(?:highlights?|game footage|key plays|replays?)\b", header, re.I)),
        "negative": bool(re.search(r"\b(?:no commentary|without commentary|audio only|podcast|watch along)\b",
                                  snippet["title"] + " " + header, re.I)),
    }


def classify(row, clip):
    hints = row.get("signals", {})
    hosted = row["program"] in (GAMEDAY, GOLAZO, CBS_RECAP, "NFL PrimeTime",
                                "SportsCenter with Scott Van Pelt", "NBA Nightly Recap")
    label = next((name for start, name in row.get("_markers", ()) if start == clip["startSeconds"]), "")
    described = bool(re.search(r"\bhighlights?\b", label, re.I) or
                     (row.get("standalone") and hints.get("highlights")))
    narration = bool(hosted or hints.get("analysis"))
    if hints.get("negative") or clip["endSeconds"]-clip["startSeconds"] < 10:
        return {"lead":"low", "narrationHint":False, "footageHint":False}
    tier = "strong" if narration and described else "hosted" if narration else "unconfirmed"
    return {"lead":tier, "narrationHint":narration, "footageHint":described}


# Optional authorized caption and visual tracks. A title, a caption-available
# flag and a talking head alone cannot prove narration over a play.
_ACTION = re.compile(r"\b(?:drives?|passes|shoots|scores|scored|dunks?|saves?|blocks?|rebounds?|"
                     r"intercept(?:s|ed|ion)|touchdown|steals?|strikeouts?|homers?|goal|"
                     r"makes (?:it|the shot)|finds the net|home run|takes the lead|ties it)\b", re.I)
_RESULT = re.compile(r"\b(?:final score|go on to win|win(?:s)? (?:it|this one)|"
                     r"(?:win|wins|won|beat|beats|defeat|defeats) \d{1,3}[-– ](?:to )?\d{1,3}|"
                     r"hold(?:s)? on (?:to win|for the win)|game ends)\b", re.I)


def timed_lead(evidence, chapter, episode):
    """Corroborate play calls with a provider's timed game-footage track.

    Input lives in a private review record keyed by video, event and boundaries.
    Return derived flags only. This cannot grant playback or certify Gold.
    """
    track = evidence.get("timedEvidence")
    if not isinstance(track, dict) or track.get("channelId") != episode["channelId"] or (
            not episode.get("durationSeconds") or track.get("durationSeconds") != episode["durationSeconds"]):
        return {}
    captions, footage = track.get("captions"), track.get("footage")
    if not (isinstance(captions, list) and 2 <= len(captions) <= 240
            and isinstance(footage, list) and 1 <= len(footage) <= 64):
        return {}
    first, end = chapter["startSeconds"], chapter["endSeconds"]
    def valid(cue):
        return (isinstance(cue, list) and len(cue) == 3
                and all(type(s) in (int, float) for s in cue[:2])
                and first <= cue[0] < cue[1] <= end and isinstance(cue[2], str))
    if any(not valid(v) or v[2] != chapter["canonicalEventKey"] for v in footage):
        return {}
    calls, outcome, previous = 0, False, first
    for cue in captions:
        if not valid(cue) or cue[0] < previous or len(cue[2]) > 500 or cue[1]-cue[0] > 15:
            return {}
        start, previous, text = cue
        if _ACTION.search(text) and any(min(b, previous)-max(a, start) >= 0.6 for a,b,_ in footage):
            calls += 1
        if calls >= 2 and _RESULT.search(text):
            outcome = True
    if calls < 2:
        return {}
    return dict(lead="timed", narrationHint=True, footageHint=True, outcomeHint=outcome)
