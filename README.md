# Chat with Your Data — Gemini + BigQuery

[![Lint and test](https://github.com/snehassv/chat-with-data-gemini-bigquery/actions/workflows/pylint.yml/badge.svg)](https://github.com/snehassv/chat-with-data-gemini-bigquery/actions/workflows/pylint.yml)

An AI analytics assistant: chat with a BigQuery table in plain English. Ask a question (and follow-ups like *"now only for India"*) and get a short answer, a chart, the data and the SQL that produced it.

## Demo

**Ask a question in plain English**: the answer comes with a chart and the data.

![Answer with a stacked bar chart of the top 3 genres per country](docs/1-answer.png)

**Ask a follow-up**: "now only for India" uses the earlier question as context.

![Follow-up question answered for India only](docs/2-follow-up.png)

**See the SQL Gemini wrote**: here a `ROW_NUMBER()` window function for "top 3 per country", plus rows, bytes scanned, time and attempts.

![Generated BigQuery SQL with a window function](docs/3-sql.png)

## How it works

```text
Question (plain English)
      │
      ▼
Read table schema from BigQuery
(+ column descriptions, example values and the data dictionary)
      │
      ▼
Gemini writes BigQuery SQL (using earlier questions for follow-ups)
      │
      ▼
Safety check ── blocked if not a single read-only SELECT
      │
      ▼
Run on BigQuery (with a cost cap) ──── error? ──► Gemini fixes the SQL using the error
      │                                              (up to 4 attempts)
      ▼
Answer in plain English + chart + results table + SQL
```

## Features

- **Chat with follow-up questions**: earlier questions and their SQL are sent along, so "now only for India" or "show it as a percentage" just work
- **Automatic charts**: a bar or line chart is drawn when the result has a category (or date) and a number
- **Data dictionary** (`data_dictionary.md`): column meanings and business rules sent with every question, for example *"`avg_watch_time_minutes` is already an average — don't SUM it"*
- **Schema-aware SQL**: Gemini sees the real columns, their BigQuery descriptions, and example values of text columns, so it uses exact spellings like `'India'`
- **Accuracy evaluation**: a set of questions with hand-written reference SQL measures how often the app gets the right answer (see [Evaluation](#evaluation))
- **Run stats and export**: rows, bytes scanned, time and attempts for every answer, plus a CSV download
- **Streamlit web app** and a **command-line app** that share the same logic (`chat_engine.py`)
- **Self-correcting retries**: when BigQuery rejects a query, the error is sent back to Gemini to fix it (up to 4 attempts); errors that a rewrite cannot fix, like permission or billing errors, stop right away
- **Read-only safety check**: only one `SELECT` / `WITH` query on the expected table is allowed. Keywords like `DELETE`, `DROP` or `CREATE` are blocked as whole words, so columns such as `last_updated` still work
- **Cost cap**: every query runs with `maximum_bytes_billed` (1 GB by default), so BigQuery refuses a query that would scan too much
- **Unit tests** with fake clients, so they run without any API key or cloud access

## Tech stack

Python · Google BigQuery · Gemini API (`google-genai`) · Streamlit · pandas · pytest · pylint · GitHub Actions

## Dataset

Built and tested with a public Netflix user watching-behavior dataset from Kaggle.
The data is **not** included in this repo. To try the app, upload the dataset (or any table of your own) to BigQuery and point `TABLE_NAME` at it.

## Setup

**Requirements:** Python 3.11+, a Google Cloud project with BigQuery, and a [Gemini API key](https://aistudio.google.com/apikey).

1. **Install**

   ```bash
   git clone https://github.com/snehassv/chat-with-data-gemini-bigquery.git
   cd chat-with-data-gemini-bigquery
   python -m venv .venv
   source .venv/bin/activate        # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```

2. **Sign in to Google Cloud** (lets the app run BigQuery queries as you)

   ```bash
   gcloud auth application-default login
   ```

   Tip: for extra safety, use an account that only has **BigQuery Data Viewer** and **BigQuery Job User** roles.

3. **Add your settings**

   ```bash
   cp .env.example .env
   ```

   Then edit `.env`:

   | Variable | What it is |
   |---|---|
   | `MODEL_API_KEY` | Your Gemini API key |
   | `MODEL_NAME` | Gemini model, for example `gemini-2.5-flash` |
   | `BQ_PROJECT_ID` | Google Cloud project that runs the queries |
   | `TABLE_NAME` | Full table name: `project.dataset.table` |
   | `MAX_BYTES_BILLED` | Optional. Max bytes one query may scan (default `1000000000`) |
   | `DATA_DICTIONARY_PATH` | Optional. Column meanings and rules (default `data_dictionary.md`) |

4. **Describe your columns** in `data_dictionary.md`: what each column means, the grain of the table (one row = one user?) and any rules. Good descriptions are the easiest way to get better answers.

## Run

**Web app**

```bash
streamlit run streamlit_app.py
```

**Command line**

```bash
python app.py "For each country, find the top 3 genres by total watch duration"
```

Example questions (the sidebar has buttons for a few):

- For each country, find the top 3 genres by number of users. → *now only for India*
- What is the churn rate for each subscription type and age group?
- Which countries bring in the most monthly revenue?
- Do users who haven't logged in for 30+ days churn more?

## Evaluation

`evals/cases.toml` holds questions with hand-written reference SQL. The evaluation runs every question through the full app (Gemini → safety check → BigQuery, with retries) and checks that the result has the same data as the reference. Column names, column order, row order and extra columns don't matter; numbers are compared to 1 decimal place.

```bash
python -m evals.run_eval                       # all cases
python -m evals.run_eval --only top_country    # just some
```

It prints a score and saves a report to `evals/results.md`, for example how many questions were correct on the first try and how many were fixed by a retry. Add your own cases to `evals/cases.toml` to test new kinds of questions.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
pylint chat_engine.py app.py streamlit_app.py evals
```

The same checks run on GitHub Actions for every push and pull request.

## Project structure

```text
chat-with-data-gemini-bigquery/
├── chat_engine.py          # Core logic: schema, SQL generation, safety check, retries, charts, summary
├── streamlit_app.py        # Streamlit chat app
├── app.py                  # Command-line app
├── data_dictionary.md      # Column meanings and business rules sent to Gemini
├── docs/                   # Screenshots used in this README
├── evals/
│   ├── cases.toml          # Evaluation questions + reference SQL
│   ├── compare.py          # Compares app results with reference results
│   └── run_eval.py         # Runs the evaluation and writes evals/results.md
├── tests/                  # Unit tests (no cloud access needed)
├── .env.example            # Settings template
├── requirements.txt        # App dependencies
├── requirements-dev.txt    # + pytest and pylint
├── pyproject.toml          # pytest and pylint settings
└── .github/workflows/
    └── pylint.yml          # Lint + test on every push
```

## License

[MIT](LICENSE)
