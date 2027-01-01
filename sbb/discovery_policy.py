"""Bound repeat public searches. Keep official providers and recent games independent."""
from collections import OrderedDict
import threading
import time


PUBLIC = frozenset({'youtube-public-page', 'youtube-public-index'})


def variants(queries, window):
    """Rotate the starting phrase on retries instead of forever dropping variants."""
    if not window or not queries:
        return queries
    attempt, count = window
    first = (attempt * count) % len(queries)
    return (queries[first:] + queries[:first])[:count]


class Deferred(Exception):
    """A scheduled search was not performed. It is neither a miss nor exhaustion."""


class Strategies:
    """Process-local telemetry per source, league, objective and demand class.

    Cooldowns apply to generic web discovery alone. They must never suppress a
    native feed, a shared league/day cache hit, or a funded recent-game lookup.
    No network/SQLite work runs under this lock.
    """
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.rows = OrderedDict()

    def _row(self, key):
        if key not in self.rows:
            if len(self.rows) >= 256:
                self.rows.popitem(last=False)
            self.rows[key] = dict(attempts=0, upgrades=0, errors=0, items=0,
                                  consecutiveMisses=0, seconds=0.0, skipped={}, until=0.0)
        self.rows.move_to_end(key)
        return self.rows[key]

    def cooling(self, key):
        with self.lock:
            return self._row(key)['until'] > self.clock()

    def skip(self, key, reason):
        with self.lock:
            skip = self._row(key)['skipped']
            skip[reason] = skip.get(reason, 0) + 1

    def record(self, key, *, ok, items, improved, seconds):
        with self.lock:
            row = self._row(key)
            row['attempts'] += 1
            row['errors'] += int(not ok)
            row['items'] += items
            row['seconds'] += seconds
            if improved:
                row['upgrades'] += 1
                row.update(consecutiveMisses=0, until=0.0)
                return
            row['consecutiveMisses'] += 1
            misses = row['consecutiveMisses']
            if key[0] in PUBLIC and misses >= 3:
                # Give missing packages earlier probes than optional upgrades.
                base, ceiling = {'recent': (60, 300), 'empty': (300, 3600)}.get(key[3], (900, 21600))
                row['until'] = self.clock() + min(ceiling, base * 2 ** min(5, misses-3))

    def snapshot(self):
        now = self.clock()
        with self.lock:
            return [dict(provider=provider, league=league, objective=objective, bucket=bucket,
                         attempts=row['attempts'], upgrades=row['upgrades'], items=row['items'],
                         errors=row['errors'], skipped=dict(row['skipped']),
                         seconds=round(row['seconds'], 3), consecutiveMisses=row['consecutiveMisses'],
                         cooldownSeconds=max(0, round(row['until']-now, 1)))
                    for (provider, league, objective, bucket), row in self.rows.items()]
