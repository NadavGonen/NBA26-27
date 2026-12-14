import unittest
from projections import COUNTS
from matchup_impact import estimate, player_line


class OpponentImpactTests(unittest.TestCase):
    def setUp(self):
        self.avg = dict.fromkeys(COUNTS, 2.)
        self.avg.update(MIN=24., PTS=12., FGA=5., FTA=3.)
        self.pool = {i: ("C" if i < 6 else "PG", self.avg) for i in range(11)}
        self.lines = {i: dict(self.avg) for i in range(1, 11)}
        self.boxes = {i: ({"10": {}, "9": self.lines}, 100.) for i in range(10)}

    def test_position_and_turnovers(self):
        self.lines[8]["PTS"] = 100
        result = estimate(0, "10", self.boxes, self.pool, self.avg)
        self.assertEqual(result["impact"], 0)
        self.assertEqual(len(result["changes"]), 9)
        for i in range(1, 6):
            self.lines[i]["TO"] = 1.
        result = estimate(0, "10", self.boxes, self.pool, self.avg)
        self.assertGreater(result["impact"], 0)
        self.assertLess(result["changes"]["TO"], 0)
        self.assertEqual(self.avg["TO"], 2.)

    def test_insufficient_sample(self):
        self.assertIsNone(estimate(0, "10", {1:self.boxes[1]}, self.pool, self.avg))

    def test_per_minute_and_shooting(self):
        for i in range(1, 6):
            self.lines[i] = {k: v * 1.5 for k, v in self.avg.items()}
        result = estimate(0, "10", self.boxes, self.pool, self.avg)
        self.assertEqual(result["impact"], 0)
        self.assertAlmostEqual(result["adjusted"]["FG%"], .4)

    def test_missing_schedule_and_invalid_player_do_not_hide_other_results(self):
        from types import SimpleNamespace as NS
        from datetime import datetime, timezone
        from unittest.mock import patch
        import matchup_impact as m
        now = datetime.now(timezone.utc)
        players = [NS(playerId=i, proTeam="NYK", name=str(i), position="C",
                      schedule={"1": {"team": "HOU" if i != 2 else "DAL"}}) for i in range(3)]
        def schedule(team, year):
            return [("2025-01-01T12:00Z", str(i)) for i in range(10)] if team == "10" else None
        with (patch.object(m, "recent_games", side_effect=schedule),
              patch.object(m, "box_lines", return_value=self.boxes[0]),
              patch.object(m, "player_games", return_value=[]),
              patch.object(m, "injury_feed", return_value=None),
              self.assertLogs("matchup_impact", level="ERROR")):
            rows = m.matchup_impacts(players, dict.fromkeys(range(3), now), 2027, 1, 1,
                                     self.pool, {0: self.avg, 1: {}})
        self.assertEqual(rows[0][0], "0.0%")
        self.assertEqual(rows[1][0], "Data error")
        self.assertEqual(rows[2][0], "Schedule missing")

    def test_offline_cache(self):
        import matchup_impact as m
        from unittest.mock import patch
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as d, patch.object(m, "CACHE", Path(d)):
            with patch.object(m, "fetch_schedule", return_value=[["2026-12-01", "123"]]), patch.object(m, "fetch_box", return_value=self.boxes[0]):
                m.recent_games("10", 2027)
                m.box_lines("123")
            m.recent_games.clear()
            m.box_lines.clear()
            with patch.object(m, "fetch_schedule", side_effect=m.requests.Timeout), patch.object(m, "fetch_box", side_effect=AssertionError):
                self.assertEqual(m.recent_games("10", 2027)[0][1], "123")
                self.assertEqual(m.box_lines("123")[0]["9"][1]["PTS"], 12.)
            m.recent_games.clear()
            m.box_lines.clear()

    def test_display_units(self):
        from matchup_impact import category_deltas
        from win_plan import impact_grid
        values = category_deltas({"baseline": {"PTS":20, "FGM":4, "FGA":10, "TO":3},
                                  "adjusted":{"PTS":22.5, "FG%":.425, "TO":2}})
        html = impact_grid(values)
        self.assertIn('PTS: <b style="color:#16703e">+2.5</b>', html)
        self.assertIn('TO: <b style="color:#16703e">-1.0</b>', html)
        self.assertIn('FG%: <b style="color:#16703e">+2.5</b>', html)
        self.assertNotIn(' pp', html)
        self.assertEqual(html.count('<span>'), 9)
