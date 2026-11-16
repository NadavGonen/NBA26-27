from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import json
import unittest
from forecast_review import save_daily_forecasts, review_rows
from projections import COUNTS


class ForecastReviewTests(unittest.TestCase):
    def forecast(self):
        now = datetime.now(timezone.utc)
        row = {"Day": 1, "Team": "A", "Player": "P", "Source": "Season",
               "Game time (UTC)": (now + timedelta(hours=1)).isoformat(), **dict.fromkeys(COUNTS, 2.0)}
        return {"week": 1, "loaded_at": now.isoformat(), "players": [row]}

    def test_archive_is_pregame_current_day_and_immutable(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            snapshot = self.forecast()
            save_daily_forecasts(snapshot, 1, 2027, 1, root)
            snapshot["players"][0]["PTS"] = 99
            save_daily_forecasts(snapshot, 1, 2027, 1, root)
            files = list(root.rglob("*.json"))
            self.assertEqual(len(files), 1)
            self.assertEqual(json.loads(files[0].read_text())["PTS"], 2)
            snapshot["players"][0]["Player"] = "Late"
            snapshot["players"][0]["Game time (UTC)"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            save_daily_forecasts(snapshot, 1, 2027, 1, root)
            snapshot["players"][0]["Day"] = 2
            save_daily_forecasts(snapshot, 1, 2027, 1, root)
            self.assertEqual(len(list(root.rglob("*.json"))), 1)

    def test_actuals_missing_data_dnp_and_shooting(self):
        snapshot = self.forecast()
        saved = [{**snapshot["players"][0], "Week": 1, "Saved at": snapshot["loaded_at"]}]
        player = NS(name="P", stats={"1": {"total": {"MIN": 30, "PTS": 9, "FGM": 3, "FGA": 6}}})
        box = NS(home_team=NS(team_name="A"), home_lineup=[player])
        rows = review_rows(saved, [box])
        self.assertEqual(rows[0]["Actual PTS"], 9)
        self.assertEqual(rows[0]["Actual FG%"], .5)
        self.assertIsNone(rows[0]["Actual REB"])
        player.stats = {}
        self.assertEqual(review_rows(saved, [box]), [])
        player.stats = {"1": {"total": {"MIN": 0}}}
        row = review_rows(saved, [box])[0]
        self.assertEqual(row["Actual PTS"], 0)
        self.assertIsNone(row["Actual FG%"])


if __name__ == "__main__":
    unittest.main()
