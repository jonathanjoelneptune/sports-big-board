#!/usr/bin/env python3
"""Certify a cold score click from the real Sports Big Board release.

The public snapshot, Game Center, API health and media bytes are read from
production. Suppress autoplay feeds, external assets, writes and speculative
preloads in a clean browser context. No media is persisted between runs.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

ROOT = Path(__file__).resolve().parents[1]
BASE = 'https://jonathanjoelneptune.github.io/sports-big-board/'
API = 'https://34-20-148-56.sslip.io'
CORS = {'access-control-allow-origin': '*', 'access-control-allow-headers': '*',
        'access-control-allow-methods': 'GET,OPTIONS,POST'}
LIMIT = 4 * 1024 * 1024


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def read(path, *, video=False):
    """Bound the response and reject redirects, oversized bodies and error pages."""
    args = ['curl', '--connect-timeout', '8', '--max-time', '30', '--max-filesize', str(LIMIT),
            '-sS', '-f', '--retry', '1', '--retry-delay', '2', '--proto', '=https']
    if os.getenv('SSL_CERT_FILE'):
        args += ['--cacert', os.environ['SSL_CERT_FILE']]
    if video:
        args += ['--range', f'0-{LIMIT - 1}']
    with tempfile.TemporaryDirectory() as td:
        path_out = Path(td) / 'body'
        cmd = args + ['-o', str(path_out), '-w', '%{http_code} %{content_type} %header{content-range}', API + path]
        proc = subprocess.run(cmd, capture_output=True, timeout=70)
        meta = proc.stdout.decode('ascii', 'ignore').strip()
        require(proc.returncode == 0, f'HTTP request failed on {path.split("?")[0]} (curl {proc.returncode})')
        body = path_out.read_bytes()
    if not video:
        require(meta.startswith('200 '), 'JSON request failed')
        result = json.loads(body)
        require(result.get('ok') is True, 'Service reported a failure')
        return result
    match = re.fullmatch(r'206 video/mp4(?:;[^ ]*)? bytes 0-(\d+)/(\d+)', meta)
    require(match and int(match[1]) + 1 == len(body) and int(match[2]) >= len(body)
            and b'ftyp' in body[:64], 'Invalid MP4 range or content type')
    return body, int(match[2])


def inputs(day, league, event, version):
    paths = ['/api/status', '/api/health/ready', '/api/media-audit/status',
             '/api/ribbon-snapshot?date=' + day, f'/api/events/{league}/{event}/game-center?mode=open']
    with ThreadPoolExecutor(max_workers=3) as pool:
        status, ready, audit, snapshot, center = pool.map(read, paths)
    require(status.get('version') == audit.get('version') == version, 'Backend version mismatch')
    require(ready.get('offsiteVerified') and ready.get('backupHealthy') and ready.get('auditReady')
            and not ready.get('storagePressure'), 'Readiness or recovery check failed')
    require(not audit.get('browserError') and not audit.get('storageReadError'), 'Audit dependency unavailable')
    require(snapshot.get('date') == day, 'Wrong ribbon date')
    plan = snapshot['eventPlans'][league + ':' + event]
    primary = plan['primary']
    require(str(plan['eventId']) == event and plan['league'] == league and plan.get('date') == day
            and plan['event']['state']['completed'] and str(primary['eventId']) == event
            and primary.get('verifiedPlayable') and not primary.get('externalOnly'), 'Expected a playable final')
    data = center['data']
    require(str(center['resolvedEventId']) == str(data['eventId']) == event
            and data['competitionId'] == league, 'Game Center selected another event')
    for side in ('awayTeam', 'homeTeam'):
        team = data['event'][side]['abbreviation']
        require(team and team == plan['event'][side]['abbreviation'], 'Game Center teams differ')
    media = primary['mediaUrl']
    domain = urlsplit(media)
    require(domain.scheme == 'https' and domain.hostname in
            {'espnmedia-cdn.akamaized.net', 'media.video-cdn.espn.com', 'hlslive-wsczoominwestus.med.nhl.com'}
            and domain.path.lower().endswith('.mp4'), 'Expected a direct official game video')
    chunk, total = read('/api/media?' + urlencode({'url': media, 'eventId': event, 'date': day}), video=True)
    print(f'PASS release {version}, backup proof, audit, {league} {event}, matching teams, '
          f'Game Center cache={center.get("cache")}, HTTP 206 ({len(chunk)} of {total} bytes)', flush=True)
    return status, snapshot, center, media, chunk, total


def browser_test(day, league, event, records, *, pages=None, chrome=None):
    from playwright.sync_api import sync_playwright
    status, snapshot, center, media, chunk, total = records
    errors, requests = [], set()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, headless=True, args=['--mute-audio'])
        page = browser.new_page(viewport={'width': 1660, 'height': 960},
                                timezone_id='America/Los_Angeles', service_workers='block')

        def route(rt):
            request = rt.request
            url = urlsplit(request.url)
            path, query = url.path, parse_qs(url.query)
            if 'soundtrack' in path or request.resource_type in ('image', 'font'):
                return rt.abort()
            if request.url.startswith(BASE) and request.method == 'GET':
                if pages is None:
                    return rt.continue_()
                name = unquote(path).removeprefix('/sports-big-board/') or 'index.html'
                file = (pages / name).resolve()
                if file.is_relative_to(pages) and file.is_file():
                    return rt.fulfill(path=file)
                return rt.abort()
            if not request.url.startswith(API + '/api/'):
                return rt.abort()
            if request.method == 'OPTIONS':
                return rt.fulfill(headers=CORS, status=204)
            if path == '/api/status':
                return rt.fulfill(json=status, headers=CORS)
            if path in ('/api/ribbon-snapshot', '/api/history/ribbon') and query.get('date') == [day]:
                requests.add('ribbon')
                return rt.fulfill(json=snapshot, headers=CORS)
            if path == f'/api/events/{league}/{event}/game-center':
                requests.add('center')
                return rt.fulfill(json=center, headers=CORS)
            if path == '/api/media':
                if query.get('url') != [media] or query.get('eventId') != [event]:
                    return rt.abort()
                start = re.fullmatch(r'bytes=(\d+)-([0-9]*)', request.headers.get('range', 'bytes=0-'))
                if not start or int(start[1]) >= len(chunk):
                    return rt.abort()
                lo = int(start[1])
                hi = min(len(chunk) - 1, int(start[2] or len(chunk) - 1))
                requests.add('video')
                return rt.fulfill(status=206, headers={**CORS, 'content-type': 'video/mp4',
                    'accept-ranges': 'bytes', 'content-range': f'bytes {lo}-{hi}/{total}'},
                    body=chunk[lo:hi + 1])
            # Reproduce the empty autoplay queue without sending client telemetry
            # or issuing unrelated provider searches from a scheduled check.
            return rt.fulfill(json={'ok': True, 'data': [], 'events': [], 'matches': [], 'media': [],
                                    'status': {}, 'version': status['version']}, headers=CORS)

        try:
            page.route('**/*', route)
            page.on('pageerror', lambda e: errors.append(type(e).__name__))
            page.goto(BASE, wait_until='domcontentloaded', timeout=60000)
            require(page.locator('script[src*="app.js?v=' + status['version'] + '"]').count(),
                    'Page version mismatch')
            page.locator('#launchPlayBtn').click(timeout=40000)
            page.locator('#scoreDatePicker').evaluate("""(field, date) => {
                field.value = date; field.dispatchEvent(new Event('change', {bubbles: true}));
            }""", day)
            row = snapshot['eventPlans'][league + ':' + event]['event']
            key = '__'.join(row[k]['abbreviation'].lower() for k in ('awayTeam', 'homeTeam'))
            require(re.fullmatch('[a-z0-9_]+', key), 'Invalid score key')
            button = page.locator('#scoreCells .score-card.has-highlights[data-sbb-game-key$="::' + key + '"]').first
            button.wait_for(timeout=18000)
            require(page.evaluate('PROGRAM.length === 0'), 'Empty queue scenario was not exercised')
            button.click(timeout=12000)
            page.wait_for_function("""expected => {
              const v = document.getElementById('native' + activeSlot);
              return v && !v.paused && v.currentTime > 1 && v.videoWidth > 0 &&
                v.getVideoPlaybackQuality().totalVideoFrames > 2 && !v.classList.contains('hidden') &&
                document.getElementById('bumper').classList.contains('hidden') &&
                new URL(v.currentSrc).searchParams.get('url') === expected;
            }""", arg=media, timeout=20000)
            require(not errors and requests == {'ribbon', 'center', 'video'},
                    f'Incomplete playback, errors={len(errors)}, requests={sorted(requests)}')
            print('PASS empty queue -> selected score -> Game Center -> visible decoded frames and advancing clock')
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', type=date.fromisoformat, default='2026-12-14')
    parser.add_argument('--event', default='401892929')
    parser.add_argument('--league', choices=['NHL', 'NBA', 'NFL'], default='NHL')
    parser.add_argument('--checkout', action='store_true', help='Use materialized local frontend files')
    args = parser.parse_args()
    require(re.fullmatch('[0-9]+', args.event), 'Expected a numeric ESPN ID')
    day = args.date.isoformat()
    version = (ROOT / 'VERSION').read_text().strip()
    chrome = os.getenv('SBB_CHROME_PATH') or shutil.which('google-chrome')
    records = inputs(day, args.league, args.event, version)
    with tempfile.TemporaryDirectory() as td:
        pages = Path(td) / 'pages' if args.checkout else None
        if pages:
            subprocess.run(['python3', str(ROOT / 'cloud/github-pages/build_pages.py'), API, str(pages)], check=True)
        browser_test(day, args.league, args.event, records, pages=pages, chrome=chrome)


if __name__ == '__main__':
    main()
