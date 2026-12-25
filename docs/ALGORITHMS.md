# Core Production Algorithms (Problem-First Reference)

Each section below explains **what breaks in a naive CRM**, **how Mutabi prevents it** (with exact formulas, SQL/Lua primitives, worked examples, and source locations verified in `src/mutabi/`), and its runtime complexity.

---

## 1. Rotting Deals & Exponential Win-Probability Decay

* **Source:** [`src/mutabi/modules/pipeline/models.py`](../src/mutabi/modules/pipeline/models.py) (`Deal.is_rotting`, `Deal.effective_probability`) & [`src/mutabi/modules/dashboard/service.py`](../src/mutabi/modules/dashboard/service.py)

### The Real-World Failure Mode
Reps mark an `80,000 SAR` proposal at `65%` probability and forget to follow up for two weeks. Naive CRMs still project `52,000 SAR` (`80,000 * 0.65`) in management forecasts indefinitely — masking silent pipeline decay.

### How Mutabi Solves It
Mutabi enforces per-stage inactivity windows plus overdue `next_action_at` tracking, synced between Python and PostgreSQL:

| Stage (`DealStage`) | Threshold (`threshold_days`) |
| :--- | :--- |
| `lead` | `7` days |
| `qualified` | `14` days |
| `proposal` | `21` days |
| `negotiation` | `14` days |
| Default fallback | `14` days |

Terminal stages (`won`, `lost`) and soft-deleted deals (`is_deleted = true`) never rot. In addition, PostgreSQL `CheckConstraint`s on `deals` reject `won` deals with `value <= 0` (`chk_deals_won_positive_value`) and `lost` deals without at least 3 characters of `lost_reason` (`chk_deals_lost_requires_reason`).

**Rotting SQL expression (`Deal.is_rotting`):**
With `anchor = coalesce(stage_entered_at, updated_at, created_at)` and `age_days = extract(epoch, now() - anchor) / 86400.0`:

```math
\mathrm{is\_rotting} \iff (\neg \mathrm{is\_deleted}) \land (\mathrm{stage} \notin \{\mathrm{won}, \mathrm{lost}\}) \land \bigl((\mathrm{next\_action\_at} < \mathrm{now()}) \lor (\mathrm{age\_days} \ge \mathrm{threshold\_days})\bigr)
```

**Exponential Decay Formula (`Deal.effective_probability`):**
Given `overdue_days` (exceeding the stage limit, or in Python `max(overdue_days, max(1, (now - next_action_at).days))`):

```math
P_{\mathrm{effective}} = \operatorname{clamp}\Bigl(1,\; 100,\; \operatorname{round}\bigl(P_{\mathrm{base}} \cdot e^{-0.05 \cdot \mathrm{overdue\_days}}\bigr)\Bigr)
```

* **Worked Example:** A `proposal` deal at `P_base = 65%` that is `11` days overdue produces `65 * exp(-0.05 * 11) = 65 * 0.5769 = 37.50 -> 38%`.
* **Dashboard Aggregation (`dashboard/service.py`):** Evaluates `Deal.value * (CAST(Deal.probability AS FLOAT) / 100.0) * exp(-0.05 * overdue_days_expr)` **grouped strictly by `Deal.currency`** so `SAR`, `EGP`, and `USD` values are never added together blindly.
* **Complexity:** $O(1)$ per deal in Python; $O(N)$ single-pass SQL aggregate.

---

## 2. Business-Hours SLA Engine & Atomic Ticket Claim

* **Source:** [`src/mutabi/modules/tickets/services/sla_engine.py`](../src/mutabi/modules/tickets/services/sla_engine.py), [`src/mutabi/modules/tickets/actions_router.py`](../src/mutabi/modules/tickets/actions_router.py) (`claim_ticket`), [`src/mutabi/modules/tickets/repository.py`](../src/mutabi/modules/tickets/repository.py) (`get_by_id_for_update`)

### The Real-World Failure Mode
1. A medium ticket (`24h` SLA) created Thursday at `16:30` breaches before anyone opens the office Sunday morning if a naive `now + 24 hours` timer counts nights and weekends.
2. Two agents click **"Claim"** on an urgent ticket at the same second — both think they own it, or one silently steals the other's work.

### How Mutabi Solves It
* **Working-Hours Calendar (`sla_engine.py`):** Projects UTC timestamps into `APP_TIMEZONE` (`Africa/Cairo` by default), official workdays (`APP_WORK_DAYS = 6,0,1,2,3` — Sun–Thu), and shift hours (`09:00–17:00`).
  * `PRIORITY_SLA_HOURS`: `urgent = 4h`, `high = 16h`, `medium = 24h`, `low = 40h`.
  * `align_to_business_window(dt, tz)` snaps after-hours or weekend timestamps forward to `09:00` of the next valid workday; `add_business_seconds` consumes only active shift seconds across days and converts back to UTC.
  * `calculate_business_seconds_between` accumulates paused working seconds (`total_paused_seconds`) only during working windows, and moving to `PENDING_CUSTOMER` or `ON_HOLD` fails with `422 Unprocessable Content` unless `pending_reason` is supplied. Once `is_sla_breached = True`, it can never be reset to `False`.
* **Atomic Claim (`claim_ticket`):** Calls `ticket_repository.get_by_id_for_update(db, ticket_id)` (`SELECT ... FOR UPDATE` with `is_deleted.is_(False)`). While row `X` is locked, concurrent Transaction B blocks until Transaction A commits; Transaction B then sees `assigned_to_user_id != None` and immediately receives **`409 Conflict`** naming the agent who claimed it first.
* **Complexity:** $O(D)$ workdays ($D \le \lceil 40 / 8 \rceil + 4$) for SLA deadlines; single row lock per claim.

---

## 3. Tri-Hybrid Reciprocal Rank Fusion (RRF) Search

* **Source:** [`src/mutabi/modules/search/repository.py`](../src/mutabi/modules/search/repository.py) (`search_tickets_rrf`, `search_contacts_rrf`, `search_deals_rrf`) & [`src/mutabi/core/embedding_service.py`](../src/mutabi/core/embedding_service.py)

### The Real-World Failure Mode
Keyword `ILIKE` fails on Arabic orthographic variations (`أ / إ / آ` vs `ا`, `ة` vs `ه`, `ى` vs `ي`) and synonyms; pure vector search misses exact IDs/phone numbers; and naive post-filtering leaks or wastes top-$K$ slots on records the current `AGENT` isn't allowed to see.

### How Mutabi Solves It
Inside a single SQL query per entity, Mutabi normalizes Arabic text (`translate(..., 'إأآٱةى', 'اااهي')`) and executes up to three independent top-`40` candidate CTEs:
1. **`trgm_matches`:** Fuzzy trigram similarity via `pg_trgm` (`similarity(...) > 0.25` or `word_similarity(...) > 0.35`).
2. **`fts_matches`:** Full-text ranking via `ts_rank_cd(to_tsvector('simple', ...), plainto_tsquery('simple', :query))`.
3. **`vec_matches`:** `pgvector` HNSW cosine distance `<=>` filtered to `< 0.42`, using `384`-dim embeddings generated locally at `$0` API cost by `ibm-granite/granite-embedding-107m-multilingual` (with automatic fallback to `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`).

Ranks are merged using **Reciprocal Rank Fusion (`k = 60.0`)**:

```math
\mathrm{RRF}(d) = \sum_{s \in \{\mathrm{trgm},\; \mathrm{fts},\; \mathrm{vec}\}} \frac{1}{60.0 + \mathrm{rank}_s(d)}
```

* **Worked Example:** A ticket ranked `#1` in trigrams (`1/61 = 0.01639`) and `#2` in semantic vectors (`1/62 = 0.01613`) scores `0.03252`, outranking a document that matched only `#1` in one signal (`0.01639`).
* **Security Pushdown:** Both `is_deleted = false` and row-level RBAC scoping (`is_admin OR assigned_to = :actor_id OR unassigned`) execute **inside each CTE** before ranking.

---

## 4. Visual Workflow DAG Validator & Loop Prevention

* **Source:** [`src/mutabi/modules/workflows/validator.py`](../src/mutabi/modules/workflows/validator.py) & [`src/mutabi/modules/workflows/service.py`](../src/mutabi/modules/workflows/service.py)

### The Real-World Failure Mode
Users accidentally wire Action C back to Action A (creating an infinite execution loop that burns quotas or spams customers), connect a Condition's `true` and `false` branches to the same node, or leave orphan nodes disconnected from the trigger.

### How Mutabi Solves It
* **Pre-Save Topological Validation (`WorkflowGraphValidator.validate`):**
  1. Validates unique node IDs, approved node types (`trigger`, `action`, `condition`, `delay`), and **exactly one `trigger` node** with `in_degree == 0`.
  2. Rejects self-loops, missing node references, and condition nodes whose `on_true == on_false`.
  3. **3-Color DFS (`WHITE=0`, `GRAY=1`, `BLACK=2`):** Traverses nodes deterministically; touching a `GRAY` ancestor extracts the exact loop path and rejects the save.
  4. **BFS Reachability:** Confirms every node is reachable from the trigger node.
* **Runtime Cross-Workflow Guard (`WorkflowEngineService.can_trigger_event`):** Blocks secondary workflow firing whenever `_workflow_origin is True` or `_trigger_depth >= 1`.
* **Complexity:** $O(|V| + |E|)$ time and space.

---

## 5. Atomic Sliding-Window Rate Limiter (Redis + Lua)

* **Source:** [`src/mutabi/core/limiter.py`](../src/mutabi/core/limiter.py) (`SLIDING_WINDOW_LUA`, `_is_trusted_proxy_peer`)

### The Real-World Failure Mode
Fixed-minute Redis counters (`INCR` + `EXPIRE`) allow **2x burst traffic** across minute boundaries (e.g., 5 requests at `00:59` + 5 at `01:01`), non-atomic `GET`/`INCR` races allow bypasses, and trusting `X-Forwarded-For` blindly lets attackers spoof arbitrary IPs.

### How Mutabi Solves It
1. **Atomic Redis ZSET Lua Script:** Executes `ZREMRANGEBYSCORE` (evict timestamps older than `now - window`) -> `ZCARD` -> conditional `ZADD` + `PEXPIRE` inside one single-threaded Redis call, computing exact `Retry-After` seconds from the oldest member via `ZRANGE 0 0 WITHSCORES`.
2. **Trusted Proxy Verification:** Only honors `X-Forwarded-For` when the direct TCP socket peer matches `TRUSTED_PROXY_HOSTS` CIDR blocks (`127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16` by default) and passes strict `ipaddress.ip_address()` validation (`<= 45` chars).
* **Complexity:** $O(\log N + M)$ in Redis ($N$ active window entries, $M$ evicted entries), 1 Redis round trip.

---

## 6. Deadlock-Free Atomic Offboarding & Workload Handover

* **Source:** [`src/mutabi/modules/team/service.py`](../src/mutabi/modules/team/service.py) (`_lock_users_for_handover`, `_validate_and_transfer_workload`, `atomic_suspend_and_handover_user`)

### The Real-World Failure Mode
When a rep leaves, admins either lock them out leaving active deals orphaned with nobody calling the client, allow an `AGENT` token to stay valid until JWT expiry, or trigger PostgreSQL AB-BA deadlocks if two admins reassign between the same pair of reps concurrently.

### How Mutabi Solves It
1. **Canonical Lock Ordering:** `_lock_users_for_handover` sorts `[target_user_id, reassign_to_user_id]` ascending and locks rows with `.order_by(User.id.asc()).with_for_update()`. Two concurrent handovers always acquire locks in the same ID order, mathematically preventing lock-cycle deadlocks.
2. **Zero-Orphan Guard (`409 Conflict`):** Counts active deals (`stage NOT IN ('won', 'lost')`), open tickets (`status NOT IN ('resolved', 'closed')`), and owned contacts; blocks deactivation unless an active `AGENT` or `ADMIN` replacement is selected.
3. **Single-Transaction Reassignment + Immediate Eviction:** Bulk-updates `Deal.assigned_to_user_id`, `Ticket.assigned_to_user_id`, and `Contact.owner_id`, sets `target.is_active = False`, bumps `target.token_version`, calls `token_store.revoke_all_user_tokens(target.id)`, writes an audit event, and commits atomically.
