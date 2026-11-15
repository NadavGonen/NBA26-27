import unittest
from unittest.mock import patch
from types import SimpleNamespace as NS
from datetime import datetime, timezone, timedelta
import numpy as np
import pandas as pd
from ml_projections import parse_log, feature_row, TARGETS, clean_predictions, game_projection, training_rows, team_context, add_team_features, run_ml, RegressionBlend


class MLTests(unittest.TestCase):
    def test_concurrent_model_run_is_rejected_and_lock_released(self):
        def running(*args, **kwargs):
            with self.assertRaisesRegex(RuntimeError, "already in progress"):
                run_ml(None)
            return "done"
        with patch("ml_projections._run_ml", side_effect=running):
            self.assertEqual(run_ml(None), "done")
        with patch("ml_projections._run_ml", return_value="next"):
            self.assertEqual(run_ml(None), "next")

    def test_per_target_algorithm_selection(self):
        first = NS(predict=lambda x: np.array([[1., 2.]]))
        second = NS(predict=lambda x: np.array([[3., 4.]]))
        np.testing.assert_equal(RegressionBlend([first, second], [0, 1]).predict(None), [[1., 4.]])

    def test_parser_regular_season_and_shooting(self):
        names = ["minutes", "points", "totalRebounds", "assists", "steals", "blocks", "turnovers",
                 "fieldGoalsMade-fieldGoalsAttempted", "freeThrowsMade-freeThrowsAttempted",
                 "threePointFieldGoalsMade-threePointFieldGoalsAttempted"]
        data = {"names": names, "events": {"1": {"gameDate": "2025-01-01T00:00Z", "team": {"id": "1"},
                 "opponent": {"id": "2"}, "atVs": "vs"}}, "seasonTypes": [
                 {"displayName": "2024-25 Regular Season", "categories": [{"type": "event", "events": [
                     {"eventId": "1", "stats": ["30:30", "23", "6", "7", "2", "1", "3", "8-15", "5-6", "2-5"]}]}]}]}
        row = parse_log(data, 12, 2025)[0]
        self.assertEqual(row["MIN"], 30.5)
        self.assertEqual(row["FGA"], 15)
        self.assertEqual(row["3PM"], 2)

    def test_features_cannot_see_target_or_later_games(self):
        dates = pd.date_range("2025-01-01", periods=15, tz="UTC")
        frame = pd.DataFrame([{**dict.fromkeys(TARGETS, 10.0), "date": d, "season": 2025} for d in dates])
        origin = dates[10]
        before = feature_row(frame, dates[12], origin, "1", "2", 1)
        frame.loc[frame.date >= origin, TARGETS] = 99999
        after = feature_row(frame, dates[12], origin, "1", "2", 1)
        self.assertEqual(before[0], after[0])
        np.testing.assert_equal(before[1], after[1])

    def test_valid_shooting_and_scoring(self):
        prediction = clean_predictions([100] * len(TARGETS))[0]
        row = dict(zip(TARGETS, prediction))
        self.assertLessEqual(row["MIN"], 48)
        self.assertLessEqual(row["FGM"], row["FGA"])
        self.assertEqual(row["PTS"], 2 * row["FGM"] + row["3PM"] + row["FTM"])

    def test_weekly_rows_support_numeric_stat_names(self):
        frame = pd.DataFrame([{**dict.fromkeys(TARGETS, 2.0), "player_id": 1, "event_id": str(i),
                               "date": d, "season": 2025, "team": "1", "opponent": "2", "home": 1}
                              for i, d in enumerate(pd.date_range("2025-01-01", periods=20, tz="UTC"))])
        x, y, *_ = training_rows(frame)
        self.assertGreater(len(x), 0)
        self.assertTrue((y[:, TARGETS.index("3PM")] == 2).all())

    def test_opponent_context_excludes_future_results(self):
        dates = pd.date_range("2025-01-01", periods=2, tz="UTC")
        frame = pd.DataFrame([{"date": dates[0], "event_id": "1", "team": "1", "opponent": "2", "team_points": 100, "opponent_points": 90},
                              {"date": dates[1], "event_id": "2", "team": "1", "opponent": "2", "team_points": 999, "opponent_points": 999}])
        result = add_team_features({"team": "1", "opponent": "2"}, team_context(frame), dates[1], {})
        self.assertEqual(result["team_scored10"], 100)
        self.assertEqual(result["opponent_allowed10"], 100)

    def test_old_or_other_matchup_never_used(self):
        league = NS(currentMatchupPeriod=4, year=2027)
        payload = {"promoted": True, "week": 4, "season": 2027, "created_at": datetime.now(timezone.utc).isoformat(),
                   "games": [{"player_id": 1, "day": 27, "stats": {"PTS": 12}}]}
        self.assertEqual(game_projection(payload, league, 1, 27), {"PTS": 12})
        self.assertIsNone(game_projection(payload, league, 1, 28))
        payload["week"] = 3
        self.assertIsNone(game_projection(payload, league, 1, 27))
        payload["week"] = 4
        payload["created_at"] = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        self.assertIsNone(game_projection(payload, league, 1, 27))


if __name__ == "__main__":
    unittest.main()
