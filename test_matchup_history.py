import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS

from matchup_history import history, save_finals, save_snapshot
from projections import CATEGORIES


class MatchupHistoryTests(unittest.TestCase):
    def test_immutable_forecasts_and_final_comparison(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            teams = [NS(team_id=i, team_name=str(i)) for i in range(4)]
            league = NS(league_id=123, year=2027, currentMatchupPeriod=9, teams=teams)
            game = dict(score=(8, 1), warnings=[], totals={
                "home": dict.fromkeys(CATEGORIES, 2), "away": dict.fromkeys(CATEGORIES, 1)})
            snap = dict(week=9, loaded_at="2026-12-14T11:00:00+00:00", days_remaining=7,
                        results={(9, 0, 1): game, (9, 2, 3): game})
            save_snapshot(league, snap, root)
            game["score"] = (7, 2)
            game["totals"]["home"]["PTS"] = 0
            save_snapshot(league, snap, root)
            snap["loaded_at"] = "2026-12-14T12:00:00+00:00"
            save_snapshot(league, snap, root)
            def read(team):
                return list(history(123, 2027, 9, team, root))
            self.assertEqual([r["forecast"] for r in read(2)], [[8, 1], [7, 2]])
            box = NS(home_team=teams[0], away_team=teams[1], home_wins=7, away_wins=2,
                     home_ties=0, home_stats={c: {"result": "LOSS" if c in ("PTS", "TO") else "WIN"}
                                             for c in CATEGORIES}, away_stats={})
            save_finals(league, 9, [box], root)
            self.assertNotIn("actual", read(0)[0])
            league.currentMatchupPeriod = 10
            save_finals(league, 9, [box], root)
            self.assertEqual(read(0)[0]["missed_categories"], ["PTS"])
            self.assertEqual(read(0)[0]["win_error"], 1)
            self.assertEqual(read(1)[0]["win_error"], -1)
            self.assertEqual(read(1)[1]["win_error"], 0)
            self.assertNotIn("actual", read(3)[0])
            self.assertFalse(list(history(123, 2027, 8, 0, root)))
