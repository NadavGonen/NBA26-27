import unittest
from streamlit.testing.v1 import AppTest


class MatchupCardTests(unittest.TestCase):
    def test_navigation_and_selection(self):
        app = AppTest.from_string("""
import streamlit as st
from types import SimpleNamespace as NS
from matchup_cards import week_picker, matchup_cards
st.session_state.user_team_id = 3
week = week_picker(2)
teams = [NS(team_name=f"Team {i}") for i in range(8)]
games = {(i, i+1): NS(home_team=teams[i], away_team=teams[i+1], home_wins=4, away_wins=3)
         for i in range(0, 8, 2)}
st.session_state.pair = matchup_cards(games, week, 2, {(2, 2, 3): {"score": (6, 3)}})
""").run(timeout=15)
        self.assertFalse(app.exception)
        self.assertEqual(len(app.button), 4)
        self.assertEqual(app.selectbox[0].options, ["Week 2", "Week 1"])
        self.assertEqual(app.session_state.pair, (2, 3))
        self.assertIn("*Projected*  \n(**6** – **3**)", app.button(key="game_card_2_2_3").label)
        app.button(key="game_card_2_6_7").click().run()
        self.assertEqual(app.session_state.pair, (6, 7))
        app.selectbox[0].select(1).run()
        self.assertEqual(app.selectbox[0].value, 1)
        self.assertIn("Final", app.button(key="game_card_1_2_3").label)
        app.selectbox[0].select(2).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state.pair, (6, 7))
