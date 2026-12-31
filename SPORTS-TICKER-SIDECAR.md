# Sports Ticker operations

The ticker collects and publishes news independently of the Google Cloud VM.
The browser reads the edition on GitHub. Changing the scoreboard date does
not change the news feed.

## Refresh and recovery

The active workflow is **Sports Ticker Sidecar Refresh** in
`.github/workflows/sports-ticker-refresh.yml`. GitHub schedules it at minutes
07, 27 and 47 of each hour. Actual start times depend on the Actions queue.
Cloudflare and operators can still dispatch that workflow on `main`.
The old Scheduler v2 workflow stays disabled.

The workflow serializes runs and checks the latest published source check
after acquiring the lock. It skips duplicate requests within 17 minutes.
After a successful dispatch, the scheduled backup allows 30 minutes for the
next dispatch. Changes to ticker scripts, workflow or tests can also start a run.

Scheduled and push runs use public ESPN and official sources. They receive no
OpenAI or Highlightly credentials. Dispatched runs can use the existing
`OPENAI_API_KEY` and `HIGHLIGHTLY_API_KEY` secrets and the optional
`SPORTS_TICKER_EDITOR_MODEL` variable. Provider rejections trigger a cooldown
in the run log. The deterministic selector can publish grounded stories if
the editor is unavailable. Failed source validation preserves the last good edition.

## Outputs and freshness

The bot stages only these three paths. Data-only updates skip the VM and
Pages deployment workflow.

- `data/sports-ticker.json` contains the public edition. Compare `checkedAt`
  (last successful source validation), `generatedAt` (edition generation)
  and each story's `occurredAt` (event time).
- `data/sports-ticker.txt` is a readable rendering of the same edition.
- `data/sports-ticker-run-log.json` records bounded diagnostics, source
  statuses, cooldowns and the most recent run result. The large raw provider
  logs exist only in temporary storage during collection.

The browser tries raw GitHub, the GitHub Contents endpoint, then the public
JSON snapshot shipped with Pages. An older snapshot cannot replace a newer
edition. The ticker shows **Feed delayed** if its last successful check is
over an hour old and removes stories outside the 24-hour window. The public
watchdog also reports a stale ticker after an hour.

## Verification

Run `python3 tests/test_sports_ticker_current.py` from the repository root
with Python 3 and Node.js installed. This uses simulated provider responses.
For an operational check, inspect the latest successful workflow run and
compare the JSON timestamps on `main` with the browser's
`window.SBB_SPORTS_TICKER.snapshot()`. If the workflow is absent, run
**Sports Ticker Sidecar Refresh** on `main` and check the bounded diagnostics.
