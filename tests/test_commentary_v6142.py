"""Synthetic fixtures only. No network or media assets."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from sbb.commentary_quality import binding, evaluate, transcript_evidence, transcript_ready
from sbb.commentary_worker import CommentaryWorker
from sbb.hosted_roundups import HostedRoundups

DAY="2026-09-06"
ID="deadbeef-1234-0000-aabb-0123456789ab"
URL="https://www.mlb.com/video/fastcast-sunday-s-best-in-15-minutes-x8084"
STREAM=("https://mlb-cuts-diamond.mlb.com/FORGE/2026/2026-09/06/"
        "12345678-abcdef12-12345678-csvm-diamondgcp-asset_1280x720_59_4000K.mp4")
GAME=dict(away="San Diego Padres",home="San Francisco Giants",date=DAY,league="MLB",
          canonicalEventKey="MLB:999",eventId="999",completed=True,awayScore=5,homeScore=4)
CHAPTER={k:GAME[k] for k in ("away","home","date","league","canonicalEventKey","eventId")}
CHAPTER.update(startSeconds=20,endSeconds=40,url=URL)
CUES=[(20,24,"The Padres hit a double."),(24,28,"Giants go to the bullpen."),
      (28,31,"He scores on a base hit."),(31,34,"The tying run is on."),
      (34,37,"He strikes him out!"),(37,40,"The Padres beat the Giants five to four.")]
GOOD=dict(through=True,seconds=[dict(views=4,moving=4,field=3,infield=2,audio=20,
                                    voice=16,levels=63) for _ in range(20)])


class Commentary(unittest.TestCase):
    def setUp(self):
        self.dir=tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.now=int(time.time())
        self.e=dict(mediaId=ID,league="MLB",date=DAY,program="MLB FastCast",channelId="MLB",
                    durationSeconds=900,url=URL,mediaUrl=STREAM,provider="MLB",rangeVerified=True,
                    _permission="eligible",_reviewExpiry=self.now+86400,_checked=self.now,period="day",
                    source="MLB.com",destination="MLB",standalone=False,silver=True)
        self.c=dict(CHAPTER,_transcript=transcript_evidence(CUES,GAME,CHAPTER))
        self.checks=[]
        def probe(_,task,allowed):
            self.checks.append(task)
            return GOOD
        self.worker=CommentaryWorker(self.dir.name,self,lambda:True,probe)
        self.hub=HostedRoundups(".", ".", load_events=None,fetch=None,can_poll=lambda:False,
                                reviews_path=".",fastcast=self,quality=self.worker)
        self.hub._snapshot=True,(),{}

    def snapshot(self):
        until=self.now+86400
        return [(self.e,[self.c],until,until)],{}

    def chapter(self):
        return self.hub.payload(DAY,"game")["episodes"][0]["chapters"][0]

    def test_correct_final_and_distinct_calls_required(self):
        self.assertTrue(transcript_ready(self.c["_transcript"],20))
        for row in (dict(GAME,awayScore=None),dict(GAME,completed=False),dict(GAME,awayScore=4),
                    dict(GAME,awayScore=6),dict(GAME,homeScore=5,awayScore=4),
                    dict(GAME,eventId="900"),dict(GAME,date="2026-09-07")):
            self.assertFalse(transcript_ready(transcript_evidence(CUES,row,CHAPTER),20))
        for end in ("Giants beat the Padres 5-4.", "The Padres lead the Giants 5-4.",
                    "The Padres beat the Giants 6-4.","The Padres beat the Dodgers 5-4."):
            t=transcript_evidence(CUES[:-1]+[(37,40,end)],GAME,CHAPTER)
            self.assertFalse(transcript_ready(t,20))
        self.assertNotIn("bullpen",json.dumps(self.c["_transcript"]))

    def test_modalities_must_overlap_with_action(self):
        self.assertTrue(evaluate(self.c,GOOD)["qualified"])
        for bad in (dict(moving=0,field=0,infield=0),dict(field=0,infield=0),
                    dict(voice=0),dict(levels=1)):
            sample=deepcopy(GOOD)
            for r in sample["seconds"]:
                r.update(bad)
            self.assertFalse(evaluate(self.c,sample)["qualified"])
        sample=deepcopy(GOOD)
        for i,r in enumerate(sample["seconds"]):
            if i not in (4,5,6,7,11,12,13,17,18,19):
                r.update(field=0,infield=0)
        check=evaluate(self.c,sample)
        self.assertTrue(check["video"] and check["audio"])
        self.assertFalse(check["qualified"])
        for sample in (dict(GOOD,through=False), dict(GOOD,seconds=GOOD["seconds"][:-1])):
            with self.assertRaises(ValueError):
                evaluate(self.c,sample)

    def test_game_approval_and_single_probe_survive_restart(self):
        self.assertNotIn("recapTier",self.chapter())
        self.assertFalse(self.checks)
        self.worker.tick({})
        item=self.chapter()
        self.assertEqual((item["recapTier"],item["approvalSource"]),("gold","automatic"))
        self.assertTrue(item["verifiedPlayable"] and item["narrationVerified"])
        self.assertNotIn("_transcript",item)
        self.assertFalse(self.hub.payload(DAY)["episodes"][0]["verifiedPlayable"])
        self.assertEqual(self.checks,[dict(url=STREAM,start=20,end=40,duration=900)])
        self.assertEqual(self.hub.payload("2026-09-07","game")["episodes"],[])
        cold=CommentaryWorker(self.dir.name,self,lambda:True,lambda *_: self.fail("duplicate"))
        cold.tick({})
        self.hub._quality=cold
        self.assertEqual(self.chapter()["recapTier"],"gold")
        with patch("time.time",return_value=self.now+86401):
            self.assertFalse(self.hub.payload(DAY)["episodes"])

    def test_changed_evidence_and_revocations_override_success(self):
        self.worker.tick({})
        for k,v in (("durationSeconds",901),("mediaUrl",STREAM.replace("12345678","eeeeeeee")),
                    ("_permission","device"),("rangeVerified",False)):
            with patch.dict(self.e,{k:v}):
                self.assertNotIn("recapTier",self.chapter())
        for k,v in (("endSeconds",41),("startSeconds",21),("eventId","111"),
                    ("_transcript",dict(self.c["_transcript"],track="different"))):
            with patch.dict(self.c,{k:v}):
                self.assertNotIn("recapTier",self.chapter())
        for manual in (dict(revoked=True),dict(episode=dict(revoked=True)),
                       dict(chapters={"MLB:999:20:40":dict(revoked=True)})):
            self.hub._snapshot=True,(),{ID:manual}
            self.assertNotIn("recapTier",self.chapter())
            self.assertNotIn("reviewUntil",self.chapter())
        self.hub._snapshot=True,(),None
        self.assertFalse(self.hub.payload(DAY)["episodes"])

    def test_media_failure_pressure_and_quotas_never_award(self):
        self.worker.allowed=lambda:False
        self.worker.tick({})
        self.worker.allowed=lambda:True
        for reviews in (None,{ID:{"disabled":True}},{ID:{"revoked":True}}):
            self.worker.tick(reviews)
        self.assertFalse(self.checks)
        self.worker.probe=lambda *_:None
        self.worker.tick({})
        self.assertEqual(self.worker.snapshot()[1]["phase"],"unavailable")
        self.assertNotIn("recapTier",self.chapter())
        with patch("sbb.commentary_worker._MAX_PER_DAY",1):
            self.worker.tick({})
            self.assertEqual(self.worker.snapshot()[1]["phase"],"daily_limit")
        self.assertIsNone(binding(dict(self.e,mediaUrl="https://example.org/video.mp4"),self.c))

    def test_diagnostics_are_bounded_and_never_count_as_proof(self):
        for payload, stage in ((dict(failure="timeout"),"timeout"),(dict(failure=STREAM),"browser"),
                               (dict(GOOD,through=False),"coverage")):
            worker=CommentaryWorker(self.dir.name,self,lambda:True,lambda *_:payload)
            worker.tick({})
            results,status=worker.snapshot()
            self.assertFalse(results)
            self.assertEqual(status["lastFailureStage"],stage)
            self.assertNotIn(STREAM,json.dumps(status))

    def test_time_budget_is_interruptible(self):
        from sbb.commentary_worker import scan
        import subprocess
        task=dict(url=STREAM,start=268,end=301,duration=875)
        with patch("sbb.commentary_worker.subprocess.Popen") as start:
            process=start.return_value
            process.returncode=0
            process.communicate.side_effect=[subprocess.TimeoutExpired("browser",2),(b'{}',None)]
            with patch("sbb.commentary_worker.time.monotonic",side_effect=[0,1,114]):
                self.assertEqual(scan(self.dir.name,task,lambda:True),{})
            process.communicate.side_effect=subprocess.TimeoutExpired("browser",2)
            with self.assertRaises(InterruptedError):
                scan(self.dir.name,task,lambda:False)


if __name__=="__main__":
    unittest.main()
