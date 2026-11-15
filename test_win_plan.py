import unittest
from types import SimpleNamespace as NS
from datetime import datetime, timezone
from win_plan import legal_lineup, shooting, objective, LOCAL_ZONE, game_time, has_remaining_game_today


class WinPlanTests(unittest.TestCase):
    def test_positions_and_unique_players(self):
        players = [NS(playerId=1, eligibleSlots=["G", "UT"]), NS(playerId=2, eligibleSlots=["G"]),
                   NS(playerId=3, eligibleSlots=["C"]), NS(playerId=4, eligibleSlots=["C"])]
        lineup = legal_lineup(players, ["G", "C", "UT"], {1: 10, 2: 8, 3: 7, 4: 2})
        self.assertEqual({p.playerId for p, _ in lineup}, {1, 2, 3})
        self.assertEqual(len(lineup), 3)
        self.assertTrue(all(slot in p.eligibleSlots for p, slot in lineup))

    def test_fewer_turnovers_help_and_weighted_percentages(self):
        from projections import COUNTS
        totals = dict.fromkeys(COUNTS, 10.0)
        totals.update(FGM=5, FGA=10, FTM=3, FTA=4)
        totals = shooting(totals)
        self.assertEqual(totals["FG%"], .5)
        self.assertEqual(totals["FT%"], .75)
        better = {**totals, "TO": 5}
        self.assertGreater(objective(better, totals), objective(totals, totals))

    def test_israel_midnight_does_not_shift_scoring_day(self):
        utc = datetime(2026, 11, 15, 23, 0, tzinfo=timezone.utc)
        self.assertEqual(utc.astimezone(LOCAL_ZONE).day, 16)
        player = NS(schedule={"27": {"date": utc}})
        self.assertEqual(game_time(player, 27), utc)
        self.assertIsNone(game_time(player, 28))

    def test_only_current_scoring_day_future_games(self):
        now = datetime(2026, 11, 15, 20, tzinfo=timezone.utc)
        # 01:00 on Nov 16 in Israel is still the Nov 15 ESPN game slate.
        game = datetime(2026, 11, 15, 23, tzinfo=timezone.utc)
        player = NS(schedule={"27": {"date": game}})
        self.assertTrue(has_remaining_game_today(player, 27, now))
        self.assertFalse(has_remaining_game_today(player, 28, now))
        self.assertFalse(has_remaining_game_today(player, 27, game))
        self.assertFalse(has_remaining_game_today(NS(schedule={}), 27, now))


if __name__ == "__main__":
    unittest.main()
