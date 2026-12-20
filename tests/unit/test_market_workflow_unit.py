from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from nexuscrm.modules.audit.service import AuditService
from nexuscrm.modules.contacts.csv_service import CSVImportService
from nexuscrm.modules.contacts.models import Contact
from nexuscrm.modules.pipeline.models import Deal, DealStage


# =============================================================================
# 1. اختبارات الوحدة لتطبيع أرقام الهواتف في CSV E.164
# =============================================================================
def test_csv_clean_phone_normalizes_to_e164():
    """التحقق من أن دالة تنظيف الهواتف في خدمة الاستيراد توحد مختلف الصيغ إلى E.164 قياسية."""
    # رقم مصري محلي يبدأ بـ 01
    assert CSVImportService._clean_phone("01012345678") == "+201012345678"
    assert CSVImportService._clean_phone("01199887766") == "+201199887766"

    # أرقام خليجية محلية تبدأ بـ 05
    assert CSVImportService._clean_phone("0501112233") == "+966501112233"

    # أرقام دولية تبدأ بـ 00 أو +
    assert CSVImportService._clean_phone("00201012345678") == "+201012345678"
    assert CSVImportService._clean_phone("+201012345678") == "+201012345678"
    assert CSVImportService._clean_phone("+966501112233") == "+966501112233"

    # أرقام بأحرف عربية مشرقية (أرقام هندية)
    assert CSVImportService._clean_phone("٠١٠١٢٣٤٥٦٧٨") == "+201012345678"

    # أرقام تحوي مسافات وأقواس وفواصل
    assert CSVImportService._clean_phone("(010) 1234-5678") == "+201012345678"

    # قيم فارغة أو غير صالحة
    assert CSVImportService._clean_phone("") is None
    assert CSVImportService._clean_phone(None) is None
    assert CSVImportService._clean_phone("abc") is None


# =============================================================================
# 2. اختبارات الوحدة لحساب صفقات العميل النشطة وقيمتها المالية
# =============================================================================
def test_contact_active_deals_and_financial_value_computation():
    """
    التحقق من أن كائن Contact يحسب عدد الصفقات النشطة وقيمتها المالية بدقة،
    مع استبعاد الصفقات المحذوفة والخاسرة.
    """
    contact = Contact(id=1, name="شركة التقنية المتطورة", phone="+201012345678")

    # إرفاق 4 صفقات بحالات مختلفة
    active_deal1 = Deal(
        id=101,
        title="صفقة نشطة 1",
        value=Decimal("50000.00"),
        stage=DealStage.PROPOSAL,
        is_deleted=False,
    )
    active_deal2 = Deal(
        id=102,
        title="صفقة نشطة 2",
        value=Decimal("30000.00"),
        stage=DealStage.NEGOTIATION,
        is_deleted=False,
    )
    won_deal = Deal(
        id=103,
        title="صفقة رابحة",
        value=Decimal("20000.00"),
        stage=DealStage.WON,
        is_deleted=False,
    )
    lost_deal = Deal(
        id=104,
        title="صفقة خاسرة",
        value=Decimal("15000.00"),
        stage=DealStage.LOST,
        is_deleted=False,
    )
    deleted_deal = Deal(
        id=105,
        title="صفقة محذوفة",
        value=Decimal("90000.00"),
        stage=DealStage.PROPOSAL,
        is_deleted=True,
    )

    contact.deals = [active_deal1, active_deal2, won_deal, lost_deal, deleted_deal]

    # عدد الصفقات النشطة (يستثني المحذوفة والخاسرة)
    # active_deal1 + active_deal2 + won_deal = 3
    assert contact.active_deals_count == 3
    assert len(contact.active_deals) == 3

    # إجمالي القيمة المالية للصفقات النشطة والرابحة (50,000 + 30,000 + 20,000 = 100,000)
    assert contact.total_deals_value == Decimal("100000.00")

    # قيمة الصفقات الرابحة فقط (20,000)
    assert contact.won_deals_value == Decimal("20000.00")


# =============================================================================
# 3. اختبارات الوحدة لتوثيق تدقيق أحداث الصفقات (Audit Logging)
# =============================================================================
@pytest.mark.asyncio
async def test_audit_service_logs_deal_lifecycle_events():
    """التحقق من أن خدمة التدقيق تسجل أحداث الصفقات مع الفروقات والمستخدم بدقة."""
    mock_db = MagicMock()
    mock_db.add = MagicMock()
    mock_db.flush = AsyncMock()

    service = AuditService()

    mock_user = MagicMock()
    mock_user.id = 42
    mock_user.email = "agent@nexuscrm.com"

    mock_request = MagicMock()
    mock_request.client.host = "192.168.1.10"
    mock_request.headers.get.return_value = "Mozilla/5.0 TestBrowser"

    # 1. تسجيل تعديل صفقة
    log_update = await service.log_event(
        db=mock_db,
        action="DEAL_UPDATED",
        entity_type="deal",
        entity_id=101,
        actor=mock_user,
        summary="تعديل قيمة الصفقة من 50,000 إلى 75,000",
        changes={"before": {"value": 50000.0}, "after": {"value": 75000.0}},
        request=mock_request,
    )

    assert log_update.action == "DEAL_UPDATED"
    assert log_update.entity_type == "deal"
    assert log_update.entity_id == 101
    assert log_update.user_id == 42
    assert log_update.user_email == "agent@nexuscrm.com"
    assert log_update.changes["before"]["value"] == 50000.0
    assert log_update.changes["after"]["value"] == 75000.0

    # 2. تسجيل حذف ناعم لصفقة
    log_delete = await service.log_event(
        db=mock_db,
        action="DEAL_DELETED",
        entity_type="deal",
        entity_id=101,
        actor=mock_user,
        summary="حذف ناعم للصفقة",
        changes={"title": "صفقة معدلة", "value": 75000.0},
        request=mock_request,
    )

    assert log_delete.action == "DEAL_DELETED"
    assert log_delete.entity_type == "deal"
    assert log_delete.user_id == 42
    assert log_delete.changes["title"] == "صفقة معدلة"

    # 3. تسجيل متابعة سريعة للصفقة
    log_qf = await service.log_event(
        db=mock_db,
        action="DEAL_QUICK_FOLLOWUP",
        entity_type="deal",
        entity_id=101,
        actor=mock_user,
        summary="تسجيل موعد متابعة قادم",
        changes={"next_action_at": "2026-11-20T15:00"},
        request=mock_request,
    )
    assert log_qf.action == "DEAL_QUICK_FOLLOWUP"
    assert log_qf.changes["next_action_at"] == "2026-11-20T15:00"


# =============================================================================
# 4. اختبار عرض القوالب والتوافق مع نظام التصميم الخالي من الإيموجي
# =============================================================================
def test_templates_syntax_and_semantic_tokens():
    """التحقق من أن قوالب المتابعة السريعة والتذاكر تقرأ وتترجم بشكل سليم دون إيموجي."""
    import jinja2

    loader = jinja2.FileSystemLoader("src/nexuscrm/templates")
    env = jinja2.Environment(loader=loader, autoescape=True)
    # تزويد بيئة Jinja بالدوال المساعدة للترجمة
    env.globals["_"] = lambda x, **kw: x
    env.globals["urlencode"] = lambda x: str(x)
    env.filters["days_since"] = lambda x: 3

    # 1. اختبار قالب نافذة المتابعة السريعة
    tpl_qf = env.get_template("pipeline/partials/quick_followup_modal.html")
    dummy_deal = MagicMock()
    dummy_deal.id = 99
    dummy_deal.title = "صفقة تجريبية"
    dummy_deal.contact = MagicMock(name="عميل تجريبي", company="شركة الفجر")
    dummy_deal.next_action_at = datetime(2026, 11, 20, 14, 0, tzinfo=UTC)

    rendered_qf = tpl_qf.render(deal=dummy_deal)
    assert "متابعة سريعة: صفقة تجريبية" in rendered_qf
    assert 'name="next_action_at"' in rendered_qf
    assert 'value="2026-11-20T14:00"' in rendered_qf
    assert "svg" in rendered_qf
    # التأكد من خلو القالب من أي إيموجي
    for emoji in ["⚡", "👥", "📊", "🎫", "🔐", "📅"]:
        assert emoji not in rendered_qf

    # 2. اختبار قالب استجابة المتابعة السريعة مع OOB
    tpl_resp = env.get_template("pipeline/partials/quick_followup_response.html")
    dummy_deal.stage = "discovery"
    dummy_deal.is_rotting = False
    dummy_deal.updated_at = datetime(2026, 11, 10, tzinfo=UTC)
    dummy_deal.next_action_state = "today_green"
    dummy_deal.has_urgent_open_ticket = False
    dummy_deal.value = Decimal("50000")
    dummy_deal.currency = "SAR"
    dummy_deal.probability = 70
    dummy_deal.weighted_value = Decimal("35000")
    dummy_deal.assigned_to = None
    dummy_deal.reference_id = "DEAL-0099"

    rendered_resp = tpl_resp.render(
        deal=dummy_deal,
        stages=[],
        stage_meta={},
    )
    assert 'id="deal-card-99"' in rendered_resp
    assert 'hx-swap-oob="outerHTML"' in rendered_resp
    assert "تم تسجيل المتابعة بنجاح" in rendered_resp
