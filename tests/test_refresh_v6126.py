"""Bounded read, acquisition, score feed and Game Center regressions."""
from contextlib import closing
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
home = tempfile.TemporaryDirectory()
os.environ.update(SBB_STATE_DIR=home.name, HOME=home.name, SBB_CANONICAL_SHADOW_ENABLED="0")
import server
from sbb.game_center import merge_game_centers
from sbb.history_repository import HistoryRepository

DAY='2026-12-31'
YESTERDAY='2026-12-30'
ROW={'id':'401910226','espnEventId':'401910226','source':'ESPN','date':DAY+'T18:00Z',
     'awayTeam':{'name':'San Antonio Spurs','abbreviation':'SA'},
     'homeTeam':{'name':'Charlotte Hornets','abbreviation':'CHA'},
     'league':'NBA','state':{'status':'post','completed':True},'completed':True}


class Refresh(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo=HistoryRepository(Path(temp.name)/"history.sqlite3")
        self.repo.put_scores(DAY,'NBA',[ROW])
        p=patch.object(server,'HISTORY_REPOSITORY',self.repo)
        p.start()
        self.addCleanup(p.stop)

    def test_score_day_reads_no_media_payload_and_skip_unchanged_writes(self):
        sql=[]
        reader=self.repo._read_connect
        def trace():
            conn=reader()
            conn.set_trace_callback(sql.append)
            return conn
        with (patch.object(self.repo,'_read_connect',side_effect=trace),
              patch.object(self.repo,'put_scores',side_effect=AssertionError),
              patch.object(server,'_espn_scoreboard',return_value=[ROW])):
            self.assertEqual(server._history_get_league_scores(DAY,'NBA',force=True)[0],[ROW])
            self.assertEqual(server._history_day_score_rows(DAY)['NBA'][0]['id'],ROW['id'])
        reads=[q for q in sql if 'FROM history_day' in q]
        self.assertEqual(len(reads),2)
        self.assertTrue(all('media_json' not in q and '*' not in q for q in reads))

    def test_discovery_does_not_replay_other_games_or_duplicate_assignments(self):
        prior=[{'id':str(n),'mediaUrl':f'https://a.espncdn.com/game-{n}.mp4','canonicalEventKey':f'NBA:{n}'}
               for n in range(32)]
        with closing(self.repo._connect()) as conn:
            conn.execute('UPDATE history_day SET media_json=?',(json.dumps(prior),))
            conn.commit()
        package={'header':{'id':ROW['id']},'videos':[{
            'id':21,'headline':'San Antonio Spurs vs. Charlotte Hornets Game Highlights','duration':190,
            'links':{'source':{'href':'https://a.espncdn.com/21.mp4'}}}]}
        with (patch.object(self.repo,'put_event_media',wraps=self.repo.put_event_media) as save,
              patch.object(server,'_espn_fetch_json',return_value=package),
              patch.object(server,'_history_validate_native_asset',side_effect=lambda x:dict(x,nativeValidated=True))):
            result=server._history_discover_event(DAY,'NBA',ROW,fresh_pass=True)
        self.assertEqual(result['bestTier'],'green')
        save.assert_called_once()
        self.assertEqual(save.call_args.args[2],ROW['id'])
        self.assertEqual(len(self.repo.get_league(DAY,'NBA',prefer_catalog=False)['media']),33)
        self.assertEqual(len(self.repo.get_league(DAY,'NBA')['media']),1)

    def test_score_refresh_only_fetches_active_leagues_and_covers_midnight(self):
        self.repo.put_scores(DAY,'NHL',[{'id':'17','state':{'status':'in'},'status':'End of 1st'}])
        self.repo.put_scores(YESTERDAY,'NFL',[{'id':'19','status':'Halftime'}])
        self.repo.put_scores(DAY,'MLS',[{'id':'11','status':'Postponed'}])
        with (patch.object(server,'_history_schedule_sync_today',return_value=DAY),
              patch.object(server,'_history_worker_beat'),
              patch.object(server,'_history_get_league_scores',return_value=([],'TEST',False,'')) as read):
            server._refresh_active_scores()
            self.assertEqual([c.args[:2] for c in read.call_args_list],[(DAY,'NHL'),(YESTERDAY,'NFL')])
            with server._SCHEDULE_REFRESH_LOCK:
                server._refresh_active_scores()
                self.assertTrue(server._history_schedule_sync_once()['coalesced'])
            self.assertEqual(read.call_count,2)

    def test_overnight_live_result_is_not_frozen_for_twelve_hours(self):
        from datetime import datetime,timezone,timedelta
        yesterday=(datetime.now(timezone.utc)-timedelta(days=1)).date().isoformat()
        with (patch.object(server,'_read_scoreboard_cache',return_value=([{'status':'Halftime'}],90)),
              patch.object(server,'_espn_fetch_json',return_value={'events':[]}) as fetch):
            server._espn_scoreboard('NBA',yesterday,'Etc/UTC',0)
            self.assertTrue(fetch.called)

    def test_final_beats_more_verbose_old_live_scoreboard(self):
        live={'status':{'type':{'state':'in'}},'description':'all of the first half'*20}
        done={'status':{'type':{'state':'post','completed':True}}}
        self.assertGreater(server._scoreboard_freshness_rank(done),server._scoreboard_freshness_rank(live))

    def test_live_period_and_clock_outrank_stale_cdn(self):
        def game(period,clock,name='STATUS_IN_PROGRESS',extra=''):
            return {'status':{'period':period,'clock':clock,'type':{'state':'in','name':name}},'extra':extra}
        rank=server._scoreboard_freshness_rank
        old=game(2,19.6,extra='old'*400)
        end=game(2,0)
        half=game(2,0,'STATUS_HALFTIME')
        third=game(3,720)
        self.assertGreater(rank(half,'NBA','site-window'),rank(old,'NBA','cdn'))
        self.assertGreater(rank(half,'NBA'),rank(end,'NBA'))
        self.assertGreater(rank(third,'NBA'),rank(half,'NBA'))
        self.assertGreater(rank(end,'NBA'),rank(old,'NBA'))
        self.assertGreater(rank(game(1,0,'STATUS_END_PERIOD'),'NHL'),rank(game(1,2),'NHL'))
        self.assertGreater(rank(game(2,0),'NFL'),rank(game(2,120),'NFL'))
        self.assertGreater(rank(game(1,120),'EPL'),rank(game(1,110),'EPL'))
        self.assertGreater(rank(game(1,120),'MLS'),rank(game(1,110),'MLS'))
        self.assertGreater(rank(game(1,120),'NFL'),rank(game('unknown',None),'NFL'))

    def test_halftime_survives_transport_merge_and_normalization(self):
        from sbb.day_state import _event_status
        def feed(url,timeout):
            old='cdn.espn.com' in url
            status={'period':2,'clock':19.6 if old else 0,'type':{'state':'in',
                    'shortDetail':'19.6 - 2nd' if old else 'Halftime'}}
            return {'events':[{'date':'2027-01-01T01:00Z','id':'401910232','status':status,
                     'competitions':[{'competitors':[]}],'extra':'x'*2000 if old else ''}]}
        with (patch.object(server,'_read_scoreboard_cache',return_value=(None,None)),
              patch.object(server,'_write_scoreboard_cache') as write,
              patch.object(server,'_espn_fetch_json',side_effect=feed)):
            rows=server._espn_scoreboard('NBA',DAY,'America/Los_Angeles')
        self.assertEqual(rows[0]['status'],'Halftime')
        self.assertEqual(_event_status(rows[0]),'LIVE')
        self.assertEqual(write.call_args.args[2],rows)

    def test_live_refresh_continues_during_future_schedule_batch(self):
        ticks=[0]
        def read(*args,**kwargs):
            ticks[0]+=35
            if ticks[0]==35: server.HISTORY_LEAGUES=('NBA','NHL')
            return [],'ESPN',False,''
        with (patch.object(server,'HISTORY_LEAGUES',('NBA',)),
              patch.object(server,'HISTORY_SCHEDULE_SYNC_STATE',{}),
              patch.object(server,'_history_schedule_sync_today',return_value=DAY),
              patch.object(server,'_history_worker_beat'),
              patch.object(server,'_history_get_league_scores',side_effect=read),
              patch.object(server,'time',Mock(time=time.time,monotonic=lambda:ticks[0])),
              patch.object(server,'_refresh_active_scores_locked') as active):
            result=server._history_schedule_sync_once(startup_fast=True)
            self.assertTrue(active.called)
            self.assertEqual(result['completedSteps'],7)
            self.assertEqual(result['totalSteps'],7)
            self.assertFalse(server._SCHEDULE_REFRESH_LOCK.locked())

    def test_game_center_retains_details_and_advances_to_final(self):
        def event(status,score):
            return dict(competitionId='NBA',event={'status':status},live=status=='Halftime',
                        scoreboard={'away':{'score':score,'team':{'name':'Spurs'}},
                                    'home':{'score':50,'team':{'name':'Hornets'}}})
        old=event('Halftime',41)
        old['timeline']=[{'id':n,'description':str(n)} for n in range(20)]
        merged=merge_game_centers(old,event('Final',99))
        for data in (merged,merge_game_centers(merged,old)):
            self.assertEqual(len(data['timeline']),20)
            self.assertFalse(data['live'])
            self.assertEqual(data['scoreboard']['away']['score'],99)
            self.assertEqual(data['event']['status'],'Final')
            self.assertTrue(data['coverage']['final'])
            self.assertEqual(server._game_center_ttl(data),90)  # Retain enrichment until linescore arrives.
            data['scoreboard']['periods']=[{'number':1,'away':24,'home':18}]
            self.assertGreater(server._game_center_ttl(data),3600)

    def test_failed_refresh_does_not_consume_new_slots_until_due(self):
        with (patch.object(server,'GAME_CENTER_JOB_STATE',{'NBA:123':{'retryAt':time.time()+100}}),
              patch.object(server.GAME_CENTER_WORK_SCHEDULER,'submit') as submit):
            server.schedule_game_center_prepare('NBA','123',server.MEDIA_PRIORITY['VISIBLE_SCORE'])
            submit.assert_not_called()
            server.schedule_game_center_prepare('NBA','124',server.MEDIA_PRIORITY['VISIBLE_SCORE'])
            submit.assert_called_once()

    def test_health_request_stays_in_memory(self):
        handler=SimpleNamespace(path='/api/status',headers={},command='GET')
        with (patch.object(server,'send_json') as send,
              patch.object(server,'read_key',side_effect=AssertionError),
              patch.object(server.YOUTUBE_GATEWAY,'budget_status',side_effect=AssertionError),
              patch.object(server.YOUTUBE_GATEWAY,'status',side_effect=AssertionError)):
            server.Handler.do_GET(handler)
            body=send.call_args.args[1]
            self.assertTrue(body['ok'])
            self.assertEqual(body['version'],server.APP_VERSION)
            self.assertIn('historyWorkerThreads',body)
            self.assertIn('providerStatusAt',body)


if __name__=='__main__':
    unittest.main()
