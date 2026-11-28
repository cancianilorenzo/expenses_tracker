# Expenses Tracker

A backend service built with **FastAPI** and **SQLAlchemy** for ingesting, deduplicating, categorizing, reviewing, and reporting personal financial transactions across multiple sources.

## Architecture Overview

The application is structured around a canonical ingestion pipeline, a two-pass classification engine, a manual review workflow, and monthly aggregation queries.

### 1. Ingestion & Normalization (`app/adapters.py`, `POST /transactions/ingest`)

- Source-specific adapters normalize raw payloads (such as Apple Wallet and PayPal) into a `CanonicalTransaction` model with UTC timestamps, normalized uppercase currency codes, and quantized `Decimal` amounts.
- Merchant names are normalized for consistent matching and fingerprinting.

### 2. Deduplication (`app/main.py`)

- Incoming transactions are checked against existing records using `(source, external_id)` when an external identifier is present, and otherwise via a deterministic SHA-256 `fingerprint` computed from source, normalized merchant, quantized amount, currency, and UTC date.
- Duplicates are skipped and counted in `duplicate_count` without creating redundant rows.

### 3. Two-Pass Classification (`app/rules.py`, `app/classifier.py`, `POST /transactions/categorize`)

- **Pass 1 - Deterministic Rules (`app/rules.py`):** Evaluates regular expressions against merchant and description fields for known recurring patterns (such as groceries, transit, subscriptions, utilities, healthcare, and salary), assigning a `category`, `budget_bucket`, and `confidence = 1.0` with zero external calls.
- **Pass 2 - External LLM Fallback (`app/classifier.py`):** Transactions not matched by rules are sent via `httpx` to an OpenAI-compatible chat completions endpoint (configured for Google AI Studio / Gemini models in `app/config.py`). Responses are strictly validated into a Pydantic schema (`category`, `budget_bucket`, `confidence`, `rationale`).
- **Confidence Threshold Routing:** Classifications with `confidence >= review_confidence_threshold` (default `0.75`) are marked `categorized`; lower-confidence results are routed to `needs_review`.

### 4. Review & Reporting (`GET /transactions`, `PATCH /transactions/{id}/review`, `GET /reports/monthly`)

- `GET /transactions` supports filtering by `status`, `category`, and `source`, with pagination (`limit`, `offset`) ordered by descending timestamp.
- `PATCH /transactions/{id}/review` validates `category` and `budget_bucket` against configured allowlists and promotes reviewed transactions to `categorized` with `confidence = 1.0`.
- `GET /reports/monthly` aggregates `categorized` transactions for a given `YYYY-MM` month and currency across `category`, `budget_bucket`, and `source`, while reporting `pending_review_count`.


## Project Layout

```
app/
  adapters.py     # Source adapters and merchant normalization
  classifier.py   # Two-pass orchestrator (rules + OpenAI-compatible LLM client)
  config.py       # Application settings, thresholds, and allowed categories/buckets
  db.py           # SQLAlchemy engine, session management, and initialization
  main.py         # FastAPI application, deduplication logic, and API endpoints
  models.py       # SQLAlchemy ORM models and Pydantic request/response schemas
  rules.py        # Deterministic regex classification rules
tests/
  test_ingests.py
  test_categorization.py
  test_review_and_reports.py
```

## Configuration

Copy `.env.example` to `.env` and set your environment variables as needed:

| Variable | Description |
|---|---|
| `DATABASE_URL` | Database connection string (e.g., SQLite in development/Docker). |
| `LLM_BASE_URL` | OpenAI-compatible API base URL. |
| `LLM_API_KEY` | API key for the external LLM provider. |
| `LLM_MODEL` | Model identifier used for fallback classification. |
| `REVIEW_CONFIDENCE_THRESHOLD` | Minimum confidence required for automatic `categorized` status (default `0.75`). |

## Running & Testing

Start the service with Docker Compose:

```bash
docker compose up -d --build
```

Run the test suite inside the API container:

```bash
docker compose exec api pytest -v
```

## API Endpoints

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/health` | Service health check. |
| `POST` | `/transactions/ingest` | Ingest and deduplicate transactions for a given `source`. |
| `POST` | `/transactions/categorize` | Run two-pass classification on `new` transactions or specific `transaction_ids`. |
| `GET` | `/transactions` | List transactions with optional `status`, `category`, `source`, `limit`, and `offset` filters. |
| `PATCH` | `/transactions/{transaction_id}/review` | Manually set `category` and `budget_bucket` and mark a transaction as `categorized`. |
| `GET` | `/reports/monthly?month=YYYY-MM&currency=EUR` | Return monthly totals and breakdowns by category, budget bucket, and source. |