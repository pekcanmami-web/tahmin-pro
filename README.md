# Tahmin Pro – Football Match Prediction Agent

A desktop app that predicts the next 7 days of matches in the **Premier League, La Liga, Serie A and Süper Lig** (plus **UEFA Champions League / Europa League**), using a Poisson goals model, bookmaker-implied probabilities for comparison, and an optional LLM that explains each prediction in plain language.

> ⚠️ This is a statistics / portfolio project, **not betting advice**. In my own backtests the model trails the betting market, so use it as extra information, not as a decision tool.

<!-- Add a screenshot: docs/screenshot.png -->
<!-- ![Screenshot](docs/screenshot.png) -->

## Features

- **Poisson model** – per-team attack and defence strength, converted to scoreline and 1X2 probabilities.
- **Goals + shots blend** – shots are used as an xG proxy and mixed 50/50 with goals.
- **Reliability score** – model confidence × data sufficiency (25+ matches per team counts as full). Predictions are ranked by it.
- **Market comparison** – probabilities implied by bookmaker odds, with the model-vs-market edge shown separately.
- **Rest-day effect** – small adjustment based on days since the last domestic match.
- **LLM commentary** – NVIDIA NIM or Groq (any OpenAI-compatible API) writes a short explanation per match.
- **Prediction history** – predictions are saved to SQLite (`tahmin_gecmis.db`) and to dated text files, then compared with real results once matches are played.
- **Web result lookup** – optional Groq web search to fill in recent results; these are stored separately and **never used for model training** (LLM output is unverified).
- **Backtesting** – `backtest.py` replays the model on past dates.
- **Tkinter GUI** – no web server needed.

## Project structure

```
tahmin_pro.py       Main app (data loading, model, GUI, history)
backtest.py         Backtest the model from a given date
sonuc_cevir.py      Convert results copied from websites into CSV
fikstur_teshis.py   Diagnostic tool for the fixtures API
run.bat / run.sh    One-click launchers (Windows / Linux-macOS)
csv/                Historical data (football-data format)
gecmis_tahminler/   Dated prediction logs (created at runtime)
.env.example        Template for your API keys
```

## Requirements

- Python 3.10+
- Tkinter (bundled with Python on Windows/macOS; on Debian/Ubuntu: `sudo apt install python3-tk`)
- Packages in `requirements.txt`

## Installation

```bash
git clone https://github.com/<your-username>/tahmin-pro.git
cd tahmin-pro
```

**Windows:** double-click `run.bat`. On first launch it installs dependencies and creates `.env` from the template.

**Linux / macOS:**
```bash
./run.sh
```

**Manual:**
```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # Windows: copy .env.example .env
python tahmin_pro.py
```

## Configuration

Edit `.env` (never commit it):

| Variable | Required | Description |
|---|---|---|
| `NVIDIA_API_KEY` | one of NVIDIA/Groq | NVIDIA NIM key for LLM commentary |
| `GROQ_API_KEY` | one of NVIDIA/Groq | Groq key for commentary and web result lookup |
| `GROQ_MODEL` | no | Default `openai/gpt-oss-120b` |
| `NVIDIA_MODEL` | no | Pick it in the app via "Fetch models" |
| `FOOTBALL_API_KEY` | no | [goal-api.com](https://goal-api.com) key for fixtures, results and UEFA cups. If empty, `csv/fixtures.csv` is used |
| `SEASON` | no | Current season start year, e.g. `2026` |
| `DATA_DIR` | no | Data folder, default `csv` |

The model itself works **without any key** if `csv/fixtures.csv` is present; keys only enable LLM commentary, live fixtures and web lookups.

## Data

Put these files in `DATA_DIR`:

- `all-euro-data-*.xlsx/.xls` – football-data.co.uk season files (sheets E0, SP1, I1, T1). Source of shots and odds.
- `T1_*.csv` – Süper Lig season files.
- `ing_isp_ita_2024-2027.csv` – England, Spain, Italy 2024-27.
- `*_1993-2024.csv`, `super_lig_1994-2024.csv` – older goals-only archive (used for pre-2014 history).
- `fixtures.csv` – next week's fixtures in football-data format (refresh weekly), or let the API fetch them.

Data files in `csv/` come from [football-data.co.uk](https://www.football-data.co.uk) and are included for convenience; please check their terms before redistributing.

Auto-generated files (`apidom_*.csv`, `web_*.csv`, `api_ornek/`) are git-ignored and are re-created by the app ("Download results" button).

## How it works

1. **Model:** team attack/defence strengths estimated from goals and shots, shrunk toward 1.0 for small samples; Poisson gives the scoreline matrix and 1X2 probabilities.
2. **Reliability:** model confidence × data sufficiency. Cup teams play few league matches, so low reliability is expected for them.
3. **Market:** odds are converted to probabilities (margin removed); the gap to the model is shown as "edge".
4. **History:** *Save predictions* writes to the database and a dated text file; *Update results* adds the score and correct/incorrect flag after matches are played.

## Backtesting

```bash
python backtest.py 2026-08-01
```

Without an argument it runs for 2025-08-01 and 2026-08-01.

## Known limitations

- UEFA matches are only partly integrated; rest days count domestic matches only, and cup teams' domestic strength is not yet used.
- No injuries, suspensions or line-ups. The market includes these; the model does not.
- Stale data files mean stale form and rest information.
- 2020-21 Süper Lig data is excluded as suspect (`EXCLUDED_WINDOWS` in `tahmin_pro.py`).
- Web-searched results come from an LLM and must be verified before use.

## Roadmap

- Injury / line-up signals
- Use domestic league strength for cup teams
- Model calibration and Dixon-Coles correction
- English UI option

## Disclaimer

For educational and portfolio purposes only. No guarantee of accuracy. Not financial or betting advice.

## License

MIT – see [LICENSE](LICENSE).
