#!/usr/bin/env python3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
deploy = (ROOT / 'cloud' / 'gcp' / 'DEPLOY-FROM-GITHUB.sh').read_text(encoding='utf-8')
backup = (ROOT / 'cloud' / 'vm' / 'backup_state.py').read_text(encoding='utf-8')
materializer = (ROOT / 'tools' / 'apply_v6116_release.py').read_text(encoding='utf-8')

# Only the verified daily job owns backup retention. Deployments preserve all copies.
preflight = (ROOT / 'cloud/vm/storage_preflight.py').read_text()
assert 'prune_daily_backups' not in deploy and '-delete' not in deploy
assert 'db.stat().st_size + GIB // 2' in preflight
assert 'max(GIB, usage.total // 5' in preflight
assert 'storage_preflight.py' in deploy
checker = (ROOT / "tools/ensure_history_v4.py").read_text()
assert "PRAGMA quick_check" not in preflight
assert "PRAGMA quick_check" in checker and "PRAGMA foreign_key_check" in checker
assert "--check-only" in deploy and "before.get('sqliteOk') is not True" in deploy

for forbidden in (
    'rm -f -- "$STATE_DIR/cache/history.sqlite3"',
    'rm -f "$STATE_DIR/cache/history.sqlite3"',
    'rm -f -- "$STATE_DIR/cache/game-centers.sqlite3"',
    'rm -f "$STATE_DIR/cache/game-centers.sqlite3"',
):
    assert forbidden not in deploy, forbidden

# The routine daily job retains three timestamped restore points independently
# per catalog and cannot sweep migration/reconciliation backup artifacts.
for token in (
    "for family in ('history', 'game-centers')",
    "backups.glob(f'{family}-????????T??????Z.sqlite3')",
    'for path in daily[3:]:',
):
    assert token in backup, token
assert "backups.glob('*.sqlite3')" not in backup

# Historical v5.3.4 deploy-safety verification is deliberately upgraded by the
# v6.1.16 materializer rather than being weakened or deleted.
assert 'test_v534_complete_browse_deploy_safety.py' in materializer
assert 'REQUIRED_KB=1048576' in materializer

print('PASS v6.1.16 bounded SQLite backup retention + deploy headroom contract')
