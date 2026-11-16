import unittest
from types import SimpleNamespace as NS
from projections import COUNTS
from trades import build_trade_model, evaluate_trade, recommend_trades


def sample_model():
    teams = []
    for tid in range(1, 5):
        roster = []
        for index in range(4):
            avg = {key: float(1 + (tid * 3 + index * 7 + k * 5) % 13) for k, key in enumerate(COUNTS)}
            avg.update(FGA=12 + index, FGM=4 + tid, FTA=5, FTM=3 + tid / 4)
            roster.append(NS(playerId=tid * 10 + index, name=f"P{tid}{index}", position="G", injuryStatus="ACTIVE",
                             lineupSlot="G", stats={"2027_total": {"avg": avg}}))
        teams.append(NS(team_id=tid, team_name=f"Team {tid}", roster=roster))
    return build_trade_model(teams, 2027)


class TradeTests(unittest.TestCase):
    def test_offered_player_search_respects_player_partner_and_fairness(self):
        model = sample_model()
        for send in model["teams"][1]["ids"]:
            expected = [evaluate_trade(model, 1, 2, send, receive) for receive in model["teams"][2]["ids"]]
            expected = [p for p in expected if p["fair"] and p["a"]["gain"] > 0]
            proposals = recommend_trades(model, 1, opponent=2, outgoing=send)
            self.assertEqual({p["receive"] for p in proposals}, {p["receive"] for p in expected})
            self.assertTrue(all(p["send"] == send and p["theirs"] == 2 for p in proposals))
        model["players"][10]["injury"] = "OUT"
        self.assertEqual(recommend_trades(model, 1, outgoing=10), [])

    def test_swapping_direction_preserves_analysis(self):
        m = sample_model()
        first = evaluate_trade(m, 1, 2, 10, 20)
        reverse = evaluate_trade(m, 2, 1, 20, 10)
        self.assertEqual(first["a"], reverse["b"])
        self.assertEqual(first["fair"], reverse["fair"])

    def test_averages_and_weighted_shooting(self):
        m = sample_model()
        trade = evaluate_trade(m, 1, 2, 10, 20)
        remaining = [m["players"][p]["avg"] for p in [11, 12, 13, 20]]
        expected = sum(p["FGM"] for p in remaining) / sum(p["FGA"] for p in remaining)
        fg = next(row for row in trade["a"]["details"] if row["Category"] == "FG%")
        self.assertAlmostEqual(fg["After"], expected)

    def test_recommendations_rank_strict_matches_before_fillers(self):
        m = sample_model()
        proposals = recommend_trades(m, 1)
        self.assertLessEqual(len(proposals), 6)
        seen_filler = False
        for p in proposals:
            if not p["good"]:
                seen_filler = True
            else:
                self.assertFalse(seen_filler)
                self.assertTrue(p["fair"])
                self.assertGreaterEqual(min(p["a"]["gain"], p["b"]["gain"]), .5)
                self.assertGreaterEqual(min(p["a"]["power_gain"], p["b"]["power_gain"]), -1)
        self.assertEqual(len({(p["send"], p["receive"]) for p in proposals}), len(proposals))

    def test_unbalanced_value_is_rejected(self):
        m = sample_model()
        m["players"][10]["value"] = 10
        self.assertFalse(evaluate_trade(m, 1, 2, 10, 20)["good"])
        with self.assertRaises(ValueError):
            evaluate_trade(m, 1, 1, 10, 11)


if __name__ == "__main__":
    unittest.main()
