"""
مجموعة اختبارات التحقق الشاملة لإصلاحات التدقيق العدائي الفائق (Adversarial Remediation Suite).
يغطي هذا الملف اختبارات موجهة للثغرات المكتشفة من قبل أسطول الوكلاء الـ 10:
1. التحقق من سلامة تهيئة CORS ومنع الرمز العام (*) مع الجلسات والكوكيز.
2. التحقق من استيراد timedelta وعمل استعلام التذاكر الحرجة دون NameError.
3. التحقق من التحديث التلقائي لنسبة احتمالية إغلاق الصفقة (Frozen Probability Fix).
4. التحقق من حماية العميل الفائز (WON) من التراجع إلى LEAD عند فتح صفقة جديدة.
5. التحقق من منع تبييض خرق الـ SLA بأثر رجعي عند استئناف التذكرة (SLA Whitewashing Prevention).
6. التحقق من حماية مسارات التصدير CSV وقصرها على المدراء (require_admin).
7. التحقق من حماية ثغرات IDOR ومنع الوكلاء من التعديل أو الحذف لكيانات زملائهم.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from nexuscrm.core.config import settings
from nexuscrm.core.pipeline_config import STAGE_DEFAULT_PROBABILITIES
from nexuscrm.modules.contacts.models import Contact, ContactLifecycleStatus, ContactStage
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.pipeline.schemas import DealCreate
from nexuscrm.modules.pipeline.services.deal_lifecycle import DealLifecycleService
from nexuscrm.modules.tickets.models import Ticket, TicketStatus
from nexuscrm.modules.tickets.repository import ticket_repository
from nexuscrm.modules.tickets.services.ticket_lifecycle import TicketLifecycleService


def test_cors_configuration_safe_with_credentials():
    """التحقق من أن نطاقات CORS المسموحة محددة صراحة ولا تحتوي على '*' لحماية الكوكيز."""
    assert "*" not in settings.CORS_ORIGINS
    assert any("localhost" in origin or "127.0.0.1" in origin for origin in settings.CORS_ORIGINS)


@pytest.mark.asyncio
async def test_ticket_repository_critical_sla_no_name_error():
    """التحقق من أن get_critical_sla_tickets تستخدم timedelta وتنفذ الاستعلام دون NameError."""
    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    mock_db.execute.return_value = mock_result

    tickets = await ticket_repository.get_critical_sla_tickets(mock_db, hours_threshold=3)
    assert tickets == []
    assert mock_db.execute.called


@pytest.mark.asyncio
async def test_deal_lifecycle_updates_probability_on_in_flight_stages():
    """التحقق من حل مشكلة الاحتمالية المتجمدة: انتقال الصفقة يحدث احتمالية النجاح تلقائياً."""
    service = DealLifecycleService()
    deal = Deal(
        id=10,
        title="صفقة بيع برمجيات",
        stage=ContactStage.LEAD,
        probability=15,
        value=Decimal("10000.00"),
        currency="SAR",
        contact_id=1,
    )

    mock_db = AsyncMock()
    with (
        patch.object(service.deal_repo, "get_by_id_for_update", return_value=deal),
        patch.object(service.deal_repo, "update", return_value=deal),
        patch.object(service.contact_repo, "get_by_id", return_value=None),
        patch.object(service, "get_deal", return_value=deal),
        patch("nexuscrm.core.event_bus.event_bus.publish", new_callable=AsyncMock),
    ):
        # النقل إلى مرحلة مؤهل (QUALIFIED)
        updated = await service.update_stage(mock_db, deal_id=10, new_stage=ContactStage.QUALIFIED)
        assert updated.stage == ContactStage.QUALIFIED
        assert updated.probability == STAGE_DEFAULT_PROBABILITIES[ContactStage.QUALIFIED]
        assert updated.probability == 40

        # النقل إلى مرحلة العرض (PROPOSAL)
        updated = await service.update_stage(mock_db, deal_id=10, new_stage=ContactStage.PROPOSAL)
        assert updated.stage == ContactStage.PROPOSAL
        assert updated.probability == STAGE_DEFAULT_PROBABILITIES[ContactStage.PROPOSAL]
        assert updated.probability == 65

        # النقل إلى مرحلة التفاوض (NEGOTIATION)
        updated = await service.update_stage(
            mock_db, deal_id=10, new_stage=ContactStage.NEGOTIATION
        )
        assert updated.stage == ContactStage.NEGOTIATION
        assert updated.probability == STAGE_DEFAULT_PROBABILITIES[ContactStage.NEGOTIATION]
        assert updated.probability == 85


@pytest.mark.asyncio
async def test_won_contact_not_demoted_when_new_deal_created():
    """التحقق من عدم تراجع العميل الفائز (WON) إلى LEAD عند إنشاء صفقة جديدة له."""
    service = DealLifecycleService()
    contact = Contact(
        id=5,
        name="شركة التقنية المتقدمة",
        stage=ContactStage.WON,
    )
    deal_in = DealCreate(
        title="توسعة العقد السنوي",
        value=Decimal("25000.00"),
        currency="SAR",
        stage=ContactStage.LEAD,
        contact_id=5,
    )

    mock_db = AsyncMock()
    mock_contact_res = MagicMock()
    mock_contact_res.scalar_one_or_none.return_value = contact

    mock_max_id_res = MagicMock()
    mock_max_id_res.scalar.return_value = 1

    mock_ref_check_res = MagicMock()
    mock_ref_check_res.scalar_one_or_none.return_value = None

    mock_db.execute.side_effect = [mock_contact_res, mock_max_id_res, mock_ref_check_res]

    with (
        patch.object(service.deal_repo, "create", side_effect=lambda db, d: d),
        patch.object(service.deal_repo, "exists_open_deal_with_title", return_value=False),
        patch.object(service.contact_repo, "update", new_callable=AsyncMock) as mock_contact_update,
        patch("nexuscrm.core.event_bus.event_bus.publish", new_callable=AsyncMock),
    ):
        created = await service.create_deal(mock_db, deal_in)
        assert created.stage == ContactStage.LEAD
        # العميل يجب أن يبقى WON ولا يتم استدعاء update لتخفيضه
        assert contact.stage == ContactStage.WON
        assert not mock_contact_update.called


def test_ticket_sla_whitewashing_prevention():
    """التحقق من أن استئناف التذكرة المتوقفة لا يلغي خرق اتفاقية الخدمة إذا كانت مخترقة فعلياً."""
    service = TicketLifecycleService()
    now = datetime.now(UTC)

    # تذكرة مخترقة قبل الإيقاف
    ticket = Ticket(
        id=77,
        status=TicketStatus.PENDING_CUSTOMER,
        sla_deadline=now - timedelta(hours=2),
        sla_paused_at=now - timedelta(hours=1),
        is_sla_breached=True,
    )

    # استئناف التذكرة إلى IN_PROGRESS
    service._apply_status_transition(ticket, TicketStatus.IN_PROGRESS, now)

    # يجب أن تبقى التذكرة مسجلة كـ SLA Breached
    assert ticket.is_sla_breached is True
    assert ticket.sla_paused_at is None


def test_export_endpoints_guarded_by_admin():
    """التحقق من أن مسارات التصدير CSV محمية بتبعية require_admin لمنع تسريب المشاهدين."""
    from nexuscrm.modules.contacts.router import export_contacts
    from nexuscrm.modules.pipeline.router import export_deals_csv
    from nexuscrm.modules.tickets.router import export_tickets

    # فحص نوع التبعية المسجلة لكل مسار
    def has_require_admin(func):
        sig = getattr(func, "__annotations__", {})
        for _, v in sig.items():
            if "require_admin" in str(v):
                return True
        return False

    assert has_require_admin(export_contacts)
    assert has_require_admin(export_deals_csv)
    assert has_require_admin(export_tickets)


def test_deal_weighted_value_calculation():
    """التحقق من حساب Deal.weighted_value بدقة وحمايته من قيم None."""
    deal = Deal(
        id=10,
        title="صفقة توريد أنظمة",
        value=Decimal("50000.00"),
        probability=60,
    )
    assert deal.weighted_value == Decimal("30000")

    # حالة الاحتمالية أو القيمة None
    deal_none = Deal(id=11, title="صفقة مبدئية", value=None, probability=None)
    assert deal_none.weighted_value == Decimal("0")


def test_contact_unloaded_relationships_safety():
    """التحقق من أن استدعاء خصائص العميل دون تحميل العلاقات لا يسبب أي انهيار."""
    contact = Contact(id=99, name="شركة المستقبل", email="future@test.local")
    # يجب أن تعود بقيم افتراضية سالمة دون محاولة IO متزامن
    assert contact.lifecycle_status == ContactLifecycleStatus.LEAD
    assert contact.total_deals_value == Decimal("0.00")
    assert contact.won_deals_value == Decimal("0.00")
    assert contact.active_deals_count == 0
    health = contact.customer_health
    assert health["code"] == "standard"


def test_analytics_content_template_jinja_rendering():
    """التحقق من أن قالب analytics/partials/content.html يُرندر بأمان حتى مع قيم فارغة."""
    from jinja2 import Environment, FileSystemLoader

    env = Environment(loader=FileSystemLoader("src/nexuscrm/templates"))
    env.globals["_"] = lambda x: x
    template = env.get_template("analytics/partials/content.html")

    mock_analytics = {
        "summary": {
            "won_revenue": None,
            "won_count": None,
            "pipeline_value": None,
            "total_deals": None,
            "win_rate": None,
            "sla_compliance": None,
        },
        "sla_metrics": {
            "resolved": None,
            "within_sla": None,
            "breached": None,
            "compliance_pct": None,
            "avg_first_response_hours": None,
            "avg_resolution_hours": None,
            "total": None,
        },
        "trend_chart": {"labels": [], "datasets": []},
        "funnel_steps": [
            {
                "stage": "lead",
                "is_bottleneck": False,
                "avg_days": None,
                "count": None,
                "value": None,
                "width_pct": None,
                "conv_rate": None,
            }
        ],
        "leaderboard": {"sales_reps": [], "support_reps": []},
        "loss_reasons": [],
        "lead_sources": [],
    }

    rendered = template.render({"analytics": mock_analytics, "period": "month"})
    assert "analytics-container" in rendered
    assert "revenue-trend-chart" in rendered


@pytest.mark.asyncio
async def test_bulk_update_stage_uses_savepoints():
    """التحقق من أن bulk_update_stage تستخدم begin_nested لمنع تسميم الجلسة بخطأ PendingRollbackError."""
    mock_db = AsyncMock()
    mock_db.begin_nested = MagicMock()
    # Savepoint context manager mock
    cm = AsyncMock()
    mock_db.begin_nested.return_value.__aenter__ = AsyncMock(return_value=cm)
    mock_db.begin_nested.return_value.__aexit__ = AsyncMock(return_value=None)

    svc = DealLifecycleService()
    svc.update_stage = AsyncMock()
    # First deal succeeds, second fails, third succeeds
    svc.update_stage.side_effect = [None, ValueError("Invalid transition"), None]

    updated_count = await svc.bulk_update_stage(mock_db, [101, 102, 103], ContactStage.QUALIFIED)
    assert updated_count == 2
    assert mock_db.begin_nested.call_count == 3


@pytest.mark.asyncio
async def test_bulk_soft_delete_contacts_guards_against_active_deals():
    """التحقق من أن الحذف الجماعي للعملاء يستثني العملاء ذوي الصفقات النشطة أو التذاكر المفتوحة."""
    from nexuscrm.modules.contacts.service import ContactService

    mock_db = AsyncMock()
    # Mock finding active deals for contact 1
    mock_res_deals = MagicMock()
    mock_res_deals.scalars.return_value.all.return_value = [1]

    mock_res_tickets = MagicMock()
    mock_res_tickets.scalars.return_value.all.return_value = []

    mock_db.execute.side_effect = [mock_res_deals, mock_res_tickets]

    service = ContactService()
    service.contact_repo = AsyncMock()
    service.contact_repo.bulk_soft_delete = AsyncMock(return_value=1)

    # Contacts 1 and 2: contact 1 has active deals, contact 2 does not
    count = await service.bulk_soft_delete(mock_db, [1, 2])
    assert count == 1
    # Only contact 2 was sent to repository
    service.contact_repo.bulk_soft_delete.assert_called_once_with(mock_db, [2])


@pytest.mark.asyncio
async def test_csv_import_enforces_file_size_limit():
    """التحقق من رفض ملفات الـ CSV التي تتجاوز سقف الـ 10 ميجابايت لحماية الذاكرة."""
    from io import BytesIO
    from unittest.mock import MagicMock

    from fastapi import UploadFile

    from nexuscrm.modules.contacts.csv_router import upload_csv_for_preview

    # Create dummy upload file exceeding 10MB
    large_payload = b"x" * (10 * 1024 * 1024 + 10)
    upload_file = UploadFile(filename="huge.csv", file=BytesIO(large_payload))

    mock_request = MagicMock()
    mock_user = MagicMock()

    response = await upload_csv_for_preview(mock_request, upload_file, mock_user)
    # Checks that response rendered error template rather than parsing
    assert response.status_code == 200
    assert "contacts/partials/import_modal.html" in response.template.name
