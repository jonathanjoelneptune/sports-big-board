"""Offline publisher, game identity, timing and review separation checks."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sbb.hosted_roundups import HostedRoundups, _metadata, _series, _UPLOADS
from sbb.media_classifier import is_commentary


def fixture(feed, title, date, description=""):
    return dict(id="abcDEf93_00", snippet=dict(channelId=_UPLOADS[feed], title=title,
                publishedAt=date+"T23:30:00Z", description=description),
                status=dict(uploadStatus="processed", privacyStatus="public", embeddable=True),
                contentDetails=dict(duration="PT16M"))


def event(league, date, away, home, **extra):
    return dict(league=league, date=date, canonicalEventKey=league+":123", eventId="123",
                away=away, home=home, completed=True, **extra)


class Publisher(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        self.service = HostedRoundups(base, base/"seeds.json", load_events=lambda *args:self.games,
                                      fetch=None, can_poll=lambda:False, reviews_path=base/"reviews.json")
        self.service.refresh()
        self.feed = "NFLNETWORK"
        self.item = fixture(self.feed, "Week 16 reaction | GameDay Final", "2026-12-27",
            "The panel breaks down Week 16\n0:00 Browns vs. Ravens\n1:20 Studio\n2:25 Patriots vs Jets")
        self.games = [event("NFL", "2026-12-27", "Cleveland Browns", "Baltimore Ravens", week=16, season=2026),
                      dict(event("NFL", "2026-12-27", "New England Patriots", "New York Jets",
                                 week=16, season=2026), eventId="456", canonicalEventKey="NFL:456")]

    def get(self, review=None):
        now = time.time()
        row = _metadata(self.item, self.feed, now)
        self.service._cache["videos"] = {self.item["id"]:dict(row=row, at=now)}
        self.service._snapshot = True, self.service._project(now,{}), {self.item["id"]:review or {}}
        return self.service.payload(self.games[0]["date"], "game")["episodes"]

    def test_publisher_week_and_last_boundary(self):
        [episode] = self.get()
        [chapter] = episode["chapters"]
        self.assertEqual((chapter["startSeconds"],chapter["endSeconds"],chapter["lead"]),(0,80,"hosted"))
        self.assertFalse(chapter["narrationVerified"] or chapter["verifiedPlayable"])
        self.assertNotIn("recapTier",chapter)
        self.games[0]["week"] = 15
        self.assertFalse(self.get())
        self.games[0]["week"] = 16
        self.item["snippet"]["channelId"] = _UPLOADS["ESPN"]
        self.assertFalse(self.get())

    def test_public_only_and_explicit_negatives(self):
        for privacy in ("private","unlisted"):
            self.item["status"]["privacyStatus"] = privacy
            self.assertFalse(self.get())
        self.item["status"]["privacyStatus"] = "public"
        self.item["snippet"]["description"] = "No commentary\n0:00 Browns vs Ravens\n2:00 Other"
        self.assertFalse(self.get())
        for title in ("Week 16 and Week 17 | GameDay Final", "Week 16 Preview | GameDay Final",
                      "Week 16 | GameDay Final reactions", "Week 16 | GameDay Final replay"):
            self.assertIsNone(_series(self.feed,title))

    def test_licensed_cues_need_matching_footage_and_never_auto_approve(self):
        track = dict(channelId=_UPLOADS[self.feed], durationSeconds=960,
                     captions=[[0,2,"He passes to the corner"],[5,8,"And he scores"],[12,14,"They win it"]],
                     footage=[[0,9,"NFL:123"]])
        evidence = {"timedEvidence":track}
        review = {"chapters":{"NFL:123:0:80":evidence}}
        def clip():
            return self.get(review)[0]["chapters"][0]
        c = clip()
        self.assertEqual((c["lead"],c["outcomeHint"]),("timed",True))
        self.assertNotIn("passes",json.dumps(c))
        self.assertNotIn("recapTier",c)
        for cues in ([[0,9,"NFL:456"]], [[0,2,"NFL:123"]], [[0,89,"NFL:123"]], [None]):
            track["footage"] = cues
            self.assertEqual(clip()["lead"],"hosted")
        evidence.update(narration=True, playedThrough=True, gameFootage=True, outcome=True,
                        checkedAt=datetime.now(timezone.utc).isoformat())
        self.assertTrue(is_commentary(clip()))
        evidence["revoked"] = True
        self.assertFalse(is_commentary(clip()))
        self.assertNotIn("reviewUntil",clip())
        evidence["revoked"] = False
        review["episode"] = {"revoked":True}
        self.assertFalse(is_commentary(clip()))

    def test_score_and_date_are_both_required_for_abridged_club_names(self):
        self.feed = "GOLAZO"
        self.item = fixture(self.feed,"Roundup | MLS Matchday 3","2026-03-10",
                            "0:00 Intro\n0:41 Inter Miami 2-1 win vs. DC\n1:58 News")
        self.games = [event("MLS","2026-03-07","Inter Miami CF","D.C. United",awayScore=2,homeScore="1")]
        [clip] = self.get()[0]["chapters"]
        self.assertEqual((clip["startSeconds"],clip["endSeconds"],clip["scoreMatched"]),(41,118,True))
        self.games[0]["homeScore"] = "0"
        self.assertFalse(self.get())
        self.games[0].update(homeScore="1", date="2026-03-01")
        self.assertFalse(self.get())

    def test_standalone_authority_and_ambiguous_games(self):
        cases = [
            ("SPORTSNET","NHL","NHL Highlights | Jets vs. Bruins - December 7, 2026","Winnipeg Jets","Boston Bruins"),
            ("NHL","NHL","Jets vs. Bruins | NHL Highlights | Dec 7, 2026","Winnipeg Jets","Boston Bruins"),
            ("MLB","MLB","Padres vs. Dodgers Game Highlights (12/7/26) | MLB Highlights","San Diego Padres","Los Angeles Dodgers"),
            ("NBC","EPL","Chelsea v. Hull City | Premier League Highlights | 12/7/2026 | NBC Sports","Hull City","Chelsea"),
            ("MLS","MLS","San Diego FC vs. LAFC | Match Highlights | December 7, 2026","LAFC","San Diego FC")]
        for feed,league,title,away,home in cases:
            with self.subTest(feed=feed):
                self.feed = feed
                self.item = fixture(feed,title,"2026-12-07")
                self.games = [event(league,"2026-12-07",away,home)]
                [episode] = self.get()
                [clip] = episode["chapters"]
                self.assertTrue(episode["standalone"])
                self.assertEqual((clip["startSeconds"],clip["endSeconds"],clip["lead"]),(0,960,"unconfirmed"))
                self.assertFalse(is_commentary(clip))
                self.games.append(dict(self.games[0],eventId="2",canonicalEventKey=league+":2"))
                self.assertFalse(self.get())
                self.games.pop()
                self.item["snippet"]["description"] = "0:00 Game\n1:00 Interview"
                self.assertFalse(self.get())
                self.item["snippet"].update(description="",publishedAt="2026-12-20T13:00:00Z")
                self.assertFalse(self.get())


if __name__ == "__main__":
    unittest.main()
