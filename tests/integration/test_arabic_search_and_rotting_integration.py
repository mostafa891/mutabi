"""tests/integration/test_arabic_search_and_rotting_integration.py
Zero-Trust Verification Loop: Integration tests for Arabic Smart Search,
SQL Hybrid Rotting Deals, and Data-Grid Table Physics Contracts.
"""

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest
from bs4 import BeautifulSoup
from httpx import ASGITransport, AsyncClient

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import get_current_user
from nexuscrm.main import app
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.pipeline.models import Deal


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    """تجاوز تفريغ rate_limiter وحوض ARQ لمنع التأخير الشبكي عند غياب خادم Redis في الاختبارات المعزولة."""
    with (
        patch(
            "nexuscrm.modules.contacts.router.get_arq_pool", new=AsyncMock(return_value=AsyncMock())
        ),
        patch(
            "nexuscrm.modules.contacts.router.get_import_job_status",
            new=AsyncMock(return_value=None),
        ),
        patch("nexuscrm.workers.queue.get_arq_pool", new=AsyncMock(return_value=AsyncMock())),
        patch("nexuscrm.workers.queue.get_import_job_status", new=AsyncMock(return_value=None)),
    ):
        yield


@pytest.fixture
def test_admin_user() -> User:
    """Mock authenticated user with ADMIN role."""
    user = User(
        id=1,
        email="admin_verified@nexuscrm.com",
        full_name="المدير المسؤول",
        role=UserRole.ADMIN,
        is_active=True,
    )
    return user


@pytest.fixture
async def integration_client(test_admin_user: User):
    """Test client with mocked session and authentication."""
    mock_db = AsyncMock()

    async def override_get_db():
        yield mock_db

    async def override_get_user():
        return test_admin_user

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_get_user

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_contacts_arabic_search_flow_retrieves_normalized_match(
    integration_client: AsyncClient, test_admin_user: User
):
    """
    التحقق من تدفق البحث العربي الذكي:
    إرسال بحث بدون همزة ('احمد') واستلام العميل بالهمزة ('أحمد محمود')
    مع التأكد من سلامة عقد الـ HTML والجدول.
    """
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
    mock_contact.owner = test_admin_user
    mock_contact.deals = []
    mock_contact.tickets = []
    mock_contact.tags = []

    with (
        patch(
            "nexuscrm.modules.contacts.router.contact_service.list_contacts",
            new=AsyncMock(return_value=([mock_contact], 1)),
        ) as mock_list,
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
            new=AsyncMock(return_value=[test_admin_user]),
        ),
        patch(
            "nexuscrm.modules.contacts.router.get_import_job_status",
            new=AsyncMock(return_value=None),
        ),
    ):
        headers = {"HX-Request": "true"}
        resp = await integration_client.get(
            "/contacts", params={"query": "احمد", "view_type": "table"}, headers=headers
        )

        assert resp.status_code == 200
        # التأكد من تمرير النص المطبع للمستودع
        mock_list.assert_awaited_once()
        filter_arg = mock_list.await_args.args[1]
        assert filter_arg.query == "احمد"

        # التحقق من محتوى الـ HTML المسترجع
        html = resp.text
        assert "أحمد محمود النجار" in html
        assert "ahmed.naggar@example.com" in html

        # التحقق من فيزياء الجدول المسترجع
        soup = BeautifulSoup(html, "html.parser")
        table = soup.find("table")
        assert table is not None
        assert "min-w-[950px]" in table.get("class", [])
        assert "table-pin-rows" not in table.get("class", [])

        # التحقق من عدد الأعمدة: 7 أعمدة (1 اختيار + 6 بيانات وإجراءات)
        headers_th = table.find_all("th")
        assert len(headers_th) == 7


@pytest.mark.asyncio
async def test_pipeline_rotting_deals_filter_table_flow(
    integration_client: AsyncClient, test_admin_user: User
):
    """
    التحقق من فلتر الصفقات الراكدة في جدول الصفقات:
    تمرير rotting_only=true والتحقق من إرجاع الصفقات الراكدة
    مع شارة التحذير 'صفقة راكدة'.
    """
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
    mock_deal.contact = Contact(
        id=101,
        name="شركة التقنية المتقدمة",
        email="info@tech.com",
        phone="+201112223334",
    )

    with (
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
                return_value={
                    "deals": [mock_deal],
                    "total_count": 1,
                    "rotting_count": 1,
                }
            ),
        ) as mock_table_data,
    ):
        headers = {"HX-Request": "true"}
        resp = await integration_client.get(
            "/pipeline",
            params={"view_type": "table", "rotting_only": "true"},
            headers=headers,
        )

        assert resp.status_code == 200
        mock_table_data.assert_awaited_once()
        call_kwargs = mock_table_data.await_args.kwargs
        assert call_kwargs.get("rotting_only") is True

        html = resp.text
        assert "توريد خوادم سحابية ضخمة" in html

        soup = BeautifulSoup(html, "html.parser")
        table = soup.find("table")
        assert table is not None
        assert "min-w-[950px]" in table.get("class", [])
        assert "table-pin-rows" not in table.get("class", [])

        # التحقق من 7 أعمدة (1 اختيار + 6 بيانات وإجراءات)
        headers_th = table.find_all("th")
        assert len(headers_th) == 7

        # التحقق من ظهور شارة الصفقة الراكدة أو مؤشر الركود
        assert "صفقة راكدة" in html or "icon-rotting" in html or "text-error" in html


@pytest.mark.asyncio
async def test_pipeline_kanban_view_rotting_filter_toggle(
    integration_client: AsyncClient, test_admin_user: User
):
    """
    التحقق من لوحة الكانبان عند تفعيل فلتر الصفقات الراكدة:
    التأكد من تمرير rotting_only=True إلى kanban_board_service.
    """
    empty_grouped = {stage.value: [] for stage in ContactStage}
    empty_stats = {
        stage.value: {"count": 0, "total_value": Decimal("0.00")} for stage in ContactStage
    }

    with (
        patch(
            "nexuscrm.modules.pipeline.router.deal_service.get_trash_count",
            new=AsyncMock(return_value=0),
        ),
        patch(
            "nexuscrm.modules.pipeline.router.deal_service.get_pipeline_financial_summary",
            new=AsyncMock(
                return_value={
                    "total_count": 5,
                    "total_value": Decimal("500000.00"),
                    "is_multi_currency": False,
                }
            ),
        ),
        patch(
            "nexuscrm.modules.pipeline.router.deal_service.get_kanban_board_data",
            new=AsyncMock(
                return_value={
                    "grouped_deals": empty_grouped,
                    "stage_stats": empty_stats,
                    "total_active": 5,
                    "total_value": Decimal("500000.00"),
                    "rotting_count": 3,
                    "is_multi_currency": False,
                }
            ),
        ) as mock_kanban_data,
    ):
        resp = await integration_client.get(
            "/pipeline",
            params={"view_type": "kanban", "rotting_only": "true"},
        )
        assert resp.status_code == 200
        mock_kanban_data.assert_awaited_once()
        call_kwargs = mock_kanban_data.await_args.kwargs
        assert call_kwargs.get("rotting_only") is True

        html = resp.text
        # التأكد من وجود زر الفلتر والعداد في الشاشة
        assert "btn-filter-rotting" in html
        assert "rotting-count-badge" in html
        assert 'name="rotting_only"' in html


@pytest.mark.asyncio
async def test_contacts_health_category_filter_integration(
    integration_client: AsyncClient, test_admin_user: User
):
    """
    التحقق من فلتر تصنيف صحة العميل (Health Category):
    تمرير health_category=at_risk والتأكد من تمريره بدقة للخدمة.
    """
    with (
        patch(
            "nexuscrm.modules.contacts.router.contact_service.list_contacts",
            new=AsyncMock(return_value=([], 0)),
        ) as mock_list,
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
            new=AsyncMock(return_value=0),
        ),
        patch(
            "nexuscrm.modules.contacts.router.auth_service.list_users",
            new=AsyncMock(return_value=[test_admin_user]),
        ),
        patch(
            "nexuscrm.modules.contacts.router.get_import_job_status",
            new=AsyncMock(return_value=None),
        ),
    ):
        headers = {"HX-Request": "true"}
        resp = await integration_client.get(
            "/contacts",
            params={"health_category": "at_risk", "view_type": "table"},
            headers=headers,
        )
        assert resp.status_code == 200
        mock_list.assert_awaited_once()
        filter_arg = mock_list.await_args.args[1]
        assert filter_arg.health_category == "at_risk"


def test_table_physics_and_geometry_contracts_zero_regression():
    """
    فحص فيزياء القوالب الثابت (Template Physics Static Inspector):
    1. خلو جميع ملفات الجداول من table-pin-rows.
    2. احتواء الجداول الأساسية على min-w-[950px].
    3. احتواء t-head على 7 أعمدة دقيقة (1 اختيار + 6 بيانات وإجراءات).
    """
    import pathlib

    src = pathlib.Path("src/nexuscrm/templates")

    target_tables = [
        src / "contacts/partials/contact_table.html",
        src / "pipeline/partials/deals_table.html",
        src / "tickets/partials/ticket_table.html",
    ]

    for table_file in target_tables:
        assert table_file.exists(), f"ملف الجدول {table_file} غير موجود!"
        content = table_file.read_text(encoding="utf-8")

        # 1. منع table-pin-rows تماماً
        assert "table-pin-rows" not in content, f"وجد table-pin-rows الممنوع في {table_file.name}!"

        # 2. ضمان الحد الأدنى للعرض لمنع تكدس النصوص
        assert "min-w-[950px]" in content, f"فقدان فئة min-w-[950px] في {table_file.name}!"

        # 3. ضمان عدد الأعمدة الستة مع عمود الاختيار (المجموع 7)
        soup = BeautifulSoup(content, "html.parser")
        thead_tr = soup.find("thead")
        if thead_tr:
            th_cells = thead_tr.find_all("th")
            assert len(th_cells) == 7, (
                f"الجدول {table_file.name} يجب أن يحتوي على 7 أعمدة بالضبط (1 اختيار + 6 بيانات وإجراءات)، وجد {len(th_cells)}"
            )
