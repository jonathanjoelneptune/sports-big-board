"""Network-free fixtures for the pinned official programs and MLB topic pages."""
from copy import deepcopy
from datetime import date, datetime
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sbb import hosted_roundups as hosted
from sbb.gold_chapters import parse_chapters
from sbb.premium_sources import (CBS_RECAP, PROGRAM_FEEDS, PROGRAM_IDS, PROGRAM_SINGLES,
                                 fastcast_episodes, program_markers, program_metadata, program_series)


def metadata(feed, title, day, description="", **changes):
    channel, league, _, program = PROGRAM_FEEDS[feed]
    row = dict(feed=feed, channelId=channel, league=league, program=program, title=title,
               durationSeconds=5000 if feed == "CBSHQ" else 600)
    row.update(changes)
    marks = parse_chapters(program_markers(feed, description))
    ok = program_metadata(row, program_series(feed, title), date.fromisoformat(day), description, marks)
    return row if ok else None


class Programs(unittest.TestCase):
    def setUp(self):
        self.title = "NFL Week 16 Postgame Recap: Titans, Raiders and more"
        self.text = ("Our crew joins CBS Sports HQ to recap Week 16.\n"
                     "(0:00) Intro\n(1:30) Titans at Raiders\n(9:50) Press conference\n"
                     "(1:03:20) Bucs-Ravens\n(1:09:27) Winners and Losers")

    def test_pinned_publisher_and_program(self):
        self.assertEqual(len({v[0] for v in PROGRAM_FEEDS.values()}), len(PROGRAM_FEEDS))
        self.assertEqual(set(PROGRAM_IDS.values()), set(PROGRAM_FEEDS))
        self.assertNotIn(CBS_RECAP, PROGRAM_SINGLES)
        for vid in PROGRAM_IDS:
            self.assertRegex(vid, r"^[A-Za-z0-9_-]{11}$")
        for channel, _, _, _ in PROGRAM_FEEDS.values():
            self.assertRegex(channel, r"^UC[A-Za-z0-9_-]{22}$")

    def test_cbs_preserves_non_game_boundaries_and_direction(self):
        self.assertEqual(parse_chapters(program_markers("CBSHQ", self.text)),
                         [(0,"Intro"), (90,"Titans at Raiders"), (590,"Press conference"),
                          (3800,"Buccaneers vs Ravens"), (4167,"Winners and Losers")])
        show = metadata("CBSHQ", self.title, "2026-12-27", self.text)
        self.assertEqual((show["season"], show["week"], show["firstDate"], show["lastDate"]),
                         (2026,16,"2026-12-24","2026-12-27"))
        self.assertFalse(show.get("standalone"))
        self.assertFalse(show.get("verifiedPlayable"))
        self.assertNotIn("recapTier", show)
        self.assertEqual(program_markers("LAC", self.text), self.text)

    def test_cbs_wrong_week_channel_or_boundaries(self):
        for bad in (self.text.replace("Week 16", "Week 15"), self.text.replace("CBS Sports HQ","CBS"),
                    self.text.replace("9:50", "9:70"), self.text.replace("1:30", "0:00"),
                    self.text.replace("1:09:27", "1:59:27")):
            self.assertIsNone(metadata("CBSHQ", self.title, "2026-12-27", bad))
        for title in (self.title+" Week 7", self.title+" preview", "NFL Week 16 picks", self.title+" podcast"):
            self.assertIsNone(program_series("CBSHQ", title))
        self.assertIsNone(metadata("CBSHQ", self.title,"2026-12-18", self.text))
        self.assertIsNone(metadata("CBSHQ", self.title,"2026-12-27", self.text, channelId="other"))

    def test_official_standalones_keep_teams_and_game_date(self):
        for feed, title, pair, game_day in (
            ("NBANBC", "Cleveland Cavaliers vs. Boston Celtics | Peacock NBA Monday Highlights | 12/28/26",
             "Cleveland Cavaliers vs. Boston Celtics", "2026-12-28"),
            ("NBANBC", "Heat vs. Mavericks | Coast 2 Coast Tuesday Highlights | 12/29/26",
             "Heat vs. Mavericks", "2026-12-29"),
            ("SNP", "Condensed Game | Pittsburgh Penguins vs. Tampa Bay Lightning - 12/15/26",
             "Pittsburgh Penguins vs. Tampa Bay Lightning", "2026-12-15"),
            ("PADRES", "Padres vs. Giants Game Highlights (9/12/26) | MLB Highlights",
             "Padres vs. Giants", "2026-09-12"),
            ("LAC", "Chargers vs. Dolphins Full Game Highlights | 2026 Week 16",
             "Chargers vs. Dolphins", "2026-12-27")):
            with self.subTest(feed=feed):
                show = metadata(feed, title, game_day)
                self.assertTrue(show["standalone"])
                self.assertEqual((show["matchup"], show["gameDate"]), (pair, game_day))
                self.assertIsNone(metadata(feed, title, game_day, "0:00 Match\n3:00 Panel"))
                self.assertIsNone(metadata(feed, title, game_day, durationSeconds=25))
                self.assertIsNone(metadata(feed, title, "2027-02-11"))

    def test_chargers_clock_and_rejected_titles(self):
        title = "Chargers vs. Dolphins Full Game Highlights | 2026 Week 16"
        promo = "Be sure to tune in to our next game on Saturday, January 2nd on Peacock at 5:00 PDT vs. the Chiefs."
        self.assertTrue(metadata("LAC", title, "2026-12-27", promo))
        self.assertFalse(metadata("LAC", title, "2026-12-27", promo+"\n4:45 Interview"))
        self.assertFalse(metadata("LAC", title, "2026-12-27", "Week 17 game"))
        self.assertFalse(metadata("LAC", title, "2025-12-21"))
        self.assertIsNone(program_series("LAC",title.replace("Chargers","Broncos")))
        self.assertIsNone(program_series("PADRES", "Mets vs. Giants Game Highlights (9/12/26) | MLB Highlights"))
        self.assertIsNone(program_series("SNP","Condensed Game | Jets vs. Lightning - 12/15/26"))
        self.assertIsNone(program_series("NBANBC","Heat vs. Kings | Peacock NBA Monday Highlights | 12/29/26"))


class Discovery(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        base = Path(root.name)
        self.now = datetime.fromisoformat("2026-12-28T08:00:00+00:00").timestamp()
        timer = patch.object(hosted.time, "time", side_effect=lambda: self.now)
        timer.start()
        self.addCleanup(timer.stop)
        self.calls = []
        self.show = dict(id="qoq9U-akQm0", contentDetails=dict(duration="PT12M"),
                         status=dict(privacyStatus="public", uploadStatus="processed", embeddable=True),
                         snippet=dict(channelId=hosted._UPLOADS["CBSHQ"], publishedAt="2026-12-28T02:00:00Z",
                                      title="NFL Week 16 Postgame Recap: Sunday results",
                                      description="CBS Sports HQ recaps Week 16.\n"
                                                  "(0:00) Intro\n(0:30) Titans at Raiders\n(2:15) Interview"))
        self.game = dict(league="NFL", date="2026-12-27", completed=True, canonicalEventKey="NFL:1",
                         eventId="1", away="Tennessee Titans", home="Las Vegas Raiders")
        self.worker = hosted.HostedRoundups(base, base/"seeds", load_events=lambda *args: [self.game],
                                            fetch=self.fetch, can_poll=lambda: True, reviews_path=base/"reviews",
                                            discover_programs=True)

    def fetch(self, endpoint, params):
        self.calls.append((endpoint, params))
        if endpoint == "channels":
            return dict(items=[dict(id=c, contentDetails=dict(relatedPlaylists=dict(uploads=c)))
                               for c in params["id"].split(",")])
        if endpoint == "videos":
            return dict(items=[self.show] if self.show["id"] in params["id"].split(",") else [])
        if endpoint == "playlistItems":
            return dict(items=[])
        raise AssertionError(endpoint)

    def test_published_markers_only_surface_for_completed_games_and_do_not_award_gold(self):
        self.worker.refresh()
        episode, = self.worker.payload("2026-12-27", "game", "NFL")["episodes"]
        clip, = episode["chapters"]
        self.assertEqual((clip["startSeconds"], clip["endSeconds"], clip["lead"]), (30, 135, "hosted"))
        self.assertFalse(clip["verifiedPlayable"] or clip["narrationVerified"])
        self.assertNotIn("recapTier", clip)
        self.assertNotIn("CBS Sports HQ recaps", self.worker._path.read_text())
        self.game["completed"] = False
        self.worker.scores_changed("2026-12-27", "NFL")
        self.worker.refresh()
        self.assertFalse(self.worker.payload("2026-12-27", "week", "NFL")["episodes"])
        self.assertIsNone(hosted._metadata(dict(self.show, contentDetails=dict(
            duration="PT12M", regionRestriction={"blocked":["US"]})), "CBSHQ", self.now))

    def test_source_map_change_preserves_both_rolling_pools_and_daily_usage(self):
        videos = {f"Rolling{i:04}": dict(at=self.now, row=None, archived=i >= 40) for i in range(72)}
        old = dict(hosted._UPLOADS, CBSHQ="superseded-channel")
        state = dict(version=1, day="2026-12-28", calls=20, next=self.now+7200, videos=videos,
                     channelsAt=self.now, uploads=old, channelMap=old, checkedExpandedSources=True,
                     checkedSourceMap=old)
        self.worker._path.parent.mkdir()
        self.worker._path.write_text(json.dumps(state))
        self.worker.refresh()
        self.worker.refresh()
        self.assertEqual([k for k,_ in self.calls], ["channels"] + 3*["playlistItems"] + ["videos"])
        self.assertEqual(self.worker._cache["calls"], 25)
        self.assertEqual(self.worker._cache["checkedSourceMap"], hosted._UPLOADS)
        self.assertEqual(set(self.worker._cache["videos"]), set(videos) | set(hosted.DISCOVERY_IDS))
        self.assertLessEqual(len(self.calls[-1][1]["id"].split(",")), 50)

    def test_daily_rotation_includes_every_publisher_and_favors_core_feeds(self):
        core = {*hosted._CHANNELS.values(), hosted.ESPN}
        seen = set()
        previous = set()
        for hour in range(24):
            first = len(self.calls)
            self.worker.refresh()
            latest = {p["playlistId"] for k,p in self.calls[first:] if k == "playlistItems"}
            self.assertLessEqual(len(latest), 3)
            self.assertTrue(core <= previous | latest)
            previous = latest
            seen.update(latest)
            self.now += 3600
        self.assertEqual(seen, set(hosted._UPLOADS.values()))
        self.assertLessEqual(len(self.calls), 96)


ID = "12345678-1234-1234-1234-123456789abc"
MP4 = ("https://mlb-cuts-diamond.mlb.com/FORGE/2026/2026-05/19/"
       "12345678-12345678-12345678-csvm-diamondgcp-asset_1280x720_59_4000K.mp4")
VTT = "https://mlb-cuts-diamond.mlb.com/FORGE/WEBVTT/2026/2026-05/19/20260519_FASTCAST_CC.c3po.vtt"


def html(item, topic=True, other=False):
    ref = "MediaPlayback:" + ID
    refs = [{"__ref":ref}, {"__ref":ref}]
    feed = {'topicPlayList({})': dict(title="FastCast",modelVersion="fastcast",mediaPlayback=refs)}
    state = dict(ROOT_QUERY=feed if topic else {"mediaPlayback({})":refs})
    state[ref] = item
    if other:
        state["ROOT_QUERY"] = {"other":refs}
    return ('<script>window.__VIDEO_INIT_STATE__ = '+json.dumps(json.dumps(state))+';</script>').encode()


class FastCast(unittest.TestCase):
    def setUp(self):
        self.day = "2026-05-20"
        self.feed = dict(type="CMS", duration="00:14:20", closedCaptions=[VTT],
                         playbacks=[dict(name="mp4Avc", mimetype="video/mp4", url=MP4)])
        self.item = {"__typename":"MediaPlayback", "id":ID, "date":self.day, "canAddToReel":True,
                     "keywordsDisplay":[dict(slug="fastcast")], "slug":"fastcast-tuesday-s-best-in-15-minutes-x0001",
                     "title":"FastCast: Tuesday's best in < 15 minutes", "feeds":[self.feed]}

    def test_topic_or_archive_deduplicates_and_keeps_whole_show(self):
        for topic in (True,False):
            [row] = fastcast_episodes(html(self.item,topic), self.day)
            self.assertEqual((row["gameDate"], row["publishedDate"], row["durationSeconds"]),
                             ("2026-05-19",self.day,860))
            self.assertEqual((row["mediaUrl"],row["captionUrl"]),(MP4,VTT))
            self.assertTrue(row["silver"] and row["gameRecap"])
            self.assertFalse(row["standalone"])
            for key in ("recapTier","canonicalEventKey","verifiedPlayable","narrationVerified"):
                self.assertNotIn(key,row)

    def test_news_is_not_game_material_and_captions_are_optional(self):
        self.item.update(title="FastCast: Tuesday's news in < 15 minutes",
                         slug="fastcast-tuesday-s-news-in-15-minutes")
        for caps in ([], [VTT.replace("19_FAST", "18_FAST")], [VTT.replace("mlb.com","example.com")]):
            self.feed["closedCaptions"] = caps
            [row] = fastcast_episodes(html(self.item), date.fromisoformat(self.day))
            self.assertFalse(row["gameRecap"])
            self.assertEqual(row["captionUrl"],"")

    def test_reject_malformed_unrelated_conflicting_and_future(self):
        for change in (dict(id="different"),dict(slug="../../escape"),dict(title="Spotlight"),
                       dict(date="2026-05-28"), dict(feeds=[None]), dict(keywordsDisplay=[]),
                       dict(canAddToReel=False),dict(feeds=[self.feed,deepcopy(self.feed)])):
            self.assertEqual(fastcast_episodes(html(dict(self.item,**change)), "2026-06-01"), [])
        for payload in (None, {}, b"\xff", "window.__VIDEO_INIT_STATE__ = ;", "x"*2_000_001,
                        html(self.item,other=True)):
            self.assertEqual(fastcast_episodes(payload,self.day),[])
        self.assertEqual(fastcast_episodes(html(self.item), "2026-05-19"),[])

    def test_only_official_date_matched_mp4(self):
        for link in (MP4+"?token=bad", MP4.replace("https:","http:"), MP4.replace("/19/","/18/"),
                     MP4.replace(".com/",".com.evil.com/"), MP4.replace("/19/","/../"), "javascript:void(0)"):
            self.feed["playbacks"][0]["url"] = link
            self.assertEqual(fastcast_episodes(html(self.item), self.day),[])


if __name__ == "__main__":
    unittest.main()
