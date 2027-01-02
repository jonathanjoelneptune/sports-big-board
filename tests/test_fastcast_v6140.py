"""No network, video downloads or real captions in these fixtures."""
from datetime import datetime, timezone
from email.message import Message
import json
from io import BytesIO
from tempfile import TemporaryDirectory
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sbb import fastcast as fc
from tools import review_hosted
from sbb.hosted_roundups import HostedRoundups
from sbb.media_classifier import is_commentary

DAY = "2026-05-19"
ID = "aaaa1234-0000-1111-aaaa-0123456789ab"
STREAM = ("https://mlb-cuts-diamond.mlb.com/FORGE/2026/2026-05/19/"
          "12345678-abcdef12-12345678-csvm-diamondgcp-asset_1280x720_59_4000K.mp4")
SHOW = dict(league="MLB", id=ID, gameDate=DAY, publishedDate=DAY, program="MLB FastCast",
            title="Tuesday", source="MLB.com", gameRecap=True, durationSeconds=900,
            standalone=False, period="day", silver=True, url=fc.FASTCAST_ARCHIVE[0],
            mediaUrl=STREAM, captionUrl="synthetic.vtt")
GAME = dict(league="MLB", date=DAY, eventId="123", canonicalEventKey="MLB:123",
            away="Los Angeles Dodgers", home="San Diego Padres", completed=True)
CUES = b"""WEBVTT

NOTE MLB Diamond assetName 20260519_FASTCAST_CC

00:00:02.101 --> 00:00:04.100
The Dodgers hit a double.

00:00:08.000 --> 00:00:10.300
The throw is on time.

00:00:17.400 --> 00:00:20.600
The Padres win.

00:00:22.500 --> 00:00:24.200
Toronto
"""


class Chapters(unittest.TestCase):
    def test_inward_bounds_and_no_implicit_approval(self):
        c, = fc.caption_candidates(SHOW,CUES,[GAME])
        self.assertEqual((c["startSeconds"],c["endSeconds"]),(3,20))
        self.assertTrue(c["outcomeHint"])
        self.assertFalse(c["footageHint"])
        self.assertNotIn("recapTier",c)
        self.assertNotIn("verifiedPlayable",c)
        self.assertNotIn("double",json.dumps(c))

    def test_schedule_and_phrasing(self):
        for games in ([], [dict(GAME,completed=False)], [dict(GAME,date="2026-05-18")],
                      [dict(GAME,eventId=2)], [dict(GAME,league="NBA")],
                      [GAME,dict(GAME,completed=False,eventId="2",canonicalEventKey="MLB:2")]):
            self.assertFalse(fc.caption_candidates(SHOW,CUES,games))
        for track in (CUES.replace(b"Padres",b"Giants"), CUES.replace(b"20260519",b"20260518"),
                      CUES.replace(b"throw",b"other team"),CUES.replace(b"throw",b"Yankees throw"),
                      CUES.replace(b"17.400",b"19.998").replace(b"20.600",b"18.000"),
                      CUES.replace(b"08.000",b"01.100"), b"\xff", b"x"*131073,
                      CUES + b"\n00:00:26.000 --> 00:00:27.000\nDodgers again"):
            self.assertFalse(fc.caption_candidates(SHOW,track,[GAME]))
        for show in (dict(SHOW,gameRecap=False),dict(SHOW,durationSeconds=15)):
            self.assertFalse(fc.caption_candidates(show,CUES,[GAME]))

    def test_only_seekable_official_media(self):
        with patch.object(fc,"build_opener") as opener:
            for url in ("http://example.com/","https://www.mlb.com/login",STREAM+"?x=1"):
                with self.assertRaises(ValueError):
                    fc._read(url)
            opener.assert_not_called()
            response = opener.return_value.open.return_value.__enter__.return_value
            response.headers = Message()
            response.headers["Content-Type"] = "video/mp4"
            response.headers["Content-Range"] = "bytes 1000000-1004095/100000000"
            response.status = 200
            with self.assertRaises(ValueError):
                fc._read(STREAM)
            response.read.assert_not_called()
            calls = opener.return_value.open.call_args_list
            self.assertEqual([c.args[0].get_header("Range") for c in calls],
                             ["bytes=1000000-1004095","bytes=2000000-2004095"])
            response.status = 206
            response.read.return_value = bytes(4096)
            self.assertEqual(len(fc._read(STREAM)),4096)
            response.read.assert_called_once_with(4096)
            response.read.return_value = bytes(10)
            with self.assertRaises(ValueError):
                fc._read(STREAM)


class Worker(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.games = [GAME]
        self.allowed = True
        def fetch(url):
            self.calls.append(url)
            return CUES if url.endswith(".vtt") else b"mock"
        self.worker = fc.FastCast(lambda *_: self.games,lambda: self.allowed,fetch)
        self.hub = HostedRoundups(".", ".", load_events=None, fetch=None, can_poll=lambda:False,
                                  reviews_path=".", fastcast=self.worker)
        self.reviews = {}
        self.hub._snapshot = True,(),self.reviews
        with patch.object(fc,"fastcast_episodes",return_value=[SHOW]):
            self.worker.refresh()

    def test_limited_refresh_and_no_public_io(self):
        count = len(self.calls)
        self.assertEqual(self.calls.count(STREAM),1)
        self.worker.refresh()
        for period in ("week","day","game"):
            response = self.hub.payload(DAY,period)
            self.assertEqual(len(response["episodes"]),int(period!="week"))
            self.assertNotIn("synthetic",json.dumps(response))
            self.assertNotIn("double",json.dumps(response))
        self.assertEqual(self.hub.payload(DAY,"game","NFL")["episodes"],[])
        self.assertEqual(len(self.calls),count)
        self.games = []
        self.hub.scores_changed(DAY,"MLB")
        self.worker.refresh()
        self.assertFalse(self.hub.payload(DAY,"game")["episodes"])
        self.assertEqual(len(self.calls),count)
        self.allowed = False
        with patch("time.time", return_value=fc.time.time()+86401):
            self.worker.refresh()
            self.assertFalse(self.hub.payload(DAY)["episodes"])
            self.assertEqual(len(self.calls),count)

    def test_operator_uses_exact_asset_and_does_not_break_youtube(self):
        data = self.hub.payload(DAY)
        data["episodes"].append(dict(youtubeId="abcde123456",date=DAY))
        segment = "MLB:123:3:20"
        with patch.object(review_hosted,"urlopen",side_effect=lambda *_a,**_kw:BytesIO(json.dumps(data).encode())):
            self.assertEqual(review_hosted.lookup(DAY,"abcde123456",""),{})
            binding = review_hosted.lookup(DAY,ID,segment)
            self.assertEqual(binding,dict(mediaUrl=STREAM,durationSeconds=900))
            with self.assertRaises(ValueError):
                review_hosted.lookup(DAY,ID,"MLB:123:3:21")
        with TemporaryDirectory() as d:
            review_hosted.record(Path(d),ID,segment,binding)
            saved = json.loads((Path(d)/"hosted-reviews.json").read_bytes())
            self.assertEqual(saved[ID]["chapters"][segment],binding)
            with self.assertRaises(ValueError):
                review_hosted.record(Path(d),ID,"NBA:123:3:20",binding)

    def test_separate_silver_and_reviews(self):
        def entry():
            return self.hub.payload(DAY)["episodes"][0]
        self.assertFalse(entry()["verifiedPlayable"])
        self.assertEqual(entry()["playback"]["status"],"eligible")
        self.assertEqual(entry()["playback"]["reason"],"publisher_range_verified")
        self.assertTrue(entry()["rangeVerified"])
        c = entry()["chapters"][0]
        self.assertFalse(c["verifiedPlayable"])
        self.assertEqual(c["mediaId"], ID)
        self.assertNotIn("youtubeId",c)
        self.assertIn("reviewUntil",c)
        review = dict(checkedAt=datetime.now(timezone.utc).isoformat(), narration=True, gameFootage=True,
                      outcome=True, playedThrough=True, durationSeconds=900)
        self.reviews[ID] = dict(chapters={"MLB:123:3:20":review})
        self.assertFalse(is_commentary(entry()["chapters"][0]))
        review.update(mediaUrl=STREAM)
        self.assertTrue(is_commentary(entry()["chapters"][0]))
        review.update(mediaUrl=STREAM+"x")
        self.assertFalse(is_commentary(entry()["chapters"][0]))
        self.reviews[ID]["episode"] = {"revoked":True}
        self.assertFalse(entry()["verifiedPlayable"])
        self.assertNotIn("reviewUntil",entry()["chapters"][0])
        self.assertEqual(entry()["playback"]["status"],"revoked")
        self.reviews[ID]["disabled"] = True
        self.assertFalse(self.hub.payload(DAY)["episodes"])


if __name__=="__main__":
    unittest.main()
