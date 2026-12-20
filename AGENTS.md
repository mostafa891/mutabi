# NexusCRM Execution Rules (Single Source of Truth)

## 1. Scope & Edit Lock (CRITICAL)
- **MAX 2 FILES** per task. If a fix requires >2 files or an Alembic migration, STOP and ask the user first.
- NEVER refactor, reformat, or "improve" unrelated code outside the exact bug lines.
- ALWAYS read the exact target lines BEFORE making any edit; NEVER guess paths, function names, or model columns.
- **Grep Callers First:** Before changing any function signature, Pydantic schema, or repository method, `grep` all callers and update them together.

## 2. Backend Invariants (FastAPI + SQLAlchemy 2.0 Async + PostgreSQL)
- **Zero Lazy Loads:** Never allow lazy loading in routers or Jinja2 templates (causes `MissingGreenlet`). Use `joinedload()` for singular relations and `selectinload()` for collections (filter soft-deleted via `.and_(Model.is_deleted.is_(False))`).
- **Soft Delete Filter:** ALWAYS filter `Model.is_deleted.is_(False)` in queries unless explicitly querying trash/archive.
- **Arabic Business Errors:** NEVER expose raw technical tracebacks or HTTP codes (`400`/`422`/`500`) to end users; return clear Arabic guidance.
- **Clean Architecture:** `0 HTML in Python` (use Jinja2 templates); use `Annotated[..., Depends(...)]` and Pydantic v2 `ConfigDict(from_attributes=True)`.

## 3. Frontend & Design Invariants (Jinja2 + HTMX + DaisyUI + RTL/LTR)
- **Single Visual Authority:** `DESIGN_SYSTEM.md` + `tailwind.config.js` (`nexus-light` / `nexus-dark`).
- **Bilingual RTL/LTR & Logical CSS:** Full `ar` (`dir="rtl"`) and `en` (`dir="ltr"`) parity using `{{ _(...) }}` and logical classes (`ms-*`, `me-*`, `ps-*`, `pe-*`, `border-s`, `border-e`, `text-start`, `text-end`).
- **Icons & Scripts:** Pure SVG icons only in controls/buttons/nav (`NO text emojis` in UI chrome). `0 Inline <script>` tags in templates (place all JS in `src/nexuscrm/static/js/`).
- **Arabic Typography & Bidi:** Wrap numbers/currencies/IDs/phones in `<bdi dir="ltr">` with `font-mono tabular-nums`. NEVER apply `font-mono` or positive `letter-spacing` (`tracking-*`) to Arabic text.
- **HTMX & States:** Add `hx-disabled-elt="this"` on submit buttons; ensure every `hx-target`/`hx-swap-oob` ID exists in the DOM; NEVER wipe form input on `400`/`422`/`409` errors; NEVER show red urgent/overdue/rotting badges on terminal states (`resolved`, `closed`, `won`, `lost`).

## 3.5 Backend Pre-Save Checklist
1. **Zero Lazy Loads:** All accessed relations explicitly loaded (`joinedload` / `selectinload`).
2. **Soft Delete Filter:** Every `select()` filters `is_deleted.is_(False)` unless archive.
3. **Null & Type Safety:** Guard `if not record` (`404`) and handle naive/aware `date`/`datetime` safely.
4. **Locks:** Preserve `version_id` (`409 Conflict`) and `with_for_update()` where present.
5. **Audit Trail:** Call `await audit_service.log_event(...)` for create/update/delete/status/privilege mutations.
6. **No Silent Schema Changes:** Never add/rename DB columns without explicit approval + Alembic migration.

## 4. Mandatory Verification & Anti-Deception Gate
- **Code > Docs:** Treat `src/` and `migrations/` as the only ground truth (never cite `.md` docs as proof).
- **Real DB for Concurrency:** Mocks do not prove SQL filters or `FOR UPDATE` locking — verify against real PostgreSQL.
- After EVERY edit, run `uv run ruff check <touched_py_files>` and `uv run pytest <relevant_test_file>`.
- NEVER report success until checks pass.
- Output format: Modified files (`file://` links) + exact line numbers + ruff & pytest pass/fail summary.
