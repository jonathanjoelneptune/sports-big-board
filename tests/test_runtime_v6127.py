"""Cloud response latency contracts. No upstream traffic or production storage."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory()
os.environ.update(SBB_STATE_DIR=HOME.name, HOME=HOME.name, SBB_CANONICAL_SHADOW_ENABLED="0")
import server
from sbb.history_repository import HistoryRepository
from sbb import ribbon_snapshot_v520 as ribbon


def api(path):
    handler=SimpleNamespace(path=path,headers={},command="GET")
    with patch.object(server,"send_json") as send:
        server.Handler.do_GET(handler)
        payload=send.call_args.args[1]
        if not payload.get("ok"):
            raise AssertionError(payload)
        return payload


class Diagnostics(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo=HistoryRepository(Path(temp.name)/"catalog.sqlite3")
        for name,value in [
            ("HISTORY_REPOSITORY",self.repo),
            ("HISTORY_OPERATOR_SNAPSHOT_STATE", {"officialCatchup":{"status":"ACTIVE","leagues":{}}}),
            ("_OPERATOR_METADATA",{"sampledAt":0,"budget":{"pending":True},"cursors":{},
                                   "collectionComplete":None,"playlistCount":None}),
        ]:
            p=patch.object(server,name,value)
            p.start()
            self.addCleanup(p.stop)

    def assert_no_inline_reads(self):
        with (patch.object(self.repo,"_read_connect",side_effect=AssertionError),
              patch.object(self.repo,"_connect",side_effect=AssertionError),
              patch.object(server,"_operator_media_playlist_rows",side_effect=AssertionError),
              patch.object(server,"_history_youtube_budget_status",side_effect=AssertionError),
              patch.object(server.YOUTUBE_GATEWAY,"status",side_effect=AssertionError)):
            current=api("/api/history/worker-console?limit=20")
            history=api("/api/history/status")
            self.assertEqual(current["ruleGameCatchup"],history["ruleGameCatchup"])
            self.assertEqual(current["ruleCollectionCatchup"],history["ruleCollectionCatchup"])
            self.assertEqual(api("/api/status")["version"],server.APP_VERSION)
            return current

    def test_no_cold_or_warm_reads(self):
        cold=self.assert_no_inline_reads()
        self.assertTrue(cold["ruleCollectionCatchup"]["pending"])
        self.assertFalse(cold["ruleCollectionCatchup"]["complete"])
        self.assertTrue(cold["youtubeSearchBudget"]["pending"])
        self.repo.set_catalog_meta(server._history_rule_collection_catchup_key(),"1")
        key=server._history_cursor_meta_key("EPL","upper")
        self.repo.set_catalog_meta(key,"2026-11-01")
        with patch.object(self.repo,"_read_connect",wraps=self.repo._read_connect) as read:
            server._refresh_operator_metadata()
            self.assertEqual(read.call_count,1)
        ready=self.assert_no_inline_reads()
        self.assertTrue(ready["ruleCollectionCatchup"]["complete"])
        self.assertGreater(ready["metadataSampledAt"],0)
        self.assertEqual(ready["ruleGameCatchup"]["leagues"]["EPL"]["cursor"]["upperDate"],"2026-11-01")
        self.assertEqual(ready["recovery"]["cursors"]["EPL"]["upperDate"],"2026-11-01")
        self.repo.set_catalog_meta(key,"2026-12-31")
        # Recovery actions and the scheduler must see the new cursor immediately.
        self.assertEqual(server._history_recovery_status()["cursors"]["EPL"]["upperDate"],"2026-12-31")
        self.assertEqual(server._history_cursor_settings("EPL")["upperDate"],"2026-12-31")

    def test_failure_preserves_last_good_sample(self):
        server._refresh_operator_metadata()
        old=server._OPERATOR_METADATA
        with patch.object(server,"_operator_media_playlist_rows",side_effect=OSError):
            with self.assertRaises(OSError):
                server._refresh_operator_metadata()
        self.assertIs(old,server._OPERATOR_METADATA)

    def test_cloud_settings_do_not_change_desktop_or_http_thread_priority(self):
        with (patch.object(server.sys,"setswitchinterval") as configure,
              patch.object(server.sys,"getswitchinterval",return_value=0.005),
              patch.object(server.os,"setpriority",create=True) as nice):
            with patch.object(server,"CLOUD_MODE",False):
                server._configure_http_latency()
                server._lower_background_priority()
                configure.assert_not_called()
            with patch.object(server,"CLOUD_MODE",True):
                server._configure_http_latency()
                server._lower_background_priority()
                if sys.implementation.name=="cpython":
                    configure.assert_called_once_with(0.001)
            nice.assert_not_called()

    def test_server_timing_is_returned(self):
        with server.ThreadingHTTPServer(("127.0.0.1",0),server.Handler) as svc:
            worker=threading.Thread(target=svc.serve_forever,args=(.03,),daemon=True)
            worker.start()
            conn=http.client.HTTPConnection("127.0.0.1",svc.server_port,timeout=3)
            try:
                conn.request("GET","/api/status")
                resp=conn.getresponse()
                self.assertTrue(json.loads(resp.read())["ok"])
                self.assertRegex(resp.getheader("Server-Timing"),r"app;dur=[0-9.]+, thread-cpu;dur=[0-9.]+")
            finally:
                conn.close()
                svc.shutdown()
                worker.join(2)


class Ribbon(unittest.TestCase):
    day="2026-12-31"

    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store=ribbon.RibbonSnapshotStore(Path(temp.name)/"r.db")
        p=patch.object(ribbon,"_STORE",self.store)
        p.start()
        self.addCleanup(p.stop)
        self.store.put(self.payload(1))

    def payload(self,revision,day=None):
        return ribbon._project({"date":day or self.day,"generatedAt":time.time()-20,
            "sourceRevision":str(revision),"scoreRowsByLeague":{"NBA":[{"status":"Halftime","name":'Café "A"'}]},
            "eventPlans":{"NBA:1":{"cache":{"test":True},"score":revision}}})

    def test_only_cache_metadata_is_encoded_per_hit(self):
        stored=self.store.get(self.day)
        def check(obj):
            if isinstance(obj,dict):
                self.assertNotIn("eventPlans",obj)
                self.assertNotIn("snapshots",obj)
            return json.dumps(obj)
        with (patch.object(ribbon,"_json_dumps",side_effect=check),
              patch.object(self.store,"_connect",side_effect=AssertionError),
              patch.object(server,"send_bytes") as send):
            ribbon._serve(server,None,urlparse("/api/ribbon-snapshot?date="+self.day))
            body=json.loads(send.call_args.args[1])
            self.assertEqual(body["cache"]["state"],"RIBBON_SNAPSHOT_HIT")
            self.assertGreaterEqual(body["cache"]["ageSeconds"],19)
            self.assertEqual(body["eventPlans"],stored["eventPlans"])
            ribbon._serve_bundle(server,None,urlparse("/api/ribbon-snapshot/bundle?past=0&future=0&center="+self.day))
            bundle=json.loads(send.call_args.args[1])
            self.assertEqual(bundle["snapshots"][self.day],stored)
            self.assertEqual(bundle["count"],1)

    def test_cached_reads_do_not_wait_for_writer(self):
        with ThreadPoolExecutor(2) as pool:
            with self.store.lock:
                one=pool.submit(self.store.get,self.day)
                many=pool.submit(self.store.get_many,[self.day])
                self.assertEqual(one.result(1),many.result(1)[self.day])

    def test_published_revisions_survive_replacement_and_eviction(self):
        old=self.store.get(self.day)
        new=self.payload(2)
        self.store.put(new)
        self.assertEqual(json.loads(self.store.body(self.day,old)),old)
        self.assertEqual(json.loads(self.store.body(self.day,new)),new)
        self.store.MAX_DAYS=1
        self.store.put(self.payload(3,"2026-12-30"))
        self.assertNotIn(self.day,self.store._wire)
        self.assertEqual(self.store.get(self.day),new)
        self.assertEqual(len(self.store._wire),1)

    def test_standby_uses_committed_rows_without_db_writes(self):
        with patch.dict(os.environ,SBB_RELEASE_STANDBY="1"):
            miss=self.store.path.with_name("missing.sqlite3")
            with self.assertRaises(sqlite3.OperationalError):
                ribbon.RibbonSnapshotStore(miss)
            self.assertFalse(miss.exists())
            standby=ribbon.RibbonSnapshotStore(self.store.path)
            self.assertEqual(standby.get(self.day),self.store.get(self.day))
            with patch.object(ribbon,"_STORE",standby),patch.object(ribbon,"_engine",side_effect=AssertionError):
                self.assertIsNone(ribbon._refresh_from_day_state("2026-12-30"))
                ribbon._focus_missing("2026-12-30")
            with closing(standby._connect()) as conn:
                self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0],1)
                with self.assertRaises(sqlite3.OperationalError):
                    conn.execute("DELETE FROM ribbon_snapshot WHERE day='absent'")
            with self.assertRaises(RuntimeError):
                standby.put(self.payload(2))


if __name__=="__main__":
    unittest.main()
