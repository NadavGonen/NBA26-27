# NBA27 | ESPN Fantasy Basketball Dashboard

## Overview

NBA27 helps ESPN fantasy basketball managers follow their league, evaluate their roster and plan for weekly head-to-head matchups. The dashboard compares the current score with the projected finish across nine categories so managers can see which categories are still within reach.

## Features

- **League standings and records** — Compare teams and explore standout player performances.
- **Matchup forecasts** — Track points, rebounds, assists, steals, blocks, three-pointers, turnovers, field goal percentage and free throw percentage.
- **Roster and lineup analysis** — Identify strengths and weaknesses, review injuries and find eligible bench players for open positions.
- **Trade analysis** — Evaluate how potential trades could affect each team’s category strengths.
- **Forecast accuracy** — Compare saved predictions with actual results.

## Tech Stack

Python, Streamlit, pandas, NumPy, Plotly, espn-api, scikit-learn and joblib.

## Architecture

`App.py` loads league data and displays the dashboard. Separate Python modules handle roster analysis, injury impact, trade evaluation and records. The projection engine combines current matchup totals with expected player performance over the remaining schedule.

## Dataset

ESPN provides league standings, team rosters, daily lineups, NBA schedules, player statistics and historical box scores. The dashboard also uses injury reports to assess player availability and saves forecasts locally in `.forecast_history/` for comparison with completed games.

## Installation

From the repository root on Windows, run these commands with Python 3.12 installed.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Usage

```powershell
.\.venv\Scripts\python.exe -m streamlit run App.py
```

Select **Load / Refresh Data** to fetch the latest league data. The league ID and season are set in `App.py`. If ESPN requires authentication, set the `ESPN_S2` and `SWID` environment variables before launching the app. Keep these values private.
