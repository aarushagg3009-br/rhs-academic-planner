# RHS Academic Planner

A prerequisite-validated four-year course planning tool for Ridge High School students. The backend is a FastAPI application with a rules-based eligibility engine; the frontend is a vanilla-JS single-page app.

## Requirements

- Python 3.9+
- pip

## Local installation

```bash
# 1. Create and activate a virtual environment
python3 -m venv .venv
source .venv/bin/activate        # macOS / Linux
# .venv\Scripts\activate         # Windows

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure environment variables
cp .env.example .env
# Edit .env and set ANTHROPIC_API_KEY and APP_API_KEY
```

## Starting the application

```bash
# From the project root (with .venv active):
uvicorn recommender_api:app --reload --port 8000
```

The app is served at **http://localhost:8000**.

- `/` — main planner UI
- `/health` — liveness check; reports number of courses loaded (should be 227)
- `/courses` — full course catalog (supports `?department=` and `?level=` filters)
- `/docs` — interactive OpenAPI documentation

## Catalog overlay

The 227-course merged catalog is built at startup by `catalog_loader.py`, which reads:

- `RHS_POS_2026-2027_rules.json` — base rules (134 courses)
- `catalog_patch/RHS_catalog_classification_2026-2027.json` — tiered overlay (+93 courses)

No external files or sibling directories are required; both files are included in this archive.

Override the overlay path with the `RHS_OVERLAY_PATH` environment variable if needed.

## Running the test suite

```bash
# Install dev dependencies (includes pytest, pytest-asyncio, httpx)
pip install -r requirements-dev.txt

# Run all 525 tests
pytest tests/ -q

# Run specific suites
pytest tests/test_independent_catalog_release.py -v   # 12 catalog-release tests
pytest tests/test_catalog_integration.py -v           # 75 integration tests
pytest tests/test_qa_fixtures.py -v                   # 7 QA fixture tests

# Run the catalog overlay validator (independent of the live app)
python catalog_patch/validate_catalog_overlay.py .
```

Expected results: **535 passed**, catalog validator **933 PASS**.

## QA transcript fixtures

Synthetic test fixtures are in `qa/fixtures/`. Run the QA regression suite:

```bash
python qa/qa_regression.py
```

## Project structure

```
recommender_api.py      FastAPI application entry point
recommender.py          Multi-year plan builder and graduation checker
evaluator.py            Prerequisite evaluation engine
transcript_analysis.py  GPA and credit accounting
catalog_loader.py       Catalog overlay merge (base rules + tiered overlay)
wams_catalog.py         WAMS Grade-8 course catalog and normalization
frontend/               Vanilla-JS single-page app + PWA assets
tests/                  Pytest suite (535 tests)
qa/                     QA regression scripts and synthetic fixtures
catalog_patch/          Tiered catalog overlay JSON + validator
RHS_POS_2026-2027_rules.json   Base rules (134 courses)
recommender_config.json        Scoring config (career tracks, tier multipliers)
wams_grade8_catalog.json       WAMS Grade-8 placement catalog
```

## Deployment

See `render.yaml` for Render.com configuration. Set `ANTHROPIC_API_KEY`, `APP_API_KEY`, and `DATABASE_URL` as environment variables in the Render dashboard.
