# ADR-0005: Asynchronous Distributed Job Queue with ARQ and Redis

## Status
Accepted (2026-11-08)

## Context
NexusCRM executes numerous resource-intensive and asynchronous workflows that cannot run inside the web request/response cycle without severely degrading user response times (<200ms). Key background tasks include:
1. High-volume CSV contact imports (thousands of rows with duplicate deduplication and validation).
2. Asynchronous ONNX vector embedding generation for tickets, deals, and contacts.
3. High-frequency SLA breach monitoring and priority escalation.
4. Outbound transactional email delivery and webhook event fan-out.
5. Long-running multi-step DAG workflow executions.

Traditional Python task queues (like Celery) introduce heavy dependency graphs, complex broker configurations, high baseline memory consumption (~200MB+ per worker process), and awkward async/await integration.

## Decision
We selected **ARQ (Async Redis Queue)**:
1. **Native Async/Await Architecture:** ARQ is built natively on top of `asyncio` and `redis-py`, running asynchronously without thread wrapping or process forks.
2. **Minimal Memory Footprint:** Each worker process consumes only ~35MB RAM, fitting easily within container resource constraints.
3. **Periodic Scheduling (Cron Tasks):** Built-in cron capabilities for routine sweeps:
   - `check_sla_deadlines_task`: Sweeps active tickets every minute.
   - `reconcile_waiting_workflows_task`: Resumes paused DAG delay nodes.
   - `send_daily_morning_digest_task`: Delivers daily activity digests.
4. **Advisory Locking for Multi-Node Concurrency:** Cron tasks utilize PostgreSQL transactional advisory locks (`pg_try_advisory_xact_lock(982341)`) to ensure single-node execution across clustered worker containers.

## Consequences
### Positive
- Web requests offload long-running work in <5ms by queueing ARQ jobs.
- Clean code sharing between FastAPI services and worker tasks via `session_factory`.
- Real-time job progress tracking stored in Redis and streamable to the UI.

### Negative / Trade-offs
- Redis is an absolute operational dependency; worker health requires Redis connectivity.
- Large payload objects should not be stored in task parameters; tasks must pass record IDs and fetch state from PostgreSQL.
