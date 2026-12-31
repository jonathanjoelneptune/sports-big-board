"""Provider budgets shared by discovery and repair in the same deployment."""
from contextlib import closing
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError
import json
import math
import sqlite3
import threading
import time


def retry_after(headers, now, fallback):
    value = (headers or {}).get('Retry-After', '')
    try:
        seconds = int(value)
    except (ValueError, TypeError):
        try:
            seconds = parsedate_to_datetime(value).timestamp() - now
        except (ValueError, TypeError, AttributeError, OverflowError):
            seconds = 0
    try:
        reset = int((headers or {}).get('x-ratelimit-requests-reset', ''))
    except (ValueError, TypeError):
        reset = 0
    if reset >= 10**12:
        reset //= 1000
    if reset >= 10**9:
        reset -= now
    return now + max(fallback, seconds, reset)


class HighlightlyGate:
    """Serialize requests and retain the provider's retry window across restarts."""
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.state = dict(limited=False, remaining=None, limit=None, since=0, until=0, failures=0)
        try:
            prior = json.loads(self.path.read_text())
            if isinstance(prior, dict) and float(prior.get('until') or 0) > time.time():
                self.state.update({k: prior[k] for k in self.state if k in prior})
        except (OSError, ValueError, TypeError):
            pass

    def seconds(self):
        return max(0, math.ceil(float(self.state['until']) - time.time()))

    def _save(self):
        try:
            tmp = self.path.with_suffix('.tmp')
            tmp.write_text(json.dumps(self.state))
            tmp.replace(self.path)
        except OSError:
            pass  # The in-memory circuit still holds.

    def _hold(self, headers):
        failures = self.state['failures'] + 1
        now = time.time()
        until = retry_after(headers, now, min(6*3600, 900 * (2 ** min(5, failures - 1))))
        self.state.update(limited=True, since=now, until=until, failures=failures, remaining='0')
        self._save()

    def open(self, opener, req, timeout):
        with self.lock:
            left = self.seconds()
            if left:
                raise HTTPError(req.full_url, 429, 'Highlightly cooldown', {'Retry-After': str(left)}, None)
            try:
                response = opener(req, timeout=timeout)
            except HTTPError as exc:
                if exc.code == 429:
                    self._hold(exc.headers)
                raise
            headers = response.headers
            remaining = headers.get('x-ratelimit-requests-remaining', '')
            self.state.update(remaining=remaining, limit=headers.get('x-ratelimit-requests-limit', ''))
            if str(remaining) == '0':
                self._hold(headers)
            elif self.state['limited']:
                self.state.update(limited=False, since=0, until=0, failures=0)
                self._save()
            return response


class SearchBudget:
    """One Pacific-day ledger for all search.list calls, including Media Repair.

    A transaction commits before a request starts. No network calls run under a
    lock. The limit is a local ceiling, never a claim about remaining API credits.
    """
    def __init__(self, directory, limit):
        self.path = Path(directory) / 'youtube-search-budget.sqlite3'
        self.limit = max(0, int(limit))
        self.reserve = math.ceil(self.limit * .4)

    def _initial(self, day, now):
        # Preserve previously spent quota and any known provider reset when
        # migrating from separate repair and API cooldown files.
        used = recent = 0
        until = 0.0
        legacy = self.path.parent / 'history_youtube_budget.json'
        if legacy.is_file():
            value = json.loads(legacy.read_text())
            if value.get('date') == day:
                used = max(0, int(value.get('used') or 0))
                recent = min(used, max(0, int((value.get('usedByBucket') or {}).get('recent') or 0)))
        for name in ('youtube_gateway_state.json', 'media-repair-youtube-state.json'):
            path = self.path.parent / name
            if path.is_file():
                value = json.loads(path.read_text())
                op = value.get('operations', {}).get('search') or {}
                until = max(until, float(op.get('until') or 0), float(op.get('resetAt') or 0))
        return used, recent, until if until > now else 0

    def _report(self, day, now, used, recent, until, admitted=False):
        return {'date': day, 'limit': self.limit, 'used': used, 'recentUsed': recent,
                'reservedForRecent': self.reserve, 'remaining': max(0, self.limit-used),
                'otherRemaining': max(0, min(self.limit-used, self.limit-self.reserve-(used-recent))),
                'cooldownSeconds': max(0, math.ceil(until-now)), 'admitted': admitted}

    def transaction(self, day, now, *, reserve=None, hold=0, initialize=False):
        if reserve is None and not hold and not initialize:
            # The public health endpoint must neither create a ledger nor take
            # its writer lock. Opening a zero-size or unreadable DB fails closed.
            row = None
            if self.path.exists():
                with closing(sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro', uri=True, timeout=.2)) as db:
                    row = db.execute('SELECT used,recent,until FROM requests WHERE day=?', (day,)).fetchone()
            return self._report(day, now, *(row or self._initial(day, now)))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS requests(day TEXT PRIMARY KEY, used INTEGER, recent INTEGER, until REAL)')
            row = db.execute('SELECT used,recent,until FROM requests WHERE day=?', (day,)).fetchone()
            if not row:
                row = self._initial(day, now)
                db.execute('INSERT INTO requests VALUES(?,?,?,?)', (day, *row))
                db.execute('DELETE FROM requests WHERE day<?', (day,))
            used, recent, until = row
            until = max(until, hold)
            room = max(0, self.limit - used)
            other = max(0, min(room, self.limit - self.reserve - (used - recent)))
            admitted = False
            if reserve is not None and now >= until and (room if reserve else other):
                used += 1
                recent += int(reserve)
                admitted = True
            if admitted or hold:
                db.execute('UPDATE requests SET used=?, recent=?, until=? WHERE day=?', (used, recent, until, day))
            return self._report(day, now, used, recent, until, admitted)
