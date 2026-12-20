# Mutabi — Living Architecture Map & Module Dependency Graph

> [!NOTE]
> Module dependency topology extracted via static AST inspection across `src/nexuscrm/modules/`.
> Enforces acyclic module boundaries and explicit event-driven decoupling.

## 1. مخطط تدفق الاعتماديات بين الموديولات (Dependency Flow Graph)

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
    contacts --> auth
    contacts --> interactions
    contacts --> pipeline
    contacts --> tickets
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

## 2. جدول الموديولات والواجهات الرسمية (Public Facades)

| الموديول | الوصف المعماري | الواجهات المكشوفة في `__all__` | الاعتماديات الصادرة |
| :--- | :--- | :--- | :--- |
| **ai** | لا يوجد وصف للموديول | `router`, `NexusAIService`, `ai_service`, `ExtractedCRMDataSchema`, `AIReviewCommitRequest` | `auth`, `contacts`, `interactions`, `pipeline` |
| **analytics** | لا يوجد وصف للموديول | _غير محدد_ | `auth`, `contacts`, `pipeline`, `tickets` |
| **audit** | ============================================================================= | `AuditLog`, `AuditLogRepository`, `audit_repository`, `AuditService`, `audit_service` | `auth` |
| **auth** | لا يوجد وصف للموديول | `User`, `UserRole`, `UserRepository`, `user_repository`, `AuthService` *(+8 أخرى)* | `contacts`, `pipeline`, `team`, `tickets` |
| **contacts** | لا يوجد وصف للموديول | `Contact`, `ContactStage`, `ContactSource`, `ContactRepository`, `contact_repository` *(+19 أخرى)* | `auth`, `interactions`, `pipeline`, `tickets` |
| **interactions** | لا يوجد وصف للموديول | `Interaction`, `InteractionChannel`, `InteractionEmbedding`, `InteractionRepository`, `interaction_repo` *(+7 أخرى)* | `auth`, `contacts` |
| **pipeline** | ============================================================================= | `Deal`, `DealRepository`, `deal_repository`, `DealService`, `deal_service` *(+7 أخرى)* | `auth`, `contacts` |
| **search** | لا يوجد وصف للموديول | `SearchRepository`, `search_repository`, `SearchService`, `search_service`, `SearchResponse` *(+3 أخرى)* | `auth`, `contacts`, `interactions`, `tickets` |
| **team** | لا يوجد وصف للموديول | `team_router`, `team_service` | `audit`, `auth` |
| **tickets** | ============================================================================= | `Ticket`, `TicketComment`, `TicketEmbedding`, `TicketPriority`, `TicketStatus` *(+17 أخرى)* | `auth`, `contacts` |
| **workflows** | موديول محرك مسارات العمل والأتمتة (Workflows Engine Module). | `Workflow`, `WorkflowCreate`, `WorkflowExecutionEngine`, `WorkflowFilter`, `WorkflowGraph` *(+18 أخرى)* | `auth`, `contacts`, `interactions`, `pipeline`, `tickets` |

## 3. خريطة أحداث الدومين التفاعلية (Domain Event Bus Graph)

### أ. ناشرو الأحداث (Event Publishers)
| الملف المصدر | الحدث المنشور |
| :--- | :--- |
| `src/nexuscrm/modules/ai/service.py` | `EventTypes.CONTACT_CREATED` |
| `src/nexuscrm/modules/ai/service.py` | `EventTypes.DEAL_CREATED` |
| `src/nexuscrm/modules/contacts/service.py` | `EventTypes.CONTACT_CREATED` |
| `src/nexuscrm/modules/pipeline/services/deal_lifecycle.py` | `EventTypes.DEAL_CREATED` |
| `src/nexuscrm/modules/pipeline/services/deal_lifecycle.py` | `EventTypes.DEAL_LOST` |
| `src/nexuscrm/modules/pipeline/services/deal_lifecycle.py` | `EventTypes.DEAL_STAGE_CHANGED` |
| `src/nexuscrm/modules/pipeline/services/deal_lifecycle.py` | `EventTypes.DEAL_WON` |
| `src/nexuscrm/modules/tickets/services/sla_engine.py` | `EventTypes.TICKET_SLA_BREACHED` |
| `src/nexuscrm/modules/tickets/services/ticket_lifecycle.py` | `EventTypes.TICKET_CREATED` |

### ب. مشتركو الأحداث (Event Subscribers)
| الملف المشترك | الحدث المستمع إليه |
| :--- | :--- |
| `src/nexuscrm/core/event_bus.py` | `event_name` |
| `src/nexuscrm/core/subscribers.py` | `EventTypes.CONTACT_CREATED` |
| `src/nexuscrm/core/subscribers.py` | `EventTypes.DEAL_STAGE_CHANGED` |
| `src/nexuscrm/core/subscribers.py` | `EventTypes.DEAL_WON` |
| `src/nexuscrm/core/subscribers.py` | `EventTypes.TICKET_CREATED` |
| `src/nexuscrm/core/subscribers.py` | `EventTypes.TICKET_SLA_BREACHED` |
