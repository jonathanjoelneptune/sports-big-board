"""Synthetic offline examples. Avoid invoking the application's startup hooks."""
from pathlib import Path
from types import ModuleType
import unittest
from unittest.mock import patch

offline = ModuleType("offline")
offline.__path__ = [str(Path(__file__).resolve().parents[1] / "sbb")]
with patch.dict("sys.modules", offline=offline):
    from offline.gold_chapters import chapter_candidates, parse_chapters

NBA = dict(league="NBA", id="abcde_12345", channelId="UCWJ2lWNubArHWmf3FIHbfcQ",
           gameDate="2026-11-09", description="0:00 Bulls at Trail Blazers\n2:12 Standings")
BASKETBALL = dict(league="NBA", canonicalEventKey="NBA:10", date="2026-11-09",
                  away="Chicago Bulls", home="Portland Trail Blazers")
NFL = dict(league="NFL", id="12345-abcde", channelId="UCiio0ydw439X13KyZgMIcHw",
           season=2026, week=10, description="0:00 Intro\n0:30 Jets vs. Bills\n2:20 Outro")
FOOTBALL = dict(league="NFL", canonicalEventKey="NFL:42", date="2026-11-15",
                away="Buffalo Bills", home="New York Jets")
SCHEDULE = {(2026, 10): ("2026-11-12", "2026-11-16")}


class ChapterDiscovery(unittest.TestCase):
    def test_match_has_only_event_bounds_and_publisher_link(self):
        episode = dict(NFL, commentaryLikely=True, recapTier="gold", verified=True,
                       description="Intro text\n0:00 Intro\n0:30 Jets vs. Bills\n"
                                   "1:14 Bills vs. Jets pressers\n2:20 Outro")
        self.assertEqual(chapter_candidates(episode, [FOOTBALL], nfl_windows=SCHEDULE), [
            dict(canonicalEventKey="NFL:42", league="NFL", date="2026-11-15",
                 startSeconds=30, endSeconds=74,
                 url="https://www.youtube.com/watch?v=12345-abcde&t=30s")])

    def test_nba_date_team_direction_and_whole_nickname(self):
        rows = [BASKETBALL, dict(BASKETBALL, date="2026-11-10"),
                dict(BASKETBALL, league="NFL")]
        for label in ["BULLS at Trail Blazers", "Chicago Bulls at Portland Trail Blazers"]:
            episode = dict(NBA, description="0:00 " + label + "\n2:12 Player of the Night")
            found, = chapter_candidates(episode, rows)
            self.assertEqual((found["startSeconds"], found["endSeconds"]), (0, 132))
        for label in ["Trail Blazers at Bulls", "Bulls at Blazers", "Bulls at Portland",
                      "Bulls at Trail Blazers reactions", "Bulls at Trail Blazers & Nets"]:
            self.assertFalse(chapter_candidates(dict(NBA, description="0:00 " + label +
                                                     "\n2:12 Player of the Night"), rows))

    def test_require_channel_and_valid_video_id(self):
        for changes in [dict(channelId=None, channelTitle="NBA"), dict(channelId=NFL["channelId"]),
                        dict(league="NCAA"), dict(id="abcde_12345&x=1"), dict(id="")]:
            self.assertFalse(chapter_candidates(dict(NBA, **changes), [BASKETBALL]))

    def test_require_actual_date_and_unambiguous_event(self):
        for day in [None, "", "2026-11-31", "2026-11-10"]:
            ep = dict(NBA, gameDate=day, publishedAt="2026-11-09T22:00Z")
            self.assertFalse(chapter_candidates(ep, [BASKETBALL]))
        other = dict(BASKETBALL, canonicalEventKey="NBA:20")
        self.assertFalse(chapter_candidates(NBA, [BASKETBALL, other]))
        self.assertFalse(chapter_candidates(NBA, [dict(other, canonicalEventKey="NFL:20")]))

    def test_week_needs_independent_and_bounded_schedule(self):
        for bounds in [None, {}, {(2026, 11): SCHEDULE[(2026, 10)]},
                       {(2026, 10): ("2026-11-01", "2026-11-30")},
                       {(2026, 10): ("2026-11-17", "2026-11-20")}]:
            self.assertFalse(chapter_candidates(NFL, [FOOTBALL], nfl_windows=bounds))
        rematch = dict(FOOTBALL, date="2026-11-16", canonicalEventKey="NFL:43")
        self.assertFalse(chapter_candidates(NFL, [FOOTBALL, rematch], nfl_windows=SCHEDULE))

    def test_invalid_boundaries_reject_episode(self):
        for marker in ["0:99 Ad", "1:5 Press", "1:20", "0:00 Dup", "0:25 Descending",
                       "1:60:00 Invalid", "Press at 0:45", "1:10 Two 1:23"]:
            text = f"0:00 Intro\n0:30 Bulls at Trail Blazers\n{marker}\n2:12 Outro"
            self.assertFalse(parse_chapters(text), marker)
        self.assertEqual(parse_chapters("00:00 Start\n1:01:59 - End"), [(0, "Start"), (3719, "End")])

    def test_no_inferred_end_or_duplicated_game(self):
        for text in ["0:00 Intro\n0:40 Bulls at Trail Blazers",
                     "0:00 Bulls at Trail Blazers\n0:40 Bulls at Trail Blazers\n2:00 End"]:
            self.assertFalse(chapter_candidates(dict(NBA, description=text, durationSeconds=900),
                                                [BASKETBALL]))

    def test_reject_contradictory_metadata(self):
        self.assertFalse(chapter_candidates(dict(NBA, durationSeconds=120), [BASKETBALL]))
        self.assertFalse(chapter_candidates(NBA, [dict(BASKETBALL, eventId="20")]))
        self.assertFalse(chapter_candidates(NBA, None))


if __name__ == "__main__":
    unittest.main()
