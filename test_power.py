import unittest
from types import SimpleNamespace
from unittest.mock import patch
from power import CATEGORIES, standing_rows, calculate_power, calculate_roster_power, weekly_record
from projections import COUNTS


class PowerTests(unittest.TestCase):
    def test_standing_ties_and_unplayed_week(self):
        box = SimpleNamespace(home_team=SimpleNamespace(team_name="A"),
                              away_team=SimpleNamespace(team_name="B"),
                              home_wins=4, away_wins=3, home_ties=2, away_ties=2,
                              home_stats={}, away_stats={})
        self.assertEqual(standing_rows(box, 9, 9), [])
        box.home_stats = {"AST": {"result": "TIE", "value": 6},
                          "TO": {"result": "WIN", "value": 2}}
        home, away = standing_rows(box, 8, 9)
        self.assertEqual((home["Category Wins"], away["Category Wins"]), (5, 4))
        self.assertEqual((home["AST"], home["TO"], home["PTS"]), (0.5, 1, 0))

    def test_roster_power_excludes_out_and_injured_reserve(self):
        available = [SimpleNamespace(lineupSlot="PG", injuryStatus="ACTIVE"),
                     SimpleNamespace(lineupSlot="BE", injuryStatus="DAY_TO_DAY")]
        excluded = [SimpleNamespace(lineupSlot="BE", injuryStatus="OUT"),
                    SimpleNamespace(lineupSlot="IR", injuryStatus="ACTIVE"),
                    SimpleNamespace(lineupSlot="IL", injuryStatus="ACTIVE"),
                    SimpleNamespace(lineupSlot="IL+", injuryStatus="ACTIVE"),
                    SimpleNamespace(lineupSlot="BE", injuryStatus="INJURED_RESERVE")]
        team = SimpleNamespace(team_name="A", roster=available + excluded)
        with patch("projections.averages", return_value=(dict.fromkeys(COUNTS, 10), "Season")) as averages:
            result = calculate_roster_power([team], 2027).iloc[0]
        self.assertEqual(averages.call_count, 2)
        self.assertEqual(result.players_used, 2)
        self.assertEqual(result.PTS_value, 10)
        self.assertEqual(result.power_score, 50)

    def record(self, week, team, value, turnovers):
        return {"week": week, "team_name": team, **dict.fromkeys(CATEGORIES, value), "TO": turnovers}

    def test_actual_production_turnovers_and_unfinished_exclusion(self):
        rows = [self.record(1, "A", 20, 1), self.record(1, "B", 10, 2),
                self.record(2, "A", 0, 99), self.record(2, "B", 99, 0)]
        result = calculate_power(rows, ["A", "B"], 2).set_index("team_name")
        self.assertEqual(result.loc["A", "power_score"], 100)
        self.assertEqual(result.loc["B", "power_score"], 0)
        self.assertEqual(result.loc["A", "TO_rank"], 1)
        self.assertEqual(result.loc["A", "weeks_used"], 1)

    def test_ties_are_neutral_and_missing_weeks_excluded(self):
        rows = [self.record(1, "A", 10, 1), self.record(1, "B", 10, 1),
                self.record(2, "A", 999, 0)]
        result = calculate_power(rows, ["A", "B"], 3)
        self.assertEqual(result.power_score.tolist(), [50, 50])
        self.assertEqual(result.power_rank.tolist(), [1, 1])
        self.assertTrue(weekly_record(1, "A", {}) is None)

    def test_first_week_is_explicitly_provisional(self):
        result = calculate_power([self.record(1, "A", 10, 1), self.record(1, "B", 9, 2)], ["A", "B"], 1)
        self.assertTrue(result.provisional.all())


if __name__ == "__main__":
    unittest.main()
