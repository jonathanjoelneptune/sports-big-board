"""Audit pacing, summary accuracy and matching. Run --measure on either release."""
from contextlib import closing
from collections import Counter
import os
from pathlib import Path
from statistics import median
import sys
import tempfile
import time
import unittest
from unittest.mock import patch, Mock, call

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {
        'SBB_RELEASE_STANDBY':'1', 'SBB_STATE_DIR':temp}), patch('threading.Thread.start'):
    (Path(temp) / 'cache').mkdir()
    import media_audit_service as audit


def event():
    return {'event_date':'2026-12-14', 'event':{
        'away':{'displayName':'Chicago Bulls','abbreviation':'CHI'},
        'home':{'displayName':'Boston Celtics','abbreviation':'BOS'}}}


TITLE='Chicago Bulls vs Boston Celtics | Full Game Highlights'


class PacingTests(unittest.TestCase):
    def samples(self, times, ticks):
        pacer=audit.AuditCpuPacer()
        with patch.object(audit.time,'monotonic',side_effect=times), patch.object(pacer,'_ticks',side_effect=ticks):
            return [pacer.sample() for _ in times]

    def test_sustained_load_and_recovery(self):
        self.assertEqual(self.samples([0,1,5,10,15,20],[(100,50),(200,60),(300,68),(400,98),(500,128)]),
                         [False,False,False,True,True,False])

    def test_stale_missing_and_middle_band_recover(self):
        for t, tick in ((60,(400,70)),(15,OSError()),(15,(50,1))):
            self.assertEqual(self.samples([0,5,10,t],[(100,50),(200,60),(300,68),tick]),
                             [False,False,True,False])
        self.assertEqual(self.samples([0,5,10,40,70],[(100,50),(200,60),(300,68),(400,88),(500,108)]),
                         [False,False,True,True,False])

    def test_secondary_pauses_before_claim_and_preserves_viewer_lane(self):
        for pressure in ('','media-playback','storage-pressure'):
            worker=Mock(worker_index=2,stats=Counter(),last_seed_at=time.time(),seed_owner=False)
            worker.stop_event.is_set.side_effect=[False,True]
            worker._write.return_value=None
            with patch.object(audit.AUDIT_PACER,'sample',return_value=True), \
                 patch.object(audit,'REPAIR_ENABLED',True), patch.object(audit,'REPAIR_WORKER_COUNT',2,create=True), \
                 patch.object(audit,'repair_pressure',return_value=pressure):
                audit.MediaRepairEngine.run(worker)
            worker.stop_event.wait.assert_called_once_with(10)
            if pressure=='media-playback':
                worker._write.assert_called_once_with('claim next repair job','claim_repair_job')
            else:
                worker._write.assert_not_called()

    def test_primary_releases_before_backoff(self):
        worker=Mock(worker_index=1,stats=Counter(),last_seed_at=time.time(),seed_owner=False)
        worker.stop_event.is_set.side_effect=[False,True]
        job=dict(id=1,game="game",canonical_event_key="one",health="NO_MEDIA",target="RECERTIFY",attempt_count=1)
        worker._write.return_value=job
        with patch.object(audit.AUDIT_PACER,'sample',return_value=True), \
             patch.object(audit,'REPAIR_ENABLED',True), patch.object(audit,'repair_pressure',return_value=''):
            audit.MediaRepairEngine.run(worker)
        worker._recertify_existing.assert_called_once_with(job)
        worker.assert_has_calls([
            call._write('release repair event lease','release_repair_claim',job,event_key='one'),
            call.stop_event.wait(2),
        ])
        worker.stop_event.wait.assert_called_once_with(2)
        self.assertIsNone(worker._lease)

    def test_status_starts_immediately_and_wakes_on_request(self):
        cache=audit.AuditStatusCache(Mock())
        cache.request_refresh()
        self.assertTrue(cache.wake_event.is_set())
        with patch.object(audit.AUDIT_PACER,'sample',return_value=True), \
             patch.object(audit,'STATUS_CACHE_REFRESH_SECONDS',5), \
             patch.object(cache,'refresh') as refresh, patch.object(cache.wake_event,'wait') as wait, \
             patch.object(cache.stop_event,'is_set',side_effect=[False,False,True]):
            cache.run()
        wait.assert_called_once_with(10)
        self.assertEqual(refresh.call_count,2)
        self.assertFalse(cache.wake_event.is_set())

    def test_date_rejection_and_context_lifetime(self):
        worker=object.__new__(audit.MediaRepairEngine)
        context=event()
        with patch.object(audit,'_search_norm',wraps=audit._search_norm) as norm:
            self.assertEqual(worker._match_candidate(context,TITLE,published_at='2026-12-13'),0)
            norm.assert_not_called()
        with patch.object(worker,'_event_terms',wraps=worker._event_terms) as terms:
            base=worker._match_candidate(context,TITLE)
            self.assertGreater(base,.75)
            for day, delta in [('2026-12-14',.06),('2026-12-15',.06),('2026-12-16',.02),('bad',-.04)]:
                self.assertAlmostEqual(worker._match_candidate(context,TITLE,published_at=day),base+delta)
            self.assertEqual(worker._match_candidate(context,TITLE,published_at='2026-12-01',strict_date=False),base)
            self.assertEqual(terms.call_count,1)
            self.assertEqual(worker._match_candidate({'event':{}},TITLE),0)
            self.assertEqual(terms.call_count,2)

    def test_summary_counts(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'history.sqlite3'
            audit.HistoryRepository(path)
            store=audit.AuditStore(path)
            with closing(store.connect()) as db, db:
                db.executemany("INSERT INTO history_media_canonical_package(canonical_event_key,health,certified_at) VALUES(?,?,?)",
                               [('a','OK',1),('b','OK',time.time()),('c','NO_MEDIA',0)])
                db.execute("INSERT INTO history_source_media(asset_key,runtime_state) VALUES ('a','FAILED'),('b','PLAYED')")
                db.execute("INSERT INTO history_media_audit_run(id) VALUES (1)")
                db.execute("INSERT INTO history_media_audit_queue(run_id,ordinal,canonical_event_key,event_date,league,event_id,state,health) VALUES(1,1,'a','2026-12-01','NBA','a','DEFERRED','INCONCLUSIVE')")
            self.assertEqual(store.summary(),dict(games=0, certifiedGames=2, staleGames=1,health={'OK':2,'NO_MEDIA':1},
                            failedAssets=1,playedAssets=1,inconclusiveGames=1,deferredInfraGames=1))


def measure():
    worker=object.__new__(audit.MediaRepairEngine)
    description='Catch the highlights and subscribe for more game recaps. ' * 12
    dates=[f'2026-12-{i%7+12}' for i in range(500)]
    elapsed=[]
    for _ in range(5):
        game=event()
        start=time.process_time()
        score=sum(worker._match_candidate(game,TITLE,description,d) for d in dates)
        elapsed.append(time.process_time()-start)
    print('500 matches median cpu ms', round(median(elapsed)*1000,2),'sum',round(score,4))


if __name__=='__main__':
    if '--measure' in sys.argv:
        measure()
    else:
        unittest.main()
