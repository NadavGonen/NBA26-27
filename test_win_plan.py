import unittest
from types import SimpleNamespace as NS
from datetime import datetime, timezone
from unittest.mock import patch
from win_plan import legal_lineup, shooting, objective, LOCAL_ZONE, game_time, has_remaining_game_today, weekly_lineup_plan, compare_lineup_players
from projections import COUNTS
from win_plan import category_statuses, style_player_contributions, recommendation_state, cached_recommend
from win_plan import rank_matchup_contributions
from win_plan import weekly_candidate_order
import pandas as pd


class WinPlanTests(unittest.TestCase):
    def test_win_plan_uses_dashboard_team_or_left_side(self):
        from win_plan import select_win_plan_team
        box = NS(home_team=NS(team_id=8), away_team=NS(team_id=3))
        self.assertIs(select_win_plan_team(box, 3), box.away_team)
        self.assertIs(select_win_plan_team(box, 8), box.home_team)
        self.assertIs(select_win_plan_team(box, 5), box.home_team)

    def test_weekly_order_includes_negative_swaps_and_stable_ties(self):
        players = {1: NS(name="Zed"), 2: NS(name="Amy"), 3: NS(name="Ben"), 4: NS(name="Unrated")}
        self.assertEqual(weekly_candidate_order(players, {1: .5, 2: .5, 3: -.1}), [2, 1, 3])
        self.assertEqual(weekly_candidate_order({1: players[1]}, {1: .5, 2: .8}), [1])

    def test_market_ranking_prioritizes_close_categories_over_safe_ones(self):
        players = {1: NS(name="Points"), 2: NS(name="Assists")}
        totals = {**dict.fromkeys(COUNTS, 100.0), "PTS": 500, "FG%": .5, "FT%": .5}
        opponent = {**totals, "PTS": 100, "AST": 105}
        stats = {1: {**dict.fromkeys(COUNTS, 0.0), "PTS": 30},
                 2: {**dict.fromkeys(COUNTS, 0.0), "AST": 10}}
        self.assertEqual(rank_matchup_contributions([1, 2], players, stats, totals, opponent), [2, 1])

    def test_recommendation_cache_reuses_results_and_refresh_invalidates(self):
        cached_recommend.clear()
        args = (None, None, None, None, None, None, 123, 2027, 5, 28, 3)
        with patch("win_plan.recommend", return_value="computed") as calculate:
            for _ in range(2):
                self.assertEqual(cached_recommend(*args, "refresh-1", "model", "injury", "state"), "computed")
            self.assertEqual(calculate.call_count, 1)
            cached_recommend(*args, "refresh-2", "model", "injury", "state")
            cached_recommend(*args, "refresh-2", "model", "injury", "locked-game")
            self.assertEqual(calculate.call_count, 3)
        cached_recommend.clear()

    def test_state_stamp_changes_at_tipoff_and_when_market_changes(self):
        tipoff = datetime(2026, 11, 17, 0, tzinfo=timezone.utc)
        player = NS(playerId=7, injuryStatus="ACTIVE", eligibleSlots=["G"], stats={},
                    schedule={"28": {"date": tipoff}})
        raw = {"settings": {}, "teams": []}
        before = datetime(2026, 11, 16, 23, 58, tzinfo=timezone.utc)
        later = datetime(2026, 11, 16, 23, 59, tzinfo=timezone.utc)
        stamp = recommendation_state(raw, [player], [], 28, before)
        self.assertEqual(stamp, recommendation_state(raw, [player], [], 28, later))
        self.assertNotEqual(stamp, recommendation_state(raw, [player], [], 28, tipoff))
        player.injuryStatus = "OUT"
        self.assertNotEqual(stamp, recommendation_state(raw, [player], [], 28, before))

    def test_category_outlook_accounts_for_remaining_games_and_turnovers(self):
        totals = {**dict.fromkeys(COUNTS, 100.0), "FG%": .5, "FT%": .8}
        opponent = {**totals, "PTS": 105, "REB": 95, "AST": 150, "TO": 105}
        remaining = dict.fromkeys(COUNTS, 50.0)
        statuses = category_statuses(totals, opponent, remaining, remaining)
        self.assertEqual(statuses["PTS"]["label"], "Chase")
        self.assertEqual(statuses["REB"]["label"], "Protect")
        self.assertEqual(statuses["AST"]["label"], "Long shot")
        self.assertEqual(statuses["TO"]["label"], "Protect")
        empty = dict.fromkeys(COUNTS, 0.0)
        late = category_statuses(totals, opponent, empty, empty)
        self.assertEqual(late["PTS"]["label"], "Long shot")
        self.assertEqual(late["REB"]["label"], "Strong lead")
        self.assertLess(late["FG%"]["band"], statuses["FG%"]["band"])

    def test_comparison_highlights_lower_turnovers_and_preserves_ties(self):
        frame = pd.DataFrame([{**dict.fromkeys(COUNTS, 1.0), "FG%": .5, "FT%": .5},
                              {**dict.fromkeys(COUNTS, 1.0), "TO": 2.0, "FG%": .5, "FT%": .5}])
        statuses = {cat: {"close": True} for cat in frame.columns}
        styles = style_player_contributions(frame, statuses)
        self.assertIn("font-weight:700", styles.loc[0, "TO"])
        self.assertNotIn("font-weight:700", styles.loc[1, "TO"])
        self.assertNotIn("font-weight:700", styles.loc[0, "PTS"])

    def test_direct_comparison_preserves_week_and_weights_shooting(self):
        first = NS(playerId=1, name="Starter", eligibleSlots=["G"])
        second = NS(playerId=2, name="Bench", eligibleSlots=["G"])
        first_stats = {**dict.fromkeys(COUNTS, 0.0), "PTS": 10, "FGM": 2, "FGA": 5}
        second_stats = {**dict.fromkeys(COUNTS, 0.0), "PTS": 20, "FGM": 6, "FGA": 10}
        week = shooting({**dict.fromkeys(COUNTS, 0.0), "PTS": 100, "FGM": 40, "FGA": 100})
        opponent = {**week, "PTS": 105}
        after, lineup, rows = compare_lineup_players([(first, "G")], first, second, ["G"],
                                                     first_stats, second_stats, week, opponent)
        self.assertEqual(after["PTS"], 110)
        self.assertAlmostEqual(after["FG%"], 44 / 105)
        self.assertEqual(lineup[0][0].playerId, 2)
        self.assertGreater(next(r for r in rows if r["Category"] == "PTS")["Category impact"], 0)
        second.eligibleSlots = ["C"]
        with self.assertRaises(ValueError):
            compare_lineup_players([(first, "G")], first, second, ["G"],
                                   first_stats, second_stats, week, opponent)

    def test_large_lineup_search_matches_scalar_scores_and_tie_order(self):
        from win_plan import best_daily_option
        from random import Random
        rng = Random(27)
        players = [NS(playerId=i, eligibleSlots=["UT"]) for i in range(9)]
        days = [1, 2, 3]
        slots = {day: ["UT"] * 4 for day in days}
        opponent = shooting(dict.fromkeys(COUNTS, 80.0))
        fixed = dict.fromkeys(COUNTS, 0.0)
        for tied in (False, True):
            stats = {(day, p.playerId): {k: 0.0 if tied else rng.random() * 10 for k in COUNTS}
                     for day in days for p in players}
            args = players, days, slots, stats, fixed, opponent
            actual = weekly_lineup_plan(*args)
            with patch("win_plan.best_daily_option",
                       lambda options, rest, target, matrix: best_daily_option(options, rest, target, None)):
                self.assertEqual(actual, weekly_lineup_plan(*args))

    def test_weekly_plan_counts_only_games_that_fit(self):
        players = [NS(playerId=i, eligibleSlots=["UT"]) for i in (1, 2)]
        def stats(points):
            return {**dict.fromkeys(COUNTS, 0.0), "PTS": points}
        contributions = {(1, 1): stats(10), (2, 1): stats(10), (2, 2): stats(30)}
        opponent = {**dict.fromkeys(COUNTS, 100), "FG%": .5, "FT%": .5}
        final, plan = weekly_lineup_plan(players, [1, 2], {1: ["UT"], 2: ["UT"]},
                                        contributions, stats(5), opponent)
        self.assertEqual(final["PTS"], 45)
        self.assertEqual(plan[2][0][0].playerId, 2)
        # Removing a benched game costs nothing; replacement's future game counts.
        final, _ = weekly_lineup_plan([players[1]], [1, 2], {1: ["UT"], 2: ["UT"]},
                                     contributions, stats(5), opponent)
        self.assertEqual(final["PTS"], 35)

    def test_weekly_plan_rebalances_close_categories(self):
        players = [NS(playerId=i, eligibleSlots=["UT"]) for i in (1, 2)]
        pts = {**dict.fromkeys(COUNTS, 0.0), "PTS": 10}
        reb = {**dict.fromkeys(COUNTS, 0.0), "REB": 10}
        contributions = {(d, i): value for d in (1, 2) for i, value in ((1, pts), (2, reb))}
        opponent = {**dict.fromkeys(COUNTS, 0.0), "PTS": 8, "REB": 8, "FG%": .5, "FT%": .5}
        final, _ = weekly_lineup_plan(players, [1, 2], {1: ["UT"], 2: ["UT"]},
                                     contributions, dict.fromkeys(COUNTS, 0.0), opponent)
        self.assertEqual((final["PTS"], final["REB"]), (10, 10))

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
