# src/nexuscrm/core/market_parity_services.py
"""
Global CRM & Helpdesk Market Parity Services:
1. Atomic duplicate contact merge with FK reparenting for deals, tickets, interactions, and workflow runs.
2. Guided ticket claiming (`SELECT ... FOR UPDATE SKIP LOCKED`) excluding `ROOT` and `VIEWER` accounts.
3. Activity-based deal follow-up badge evaluation aligned to `ORG_TZ`.
4. HMAC-SHA256 outbound webhook signature headers.
5. Three-bullet ticket thread summarizer using LiteLLM with deterministic local fallback.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import UTC, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from sqlalchemy import case, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact
from nexuscrm.modules.interactions.models import Interaction
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import Ticket, TicketComment, TicketPriority, TicketStatus

logger = logging.getLogger(__name__)

NextActionState = Literal["overdue_red", "unscheduled_amber", "today_green", "future_gray"]

# المنطقة الزمنية القياسية للمنظومة لحساب تاريخ اليوم بدقة
try:
    ORG_TZ = ZoneInfo(getattr(settings, "APP_TIMEZONE", "Africa/Cairo"))
except Exception:
    ORG_TZ = ZoneInfo("UTC")


# -----------------------------------------------------------------------------
# 1. الدمج الذري لجهات الاتصال المكررة (Atomic Contact Merge & Reparenting)
# -----------------------------------------------------------------------------
async def atomic_merge_contacts(
    session: AsyncSession,
    actor: User,
    master_contact_id: int,
    duplicate_contact_id: int,
) -> Contact:
    """
    Atomically merge a duplicate contact into a master contact record:
    - Fills empty fields (company, email, phone, job_title, address, notes) on the master record.
    - Reparents all deals, tickets, interactions, and workflow runs to `master_contact_id`.
    - Soft-deletes the duplicate contact and clears its phone/email to avoid partial unique index conflicts.
    """
    if actor.role not in (UserRole.ROOT, UserRole.ADMIN):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "دمج العملاء متاح لمديري النظام فقط.")
    if master_contact_id == duplicate_contact_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "لا يمكن دمج السجل مع نفسه.")

    # قفل السجلين بترتيب المعرف التصاعدي لمنع تعليق المعاملات (Deadlock Prevention)
    ordered_ids = sorted([master_contact_id, duplicate_contact_id])
    rows = (
        (
            await session.execute(
                select(Contact)
                .where(Contact.id.in_(ordered_ids), Contact.is_deleted.is_(False))
                .order_by(Contact.id.asc())
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )

    records_by_id = {c.id: c for c in rows}
    master = records_by_id.get(master_contact_id)
    duplicate = records_by_id.get(duplicate_contact_id)
    if not master or not duplicate:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "أحد السجلين غير موجود أو محذوف مسبقاً.")

    dup_company = duplicate.company
    dup_email = duplicate.email
    dup_phone = duplicate.phone
    dup_job_title = getattr(duplicate, "job_title", None)
    dup_address = getattr(duplicate, "address", None)
    dup_notes = duplicate.notes

    # 1. إعادة ربط كافة الصفقات، التذاكر، والتفاعلات، ومسارات العمل بالسجل الرئيسي (Foreign Key Reparenting)
    await session.execute(
        update(Deal).where(Deal.contact_id == duplicate.id).values(contact_id=master.id)
    )
    await session.execute(
        update(Ticket).where(Ticket.contact_id == duplicate.id).values(contact_id=master.id)
    )
    await session.execute(
        update(Interaction)
        .where(Interaction.contact_id == duplicate.id)
        .values(contact_id=master.id)
    )
    from nexuscrm.modules.workflows.models import WorkflowRun

    await session.execute(
        update(WorkflowRun)
        .where(WorkflowRun.contact_id == duplicate.id)
        .values(contact_id=master.id)
    )

    # 2. أرشفة السجل المكرر ناعماً وتفريغ هاتفه/بريده الفريد أولاً قبل نقلها للسجل الرئيسي لمنع تصادم الفهرس الجزئي
    duplicate.is_deleted = True
    duplicate.deleted_at = datetime.now(UTC)
    duplicate.phone = None
    duplicate.email = None
    await session.flush()

    # 3. سد الفراغات في السجل الرئيسي من بيانات السجل المكرر المحفوظة
    if not master.company and dup_company:
        master.company = dup_company
    if not master.email and dup_email:
        master.email = dup_email
    if not master.phone and dup_phone:
        master.phone = dup_phone
    if hasattr(master, "job_title") and not getattr(master, "job_title", None) and dup_job_title:
        master.job_title = dup_job_title
    if hasattr(master, "address") and not getattr(master, "address", None) and dup_address:
        master.address = dup_address
    if dup_notes:
        if master.notes:
            master.notes = f"{master.notes}\n[ملاحظات مدمجة من السجل #{duplicate.id}]: {dup_notes}"
        else:
            master.notes = dup_notes

    await session.flush()
    return master


# -----------------------------------------------------------------------------
# 2. وضع التشغيل الموجه لمنع انتقاء التذاكر السهلة (Zendesk Guided Play Mode)
# -----------------------------------------------------------------------------
async def claim_next_guided_ticket(session: AsyncSession, agent: User) -> Ticket:
    """
    Claim the highest-priority, nearest-SLA unassigned ticket from the queue using
    `SELECT ... FOR UPDATE SKIP LOCKED` to prevent concurrent collisions and cherry-picking.
    Explicitly forbids `ROOT` and `VIEWER` accounts.
    """
    if agent.role in (UserRole.VIEWER, UserRole.ROOT) or not agent.is_active:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "سحب التذاكر التشغيلية مخصص لموظفي ومديري الدعم الفني فقط (حساب السيادة والمراقب محظوران).",
        )

    priority_rank = case(
        (Ticket.priority == TicketPriority.URGENT, 1),
        (Ticket.priority == TicketPriority.HIGH, 2),
        (Ticket.priority == TicketPriority.MEDIUM, 3),
        else_=4,
    )

    stmt = (
        select(Ticket)
        .where(
            Ticket.is_deleted.is_(False),
            Ticket.assigned_to_user_id.is_(None),
            Ticket.status.in_([TicketStatus.OPEN, TicketStatus.IN_PROGRESS]),
        )
        .order_by(
            Ticket.is_sla_breached.desc(),
            priority_rank.asc(),
            Ticket.sla_deadline.asc().nulls_last(),
            Ticket.created_at.asc(),
        )
        .limit(1)
        .with_for_update(skip_locked=True)
    )

    next_ticket = (await session.execute(stmt)).scalar_one_or_none()
    if not next_ticket:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "لا توجد تذاكر غير مسندة في الطابور حالياً.")

    next_ticket.assigned_to_user_id = agent.id
    if next_ticket.status == TicketStatus.OPEN:
        next_ticket.status = TicketStatus.IN_PROGRESS

    await session.flush()
    return next_ticket


# -----------------------------------------------------------------------------
# 3. إشارة انضباط المتابعة (Pipedrive Traffic Light) محاذية للتوقيت المحلي
# -----------------------------------------------------------------------------
def evaluate_deal_next_action_badge(
    stage: str,
    next_action_at: datetime | None,
    now_utc: datetime | None = None,
) -> NextActionState:
    """
    Compute the activity-based follow-up badge state for a deal in `ORG_TZ`:
    - Closed deals (`won`/`lost`) return `'future_gray'`.
    - Missing `next_action_at` returns `'unscheduled_amber'`.
    - Past-due timestamps return `'overdue_red'`.
    - Same-day timestamps return `'today_green'`.
    """
    clean_stage = str(stage).strip().lower()
    if clean_stage in ("won", "lost"):
        return "future_gray"
    if next_action_at is None:
        return "unscheduled_amber"

    now = now_utc or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)

    act_dt = next_action_at
    if act_dt.tzinfo is None:
        act_dt = act_dt.replace(tzinfo=UTC)

    # تحويل التوقيتين إلى المنطقة الزمنية المعتمدة للمنظومة
    now_local = now.astimezone(ORG_TZ)
    act_local = act_dt.astimezone(ORG_TZ)

    if act_local < now_local:
        return "overdue_red"
    if act_local.date() == now_local.date():
        return "today_green"
    return "future_gray"


# -----------------------------------------------------------------------------
# 4. توقيع الـ Webhooks الصادر بـ HMAC-SHA256 (HubSpot / Chatwoot Standard)
# -----------------------------------------------------------------------------
def build_signed_webhook_headers(payload: dict[str, Any], webhook_secret: str) -> dict[str, str]:
    """Build HMAC-SHA256 signature and timestamp headers for outbound webhook payloads."""
    timestamp_str = str(int(datetime.now(UTC).timestamp()))
    raw_body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False, default=str)
    signing_input = f"{timestamp_str}.{raw_body}".encode()
    digest = hmac.new(webhook_secret.encode("utf-8"), signing_input, hashlib.sha256).hexdigest()

    return {
        "Content-Type": "application/json",
        "X-NexusCRM-Timestamp": timestamp_str,
        "X-NexusCRM-Signature-256": f"sha256={digest}",
    }


# -----------------------------------------------------------------------------
# 5. ملخص التذكرة في 3 نقاط محددة (3-Bullet Thread Summarizer)
# -----------------------------------------------------------------------------
async def summarize_ticket_thread(  # noqa: C901
    ticket: Ticket,
    comments: list[TicketComment] | None = None,
) -> dict[str, str]:
    """
    Summarize a ticket and its comment thread into three structured fields:
    1. `core_problem`
    2. `actions_taken`
    3. `next_step`
    Uses LiteLLM when configured and falls back deterministically when offline or unconfigured.
    """
    comments = comments or []
    public_comments = [c for c in comments if not c.is_internal]

    desc = (ticket.description or "").strip()
    subj = (ticket.subject or "").strip()

    # محاولة الاستخلاص الذكي عبر LiteLLM إن توفر مفتاح الذكاء الاصطناعي أو مضيف محلي
    llm_api_key = getattr(settings, "LLM_API_KEY", None) or getattr(
        settings, "GEMINI_API_KEY", None
    )
    llm_api_base = getattr(settings, "LLM_API_BASE", None) or None
    if llm_api_key or llm_api_base:
        try:
            import litellm

            raw_model = (getattr(settings, "LLM_MODEL", None) or "gemini/gemini-2.5-flash").strip()
            target_model = raw_model

            thread_text = f"عنوان التذكرة: {subj}\nالوصف: {desc}\n"
            for c in comments:
                actor = "ملاحظة داخلية" if c.is_internal else "رد للعميل"
                thread_text += f"- [{actor}]: {c.content}\n"

            prompt = (
                "قم بتلخيص محادثة الدعم الفني التالية بدقة بالغة في صيغة JSON تحتوي على 3 حقول نصية بالعربية فقط:\n"
                "1. core_problem: جوهر مشكلة العميل واحتياجه الفعلي في جملة واحدة واضحة.\n"
                "2. actions_taken: أهم ما تم اتخاذه من إجراءات أو ردود حتى الآن في جملة أو جملتين.\n"
                "3. next_step: الخطوة التالية المطلوبة فوراً لإغلاق التذكرة أو المتابعة.\n"
                f"\nالمحادثة:\n{thread_text}"
            )
            resp = await litellm.acompletion(
                model=target_model,
                messages=[{"role": "user", "content": prompt}],
                api_key=llm_api_key or "dummy-local-key",
                api_base=llm_api_base,
                temperature=0.2,
                timeout=10.0,
            )
            raw_res = (resp.choices[0].message.content or "").strip()
            if raw_res:
                clean_json = raw_res
                if clean_json.startswith("```json"):
                    clean_json = clean_json.replace("```json", "", 1).rsplit("```", 1)[0].strip()
                elif clean_json.startswith("```"):
                    clean_json = clean_json.replace("```", "", 1).rsplit("```", 1)[0].strip()
                parsed = json.loads(clean_json)
                if (
                    isinstance(parsed, dict)
                    and "core_problem" in parsed
                    and "actions_taken" in parsed
                    and "next_step" in parsed
                ):
                    return {
                        "core_problem": str(parsed["core_problem"]).strip(),
                        "actions_taken": str(parsed["actions_taken"]).strip(),
                        "next_step": str(parsed["next_step"]).strip(),
                        "source": "llm",
                    }
        except Exception as exc:
            logger.warning(
                "تعذر التلخيص عبر النموذج اللغوي، استخدام المولد الاستدلالي المحلي: %s", exc
            )

    # المولد الاستدلالي الحتمي المحلي (Deterministic Heuristic Fallback)
    core = desc if desc else f"طلب دعم فني بخصوص: {subj}"
    if len(core) > 160:
        core = core[:157] + "..."

    if not comments:
        actions = "لم يتم تسجيل أي ردود أو ملاحظات من فريق الدعم حتى الآن."
    else:
        last_c = comments[-1]
        c_type = "ملاحظة داخلية" if last_c.is_internal else "رد مباشر"
        actions = f"تم تسجيل {len(comments)} تفاعل/ملاحظة. آخر إجراء ({c_type}): {last_c.content[:110]}..."

    if ticket.status == TicketStatus.RESOLVED:
        next_act = "تم حل التذكرة بنجاح — بانتظار تأكيد العميل أو الأرشفة."
    elif ticket.status == TicketStatus.CLOSED:
        next_act = "التذكرة مغلقة نهائياً وموثقة في السجلات."
    elif ticket.status == TicketStatus.PENDING_CUSTOMER:
        next_act = "التذكرة معلقة بانتظار رد وتوضيح العميل قبل استئناف العمل."
    elif ticket.is_sla_breached:
        next_act = "التذكرة مخترقة للـ SLA! يتوجب الرد الفوري أو التصعيد للمدير المباشر."
    elif ticket.priority == TicketPriority.URGENT:
        next_act = "أولوية عاجلة — مطلوب تدخل هندسي عاجل وحل المشكلة قبل الموعد النهائي."
    elif public_comments:
        next_act = "متابعة رد العميل الأخير أو تقديم الحل النهائي للمشكلة."
    else:
        next_act = "إرسال أول رد عام للعميل (First Response) لمنع خرق مهلة الـ SLA."

    return {
        "core_problem": core,
        "actions_taken": actions,
        "next_step": next_act,
        "source": "heuristic",
    }
