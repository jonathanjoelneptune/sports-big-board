"""Real SQLite repair/green-gap coordination. --measure works on both releases."""
from contextlib import closing
from collections import Counter
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
from statistics import median
import sys
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {
        'SBB_RELEASE_STANDBY':'1', 'SBB_STATE_DIR':temp}), patch('threading.Thread.start'):
    (Path(temp) / 'cache').mkdir()
    import media_audit_service as audit

LEGACY = 'R20 playback-evidence corroboration strategy upgrade: immediate one-time retry'
SALVAGE = '{"strategy":"R21_KNOWN_CANDIDATE_SALVAGE"}'
NOW = 1798819200
DAY = datetime.fromtimestamp(NOW, audit.AUDIT_TZ).date()


class RepairTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name)/'history.sqlite3'
        self.repo = audit.HistoryRepository(self.db)
        self.store = audit.AuditStore(self.db)
        self.store.ensure_repair_schema()
        for p in (patch.object(audit, '_now', return_value=NOW),
                  patch.object(audit, 'repair_pressure', return_value='', create=True)):
            p.start()
            self.addCleanup(p.stop)

    def add(self, key, age=5, health='NO_MEDIA', state='PENDING', retry=0, reason=''):
        day = (DAY-timedelta(days=age)).isoformat()
        with closing(self.store.connect()) as conn, conn:
            conn.execute("""INSERT INTO history_catalog_event(canonical_event_key,league,event_id,event_date)
                         VALUES(?,'NBA',?,?)""", (key,key,day))
            return conn.execute("""INSERT INTO history_media_repair_queue(
                canonical_event_key,league,event_id,event_date,health,target,priority,state,next_retry_at,reason,details_json)
                VALUES(?,'NBA',?,?,?,?,?,?,?,?,?)""", (key,key,day,health,self.store._repair_target(health),
                self.store._repair_priority(health),state,retry,reason,SALVAGE)).lastrowid

    def row(self, key):
        with closing(self.store.connect()) as db:
            return dict(db.execute('SELECT * FROM history_media_repair_queue WHERE canonical_event_key=?',(key,)).fetchone())

    def test_lease_blocks_both_directions_and_preserves_active_job(self):
        self.add('first', age=1)
        self.add('second')
        self.assertTrue(self.repo.claim_event('first','green',now=NOW))
        job = self.store.claim_repair_job()
        self.assertEqual(job['canonical_event_key'],'second')
        self.assertFalse(self.repo.claim_event('second','green',now=NOW))
        self.assertEqual(self.store.seed_repair_queue()['recoveredActive'],0)
        self.assertEqual(self.row('second')['state'],'SEARCHING')
        self.assertIsNone(self.store.claim_repair_job())
        self.assertTrue(self.store.release_repair_claim(job))
        self.assertTrue(self.repo.claim_event('second','green',now=NOW))
        self.assertFalse(self.store.release_repair_claim(job))
        self.assertFalse(self.repo.claim_event('second','another',now=NOW))
        self.assertEqual(self.row('second')['last_error'],'REPAIR_INTERRUPTED')

    def test_priorities_pressure_and_expiry(self):
        self.add('archive-empty',age=80)
        self.add('recent-broken',age=1,health='UNPLAYABLE')
        self.add('recent-upgrade',age=1,health='DEGRADED')
        with patch.object(audit,'repair_pressure',return_value='resource-pressure'):
            self.assertIsNone(self.store.claim_repair_job())
        with patch.object(audit,'repair_pressure',return_value='media-playback'):
            job = self.store.claim_repair_job()
            self.assertEqual(job['canonical_event_key'],'recent-broken')
            self.assertIsNone(self.store.claim_repair_job())
        self.assertEqual(self.store.claim_repair_job()['canonical_event_key'],'archive-empty')
        with patch.object(audit, '_now',return_value=NOW+audit.REPAIR_LEASE_SECONDS+1):
            self.assertEqual(self.store.seed_repair_queue()['recoveredActive'],2)
            self.assertFalse(self.store.renew_repair_claim(job))
            next_job=self.store.claim_repair_job()
            self.assertEqual(next_job['id'],job['id'])
            self.assertNotEqual(next_job['lease_owner'],job['lease_owner'])
            self.assertFalse(self.store.release_repair_claim(job))
            self.assertEqual(self.row('recent-broken')['state'],'SEARCHING')
            self.assertTrue(self.store.renew_repair_claim(next_job))

    def test_media_pressure_signal_is_shared_with_repair(self):
        import sbb_load
        self.add('older',age=30)
        with patch.object(audit,'repair_pressure',sbb_load.pressure), patch.object(audit,'STATE_DIR',self.db.parent):
            sbb_load.note_viewer(self.db.parent)
            self.assertIsNone(self.store.claim_repair_job())

    def test_recent_pass_reuses_provider_results_without_skipping_other_sources(self):
        self.add('game')
        with closing(self.store.connect()) as db, db:
            db.execute('UPDATE history_catalog_event SET last_discovery_at=?',(NOW-120,))
        job = self.store.claim_repair_job()
        worker = Mock()
        worker.store=self.store
        worker.stats=Counter()
        worker._salvage_known_candidates.return_value=(None,[])
        worker._deep_catalog_candidates.return_value=[]
        worker._eligible_known_candidates.return_value=([],{})
        worker._youtube_index_candidates.return_value=[]
        worker.team_sources.candidates_for_event.return_value={}
        worker._youtube_fallback_candidates.return_value={}
        worker._retry_at.return_value=NOW+600
        with patch.object(audit,'get_secret',return_value='fixture'):
            audit.MediaRepairEngine._repair_by_discovery(worker,job)
        worker._discover_once.assert_not_called()
        worker._youtube_index_candidates.assert_called_once()
        self.assertEqual(worker.stats['providerPassesReused'],1)

    def test_restore_only_proven_early_retries_and_preserve_normal_cooldown(self):
        self.add('cooling',state='WAITING_RETRY',retry=NOW+300)
        self.add('no-evidence',reason=LEGACY)
        self.add('interrupted',state='SEARCHING')
        for name,delta,new in [('due',8*86400,0),('later',123,0),('new',123,1)]:
            job_id=self.add(name,age=90,reason=LEGACY)
            with patch.object(audit,'_now',return_value=NOW-delta):
                self.store.record_repair_source_attempt(job_id,name,'GENERIC_YOUTUBE_SEARCH',new_count=new)
        stats = self.store.seed_repair_queue()
        self.assertEqual(stats['cooldownsRestored'],1)
        self.assertEqual(stats['recoveredActive'],1)
        self.assertEqual(self.row('later')['next_retry_at'],NOW-123+audit.REPAIR_HISTORICAL_RETRY_SECONDS)
        for key in ('due','no-evidence','new','interrupted'):
            self.assertEqual(self.row(key)['state'],'PENDING')
        self.assertEqual(self.store.seed_repair_queue()['cooldownsRestored'],0)
        self.assertEqual(self.row('cooling')['next_retry_at'], NOW+300)
        self.assertEqual(audit.AuditStore(self.db).seed_repair_queue()['cooldownsRestored'],0)

    def test_old_assessment_does_not_reopen_a_repair(self):
        self.add('game')
        with closing(self.store.connect()) as db, db:
            db.execute("INSERT INTO history_media_audit_run(id) VALUES (7)")
            db.execute("""INSERT INTO history_media_audit_queue(
                run_id,ordinal,canonical_event_key,event_date,league,event_id,state,health,completed_at)
                VALUES(7,1,'game','2026-12-01','NBA','game','DONE','DEGRADED',?)""",(NOW-80,))
        self.assertEqual(self.store.seed_repair_queue()['seeded'],1)
        self.store.update_repair_job(self.row('game')['id'],state='REPAIRED',health='HEALTHY')
        self.assertEqual(self.store.seed_repair_queue()['seeded'],0)
        self.assertEqual(self.row('game')['state'],'REPAIRED')

    def test_age_backoff_and_budget(self):
        recent = str(DAY)
        older = str(DAY-timedelta(days=5))
        self.assertEqual(audit._repair_delay(recent,10,NOW),audit.REPAIR_RECENT_RETRY_SECONDS)
        self.assertEqual([audit._repair_delay(older,n,NOW) for n in (1,2,3,10)],
                         [audit.REPAIR_MIDAGE_RETRY_SECONDS*n for n in (1,2,4,4)])
        worker=Mock()
        worker.stats={'youtubeSearchQuotaBlocks':0}
        worker.youtube.budget_status.return_value={'otherRemaining':0,'remaining':20}
        with patch.object(audit,'get_secret',return_value='fixture'):
            lookup=audit.MediaRepairEngine._youtube_fallback_candidates
            self.assertEqual(lookup(worker,{'health':'DEGRADED','attempt_count':8})['reason'],'DEGRADED_SEARCH_DEFERRED')
            self.assertTrue(lookup(worker,{'health':'NO_MEDIA'})['quotaBlocked'])
            worker.youtube.fetch_json.assert_not_called()

    def measure(self):
        # Approximate observed state counts. No provider, catalog downloads or live writes.
        with closing(self.store.connect()) as db, db:
            rows=[(str(i),'WAITING_RETRY' if i<69 else 'SEARCHING' if i<71 else 'PENDING',
                   NOW+86400 if i<69 else 0,SALVAGE) for i in range(3062)]
            db.executemany("""INSERT INTO history_media_repair_queue(
                canonical_event_key,state,next_retry_at,details_json,health,target,priority)
                VALUES(?,?,?,?,'NO_MEDIA','ANY',100)""",rows)
            db.executemany("""INSERT INTO history_catalog_event(canonical_event_key,league,event_id,event_date)
                VALUES(?,'NBA',?,'2026-09-01')""",[(i,i) for i,_,_,_ in rows])
            db.execute("""UPDATE history_catalog_event SET claim_owner='media-repair:active',claim_expires_at=?
                WHERE event_id IN ('69','70')""",(NOW+120,))
        elapsed=[]
        for i in range(10):
            start=time.monotonic()
            stats=self.store.seed_repair_queue()
            elapsed.append((time.monotonic()-start)*1000)
            if i==0:
                print('First seed',json.dumps(stats),'eligible',self.store.repair_liveness()['eligibleNow'])
        print('Steady-state median reconciliation ms', round(median(elapsed[1:]),2))


if __name__=='__main__':
    if '--measure' in sys.argv:
        case=RepairTests()
        try:
            case.setUp()
            case.measure()
        finally:
            case.doCleanups()
    else:
        unittest.main()
