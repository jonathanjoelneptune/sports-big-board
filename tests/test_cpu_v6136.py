"""Inspector restart and repair matching use synthetic, offline data."""
from contextlib import closing
import gzip
import io
import json
import os
from pathlib import Path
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
