import unittest
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace as NS
from unittest.mock import patch
from injury_impact import assess, split_minutes
from streamlit.testing.v1 import AppTest


class InjuryImpactTests(unittest.TestCase):
    def test_minutes_split(self):
        now = datetime.now(timezone.utc)
        games = [dict(event_id=str(i), date=(now-timedelta(days=10-i)).isoformat(), team="18",
                      MIN=20 if i < 3 else 25, PTS=10, REB=3, AST=5, FGA=9) for i in range(6)]
        self.assertIsNone(split_minutes(games[:5], [games[:3]], "18", now))
        self.assertIsNone(split_minutes(games, [games[:3]], "14", now))
        result = split_minutes(games, [games[:3]], "18", now)
        self.assertEqual(result["change"], 25)
        player = NS(playerId=1, proTeam="NYK")
        reports = {"2":dict(player_id=2,name="Test",position="C",team_id="18",status="DAY_TO_DAY")}
        self.assertEqual(assess(player,reports,{},now)[0], "No OUT")
        reports["2"]["status"] = "OUT"
        self.assertEqual(assess(player,reports,{1:games,2:games[:3]},now)[0], "+25.0%")

        reports["3"] = dict(player_id=3, name="Other", position="G", team_id="18", status="OUT")
        label, detail, data = assess(player, reports, {1:games, 2:games[:3], 3:games[:1]}, now)
        self.assertEqual(label, "+25.0%*")
        self.assertIn("Test only", detail)
        self.assertEqual(data["compared_ids"], [2])
        self.assertEqual(assess(player, reports, {1:games, 2:games[:1]}, now)[0], "Limited data")

    def test_table(self):
        app = AppTest.from_string("""
from types import SimpleNamespace as NS
from win_plan import render_player_comparison, CATEGORIES, COUNTS
p = NS(playerId=1, name="Player One", schedule={"54": {"team": "HOU"}})
team = NS(team_id=1, roster=[p])
stats = dict.fromkeys(CATEGORIES, 1.)
context = dict(today={1:dict.fromkeys(COUNTS,1.)}, per_game={}, weekly_gains={},
               current=stats, opponent_current=stats, totals=dict(stats,PTS=500.717),
               opponent=stats, suggested=dict(stats,PTS=467.72),
               statuses={c:dict(close=False,label="Chase") for c in CATEGORIES})
render_player_comparison(team, [], context, 9, 54, [], 2027, 1)
""")
        with (patch("win_plan.impacts", return_value={1:("+25.0%","Test & more")}),
              patch("win_plan.matchup_impacts", return_value={1:("-3.4%", "Opponent & position")})):
            app.run(timeout=20)
        self.assertFalse(app.exception)
        self.assertFalse(app.expander)
        self.assertEqual(len(app.columns), 3)
        self.assertEqual(len(app.columns[2].get("html")), 2)
        html = next(m.value for m in app.markdown if "Matchup Impact" in m.value)
        self.assertLess(html.index("Injury Impact</th>"), html.index("Matchup Impact</th>"))
        self.assertIn("+25.0%", html)
        self.assertLess(html.index(" TO</th>"), html.index("Matchup Impact</th>"))
        self.assertIn("-3.4%", html)
        injury_panel = app.columns[2].get("html")[1].proto.body
        self.assertIn("Injury Impact", injury_panel)
        self.assertIn("Opponent &amp; position", html)
        self.assertNotIn(">Opp</th>", html)
        self.assertNotIn(">HOU</td>", html)
        self.assertIn("Player One vs HOU", app.columns[2].get("html")[0].proto.body)
        self.assertIn("500.7", html)
        self.assertNotIn("467.72", html)
        self.assertIn("+25.0%", injury_panel)
        self.assertIn("Test &amp; more", injury_panel)

    def test_injury_card_roles_minutes_and_absences(self):
        from injury_impact import injury_summary
        from win_plan import injury_card
        p = NS(playerId=1, proTeam="NYK", position="C", eligibleSlots=["C", "PF", "UTIL", "BE"])
        reports = {str(i): dict(player_id=i, name=f"Player {i}", position="G", team_id="18",
                                status="OUT" if i < 4 else "QUESTIONABLE") for i in range(1,5)}
        summary = injury_summary(p, reports, {"C":[2], "PF":[2]},
                                 {"rotation":{"base":25.3}, "estimated_minutes":28.9})
        title, content = injury_card(p, summary)
        self.assertIn("PF/C", title)
        self.assertNotIn("UTIL", title)
        self.assertIn("(+3.6)", content)
        self.assertIn("Player 2 <b>(PF/C)", content)
        self.assertIn("Player 3 <b>(G)", content)
        self.assertNotIn("Player 4", content)
        self.assertNotIn("Player 1", content)
