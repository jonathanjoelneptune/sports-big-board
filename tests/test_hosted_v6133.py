"""Offline hosted-program integration. Fake provider endpoints, no video downloads."""
from datetime import datetime
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sbb.hosted_roundups import HostedRoundups

NBA = "UCWJ2lWNubArHWmf3FIHbfcQ"
NFL = "UCiio0ydw439X13KyZgMIcHw"
ID = "A2345678901"
NBA_ID = "B2345678901"
FAST = "C2345678901"
CHECKED = "2026-11-16T06:00:00Z"
KEY = "NFL:101:15:125"


def game(league, event, day, away, home, **extra):
    return dict(league=league, canonicalEventKey=f"{league}:{event}", eventId=event,
                date=day, away=away, home=home, completed=True, **extra)


def upload(vid, channel, title, chapters=""):
    return dict(id=vid, status=dict(uploadStatus="processed", privacyStatus="public", embeddable=True),
                snippet=dict(title=title, channelId=channel, publishedAt="2026-11-16T03:00:00Z",
                             description="Unused publisher prose\n" + chapters),
                contentDetails=dict(duration="PT20M"))


class HostedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.seeds = self.path / "seeds.json"
        self.reviews = self.path / "reviews.json"
        self.now = datetime.fromisoformat(CHECKED).timestamp()
        clock = patch("sbb.hosted_roundups.time.time", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.active = True
        self.calls, self.reads = [], []
        self.events = [game("NFL", "101", "2026-11-12", "Buffalo Bills", "New York Jets",
                            season=2026, week=10),
                       game("NBA", "102", "2026-11-14", "Miami Heat", "Phoenix Suns")]
        labels = "0:00 Intro\n0:15 Jets vs. Bills\n2:05 Press conference"
        self.seed = dict(id=ID, channelId=NFL, program="NFL PrimeTime", league="NFL",
                         title="NFL PrimeTime · Week 10 · 2026", season=2026, week=10,
                         gameDate="2026-11-15", firstDate="2026-11-12", lastDate="2026-11-15",
                         publishedAt="2026-11-15", description=labels)
        self.items = [upload(ID, NFL, "NFL Week 10 Reaction | NFL Primetime", labels),
                      upload(NBA_ID, NBA, "NBA's Nightly Recap | November 14, 2026",
                             "0:00 Heat at Suns\n2:04 Other"),
                      upload(FAST, NFL, "Boomer's 3 Fastest Minutes | NFL Week 10", labels)]
        self.make_service()

    def make_service(self):
        self.service = HostedRoundups(self.path, self.seeds, load_events=self.schedule,
                                      fetch=self.fetch, can_poll=lambda: self.active, reviews_path=self.reviews)

    def schedule(self, first, last, league):
        self.reads.append((first, last, league))
        return [g for g in self.events if g["league"] == league and first <= g["date"] <= last]

    def fetch(self, resource, params):
        self.calls.append((resource, params))
        if resource == "channels":
            return {"items": [dict(id=c, contentDetails={"relatedPlaylists": {"uploads": c}})
                              for c in (NFL, NBA)]}
        if resource == "playlistItems":
            items = [dict(snippet=v["snippet"], contentDetails={"videoId": v["id"]})
                     for v in self.items if v["snippet"]["channelId"] == params["playlistId"]]
            return {"items": items + items}
        if resource == "videos":
            return {"items": [v for v in self.items if v["id"] in params["id"].split(",")]}
        raise AssertionError("unexpected API call")

    def approve(self, key=KEY, **changes):
        checked = dict(checkedAt=CHECKED, playedThrough=True)
        evidence = dict(checked, narration=True, gameFootage=True, outcome=True)
        evidence.update(changes)
        self.reviews.write_text(json.dumps({ID: dict(episode=checked, chapters={key: evidence})}))

    def episodes(self, day="", period="week"):
        return self.service.payload(day, period)["episodes"]

    def chapter(self):
        return self.episodes("2026-11-12", "game")[0]["chapters"][0]

    def test_operator_review_exact_match_and_revoke(self):
        from tools import review_hosted as op
        self.seeds.write_text(json.dumps([self.seed]))
        self.service.refresh()
        with patch.object(op, 'urlopen') as mocked:
            from io import StringIO
            mocked.side_effect = lambda *_a, **_kw: StringIO(json.dumps(self.service.payload('2026-11-12','game')))
            op.lookup('2026-11-12', ID, KEY)
            with self.assertRaises(ValueError):
                op.lookup('2026-11-12', ID, KEY + '1')
        self.service._reviews_path = self.path/'hosted-reviews.json'
        evidence = dict(checkedAt=CHECKED, playedThrough=True, narration=True, gameFootage=True, outcome=True)
        op.record(self.path, ID, KEY, evidence)
        op.record(self.path, ID, '', dict(checkedAt=CHECKED, playedThrough=True))
        self.service.refresh()
        self.assertTrue(self.chapter()['verifiedPlayable'])
        op.record(self.path, ID, KEY, {})
        self.service.refresh()
        self.assertFalse(self.chapter()['verifiedPlayable'])
        self.assertTrue(self.episodes()[0]['verifiedPlayable'])

    def test_boot_before_network_and_no_key(self):
        self.seeds.write_text(json.dumps([self.seed, self.seed, dict(self.seed, channelId=NBA)]))
        self.active = False
        self.approve()
        self.service.refresh()
        self.assertFalse(self.chapter()["verifiedPlayable"])
        self.assertEqual((len(self.calls), len(self.reads)), (0, 1))
        self.active = True
        observed = []
        def probe(*args):
            observed.append(len(self.episodes()))
            return self.fetch(*args)
        self.make_service()
        self.service._fetch = probe
        self.service.refresh()
        self.assertEqual(observed[0], 1)
        self.assertTrue(self.chapter()["verifiedPlayable"])

    def test_batches_persist_and_reads_are_pure(self):
        self.service.refresh()
        self.assertEqual([k for k, p in self.calls], ["channels", "playlistItems", "playlistItems", "videos"])
        self.assertCountEqual(self.calls[-1][1]["id"].split(","), [ID, NBA_ID, FAST])
        self.assertEqual(self.service.payload("")["status"]["callsToday"], 4)
        self.assertNotIn("Unused publisher prose", self.service._path.read_text())
        reads = len(self.reads)
        for _ in range(100):
            self.assertEqual(len(self.episodes("2026-11-15")), 2)
        self.service.refresh()
        self.assertEqual(len(self.reads), reads)
        self.make_service()
        self.service.refresh()
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(self.chapter()["endSeconds"], 125)
        self.now += 3600
        self.service.refresh()
        self.assertEqual([k for k, p in self.calls[4:]], ["playlistItems", "playlistItems"])

    def test_corrections_rebuild_only_intersecting_schedule_without_provider_io(self):
        self.events[0]['completed'] = False
        self.service.refresh()
        self.assertFalse(self.episodes("2026-11-12", "game"))
        reads, requests = len(self.reads), len(self.calls)
        self.events[0]['completed'] = True
        self.service.scores_changed("2026-11-03", "NFL")
        self.service.scores_changed("2026-11-12", "NHL")
        self.service.refresh()
        self.assertEqual(len(self.reads), reads)
        self.active = False
        self.service.scores_changed("2026-11-12", "NFL")
        self.service.scores_changed("2026-11-12", "NFL")
        self.service.refresh()
        self.assertEqual(len(self.reads), reads)
        self.service._can_project = lambda: True
        self.service.refresh()
        self.assertEqual(self.chapter()["canonicalEventKey"], "NFL:101")
        reads = len(self.reads)
        self.service.refresh()
        self.assertEqual(len(self.reads), reads)
        self.events[0]['completed'] = False
        self.service.scores_changed("2026-11-12", "NFL")
        self.service.refresh()
        self.assertFalse(self.episodes("2026-11-12", "game"))
        self.assertEqual(len(self.calls), requests)

    def test_game_day_week_and_recent_are_distinct(self):
        self.service.refresh()
        self.assertEqual([e["youtubeId"] for e in self.episodes("", "day")], [NBA_ID])
        self.assertFalse(self.episodes("2026-11-15", "day"))
        self.assertEqual(len(self.episodes("2026-11-21")), 2)
        self.assertFalse(self.episodes("2026-11-22"))
        self.assertEqual([e["youtubeId"] for e in self.episodes("2026-11-12")], [ID])
        self.assertFalse(next(e for e in self.episodes() if e["youtubeId"] == FAST)["chapters"])
        self.assertEqual(self.chapter()["url"], "https://www.youtube.com/watch?v=" + ID + "&t=15s")
        self.assertFalse(self.chapter()["narrationVerified"])
        self.assertFalse(self.chapter()["verifiedPlayable"])
        self.assertNotIn("recapTier", self.chapter())
        self.assertTrue(self.chapter()["hostedChapter"])
        self.assertEqual(self.chapter()["youtubeId"], ID)
        self.assertFalse(self.service.payload("2026-02-30")["ok"])
        self.assertFalse(self.service.payload("", "game")["ok"])
        self.assertFalse(self.service.payload("", league="UNKNOWN")["ok"])

    def test_approval_bound_to_chapter_freshness_and_revocation(self):
        self.approve(key=KEY + "1")
        self.service.refresh()
        self.assertFalse(self.chapter()["verifiedPlayable"])
        self.assertTrue(self.episodes("2026-11-12", "game")[0]["verifiedPlayable"])
        self.active = False
        for changes in ({"outcome": False}, {"narration": 1}, {"gameFootage": None},
                        {"playedThrough": "true"}, {"checkedAt": "2025-01-01T00:00:00Z"},
                        {"checkedAt": "2026-11-18T00:00:00Z"}):
            self.approve(**changes)
            self.service.refresh()
            self.assertFalse(self.chapter()["verifiedPlayable"])
        self.approve()
        self.service.refresh()
        self.assertTrue(self.chapter()["verifiedPlayable"])
        self.assertEqual(self.chapter()["recapTier"], "gold")
        self.assertEqual(datetime.fromisoformat(self.chapter()["verifiedUntil"]).timestamp(), self.now + 86400)
        self.now += 86400
        self.assertFalse(self.chapter()["verifiedPlayable"])
        self.assertNotIn("recapTier", self.chapter())
        self.approve(disabled=True)
        self.service.refresh()
        self.assertFalse(self.episodes("2026-11-12", "game"))
        self.reviews.write_text(json.dumps({ID: {"episode": {"disabled": True}}}))
        self.service.refresh()
        self.assertEqual([e["youtubeId"] for e in self.episodes()], [FAST])

    def test_unavailable_video_supersedes_local_seed_even_after_restart(self):
        self.seeds.write_text(json.dumps([self.seed]))
        self.items[0]["status"]["privacyStatus"] = "private"
        self.service.refresh()
        self.assertFalse(self.episodes("2026-11-12", "game"))
        self.now += 16 * 86400
        self.active = False
        self.service.refresh()
        self.make_service()
        self.service.refresh()
        self.assertFalse(self.episodes("2026-11-12", "game"))

    def test_public_unembeddable_is_link_only(self):
        self.approve()
        self.items[0]["status"]["embeddable"] = False
        self.service.refresh()
        self.assertFalse(self.chapter()["verifiedPlayable"])
        self.assertFalse(self.episodes("2026-11-12", "game")[0]["verifiedPlayable"])
        self.assertTrue(self.chapter()["url"].startswith("https://www.youtube.com/"))

    def test_region_restrictions_and_seed_veto(self):
        self.approve()
        self.items[0]["contentDetails"]["regionRestriction"] = {"allowed": ["US"]}
        self.service.refresh()
        self.assertFalse(self.chapter()["verifiedPlayable"])
        self.items[0]["contentDetails"].pop("regionRestriction")
        self.now += 12 * 3600
        self.seeds.write_text(json.dumps([dict(self.seed, embedBlocked=True)]))
        self.make_service()
        self.service.refresh()
        self.assertFalse(self.chapter()["verifiedPlayable"])

    def test_provider_removal_and_stale_api_state(self):
        self.approve()
        self.service.refresh()
        self.assertTrue(self.chapter()["verifiedPlayable"])
        self.items.pop(0)
        self.now += 12 * 3600
        self.service.refresh()
        self.assertFalse(self.episodes("2026-11-12", "game"))
        self.assertTrue(self.episodes("", "day"))
        self.now += 7 * 86400
        self.assertFalse(self.episodes("", "day"))

    def test_fold_nearby_schedule_windows_and_require_week_identity(self):
        self.items.append(upload("D2345678901", NBA, "NBA's Nightly Recap | November 15, 2026"))
        self.events.append(dict(self.events[1], date="2026-11-15", eventId="103", canonicalEventKey="NBA:103"))
        self.events[0]["week"] = 11
        self.service.refresh()
        self.assertFalse(self.episodes())
        self.assertEqual(len(self.episodes("", "day")), 2)
        self.assertIn(("2026-11-14", "2026-11-15", "NBA"), self.reads)
        self.assertEqual(len(self.reads), 2)

    def test_wrong_series_regions_and_incomplete_games(self):
        self.items.extend([upload("D2345678901", NFL, "NFL Week 10 Preview | NFL Primetime"),
                           upload("E2345678901", NFL, "Sunday Game Highlights | NFL Week 10"),
                           upload("F2345678901", NBA, "Top 10 Plays of the Night")])
        self.events[0]["completed"] = False
        self.items[1]["contentDetails"]["regionRestriction"] = {"allowed": []}
        self.service.refresh()
        self.assertFalse(self.episodes())
        self.assertFalse(self.episodes("", "day"))
        self.assertEqual(len(self.calls[-1][1]["id"].split(",")), 3)

    def test_quota_retry_survives_restart_without_secret_or_overpolling(self):
        def unavailable(*args):
            failure = RuntimeError("api-key-secret")
            failure.retry_at = self.now + 7200
            raise failure
        self.service._fetch = unavailable
        self.service.refresh()
        self.assertNotIn("api-key-secret", self.service._path.read_text())
        self.assertEqual(self.service.payload("")["status"]["failures"], 1)
        self.make_service()
        self.now += 7199
        self.service.refresh()
        self.assertFalse(self.calls)
        self.now += 1
        self.service.refresh()
        self.assertEqual(len(self.calls), 4)

    def test_mid_poll_pressure_and_local_cap(self):
        def stop_after_one(*args):
            self.active = False
            return self.fetch(*args)
        self.service._fetch = stop_after_one
        self.service.refresh()
        self.assertEqual(len(self.calls), 1)
        self.active = True
        self.service._cache.update(calls=96)
        self.now += 130
        self.service.refresh()
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.service.payload("")["status"]["paused"])


if __name__ == "__main__":
    unittest.main()
