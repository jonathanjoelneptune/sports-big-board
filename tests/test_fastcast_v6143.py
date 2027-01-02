"""Bounded historical discovery, score corrections and optional publisher checks."""
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sbb import fastcast as fc, fastcast_archive as index
from sbb.commentary_quality import transcript_ready

DAY = "2026-05-19"
DAYS = list(index.ARCHIVE)
TODAY = datetime(2027,1,1,tzinfo=timezone.utc)
EVENT = dict(league="MLB", date=DAY, away="Los Angeles Dodgers", home="San Diego Padres",
             eventId="123", canonicalEventKey="MLB:123", completed=True, awayScore=2, homeScore=4)


def track(day):
    return f"""WEBVTT

NOTE MLB Diamond assetName {day.replace("-","")}-FASTCAST_CC

00:00:01.500 --> 00:00:05.450
The Dodgers score on a double.

00:00:05.470 --> 00:00:10.430
The throw beats the runner at the plate.

00:00:10.450 --> 00:00:14.230
A home run deep to center.

00:00:14.250 --> 00:00:18.340
That's the ball game.

00:00:18.360 --> 00:00:20.870
The Padres beat the Dodgers

00:00:20.900 --> 00:00:21.980
four to two.

00:00:23.030 --> 00:00:24.030
The Mariners play the Tigers.
""".encode()


def page(day):
    uid = f"aaaa1234-0000-1111-aaaa-0123{day.replace('-','')}"
    prefix = f"https://mlb-cuts-diamond.mlb.com/FORGE/"
    media = (prefix+f"{day[:4]}/{day[:7]}/{day[-2:]}/"
             "12345678-abcdef12-12345678-csvm-diamondgcp-asset_1280x720_59_4000K.mp4")
    caption = prefix+f"WEBVTT/{day[:4]}/{day[:7]}/{day[-2:]}/{day.replace('-','')}-FASTCAST_CC.c3po.vtt"
    feed = dict(type="CMS",duration="00:13:50",closedCaptions=[caption], playbacks=[
        dict(name="mp4Avc",mimetype="video/mp4",url=media)])
    key = "MediaPlayback:"+uid
    state = {"ROOT_QUERY":{"mediaPlayback({})":[{"__ref":key}]},
             key:{"__typename":"MediaPlayback","id":uid,"date":day,"slug":index.ARCHIVE[day].split("/")[-1],
                  "title":f"FastCast: {index._DAYS[date.fromisoformat(day).weekday()]}'s best in < 15 minutes",
                  "canAddToReel":True,"keywordsDisplay":[{"slug":"fastcast"}],"feeds":[feed]}}
    return ("window.__VIDEO_INIT_STATE__ = "+json.dumps(state)).encode()


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        clock = patch("time.time",return_value=TODAY.timestamp())
        self.now = clock.start()
        self.addCleanup(clock.stop)
        self.allowed = True
        self.events = [EVENT]
        self.calls, self.failures = [], {}
        self.reads = []
        self.worker = self.build()

    def build(self, state_dir=None):
        def events(first,last,league):
            self.reads.append(first)
            self.assertEqual((first,league),(last,"MLB"))
            return [dict(e,date=first) for e in self.events]
        return fc.FastCast(events,lambda:self.allowed,self.fetch,state_dir=state_dir)

    def fetch(self,url):
        self.calls.append(url)
        if url in self.failures:
            raise self.failures[url]
        if url == fc.FASTCAST_TOPIC:
            return page(DAY)
        if url in index.ARCHIVE.values():
            return page(next(d for d,u in index.ARCHIVE.items() if u == url))
        if match := fc._CAPTION.fullmatch(url):
            return track(date.fromisoformat(match[1]).isoformat())
        self.assertTrue(fc._MEDIA.fullmatch(url))
        return bytes(4096)

    def tick(self, seconds=60):
        self.now.return_value += seconds
        self.worker.refresh()

    def chapters(self,day=DAY):
        return next((cs for e,cs,*_ in self.worker.snapshot()[0] if e["date"]==day),[])

    def test_fair_backfill_no_viewer_io_or_unbounded_reads(self):
        self.tick(0)
        self.assertEqual(len(self.calls),13)
        self.assertEqual(len(self.worker.snapshot()[0]),4)
        for _ in range(100):
            self.worker.request_date(DAYS[-1])
            self.worker.snapshot()
        self.tick(0)
        self.assertEqual(len(self.calls),13)
        self.tick()
        self.assertTrue(self.chapters(DAYS[-1]))
        self.assertTrue(self.chapters(DAYS[4]))
        for _ in range(26):
            before = len(self.calls), len(self.reads)
            self.worker.request_date(DAYS[-1])
            self.tick()
            self.assertLessEqual(len(self.calls)-before[0],6)
            self.assertLessEqual(len(self.reads)-before[1],6)
        records,status = self.worker.snapshot()
        self.assertGreater(len(records), 40)
        self.assertEqual(len(records), len(index.ARCHIVE))
        self.assertEqual(status["archiveChecked"], len(index.ARCHIVE))
        self.assertEqual(status["candidates"], len(index.ARCHIVE))
        self.assertEqual(status["failures"],0)
        self.assertEqual(self.calls.count(index.ARCHIVE[DAYS[-1]]),1)

    def test_score_change_paused_corrections_and_new_doubleheader(self):
        self.tick(0)
        old, = self.chapters()
        self.assertTrue(transcript_ready(old["_transcript"], old["endSeconds"]-old["startSeconds"]))
        self.assertEqual(old["endSeconds"],22)
        self.assertNotIn("recapTier",old)
        self.allowed = False
        self.worker.scores_changed(DAY,"MLB")
        self.events = [dict(EVENT,awayScore=5)]
        self.tick(0)
        self.assertFalse(self.chapters())
        self.allowed = True
        self.tick(0)
        c, = self.chapters()
        self.assertFalse(c["_transcript"]["scoreMatch"])
        self.assertFalse(c["_transcript"]["winner"])
        self.events = [dict(EVENT,homeScore=None)]
        self.worker.scores_changed(DAY,"MLB")
        self.tick(0)
        self.assertFalse(self.chapters()[0]["_transcript"])
        self.events += [dict(EVENT,eventId="2",canonicalEventKey="MLB:2",completed=False)]
        self.worker.scores_changed(DAY,"MLB")
        self.tick(0)
        self.assertFalse(self.chapters())
        self.assertEqual(len(self.calls),13)

    def test_transient_and_explicit_removal_never_extend_age(self):
        self.tick(0)
        self.failures[index.ARCHIVE[DAY]] = TimeoutError()
        url = index.ARCHIVE[DAYS[1]]
        self.failures[url] = HTTPError(url,410,"withdrawn",{},None)
        for day in DAYS[4:]:
            self.worker._due[day] = TODAY.timestamp()+index.TTL
        self.tick(index.RECHECK)
        self.assertTrue(self.chapters())
        self.assertFalse(self.chapters(DAYS[1]))
        self.assertEqual(self.worker.snapshot()[1]["failures"],2)
        self.allowed = False
        self.tick(index.TTL-index.RECHECK)
        self.assertFalse(self.worker.snapshot()[0])

    def test_restart_binds_schedule_and_does_not_store_text(self):
        with tempfile.TemporaryDirectory() as d:
            self.worker = self.build(d)
            self.tick(0)
            p = Path(d)/"cache"/"fastcast.json"
            self.assertNotIn("runner at the plate",p.read_text())
            self.assertNotIn("WEBVTT Kind",p.read_text())
            first = self.chapters()
            self.worker = self.build(d)
            self.tick(0)
            self.assertEqual(self.chapters(),first)
            self.assertEqual(self.calls.count(index.ARCHIVE[DAY]),1)
            self.events = []
            self.worker = self.build(d)
            self.tick(0)
            self.assertFalse(self.chapters())
            data = json.loads(p.read_bytes())
            data["rows"][DAY]["show"]["mediaUrl"] = "https://example.com/invalid"
            p.write_text(json.dumps(data))
            self.assertNotIn(DAY,index.restore(p,self.now.return_value)[0])
            p.write_text('{"truncated":')
            self.assertEqual(index.restore(p,self.now.return_value),({},{}))

    def test_no_sentence_extension_into_a_new_game_or_over_a_cut(self):
        show, = fc.fastcast_episodes(page(DAY), TODAY.date())
        for replacement in (b"the Mariners win.", b"the Giants take the field."):
            c, = fc.caption_candidates(show,track(DAY).replace(b"four to two.",replacement),[EVENT])
            self.assertEqual(c["endSeconds"],20)
        c, = fc.caption_candidates(show,track(DAY).replace(b"20.900",b"21.600"),[EVENT])
        self.assertLessEqual(c["endSeconds"],21)
        self.assertFalse(c["_transcript"]["scoreMatch"])
        wrong = track(DAY).replace(b"20260519",b"20260518")
        self.assertFalse(fc.caption_candidates(show,wrong,[EVENT]))


@unittest.skipUnless(os.environ.get("SBB_LIVE_FASTCAST")=="1","opt-in MLB metadata checks")
class PublisherTests(unittest.TestCase):
    def test_real_archive_timed_final_results(self):
        for day, away,home,a,h,event in [
                ("2026-09-01","San Diego Padres","Cincinnati Reds",3,4,"401816760"),
                ("2026-09-13","Cincinnati Reds","Milwaukee Brewers",4,3,"401816927")]:
            with self.subTest(day=day):
                url = index.ARCHIVE[day]
                show, = [s for s in fc.fastcast_episodes(fc._read(url),datetime.now(timezone.utc).date())
                         if s["url"] == url and s["gameDate"] == day]
                game = dict(EVENT,date=day,away=away,home=home,awayScore=a,homeScore=h,
                            eventId=event,canonicalEventKey="MLB:"+event)
                c, = fc.caption_candidates(show,fc._read(show["captionUrl"]),[game])
                self.assertTrue(transcript_ready(c["_transcript"],c["endSeconds"]-c["startSeconds"]))
                self.assertNotIn("recapTier",c)


if __name__=="__main__":
    unittest.main()
