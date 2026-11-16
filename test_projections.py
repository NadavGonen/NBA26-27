import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

from projections import COUNTS, averages, load_projections, remaining_matchup_periods


class ProjectionTests(unittest.TestCase):
    def test_current_monday_extends_through_sunday(self):
        # Tuesday in Israel, still Monday's NBA scoring day in New York.
        player = NS(schedule={"28": {"date": datetime(2026, 11, 17, 1, tzinfo=timezone.utc)}})
        league = NS(matchup_ids={5: ["28"]}, teams=[NS(roster=[player])],
                    settings=NS(matchup_periods={"5": [5]}))
        self.assertEqual(remaining_matchup_periods(league, 5), list(range(28, 35)))
        league.settings.matchup_periods["5"] = [5, 6]
        self.assertEqual(remaining_matchup_periods(league, 5), list(range(28, 42)))

    def test_daily_rotation_and_weighted_shooting(self):
        future = datetime.now() + timedelta(days=1)
        def player(pid, points):
            avg = dict.fromkeys(COUNTS, 1.0)
            avg.update(PTS=points, FGM=4, FGA=10, FTM=2, FTA=4)
            return NS(playerId=pid, name=str(pid), schedule={str(d): {"date": future} for d in (1, 2)},
                      stats={"2027_total": {"avg": avg}})
        first, second = player(1, 10), player(2, 20)
        home = NS(team_id=1, team_name="Home", roster=[first, second])
        away = NS(team_id=2, team_name="Away", roster=[])
        actual = {k: {"value": 0.0} for k in COUNTS}
        actual.update(FGM={"value": 5}, FGA={"value": 10}, FTM={"value": 0}, FTA={"value": 0})
        actual.update({k: {"value": 0.0} for k in ("FG%", "FT%")})
        box = NS(home_team=home, away_team=away, home_stats=actual, away_stats=actual)
        def daily(day):
            lineup = [NS(playerId=p.playerId, name=p.name,
                         slot_position="G" if p.playerId == day else "BE") for p in (first, second)]
            return NS(home_team=home, away_team=away, home_lineup=lineup,
                      away_lineup=[NS(playerId=3, name="Bench", slot_position="BE")])
        league = NS(currentMatchupPeriod=1, current_week=1, year=2027,
                    matchup_ids={1: [1, 2]}, teams=[home, away])
        league.box_scores = lambda *args, **kwargs: [daily(kwargs["scoring_period"])] if kwargs else [box]
        data = load_projections(league)
        result = data["results"][(1, 1, 2)]
        self.assertEqual([(r["Day"], r["Player"]) for r in data["players"]], [(1, "1"), (2, "2")])
        self.assertEqual(result["totals"]["home"]["PTS"], 30)
        self.assertAlmostEqual(result["totals"]["home"]["FG%"], 13 / 30)
        self.assertEqual(result["warnings"], [])

    def test_season_first_and_espn_fallback(self):
        p = NS(stats={"2027_total": {"avg": {"PTS": 12}},
                      "2027_projected": {"avg": {"PTS": 99, "REB": 8}}})
        values, source = averages(p, 2027)
        self.assertEqual(values["PTS"], 12)
        self.assertEqual(values["REB"], 8)
        self.assertEqual(values["AST"], 0)
        self.assertIn("Missing", source)


if __name__ == "__main__":
    unittest.main()
