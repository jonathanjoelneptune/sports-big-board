"""Offline regression tests for reference-only Silver discovery."""
from contextlib import closing
from datetime import date
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
with patch.dict(os.environ, {'SBB_RELEASE_STANDBY':'1'}):
    from sbb.history_repository import HistoryRepository
    from sbb.silver_programs import silver_candidates

NBA = 'UCWJ2lWNubArHWmf3FIHbfcQ'
NFL = 'UCDVYQ4Zhbm3S2dlz7P1GBDg'
DAY = '2026-12-27'


class SilverPrograms(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = HistoryRepository(Path(temp.name) / 'history.sqlite3')

    def add(self, video='m1cOZp_ecvI', day=DAY, **fields):
        row = dict(youtubeId=video, provider='YOUTUBE', title=f"NBA's Nightly Recap | {day}",
                   publishedAt='2026-12-28T06:08:05Z', verifiedPlayable=True, league='NBA',
                   sourceType='official-channel-activities-history', officialChannelId=NBA,
                   durationSeconds=1541, description='0:00 Away at Home\n2:05 Other',
                   narrationVerified=True, recapTier='gold', startSeconds=0)
        row.update(fields)
        return self.repo.put_collection_media('DAY_LEAGUE', 'NBA', day, [row])

    def test_approved_daily_reference_does_not_copy_playback_or_timing(self):
        self.assertEqual(self.add(title="NBA's Nightly Recap | December 27, 2026"), 1)
        db = self.repo._read_connect()
        self.assertEqual(db.execute('PRAGMA query_only').fetchone()[0], 1)
        calls = []
        db.set_trace_callback(calls.append)
        with patch.object(self.repo, '_read_connect', return_value=db):
            [ref] = silver_candidates(self.repo, '2027-01-01')
        self.assertEqual(len(calls), 1)
        self.assertIn('idx_collection_period', calls[0])
        self.assertEqual(ref, dict(league='NBA', id='m1cOZp_ecvI', channelId=NBA,
                         title="NBA's Nightly Recap | December 27, 2026", kind='DAILY_RECAP',
                         period='day', gameDate=DAY, firstDate=DAY, lastDate=DAY, periodKey=DAY))
        self.assertEqual(len(self.repo.roundup_media(DAY, 'NBA')), 1)

    def test_weekly_requires_explicit_nfl_season_and_week_not_iso_week(self):
        item = dict(youtubeId='nflweek0016', provider='YOUTUBE', channelId=NFL,
                    title='Week 16 Recap | 2026 NFL Season', league='NFL', verifiedPlayable=True,
                    publishedAt='2026-12-28T05:00:00Z')
        self.assertEqual(self.repo.put_collection_media('WEEK_LEAGUE','NFL',DAY,[item]), 1)
        [ref] = silver_candidates(self.repo, date(2027,1,1))
        self.assertEqual((ref['periodKey'], ref['season'], ref['week'],ref['kind']),
                         ('2026:W16',2026,16,'WEEKLY_RECAP'))
        self.assertEqual((ref['firstDate'],ref['lastDate']), ('2026-12-24','2026-12-30'))
        self.assertEqual(silver_candidates(self.repo, DAY)[0]['lastDate'], DAY)
        self.assertFalse(silver_candidates(self.repo, '2026-12-22'))

    def test_old_approvals_and_misleading_labels_are_insufficient(self):
        self.add('not-a-video', title='Daily Recap')  # Publication day alone cannot establish coverage.
        self.add('u1234567890', title='NBA Top 10 Plays of the Night | December 27, 2026')
        self.add('u1234567891', channelId='UCSpoof', officialLeagueSource=True)
        self.add('u1234567892', sourceType='official-team')
        self.add('u1234567893', sourceType='operator-playlist')
        self.add('u1234567894', validated=True, verifiedPlayable=False)
        self.add('u1234567895', provider='UNKNOWN')
        self.add('u1234567896', channelId='UCSpoof', officialChannelId='UCSpoof', source='ESPN')
        self.add('invalid')
        self.assertFalse(silver_candidates(self.repo, '2026-12-31'))
        [ref] = silver_candidates(self.repo, '2026-12-31', channels={'NBA':['UCSpoof']})
        self.assertEqual(ref['id'],'u1234567896')

    def test_conflicting_collection_or_assigned_game_excluded(self):
        self.add('u1234567891')
        self.add('u1234567892', day='2026-12-26')
        self.repo.put_scores(DAY,'NBA',[dict(scoreEventId='111', completed=True)])
        with closing(self.repo._connect()) as conn, conn:
            conn.execute("""INSERT INTO history_event_media(canonical_event_key,asset_key,association_state)
                            VALUES ('NBA:111','yt:u1234567891','ASSIGNED')""")
            conn.execute("""INSERT INTO history_collection_media(collection_key,asset_key)
                            SELECT collection_key,'yt:u1234567892' FROM history_collection WHERE period_key=?""", (DAY,))
        self.assertFalse(silver_candidates(self.repo, DAY))

    def test_runtime_failure_quarantine_and_mutated_source_cannot_reenter(self):
        for i in range(5):
            self.add('s%010d' % i)
        with closing(self.repo._connect()) as conn, conn:
            for i, change in enumerate(("runtime_state='FAILED'","catalog_state='QUARANTINED'",
                                        "asset_json='{bad'","channel_id='UCSpoof'", "provider_media_id='u1234567890'")):
                conn.execute('UPDATE history_source_media SET '+change+' WHERE asset_key=?',('yt:s%010d'%i,))
        self.assertFalse(silver_candidates(self.repo, DAY))

    def test_bounded_and_latest_first(self):
        for i in range(1,23):
            self.add('s%010d' % i,day='2026-12-%02d'%i)
        self.add('future00001',day='2027-01-03')
        self.assertEqual(len(silver_candidates(self.repo, DAY,limit=99)),12)
        self.assertEqual([r['gameDate'] for r in silver_candidates(self.repo, DAY,limit=2)],
                         ['2026-12-22','2026-12-21'])
        self.assertFalse(silver_candidates(self.repo, '2027-03-01'))
        with patch.object(self.repo, '_read_connect', side_effect=AssertionError):
            self.assertFalse(silver_candidates(self.repo, DAY,limit=0))


if __name__ == '__main__':
    unittest.main()
