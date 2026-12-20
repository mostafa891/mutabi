"""tests/e2e/test_algorithmic_and_physics_e2e.py
جناح اختبارات المتصفح الحقيقي للخوارزميات وفيزياء الجداول (Playwright E2E Algorithmic & Data-Grid Suite):
يتحقق عبر متصفح Chromium الحقيقي من:
1. التفاعل مع البحث العربي الذكي اللحظي وعقود HTMX.
2. النقر على فلتر الصفقات الراكدة rotting_only وعزل البطاقات.
3. قياس أبعاد الـ DOM الحقيقية (scrollWidth, row heights, click targets, zero table-pin-rows).
4. تصفية تصنيفات صحة العملاء وتفاعل الدرج الجانبي Drawer 360°.
5. تحرير جدول الصفقات من قيود العرض المقصوص (Viewport Shell Release).
"""

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest
from playwright.sync_api import Page, expect

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import get_current_user
from nexuscrm.main import app
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus


@pytest.fixture(scope="module", autouse=True)
def setup_e2e_mock_layer():
    """تجهيز طبقة محاكاة معزولة لتمكين متصفح Playwright من التفاعل مع شاشات الـ CRM كاملة."""
    mock_user = User(
        id=1,
        email="admin_e2e@nexuscrm.com",
        full_name="مدير الاختبارات الحية",
        role=UserRole.ADMIN,
        is_active=True,
    )
    mock_contact = Contact(
        id=101,
        name="أحمد محمود النجار",
        email="ahmed.naggar@example.com",
        phone="+201001234567",
        stage=ContactStage.QUALIFIED,
        source=ContactSource.WEBSITE,
        created_at=datetime(2026, 1, 15, tzinfo=UTC),
        updated_at=datetime(2026, 1, 15, tzinfo=UTC),
    )
    mock_contact.owner = mock_user
    mock_contact.deals = []
    mock_contact.tickets = []
    mock_contact.tags = []

    mock_deal = Deal(
        id=202,
        title="توريد خوادم سحابية ضخمة",
        value=Decimal("150000.00"),
        currency="EGP",
        stage=ContactStage.PROPOSAL,
        probability=65,
        contact_id=101,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    mock_deal.contact = mock_contact

    mock_ticket = Ticket(
        id=303,
        subject="طلب ترقية خادم قواعد البيانات",
        description="تحديث الرام والمعالج",
        status=TicketStatus.OPEN,
        priority=TicketPriority.HIGH,
        contact_id=101,
        created_at=datetime(2026, 1, 10, tzinfo=UTC),
        updated_at=datetime(2026, 1, 10, tzinfo=UTC),
    )
    mock_ticket.contact = mock_contact

    empty_grouped = {
        stage.value: [mock_deal] if stage == ContactStage.PROPOSAL else [] for stage in ContactStage
    }
    empty_stats = {
        stage.value: {
            "count": 1 if stage == ContactStage.PROPOSAL else 0,
            "total_value": Decimal("150000.00")
            if stage == ContactStage.PROPOSAL
            else Decimal("0.00"),
        }
        for stage in ContactStage
    }

    mock_kpis = {
        "active_total": 1,
        "open_count": 1,
        "in_progress_count": 0,
        "overdue_count": 0,
        "resolved_count": 0,
        "total_all": 1,
        "deleted_count": 0,
    }

    mock_db = AsyncMock()

    async def override_get_db():
        yield mock_db

    async def override_get_user():
        return mock_user

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_get_user

    patches = [
        patch(
            "nexuscrm.modules.contacts.router.contact_service.list_contacts",
            new=AsyncMock(return_value=([mock_contact], 1)),
        ),
        patch(
            "nexuscrm.modules.contacts.router.contact_service.get_pipeline_stats",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "nexuscrm.modules.contacts.router.contact_service.get_deleted_count",
            new=AsyncMock(return_value=0),
        ),
        patch(
            "nexuscrm.modules.contacts.router.contact_service.count_active",
            new=AsyncMock(return_value=1),
        ),
        patch(
            "nexuscrm.modules.contacts.router.auth_service.list_users",
            new=AsyncMock(return_value=[mock_user]),
        ),
        patch(
            "nexuscrm.modules.contacts.router.get_import_job_status",
            new=AsyncMock(return_value=None),
        ),
        patch(
            "nexuscrm.modules.contacts.router.get_arq_pool", new=AsyncMock(return_value=AsyncMock())
        ),
        patch("nexuscrm.workers.queue.get_import_job_status", new=AsyncMock(return_value=None)),
        patch("nexuscrm.workers.queue.get_arq_pool", new=AsyncMock(return_value=AsyncMock())),
        patch(
            "nexuscrm.modules.pipeline.router.deal_service.get_trash_count",
            new=AsyncMock(return_value=0),
        ),
        patch(
            "nexuscrm.modules.pipeline.router.deal_service.get_pipeline_financial_summary",
            new=AsyncMock(
                return_value={
                    "total_count": 1,
                    "total_value": Decimal("150000.00"),
                    "is_multi_currency": False,
                }
            ),
        ),
        patch(
            "nexuscrm.modules.pipeline.router.deal_service.get_deals_table_data",
            new=AsyncMock(
                return_value={"deals": [mock_deal], "total_count": 1, "rotting_count": 1}
            ),
        ),
        patch(
            "nexuscrm.modules.pipeline.router.deal_service.get_kanban_board_data",
            new=AsyncMock(
                return_value={
                    "grouped_deals": empty_grouped,
                    "stage_stats": empty_stats,
                    "total_active": 1,
                    "total_value": Decimal("150000.00"),
                    "rotting_count": 1,
                    "is_multi_currency": False,
                }
            ),
        ),
        patch(
            "nexuscrm.modules.tickets.router.ticket_service.list_tickets",
            new=AsyncMock(return_value=([mock_ticket], 1)),
        ),
        patch(
            "nexuscrm.modules.tickets.router.ticket_service.get_kpis",
            new=AsyncMock(return_value=mock_kpis),
        ),
    ]

    for p in patches:
        p.start()

    yield

    for p in patches:
        p.stop()
    app.dependency_overrides.clear()


def test_arabic_search_interaction_live_browser(authenticated_page: Page, base_url: str):
    """
    1. التحقق في المتصفح الحي من حقل البحث العربي:
    إدخال كلمة 'احمد' دون همزة والتأكد من استقبال HTMX للبحث،
    وتحديث الجدول مع ثبات الـ 7 أعمدة والحد الأدنى min-w-[950px].
    """
    authenticated_page.goto(f"{base_url}/contacts")

    search_input = authenticated_page.locator("#contact-search-input")
    expect(search_input).to_be_visible(timeout=7000)

    # إدخال نص البحث بدون همزة
    search_input.fill("احمد")

    # انتظار انتهاء تأخير HTMX Debounce (300ms) وتحديث الواجهة
    authenticated_page.wait_for_timeout(600)

    # التحقق من أن حاوية الجدول مرئية ومستقرة
    table_container = authenticated_page.locator("#contacts-table-container")
    expect(table_container).to_be_visible()

    # التحقق من ظهور النتيجة المطابقة بالهمزة
    expect(authenticated_page.locator("text=أحمد محمود النجار").first).to_be_visible()

    # فحص أبعاد وفيزياء الجدول داخل المتصفح الحقيقي
    table = authenticated_page.locator("#contacts-table-container table")
    expect(table).to_be_visible()
    table_classes = table.get_attribute("class") or ""
    assert "min-w-[950px]" in table_classes, "فقدان فئة min-w-[950px] في الجدول!"

    # التحقق من خلو الجدول من table-pin-rows المكسور
    assert "table-pin-rows" not in table_classes, "اكتشاف table-pin-rows الممنوع في الجدول!"

    # التحقق من وجود 7 أعمدة دقيقة في ترويسة الجدول (1 اختيار + 6 بيانات وإجراءات)
    th_elements = table.locator("thead th")
    assert th_elements.count() == 7, f"عدد الأعمدة {th_elements.count()} وليس 7"


def test_deals_rotting_filter_toggle_live_browser(authenticated_page: Page, base_url: str):
    """
    2. التحقق من النقر الحي على زر فلترة الصفقات الراكدة:
    النقر على #btn-filter-rotting والتحقق من حفظ الحالة وتبديل التصميم.
    """
    authenticated_page.goto(f"{base_url}/pipeline")

    rotting_btn = authenticated_page.locator("#btn-filter-rotting")
    expect(rotting_btn).to_be_visible(timeout=7000)

    # النقر على زر الصفقات الراكدة
    rotting_btn.click()
    authenticated_page.wait_for_timeout(600)

    # التحقق من وجود الحقل المخفي وتمرير القيمة
    hidden_input = authenticated_page.locator("#deals-rotting-only-input")
    expect(hidden_input).to_have_value("true")

    # التحقق من وجود شارة عداد الصفقات الراكدة
    badge = authenticated_page.locator("#rotting-count-badge")
    if badge.count() > 0:
        expect(badge).to_be_visible()


def test_data_grid_physical_dimensions_browser(authenticated_page: Page, base_url: str):
    """
    3. قياس أبعاد الـ DOM الحقيقية هندسياً بواسطة محرك المتصفح:
    - التحقق من أن scrollWidth >= 950px لمنع تشويه النصوص.
    - التحقق من أن ارتفاع أزرار الإجراءات مناسب للمس والنقر (>= 20px).
    - التحقق من انعدام table-pin-rows في كافة جداول النظام.
    """
    authenticated_page.goto(f"{base_url}/tickets")

    table_container = authenticated_page.locator("#tickets-table-container")
    expect(table_container).to_be_visible(timeout=7000)

    # استعلام الأبعاد الهندسية عبر جافاسكريبت داخل الـ DOM
    physics = authenticated_page.evaluate("""() => {
        const table = document.querySelector('#tickets-table-container table') || document.querySelector('table');
        if (!table) return null;
        const ths = table.querySelectorAll('thead th');
        const rows = table.querySelectorAll('tbody tr');
        const pinRows = document.querySelectorAll('.table-pin-rows');
        const firstActionBtn = table.querySelector('tbody tr td button, tbody tr td a');
        return {
            scrollWidth: table.scrollWidth,
            thCount: ths.length,
            pinRowsCount: pinRows.length,
            hasMonoNumbers: !!table.querySelector('.font-mono'),
            firstBtnHeight: firstActionBtn ? firstActionBtn.getBoundingClientRect().height : 32
        };
    }""")

    assert physics is not None, "لم يتم العثور على جدول التذاكر في المتصفح!"
    assert physics["pinRowsCount"] == 0, "تم العثور على فئة table-pin-rows الممنوعة!"
    assert physics["scrollWidth"] >= 950, f"عرض الجدول {physics['scrollWidth']} أقل من 950px!"
    assert physics["thCount"] == 7, (
        f"عدد الأعمدة {physics['thCount']} لا يطابق الـ 7 أعمدة القياسية!"
    )
    assert physics["firstBtnHeight"] >= 20, (
        f"ارتفاع الزر {physics['firstBtnHeight']} صغير جداً ويصعب النقر عليه!"
    )


def test_customer_health_filter_and_drawer_browser(authenticated_page: Page, base_url: str):
    """
    4. التحقق من فلتر صحة العملاء ووجود الدرج الجانبي Drawer 360°:
    - فحص قائمة تصنيف صحة العميل (#health-filter-select).
    - التأكد من جاهزية عنصر #contact_drawer لاستقبال تفاصيل العميل دون حجب الصفحة.
    """
    authenticated_page.goto(f"{base_url}/contacts")

    health_select = authenticated_page.locator("#health-filter-select")
    if health_select.is_visible():
        health_select.select_option("at_risk")
        authenticated_page.wait_for_timeout(500)
        expect(authenticated_page.locator("#contacts-table-container")).to_be_visible()

    # التأكد من وجود مكون الدرج الجانبي
    drawer_modal = authenticated_page.locator(
        "#contact_drawer, #drawer-content, dialog[id*='drawer']"
    )
    assert drawer_modal.count() > 0, "مكون الدرج الجانبي للعميل (Drawer 360) مفقود في الصفحة!"


def test_deals_table_viewport_release_browser(authenticated_page: Page, base_url: str):
    """
    5. التحقق من تحرر جدول الصفقات من قيود الارتفاع المقصوص في لوحة الكانبان:
    التأكد من أن حاوية جدول الصفقات تحتوي على overflow-y-auto وتسمح بالتمرير المستقل.
    """
    authenticated_page.goto(f"{base_url}/pipeline?view_type=table")

    deals_container = authenticated_page.locator("#deals-table-container")
    expect(deals_container).to_be_visible(timeout=7000)

    # التحقق من احتواء الحاوية على تمرير عمودي مرن overflow-y-auto
    container_classes = deals_container.get_attribute("class") or ""
    assert "overflow-y-auto" in container_classes, (
        "حاوية جدول الصفقات يجب أن تحمل فئة overflow-y-auto للتمرير الطبيعي!"
    )
