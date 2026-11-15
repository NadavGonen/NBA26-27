import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from player_records import capture_player_day


class PlayerRecordTests(unittest.TestCase):
    def test_only_actual_active_performances_and_historical_owner(self):
        def player(pid, slot, minutes):
            stats = {"MIN": minutes, "PTS": 35, "REB": 6, "AST": 4, "STL": 1, "BLK": 2, "3PM": 3,
                     "TO": 1, "FGM": 12, "FGA": 20, "FTM": 8, "FTA": 9, "FG%": .6, "FT%": 8 / 9}
            return NS(playerId=pid, name=str(pid), slot_position=slot,
                      stats={"2": {"total": stats, "date": datetime(2026, 10, 21, 23, tzinfo=timezone.utc)}})
        active = player(1, "F", 30)
        box = NS(home_team=NS(team_name="Historical owner"), home_lineup=[active, player(2, "BE", 35), player(3, "IR", 25), player(4, "G", 0)],
                 away_team=None)
        rows = capture_player_day([box, box], 1, 2)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Team"], "Historical owner")
        self.assertEqual(rows[0]["Date"], "22/10/2026")
        self.assertEqual(rows[0]["PTS"], 35)


if __name__ == "__main__":
    unittest.main()
