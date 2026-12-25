# Mutabi — Living Architecture Map & Module Dependency Graph

> [!NOTE]
> Module dependency topology across `src/mutabi/modules/`, enforcing clean boundaries and event-driven decoupling via `MutabiEventBus`.

## 1. Module Dependency Flow

```mermaid
graph TD
    ai --> auth
    ai --> contacts
    ai --> interactions
    ai --> pipeline
    analytics --> auth
    analytics --> contacts
    analytics --> pipeline
    analytics --> tickets
    audit --> auth
    auth --> contacts
    auth --> pipeline
    auth --> team
    auth --> tickets
    calendar --> auth
    calendar --> pipeline
    calendar --> tickets
    contacts --> auth
    contacts --> interactions
    contacts --> pipeline
    contacts --> tickets
    dashboard --> auth
    dashboard --> pipeline
    dashboard --> tickets
    interactions --> auth
    interactions --> contacts
    pipeline --> auth
    pipeline --> contacts
    search --> auth
    search --> contacts
    search --> interactions
    search --> tickets
    team --> audit
    team --> auth
    tickets --> auth
    tickets --> contacts
    workflows --> auth
    workflows --> contacts
    workflows --> interactions
    workflows --> pipeline
    workflows --> tickets
```

## 2. The 13 Domain Modules (Public Facades)

| Module | Responsibilities | Key Public Exports / Entrypoints | Outgoing Dependencies |
| :--- | :--- | :--- | :--- |
| **`ai`** | Multimodal text/audio CRM extractor with HITL review modal, offline heuristic fallback, and Redis-backed Copilot drawer. | `router`, `MutabiAIService`, `ai_service`, `ExtractedCRMDataSchema`, `AIReviewCommitRequest` | `auth`, `contacts`, `interactions`, `pipeline` |
| **`analytics`** | Multi-currency sales funnel analytics, drilldowns, and rep performance metrics. | `router`, analytics service aggregations | `auth`, `contacts`, `pipeline`, `tickets` |
| **`audit`** | Append-only audit trail recording actor, IP, entity ID, and changed fields across mutations. | `AuditLog`, `AuditLogRepository`, `audit_repository`, `AuditService`, `audit_service` | `auth` |
| **`auth`** | Argon2id password hashing, JWT access/refresh cookies & bearer tokens, PyOTP 2FA with backup codes, password reset, and profile management. | `User`, `UserRole`, `UserRepository`, `user_repository`, `AuthService`, `profile_router` | `contacts`, `pipeline`, `team`, `tickets` |
| **`calendar`** | Token-authenticated `.ics` iCalendar feed for deal follow-ups and ticket SLA deadlines. | `router`, iCalendar feed generator | `auth`, `pipeline`, `tickets` |
| **`contacts`** | Client directory, duplicate guard, atomic merge, and ARQ chunked CSV import/export. | `Contact`, `ContactStage`, `ContactSource`, `ContactRepository`, `contact_repository`, `router` | `auth`, `interactions`, `pipeline`, `tickets` |
| **`dashboard`** | Morning Cockpit queries and per-currency decayed forecast SQL aggregations. | Cockpit view queries & forecast service | `auth`, `pipeline`, `tickets` |
| **`interactions`** | Unified chronological activity log across calls, emails, notes, and system events with vector embeddings. | `Interaction`, `InteractionChannel`, `InteractionEmbedding`, `InteractionRepository`, `interaction_repo` | `auth`, `contacts` |
| **`pipeline`** | 6-stage Kanban sales pipeline, rotting probability decay, workqueue, bulk actions, and printable VAT `/quote` with SVG QR codes. | `Deal`, `DealRepository`, `deal_repository`, `DealService`, `deal_service`, `router` | `auth`, `contacts` |
| **`search`** | Omnibar (`Ctrl+K`) and `/search` backed by PostgreSQL Tri-Hybrid RRF (`pg_trgm` + FTS + `pgvector`). | `SearchRepository`, `search_repository`, `SearchService`, `search_service`, `SearchResponse` | `auth`, `contacts`, `interactions`, `tickets` |
| **`team`** | Staff directory, role hierarchy, ownership counters, and deadlock-free atomic offboarding handover. | `team_router`, `team_service` | `audit`, `auth` |
| **`tickets`** | Helpdesk queue, atomic `FOR UPDATE` claiming, business-hours SLA engine, comments, and soft-delete restore/purge. | `Ticket`, `TicketComment`, `TicketEmbedding`, `TicketPriority`, `TicketStatus`, `sla_engine` | `auth`, `contacts` |
| **`workflows`** | Visual node-graph automation CRUD (`workflow_graph` JSONB), DAG cycle/reachability validator, and ARQ-resumable execution engine. | `Workflow`, `WorkflowCreate`, `WorkflowExecutionEngine`, `WorkflowFilter`, `WorkflowGraph` | `auth`, `contacts`, `interactions`, `pipeline`, `tickets` |

## 3. Domain Event Bus Graph

### Event Publishers

| Source File | Published Event |
| :--- | :--- |
| `src/mutabi/modules/ai/service.py` | `EventTypes.CONTACT_CREATED` |
| `src/mutabi/modules/ai/service.py` | `EventTypes.DEAL_CREATED` |
| `src/mutabi/modules/contacts/service.py` | `EventTypes.CONTACT_CREATED` |
| `src/mutabi/modules/contacts/service.py` | `EventTypes.CONTACT_UPDATED` |
| `src/mutabi/modules/pipeline/services/deal_lifecycle.py` | `EventTypes.DEAL_CREATED` |
| `src/mutabi/modules/pipeline/services/deal_lifecycle.py` | `EventTypes.DEAL_LOST` |
| `src/mutabi/modules/pipeline/services/deal_lifecycle.py` | `EventTypes.DEAL_STAGE_CHANGED` |
| `src/mutabi/modules/pipeline/services/deal_lifecycle.py` | `EventTypes.DEAL_WON` |
| `src/mutabi/modules/tickets/services/sla_engine.py` | `EventTypes.TICKET_SLA_BREACHED` |
| `src/mutabi/modules/tickets/services/ticket_lifecycle.py` | `EventTypes.TICKET_CREATED` |

### Event Subscribers

| Subscriber File | Subscribed Event | Handler |
| :--- | :--- | :--- |
| `src/mutabi/core/subscribers.py` | `EventTypes.CONTACT_CREATED` | `handle_workflow_trigger` |
| `src/mutabi/core/subscribers.py` | `EventTypes.DEAL_CREATED` | `handle_deal_embedding_index` |
| `src/mutabi/core/subscribers.py` | `EventTypes.DEAL_STAGE_CHANGED` | `handle_workflow_trigger` |
| `src/mutabi/core/subscribers.py` | `EventTypes.DEAL_WON` | `handle_deal_embedding_index`, `handle_outcome_reindexing_on_win`, `handle_deal_won_onboarding_ticket` |
| `src/mutabi/core/subscribers.py` | `EventTypes.TICKET_CREATED` | `handle_workflow_trigger` |
| `src/mutabi/core/subscribers.py` | `EventTypes.TICKET_SLA_BREACHED` | `handle_workflow_trigger` |
