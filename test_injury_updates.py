import unittest
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace as NS
from injury_updates import parse_reports, reported_out_today


class InjuryTests(unittest.TestCase):
    def test_id_from_source_link_and_uncertain_dtd(self):
        now = datetime.now(timezone.utc)
        data = {"injuries": [{"injuries": [{"athlete": {"displayName": "Player", "links": [
            {"href": "https://www.espn.com/nba/player/_/id/123/player"}]}, "status": "Day-To-Day",
            "date": now.isoformat(), "shortComment": "Out for yesterday's game",
            "details": {"fantasyStatus": {"abbreviation": "GTD"}}}]}]}
        payload = parse_reports(data, now)
        self.assertIn("123", payload["reports"])
        self.assertIn("Uncertain", payload["reports"]["123"]["assessment"])
        self.assertFalse(reported_out_today(payload, NS(current_week=27), 123, 27))

    def test_fresh_out_only_affects_current_day(self):
        now = datetime.now(timezone.utc)
        data = {"injuries": [{"injuries": [{"athlete": {"id": "123"}, "status": "Out", "date": now.isoformat()}]}]}
        payload = parse_reports(data, now)
        league = NS(current_week=27)
        self.assertTrue(reported_out_today(payload, league, 123, 27))
        self.assertFalse(reported_out_today(payload, league, 123, 28))
        payload["checked_at"] = (now - timedelta(hours=7)).isoformat()
        self.assertFalse(reported_out_today(payload, league, 123, 27))


if __name__ == "__main__":
    unittest.main()
