"""Contract tests for business-hours SLA engine, concurrency locks, and ARQ background workers."""

import glob
import os
import re
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import jinja2
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.market_parity_services import claim_next_guided_ticket
from nexuscrm.core.security import create_access_token
from nexuscrm.core.templates import templates
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus
from nexuscrm.modules.tickets.schemas import TicketCommentCreate
from nexuscrm.modules.tickets.service import PRIORITY_METADATA, STATUS_METADATA, ticket_service
from nexuscrm.modules.tickets.services.sla_engine import SLAEngineService
from nexuscrm.workers.tasks import check_sla_deadlines_task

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
        name=f"عميل اختبار SLA {uuid.uuid4().hex[:6]}",
        email=f"sla_{uuid.uuid4().hex[:8]}@example.com",
        phone="0501112233",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
        is_deleted=False,
    )
    db_session.add(contact)
    await db_session.flush()
    await db_session.refresh(contact)
    return contact


# =============================================================================
# TIER 1: STRICT JINJA2 TEMPLATE RENDERING
# =============================================================================


def test_tier1_strict_jinja2_rendering_sla_and_play_modals():
    """التحقق من خلو قوالب الـ SLA ونافذة التخطي والتلخيص من أي متغيرات مفقودة تحت StrictUndefined."""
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
        email="agent_sla@example.com",
        full_name="مهندس الدعم",
        role=UserRole.AGENT,
        is_active=True,
    )
    mock_contact = Contact(
        id=20,
        name="شركة التقنية المتقدمة",
        phone="0509998877",
        email="advanced@tech.sa",
        is_deleted=False,
    )
    mock_contact.avatar_url = None
    mock_contact.full_name = mock_contact.name

    mock_ticket = Ticket(
        id=888,
        subject="عطل في خادم الاتصال",
        description="توقف الخدمة بالكامل",
        status=TicketStatus.IN_PROGRESS,
        priority=TicketPriority.URGENT,
        contact_id=mock_contact.id,
        assigned_to_user_id=mock_user.id,
        is_deleted=False,
        version_id=1,
        sla_deadline=datetime.now(UTC) + timedelta(hours=2),
        created_at=datetime.now(UTC) - timedelta(hours=1),
        updated_at=datetime.now(UTC),
    )
    mock_ticket.contact = mock_contact
    mock_ticket.assigned_to = mock_user
    mock_ticket.comments = []

    mock_request = MagicMock()
    mock_request.url.path = "/tickets/888"
    mock_request.query_params = {}
    mock_request.headers = {}

    sla_info = ticket_service.get_sla_status(mock_ticket)

    context = {
        "request": mock_request,
        "current_user": mock_user,
        "ticket": mock_ticket,
        "ticket_id": mock_ticket.id,
        "users": [mock_user],
        "sla": sla_info,
        "resolution_duration": "1 ساعة",
        "first_response_duration": "15 دقيقة",
        "statuses": list(TicketStatus),
        "priorities": list(TicketPriority),
        "status_meta": STATUS_METADATA,
        "priority_meta": PRIORITY_METADATA,
        "ticket_service": ticket_service,
        "summary": {
            "core_problem": "توقف خادم الاتصال بالكامل",
            "actions_taken": "إعادة تشغيل الخدمة والتحقق من السجلات",
            "next_step": "مراقبة الأداء لمدة ساعتين وإبلاغ العميل",
            "source": "heuristic",
        },
    }

    templates_to_test = [
        "tickets/partials/skip_reason_modal.html",
        "tickets/partials/thread_summary.html",
        "tickets/partials/ticket_assignee_card.html",
        "tickets/partials/ticket_detail_modal.html",
    ]

    for tmpl_name in templates_to_test:
        tmpl = strict_env.get_template(tmpl_name)
        rendered = tmpl.render(context)
        assert len(rendered) > 0, f"Template {tmpl_name} rendered empty output"


# =============================================================================
# TIER 2: CONCURRENCY & SKIP LOCKED INVARIANTS
# =============================================================================


@pytest.mark.asyncio
async def test_tier2_play_mode_atomic_claim_and_skip_locked(
    db_session: AsyncSession,
    sample_contact: Contact,
):
    """التحقق من سحب التذاكر بقفل متشائم ذري SKIP LOCKED وترتيب الأولوية وموعد الاستحقاق."""
    agent1 = User(
        email=f"agent1_{uuid.uuid4().hex[:6]}@example.com",
        hashed_password="fake_hash",
        role=UserRole.AGENT,
        is_active=True,
    )
    agent2 = User(
        email=f"agent2_{uuid.uuid4().hex[:6]}@example.com",
        hashed_password="fake_hash",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add_all([agent1, agent2])
    await db_session.flush()

    # إنشاء تذكرتين: الأولى عادية والثانية طارئة
    ticket_normal = Ticket(
        subject="تذكرة عادية في الطابور",
        priority=TicketPriority.LOW,
        status=TicketStatus.OPEN,
        contact_id=sample_contact.id,
        sla_deadline=datetime.now(UTC) + timedelta(days=2),
    )
    ticket_urgent = Ticket(
        subject="تذكرة طارئة جداً",
        priority=TicketPriority.URGENT,
        status=TicketStatus.OPEN,
        contact_id=sample_contact.id,
        sla_deadline=datetime.now(UTC) + timedelta(hours=1),
    )
    db_session.add_all([ticket_normal, ticket_urgent])
    await db_session.flush()

    # الموظف الأول يجب أن يسحب التذكرة الطارئة أولاً
    claimed_1 = await claim_next_guided_ticket(db_session, agent1)
    assert claimed_1.id == ticket_urgent.id
    assert claimed_1.assigned_to_user_id == agent1.id
    assert claimed_1.status == TicketStatus.IN_PROGRESS

    # الموظف الثاني يسحب التذكرة المتبقية (لا يحدث تصادم بفضل SKIP LOCKED)
    claimed_2 = await claim_next_guided_ticket(db_session, agent2)
    assert claimed_2.id == ticket_normal.id
    assert claimed_2.assigned_to_user_id == agent2.id


@pytest.mark.asyncio
async def test_tier2_soft_deleted_tickets_excluded_from_play_and_sla(
    db_session: AsyncSession,
    sample_contact: Contact,
):
    """التحقق من استبعاد التذاكر المحذوفة ناعماً تماماً من طابور Play Mode ومهمة فحص الـ SLA."""
    agent = User(
        email=f"agent_{uuid.uuid4().hex[:6]}@test.com",
        hashed_password="fake_hash",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add(agent)
    await db_session.flush()

    # تذكرة محذوفة ناعماً ومتأخرة
    deleted_ticket = Ticket(
        subject="تذكرة محذوفة لا تسحب أبداً",
        priority=TicketPriority.URGENT,
        status=TicketStatus.OPEN,
        contact_id=sample_contact.id,
        sla_deadline=datetime.now(UTC) - timedelta(hours=5),
        is_sla_breached=False,
        is_deleted=True,
    )
    db_session.add(deleted_ticket)
    await db_session.commit()

    # 1. طابور Play Mode يتجاهلها
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        await claim_next_guided_ticket(db_session, agent)
    assert exc_info.value.status_code == 404

    # 2. مهمة فحص الـ SLA تتجاهلها
    result = await ticket_service.check_and_escalate_sla_breaches(db_session)
    assert deleted_ticket.id not in result["escalated_ticket_ids"]


# =============================================================================
# TIER 3: RULES 10, 11, 13, 14, 15, 19, 20, 21, 25 & WORKERS
# =============================================================================


@pytest.mark.asyncio
async def test_tier3_rule_10_play_mode_rbac_blocks_root_and_viewer(
    agent_client: AsyncClient,
    db_session: AsyncSession,
    sample_contact: Contact,
):
    """قاعدة 10: حظر صريح لسحب تذاكر التشغيل لحسابات السيادة ROOT والمراقب VIEWER."""
    root_user = User(
        email=f"root_{uuid.uuid4().hex[:6]}@nexuscrm.com",
        hashed_password="fake_hash",
        role=UserRole.ROOT,
        is_active=True,
    )
    viewer_user = User(
        email=f"viewer_{uuid.uuid4().hex[:6]}@nexuscrm.com",
        hashed_password="fake_hash",
        role=UserRole.VIEWER,
        is_active=True,
    )
    db_session.add_all([root_user, viewer_user])
    await db_session.flush()

    from fastapi import HTTPException

    # ROOT محظور
    with pytest.raises(HTTPException) as exc_root:
        await claim_next_guided_ticket(db_session, root_user)
    assert exc_root.value.status_code == 403

    # VIEWER محظور
    with pytest.raises(HTTPException) as exc_viewer:
        await claim_next_guided_ticket(db_session, viewer_user)
    assert exc_viewer.value.status_code == 403


@pytest.mark.asyncio
async def test_tier3_rule_11_skip_guided_ticket_requires_reason(
    agent_client: AsyncClient,
    db_session: AsyncSession,
    sample_contact: Contact,
):
    """قاعدة 11: تخطي التذكرة في الوضع الموجه يتطلب مبرراً إجبارياً وتوثيقه كملاحظة داخلية."""
    ticket = Ticket(
        subject="تذكرة للتخطي في الوضع الموجه",
        priority=TicketPriority.HIGH,
        status=TicketStatus.OPEN,
        contact_id=sample_contact.id,
    )
    db_session.add(ticket)
    await db_session.commit()

    # 1. التخطي بدون سبب -> 422
    resp_empty = await agent_client.post(
        f"/tickets/{ticket.id}/skip-guided",
        data={"reason": ""},
    )
    assert resp_empty.status_code == 422
    assert "يلزم توضيح مبرر تخطي التذكرة" in resp_empty.text

    # 2. التخطي بمبرر صحيح -> نجاح وتحرير التذكرة
    resp_valid = await agent_client.post(
        f"/tickets/{ticket.id}/skip-guided",
        data={"reason": "خارج نطاق التخصص الفني للموظف", "skip_notes": "تحتاج تدخل مهندس شبكات"},
    )
    assert resp_valid.status_code == 200

    # التحقق من إضافة الملاحظة الداخلية بدون إيموجي نصية
    refreshed_ticket = await ticket_service.get_ticket(db_session, ticket.id)
    assert refreshed_ticket.assigned_to_user_id is None
    comments = refreshed_ticket.comments
    assert len(comments) > 0
    assert any("[تخطي في الوضع الموجه]" in c.content for c in comments)


def test_tier3_rule_13_sla_suppressed_if_no_priority_or_deadline():
    """قاعدة 13: إخفاء مؤقت الـ SLA وشاراته تماماً عند غياب الأولوية أو الموعد النهائي."""
    ticket = Ticket(
        id=301,
        subject="تذكرة بلا أولوية أو مهلة",
        status=TicketStatus.OPEN,
        priority=None,
        sla_deadline=None,
    )
    sla_info = SLAEngineService.get_sla_status(ticket)
    assert sla_info["text"] == "—"
    assert sla_info["is_overdue"] is False
    assert "badge-ghost" in sla_info["badge"]


@pytest.mark.asyncio
async def test_tier3_rule_14_internal_notes_do_not_count_as_first_response(
    db_session: AsyncSession,
    sample_contact: Contact,
    test_user: User,
):
    """قاعدة 14: الملاحظات الداخلية السرية لا تُوقف عداد أول استجابة (First Response)."""
    ticket = Ticket(
        subject="تذكرة لاختبار الرد الأول",
        priority=TicketPriority.MEDIUM,
        status=TicketStatus.OPEN,
        contact_id=sample_contact.id,
        first_responded_at=None,
    )
    db_session.add(ticket)
    await db_session.commit()

    # 1. إضافة ملاحظة داخلية سرية
    await ticket_service.add_comment(
        db=db_session,
        ticket_id=ticket.id,
        comment_in=TicketCommentCreate(content="ملاحظة داخلية بين الزملاء", is_internal=True),
        user_id=test_user.id,
    )
    refreshed = await ticket_service.get_ticket(db_session, ticket.id)
    assert refreshed.first_responded_at is None, "Internal note must NOT trigger first_responded_at"

    # 2. إضافة رد عام للعميل
    await ticket_service.add_comment(
        db=db_session,
        ticket_id=ticket.id,
        comment_in=TicketCommentCreate(content="مرحباً بك، نحن نعمل على طلبك", is_internal=False),
        user_id=test_user.id,
    )
    refreshed_after_public = await ticket_service.get_ticket(db_session, ticket.id)
    assert refreshed_after_public.first_responded_at is not None, (
        "Public reply MUST record first_responded_at"
    )


def test_tier3_rule_19_anti_whitewashing_breach_locks():
    """قاعدة 19: ثبات شارة الاختراق للـ SLA وعدم تبييضها أو محوها بعد وقوع الخرق."""
    ticket = Ticket(
        id=401,
        subject="تذكرة مخترقة للـ SLA",
        status=TicketStatus.IN_PROGRESS,
        priority=TicketPriority.URGENT,
        is_sla_breached=True,
        sla_deadline=datetime.now(UTC) - timedelta(hours=3),
    )
    sla_info = SLAEngineService.get_sla_status(ticket)
    assert sla_info["is_overdue"] is True
    assert "badge-error" in sla_info["badge"]


def test_tier3_rule_20_and_21_business_hours_and_rounding():
    """قاعدة 20 و 21: التقريب الدقيق (أقل من ساعتين بالدقائق وما زاد بالساعات) واستبعاد عطلات نهاية الأسبوع."""
    # 1. التقريب: 75 دقيقة تظهر بالدقائق الصريحة
    ticket_75m = Ticket(
        id=501,
        subject="تذكرة متبقي 75 دقيقة",
        status=TicketStatus.OPEN,
        priority=TicketPriority.HIGH,
        sla_deadline=datetime.now(UTC) + timedelta(minutes=75),
    )
    sla_75m = SLAEngineService.get_sla_status(ticket_75m)
    assert "75 دقيقة" in sla_75m["text"] or "74 دقيقة" in sla_75m["text"]

    # 2. التقريب: 5 ساعات تظهر بالساعات
    ticket_5h = Ticket(
        id=502,
        subject="تذكرة متبقي 5 ساعات",
        status=TicketStatus.OPEN,
        priority=TicketPriority.MEDIUM,
        sla_deadline=datetime.now(UTC) + timedelta(hours=5),
    )
    sla_5h = SLAEngineService.get_sla_status(ticket_5h)
    assert "5 ساعة" in sla_5h["text"]

    # 3. ساعات العمل: تخطي عطلة نهاية الأسبوع (الجمعة 4 والسبت 5)
    thursday_4pm = datetime(2026, 10, 15, 16, 0, 0, tzinfo=UTC)  # خميس 16:00
    deadline = SLAEngineService.calculate_business_sla_deadline(
        priority=TicketPriority.URGENT,  # 4 ساعات عمل
        from_time=thursday_4pm,
    )
    # 1 ساعة يوم الخميس (16:00 - 17:00)، وتخطي الجمعة والسبت، و 3 ساعات يوم الأحد (09:00 - 12:00)
    assert deadline.weekday() == 6  # الأحد
    assert deadline.hour == 12


@pytest.mark.asyncio
async def test_tier3_arq_cron_sla_task_escalates_breached_tickets(
    db_session: AsyncSession,
    sample_contact: Contact,
):
    """التحقق من مهمة الخلفية ARQ: تصعيد أولوية التذاكر المتأخرة وتدوين ملاحظة نظامية آلية."""
    overdue_ticket = Ticket(
        subject="تذكرة متأخرة تنتظر التصعيد",
        priority=TicketPriority.MEDIUM,
        status=TicketStatus.OPEN,
        contact_id=sample_contact.id,
        sla_deadline=datetime.now(UTC) - timedelta(hours=2),
        is_sla_breached=False,
    )
    db_session.add(overdue_ticket)
    await db_session.commit()

    # تشغيل مهمة الخلفية
    mock_session_factory = MagicMock()
    mock_session_factory.return_value.__aenter__.return_value = db_session
    mock_session_factory.return_value.__aexit__.return_value = None

    result = await check_sla_deadlines_task({"session_factory": mock_session_factory})
    assert result["breached_count"] >= 1
    assert overdue_ticket.id in result["escalated_ticket_ids"]

    # التحقق من تصعيد الأولوية من MEDIUM إلى HIGH وتوثيق الملاحظة
    refreshed = await ticket_service.get_ticket(db_session, overdue_ticket.id)
    assert refreshed.is_sla_breached is True
    assert refreshed.priority == TicketPriority.HIGH
    assert len(refreshed.comments) > 0
    assert "SLA Breach Escalation" in refreshed.comments[-1].content


# =============================================================================
# TIER 4: UX CONTRACT & PURE SVG ONLY
# =============================================================================


def test_tier4_zero_raw_unicode_emojis_in_system_notes_and_templates():
    """التحقق من حظر الرموز التعبيرية النصية تماماً في قوالب التذاكر وملاحظات النظام المكتوبة في الكود."""
    emoji_regex = re.compile(
        r"[\U00010000-\U0010ffff]|[\u2600-\u27bf]|[\u2300-\u23ff]|[\u2b50-\u2b55]"
    )

    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

    # 1. فحص ملف الراوتر
    router_path = os.path.join(repo_root, "src", "nexuscrm", "modules", "tickets", "router.py")
    with open(router_path, encoding="utf-8") as f:
        router_content = f.read()
        matches = emoji_regex.findall(router_content)
        assert not matches, f"Raw emojis found in tickets/router.py: {matches}"

    # 2. فحص قوالب التذاكر
    template_dir = os.path.join(repo_root, "src", "nexuscrm", "templates", "tickets")
    for html_file in glob.glob(os.path.join(template_dir, "**/*.html"), recursive=True):
        with open(html_file, encoding="utf-8") as f:
            matches = emoji_regex.findall(f.read())
            assert not matches, f"Raw emojis found in {html_file}: {matches}"
