"""Inspector restart and repair matching use synthetic, offline data."""
from contextlib import closing
import gzip
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {
        'SBB_RELEASE_STANDBY': '1', 'SBB_STATE_DIR': d}), patch('threading.Thread.start'):
    (Path(d) / 'cache').mkdir()
    from sbb import backend_snapshot_v523 as snap
    import media_audit_service as audit


def fixture(count):
    return dict(generatedAt=1, total=count, rows=[
        dict(date='2026-12-31', canonicalEventKey=f'NBA:{i}', title='Björk 🏀 },{"date":',
             tiers={'gold': [], 'green': [{'date': 'yesterday'}, {'date': 'today'}]})
        for i in range(count)])


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode()


class InspectorLoadTests(unittest.TestCase):
    def test_reordered_keys_large_rows_and_dense_nested_dates(self):
        data = fixture(50)
        data['rows'] = [dict(other=i, **row) for i, row in enumerate(data['rows'])]
        for row in data['rows']:
            row['tiers']['green'] *= 20
        data['rows'][4]['title'] = '🏀' * 8000
        raw = encode(data)
        with patch.object(snap, '_CHECKPOINT_BLOCK', 128), patch.object(
                snap.json, 'loads', wraps=json.loads) as loads:
            self.assertEqual(snap._read_checkpoint(io.BytesIO(raw)), data)
            self.assertLess(sum(len(c.args[0]) for c in loads.call_args_list), len(raw))
            for invalid in (raw[:-2] + b',]}', raw.replace(b'},{"other":', b'}{"other":', 1), raw[:-2]):
                with self.assertRaises(ValueError):
                    snap._read_checkpoint(io.BytesIO(invalid))

    def test_nested_markers_and_split_utf8_in_existing_checkpoint(self):
        expected = fixture(101)
        raw = encode(expected)
        read = json.loads
        for size in (7, 81, 257, 1024):
            with patch.object(snap, '_CHECKPOINT_BLOCK', size), patch.object(snap.json, 'loads', wraps=read) as calls:
                self.assertEqual(snap._read_checkpoint(io.BytesIO(raw)), expected)
                self.assertLess(max(len(c.args[0]) for c in calls.call_args_list), 2048)

    def test_empty_and_legacy_layouts(self):
        with patch.object(snap, '_CHECKPOINT_BLOCK', 17):
            for source in (fixture(0), fixture(1), dict(head={'other': 0, 'rows': []}, **fixture(2)),
                           dict(header=True, rows=fixture(3)['rows'], generatedAt=100)):
                for raw in (encode(source), json.dumps(source).encode()):
                    self.assertEqual(snap._read_checkpoint(io.BytesIO(raw)), source)

    def test_bad_checksum_or_incomplete_file_never_publishes_partial_rows(self):
        with tempfile.TemporaryDirectory() as d, patch.object(snap, '_CHECKPOINT_BLOCK', 200), \
                patch.object(snap, '_SNAPSHOT_PATH', Path(d) / 'snap.gz'), \
                patch.object(snap, '_CACHE', {'rows': ['last good']}):
            raw = encode(fixture(30))
            for data in (gzip.compress(raw)[:-5], gzip.compress(raw[:-2]),
                         gzip.compress(encode(dict(fixture(3), total=4)))):
                snap._SNAPSHOT_PATH.write_bytes(data)
                self.assertFalse(snap._load_disk())
                self.assertEqual(snap._CACHE['rows'], ['last good'])


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux helper')
class OverlayLoadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for setting in (patch.object(snap, '_SNAPSHOT_PATH', Path(directory.name) / 'snapshot.gz'),
                        patch.object(snap, '_HELPER_MIN', 0),
                        patch.object(snap, '_CACHE', {'rows': ['previous']}),
                        patch.dict(snap._STATE, ready=False, lastError=''),
                        patch.dict(os.environ, SBB_RELEASE_STANDBY='0')):
            setting.start()
            self.addCleanup(setting.stop)
        self.base = fixture(355)
        for i, row in enumerate(self.base['rows']):
            row.update(eventId=str(i), league='NBA')
        stamps = {r['canonicalEventKey']: 'one' for r in self.base['rows']}
        self.base['stamps'] = stamps
        self.assertTrue(snap._persist(self.base))
        changed = {r['canonicalEventKey']: dict(r, title='update 🎤' * 90) for r in self.base['rows'][1:]}
        payload = dict(self.base, stamps=dict.fromkeys(changed, 'two'), generatedAt=2,
                       checkpointAt=1, total=len(changed))
        snap._persist_overlay(payload, changed, ['NBA:0'], None)

    def test_real_helper_inline_and_disabled_standby_are_equivalent(self):
        self.assertTrue(snap._load_disk())
        self.assertEqual(snap._STATE['checkpointMode'], 'batched')
        self.assertEqual(snap._STATE['overlayMode'], 'batched')
        self.assertEqual(snap._STATE['loadPhase'], 'complete')
        self.assertEqual(snap._STATE['loadRows'], 355)
        self.assertEqual(snap._STATE['overlayRows'], 355)
        self.assertNotIn('NBA:0', snap._CACHE['stamps'])
        self.assertEqual(len(snap._CACHE['rows']), 354)
        loaded = snap._CACHE
        for standby in ('0', '1'):
            with patch.dict(os.environ, SBB_RELEASE_STANDBY=standby), patch.object(
                    snap, '_helper_stream', side_effect=OSError('disabled')) as helper:
                self.assertTrue(snap._load_disk())
                self.assertEqual(helper.call_count, 0 if standby == '1' else 2)
                self.assertEqual(snap._CACHE, loaded)

    def test_partial_stream_cannot_publish_incomplete_data(self):
        with closing(sqlite3.connect(snap._overlay_path())) as db, db:
            db.execute("UPDATE changes SET data=? WHERE event='NBA:354'", (b'bad crc',))
        self.assertTrue(snap._load_disk())
        self.assertEqual(snap._CACHE['rows'], self.base['rows'])
        self.assertIn('unreadable', snap._STATE['lastError'])
        previous = snap._CACHE
        snap._SNAPSHOT_PATH.write_bytes(snap._SNAPSHOT_PATH.read_bytes()[:-8])
        self.assertFalse(snap._load_disk())
        self.assertEqual(snap._STATE['loadPhase'], 'failed')
        self.assertIs(snap._CACHE, previous)


class RepairTests(unittest.TestCase):
    def test_longest_team_alias_and_word_boundaries(self):
        worker = object.__new__(audit.MediaRepairEngine)
        context = {'event_date': '2026-12-31', 'event': {
            'away': {'displayName': 'Miami Heat', 'abbreviation': 'MIA'},
            'home': {'displayName': 'Oklahoma City Thunder', 'abbreviation': 'OKC'}}}
        match = lambda title: worker._match_candidate(context, title)
        self.assertEqual(match('HEATER vs Thunder'), 0)
        self.assertEqual(match('Miami Heat v. Thunderbirds'), 0)
        self.assertAlmostEqual(match('Héat — THUNDER'), .72 + (4 + 7) / 200)
        self.assertAlmostEqual(match('Heat, Miami Heat vs OKC'), .72 + (10 + 3) / 200)
        self.assertAlmostEqual(match('Heat @ Thunder, Miami Heat vs Oklahoma City Thunder'),
                               .72 + 10 / 200 + .1)

    def test_like_search_is_case_insensitive_and_preserves_order_and_limit(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'history.sqlite3'
            audit.HistoryRepository(db)
            store = audit.AuditStore(db)
            with closing(store.connect()) as c, c:
                c.executemany('INSERT INTO history_source_media(asset_key, title, scope, published_at) VALUES(?,?,?,?)', [
                    ('a', 'heat @ thunder', 'GAME', '2026-12-12'),
                    ('b', 'Miami HEAT at Oklahoma City THUNDER', 'GAME', '2026-12-31'),
                    ('c', 'Heat at Thunder', 'OTHER', '2026-12-31'),
                    ('d', 'Lakers at Heat', 'GAME', '2026-12-31')])
            args = (['Heat'], ['Thunder'], '2026-12-31')
            self.assertEqual([r['assetKey'] for r in store.repair_catalog_search(*args)], ['b', 'a'])
            original = store.connect
            def case_sensitive(**kwargs):
                conn = original(**kwargs)
                conn.execute('PRAGMA case_sensitive_like=ON')
                return conn
            with patch.object(store, 'connect', side_effect=case_sensitive):
                self.assertEqual([r['assetKey'] for r in store.repair_catalog_search(*args, limit=1)], ['b'])


if __name__ == '__main__':
    unittest.main()
