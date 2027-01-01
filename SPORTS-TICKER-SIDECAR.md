# Sports Ticker operations

The board compares two independent editions. GitHub Actions publishes the
repository edition. A systemd timer on the VM publishes a second edition
without touching the game database. Both use the same Sports Ticker producer.
Changing the score date leaves the news feed alone.

## VM refresh

Deployment runs `cloud/vm/INSTALL-TICKER.sh` after verifying the API. It
enables `sports-big-board-ticker.timer`, which starts the first check after
10 seconds and checks again every five minutes. The producer skips collection
when its last successful source check is less than 17 minutes old. Normal
collection therefore runs about every 20 minutes. A failed attempt preserves
the previous edition and retries at the next check.

The service runs as `sportsbigboard` with an empty environment except for
the executable path, locale and `SBB_TICKER_TRIGGER=vm_timer`. It uses
only public sources. The service cannot read the application secrets or the
catalog mount. It has a 150-second timeout, a 256 MiB memory cap and a CPU
quota equivalent to 35% of one core.

The timer writes to `/var/cache/sbb-ticker`. The read-only endpoint
`GET /api/ticker/edition` returns the verified public JSON with
`trigger=vm_timer`. It filters expired stories and returns HTTP 503
when no usable edition exists. This endpoint never starts a source fetch.
The older Sports Ticker API mirrors that edition in memory once a minute.

To diagnose the timer on the VM, run these read-only checks.

```sh
systemctl list-timers sports-big-board-ticker.timer --all
journalctl -u sports-big-board-ticker.service -n 20 --no-pager
curl --fail --silent http://127.0.0.1:8080/api/ticker/edition | python3 -c 'import json,sys; p=json.load(sys.stdin); print(p["trigger"], p["checkedAt"], p["headlineCount"])'
```

## GitHub refresh

The active workflow is **Sports Ticker Sidecar Refresh** in
`.github/workflows/sports-ticker-refresh.yml`. GitHub schedules it at minutes
07, 27 and 47 of each hour. Actual start times depend on the Actions queue.
Cloudflare and operators can dispatch that workflow on `main`. The old
Scheduler v2 workflow stays disabled.

The workflow serializes runs and skips duplicate requests within 17 minutes.
After a successful dispatch, scheduled runs allow 30 minutes for the next
dispatch. Changes to ticker scripts, workflow or tests can also start a run.

Scheduled and push runs use public sources. Dispatched runs can use the
existing OpenAI and Highlightly secrets. The producer applies cooldowns on
provider rejections and can use deterministic story selection when the
editor is unavailable.

The bot stages only the public edition in `data/sports-ticker.json`, the
readable edition in `data/sports-ticker.txt` and bounded diagnostics in
`data/sports-ticker-run-log.json`. Data-only updates skip the VM and Pages
deployment workflow. Temporary raw provider logs stay off the public feed.

## Browser and monitoring

The browser fetches the GitHub and VM editions concurrently and uses the
newest valid `checkedAt`. That timestamp tracks the last source check.
`generatedAt` tracks when the edition changed, and each story's
`occurredAt` controls its 24-hour lifetime.

If the publishers are unavailable or overdue, the browser tries the GitHub
Contents endpoint and the JSON bundled with Pages. An older snapshot cannot
overwrite a newer cached feed. Visible tabs retry overdue feeds after three
minutes and recheck on return to the tab. The ticker shows **Feed delayed**
after an hour. The public watchdog reports the freshest publisher and
raises an alert if neither has a current edition.

Run `python3 tests/test_ticker_v6126.py` and
`python3 tests/test_sports_ticker_current.py` from the repository root to
exercise simulated provider failures, the API and browser selection. To
verify production, compare `window.SBB_SPORTS_TICKER.snapshot()` with both
publishers' timestamps. A timer check that skips recent work leaves the
source timestamp unchanged.
