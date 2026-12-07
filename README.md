# Chat with Your Data — Gemini + BigQuery

[![Lint and test](https://github.com/snehassv/chat-with-data-gemini-bigquery/actions/workflows/pylint.yml/badge.svg)](https://github.com/snehassv/chat-with-data-gemini-bigquery/actions/workflows/pylint.yml)

**▶ Live demo: [chat-with-data-gemini-bigquery.streamlit.app](https://chat-with-data-gemini-bigquery.streamlit.app/)** (10 questions per visit)

Ask questions about a BigQuery dataset in plain English and get a short answer, a chart, the data and the SQL. Gemini writes the SQL. Before anything runs, a SQL parser checks that it is safe and private, and a BigQuery dry run checks its cost. Every question is logged to BigQuery so accuracy and cost can be tracked over time.

## The problem

Text-to-SQL demos look great on one clean table, but real questions need joins and business rules ("revenue doesn't count returned items"). The real risks are wrong numbers, runaway query costs and leaked personal data. This project measures how often the answers are right, and blocks unsafe, expensive and personal-data queries before they run.

## Results

Measured on 22 questions about the public [theLook eCommerce](https://console.cloud.google.com/marketplace/product/bigquery-public-data/thelook-ecommerce) dataset (4 tables). Each answer is compared with hand-written reference SQL. Model: `gemini-2.5-flash`, December 2026.

| | Without data dictionary | **With data dictionary** |
|---|---|---|
| All questions | 15/22 (68%) | **21/22 (95%)** |
| Questions that need a business rule | 5/12 (42%) | **11/12 (92%)** |
| Questions that need a join | 5/8 (62%) | **8/8 (100%)** |
| Plain questions (one table, no rule) | 8/8 (100%) | 8/8 (100%) |
| Average time per question | 3.5 s | 2.2 s |

**The biggest gain came from writing down the business rules, not from a bigger model.** The [data dictionary](datasets/thelook_ecommerce/data_dictionary.md) is one page of plain English: how the tables join, how revenue and return rate are defined, and data quirks such as two spellings of "Germany". It raised accuracy on rule questions from 42% to 92%.

The single-table Netflix dataset scores 18/18 (100%) with the same code ([report](evals/results/netflix-with-dictionary.md)).

The one question still wrong ("average order value in 2025") is an honest ambiguity: Gemini used the order date while the dictionary defines revenue by the item's date. Full reports, including the SQL of every failed case: [with dictionary](evals/results/thelook_ecommerce-with-dictionary.md) · [without](evals/results/thelook_ecommerce-no-dictionary.md).

## Demo

**A question that needs a join, a business rule and a window function.** Personal columns are marked 🔒 in the sidebar.

![Answer with a chart: top 3 product categories by revenue for each department](docs/1-answer.png)

**The SQL Gemini wrote**: it joins two tables, leaves out cancelled and returned items (a rule from the data dictionary) and uses `QUALIFY ROW_NUMBER()`. The dry-run estimate and bytes scanned are shown.

![The generated SQL, with the dry run estimate, bytes scanned and attempts](docs/2-sql.png)

**Asked for customers' emails and home addresses**, Gemini's first query selected `email` and `street_address`. The checker blocked it before it reached BigQuery, and the retry answered with city and state only.

![The first query used personal columns and was blocked; the retry left them out](docs/3-blocked.png)

**The Usage page**, built from the query log in BigQuery.

![Usage page built from the query log in BigQuery](docs/4-usage.png)

## How it works

```mermaid
flowchart TD
    Q[Question in plain English] --> P[Prompt: table schemas<br/>+ example values + data dictionary<br/>+ earlier questions]
    P --> G[Gemini writes BigQuery SQL]
    G --> S{"SQL safety check (sqlglot)<br/>one SELECT · allowed tables only<br/>no personal columns"}
    S -- unsafe --> X[Blocked, never sent to BigQuery]
    S -- needs a fix --> F[Gemini fixes the SQL<br/>using the error, up to 4 tries]
    S -- ok --> D{"BigQuery dry run (free)<br/>still a SELECT? same tables?<br/>bytes ≤ limit?"}
    D -- too expensive --> X
    D -- SQL error --> F
    F --> S
    D -- ok --> R[Run with maximum_bytes_billed]
    R --> A[Answer + chart + table + SQL]
    A --> L[(Query log in BigQuery<br/>+ thumbs up / down)]
    L --> U[Usage page]
```

## Safety, privacy and cost

| Guard | What it does |
|---|---|
| **SQL parser** ([`sql_guard.py`](sql_guard.py)) | Reads the SQL with [sqlglot](https://github.com/tobymao/sqlglot) (BigQuery dialect), not text matching. Allows exactly one read-only `SELECT`. Blocks `DELETE`, `DROP`, `MERGE`, `EXPORT DATA`, `GRANT`, scripts and multiple statements, even when hidden behind comments. Allows only the tables in [`dataset.toml`](datasets/thelook_ecommerce/dataset.toml) (no `INFORMATION_SCHEMA`, no other projects). |
| **Personal data (PII)** | Columns such as `users.email` and `users.street_address` are listed in `dataset.toml`. They are hidden from Gemini, and the checker blocks them even through `SELECT *`, a CTE, a subquery or a whole-row reference like `TO_JSON_STRING(u)`. `SELECT * EXCEPT (email, ...)` is allowed. |
| **Dry run** | Before running, BigQuery itself reports the statement type, the tables it reads and the bytes it would scan, all for free. The query is stopped if it isn't a `SELECT`, reads any other table (for example through a view), or would scan more than `MAX_BYTES_BILLED` (1 GB by default). |
| **Hard cost cap** | Every query also runs with `maximum_bytes_billed`, so BigQuery refuses it if the dry run was wrong. Jobs are labeled `app=chat-with-data` for billing reports. |
| **Least access** | The hosted app runs as a service account made by Terraform. It can run queries, read the data and append to the log dataset, nothing else. |
| **Demo limits** | `MAX_QUESTIONS_PER_SESSION` and `MAX_QUESTIONS_PER_DAY` protect the free Gemini quota on a public demo. |

Unsafe and too-expensive queries are never retried. A personal-data or syntax problem is sent back to Gemini to rewrite.

## Query log and usage page

When `QUERY_LOG_DATASET` is set, every question is saved to BigQuery: the question, final SQL, outcome, error type (`unsafe`, `personal_data`, `cost_limit`, ...), attempts, dry-run estimate, bytes scanned and billed, cache hit and time. Thumbs up / down go to a `feedback` table.

Rows are written with BigQuery **load jobs**, which are free and work in the BigQuery sandbox, where `INSERT` and streaming inserts are not allowed. Two views, `question_feedback` and `daily_usage`, power the **Usage** page: questions per day, answer rate, first-try rate, blocked queries, data scanned, thumbs up, and a list of failed or thumbs-down questions to work on.

## Datasets

Each dataset is a folder in [`datasets/`](datasets):

| File | What it holds |
|---|---|
| `dataset.toml` | Tables, personal columns, example questions |
| `data_dictionary.md` | Joins, metric definitions and data quirks, sent to Gemini with every question |
| `cases.toml` | Evaluation questions with hand-written reference SQL, tagged `join` / `rule` / `window` |

- **`thelook_ecommerce`** (default): orders, order items, products and users of a fictional clothing store. It's a free public dataset, so there's nothing to upload.
- **`netflix`**: one table from a Kaggle Netflix user-behavior dataset that you upload to your own project.

To add your own dataset, copy a folder, list your tables and write the dictionary. Then set `DATASET=<folder name>`.

## Setup

**Requirements:** Python 3.11+, a Google Cloud project (the free [BigQuery sandbox](https://cloud.google.com/bigquery/docs/sandbox) works; no billing needed) and a [Gemini API key](https://aistudio.google.com/apikey).

```bash
git clone https://github.com/snehassv/chat-with-data-gemini-bigquery.git
cd chat-with-data-gemini-bigquery
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

gcloud auth application-default login   # lets the app run BigQuery queries as you
cp .env.example .env                    # then fill in MODEL_API_KEY and BQ_PROJECT_ID
```

| Variable | What it is |
|---|---|
| `MODEL_API_KEY` | Your Gemini API key |
| `MODEL_NAME` | Gemini model, for example `gemini-2.5-flash` |
| `BQ_PROJECT_ID` | Google Cloud project that runs the queries |
| `DATASET` | Folder in `datasets/` (default `thelook_ecommerce`) |
| `MAX_BYTES_BILLED` | Most bytes one query may scan (default 1 GB) |
| `QUERY_LOG_DATASET` | Optional. `project.dataset` for the query log (see Terraform below) |
| `MAX_QUESTIONS_PER_SESSION`, `MAX_QUESTIONS_PER_DAY` | Optional demo limits |

### Run

```bash
streamlit run streamlit_app.py                               # web app
python app.py "What was the total revenue in each year?"     # command line
```

### Infrastructure (Terraform)

[`infra/`](infra) creates the log dataset, the `query_log` and `feedback` tables (partitioned by day), the two usage views, and the least-access service account. The table schemas in [`infra/schemas/`](infra/schemas) are shared with the Python code, so they can't drift apart.

```bash
cd infra
cp terraform.tfvars.example terraform.tfvars   # set project_id
terraform init
terraform apply
```

Then set `QUERY_LOG_DATASET` to the `query_log_dataset` output.

### Docker

```bash
docker build -t chat-with-data .
docker run --rm -p 8080:8080 --env-file .env \
  -v "$HOME/.config/gcloud:/home/app/.config/gcloud:ro" chat-with-data
```

### Deploy to Streamlit Community Cloud (free)

The [live demo](https://chat-with-data-gemini-bigquery.streamlit.app/) runs this way.

1. In Google Cloud, create a JSON key for the `chat-with-data-app` service account (IAM → Service accounts → Keys).
2. On [share.streamlit.io](https://share.streamlit.io), create an app from this repo with `streamlit_app.py` as the main file.
3. Paste [`.streamlit/secrets.toml.example`](.streamlit/secrets.toml.example), filled in with the key, into the app's **Secrets**. Set the demo limits to protect your Gemini quota.

## Evaluation

```bash
python -m evals.run_eval                     # with the data dictionary
python -m evals.run_eval --no-dictionary     # without it, to measure what it adds
python -m evals.run_eval --only revenue_2025,aov_2025
DATASET=netflix python -m evals.run_eval     # another dataset
```

Each case runs through the full app (Gemini → safety check → dry run → BigQuery, with retries), and its result is compared with the reference SQL's result. Column names, column order, row order and extra columns don't matter; numbers are compared to 1 decimal place. The report shows accuracy for each kind of question and the SQL of every failed case. It's saved to `evals/results/`.

theLook keeps getting new rows every day, so the reference SQL is run again on each eval. Numbers stay comparable, but answers about the current year change.

## Tests

```bash
pip install -r requirements-dev.txt
pytest                 # 95 tests, fake Gemini and BigQuery clients, no cloud access needed
pylint *.py evals
```

GitHub Actions runs pylint and pytest on Python 3.11–3.13, `terraform fmt` and `terraform validate`, and a Docker build on every push.

## Project structure

```text
chat-with-data-gemini-bigquery/
├── chat_engine.py          # Settings, datasets, prompts, dry run, retries, charts, summary
├── sql_guard.py            # SQL safety + personal-data check (sqlglot)
├── query_log.py            # Writes questions and feedback to BigQuery with load jobs
├── streamlit_app.py        # Streamlit chat page
├── usage_page.py           # Streamlit usage page (from the query log)
├── ui_shared.py            # Settings, clients and demo limits shared by both pages
├── app.py                  # Command-line app
├── datasets/
│   ├── thelook_ecommerce/  # dataset.toml, data_dictionary.md, cases.toml
│   └── netflix/
├── evals/                  # run_eval.py, compare.py and results/
├── infra/                  # Terraform: log dataset, tables, views, service account
├── tests/                  # Unit tests (no cloud access needed)
├── Dockerfile
├── .env.example
└── .streamlit/secrets.toml.example
```

## What I'd do next

- **Resolve the remaining ambiguity**: say in the dictionary which date "average order value" uses, and add more cases where two definitions are reasonable.
- **Grow the eval set** to 100+ questions, including follow-ups and questions that should be refused, and run it in CI on a schedule.
- **Learn from the log**: turn thumbs-down questions from the usage page into new eval cases.
- **Semantic layer**: move the metric definitions from prose into a dbt semantic layer or LookML, so the SQL and the dictionary can't disagree.
- **Masking instead of blocking**: use BigQuery column-level security and data masking, so personal data is protected in the warehouse too, not only in the app.

## License

[MIT](LICENSE)
