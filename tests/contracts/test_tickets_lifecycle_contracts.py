"""Contract tests for helpdesk ticket lifecycle, terminal states, and lazy-loading prevention."""

import glob
import os
import re
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import jinja2
import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.core.templates import templates
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus
from nexuscrm.modules.tickets.schemas import TicketCommentCreate
from nexuscrm.modules.tickets.service import PRIORITY_METADATA, STATUS_METADATA, ticket_service
from nexuscrm.modules.tickets.services.ticket_comments import TicketCommentService
from nexuscrm.modules.tickets.services.ticket_lifecycle import TicketLifecycleService

# =============================================================================
# FIXTURES
# =============================================================================


@pytest.fixture
def agent_client(client: AsyncClient, test_user: User) -> AsyncClient:
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
async def sample_contact(db_session: AsyncSession) -> Contact:
    contact = Contact(
        name=f"عميل تجريبي B05 {uuid.uuid4().hex[:6]}",
        email=f"contact_{uuid.uuid4().hex[:8]}@example.com",
        phone="0500000000",
        is_deleted=False,
    )
    db_session.add(contact)
    await db_session.flush()
    await db_session.refresh(contact)
    return contact


@pytest.fixture
async def sample_ticket(db_session: AsyncSession, sample_contact: Contact) -> Ticket:
    ticket = Ticket(
        subject="مشكلة تجريبية لـ B05",
        description="تفاصيل المشكلة للاختبار الجراحي",
        priority=TicketPriority.HIGH,
        status=TicketStatus.OPEN,
        contact_id=sample_contact.id,
        is_deleted=False,
        version_id=1,
    )
    db_session.add(ticket)
    await db_session.flush()
    await db_session.refresh(ticket)
    return ticket


# =============================================================================
# TIER 1: STRICT JINJA2 TEMPLATE RENDERING
# =============================================================================


def test_tier1_strict_jinja2_rendering_tickets_components():
    """التحقق من خلو قوالب التذاكر ولوحة الكانبان من أي متغيرات غير معرفة تحت StrictUndefined."""
    strict_env = jinja2.Environment(
        loader=templates.env.loader,
        undefined=jinja2.StrictUndefined,
        autoescape=True,
    )
    for name, func in templates.env.globals.items():
        strict_env.globals[name] = func
    for name, func in templates.env.filters.items():
        strict_env.filters[name] = func

    mock_user = User(
        id=1,
        email="agent@example.com",
        full_name="الدعم الفني",
        role=UserRole.AGENT,
        is_active=True,
    )
    mock_contact = Contact(
        id=10,
        name="شركة الأفق للتقنية",
        phone="0501234567",
        email="info@alofooq.sa",
        is_deleted=False,
    )
    # Contact doesn't have avatar_url or full_name column in DB, but template macro checks them
    mock_contact.avatar_url = None
    mock_contact.full_name = mock_contact.name

    mock_ticket = Ticket(
        id=501,
        subject="عطل في بوابة الدفع الإلكتروني",
        description="العميل يواجه خطأ 500 عند محاولة السداد",
        status=TicketStatus.OPEN,
        priority=TicketPriority.URGENT,
        contact_id=mock_contact.id,
        assigned_to_user_id=mock_user.id,
        is_deleted=False,
        version_id=1,
        sla_deadline=datetime.now(UTC) + timedelta(hours=3),
        created_at=datetime.now(UTC) - timedelta(hours=1),
        updated_at=datetime.now(UTC),
    )
    mock_ticket.contact = mock_contact
    mock_ticket.assigned_to = mock_user
    mock_ticket.comments = []

    mock_request = MagicMock()
    mock_request.url.path = "/tickets"
    mock_request.query_params = {}
    mock_request.headers = {}

    mock_service = MagicMock()
    mock_service.get_sla_status.return_value = {
        "label": "ضمن المهلة",
        "badge": "badge-info",
        "is_overdue": False,
        "text": "متبقي 3 ساعات",
        "remaining_seconds": 10800,
        "remaining_str": "3h",
    }

    context = {
        "request": mock_request,
        "current_user": mock_user,
        "ticket": mock_ticket,
        "ticket_id": mock_ticket.id,
        "tickets": [mock_ticket],
        "total_count": 1,
        "kpis": {
            "total_all": 1,
            "deleted_count": 0,
            "active_total": 1,
            "open_count": 1,
            "in_progress_count": 0,
            "pending_count": 0,
            "on_hold_count": 0,
            "resolved_count": 0,
            "closed_count": 0,
            "overdue_count": 0,
            "breached_count": 0,
            "sla_breached_count": 0,
            "urgent_active_count": 0,
            "urgent_count": 0,
        },
        "selected_status": None,
        "selected_priority": None,
        "selected_queue": "all",
        "search_query": "",
        "search": "",
        "query": "",
        "statuses": list(TicketStatus),
        "priorities": list(TicketPriority),
        "status_meta": STATUS_METADATA,
        "priority_meta": PRIORITY_METADATA,
        "ticket_service": mock_service,
        "page": 1,
        "limit": 25,
        "total_pages": 1,
        "start_item": 1,
        "end_item": 1,
        "has_prev": False,
        "has_next": False,
        "page_numbers": [1],
        "is_overdue": False,
        "view_deleted": False,
        "columns": [
            {
                "status": "open",
                "label": "جديدة",
                "badge": "badge-info",
                "dot_class": "bg-info",
                "text_class": "text-info",
                "count": 1,
                "tickets": [mock_ticket],
            }
        ],
        "old_col": {"status": "open", "count": 1},
        "new_col": {"status": "in_progress", "count": 1},
    }

    templates_to_test = [
        "tickets/partials/ticket_row.html",
        "tickets/partials/ticket_table.html",
        "tickets/partials/kanban_card.html",
        "tickets/partials/kanban_board.html",
        "tickets/partials/skip_reason_modal.html",
        "tickets/partials/ticket_move_oob.html",
    ]

    for tmpl_name in templates_to_test:
        tmpl = strict_env.get_template(tmpl_name)
        rendered = tmpl.render(context)
        assert len(rendered) > 0, f"Template {tmpl_name} rendered empty output"


# =============================================================================
# TIER 2: ZERO LAZY LOADING & SOFT-DELETE DISCIPLINE
# =============================================================================


@pytest.mark.asyncio
async def test_tier2_zero_lazy_loading_and_soft_delete(db_session: AsyncSession):
    """التحقق من تحميل العلاقات بالـ eager loading واستبعاد السجلات المحذوفة ناعماً."""
    test_contact = Contact(
        name="عميل اختبار التذاكر B05",
        email=f"b05_{uuid.uuid4().hex[:6]}@example.com",
        phone="0512345678",
    )
    db_session.add(test_contact)
    await db_session.flush()

    active_ticket = Ticket(
        subject="تذكرة نشطة للاختبار المعماري",
        status=TicketStatus.OPEN,
        priority=TicketPriority.MEDIUM,
        contact_id=test_contact.id,
        is_deleted=False,
    )
    deleted_ticket = Ticket(
        subject="تذكرة محذوفة للاختبار المعماري",
        status=TicketStatus.OPEN,
        priority=TicketPriority.LOW,
        contact_id=test_contact.id,
        is_deleted=True,
    )
    db_session.add_all([active_ticket, deleted_ticket])
    await db_session.commit()

    # فحص أن get_by_id الافتراضي لا يرجع المحذوفة ناعماً
    fetched_deleted = await ticket_service.repo.get_by_id(db_session, deleted_ticket.id)
    assert fetched_deleted is None, "get_by_id should exclude soft-deleted records"

    # فحص أن get_by_id يحمل العلاقات الضرورية مسبقاً (Zero Lazy Loading)
    fetched_active = await ticket_service.repo.get_by_id(db_session, active_ticket.id)
    assert fetched_active is not None
    # التحقق من أن العلاقات متاحة بدون استعلام إضافي
    assert fetched_active.contact.id == test_contact.id
    assert isinstance(fetched_active.comments, list)


# =============================================================================
# TIER 3: RULES 16, 17, 18, 22, 23, 24 & TERMINAL STATES
# =============================================================================


@pytest.mark.asyncio
async def test_tier3_rule_16_and_17_fake_pending_pause_requires_reason(
    agent_client: AsyncClient,
    sample_ticket: Ticket,
):
    """قاعدة 16 و 17: حظر تجميد التذكرة (Pending أو On-hold) بدون مبرر إلزامي."""
    # 1. محاولة التجميد بانتظار العميل بدون سبب -> 422
    resp_empty = await agent_client.patch(
        f"/tickets/{sample_ticket.id}/status",
        data={"status": "pending_customer", "pending_reason": ""},
    )
    assert resp_empty.status_code == 422
    assert "بدون ذكر السبب" in resp_empty.text or "بدون تسجيل سبب" in resp_empty.text

    # 2. محاولة التعليق On-hold بدون سبب -> 422
    resp_on_hold_empty = await agent_client.patch(
        f"/tickets/{sample_ticket.id}/status",
        data={"status": "on_hold", "pending_reason": "   "},
    )
    assert resp_on_hold_empty.status_code == 422

    # 3. تقديم سبب صحيح -> نجاح وتوثيق ملاحظة
    resp_valid = await agent_client.patch(
        f"/tickets/{sample_ticket.id}/status",
        data={"status": "pending_customer", "pending_reason": "بانتظار تزويدنا برقم الفاتورة"},
    )
    assert resp_valid.status_code == 200


@pytest.mark.asyncio
async def test_tier3_rule_18_customer_reply_reopens_to_open():
    """قاعدة 18: استلام رد العميل على تذكرة في حالة Pending أو On-hold أو Solved يعيد فتحها فوراً إلى Open."""
    mock_db = AsyncMock()
    mock_repo = AsyncMock()
    service = TicketCommentService(repo=mock_repo)

    # حالة 1: تذكرة بانتظار العميل (Pending)
    pending_ticket = Ticket(
        id=701,
        subject="تذكرة في انتظار العميل",
        status=TicketStatus.PENDING_CUSTOMER,
        priority=TicketPriority.MEDIUM,
        sla_paused_at=datetime.now(UTC) - timedelta(hours=2),
    )
    mock_repo.get_by_id = AsyncMock(return_value=pending_ticket)
    mock_repo.add_comment = AsyncMock()

    comment_in = TicketCommentCreate(content="تم إرسال الفاتورة المطلوبة", is_internal=False)
    await service.add_comment(db=mock_db, ticket_id=701, comment_in=comment_in, user_id=None)

    assert pending_ticket.status == TicketStatus.OPEN
    assert pending_ticket.sla_paused_at is None

    # حالة 2: تذكرة محلولة (Resolved)
    resolved_ticket = Ticket(
        id=702,
        subject="تذكرة محلولة سابقة",
        status=TicketStatus.RESOLVED,
        priority=TicketPriority.HIGH,
        resolved_at=datetime.now(UTC) - timedelta(days=1),
    )
    mock_repo.get_by_id = AsyncMock(return_value=resolved_ticket)
    await service.add_comment(
        db=mock_db,
        ticket_id=702,
        comment_in=TicketCommentCreate(content="المشكلة لا تزال مستمرة", is_internal=False),
        user_id=None,
    )

    assert resolved_ticket.status == TicketStatus.OPEN
    assert resolved_ticket.resolved_at is None


@pytest.mark.asyncio
async def test_tier3_rule_22_solved_requires_assignee():
    """قاعدة 22: حل تذكرة غير مسندة يقوم بإسنادها ذاتياً للفاعل، وفشل الحل إن لم يتوفر فاعل أو مسند."""
    mock_db = AsyncMock()
    mock_repo = AsyncMock()
    lifecycle = TicketLifecycleService(repo=mock_repo)

    unassigned_ticket = Ticket(
        id=801,
        subject="تذكرة بدون موظف",
        status=TicketStatus.OPEN,
        priority=TicketPriority.MEDIUM,
        assigned_to_user_id=None,
    )
    mock_repo.get_by_id = AsyncMock(return_value=unassigned_ticket)
    mock_repo.count_by_status = AsyncMock(return_value=1)

    actor_agent = User(id=42, email="resolver@example.com", role=UserRole.AGENT)

    # 1. النقل إلى RESOLVED بوجود الفاعل -> إسناد ذاتي
    await lifecycle.transition_ticket_status(
        db=mock_db,
        ticket_id=801,
        new_status=TicketStatus.RESOLVED,
        actor=actor_agent,
    )
    assert unassigned_ticket.assigned_to_user_id == 42
    assert unassigned_ticket.status == TicketStatus.RESOLVED

    # 2. النقل إلى RESOLVED بدون فاعل وبدون مسند -> رفض بـ 422
    unassigned_ticket.assigned_to_user_id = None
    with pytest.raises(HTTPException) as exc_info:
        await lifecycle.transition_ticket_status(
            db=mock_db,
            ticket_id=801,
            new_status=TicketStatus.RESOLVED,
            actor=None,
        )
    assert exc_info.value.status_code == 422


@pytest.mark.asyncio
async def test_tier3_rule_23_closed_state_restricted_to_admin(
    agent_client: AsyncClient, sample_ticket: Ticket
):
    """قاعدة 23: حظر تحويل التذكرة إلى مغلقة نهائياً (Closed) للموظف العادي وقصرها على المدراء."""
    # الموظف العادي يمنع من الإغلاق اليدوي (403)
    resp = await agent_client.patch(
        f"/tickets/{sample_ticket.id}/status",
        data={"status": "closed"},
    )
    assert resp.status_code == 403
    assert "الإغلاق النهائي للتذكرة يتم آلياً" in resp.text


@pytest.mark.asyncio
async def test_tier3_rule_24_closed_ticket_customer_reply_spawns_followup():
    """قاعدة 24: الرد على تذكرة مغلقة يفرخ تذكرة متابعة مرتبطة فوراً ولا يعيد فتح المغلقة."""
    mock_db = AsyncMock()
    mock_repo = AsyncMock()
    service = TicketCommentService(repo=mock_repo)

    closed_ticket = Ticket(
        id=901,
        subject="مشكلة إعداد الحساب",
        status=TicketStatus.CLOSED,
        priority=TicketPriority.MEDIUM,
        contact_id=15,
        deal_id=None,
        assigned_to_user_id=8,
    )
    mock_repo.get_by_id = AsyncMock(return_value=closed_ticket)
    mock_repo.add_comment = AsyncMock()

    comment_in = TicketCommentCreate(
        content="نحتاج إضافة صلاحيات أخرى على نفس التذكرة",
        is_internal=False,
    )
    await service.add_comment(
        db=mock_db,
        ticket_id=901,
        comment_in=comment_in,
        user_id=None,
    )

    # التحقق من إنشاء تذكرة فرعية وحفظ العلاقة
    assert mock_db.add.called
    created_followup = mock_db.add.call_args[0][0]
    assert isinstance(created_followup, Ticket)
    assert created_followup.parent_ticket_id == 901
    assert created_followup.status == TicketStatus.OPEN
    assert "متابعة:" in created_followup.subject
    # التذكرة الأصلية تبقى مغلقة
    assert closed_ticket.status == TicketStatus.CLOSED


def test_tier3_terminal_states_badge_immunity():
    """قاعدة الحالات النهائية: حظر ظهور الشارات الحمراء وأجراس الإنذار على التذاكر المحلولة والمغلقة."""
    # 1. تذكرة محلولة كانت قد خرقت مهلة الـ SLA
    resolved_late = Ticket(
        id=601,
        subject="تذكرة محلولة بتأخير تاريخي",
        status=TicketStatus.RESOLVED,
        priority=TicketPriority.URGENT,
        is_sla_breached=True,
        sla_deadline=datetime.now(UTC) - timedelta(hours=10),
        resolved_at=datetime.now(UTC) - timedelta(hours=2),
    )
    sla_info_res = ticket_service.get_sla_status(resolved_late)
    assert sla_info_res["is_overdue"] is False
    assert "badge-error" not in sla_info_res["badge"]
    assert "badge-ghost" in sla_info_res["badge"]

    # 2. تذكرة مغلقة نهائياً
    closed_ticket = Ticket(
        id=602,
        subject="تذكرة مغلقة ومؤرشفة",
        status=TicketStatus.CLOSED,
        priority=TicketPriority.HIGH,
        is_sla_breached=True,
    )
    sla_info_cls = ticket_service.get_sla_status(closed_ticket)
    assert sla_info_cls["is_overdue"] is False
    assert "badge-error" not in sla_info_cls["badge"]
    assert "badge-ghost" in sla_info_cls["badge"]


# =============================================================================
# TIER 4: UX CONTRACT, PURE SVG & DOUBLE-SUBMIT PROTECTION
# =============================================================================


def test_tier4_pure_svg_and_no_emojis_in_tickets_templates():
    """التحقق من حظر الرموز التعبيرية النصية واستخدام Pure SVG فقط في قوالب التذاكر."""
    emoji_regex = re.compile(
        r"[\U00010000-\U0010ffff]|[\u2600-\u27bf]|[\u2300-\u23ff]|[\u2b50-\u2b55]"
    )
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    tickets_template_dir = os.path.join(repo_root, "src", "nexuscrm", "templates", "tickets")
    template_files = glob.glob(os.path.join(tickets_template_dir, "**/*.html"), recursive=True)
    assert len(template_files) > 0, "No tickets templates found!"

    for filepath in template_files:
        with open(filepath, encoding="utf-8") as f:
            content = f.read()
            matches = emoji_regex.findall(content)
            assert not matches, f"Raw text emojis found in {filepath}: {matches}"


def test_tier4_double_submit_protection_on_ticket_form():
    """التحقق من وجود حماية النقر المزدوج hx-disabled-elt='this' على نموذج إنشاء التذاكر."""
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    modal_path = os.path.join(
        repo_root, "src", "nexuscrm", "templates", "tickets", "partials", "ticket_form_modal.html"
    )
    with open(modal_path, encoding="utf-8") as f:
        content = f.read()

    assert 'hx-disabled-elt="this"' in content, (
        "Submit button in ticket_form_modal.html lacks hx-disabled-elt='this'"
    )
