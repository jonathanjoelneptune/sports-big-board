"""Record or withdraw a human playback review on the board VM. No public writes."""
import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlencode
from urllib.request import urlopen


def lookup(day, video, segment):
    periods = ['game'] if segment else ['day', 'week']
    for period in periods:
        query = urlencode(dict(date=day, period=period))
        with urlopen('http://127.0.0.1:8080/api/hosted-roundups?'+query, timeout=6) as response:
            result = json.load(response)
        if not result.get('ready'):
            raise ValueError('Wait for the episode catalog to load')
        for episode in result['episodes']:
            direct = episode.get("provider") == "MLB"
            if episode.get("mediaId" if direct else "youtubeId") != video:
                continue
            identity = {}
            if direct:
                if (episode.get("channelId") != "MLB" or episode.get("date") != day or
                        not episode.get("rangeVerified") or (segment and not segment.startswith("MLB:"))):
                    continue
                identity = dict(mediaUrl=episode["mediaUrl"], durationSeconds=episode["durationSeconds"])
            if not segment and episode['date'] == day:
                return identity
            if segment and any(segment == '{canonicalEventKey}:{startSeconds}:{endSeconds}'.format_map(c)
                               for c in episode['chapters'] if c['date'] == day):
                return identity
    raise ValueError('No exact match for this date, episode and segment')


def record(state, video, segment, evidence):
    native = re.fullmatch(r'[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}', video)
    if not native and not re.fullmatch(r'[a-zA-Z0-9_-]{11}', video):
        raise ValueError('Invalid video ID')
    if native and segment and not segment.startswith("MLB:"):
        raise ValueError("FastCast reviews require a baseball game")
    if segment and not re.fullmatch(r'(NFL|NBA|NHL|MLB|EPL|MLS|NCAAF):[^:\s]+:\d+:\d+', segment):
        raise ValueError('Use LEAGUE:EVENT:START:END')
    target = state / 'hosted-reviews.json'
    with (state / '.hosted-reviews.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        reviews = json.loads(target.read_text()) if target.exists() else {}
        row = reviews.setdefault(video, {})
        if segment:
            row.setdefault('chapters', {})[segment] = evidence
        else:
            row['episode'] = evidence
        with tempfile.NamedTemporaryFile(mode='w', dir=state, delete=False) as tmp:
            try:
                json.dump(reviews, tmp, sort_keys=True, indent=2)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, target)
            finally:
                Path(tmp.name).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['confirm','revoke'])
    parser.add_argument('--video', required=True)
    parser.add_argument('--segment', default='', help='LEAGUE:EVENT:START:END, omit to review the full show')
    parser.add_argument('--date', help='Game date for a segment or episode date for a show')
    parser.add_argument('--played-through', action='store_true', help='Verified start, advancing video and correct end in the player')
    parser.add_argument('--narrated-game', action='store_true', help='Verified host narration over game footage including outcome')
    args = parser.parse_args()
    if args.action == 'confirm':
        if not args.date or not args.played_through or bool(args.segment) != args.narrated_game:
            parser.error('Confirm with --date and --played-through. Add --narrated-game only for a segment.')
        identity = lookup(args.date, args.video, args.segment)
        evidence = dict(checkedAt=datetime.now(timezone.utc).isoformat(), playedThrough=True, **identity)
        if args.segment:
            evidence.update(narration=True, gameFootage=True, outcome=True)
    else:
        # Revoke the decision even when the upstream video is no longer listed.
        evidence = dict(revoked=True)
    record(Path(os.environ.get('SBB_STATE_DIR','/var/lib/sports-big-board')), args.video, args.segment, evidence)
    print('Saved. The worker rechecks reviews every minute. Publisher restrictions still apply.')


if __name__ == '__main__':
    main()
