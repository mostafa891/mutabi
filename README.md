# Mutabi (`nexuscrm`)

**A self-hosted, bilingual (Arabic RTL & English LTR) B2B CRM, Sales Pipeline, Business-Hours SLA Helpdesk, and Workflow Automation system — built with FastAPI, HTMX 2.0, PostgreSQL 16 (`pgvector`), and Redis.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Mutabi CI](https://github.com/mostafa891/mutabi/actions/workflows/ci.yml/badge.svg)](https://github.com/mostafa891/mutabi/actions/workflows/ci.yml)
[![Website](https://img.shields.io/badge/Website-mutabi.auraflow.software-0F172A)](https://mutabi.auraflow.software)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.142+-009688?logo=fastapi&logoColor=white)](pyproject.toml)
[![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16_+_pgvector-4169E1?logo=postgresql&logoColor=white)](docker-compose.yml)
[![Redis](https://img.shields.io/badge/Redis-7_+_Lua-DC382D?logo=redis&logoColor=white)](docker-compose.yml)

**[Project Overview](https://mutabi.auraflow.software)** · **[Architecture](ARCHITECTURE.md)** · **[Core Algorithms](docs/ALGORITHMS.md)** · **[Contributing](CONTRIBUTING.md)**

<p align="center">
  <img src="docs/images/01_dashboard.png" alt="Mutabi Morning Cockpit Dashboard" width="100%" />
</p>

---

## Real-World Problems Mutabi Solves

Most open-source CRMs either ship as bare JSON CRUD demos or mirror the per-seat pricing and bloated JS bundles of enterprise SaaS suites. Mutabi focuses on the operational failure modes that actually cost B2B service teams money:

1. **Deals go silent while forecasts stay optimistic:** Mutabi monitors inactivity per stage (`7/14/21/14` days) plus overdue `next_action_at` timestamps, flags rotting deals in the Morning Cockpit, and applies exponential win-probability decay (`P_base * exp(-0.05 * overdue_days)`) so weighted forecasts stop lying.
2. **Closed deals get dropped between Sales and Operations:** Moving a deal card to `Won` publishes `EventTypes.DEAL_WON` on `NexusEventBus`, which automatically opens an onboarding ticket assigned to the least-loaded active specialist (`get_least_loaded_agent`) with a business-hours SLA deadline.
3. **Two support reps open the same urgent ticket simultaneously:** Ticket claiming uses PostgreSQL `SELECT ... FOR UPDATE` (`get_by_id_for_update`), locking the row atomically and returning `409 Conflict` naming the winning assignee to the runner-up.
4. **A sales rep resigns while holding active deals and customer phones:** Deactivating a rep requires selecting an active replacement inside the same transaction (`ORDER BY User.id ASC FOR UPDATE` to prevent deadlocks), atomically transferring open deals, open tickets, and contacts while incrementing `token_version` and revoking active Redis sessions.
5. **WhatsApp inquiries stay buried in chat threads:** Built-in AI extraction parses raw chat text into a mandatory Human-in-the-Loop review modal before saving records — using local FastEmbed (`384`-dim embeddings at `$0` API cost) and your own LiteLLM key (`Groq`, `OpenAI`, or air-gapped `Ollama`).

---

## Visual Tour

<table>
  <tr>
    <td width="50%">
      <strong>Contacts Directory &amp; Duplicate Guard</strong><br/>
      <img src="docs/images/02_contacts.png" alt="Contacts & Client Directory" />
    </td>
    <td width="50%">
      <strong>6-Stage Sales Kanban &amp; Probability Decay</strong><br/>
      <img src="docs/images/03_pipeline_kanban.png" alt="Sales Kanban Pipeline" />
    </td>
  </tr>
  <tr>
    <td width="50%">
      <strong>Helpdesk Queue &amp; Business-Hours SLA</strong><br/>
      <img src="docs/images/04_tickets_sla.png" alt="Helpdesk Tickets & SLA Queue" />
    </td>
    <td width="50%">
      <strong>Visual DAG Workflow Automation</strong><br/>
      <img src="docs/images/05_workflows.png" alt="Workflow Automation Engine" />
    </td>
  </tr>
</table>

<p align="center">
  <strong>Multi-Currency Revenue &amp; Operations Analytics</strong><br/>
  <img src="docs/images/06_analytics.png" alt="Revenue & Funnel Analytics" width="90%" />
</p>

---

## Quickstart (Up & Running in 3 Minutes)

### Option A: Docker Compose (Recommended)

```bash
git clone https://github.com/mostafa891/mutabi.git
cd mutabi

cp .env.example .env
docker compose up -d
```

Seed realistic sample data (users, contacts, rotting deals, SLA tickets, and workflows):

```bash
docker compose exec api python scripts/reset_and_seed_database.py
```

Open `http://localhost:8000` and sign in with the seeded admin account:
- **Email:** `admin@nexuscrm.com`
- **Password:** `admin123456`

> [!NOTE]
> `.env.example` provides local-development defaults (`ENVIRONMENT=development`, `UVICORN_WORKERS=1`, and a shared dev `SECRET_KEY`). Before deploying publicly, set `ENVIRONMENT=production`, `UVICORN_WORKERS=2`, and replace `SECRET_KEY` with a real 32-byte key (`openssl rand -hex 32`). On first boot, the app downloads the local FastEmbed multilingual model (~200–400 MB) once into the persistent `fastembed_cache` volume. To enable automatic TLS via Caddy, configure `CRM_DOMAIN` and `ACME_EMAIL` in `.env` and start with `docker compose --profile caddy up -d`.

### Option B: Local Development with `uv`

Requirements: **Python 3.12+**, [`uv`](https://docs.astral.sh/uv/), and **Docker** (to run PostgreSQL + `pgvector` on `127.0.0.1:5433` and Redis on `127.0.0.1:6379`).

```bash
# 1. Copy environment defaults before starting containers
cp .env.example .env

# 2. Start PostgreSQL (pgvector) and Redis
docker compose up -d db redis

# 3. Install app and dev dependencies
uv sync --dev

# 4. Migrate from an empty database
uv run alembic upgrade head

# 5. Populate sample workspace data (optional)
uv run python scripts/reset_and_seed_database.py

# 6. Start FastAPI with reload
uv run fastapi dev src/nexuscrm/main.py
```

Run the ARQ worker when testing delayed workflows, CSV batch imports, or scheduled SLA checks:

```bash
uv run arq nexuscrm.workers.worker.WorkerSettings
```

---

## First 5 Things to Try After Login

1. **Check the Morning Cockpit (`/dashboard`):** Inspect overdue follow-ups, decaying deals, breached SLA tickets, and the decayed weighted forecast (`161,405 SAR` vs `300,000 SAR` raw pipeline in the default seed).
2. **Test Instant Bilingual RTL / LTR Switching:** Click the language toggle in the top navbar (`العربية` ↔ `English`); the layout, Tailwind logical utilities (`ms-*`, `me-*`), and quotation templates flip cleanly.
3. **Drag a Deal to `Won` or `Lost` (`/pipeline`):** Try dragging a deal to `Lost` without a reason (blocked by both the UI guard and PostgreSQL `chk_deals_lost_requires_reason`), then move a deal to `Won` and inspect the newly created onboarding ticket in `/tickets`.
4. **Print a Branded VAT Quotation (`/pipeline/deals/{id}/quote`):** Generates an A4 print-ready quotation with company identity, VAT calculation, and a verification SVG QR code powered by `segno`.
5. **Run Hybrid Omnibar Search (`Ctrl+K`):** Search using partial Arabic or conceptual phrasing (`pg_trgm` + PostgreSQL FTS + `pgvector` RRF ranking).

---

## Practical Configuration Recipes

| What you want to configure | Variables in `.env` | Notes |
| :--- | :--- | :--- |
| **Company Quote Branding & VAT** | `COMPANY_NAME`, `COMPANY_SUBTITLE`, `COMPANY_REGISTRATION_NUMBER`, `COMPANY_TAX_ID`, `DEFAULT_VAT_RATE` | Reflected immediately on `/quote` PDF/print views and `/healthz` (`PROJECT_NAME`). |
| **Cloud LLM (Groq / OpenAI / Gemini)** | `LLM_MODEL=groq/llama-3.3-70b-versatile`, `LLM_API_KEY=...` | Uses LiteLLM; heuristics take over gracefully if no key is configured. |
| **100% Air-Gapped Local AI** | `LLM_MODEL=ollama/llama3.2`, `LLM_API_BASE=http://localhost:11434` | Embeddings already run offline via `fastembed` (`ibm-granite/granite-embedding-107m-multilingual`). |
| **SLA Business Hours & Timezone** | `APP_TIMEZONE=Africa/Cairo` | Configured in `core/config.py`; SLA clock counts only official workdays/hours and pauses on `pending_customer` / `on_hold`. |

---

## Tech Stack & Further Reading

* **Stack:** Python 3.12+ · FastAPI `>=0.142.2` · SQLAlchemy `>=2.1.3` Async · PostgreSQL 16 (`pgvector`, `pg_trgm`, JSONB) · Redis + Lua + ARQ · HTMX `2.0` + Jinja2 + Tailwind/DaisyUI.
* **[`ARCHITECTURE.md`](ARCHITECTURE.md):** End-to-end request trace, 13 domain modules (including split sub-routers), and developer playbook.
* **[`docs/ALGORITHMS.md`](docs/ALGORITHMS.md):** Problem-first walkthroughs, exact math/SQL/Lua, and worked examples for all six core engines.
* **[`docs/ARCHITECTURE_LIVING_MAP.md`](docs/ARCHITECTURE_LIVING_MAP.md):** Module dependency map checked by `tests/unit/test_architecture_boundaries.py`.
* **[`CONTRIBUTING.md`](CONTRIBUTING.md):** Setup, coding rules, and PR verification checklist.

---

## Verification & Testing

`tests/conftest.py` automatically isolates tests to `<DATABASE_NAME>_test` (e.g., `nexus_crm_test`) so seeded local workspace data is never touched:

```bash
# Lint, import order, formatting, and McCabe complexity (max = 15)
uv run ruff check src/ tests/
uv run ruff format --check src/ tests/

# Run unit, architectural contract, security, and integration suites
uv run pytest

# Run Playwright browser E2E suite separately (pytest-playwright event loop isolation)
uv run pytest tests/e2e -o addopts=""
```

---

## License & Managed Hosting

* Released under the **[MIT License](LICENSE)** — self-host freely with zero per-seat licensing fees.
* Looking for turnkey installation on your own server or a fully managed single-tenant instance? Visit **[mutabi.auraflow.software](https://mutabi.auraflow.software)**.
