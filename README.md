# NBA27 | ESPN Fantasy Basketball Dashboard

## Overview

NBA27 helps fantasy basketball managers compare the current weekly score with the projected finish. It tracks nine categories and shows where a lineup change could swing a matchup.

## Features

- Compare standings, rosters, injury reports and potential trades.
- Project points, rebounds, assists, steals, blocks, three-pointers, turnovers, field goal percentage and free throw percentage.
- Fill open positions with eligible bench players while preserving scheduled starters. Suggestions leave ESPN lineups unchanged.
- Compare archived forecasts with completed games.

## Tech Stack

Python, Streamlit, pandas, NumPy, Plotly, espn-api, scikit-learn and joblib.

## Architecture

1. `App.py` loads ESPN league data and renders the dashboard.
2. `lineup_forecast.py` fills vacancies and estimates future acquisitions from each manager’s recent activity, remaining allowance and open slots.
3. `projections.py` combines current totals with expected player production and acquisitions. It calculates shooting percentages from total makes and attempts.
4. `matchup_history.py` and `forecast_review.py` archive matchup and player forecasts locally under `.forecast_history/`.

## Dataset

ESPN supplies schedules, rosters, box scores and acquisition limits. The bundled acquisition sample covers 144 roster additions across eight teams in weeks 6–9 of the 2026–27 season. It measures first-day production and excludes the opportunity cost of dropped players. The sample is fixed and specific to the configured league.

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

## Results

The dashboard uses the same average first-day contribution per acquisition for every team. Each acquisition carries equal weight in the sample.

| Points | Rebounds | Assists | Steals | Blocks | Threes | Turnovers |
|---:|---:|---:|---:|---:|---:|---:|
| 9.18 | 3.83 | 2.03 | 0.78 | 0.41 | 1.10 | 1.12 |

These figures describe the historical sample. Forecast accuracy is evaluated separately against actual results.

## Contributors

[Nadav Gonen](https://github.com/NadavGonen) and [repository contributors](https://github.com/NadavGonen/NBA26-27/graphs/contributors).
