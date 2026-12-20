"""
=============================================================================
Service: SLAEngineService
=============================================================================
Single Responsibility:
    Calculate SLA deadlines, compute and format remaining/overdue durations,
    and periodically detect and escalate SLA breaches with event alerts.

Invariants:
    1. SLA deadlines are computed by priority: urgent (4h), high (24h), medium (48h), low (72h).
    2. Any ticket exceeding its deadline is marked `is_sla_breached = True` and escalated.
    3. All SLA display labels are resolved dynamically via the i18n engine.
=============================================================================
"""

import logging
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.event_bus import event_bus
from nexuscrm.core.events import CustomerEvent, EventTypes
from nexuscrm.core.i18n import get_current_locale, get_translation
from nexuscrm.modules.tickets.models import (
    Ticket,
    TicketComment,
    TicketPriority,
    TicketStatus,
)

logger = logging.getLogger(__name__)


def get_org_timezone() -> ZoneInfo:
    try:
        tz_str = getattr(settings, "APP_TIMEZONE", "Africa/Cairo")
        return ZoneInfo(tz_str)
    except Exception:
        return ZoneInfo("Africa/Cairo")


def get_org_work_days() -> set[int]:
    try:
        raw = getattr(settings, "APP_WORK_DAYS", "6,0,1,2,3")
        return {int(d.strip()) for d in str(raw).split(",") if d.strip().isdigit()}
    except Exception:
        return {6, 0, 1, 2, 3}


ORG_TZ = get_org_timezone()
WORK_DAYS = get_org_work_days()
WORK_START_HOUR = getattr(settings, "APP_WORK_START_HOUR", 9)
WORK_END_HOUR = getattr(settings, "APP_WORK_END_HOUR", 17)

PRIORITY_SLA_HOURS = {
    "urgent": 4,
    "high": 16,
    "medium": 24,
    "low": 40,
}


def align_to_business_window(dt: datetime, tz: tzinfo = ORG_TZ) -> datetime:
    """Align any timestamp to the nearest moment within official business hours."""
    work_days = WORK_DAYS or {6, 0, 1, 2, 3}
    local_dt = dt.astimezone(tz) if dt.tzinfo else dt.replace(tzinfo=UTC).astimezone(tz)
    while True:
        if local_dt.weekday() not in work_days:
            local_dt = (local_dt + timedelta(days=1)).replace(
                hour=WORK_START_HOUR, minute=0, second=0, microsecond=0
            )
            continue
        day_start = local_dt.replace(hour=WORK_START_HOUR, minute=0, second=0, microsecond=0)
        day_end = local_dt.replace(hour=WORK_END_HOUR, minute=0, second=0, microsecond=0)
        if local_dt < day_start:
            return day_start
        if local_dt >= day_end:
            local_dt = (local_dt + timedelta(days=1)).replace(
                hour=WORK_START_HOUR, minute=0, second=0, microsecond=0
            )
            continue
        return local_dt


def add_business_seconds(start_dt: datetime, seconds_to_add: int, tz: tzinfo = ORG_TZ) -> datetime:
    """Add a number of business seconds, skipping overnight hours and weekends."""
    cur = align_to_business_window(start_dt, tz)
    remaining = max(0, int(seconds_to_add))

    while remaining > 0:
        day_end = cur.replace(hour=WORK_END_HOUR, minute=0, second=0, microsecond=0)
        avail = int((day_end - cur).total_seconds())
        if remaining <= avail:
            cur = cur + timedelta(seconds=remaining)
            remaining = 0
        else:
            remaining -= avail
            cur = align_to_business_window(day_end + timedelta(seconds=1), tz)

    return cur.astimezone(UTC)


def calculate_business_seconds_between(
    start_dt: datetime, end_dt: datetime, tz: tzinfo = ORG_TZ
) -> int:
    """Calculate net business seconds between two timestamps (used when resuming from pending)."""
    if end_dt <= start_dt:
        return 0
    cur = align_to_business_window(start_dt, tz)
    target = end_dt.astimezone(tz) if end_dt.tzinfo else end_dt.replace(tzinfo=UTC).astimezone(tz)
    total_sec = 0

    while cur < target:
        day_end = cur.replace(hour=WORK_END_HOUR, minute=0, second=0, microsecond=0)
        seg_end = min(target, day_end)
        if seg_end > cur:
            total_sec += int((seg_end - cur).total_seconds())
        if target <= day_end:
            break
        cur = align_to_business_window(day_end + timedelta(seconds=1), tz)

    return total_sec


def _assign_ticket_status_and_priority(
    ticket: Ticket,
    new_status: str | TicketStatus | None,
    new_priority: str | TicketPriority | None,
    target_status: str,
    target_priority: str,
) -> None:
    """Safely assign normalized status and priority values onto a ticket instance."""
    if new_status is not None:
        if isinstance(new_status, TicketStatus):
            ticket.status = new_status
        else:
            try:
                ticket.status = TicketStatus(target_status)
            except ValueError:
                ticket.status = (
                    TicketStatus.PENDING_CUSTOMER
                    if target_status in ("pending", "pending_customer")
                    else target_status  # type: ignore
                )

    if new_priority is not None:
        if isinstance(new_priority, TicketPriority):
            ticket.priority = new_priority
        else:
            try:
                ticket.priority = TicketPriority(target_priority)
            except ValueError:
                pass


def apply_ticket_status_and_priority_sla(
    ticket: Ticket,
    new_status: str | TicketStatus | None = None,
    new_priority: str | TicketPriority | None = None,
    now_utc: datetime | None = None,
) -> None:
    """
    Deterministic SLA clock state machine on status or priority changes:
    1. Prevents clearing a prior breach (`is_sla_breached` never resets to False).
    2. Accumulates paused business seconds in `total_paused_seconds`.
    3. Recalculates `sla_deadline` / `sla_due_at` accurately on mid-flight priority changes.
    """
    now = now_utc or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)

    old_status = (
        ticket.status.value if hasattr(ticket.status, "value") else str(ticket.status)
    ).lower()
    old_priority = (
        ticket.priority.value if hasattr(ticket.priority, "value") else str(ticket.priority)
    ).lower()

    target_status = (
        (new_status.value if hasattr(new_status, "value") else str(new_status))
        if new_status is not None
        else old_status
    ).lower()
    target_priority = (
        (new_priority.value if hasattr(new_priority, "value") else str(new_priority))
        if new_priority is not None
        else old_priority
    ).lower()

    _assign_ticket_status_and_priority(
        ticket, new_status, new_priority, target_status, target_priority
    )

    # 1. إذا كانت التذكرة خارجة من حالة Pending أو On-hold، نحسب ثواني العمل التي توقفتها ونضيفها للتراكمي
    is_old_pending = "pending" in old_status or old_status == "on_hold"
    is_target_pending = "pending" in target_status or target_status == "on_hold"

    if is_old_pending and not is_target_pending and ticket.sla_paused_at:
        paused_biz_sec = calculate_business_seconds_between(ticket.sla_paused_at, now)
        ticket.total_paused_seconds = (
            getattr(ticket, "total_paused_seconds", 0) or 0
        ) + paused_biz_sec
        ticket.sla_paused_at = None
    elif not is_target_pending and ticket.sla_paused_at is not None:
        ticket.sla_paused_at = None

    # 2. إذا كانت التذكرة داخلة أو منتقلة بين حالات Pending أو On-hold، نضمن وجود لحظة بدء التوقف
    if is_target_pending and ticket.sla_paused_at is None:
        ticket.sla_paused_at = now

    # 3. إعادة حساب الموعد النهائي (عند فك التجميد أو عند تغيير الأولوية) مع حظر التمديد إذا كانت التذكرة مخترقة
    if (
        old_priority != target_priority or (is_old_pending and not is_target_pending)
    ) and not ticket.is_sla_breached:
        base_hours = PRIORITY_SLA_HOURS.get(target_priority, 24)
        total_allowed_sec = (base_hours * 3600) + (getattr(ticket, "total_paused_seconds", 0) or 0)
        created_time = ticket.created_at or now
        ticket.sla_deadline = add_business_seconds(created_time, total_allowed_sec)
        ticket.sla_due_at = ticket.sla_deadline

    # 4. فحص الخرق الفوري مع حظر تصفير أي خرق سابق (Anti-Whitewashing)
    if not ticket.is_sla_breached and target_status not in (
        "pending_customer",
        "pending",
        "on_hold",
        "resolved",
        "closed",
    ):
        if ticket.sla_deadline:
            deadline = (
                ticket.sla_deadline
                if ticket.sla_deadline.tzinfo
                else ticket.sla_deadline.replace(tzinfo=UTC)
            )
            if now >= deadline:
                ticket.is_sla_breached = True


class SLAEngineService:
    """Engine for SLA calculation, monitoring, and automated breach escalation."""

    BUSINESS_START_HOUR: int = 9
    BUSINESS_END_HOUR: int = 17
    # عطلات نهاية الأسبوع: الجمعة (4) والسبت (5)
    WEEKEND_DAYS: tuple[int, int] = (4, 5)

    @classmethod
    def align_to_business_hours(cls, dt: datetime, tz: tzinfo | None = None) -> datetime:
        """Align a datetime to the nearest official business hour via the unified engine."""
        return align_to_business_window(dt, tz=tz or dt.tzinfo or ORG_TZ)

    @classmethod
    def calculate_business_sla_deadline(
        cls,
        priority: TicketPriority,
        from_time: datetime | None = None,
        tz: tzinfo | None = None,
    ) -> datetime:
        """Calculate the resolution SLA deadline using official business hours."""
        base_time = from_time or datetime.now(UTC)
        effective_tz = tz or (
            from_time.tzinfo if from_time is not None and from_time.tzinfo is not None else ORG_TZ
        )
        priority_key = priority.value if hasattr(priority, "value") else str(priority).lower()
        hours_needed = PRIORITY_SLA_HOURS.get(priority_key, 24)
        return add_business_seconds(base_time, hours_needed * 3600, tz=effective_tz)

    @classmethod
    def calculate_sla_deadline(
        cls,
        priority: TicketPriority,
        from_time: datetime | None = None,
        business_hours: bool = False,
    ) -> datetime:
        """
        Calculate the resolution SLA deadline automatically by priority level.
        Supports both calendar hours and official business-hours shifts (ITIL).
        """
        if business_hours:
            return cls.calculate_business_sla_deadline(priority, from_time)

        base_time = from_time or datetime.now(UTC)
        durations = {
            TicketPriority.URGENT: timedelta(hours=4),
            TicketPriority.HIGH: timedelta(hours=24),
            TicketPriority.MEDIUM: timedelta(hours=48),
            TicketPriority.LOW: timedelta(hours=72),
        }
        return base_time + durations.get(priority, timedelta(hours=48))

    @classmethod
    def calculate_business_seconds(
        cls,
        start_time: datetime,
        end_time: datetime,
        tz: tzinfo | None = None,
    ) -> int:
        """Calculate elapsed official business seconds between two timestamps."""
        return calculate_business_seconds_between(
            start_time, end_time, tz=tz or start_time.tzinfo or ORG_TZ
        )

    @classmethod
    def add_business_seconds(
        cls,
        base_dt: datetime,
        seconds_to_add: int,
        tz: tzinfo | None = None,
    ) -> datetime:
        """Add official business seconds to a timestamp via the unified engine."""
        if seconds_to_add <= 0:
            return base_dt
        return add_business_seconds(base_dt, seconds_to_add, tz=tz or base_dt.tzinfo or ORG_TZ)

    @classmethod
    def extend_deadline_for_pending_pause(
        cls,
        current_deadline: datetime,
        pause_time: datetime,
        resume_time: datetime,
        business_hours: bool = True,
        tz: tzinfo | None = None,
    ) -> datetime:
        """
        Extend an SLA deadline (Stop-the-Clock) when a paused ticket resumes:
        D_new = D_old + Delta S_biz(t_pause, t_resume)
        """
        if current_deadline.tzinfo is None:
            current_deadline = current_deadline.replace(tzinfo=UTC)
        if pause_time.tzinfo is None:
            pause_time = pause_time.replace(tzinfo=UTC)
        if resume_time.tzinfo is None:
            resume_time = resume_time.replace(tzinfo=UTC)

        if resume_time <= pause_time:
            return current_deadline

        if not business_hours:
            elapsed = resume_time - pause_time
            return current_deadline + elapsed

        effective_tz = tz or pause_time.tzinfo or ORG_TZ
        biz_seconds = calculate_business_seconds_between(pause_time, resume_time, tz=effective_tz)
        return (
            add_business_seconds(current_deadline, biz_seconds, tz=effective_tz)
            if biz_seconds > 0
            else current_deadline
        )

    @staticmethod
    def format_duration(start_time: datetime | None, end_time: datetime | None) -> str:
        """Format the duration between two timestamps as a localized string."""
        if not start_time or not end_time:
            return "—"
        if start_time.tzinfo is None:
            start_time = start_time.replace(tzinfo=UTC)
        if end_time.tzinfo is None:
            end_time = end_time.replace(tzinfo=UTC)
        diff = end_time - start_time
        total_seconds = max(0, int(diff.total_seconds()))
        hours = total_seconds // 3600
        mins = (total_seconds % 3600) // 60
        is_en = get_current_locale() == "en"

        if is_en:
            return f"{hours}h {mins}m" if hours > 0 else f"{mins}m"
        return f"{hours} ساعة و {mins} دقيقة" if hours > 0 else f"{mins} دقيقة"

    @classmethod
    def get_sla_status(cls, ticket: Ticket) -> dict[str, Any]:
        """Compute remaining or overdue SLA time and badge metadata using i18n dictionaries."""
        loc = get_current_locale()

        if ticket.status == TicketStatus.CLOSED:
            return {
                "label": get_translation("status_closed", locale=loc),
                "badge": "badge-ghost text-base-content/50 border border-base-content/10 font-medium",
                "is_overdue": False,
                "text": get_translation("sla_closed_final", locale=loc),
                "remaining_seconds": 0,
                "remaining_str": "",
            }

        if ticket.status == TicketStatus.RESOLVED:
            if ticket.is_sla_breached:
                return {
                    "label": get_translation("sla_resolved_late", locale=loc),
                    "badge": "badge-ghost text-base-content/60 border border-base-content/10 font-medium",
                    "is_overdue": False,
                    "text": get_translation("sla_resolved_late_desc", locale=loc),
                    "remaining_seconds": 0,
                    "remaining_str": "",
                }
            return {
                "label": get_translation("status_resolved", locale=loc),
                "badge": "badge-success/20 text-success border border-success/30 font-medium",
                "is_overdue": False,
                "text": get_translation("sla_resolved_success", locale=loc),
                "remaining_seconds": 0,
                "remaining_str": "",
            }

        status_val = str(
            ticket.status.value if hasattr(ticket.status, "value") else ticket.status
        ).lower()
        if "pending" in status_val:
            return {
                "label": get_translation("status_pending_customer", locale=loc),
                "badge": "badge-warning/20 text-warning border border-warning/30 font-medium",
                "is_overdue": ticket.is_sla_breached,
                "text": "Paused (Awaiting Customer)" if loc == "en" else "متوقف بانتظار العميل",
                "remaining_seconds": max(0, ticket.remaining_sla_seconds),
                "remaining_str": "",
            }

        if status_val == "on_hold":
            return {
                "label": "On Hold (Third Party)" if loc == "en" else "معلقة (طرف ثالث)",
                "badge": "badge-warning/20 text-warning border border-warning/30 font-medium",
                "is_overdue": ticket.is_sla_breached,
                "text": "Paused (Third Party)" if loc == "en" else "متوقف بانتظار طرف ثالث",
                "remaining_seconds": max(0, ticket.remaining_sla_seconds),
                "remaining_str": "",
            }

        # حجب الـ SLA تماماً إذا لم تكن الأولوية محددة أو انعدم الموعد النهائي (Rule 13)
        if not ticket.priority or not ticket.sla_deadline:
            return {
                "label": get_translation("sla_no_deadline", locale=loc),
                "badge": "badge-ghost text-base-content/50",
                "is_overdue": False,
                "text": "—",
                "remaining_seconds": 0,
                "remaining_str": "",
            }

        now = datetime.now(UTC)
        deadline = ticket.sla_deadline
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        diff = deadline - now

        # التحصين ضد تبييض خرق الـ SLA (Anti-Whitewashing Invariant Guard):
        # هذا الاستعلام للقراءة فقط (يُمنع تعديل حالة الكائن أثناء القراءة في القوالب)
        if ticket.is_sla_breached or diff.total_seconds() < 0:
            total_seconds_over = abs(diff.total_seconds()) if diff.total_seconds() < 0 else 0
            hours_over = int(total_seconds_over // 3600)
            mins_over = int((total_seconds_over % 3600) // 60)

            time_text = (
                f"{get_translation('sla_overdue_label', locale=loc)}: {hours_over}h {mins_over}m"
                if loc == "en"
                else (
                    f"متأخرة بـ {hours_over}س و {mins_over}د"
                    if diff.total_seconds() < 0
                    else "مخترقة للـ SLA"
                )
            )
            return {
                "label": get_translation("sla_overdue_label", locale=loc),
                "badge": "badge-error text-white font-bold animate-pulse",
                "is_overdue": True,
                "text": time_text,
                "remaining_seconds": int(diff.total_seconds()),
                "remaining_str": time_text,
            }

        total_seconds_left = max(0, int(diff.total_seconds()))
        hours_left = int(total_seconds_left // 3600)

        # تطبيق معيار التقريب الدقيق (Rule 20: 90m vs 2h rounding):
        # إذا كان الوقت أقل من ساعتين (120 دقيقة)، يُعرض بالدقائق الصريحة
        # وإذا تجاوز الساعتين، يُقرب لأقرب ساعة صحيحة
        if total_seconds_left < 7200:
            total_mins = max(1, int(total_seconds_left // 60))
            time_text = f"{total_mins}m remaining" if loc == "en" else f"متبقي {total_mins} دقيقة"
        else:
            rounded_hours = max(2, int(round(total_seconds_left / 3600)))
            time_text = (
                f"{rounded_hours}h remaining" if loc == "en" else f"متبقي {rounded_hours} ساعة"
            )

        badge_class = (
            "badge-warning font-bold"
            if hours_left < 2
            else "badge-info/20 text-info border border-info/30 font-medium"
        )

        return {
            "label": get_translation("sla_within_label", locale=loc),
            "badge": badge_class,
            "is_overdue": False,
            "text": time_text,
            "remaining_seconds": int(total_seconds_left),
            "remaining_str": time_text,
        }

    async def _auto_close_stale_resolved_tickets(
        self,
        db: AsyncSession,
        now: datetime,
    ) -> list[int]:
        """Auto-close resolved tickets after 4 days with no new reply (Rule 23)."""
        cutoff = now - timedelta(days=4)
        close_stmt = (
            select(Ticket)
            .where(
                and_(
                    Ticket.is_deleted.is_(False),
                    Ticket.status == TicketStatus.RESOLVED,
                    Ticket.resolved_at.is_not(None),
                    Ticket.resolved_at <= cutoff,
                )
            )
            .with_for_update(skip_locked=True)
        )
        stale_tickets = (await db.execute(close_stmt)).scalars().all()
        auto_closed_ids: list[int] = []

        for ticket in stale_tickets:
            ticket.status = TicketStatus.CLOSED
            ticket.version_id = (getattr(ticket, "version_id", None) or 1) + 1
            db.add(
                TicketComment(
                    ticket_id=ticket.id,
                    user_id=None,
                    content="إغلاق آلي من النظام (Rule 23 Auto-Close): تم إغلاق التذكرة نهائياً بعد مرور 4 أيام من تاريخ حلها دون أي رد جديد من العميل.",
                    is_internal=True,
                )
            )
            auto_closed_ids.append(ticket.id)

        return auto_closed_ids

    async def check_and_escalate_sla_breaches(
        self,
        db: AsyncSession,
    ) -> dict[str, Any]:
        """Check SLA deadlines, escalate overdue tickets, and auto-close stale resolved tickets."""
        now = datetime.now(UTC)

        stmt = (
            select(Ticket)
            .where(
                and_(
                    Ticket.is_deleted.is_(False),
                    Ticket.status.in_([TicketStatus.OPEN, TicketStatus.IN_PROGRESS]),
                    Ticket.sla_paused_at.is_(None),
                    Ticket.sla_deadline.is_not(None),
                    Ticket.sla_deadline < now,
                    Ticket.is_sla_breached.is_(False),
                )
            )
            .with_for_update(skip_locked=True)
        )
        result = await db.execute(stmt)
        overdue_tickets = result.scalars().all()

        escalated_ticket_ids: list[int] = []

        escalation_map: dict[TicketPriority, TicketPriority] = {
            TicketPriority.LOW: TicketPriority.MEDIUM,
            TicketPriority.MEDIUM: TicketPriority.HIGH,
            TicketPriority.HIGH: TicketPriority.URGENT,
            TicketPriority.URGENT: TicketPriority.URGENT,
        }

        for ticket in overdue_tickets:
            ticket.is_sla_breached = True
            ticket.version_id = (getattr(ticket, "version_id", None) or 1) + 1
            old_priority = ticket.priority
            new_priority = escalation_map.get(old_priority, TicketPriority.URGENT)
            ticket.priority = new_priority

            deadline_str = (
                ticket.sla_deadline.strftime("%Y-%m-%d %H:%M UTC") if ticket.sla_deadline else "—"
            )

            escalation_note = (
                f"تنبيه آلي من النظام (SLA Breach Escalation):\n"
                f"تم تجاوز الموعد النهائي لاتفاقية مستوى الخدمة المحدد بـ ({deadline_str}).\n"
            )
            if old_priority != new_priority:
                escalation_note += (
                    f"تم تصعيد أولوية التذكرة تلقائياً من '{old_priority.value}' إلى '{new_priority.value}' "
                    f"لسرعة المعالجة والمتابعة الفورية."
                )
            else:
                escalation_note += "التذكرة في أعلى مستوى أولوية (طارئة جداً) وتتطلب تدخلاً فورياً."

            comment = TicketComment(
                ticket_id=ticket.id,
                user_id=None,
                content=escalation_note,
                is_internal=True,
            )
            db.add(comment)
            escalated_ticket_ids.append(ticket.id)

        auto_closed_ticket_ids = await self._auto_close_stale_resolved_tickets(db, now)

        if overdue_tickets or auto_closed_ticket_ids:
            await db.commit()
            for ticket in overdue_tickets:
                try:
                    await event_bus.publish(
                        CustomerEvent(
                            name=EventTypes.TICKET_SLA_BREACHED,
                            contact_id=ticket.contact_id,
                            actor_user_id=ticket.assigned_to_user_id,
                            payload={
                                "ticket_id": ticket.id,
                                "subject": ticket.subject,
                                "priority": ticket.priority.value,
                                "sla_deadline": ticket.sla_deadline.isoformat()
                                if ticket.sla_deadline
                                else None,
                            },
                        ),
                        db=db,
                    )
                except Exception as exc:
                    logger.warning("تعذر نشر حدث خرق الـ SLA للتذكرة %s: %s", ticket.id, exc)

        return {
            "breached_count": len(escalated_ticket_ids),
            "escalated_ticket_ids": escalated_ticket_ids,
            "auto_closed_count": len(auto_closed_ticket_ids),
            "auto_closed_ticket_ids": auto_closed_ticket_ids,
            "checked_at": now.isoformat(),
        }
