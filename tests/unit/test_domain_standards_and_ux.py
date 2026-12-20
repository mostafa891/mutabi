from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, EmailStr, Field

from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import ContactStage
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.pipeline.services.deal_lifecycle import DealLifecycleService
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus
from nexuscrm.modules.tickets.services.sla_engine import SLAEngineService

# -----------------------------------------------------------------------------
# 1. اختبارات إخماد الإنذارات الشبحية (Zombie Alerts Suppression)
# -----------------------------------------------------------------------------


def test_deal_is_rotting_suppressed_on_won_and_lost():
    """التحقق من أن الصفقات المنتهية بالفوز أو الخسارة لا تعتبر راكدة مهما طالت مدتها."""
    old_date = datetime.now(UTC) - timedelta(days=120)

    won_deal = Deal(
        id=1,
        title="صفقة فائزة",
        stage=ContactStage.WON,
        value=Decimal("100000.00"),
        created_at=old_date,
        updated_at=old_date,
        stage_entered_at=old_date,
        next_action_at=old_date,
    )
    assert won_deal.is_rotting is False

    lost_deal = Deal(
        id=2,
        title="صفقة خاسرة",
        stage=ContactStage.LOST,
        value=Decimal("50000.00"),
        created_at=old_date,
        updated_at=old_date,
        stage_entered_at=old_date,
        next_action_at=old_date,
        lost_reason="الميزانية غير كافية",
    )
    assert lost_deal.is_rotting is False


def test_resolved_ticket_sla_is_never_overdue():
    """التحقق من أن التذكرة المحلولة لا تظهر كمتأخرة نشطة حتى لو كانت قد خرقت الـ SLA سابقاً."""
    resolved_ticket = Ticket(
        id=101,
        subject="مشكلة تم حلها",
        status=TicketStatus.RESOLVED,
        priority=TicketPriority.URGENT,
        is_sla_breached=True,
        sla_deadline=datetime.now(UTC) - timedelta(hours=5),
        resolved_at=datetime.now(UTC) - timedelta(hours=1),
    )
    sla_info = SLAEngineService.get_sla_status(resolved_ticket)
    assert sla_info["is_overdue"] is False
    assert "badge-ghost" in sla_info["badge"]


def test_closed_ticket_sla_is_never_overdue():
    """التحقق من أن التذكرة المغلقة نهائياً تكون منتهية وبدون أي إنذار خرق."""
    closed_ticket = Ticket(
        id=102,
        subject="تذكرة مغلقة نهائياً",
        status=TicketStatus.CLOSED,
        priority=TicketPriority.HIGH,
        is_sla_breached=True,
    )
    sla_info = SLAEngineService.get_sla_status(closed_ticket)
    assert sla_info["is_overdue"] is False
    assert "badge-ghost" in sla_info["badge"]


# -----------------------------------------------------------------------------
# 2. اختبارات معالج أخطاء التحقق والتوجيه التجاري (Zero Jargon Validation)
# -----------------------------------------------------------------------------


class SampleValidationModel(BaseModel):
    name: str = Field(min_length=3)
    email: EmailStr
    value: Decimal = Field(gt=0)


@pytest.mark.asyncio
async def test_request_validation_error_handler_arabic_translation():
    """التحقق من ترجمة أخطاء التحقق إلى رسائل عربية مهنية خالية من الرطانة التقنية."""
    from nexuscrm.main import custom_validation_exception_handler

    # محاكاة خطأ تحقق Pydantic
    try:
        SampleValidationModel(name="A", email="invalid-email", value=Decimal("-10.00"))
    except Exception as exc:
        pydantic_err = exc

    # بناء كائن RequestValidationError
    val_exc = RequestValidationError(errors=pydantic_err.errors())

    # 1. محاكاة طلب HTMX
    request_htmx = MagicMock(spec=Request)
    request_htmx.headers = {"HX-Request": "true"}
    request_htmx.url.path = "/contacts"

    response = await custom_validation_exception_handler(request_htmx, val_exc)
    assert response.status_code == 422
    assert "HX-Trigger" in response.headers
    # التأكد من خلو الرسالة من [object Object]
    assert "[object Object]" not in response.headers["HX-Trigger"]


# -----------------------------------------------------------------------------
# 3. اختبارات الخط الزمني الموحد للعميل (Unified Activity Timeline Trail)
# -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_deal_stage_change_auto_logs_timeline_interaction():
    """التحقق من أن تغيير مرحلة الصفقة ينشئ تلقائياً تفاعلاً مرئياً في خط التايم لاين للعميل."""
    mock_db = AsyncMock()
    service = DealLifecycleService()

    mock_deal = MagicMock(spec=Deal)
    mock_deal.id = 55
    mock_deal.title = "تجهيز خوادم سحابية"
    mock_deal.contact_id = 99
    mock_deal.stage = ContactStage.QUALIFIED
    mock_deal.value = Decimal("250000.00")
    mock_deal.currency = "SAR"
    mock_deal.probability = 40
    mock_deal.assigned_to_user_id = 1
    mock_deal.lost_reason = None
    mock_deal.stage_entered_at = datetime.now(UTC) - timedelta(days=2)

    service.deal_repo = MagicMock()
    service.deal_repo.get_by_id_for_update = AsyncMock(return_value=mock_deal)
    service.deal_repo.update = AsyncMock()
    service._sync_contact_stage_on_deal_change = AsyncMock()
    service.get_deal = AsyncMock(return_value=mock_deal)

    actor = User(id=7, full_name="سارة أحمد", email="sara@example.com", role=UserRole.AGENT)

    with patch("nexuscrm.core.event_bus.event_bus.publish", new_callable=AsyncMock):
        await service.update_stage(
            db=mock_db,
            deal_id=55,
            new_stage=ContactStage.PROPOSAL,
            actor=actor,
        )

    # التحقق من استدعاء db.add بكائن Interaction
    added_objects = [call.args[0] for call in mock_db.add.call_args_list if call.args]
    from nexuscrm.modules.interactions.models import Interaction

    timeline_records = [obj for obj in added_objects if isinstance(obj, Interaction)]
    assert len(timeline_records) >= 1
    rec = timeline_records[0]
    assert rec.contact_id == 99
    assert rec.user_id == 7
    assert "سارة أحمد" in rec.raw_text
    assert "PROPOSAL" in rec.raw_text or "proposal" in rec.raw_text.lower()
    assert rec.extracted_json.get("system_event") == "deal_stage_changed"


# -----------------------------------------------------------------------------
# 4. اختبارات الترتيب التجاري الذكي (Business-First Default Sorting Clauses)
# -----------------------------------------------------------------------------


def test_ticket_repository_sorting_logic_inspect():
    """التحقق من أن استعلام تذاكر الدعم يضع التذاكر المنتهية في القاع ويصعد العاجلة والمخترقة للقمة."""
    from nexuscrm.modules.tickets.repository import TicketRepository
    from nexuscrm.modules.tickets.schemas import TicketFilter

    repo = TicketRepository()
    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    mock_result.scalar_one_or_none.return_value = 0
    mock_db.execute.return_value = mock_result

    # استدعاء دالة البحث
    import asyncio

    filters = TicketFilter(skip=0, limit=10)
    asyncio.run(repo.search_tickets(mock_db, filters))

    # فحص تعبير الاستعلام الذي تم تمريره لـ db.execute
    executed_stmt = mock_db.execute.call_args_list[-1].args[0]
    sql_str = str(executed_stmt)

    # التحقق من وجود منطق CASE للفرز التجاري
    assert "CASE" in sql_str.upper()
    assert "tickets.sla_deadline" in sql_str
    assert "tickets.updated_at" in sql_str


def test_contact_repository_default_sorting_uses_updated_at():
    """التحقق من أن استعلام العملاء الافتراضي يعتمد على updated_at الأحدث نشاطاً بدلاً من id المجرد."""
    from nexuscrm.modules.contacts.repository import ContactRepository

    repo = ContactRepository()
    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.all.return_value = []
    mock_result.scalar.return_value = 0
    mock_db.execute.return_value = mock_result

    import asyncio

    asyncio.run(repo.search(mock_db, skip=0, limit=10))

    executed_stmt = mock_db.execute.call_args_list[-1].args[0]
    sql_str = str(executed_stmt)

    # التحقق من أن الترتيب يفرز بـ updated_at
    assert "contacts.updated_at" in sql_str


def test_pipeline_deals_default_sorting_suppresses_closed():
    """التحقق من أن فرز صفقات القائمة يعزل الصفقات الفائزة والخاسرة في الأسفل افتراضياً."""
    from nexuscrm.modules.pipeline.repository import DealRepository

    repo = DealRepository()
    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    mock_result.scalar.return_value = 0
    mock_db.execute.return_value = mock_result

    import asyncio

    asyncio.run(repo.search_deals_table(mock_db, page=1, limit=10))

    executed_stmt = mock_db.execute.call_args_list[-1].args[0]
    sql_str = str(executed_stmt)

    # التحقق من وجود CASE لتمييز won و lost
    assert "CASE" in sql_str.upper()
    assert "deals.stage" in sql_str
    assert "deals.created_at" in sql_str


# -----------------------------------------------------------------------------
# 5. اختبارات الخصائص المساعدة للتذاكر وطابور الوكلاء الذكي وحوكمة الصفقات
# -----------------------------------------------------------------------------


def test_ticket_safe_properties_and_due_date_synonym():
    """التحقق من الخصائص المساعدة للتذكرة والتوافقية مع due_date ومقارنة date/datetime الآمنة."""

    now = datetime.now(UTC)
    active_tck = Ticket(
        id=201,
        subject="تذكرة عاجلة",
        status=TicketStatus.OPEN,
        priority=TicketPriority.URGENT,
        sla_deadline=now - timedelta(hours=2),
    )
    assert active_tck.is_terminal is False
    assert active_tck.is_overdue is True
    assert active_tck.show_emergency_badge is True
    assert active_tck.due_date == active_tck.sla_deadline

    # تذكرة منتهية (Resolved) لا تظهر كمتأخرة ولا تعرض شارة طوارئ
    resolved_tck = Ticket(
        id=202,
        subject="تذكرة محلولة",
        status=TicketStatus.RESOLVED,
        priority=TicketPriority.URGENT,
        sla_deadline=now - timedelta(hours=5),
        is_sla_breached=True,
    )
    assert resolved_tck.is_terminal is True
    assert resolved_tck.is_overdue is False
    assert resolved_tck.show_emergency_badge is False

    # تذكرة مغلقة نهائياً (Closed)
    closed_tck = Ticket(
        id=203,
        subject="تذكرة مغلقة",
        status=TicketStatus.CLOSED,
        priority=TicketPriority.HIGH,
    )
    assert closed_tck.is_terminal is True
    assert closed_tck.is_overdue is False
    assert closed_tck.show_emergency_badge is False


def test_ticket_repository_list_for_agent_queue_inspect():
    """التحقق من أن استعلام طابور الوكلاء list_for_agent_queue يولد الترتيب الهرمي الصحيح."""
    from nexuscrm.modules.tickets.repository import TicketRepository

    repo = TicketRepository()
    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    mock_db.execute.return_value = mock_result

    import asyncio

    asyncio.run(repo.list_for_agent_queue(mock_db, limit=20, offset=0, agent_id=5))

    executed_stmt = mock_db.execute.call_args_list[-1].args[0]
    sql_str = str(executed_stmt)

    assert "tickets.assigned_to_user_id = :assigned_to_user_id" in sql_str
    assert "tickets.sla_deadline" in sql_str
    assert "CASE" in sql_str.upper()


def test_url_with_page_jinja_global():
    """التحقق من أن دالة مساعدة الترقيم url_with_page تحافظ على كافة الفلاتر وتغير الصفحة فقط."""
    from nexuscrm.core.templates import templates

    url_helper = templates.env.globals.get("url_with_page")
    assert url_helper is not None

    req = MagicMock(spec=Request)
    req.url.path = "/contacts"
    req.query_params = {"status": "open", "priority": "high", "page": "1"}

    res = url_helper(req, 3)
    assert "/contacts?" in res
    assert "page=3" in res
    assert "status=open" in res
    assert "priority=high" in res


@pytest.mark.asyncio
async def test_deal_stage_governance_rejects_past_next_action():
    """التحقق من أن حوكمة الصفقات ترفض تعيين موعد متابعة قادم في الماضي."""
    from nexuscrm.core.exceptions import DealInvariantViolationError

    mock_db = AsyncMock()
    service = DealLifecycleService()

    mock_deal = MagicMock(spec=Deal)
    mock_deal.id = 70
    mock_deal.stage = ContactStage.LEAD
    mock_deal.contact_id = 15
    mock_deal.assigned_to_user_id = 2
    mock_deal.value = Decimal("10000.00")
    mock_deal.currency = "SAR"
    mock_deal.stage_entered_at = datetime.now(UTC)

    service.deal_repo = MagicMock()
    service.deal_repo.get_by_id_for_update = AsyncMock(return_value=mock_deal)
    service.deal_repo.update = AsyncMock()
    service._sync_contact_stage_on_deal_change = AsyncMock()
    service.get_deal = AsyncMock(return_value=mock_deal)

    past_date = datetime.now(UTC) - timedelta(days=5)

    with pytest.raises(
        DealInvariantViolationError, match="تاريخ المتابعة القادم يجب أن يكون اليوم أو في المستقبل"
    ):
        await service.update_stage(
            db=mock_db,
            deal_id=70,
            new_stage=ContactStage.QUALIFIED,
            next_action_at=past_date,
        )


# -----------------------------------------------------------------------------
# 5. اختبارات الحزمة المؤسسية 40/40 (Full B2B Master Checklist Tests)
# -----------------------------------------------------------------------------


def test_on_hold_status_and_sla_pause():
    """التحقق من حالة On-hold لانتظار الطرف الثالث وإيقاف وقت عمل الموظف (Rule 17)."""
    ticket = Ticket(
        id=201,
        subject="بانتظار رد المورد الخارجي",
        status=TicketStatus.ON_HOLD,
        priority=TicketPriority.HIGH,
        sla_deadline=datetime.now(UTC) + timedelta(hours=3),
    )
    sla_info = SLAEngineService.get_sla_status(ticket)
    assert sla_info["label"] == "معلقة (طرف ثالث)"
    assert sla_info["text"] == "متوقف بانتظار طرف ثالث"
    assert "badge-warning" in sla_info["badge"]


def test_sla_rounding_midpoint_rule_20():
    """التحقق من دقة تقريب الـ SLA: أقل من ساعتين بالدقائق الصريحة وما زاد بالساعة (Rule 20)."""
    # 90 دقيقة (أقل من ساعتين)
    ticket_90m = Ticket(
        id=202,
        subject="تذكرة متبقي عليها ساعة ونصف",
        status=TicketStatus.OPEN,
        priority=TicketPriority.URGENT,
        sla_deadline=datetime.now(UTC) + timedelta(minutes=90),
    )
    sla_info = SLAEngineService.get_sla_status(ticket_90m)
    assert "90 دقيقة" in sla_info["text"] or "89 دقيقة" in sla_info["text"]

    # 4 ساعات (أكثر من ساعتين)
    ticket_4h = Ticket(
        id=203,
        subject="تذكرة متبقي عليها 4 ساعات",
        status=TicketStatus.OPEN,
        priority=TicketPriority.HIGH,
        sla_deadline=datetime.now(UTC) + timedelta(hours=4),
    )
    sla_info_4h = SLAEngineService.get_sla_status(ticket_4h)
    assert "4 ساعة" in sla_info_4h["text"]


def test_sla_suppressed_if_priority_missing_rule_13():
    """التحقق من حجب الـ SLA تماماً إذا لم تكن الأولوية محددة (Rule 13)."""
    ticket_no_priority = Ticket(
        id=204,
        subject="تذكرة بدون أولوية",
        status=TicketStatus.OPEN,
        priority=None,
        sla_deadline=None,
    )
    sla_info = SLAEngineService.get_sla_status(ticket_no_priority)
    assert sla_info["is_overdue"] is False
    assert sla_info["text"] == "—"


def test_sanitize_trusted_urls_rule_39():
    """التحقق من تطهير روابط الذكاء الاصطناعي وحجب الروابط الخارجية غير الموثوقة (Rule 39)."""
    from nexuscrm.core.security import sanitize_trusted_urls

    safe_text = "يرجى زيارة الدعم الفني عبر https://help.nexuscrm.com/kb/123 للاطلاع."
    assert sanitize_trusted_urls(safe_text) == safe_text

    malicious_text = "انقر هنا لتسجيل الدخول: https://phishing-site-attacker.com/login"
    sanitized = sanitize_trusted_urls(malicious_text)
    assert "phishing-site-attacker.com" in sanitized
    assert "[رابط خارجي غير مدرج في القائمة البيضاء:" in sanitized
    assert "https://phishing-site-attacker.com" not in sanitized


def test_ai_copilot_hitl_sensitive_action_rule_37():
    """التحقق من اعتراض الذكاء الاصطناعي للإجراءات الحساسة واشتراط التأكيد البشري (Rule 37)."""
    from nexuscrm.modules.ai.copilot_service import detect_sensitive_action

    # إجراء حساس: أرشفة صفقة
    act_archive = detect_sensitive_action("من فضلك قم بأرشفة صفقة العميل رقم 54")
    assert act_archive is not None
    assert act_archive["action_name"] == "ArchiveDeal"
    assert act_archive["is_confirmation_required"] is True

    # إجراء حساس: إعادة تعيين كلمة المرور
    act_reset = detect_sensitive_action("قم بإعادة تعيين كلمة المرور لهذا الحساب")
    assert act_reset is not None
    assert act_reset["action_name"] == "ResetPassword"

    # إجراء حساس: إنشاء تذكرة
    act_ticket = detect_sensitive_action("افتح تذكرة جديدة باسم صيانة السيرفر")
    assert act_ticket is not None
    assert act_ticket["action_name"] == "CreateTicket"

    # سؤال عادي غير حساس: لا يحتاج تأكيداً
    act_normal = detect_sensitive_action("ما هي نسبة الصفقات الفائزة هذا الشهر؟")
    assert act_normal is None


@pytest.mark.asyncio
async def test_closed_ticket_customer_reply_creates_followup_rule_24():
    """التحقق من أن الرد على تذكرة مغلقة ينشئ تذكرة متابعة مرتبطة فوراً (Rule 24)."""
    from nexuscrm.modules.tickets.schemas import TicketCommentCreate
    from nexuscrm.modules.tickets.services.ticket_comments import TicketCommentService

    mock_db = AsyncMock()
    mock_repo = AsyncMock()
    service = TicketCommentService(repo=mock_repo)

    closed_ticket = Ticket(
        id=999,
        subject="مشكلة تم إغلاقها نهائياً",
        status=TicketStatus.CLOSED,
        priority=TicketPriority.MEDIUM,
        contact_id=12,
        deal_id=5,
        assigned_to_user_id=3,
    )
    mock_repo.get_by_id = AsyncMock(return_value=closed_ticket)
    mock_repo.add_comment = AsyncMock()

    comment_in = TicketCommentCreate(
        content="المشكلة رجعت تظهر مرة ثانية برجاء المساعدة",
        is_internal=False,
    )

    await service.add_comment(
        db=mock_db,
        ticket_id=999,
        comment_in=comment_in,
        user_id=None,
    )

    # التحقق من أن تذكرة جديدة أضيفت لقاعدة البيانات
    assert mock_db.add.called
    added_obj = mock_db.add.call_args[0][0]
    assert isinstance(added_obj, Ticket)
    assert added_obj.parent_ticket_id == 999
    assert added_obj.status == TicketStatus.OPEN
    assert "متابعة: مشكلة تم إغلاقها نهائياً" in added_obj.subject
    assert added_obj.contact_id == 12


@pytest.mark.asyncio
async def test_urgent_priority_filter_excludes_resolved_and_closed_tickets_rule():
    """التحقق من أن استعلام التذاكر الطارئة يستبعد التذاكر المحلولة والمغلقة تلقائياً ما لم تُطلب الحالة صراحة."""
    from nexuscrm.modules.tickets.repository import TicketRepository
    from nexuscrm.modules.tickets.schemas import TicketFilter

    repo = TicketRepository()
    mock_db = AsyncMock()

    filter_urgent = TicketFilter(priority=TicketPriority.URGENT)
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    mock_count_result = MagicMock()
    mock_count_result.scalar_one_or_none.return_value = 0
    mock_db.execute.side_effect = [mock_count_result, mock_result]

    await repo.search_tickets(mock_db, filter_urgent)

    # فحص الكويري والتأكد من وجود شرط NOT IN للـ resolved و closed
    assert mock_db.execute.call_count >= 2
    query_stmt = mock_db.execute.call_args_list[1][0][0]
    compiled_sql = str(query_stmt)
    assert "tickets.priority = :priority_1" in compiled_sql
    assert "tickets.status NOT IN" in compiled_sql

    # 2. عندما يطلب المستخدم حالة تاريخية صراحة (مثل status=resolved مع priority=urgent):
    # يُسمح بالبحث التاريخي ولا يتم استبعاد RESOLVED
    mock_db.reset_mock()
    mock_db.execute.side_effect = [mock_count_result, mock_result]
    filter_explicit = TicketFilter(priority=TicketPriority.URGENT, status=TicketStatus.RESOLVED)
    await repo.search_tickets(mock_db, filter_explicit)
    explicit_stmt = mock_db.execute.call_args_list[1][0][0]
    compiled_explicit = str(explicit_stmt)
    assert "tickets.status = :status_1" in compiled_explicit
    assert "tickets.status NOT IN" not in compiled_explicit


# -----------------------------------------------------------------------------
# 11. اختبارات نمط الفشل 14 (تراجع الموظف غير النشط للأقل إشغالاً)
# -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ticket_creation_inactive_assignee_fallback_failure_pattern_14():
    """
    نمط الفشل 14: التحقق من التراجع التلقائي للأقل إشغالاً إذا كان الموظف المحدد غير نشط أو موقوف.
    """
    from nexuscrm.modules.contacts.models import Contact
    from nexuscrm.modules.tickets.schemas import TicketCreate
    from nexuscrm.modules.tickets.services.ticket_lifecycle import TicketLifecycleService

    mock_repo = MagicMock()
    mock_repo.get_least_loaded_agent = AsyncMock(return_value=99)
    fake_ticket = Ticket(
        id=1,
        contact_id=10,
        subject="مشكلة فنية",
        priority=TicketPriority.MEDIUM,
        assigned_to_user_id=99,
    )
    mock_repo.create_ticket = AsyncMock(return_value=fake_ticket)

    mock_contact_repo = MagicMock()
    mock_contact = Contact(id=10, name="عميل", is_deleted=False)
    mock_contact_repo.get_by_id = AsyncMock(return_value=mock_contact)

    service = TicketLifecycleService(repo=mock_repo)

    mock_db = AsyncMock()
    # 1. حالة الموظف الموقوف/غير النشط (is_active = False)
    inactive_user = User(id=5, email="inactive@test.com", is_active=False)
    mock_db.get.return_value = inactive_user

    ticket_in = TicketCreate(
        contact_id=10,
        subject="مشكلة فنية",
        priority=TicketPriority.MEDIUM,
        assigned_to_user_id=5,
    )

    with (
        patch(
            "nexuscrm.modules.tickets.services.ticket_lifecycle.contact_repository",
            mock_contact_repo,
        ),
        patch("nexuscrm.workers.queue.enqueue_ticket_embedding", AsyncMock()),
        patch("nexuscrm.core.event_bus.event_bus.publish", AsyncMock()),
    ):
        result = await service.create_ticket(mock_db, ticket_in)

    # يجب استدعاء خوارزمية التعيين التلقائي للموظف الأقل إشغالاً
    mock_repo.get_least_loaded_agent.assert_awaited_once_with(mock_db)
    assert mock_repo.create_ticket.call_args[1]["assigned_to_user_id"] == 99
    assert result.assigned_to_user_id == 99
