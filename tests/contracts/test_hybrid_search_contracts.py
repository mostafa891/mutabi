"""Contract tests for pgvector + pg_trgm hybrid search, RRF fusion, and filter persistence."""

import os
import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import jinja2
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.core.templates import templates
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.pipeline.models import Deal, DealStage
from nexuscrm.modules.search.repository import search_repository
from nexuscrm.modules.search.schemas import SearchResponse, SearchResultItem, SearchTargetType
from nexuscrm.modules.search.service import search_service
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus

# =============================================================================
# FIXTURES
# =============================================================================


@pytest.fixture
async def search_admin_user(db_session: AsyncSession) -> User:
    user = User(
        email=f"search_admin_{uuid.uuid4().hex[:8]}@nexuscrm.com",
        hashed_password="hashed_pw_test",
        full_name="مدير البحث الهجين",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def search_agent_user(db_session: AsyncSession) -> User:
    user = User(
        email=f"search_agent_{uuid.uuid4().hex[:8]}@nexuscrm.com",
        hashed_password="hashed_pw_test",
        full_name="موظف المبيعات والدعم",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
def admin_client(client: AsyncClient, search_admin_user: User) -> AsyncClient:
    token = create_access_token(subject=search_admin_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
def agent_client(client: AsyncClient, search_agent_user: User) -> AsyncClient:
    token = create_access_token(subject=search_agent_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


# =============================================================================
# TIER 1: STRICT JINJA2 TEMPLATE RENDERING
# =============================================================================


def test_tier1_strict_jinja2_rendering_search_templates():
    """التحقق من خلو قوالب البحث من أي أخطاء أو متغيرات مفقودة تحت بيئة StrictUndefined."""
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
        email="searcher@example.com",
        full_name="مستخدم البحث",
        role=UserRole.ADMIN,
        is_active=True,
    )

    item_ticket = SearchResultItem(
        id=101,
        target_type="ticket",
        type_label="تذكرة دعم فني",
        title="مشكلة في بوابة الدفع الإلكتروني",
        snippet="العميل يواجه خطأ 500 عند محاولة تسديد الفاتورة عبر مدى.",
        similarity_score=0.91,
        similarity_percent=91,
        badge_variant="success",
        url="/tickets?search=مشكلة في بوابة الدفع",
        created_at=datetime.now(UTC),
        contact_name="شركة المدى السريع",
        match_reason="بحث هجين (RRF)",
        metadata={"status": "open", "priority": "urgent"},
    )

    item_deal = SearchResultItem(
        id=202,
        target_type="deal",
        type_label="صفقة بيعية",
        title="تطوير منصة التجارة الإلكترونية (50,000.00 SAR)",
        snippet="المرحلة: تفاوض — اتفاق مبدئي على العقد السنوي.",
        similarity_score=0.84,
        similarity_percent=84,
        badge_variant="accent",
        url="/pipeline/deals/202",
        created_at=datetime.now(UTC),
        contact_name="مؤسسة النور",
        match_reason="بحث هجين (RRF)",
        metadata={"stage": "negotiation", "value": "50000.00", "currency": "SAR"},
    )

    item_contact = SearchResultItem(
        id=303,
        target_type="contact",
        type_label="عميل",
        title="أحمد عبد الله (شركة الابتكار)",
        snippet="مدير تقنية المعلومات — 0501234567 | ahmed@innovation.sa",
        similarity_score=0.88,
        similarity_percent=88,
        badge_variant="info",
        url="/contacts/303",
        created_at=datetime.now(UTC),
        contact_name="أحمد عبد الله",
        match_reason="تطابق دلالي بالمعنى",
        metadata={"stage": "opportunity", "phone": "0501234567"},
    )

    response_with_results = SearchResponse(
        query="بوابة الدفع",
        target_type=SearchTargetType.ALL,
        total_results=3,
        execution_time_ms=12.45,
        items=[item_ticket, item_deal, item_contact],
    )

    mock_request = MagicMock()
    mock_request.url.path = "/search"
    mock_request.query_params = {}
    mock_request.headers = {}
    mock_request.state = MagicMock()

    # 1. results.html مع نتائج حية وتمايز الأنواع الأربعة
    tmpl_results = strict_env.get_template("search/partials/results.html")
    html_results = tmpl_results.render(
        request=mock_request,
        query="بوابة الدفع",
        result=response_with_results,
    )
    assert "مشكلة في بوابة الدفع الإلكتروني" in html_results
    assert "تطوير منصة التجارة الإلكترونية" in html_results
    assert "أحمد عبد الله" in html_results
    assert "بحث هجين (RRF)" in html_results
    assert "تطابق دلالي بالمعنى" in html_results
    assert "tabular-nums" in html_results
    assert "<bdi dir=" in html_results

    # 2. results.html بدون استعلام (الحالة الابتدائية)
    html_empty_query = tmpl_results.render(
        request=mock_request,
        query="",
        result=None,
    )
    assert "ابحث في محتوى النظام بذكاء" in html_empty_query or "البحث" in html_empty_query

    # 3. results.html مع استعلام ولكن بدون أي نتائج (حالة الفراغ)
    empty_response = SearchResponse(
        query="كلمة غير موجودة بتاتاً",
        target_type=SearchTargetType.ALL,
        total_results=0,
        execution_time_ms=4.12,
        items=[],
    )
    html_no_results = tmpl_results.render(
        request=mock_request,
        query="كلمة غير موجودة بتاتاً",
        result=empty_response,
    )
    assert "لم نجد نتائج مطابقة دلالياً" in html_no_results

    # 4. index.html الصفحة الكاملة
    tmpl_index = strict_env.get_template("search/index.html")
    html_index = tmpl_index.render(
        request=mock_request,
        current_user=mock_user,
        query="بوابة الدفع",
        target_type="all",
        min_score=0.50,
        result=response_with_results,
        static_version="1.0",
    )
    assert 'id="global-semantic-search-input"' in html_index
    assert 'value="بوابة الدفع"' in html_index
    assert 'id="btn-clear-search"' in html_index
    assert 'hx-get="/search"' in html_index


# =============================================================================
# TIER 2: BACKEND ARCHITECTURE & SOFT DELETE & ZERO LAZY LOADING
# =============================================================================


@pytest.mark.asyncio
async def test_tier2_soft_delete_and_zero_lazy_loading(
    db_session: AsyncSession,
    search_admin_user: User,
):
    """التحقق من استبعاد المحذوفات ناعماً وتحميل العلاقات المفردة والمجموعات مسبقاً."""
    # 1. إنشاء عميل نشط وعميل محذوف ناعماً
    active_contact = Contact(
        name=f"عميل نشط للبحث {uuid.uuid4().hex[:6]}",
        email=f"active_{uuid.uuid4().hex[:8]}@example.com",
        phone="0507771122",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
        is_deleted=False,
    )
    deleted_contact = Contact(
        name=f"عميل محذوف ناعماً {uuid.uuid4().hex[:6]}",
        email=f"deleted_{uuid.uuid4().hex[:8]}@example.com",
        phone="0507773344",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
        is_deleted=True,
    )
    db_session.add_all([active_contact, deleted_contact])
    await db_session.flush()

    # 2. إنشاء تذكرة نشطة وأخرى محذوفة
    active_ticket = Ticket(
        subject=f"تذكرة نشطة {uuid.uuid4().hex[:6]}",
        description="تفاصيل التذكرة النشطة للبحث",
        priority=TicketPriority.MEDIUM,
        status=TicketStatus.OPEN,
        contact_id=active_contact.id,
        is_deleted=False,
    )
    deleted_ticket = Ticket(
        subject=f"تذكرة محذوفة {uuid.uuid4().hex[:6]}",
        description="تفاصيل التذكرة المحذوفة",
        priority=TicketPriority.LOW,
        status=TicketStatus.CLOSED,
        contact_id=active_contact.id,
        is_deleted=True,
    )
    db_session.add_all([active_ticket, deleted_ticket])

    # 3. إنشاء صفقة نشطة وأخرى محذوفة
    active_deal = Deal(
        title=f"صفقة نشطة للبحث {uuid.uuid4().hex[:6]}",
        value=Decimal("15000.00"),
        currency="SAR",
        stage=DealStage.LEAD,
        contact_id=active_contact.id,
        is_deleted=False,
    )
    deleted_deal = Deal(
        title=f"صفقة محذوفة {uuid.uuid4().hex[:6]}",
        value=Decimal("5000.00"),
        currency="SAR",
        stage=DealStage.LOST,
        lost_reason="الميزانية غير كافية لدى العميل",
        contact_id=active_contact.id,
        is_deleted=True,
    )
    db_session.add_all([active_deal, deleted_deal])
    await db_session.commit()

    # البحث في التذاكر والتحقق من استبعاد التذكرة المحذوفة ناعماً
    ticket_results = await search_repository.search_tickets(
        db_session,
        query_vector=[],
        query_text=active_ticket.subject,
        actor=search_admin_user,
    )
    ticket_ids = [t.id for t, _ in ticket_results]
    assert active_ticket.id in ticket_ids
    assert deleted_ticket.id not in ticket_ids

    # التحقق من أن تذكرة النتيجة محمل معها العميل مسبقاً (Zero Lazy Loading)
    matched_ticket = next(t for t, _ in ticket_results if t.id == active_ticket.id)
    assert matched_ticket.contact is not None
    assert matched_ticket.contact.id == active_contact.id

    # البحث في جهات الاتصال والتحقق من استبعاد المحذوف ناعماً
    contact_results = await search_repository.search_contacts(
        db_session,
        query_vector=[],
        query_text=active_contact.name,
        actor=search_admin_user,
    )
    contact_ids = [c.id for c, _ in contact_results]
    assert active_contact.id in contact_ids
    assert deleted_contact.id not in contact_ids

    # البحث في الصفقات والتحقق من استبعاد المحذوفة ناعماً
    deal_results = await search_repository.search_deals(
        db_session,
        query_vector=[],
        query_text=active_deal.title,
        actor=search_admin_user,
    )
    deal_ids = [d.id for d, _ in deal_results]
    assert active_deal.id in deal_ids
    assert deleted_deal.id not in deal_ids


@pytest.mark.asyncio
async def test_tier2_rbac_scoping_for_non_admin_users(
    db_session: AsyncSession,
    search_admin_user: User,
    search_agent_user: User,
):
    """التحقق من عزل الصفقات والتذاكر حسب صلاحيات الموظف (RBAC Scoping)."""
    # إنشاء عميل مرتبط بالصفقات
    contact = Contact(
        name=f"عميل لصفقات RBAC {uuid.uuid4().hex[:6]}",
        email=f"rbac_{uuid.uuid4().hex[:8]}@example.com",
        phone="0508889900",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
        is_deleted=False,
    )
    db_session.add(contact)
    await db_session.flush()

    # إنشاء صفقة مسندة للمدير وصفقة مسندة للموظف
    # استخدام معرّف فريد مشترك في كلا العنوانين لضمان عزل نتائج البحث عن بيانات الـ seed
    unique_marker = uuid.uuid4().hex[:10]
    deal_admin = Deal(
        title=f"صفقة سرية للمدير {unique_marker}",
        value=Decimal("100000.00"),
        currency="SAR",
        stage=DealStage.PROPOSAL,
        contact_id=contact.id,
        assigned_to_user_id=search_admin_user.id,
        is_deleted=False,
    )
    deal_agent = Deal(
        title=f"صفقة الموظف المكلف {unique_marker}",
        value=Decimal("20000.00"),
        currency="SAR",
        stage=DealStage.QUALIFIED,
        contact_id=contact.id,
        assigned_to_user_id=search_agent_user.id,
        is_deleted=False,
    )
    db_session.add_all([deal_admin, deal_agent])
    await db_session.commit()

    # الموظف العادي يبحث: يجب ألا تظهر له صفقة المدير
    agent_results = await search_repository.search_deals(
        db_session,
        query_vector=[],
        query_text=unique_marker,
        actor=search_agent_user,
    )
    agent_deal_ids = [d.id for d, _ in agent_results]
    assert deal_agent.id in agent_deal_ids
    assert deal_admin.id not in agent_deal_ids

    # المدير يبحث: تظهر له كافة الصفقات
    admin_results = await search_repository.search_deals(
        db_session,
        query_vector=[],
        query_text=unique_marker,
        actor=search_admin_user,
    )
    admin_deal_ids = [d.id for d, _ in admin_results]
    assert deal_agent.id in admin_deal_ids
    assert deal_admin.id in admin_deal_ids


# =============================================================================
# TIER 3: RRF k=60, MATCH ATTRIBUTION & ARABIC NORMALIZATION
# =============================================================================


@pytest.mark.asyncio
async def test_tier3_arabic_normalization_retrieval(
    db_session: AsyncSession,
    search_admin_user: User,
):
    """التحقق من نجاح البحث والتطبيع العربي (الهمزات إ/أ/آ/ا والتاء المربوطة ة/ه والياء ى/ي)."""
    # عميل باسم مكتوب بالهمزة والتاء المربوطة
    contact = Contact(
        name=f"إبراهيم أحمد الأحمدي {uuid.uuid4().hex[:4]}",
        email=f"ibrahim_{uuid.uuid4().hex[:6]}@domain.sa",
        phone="0551122334",
        company="مؤسسة التقنية والبرمجة",
        notes="عميل مهتم بأنظمة خدمة العملاء",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
        is_deleted=False,
    )
    db_session.add(contact)
    await db_session.commit()

    # البحث بكتابة مجردة بدون همزة: 'ابراهيم احمد الاحمدي'
    query_unnormalized = "ابراهيم احمد الاحمدي"
    results = await search_service.search(
        db=db_session,
        query=query_unnormalized,
        actor=search_admin_user,
        target_type=SearchTargetType.CONTACTS,
    )
    assert results.total_results > 0
    matched_ids = [item.id for item in results.items]
    assert contact.id in matched_ids

    # فحص Match Attribution
    first_item = next(item for item in results.items if item.id == contact.id)
    assert first_item.match_reason is not None
    assert "بحث هجين" in first_item.match_reason or "تطابق" in first_item.match_reason


@pytest.mark.asyncio
async def test_tier3_deals_search_target_and_attribution(
    db_session: AsyncSession,
    search_admin_user: User,
):
    """التحقق من تمايز البحث في الصفقات بالـ target_type=deals ومطابقة السعر والعملة والشارات."""
    # إنشاء عميل مرتبط بالصفقة
    contact = Contact(
        name=f"عميل صفقة سحابية {uuid.uuid4().hex[:6]}",
        email=f"cloud_{uuid.uuid4().hex[:8]}@example.com",
        phone="0506665544",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
        is_deleted=False,
    )
    db_session.add(contact)
    await db_session.flush()

    deal = Deal(
        title=f"عقد توريد خوادم سحابية {uuid.uuid4().hex[:6]}",
        value=Decimal("75000.00"),
        currency="SAR",
        stage=DealStage.NEGOTIATION,
        notes="تشمل الدعم الفني المتقدم وضمان استقرار الخدمة",
        contact_id=contact.id,
        assigned_to_user_id=search_admin_user.id,
        is_deleted=False,
    )
    db_session.add(deal)
    await db_session.commit()

    results = await search_service.search(
        db=db_session,
        query="توريد خوادم سحابية",
        actor=search_admin_user,
        target_type=SearchTargetType.DEALS,
    )
    assert results.total_results > 0
    deal_item = next((item for item in results.items if item.id == deal.id), None)
    assert deal_item is not None
    assert deal_item.target_type == "deal"
    assert deal_item.type_label == "صفقة بيعية"
    assert deal_item.badge_variant in ("accent", "secondary", "neutral")
    assert deal_item.match_reason is not None
    assert "SAR" in deal_item.title


# =============================================================================
# TIER 4: BAYMARD UX PERSISTENCE, RTL CLEAR BUTTON & PURE SVG
# =============================================================================


@pytest.mark.asyncio
async def test_tier4_baymard_rule34_query_persistence_in_dom(admin_client: AsyncClient):
    """التحقق من القاعدة 34 (Baymard): بقاء كلمة البحث داخل <input value="..."> بعد التنفيذ وعدم مسحها."""
    test_query = "استفسار الفاتورة الضريبية"
    resp = await admin_client.get(f"/search?q={test_query}")
    assert resp.status_code == 200
    assert f'value="{test_query}"' in resp.text
    assert 'id="global-semantic-search-input"' in resp.text


def test_tier4_baymard_rule35_rtl_safe_clear_button_geometry():
    """التحقق من القاعدة 35 (Baymard): تموضع زر المسح الفوري 'X' بحشوة آمنة لا تتداخل مع النص العربي (RTL-Safe)."""
    index_path = "src/nexuscrm/templates/search/index.html"
    with open(index_path, encoding="utf-8") as f:
        html = f.read()

    # التحقق من أن الحقل يمتلك حشوة طرفية واسعة (pe-12 = 48px) لمنع تداخل النص مع الزر
    assert "pe-12" in html or "pe-14" in html

    # التحقق من وجود زر المسح الصريح
    assert 'id="btn-clear-search"' in html
    assert 'onclick="clearSearch()"' in html

    # التحقق من أن الأيقونة المستخدمة Pure SVG
    assert "<svg" in html
    assert 'xmlns="http://www.w3.org/2000/svg"' in html or 'viewBox="0 0 24 24"' in html


def test_tier4_baymard_rule36_filter_persistence_in_htmx_includes():
    """التحقق من القاعدة 36 (Baymard): إرسال نوع الفلتر والحد الأدنى في استعلامات الـ HTMX."""
    index_path = "src/nexuscrm/templates/search/index.html"
    with open(index_path, encoding="utf-8") as f:
        html = f.read()

    # التأكد من تضمين حقول الفلترة التلقائية عند إرسال أي حرف
    assert 'hx-include="#search-target-type-input, #search-min-score-input"' in html
    assert 'name="type"' in html
    assert 'name="min_score"' in html


def test_tier4_zero_unicode_emojis_in_search_module():
    """التحقق من خلو ملفات وقوالب البحث تماماً من أي رموز تعبيرية نصية."""
    emoji_pattern = re.compile(r"[\U00010000-\U0010ffff]")

    targets = [
        "src/nexuscrm/templates/search",
        "src/nexuscrm/modules/search",
    ]

    found_emojis = []
    for target in targets:
        for root, _, files in os.walk(target):
            if "__pycache__" in root:
                continue
            for file in files:
                if file.endswith((".html", ".py")):
                    filepath = os.path.join(root, file)
                    with open(filepath, encoding="utf-8", errors="ignore") as f:
                        for line_no, line in enumerate(f, 1):
                            matches = emoji_pattern.findall(line)
                            if matches:
                                found_emojis.append((filepath, line_no, matches, line.strip()))

    assert len(found_emojis) == 0, f"تم العثور على إيموجي نصي في موديول البحث: {found_emojis}"
