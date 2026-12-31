"""The console must serve cold or stale snapshots without holding up ingestion."""
import ast
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sbb.history_repository import HistoryRepository


class DiagnosticReadTests(unittest.TestCase):
    def test_pages_return_during_uncommitted_write(self):
        with tempfile.TemporaryDirectory() as root:
            repo = HistoryRepository(Path(root) / 'history.sqlite3')
            conn = repo._connect()
            with ThreadPoolExecutor(max_workers=3) as pool:
                with repo._lock:
                    conn.execute('BEGIN IMMEDIATE')
                    try:
                        reads = [pool.submit(f) for f in (repo.assignment_reviews,
                                 repo.discovery_attempts, repo.collection_audit)]
                        queue = pool.submit(repo.source_enrichment_events, {'NHL': [('highlights', 1)]},
                                            floor_date='2026-12-25', today='2026-12-31')
                        self.assertEqual(queue.result(timeout=3), [])
                        for read in reads:
                            self.assertEqual(read.result(timeout=3)['rows'], [])
                    finally:
                        conn.rollback()
                        conn.close()

    def test_pending_is_never_claimed_as_complete(self):
        source = (ROOT / 'server.py').read_text()
        names = {'_history_served_catchup', '_history_rule_game_catchup_snapshot'}
        body = [f for f in ast.parse(source).body if isinstance(f, ast.FunctionDef) and f.name in names]
        scan = Mock(side_effect=AssertionError('Synchronous catchup scan'))
        ns = dict(_history_official_catchup_snapshot=scan, HISTORY_RULE_CATCHUP_VERSION=1)
        exec(compile(ast.Module(body=body, type_ignores=[]), 'server.py', 'exec'), ns)
        cached = ns['_history_served_catchup']
        pending = cached({})
        self.assertTrue(pending['pending'])
        self.assertEqual(ns['_history_rule_game_catchup_snapshot'](pending)['status'], 'PENDING')
        previous = {'status':'ACTIVE', 'total':7}
        self.assertEqual(cached({'officialCatchup': previous}), previous)
        scan.assert_not_called()
        routes = source.split('if parsed.path == "/api/history/worker-console":', 1)[1]
        self.assertGreaterEqual(routes.count('_history_served_catchup(operator_snapshot)'), 2)
        self.assertNotIn('official_catchup=_history_official_catchup_snapshot(', routes)


if __name__ == '__main__':
    unittest.main()
