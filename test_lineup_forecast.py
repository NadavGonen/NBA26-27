import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from lineup_forecast import fill_slots, budgets


class TestForecast(unittest.TestCase):
    def test_shared_value_with_individual_usage(self):
        data = {"settings": {"acquisitionSettings": {
            "matchupAcquisitionLimit": 1, "matchupLimitPerScoringPeriod": True}},
            "teams": [{"id": tid, "transactionCounter": {"matchupAcquisitionTotals":
                       {str(w): tid for w in range(6, 10)}}} for tid in (3, 7)]}
        league = NS(league_id=258148190, year=2027, matchup_ids={w: range(7) for w in range(6, 10)},
                    espn_request=NS(league_get=lambda **kwargs: data))
        result = budgets(league, 10, list(range(7)))
        self.assertEqual(result[3]["profile"], result[7]["profile"])
        self.assertEqual(result[3]["profile"]["adds"], 144)
        self.assertEqual(result[3]["profile"]["totals"][0], 1322)
        self.assertEqual([result[i]["expected"] for i in (3, 7)], [3, 7])

    def test_locked_starters_and_legal_bench(self):
        now = datetime.now()
        slots = ["G","G","C","F","F","UT","BE","BE","IR","BE"]
        entries = [NS(playerId=i,slot_position=s) for i,s in enumerate(slots)]
        players = {i:NS(playerId=i, schedule={1:{"date":now+timedelta(days=-1 if i in (0,9) else 1)}},
                        eligibleSlots=["G"] if i==6 else ["F"]) for i in range(10)}
        players[3].schedule = {}
        picks, empty = fill_slots(entries,players,1,now,lambda p:p.playerId==0,lambda p:p.playerId)
        self.assertEqual((picks,empty),({7:"F"},0))

    def test_used_limit(self):
        data = {"settings":{"acquisitionSettings":{"matchupAcquisitionLimit":1,
                "matchupLimitPerScoringPeriod":True}}, "teams":[{"id":3,"transactionCounter":{
                "matchupAcquisitionTotals":{str(w):7 for w in range(6,11)}}}]}
        league = NS(league_id=258148190,year=2027,matchup_ids={w:range(7) for w in range(6,10)},
                    espn_request=NS(league_get=lambda **kwargs:data))
        self.assertEqual(budgets(league,10,list(range(7)))[3]["expected"],0)
