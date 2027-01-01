"""SportsCenter and reuse of Silver metadata. All network responses are fixtures."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sbb.hosted_roundups import HostedRoundups, _metadata, _seed, _series, _UPLOADS
from sbb.gold_chapters import ESPN, SILVER_CHANNELS
from sbb.media_classifier import is_commentary

DAY = '2026-12-06'
VID = 'DemoShow123'
SEED = dict(id=VID, league='NFL', program='SportsCenter with Scott Van Pelt',channelId=ESPN,
            gameDate=DAY, season=2026, week=13, title='SC with SVP · NFL Week 13 · 2026',
            description='0:00 Texans vs. Steelers\n2:44 Interview\n6:24 Bills vs. Patriots\n9:14 49ers vs. Giants\n12:15 Jaguars vs. Bears')


def video():
    return dict(id=VID, snippet=dict(channelId=ESPN, publishedAt='2026-12-07T04:30:00Z',
        title='NFL Reaction | SC with SVP',description='NFL Week 13\n' + SEED['description']),
        contentDetails=dict(duration='PT14M'),status=dict(uploadStatus='processed',
        privacyStatus='public',embeddable=True))


def event(lg, eid, away, home):
    return dict(league=lg, eventId=eid, canonicalEventKey=lg+':'+eid, completed=True,
                away=away,home=home,date=DAY,season=2026,week=13)


class Segments(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.reviews = self.root/'reviews.json'
        self.events = [event('NFL','401873107','Houston Texans','Pittsburgh Steelers'),
                       event('NFL','401873105','Buffalo Bills','New England Patriots'),
                       event('NFL','401873095','San Francisco 49ers','New York Giants'),
                       event('NFL','401873094','Jacksonville Jaguars','Chicago Bears')]
        self.item = video()
        self.references = []
        self.calls = []
        self.service = HostedRoundups(self.root, self.root/'no-seeds.json',
            load_events=lambda *args:self.events,fetch=self.fetch,can_poll=lambda:True,
            reviews_path=self.reviews,load_silver=lambda day:self.references)

    def fetch(self,endpoint,params):
        self.calls.append(endpoint)
        if endpoint=='channels':
            return dict(items=[dict(id=channel,contentDetails={'relatedPlaylists':{'uploads':channel}})
                               for channel in _UPLOADS.values()])
        if endpoint=='playlistItems':
            return dict(items=[dict(snippet=self.item['snippet'],contentDetails=dict(videoId=VID))]
                        if params['playlistId']==self.item['snippet']['channelId'] else [])
        self.assertEqual(endpoint,'videos')
        self.assertEqual(params['id'],VID)
        return dict(items=[self.item])

    def get(self,league='ALL'):
        self.service.refresh()
        return self.service.payload(DAY,'game',league)['episodes']

    def test_svp_discovery_and_exact_match_review(self):
        self.assertTrue(_seed(SEED))
        [episode] = self.get()
        self.assertFalse(episode['verifiedPlayable'])
        self.assertEqual([(c['canonicalEventKey'],c['startSeconds'],c['endSeconds']) for c in episode['chapters']],
            [('NFL:401873107',0,164),('NFL:401873105',384,554),('NFL:401873095',554,735)])
        self.assertEqual(self.calls.count('videos'),1)
        self.assertTrue(all('reviewUntil' in c and not is_commentary(c) for c in episode['chapters']))
        key = 'NFL:401873105:384:554'
        stamp = datetime.now(timezone.utc).isoformat()
        evidence = dict(checkedAt=stamp,narration=True,outcome=True,gameFootage=True,playedThrough=True)
        self.reviews.write_text(json.dumps({VID:{'chapters':{key:evidence}}}))
        check = self.get()[0]['chapters']
        self.assertEqual(list(map(is_commentary,check)),[False,True,False])
        self.assertFalse(is_commentary(dict(check[1],channelId='other')))
        self.reviews.write_text(json.dumps({VID:{'chapters':{key:{'revoked':True}}}}))
        self.assertNotIn('reviewUntil',self.get()[0]['chapters'][1])
        self.assertEqual(len(self.calls),5)

    def test_verified_nfl_feed_monday_highlights_and_following_interview(self):
        self.service._seed_path = ROOT/'data/hosted-roundups.json'
        self.events = [dict(event('NFL','401873155','New York Giants','Detroit Lions'),date='2026-12-28',week=16)]
        self.item.update(id='M-4_Dk5Gcg0')
        self.item['snippet'].update(title='Highlights on MNF | SC with SVP',channelId=_UPLOADS['NFL'],
            publishedAt='2026-12-29T05:15:00Z',description='0:00 Intro\n0:55 Highlights from Giants vs. Lions\n2:41 Analysts join')
        def feed(endpoint,params):
            return dict(items=[self.item]) if endpoint=='videos' else self.fetch(endpoint,params)
        self.service._fetch = feed
        self.service._can_poll = lambda:False
        day = '2026-12-28'
        self.service.refresh()
        self.assertFalse(self.service.payload(day,'game')['episodes'])
        self.service._can_poll = lambda:True
        self.service.refresh()
        [show] = self.service.payload(day,'game')['episodes']
        [clip] = show['chapters']
        self.assertEqual((clip['canonicalEventKey'],clip['startSeconds'],clip['endSeconds']),('NFL:401873155',55,161))
        self.assertEqual(show['source'],'NFL on ESPN')
        self.assertNotIn('recapTier',clip)

    def test_overnight_nfl_feed_needs_two_recent_same_slate_matches(self):
        for row in self.events:
            row.update(date='2026-12-27',week=16)
        self.item['snippet'].update(title='Weekend reaction | SC with SVP',channelId=_UPLOADS['NFL'],
            publishedAt='2026-12-28T05:15:00Z',description=SEED['description'])
        self.service.refresh()
        self.assertEqual(len(self.service.payload('2026-12-27','game')['episodes'][0]['chapters']),3)
        self.events[1]['completed'] = self.events[2]['completed'] = False
        self.service.scores_changed('2026-12-27','NFL')
        self.service.refresh()
        self.assertFalse(self.service.payload('2026-12-27','game')['episodes'])
        self.item['status']['privacyStatus'] = 'unlisted'
        self.assertIsNone(_metadata(self.item,'NFL',time.time()))

    def test_show_title_spacing_and_delimiters_keep_exact_brand(self):
        for title in ('Highlights | SC w/SVP', 'Highlights – SC w/ SVP',
                      'SportsCenter with Scott Van Pelt: NFL', 'NFL — SportsCenter w/Scott Van Pelt'):
            self.assertEqual(_series('ESPN', title), (SEED['program'], None))
        for title in ('Highlights with SVP', 'SC w/SVP2', 'Unofficial SC with SVP',
                      'Predictions: SC w/SVP', 'Interview — SC w/SVP', 'Flashback — SC w/SVP'):
            self.assertIsNone(_series('NFL', title))
        self.assertIsNone(_series('NBA', 'Highlights – SC w/SVP'))

    def test_explicit_overnight_day_limits_single_game_to_exact_slate(self):
        self.item['snippet'].update(title='NFL – SC w/SVP', publishedAt='2026-12-07T05:20:00Z',
            description='December 6, 2026\n0:00 Intro\n0:15 Texans vs. Steelers\n2:44 Desk')
        self.events.append(dict(self.events[0], date='2026-12-07', eventId='2', canonicalEventKey='NFL:2'))
        [show] = self.get()
        [clip] = show['chapters']
        self.assertEqual((show['date'], show['source'], show['period']), (DAY,'ESPN','week'))
        self.assertEqual((clip['canonicalEventKey'], clip['startSeconds'], clip['endSeconds']),
                         ('NFL:401873107',15,164))
        self.assertFalse(clip['verifiedPlayable'] or clip['narrationVerified'])
        self.events[0]['completed'] = False
        self.service.scores_changed(DAY, 'NFL')
        self.assertFalse(self.get())
        self.assertEqual(len(self.calls), 5)

    def test_dated_nfl_feed_checks_channel_week_and_conflicting_headers(self):
        title = 'MNF — SC w/SVP'
        markers = '\n0:00 Intro\n0:55 Highlights from Giants vs. Lions\n2:41 Analysts join'
        self.item['snippet'].update(title=title, channelId=_UPLOADS['NFL'], publishedAt='2026-12-29T05:15:00Z')
        for prefix in ('2026-12-28', 'NFL Week 16 · December 28, 2026'):
            self.item['snippet']['description'] = prefix + markers
            row = _metadata(self.item, 'NFL', time.time())
            self.assertEqual((row['firstDate'], row['lastDate'], row['week'], row['season']),
                             ('2026-12-28','2026-12-28',16,2026))
            self.assertIsNone(_metadata(self.item, 'ESPN', time.time()))
            self.assertIsNone(_metadata(self.item, 'NFL', time.time(), seed=dict(SEED, channelId=_UPLOADS['NFL'])))
        for prefix in ('2026-12-28 and December 29, 2026', 'Week 15 · 2026-12-28',
                       'Week 19 · 2026-12-28', 'December 30, 2026', '2026-12-26', '2026-12-32',
                       'Rewind 2026-12-28', '2026-12-28 replay', '2026-12-28 NFL NBA', '2025 · 2026-12-28'):
            self.item['snippet']['description'] = prefix + markers
            self.assertIsNone(_metadata(self.item, 'NFL', time.time()), prefix)

    def test_invalid_or_undated_shows(self):
        for title in ('Bad Beats | SC with SVP','Interview | SportsCenter with Scott Van Pelt',
                      'SC with SVP | Predictions','Studio reaction'):
            self.assertIsNone(_series('ESPN',title))
        for invalid in (dict(channelId='other'),dict(description='NFL Week 7\n'+SEED['description']),
                        dict(description=SEED['description']),dict(description='NFL Week 13\n0:00 Bills vs Patriots')):
            item = video()
            item['snippet'].update(invalid)
            self.assertIsNone(_metadata(item,'ESPN',time.time()))
        self.item['status']['privacyStatus'] = 'private'
        self.assertFalse(self.get())

    def test_no_review_without_current_permission(self):
        self.item['status']['embeddable'] = False
        self.assertNotIn('reviewUntil',self.get()[0]['chapters'][0])

    def test_silver_revalidated_and_not_blindly_promoted(self):
        channel = next(iter(SILVER_CHANNELS['NHL']))
        self.item['snippet'].update(channelId=channel,title='NHL recap | December 6, 2026',
                                     description='0:00 Rangers at Panthers\n3:18 Desk')
        self.references.append(dict(id=VID,league='NHL',title=self.item['snippet']['title'],
            channelId=channel,gameDate=DAY,period='day'))
        self.events.append(event('NHL','1','New York Rangers','Florida Panthers'))
        [episode] = self.get('NHL')
        self.assertTrue(episode['silver'])
        self.assertFalse(episode['verifiedPlayable'])
        [segment] = episode['chapters']
        self.assertEqual(segment['endSeconds'],198)
        self.assertNotIn('recapTier',segment)
        self.item['snippet']['channelId']='other'
        self.assertIsNone(_metadata(self.item,'NHL',time.time(),self.references[0]))

    def test_mixed_show_ambiguous_pair_skipped(self):
        self.item['snippet'].update(title='NHL and MLB | SportsCenter with Scott Van Pelt',
            description=DAY+'\n0:00 Panthers vs Tigers\n1:00 NHL: Rangers at Oilers\n2:00 Mets vs Padres\n3:00 Studio')
        self.events = [event('NHL','2','Panthers','Tigers'),event('MLB','2','Panthers','Tigers'),
                       event('NHL','3','Rangers','Oilers'),event('MLB','4','Mets','Padres')]
        [episode] = self.get()
        self.assertEqual(episode['league'],'ALL')
        self.assertEqual([c['canonicalEventKey'] for c in episode['chapters']],['NHL:3','MLB:4'])
        self.assertEqual(len(self.get('NHL')[0]['chapters']),1)
        self.assertFalse(self.get('NBA'))

if __name__=='__main__':
    unittest.main()
