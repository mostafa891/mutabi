# Contributing to Mutabi (`nexuscrm`)

Thank you for your interest in contributing to **Mutabi**. All contributions are licensed under the **[MIT License](LICENSE)**.

---

## 1. Local Development Setup

Requirements: **Python 3.12+**, [`uv`](https://docs.astral.sh/uv/), and **Docker** (`pgvector/pgvector:pg16` + `redis:7-alpine`).

```bash
git clone https://github.com/mostafa891/mutabi.git
cd mutabi

# Start PostgreSQL (pgvector) and Redis
docker compose up -d db redis

# Install dependencies and dev tools
uv sync --dev

# Configure environment and run database migrations
cp .env.example .env
uv run alembic upgrade head
```

---

## 2. Engineering & Architectural Standards

Before submitting a pull request, ensure your changes preserve all invariants described in [`ARCHITECTURE.md`](ARCHITECTURE.md) and [`docs/ALGORITHMS.md`](docs/ALGORITHMS.md):

- **No raw ORM `select()` in routers:** Keep HTTP/HTMX handlers thin; place queries in `repository.py` or `service.py`.
- **Zero lazy loads:** Always use explicit `joinedload()` / `selectinload()` on async SQLAlchemy queries.
- **Soft deletes everywhere:** Filter `is_deleted.is_(False)` on standard queries unless explicitly querying trash/restore/purge views.
- **Concurrency & audit:** Preserve `with_for_update()` / `version_id` guards and `audit_service.log_event(...)` on mutations.
- **HTMX & bilingual UI parity:** Keep HTML in `src/nexuscrm/templates/` (`0 HTML in Python`), JS in `src/nexuscrm/static/js/` (`0 inline <script>`), logical RTL/LTR Tailwind classes (`ms-*`, `me-*`, `ps-*`, `pe-*`), and i18n keys via `{{ _(...) }}`.

---

## 3. Verification Gates

Install `pre-commit` hooks once:

```bash
uv run pre-commit install
```

Run checks locally before opening a PR:

```bash
# Static lint, import order, and McCabe complexity (max 15)
uv run ruff check src/ tests/
uv run ruff format --check src/ tests/

# Full pytest suite (uses isolated *_test database automatically)
uv run pytest

# Playwright E2E browser suite (run separately)
uv run pytest tests/e2e -o addopts=""
```

Ensure you have run tests against an isolated `*_test` database (automatic when running via `tests/conftest.py`) and never commit `.env` files, credentials, or local build artifacts.
