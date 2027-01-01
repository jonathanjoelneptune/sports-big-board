"""Publish only fresh, grounded editions. Isolate the large temporary provider logs."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
from datetime import timedelta

import refresh_sports_ticker as core
import refresh_sports_ticker_a415 as previous

VERSION = "A4.16-verified-source-refresh"
TICKER = "sports-ticker.json"
LOG = "sports-ticker-run-log.json"


def recent(payload, now, trigger):
    stamp = previous._parse_utc(payload.get("checkedAt"))
    # Allow an active 20-minute Cloudflare schedule to run before its backup.
    threshold = 30 if trigger == "schedule" and payload.get("trigger") == "workflow_dispatch" else 17
    return bool(stamp and 0 <= (now - stamp).total_seconds() < threshold * 60
                and any(group.get("items") for group in payload.get("leagues", [])))


def cooldowns(log, prior, now):
    blocked = {}
    for provider in ("editor", "highlightly"):
        stamp = previous._parse_utc(prior.get("retryAfter", {}).get(provider))
        if stamp and now < stamp <= now + timedelta(hours=24):
            blocked[provider] = core.iso_z(stamp)
    editor = log.get("openai", {})
    status = editor.get("httpStatus")
    error = editor.get("error") or {}
    code = error.get("code") if isinstance(error, dict) else None
    if status in (401, 403) or code in ("credit_balance_exhausted", "insufficient_quota"):
        blocked["editor"] = core.iso_z(now + timedelta(hours=12))
    elif status == 429:
        blocked["editor"] = core.iso_z(now + timedelta(hours=1))
    if core.highlightly_blocked(log):
        blocked["highlightly"] = core.iso_z(now + timedelta(hours=12))
    return blocked


def collect(stage, args, trigger, blocked, prior):
    """The existing editor and provider secrets are only used on original dispatches."""
    saved = sys.argv
    hidden = {}
    try:
        for name, provider in (("OPENAI_API_KEY", "editor"), ("HIGHLIGHTLY_API_KEY", "highlightly")):
            if trigger in ("push", "schedule", "vm_timer") or provider in blocked:
                if name in os.environ:
                    hidden[name] = os.environ.pop(name)
        sys.argv = [saved[0], *args, "--data-dir", str(stage)]
        if not os.environ.get("OPENAI_API_KEY", "").strip():
            sys.argv.append("--source-only")
        elif prior.get("editorFallback", {}).get("active"):
            sys.argv.append("--force-model")
        producer = previous._load_a414()
        producer.PIPELINE_VERSION = VERSION
        return int(producer.main())
    finally:
        os.environ.update(hidden)
        sys.argv = saved


def grounded(row, now):
    occurred = previous._parse_utc(row.get("occurredAt"))
    return (occurred is not None and now - timedelta(hours=24) <= occurred <= now + timedelta(minutes=1)
            and any(str(s.get("url", "")).startswith(("https://", "http://"))
                    for s in row.get("sources", []) if isinstance(s, dict)))


def edition(log, result, prior, staged, now, trigger):
    pipe = log["pipeline"]
    health = pipe["sourceHealth"]
    if (health["successfulEspnJsonSources"] < 4 and health["successfulHighlightlyRequests"] < 2
            or health["totalModelCandidates"] < 5):
        raise ValueError("source health failed")
    editor = log["openai"]
    if result or log["status"] == "source-only":
        if result and not (editor.get("called") and (editor.get("error") or editor.get("httpStatus") != 200)):
            raise ValueError("non-editor failure")
        rows = [row for row in previous._candidate_packet(log) if grounded(row, now)]
        packet = {"pipeline": {"modelCandidates": rows}}
        payload = previous.build_fallback_payload(packet, prior, now=now)
        reason = "editor_unavailable" if result else "source_only"
        payload["editorFallback"].update(version="A4.16", reason=reason)
        payload["discoveryMode"] = "Validated direct-source news and results"
    else:
        payload = staged
    count, seen = 0, set()
    for group in payload["leagues"] + payload.get("specialEvents", []):
        items = []
        for item in group["items"]:
            key = previous._clean(item.get("headline")).casefold()
            if not key or key in seen or not grounded(item, now) or count >= previous.MAX_GLOBAL_ITEMS:
                continue
            seen.add(key)
            count += 1
            item["rank"] = len(items) + 1
            items.append(item)
        group["items"] = items
    if not count:
        raise ValueError("no current stories")
    payload.update(checkedAt=core.iso_z(now), trigger=trigger, pipelineVersion=VERSION,
                   headlineCount=count, sourceCandidateHash=pipe["candidateHash"])
    if payload.get("editorFallback"):
        payload["editorFallback"]["publishedItemCount"] = count
    return payload


def main():
    args = sys.argv[1:]
    data = previous._data_dir_from_argv(args)
    prior = previous._read_json(data / TICKER)
    last_run = previous._read_json(data / LOG)
    trigger = os.environ.get("SBB_TICKER_TRIGGER", "local")
    now = core.utc_now()
    if trigger in ("push", "schedule", "workflow_dispatch", "vm_timer") and recent(prior, now, trigger):
        print("A recent verified ticker is already published. No provider calls needed.")
        return 0
    blocked = cooldowns({"sourceFetches": []}, last_run, now)
    summary = {"pipelineVersion": VERSION, "trigger": trigger, "startedAt": core.iso_z(now),
               "status": "failed", "retryAfter": blocked}
    try:
        # Read only this attempt's candidate packet, never a previous failure log.
        with tempfile.TemporaryDirectory(prefix="sbb-ticker-") as folder:
            stage = Path(folder)
            if prior:
                previous._atomic_json(stage / TICKER, prior)
            result = collect(stage, args, trigger, blocked, prior)
            log = previous._read_json(stage / LOG)
            staged = previous._read_json(stage / TICKER)
        now = core.utc_now()
        summary.update(retryAfter=cooldowns(log, last_run, now),
                       sourceHealth=log["pipeline"].get("sourceHealth"),
                       editorCalled=bool(log["openai"].get("called")),
                       editorHttpStatus=log["openai"].get("httpStatus"),
                       sourceFetches=[{k: s.get(k) for k in ("sourceId", "httpStatus", "elapsedMs")}
                                      for s in log["sourceFetches"][:80]])
        payload = edition(log, result, prior, staged, now, trigger)
        text = core.render_text(payload).replace("SPORTS TICKER A3", "SPORTS TICKER A4", 1)
        data.mkdir(parents=True, exist_ok=True)
        core.atomic_write(data / "sports-ticker.txt", text)
        previous._atomic_json(data / TICKER, payload)
        summary.update(status="ok", checkedAt=payload["checkedAt"], generatedAt=payload["generatedAt"],
                       headlineCount=payload["headlineCount"], model=payload.get("model"))
        print("Verified", payload["headlineCount"], "ticker stories at", payload["checkedAt"])
        return 0
    except Exception as exc:
        summary["failure"] = type(exc).__name__
        print("Ticker verification failed. Preserving previous edition.", summary["failure"], file=sys.stderr)
        return 2
    finally:
        summary["finishedAt"] = core.iso_z(core.utc_now())
        previous._atomic_json(data / LOG, summary)


if __name__ == "__main__":
    raise SystemExit(main())
