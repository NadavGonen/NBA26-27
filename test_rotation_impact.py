import unittest
from types import SimpleNamespace as NS
from rotation_impact import rotation_minutes, combine


class RotationTests(unittest.TestCase):
    def setUp(self):
        self.pool = {i: ("C", {"MIN": 20}) for i in range(1, 6)}
        self.events = {"a", "b", "c", "d"}
        self.logs = {1: [dict(team="17", event_id=e, MIN=24) for e in ("a", "b", "x")]}
        self.player = NS(position="C")
        self.reports = {"1": dict(player_id=1, name="Starter", status="OUT")}

    def test_no_double_count_and_dnp(self):
        chart = {"C": [1, 2, 3], "PF": [4, 1, 2], "PG": [5]}
        result = rotation_minutes(chart, self.events, "17", [1], self.logs, self.pool)
        self.assertNotIn(1, result)
        self.assertGreater(result[2]["extra"], result[3]["extra"])
        self.assertEqual(result[5]["extra"], 0)
        self.assertAlmostEqual(sum(r["extra"] for r in result.values()), 12)

    def test_absent_backup_and_cap(self):
        self.pool[3][1]["MIN"] = 46
        result = rotation_minutes({"C": [1,2,3]}, self.events, "17", [1,2], self.logs, self.pool)
        self.assertEqual(set(result), {3})
        self.assertEqual(result[3]["extra"], 2)
        self.assertFalse(rotation_minutes({"C": [1,2]}, self.events, "14", [1], self.logs, self.pool))

    def test_blend_and_fallback(self):
        rotation = dict(base=20, extra=4, vacant={1: 10})
        missing = ("Limited data", "", None)
        label, detail, data = combine(missing, rotation, self.player, self.reports)
        self.assertEqual(label, "+20.0%")
        self.assertEqual(data["confidence"], "Low")
        self.assertEqual(combine(missing, None, self.player, self.reports), missing)
        split = dict(with_games=5, without_games=5, out_ids=[1], compared_ids=[1],
                     with_team={"MIN":20}, without_team={"MIN":18}, change=-10)
        label, _, data = combine(("-10%","",split), rotation, self.player, self.reports)
        self.assertEqual(data["estimated_minutes"], 21)
        self.assertEqual(label, "+5.0%")
        split["out_ids"] = [1, 2]
        self.assertLess(combine(("", "", split), rotation, self.player, self.reports)[2]["history_weight"], .5)
        self.assertEqual(combine(("Out","",None), rotation, self.player, self.reports)[0], "Out")
