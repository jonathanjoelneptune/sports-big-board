"""Short-lived serving process for a release transition on the existing VM.

Reuse the release's request handlers and committed score views. Do not run the
discovery, repair, audit or catalog refresh loops. Mutations stay on the normal
listeners retained by systemd. No standby listener is open off loopback.
"""
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from http.server import ThreadingHTTPServer
import json
import os
import re
import signal
import sqlite3
import threading
import time
from urllib.parse import parse_qs, urlparse


def capture_integrity():
    """Freeze the outgoing worker report without inventing new heartbeats."""
    # A full database check can briefly delay the outgoing server. Retry
    # transport errors within the warm check's 75 seconds. A response with
    # invalid health or a previous standby timestamp is still a hard failure.
    for attempt in range(4):
        try:
            return _read_primary_integrity()
        except (OSError, HTTPException) as error:
            if attempt == 3:
                raise
            print("[standby] retry integrity read", attempt + 1, type(error).__name__, flush=True)
            time.sleep(0.5 * (attempt + 1))


def _read_primary_integrity():
    connection = HTTPConnection("127.0.0.1", 8080, timeout=12)
    try:
        connection.request("GET", "/api/integrity/status")
        response = connection.getresponse()
        report = json.loads(response.read(65536))
        if (response.status != 200 or report.get("ok") is not True
                or report.get("installed") is not True or report.get("standbySnapshotAt")):
            raise RuntimeError("Integrity status unavailable on primary")
        return dict(report, standbySnapshotAt=time.time())
    finally:
        connection.close()


def serve():
    if os.environ.get('SBB_RELEASE_STANDBY') != '1':
        raise RuntimeError("Standby mode required")
    import server
    import media_audit_service as audit
    from sbb import day_state, ribbon_snapshot_v520 as ribbon

    if not audit.STANDBY or audit.DB_WRITER.is_alive() or audit.WORKERS or audit.REPAIR_ENGINES:
        raise RuntimeError("Standby may not run catalog workers")
    server.HISTORY_REPOSITORY.check_startup_schema()
    server._refresh_api_status()
    ribbon._STORE = ribbon.RibbonSnapshotStore()

    integrity = capture_integrity() if os.environ.get("SBB_CAPTURE_INTEGRITY") == "1" else None

    class Serving:
        def end_headers(self):
            self.send_header("X-SBB-Serving", "standby")
            super().end_headers()

        def reject(self):
            self.send_error(405)
        do_POST = do_HEAD = do_PUT = do_DELETE = reject

    class Main(Serving, server.Handler):
        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == '/api/integrity/status':
                if not integrity or time.time() - integrity['standbySnapshotAt'] > 840:
                    return server.send_json(self, {'ok':False,'pending':True}, 503, {'Cache-Control':'no-store'})
                return server.send_json(self, integrity, 200, {'Cache-Control':'no-store'})
            if parsed.path == '/api/ribbon-snapshot':
                return ribbon._serve(server, self, parsed)
            if parsed.path == '/api/ribbon-snapshot/bundle':
                return ribbon._serve_bundle(server, self, parsed)
            if parsed.path in ('/api/day-state', '/api/history/ribbon'):
                day = day_state._clean_date((parse_qs(parsed.query).get('date') or [''])[-1])
                if not day:
                    return server.send_json(self, {'ok':False,'error':'DATE_REQUIRED'}, 400)
                with closing(sqlite3.connect(day_state._DB_PATH.as_uri()+'?mode=ro', uri=True, timeout=.5)) as conn:
                    row = conn.execute('SELECT snapshot_json FROM day_state WHERE day=?', (day,)).fetchone()
                if not row:
                    return server.send_json(self, {'ok':True,'pending':True,'date':day}, 202)
                data = json.loads(row[0])
                if parsed.path == '/api/history/ribbon':
                    data['dayState'] = {k:data.get(k) for k in ('engineVersion','generatedAt','cache','summary')}
                    data.update(catalogFirst=True,compact=True)
                return server.send_json(self, data)
            if parsed.path in ('/api/status','/api/media','/api/health/ready') or re.fullmatch(
                    r'/api/events/[A-Za-z0-9_.:-]+/[A-Za-z0-9_.:-]+/game-center', parsed.path):
                return super().do_GET()
            self.send_error(404)

    class Audit(Serving, audit.Handler):
        def do_GET(self):
            if urlparse(self.path).path != '/status':
                return self.send_error(404)
            if not audit.STATUS_CACHE.snapshot().get('updatedAt'):
                return audit._json(self, {'ok':False,'pending':True}, 503)
            return super().do_GET()

    class Drainable(ThreadingHTTPServer):
        daemon_threads = False
        request_queue_size = 128

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    with Drainable(('127.0.0.1',18080), Main) as api, Drainable(('127.0.0.1',18091), Audit) as checks:
        server.HISTORY_STARTUP_MS = round((time.perf_counter()-server.HISTORY_BOOT_STARTED)*1000,1)
        for httpd in (api,checks):
            threading.Thread(target=httpd.serve_forever,args=(.1,),daemon=True).start()
        stop.wait()
        for httpd in (api,checks):
            httpd.shutdown()
    audit.STATUS_CACHE.stop()


if __name__ == '__main__':
    serve()
