# ADR-0004: Pure Asynchronous SQLAlchemy 2.0 with asyncpg, Strict Connection Pooling, and Alembic Parity

## Status
Accepted (2026-11-05)

## Context
NexusCRM is designed for high-concurrency enterprise workloads with hundreds of concurrent sales agents, incoming webhooks, vector similarity searches, and background cron monitoring. Using synchronous database drivers (such as psycopg2) inside FastAPI's async event loop creates thread pool contention and blocks worker concurrency under high I/O wait times.

Furthermore, schema drift between SQLAlchemy ORM models and PostgreSQL migration history frequently causes deployment failures and data corruption if Alembic discovery is uncoordinated.

## Decision
We standardized on **SQLAlchemy 2.0 Async with asyncpg**:
1. **Asynchronous Driver (asyncpg):** Direct non-blocking binary protocol communication with PostgreSQL 16+, delivering 3x throughput compared to synchronous drivers under concurrent load.
2. **Explicit Session Lifecycles:** Scoped dependency injection via `get_db` yielding `AsyncSession` per HTTP request with automatic rollback on unhandled exceptions and deterministic commit/close semantics.
3. **Eager Loading Invariants (`selectinload`):** Strict prohibition of lazy loading in async contexts (which raises `MissingGreenlet` errors). All relational joins are explicitly declared using `selectinload` or `joinedload`.
4. **Concurrency Locking (`SKIP LOCKED`):** Utilizing PostgreSQL `FOR UPDATE SKIP LOCKED` for task queues (Zendesk Play Mode and SLA claim mechanics) to guarantee zero lock contention and zero worker collision.
5. **Centralized Model Discovery (`import_all_models`):** All 16 domain models (including `AuditLog`, `Workflow`, `Ticket`, `Deal`, `Contact`, `Interaction`) are registered centrally in `core/database.py` and imported by `migrations/env.py` to ensure `alembic check` passes with zero schema drift.

## Consequences
### Positive
- Fully non-blocking database queries preventing event loop starvation.
- Thread-safe transaction boundaries with atomic commit guarantees.
- Seamless horizontal scaling under PostgreSQL connection poolers (PgBouncer).

### Negative / Trade-offs
- ORM queries must adhere strictly to SQLAlchemy 2.0 syntax (`select()`, `update()`, `delete()`) rather than legacy 1.x session query patterns.
- Async mock fixtures in test suites require `pytest-asyncio` scoped runners.
