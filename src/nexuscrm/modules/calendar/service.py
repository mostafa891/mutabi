"""
iCalendar RFC 5545 (.ics) feed generation service.
Exports upcoming deal follow-ups (next_action_at) and SLA ticket deadlines
for mobile calendar apps (Google Calendar / Apple Calendar / Outlook).
"""

import hashlib
import hmac
import logging
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from nexuscrm.core.config import settings
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import Ticket, TicketStatus

logger = logging.getLogger(__name__)


def _get_org_tz() -> ZoneInfo:
    """Return the organization's configured timezone with safe fallback to UTC."""
    try:
        return ZoneInfo(settings.APP_TIMEZONE)
    except (ZoneInfoNotFoundError, Exception):
        return ZoneInfo("UTC")


def _get_calendar_secret() -> str:
    """Return the signing secret for calendar tokens without any weak default fallback."""
    secret = settings.SECRET_KEY
    if not secret:
        raise RuntimeError("SECRET_KEY غير مهيأ لتوليد والتحقق من رموز التقويم.")
    return secret


def generate_calendar_token(user_id: int, email: str, token_version: int = 1) -> str:
    """
    Generate a deterministic, signed 32-character calendar access token:
    - First 8 hex chars encode user_id for O(1) lookup.
    - Remaining 24 hex chars are an HMAC-SHA256 signature bound to token_version.
    """
    secret = _get_calendar_secret()
    uid_hex = f"{user_id:08x}"
    raw = f"{user_id}:{email.strip().lower()}:{token_version}:{secret}"
    sig = hmac.new(secret.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return f"{uid_hex}{sig}"


def _verify_calendar_token(user: User, token: str) -> bool:
    """Perform constant-time verification of a calendar token, invalidating upon token_version rotation."""
    secret = _get_calendar_secret()
    ver = getattr(user, "token_version", 1) or 1
    expected_token = generate_calendar_token(user.id, user.email, token_version=ver)
    if hmac.compare_digest(token, expected_token):
        return True
    # التوافقية القديمة للرموز الصادرة قبل ربط إصدار التوكن (تصلح فقط إذا كان الإصدار الحالي 1)
    if ver == 1:
        legacy_raw = f"{user.id}:{user.email.strip().lower()}:{secret}"
        legacy_sig = hmac.new(
            secret.encode("utf-8"), legacy_raw.encode("utf-8"), hashlib.sha256
        ).hexdigest()[:24]
        legacy_token = f"{user.id:08x}{legacy_sig}"
        return hmac.compare_digest(token, legacy_token)
    return False


def format_ics_datetime(dt: datetime) -> str:
    """Format a datetime object into standard RFC 5545 format (YYYYMMDDTHHMMSSZ) using local org timezone awareness."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_get_org_tz())
    utc_dt = dt.astimezone(UTC)
    return utc_dt.strftime("%Y%m%dT%H%M%SZ")


def fold_ics_line(line: str, max_octets: int = 75) -> str:
    """Fold long lines per RFC 5545 (75 UTF-8 octets max) without splitting multi-byte characters."""
    if len(line.encode("utf-8")) <= max_octets:
        return line

    chunks: list[str] = []
    remaining = line
    first_line = True

    while remaining:
        budget = max_octets if first_line else max_octets - 1
        encoded = remaining.encode("utf-8")
        if len(encoded) <= budget:
            chunks.append(remaining if first_line else f" {remaining}")
            break

        byte_count = 0
        split_idx = 0
        last_space_idx = -1
        for idx, ch in enumerate(remaining):
            ch_bytes = len(ch.encode("utf-8"))
            if byte_count + ch_bytes > budget:
                break
            byte_count += ch_bytes
            split_idx = idx + 1
            if ch == " ":
                last_space_idx = idx

        if last_space_idx > 0:
            split_idx = last_space_idx
        elif split_idx == 0:
            split_idx = 1

        part = remaining[:split_idx]
        chunks.append(part if first_line else f" {part}")
        remaining = remaining[split_idx:]
        first_line = False

    return "\r\n".join(chunks)


def escape_ics_text(text: str | None) -> str:
    """Escape commas, semicolons, backslashes, and newlines according to iCalendar rules."""
    if not text:
        return ""
    clean = text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    clean = clean.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")
    return clean


class CalendarFeedService:
    """Service for managing staff calendar feeds and follow-up events."""

    async def get_user_by_token(self, db: AsyncSession, token: str) -> User | None:
        """
        Verify an access token and fetch the matching user in strictly O(1) time:
        - Validate token format (32 hex chars) and INT32 bounds to prevent overflow.
        - Query the user row directly by primary key without scanning the users table.
        - Verify HMAC signature via hmac.compare_digest to prevent timing attacks.
        """
        if not token or len(token) != 32:
            return None

        try:
            bytes.fromhex(token)
            user_id = int(token[:8], 16)
        except ValueError:
            return None

        if user_id < 1 or user_id > 2_147_483_647:
            return None

        stmt = select(User).where(User.id == user_id, User.is_active.is_(True))
        res = await db.execute(stmt)
        user = res.scalar_one_or_none()
        if user and _verify_calendar_token(user, token):
            return user
        return None

    async def generate_ics_feed(self, db: AsyncSession, user: User) -> str:
        """
        Generate a complete RFC 5545 .ics feed containing:
        1. Upcoming deal follow-up schedules (next_action_at).
        2. Critical support ticket SLA deadlines.
        """
        now = datetime.now(UTC)
        window_start = now - timedelta(days=30)
        window_end = now + timedelta(days=365)
        naive_now = now.replace(tzinfo=None)
        deal_window_start = naive_now - timedelta(days=31)
        deal_window_end = naive_now + timedelta(days=366)
        is_privileged = user.role in (UserRole.ROOT, UserRole.ADMIN)

        # 1. استعلام صفقات المتابعة المفتوحة (next_action_at عمود DateTime بدون منطقة زمنية)
        deal_stmt = (
            select(Deal)
            .options(selectinload(Deal.contact.and_(Contact.is_deleted.is_(False))))
            .where(
                Deal.is_deleted.is_(False),
                Deal.stage.notin_([ContactStage.WON, ContactStage.LOST]),
                Deal.next_action_at.is_not(None),
                Deal.next_action_at >= deal_window_start,
                Deal.next_action_at <= deal_window_end,
            )
            .order_by(Deal.next_action_at.asc())
            .limit(250)
        )
        if not is_privileged:
            deal_stmt = deal_stmt.where(Deal.assigned_to_user_id == user.id)

        deal_res = await db.execute(deal_stmt)
        deals = deal_res.scalars().all()

        # 2. استعلام تذاكر الـ SLA المفتوحة ضمن نافذة زمنية محكومة
        ticket_stmt = (
            select(Ticket)
            .options(selectinload(Ticket.contact.and_(Contact.is_deleted.is_(False))))
            .where(
                Ticket.is_deleted.is_(False),
                Ticket.status.notin_([TicketStatus.RESOLVED, TicketStatus.CLOSED]),
                Ticket.sla_deadline.is_not(None),
                Ticket.sla_deadline >= window_start,
                Ticket.sla_deadline <= window_end,
            )
            .order_by(Ticket.sla_deadline.asc())
            .limit(250)
        )
        if not is_privileged:
            ticket_stmt = ticket_stmt.where(Ticket.assigned_to_user_id == user.id)

        ticket_res = await db.execute(ticket_stmt)
        tickets = ticket_res.scalars().all()

        # صياغة محتوى التقويم القياسي
        lines = [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Mutabi//Enterprise Activity Calendar//AR",
            "CALSCALE:GREGORIAN",
            "METHOD:PUBLISH",
            f"X-WR-CALNAME:مُتابِع - جدول متابعات {escape_ics_text(user.full_name or user.email)}",
            "X-WR-TIMEZONE:UTC",
        ]

        now_str = format_ics_datetime(now)

        # أحداث الصفقات
        for d in deals:
            if not d.next_action_at:
                continue
            start_str = format_ics_datetime(d.next_action_at)
            end_str = format_ics_datetime(d.next_action_at + timedelta(hours=1))
            ref = d.reference_id or f"DL-{d.id}"
            client_name = (
                d.contact.name
                if d.contact and not getattr(d.contact, "is_deleted", False)
                else "عميل محتمل"
            )
            summary = f"متابعة صفقة: {d.title} [{ref}]"
            desc = (
                f"متابعة مبيعات مجدولة مع العميل: {client_name}\n"
                f"قيمة الصفقة: {d.value or 0:,.2f} {d.currency or 'SAR'}\n"
                f"المرحلة: {d.stage.value if hasattr(d.stage, 'value') else d.stage}"
            )

            lines.extend(
                [
                    "BEGIN:VEVENT",
                    f"UID:deal-followup-{d.id}@nexuscrm",
                    f"DTSTAMP:{now_str}",
                    f"DTSTART:{start_str}",
                    f"DTEND:{end_str}",
                    f"SUMMARY:{escape_ics_text(summary)}",
                    f"DESCRIPTION:{escape_ics_text(desc)}",
                    "STATUS:CONFIRMED",
                    "END:VEVENT",
                ]
            )

        # أحداث تذاكر الدعم
        for t in tickets:
            if not t.sla_deadline:
                continue
            start_str = format_ics_datetime(t.sla_deadline)
            end_str = format_ics_datetime(t.sla_deadline + timedelta(minutes=30))
            client_name = (
                t.contact.name
                if t.contact and not getattr(t.contact, "is_deleted", False)
                else "عميل"
            )
            summary = f"موعد SLA تذكرة #{t.id}: {t.subject}"
            desc = (
                f"تذكرة دعم فني ذات أولوية: {t.priority.value if hasattr(t.priority, 'value') else t.priority}\n"
                f"العميل: {client_name}\n"
                f"الحالة: {t.status.value if hasattr(t.status, 'value') else t.status}"
            )

            lines.extend(
                [
                    "BEGIN:VEVENT",
                    f"UID:ticket-sla-{t.id}@nexuscrm",
                    f"DTSTAMP:{now_str}",
                    f"DTSTART:{start_str}",
                    f"DTEND:{end_str}",
                    f"SUMMARY:{escape_ics_text(summary)}",
                    f"DESCRIPTION:{escape_ics_text(desc)}",
                    "STATUS:CONFIRMED",
                    "END:VEVENT",
                ]
            )

        lines.append("END:VCALENDAR")
        folded_lines = [fold_ics_line(line) for line in lines]
        return "\r\n".join(folded_lines) + "\r\n"

    async def get_calendar_events(
        self, db: AsyncSession, user: User
    ) -> tuple[list[Deal], list[Ticket]]:
        """Fetch open follow-up deals and open support tickets for calendar UI display."""
        is_privileged = user.role in (UserRole.ROOT, UserRole.ADMIN)

        deal_stmt = (
            select(Deal)
            .options(selectinload(Deal.contact.and_(Contact.is_deleted.is_(False))))
            .where(
                Deal.is_deleted.is_(False),
                Deal.stage.notin_([ContactStage.WON, ContactStage.LOST]),
                Deal.next_action_at.is_not(None),
            )
            .order_by(Deal.next_action_at.asc())
            .limit(250)
        )
        if not is_privileged:
            deal_stmt = deal_stmt.where(Deal.assigned_to_user_id == user.id)

        deal_res = await db.execute(deal_stmt)
        deals = list(deal_res.scalars().all())

        ticket_stmt = (
            select(Ticket)
            .options(selectinload(Ticket.contact.and_(Contact.is_deleted.is_(False))))
            .where(
                Ticket.is_deleted.is_(False),
                Ticket.status.notin_([TicketStatus.RESOLVED, TicketStatus.CLOSED]),
                Ticket.sla_deadline.is_not(None),
            )
            .order_by(Ticket.sla_deadline.asc())
            .limit(250)
        )
        if not is_privileged:
            ticket_stmt = ticket_stmt.where(Ticket.assigned_to_user_id == user.id)

        ticket_res = await db.execute(ticket_stmt)
        tickets = list(ticket_res.scalars().all())

        return deals, tickets


calendar_service = CalendarFeedService()
