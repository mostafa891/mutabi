# Mutabi (`nexuscrm`) — Architecture & Developer Playbook

Mutabi is a **modular monolith** built around **Router -> Service -> Repository -> PostgreSQL/Redis**, serving both HTMX 2.0 HTML partials and JSON endpoints from a single FastAPI codebase.

> **Product Overview & Demo:** [mutabi.auraflow.software](https://mutabi.auraflow.software) · **Quickstart:** [README.md](README.md)

---

## 1. Runtime Topology

```mermaid
graph TD
    Client["Browser (Arabic RTL / English LTR, HTMX 2.0)"] -->|HTTP / TLS| Proxy["Reverse Proxy (Optional Caddy Profile / Nginx)"]
    Proxy -->|ASGI| App["FastAPI App (src/nexuscrm/main.py)"]

    subgraph Modules ["13 Isolated Domain Modules (src/nexuscrm/modules/)"]
        Routers["Thin Sub-Routers & Aggregators (0 raw SQL)"] --> Services["Domain Services & Policy Engines"]
        Services --> Bus["NexusEventBus (core/event_bus.py & subscribers.py)"]
        Services --> Repos["Async Repositories (joinedload / selectinload)"]
    end

    App --> Modules

    subgraph Infra ["Stateful Infrastructure"]
        Repos --> PG[("PostgreSQL 16 + pgvector + pg_trgm + JSONB")]
        Services --> Redis[("Redis 7+ (Lua Limiter, Token Store, ARQ, Copilot Memory)")]
        Redis --> Worker["ARQ Worker Pool (workers/worker.py & tasks.py)"]
        Worker --> PG
    end
```

---

## 2. Anatomy of a Real Request (Deal Won -> Automatic SLA Ticket)

To understand how Mutabi's layers interact without tight module coupling, trace what happens when a sales rep drags a deal card to **`Won`** on the Kanban board:

1. **HTTP / HTMX Entry (`modules/pipeline/kanban_router.py` — `move_deal_card`):**
   - `PATCH /pipeline/deals/{deal_id}/move` validates RBAC ownership (`UserRole.AGENT` can only move unassigned or self-assigned deals), checks `to_stage == WON` with `deal.value > 0`, and delegates to `deal_service.update_stage(...)`.
2. **Domain Transition & Event Emission (`modules/pipeline/service.py`):**
   - `deal_service.update_stage` updates `stage`, refreshes `stage_entered_at`, logs an audit trail record via `audit_service.log_event(...)`, commits, and publishes `EventTypes.DEAL_WON` onto `NexusEventBus`.
3. **Decoupled Cross-Module Handoff (`core/subscribers.py` — `handle_deal_won_onboarding_ticket`):**
   - Listening on `EventTypes.DEAL_WON`, the subscriber queries `ticket_repository.get_least_loaded_agent(session)` (ignoring `ROOT` and `VIEWER`), creates an onboarding ticket (`URGENT` for deals `>= 50,000`, `HIGH` otherwise), and computes its `sla_deadline` using official working hours (`sla_engine.py`).
4. **Hypermedia OOB Response (`templates/pipeline/partials/kanban_move_oob.html`):**
   - The router returns HTML fragments with `hx-swap-oob` updating both source and target Kanban column counters plus an `HX-Trigger` toast notification — zero client-side state store needed.

---

## 3. Directory Structure

```text
src/nexuscrm/
├── main.py            # Lifespan startup, 4 middlewares, 3-format error handlers, root routes
├── core/              # Config, async DB, security/JWT, RBAC policy, Redis Lua limiter, i18n, event bus, embeddings
├── modules/           # 13 domain modules (each organized by router / service / repository / schemas / models)
├── templates/         # Jinja2 pages, HTMX partials, RTL/LTR Bidi macros
├── static/            # Compiled Tailwind/DaisyUI bundle + vanilla JS controllers (0 inline <script>)
└── workers/           # ARQ pool, task entrypoints, cron SLA monitor
```

---

## 4. The 13 Domain Modules

All routers are mounted in `src/nexuscrm/main.py` (while `dashboard_page`, `/set-locale`, `/health`, `/healthz` live in `main.py` backed by `modules/dashboard/`):

| Module | Path | Structure & Responsibilities |
| :--- | :--- | :--- |
| **`auth`** | `modules/auth/` | Argon2id hashing, JWT access/refresh cookies & bearer tokens, PyOTP 2FA + backup codes, password reset, `profile_router.py`. |
| **`contacts`** | `modules/contacts/` | Thin aggregator `router.py` mounting `csv_router.py` (ARQ chunked CSV import), `api_router.py` (`/api/all`, `/api/merge`, `/api/{id}`), `merge_router.py` (atomic duplicate merge), `views_router.py`, and `crud_router.py`. |
| **`pipeline`** | `modules/pipeline/` | Thin aggregator `router.py` mounting `workqueue_router.py`, `bulk_router.py`, `kanban_router.py`, and `deals_router.py` (CRUD, rotting probability decay, printable `/quote` with `segno` SVG QR code). |
| **`tickets`** | `modules/tickets/` | Thin aggregator `router.py` mounting `bulk_router.py`, `guided_router.py`, `views_router.py`, and `actions_router.py` (`claim_ticket` with `FOR UPDATE`, SLA pause guards, comments, restore/purge); `services/sla_engine.py`. |
| **`interactions`** | `modules/interactions/` | Unified chronological activity log across calls, emails, notes, and system events. |
| **`search`** | `modules/search/` | Omnibar (`Ctrl+K`) and `/search` backed by PostgreSQL Tri-Hybrid RRF (`pg_trgm` + FTS + `pgvector`). |
| **`workflows`** | `modules/workflows/` | Node-graph automation CRUD (`workflow_graph` JSONB), DAG cycle/reachability validator (`validator.py`), ARQ-resumable execution (`engine.py`). |
| **`team`** | `modules/team/` | Staff directory, role hierarchy, ownership counters (`get_member_owned_records`, `get_member_owned_counts`), deadlock-free atomic offboarding (`team/service.py`). |
| **`ai`** | `modules/ai/` | Multimodal text/audio CRM extractor with HITL review modal, offline heuristic fallback, and Redis-backed Copilot drawer (`copilot_service.py`). |
| **`analytics`** | `modules/analytics/` | Multi-currency funnel analytics, drilldowns, and rep performance metrics. |
| **`calendar`** | `modules/calendar/` | Token-authenticated `.ics` iCalendar feed for deal follow-ups and ticket deadlines. |
| **`dashboard`** | `modules/dashboard/` | Morning Cockpit queries and per-currency decayed forecast SQL aggregations. |
| **`audit`** | `modules/audit/` | Append-only audit log (`audit_service.log_event`) tracking actor, IP, entity ID, and changed fields. |

---

## 5. How to Add a Feature Without Breaking Invariants

Automated AST and contract suites in `tests/contracts/` and `tests/unit/` enforce five core rules on every change:

1. **Keep routers SQL-free (`0` raw `select()` in `router.py` / `*_router.py`):** Put every query in `repository.py` or `service.py`.
2. **Prevent `MissingGreenlet` (`0` lazy loads):** Async SQLAlchemy fails on implicit relation loads in templates. Explicitly load relations with `joinedload()` (singular) or `selectinload()` (collections, filtering soft deletes via `.and_(Model.is_deleted.is_(False))`).
3. **Honor soft deletes everywhere:** Always add `Model.is_deleted.is_(False)` unless implementing trash, restore, or `ROOT`-only purge endpoints.
4. **Guard contention and log mutations:** Preserve `.with_for_update()` and `version_id` (`409 Conflict`) checks, and call `await audit_service.log_event(...)` on every create/update/delete/status/role mutation.
5. **Follow the HTMX + RTL/LTR contract:**
   - Render templates via Jinja2 (`0 HTML in Python`) and sanitize any email fallback HTML with `html.escape()`.
   - Place JavaScript strictly in `src/nexuscrm/static/js/` (`0 inline <script>` tags).
   - Use Tailwind logical classes (`ms-*`, `me-*`, `ps-*`, `pe-*`, `text-start`) and wrap numbers/IDs/currencies in `<bdi dir="ltr">` with `font-mono tabular-nums`.
