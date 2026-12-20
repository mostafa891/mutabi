"""
اختبارات التكامل لمحرك البحث الدلالي والهجين (Semantic & Hybrid Vector Search Tests).
تغطي:
1. تحميل واجهة المستخدم الكاملة والقوالب الجزئية (HTMX).
2. مهام توليد المتجهات الرياضية في الخلفية (ARQ Tasks).
3. البحث الدلالي بالمعنى باللغة العربية (pgvector Cosine Similarity).
4. فلترة النتائج حسب النوع (تذاكر / تفاعلات / الكل).
5. واجهة الـ REST API المنظمة (JSON SearchResponse).
"""

import random
from contextlib import asynccontextmanager

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.contacts.models import (
    Contact,
    ContactEmbedding,
    ContactSource,
    ContactStage,
)
from nexuscrm.modules.interactions.models import (
    Interaction,
    InteractionChannel,
    InteractionEmbedding,
)
from nexuscrm.modules.tickets.models import (
    Ticket,
    TicketEmbedding,
    TicketPriority,
    TicketStatus,
)
from nexuscrm.workers.tasks import (
    generate_contact_embedding_task,
    generate_interaction_embedding_task,
    generate_ticket_embedding_task,
)


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """تجهيز عميل مصادق يحمل كوكيز الجلسة لمستخدم الاختبار."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
async def sample_contact(db_session: AsyncSession) -> Contact:
    """إنشاء جهة اتصال اختبارية لربط التذاكر والتفاعلات بها."""
    rnd = random.randint(100000, 999999)
    contact = Contact(
        name=f"عميل البحث الذكي {rnd}",
        phone=f"+966555{rnd}",
        email=f"search_user_{rnd}@example.com",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
        priority="high",
    )
    db_session.add(contact)
    await db_session.flush()
    await db_session.refresh(contact)
    return contact


@pytest.mark.asyncio
async def test_search_page_html_full(auth_client: AsyncClient):
    """التحقق من تحميل الصفحة الكاملة للبحث الدلالي بنجاح وتوافر عناصر الإدخال الأساسية."""
    response = await auth_client.get("/search")
    assert response.status_code == 200
    assert "text/html" in response.headers.get("content-type", "")
    assert "البحث الدلالي الذكي" in response.text
    assert 'id="global-semantic-search-input"' in response.text
    assert 'id="search-results-container"' in response.text
    assert "ابحث بالمعنى والمفهوم داخل التذاكر ومحادثات العملاء" in response.text


@pytest.mark.asyncio
async def test_search_htmx_partial_empty_query(auth_client: AsyncClient):
    """التحقق من إرجاع القالب الجزئي فقط دون ترويسة HTML الكاملة عند استخدام HTMX مع استعلام فارغ."""
    response = await auth_client.get("/search", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert "<!DOCTYPE html>" not in response.text
    assert "ابحث بالمعنى والمفهوم وليس فقط بالكلمات" in response.text


@pytest.mark.asyncio
async def test_search_api_requires_authentication(client: AsyncClient):
    """التحقق من حماية واجهة الـ API البرمجية ورفض الطلبات غير المصادق عليها."""
    response = await client.get("/search/api?q=test")
    # غير المصادق يعاد توجيهه إلى صفحة تسجيل الدخول (303 أو 302 أو 401)
    assert response.status_code in [302, 303, 307, 401]


@pytest.mark.asyncio
async def test_search_api_validation(auth_client: AsyncClient):
    """التحقق من صحة المدخلات ورفض درجات التطابق غير المنطقية (أكبر من 1.0)."""
    response = await auth_client.get("/search/api?q=test&min_score=1.5")
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_generate_ticket_and_interaction_embeddings_task(
    db_session: AsyncSession,
    sample_contact: Contact,
    test_user: User,
):
    """
    التحقق من عمل مهام ARQ الخلفية لتوليد المتجهات الرياضية:
    1. توليد متجه رياضي للتذكرة وتخزينه بأبعاد 384 في ticket_embeddings.
    2. توليد متجه رياضي للتفاعل وتخزينه بأبعاد 384 في interaction_embeddings.
    """
    # 1. إنشاء تذكرة تجريبية
    ticket = Ticket(
        contact_id=sample_contact.id,
        assigned_to_user_id=test_user.id,
        subject="مشكلة في فشل عملية الدفع ببطاقة مدى",
        description="تظهر رسالة خطأ للعميل عند محاولة خصم المبلغ عبر بوابة الدفع الإلكتروني في المتجر",
        status=TicketStatus.OPEN,
        priority=TicketPriority.HIGH,
    )
    db_session.add(ticket)
    await db_session.flush()
    await db_session.refresh(ticket)

    # 2. إنشاء تفاعل تجريبي
    interaction = Interaction(
        contact_id=sample_contact.id,
        user_id=test_user.id,
        channel=InteractionChannel.PHONE,
        summary="استفسار عن مواعيد شحن وتوصيل الطرود",
        raw_text="اتصل العميل يسأل عن رقم تتبع الشحنة ومتى ستصل إلى مستودع الرياض",
    )
    db_session.add(interaction)
    await db_session.flush()
    await db_session.refresh(interaction)

    # دالة محاكاة session_factory لعزل الاختبار في نفس جلسة Transaction الحالية
    @asynccontextmanager
    async def session_factory_mock():
        yield db_session

    task_ctx = {"session_factory": session_factory_mock}

    # تشغيل مهمة التذكرة
    ticket_task_res = await generate_ticket_embedding_task(task_ctx, ticket.id)
    assert ticket_task_res is True

    # التحقق من حفظ المتجه في جدول ticket_embeddings
    stmt_ticket_emb = select(TicketEmbedding).where(TicketEmbedding.ticket_id == ticket.id)
    ticket_emb = (await db_session.execute(stmt_ticket_emb)).scalar_one_or_none()
    assert ticket_emb is not None
    assert len(ticket_emb.embedding) == 384

    # تشغيل مهمة التفاعل
    interaction_task_res = await generate_interaction_embedding_task(task_ctx, interaction.id)
    assert interaction_task_res is True

    # التحقق من حفظ المتجه في جدول interaction_embeddings
    stmt_interaction_emb = select(InteractionEmbedding).where(
        InteractionEmbedding.interaction_id == interaction.id
    )
    interaction_emb = (await db_session.execute(stmt_interaction_emb)).scalar_one_or_none()
    assert interaction_emb is not None
    assert len(interaction_emb.embedding) == 384

    # تشغيل مهمة العميل
    contact_task_res = await generate_contact_embedding_task(task_ctx, sample_contact.id)
    assert contact_task_res is True

    # التحقق من حفظ المتجه في جدول contact_embeddings
    stmt_contact_emb = select(ContactEmbedding).where(
        ContactEmbedding.contact_id == sample_contact.id
    )
    contact_emb = (await db_session.execute(stmt_contact_emb)).scalar_one_or_none()
    assert contact_emb is not None
    assert len(contact_emb.embedding) == 384


@pytest.mark.asyncio
async def test_semantic_search_contacts(
    auth_client: AsyncClient,
    db_session: AsyncSession,
):
    """التحقق من البحث الدلالي في العملاء وجهات الاتصال بالمعنى والاهتمامات."""
    rnd = random.randint(100000, 999999)
    contact = Contact(
        name=f"فيصل بن سلطان {rnd}",
        company="شركة ركاز للتطوير العقاري والاستثمار",
        job_title="مدير المشاريع الإنشائية الكبرى",
        notes="مهتم بشراء أراض تجارية ومجمعات سكنية فاخرة في شمال الرياض",
        phone=f"+96655{rnd}",
        email=f"faisal_{rnd}@rikaz-estate.com",
        stage=ContactStage.QUALIFIED,
        source=ContactSource.WEBSITE,
    )
    db_session.add(contact)
    await db_session.flush()
    await db_session.refresh(contact)

    @asynccontextmanager
    async def session_factory_mock():
        yield db_session

    task_ctx = {"session_factory": session_factory_mock}
    await generate_contact_embedding_task(task_ctx, contact.id)

    # البحث بالمعنى: "الاستثمار في الفلل والمخططات السكنية"
    response = await auth_client.get(
        "/search/api?q=الاستثمار في الفلل والمخططات السكنية&type=contacts&min_score=0.3"
    )
    assert response.status_code == 200
    data = response.json()
    assert data["total_results"] >= 1
    found = next((item for item in data["items"] if item["id"] == contact.id), None)
    assert found is not None
    assert found["target_type"] == "contact"
    assert found["similarity_score"] > 0.3
    assert f"فيصل بن سلطان {rnd}" in found["title"]
    assert found["metadata"]["company"] == "شركة ركاز للتطوير العقاري والاستثمار"

    # التحقق من ظهور بطاقة العميل في طلب الـ HTMX
    response_htmx = await auth_client.get(
        "/search?q=الاستثمار في الفلل والمخططات السكنية&type=contacts&min_score=0.3",
        headers={"HX-Request": "true"},
    )
    assert response_htmx.status_code == 200
    assert "<!DOCTYPE html>" not in response_htmx.text
    assert f"فيصل بن سلطان {rnd}" in response_htmx.text
    assert "عميل / جهة اتصال" in response_htmx.text


@pytest.mark.asyncio
async def test_semantic_search_similarity_and_filtering(
    auth_client: AsyncClient,
    db_session: AsyncSession,
    sample_contact: Contact,
    test_user: User,
):
    """
    التحقق من البحث الدلالي بالمعنى (Semantic Matching) عبر الـ API:
    - البحث بعبارة مثل 'سداد الفواتير' يجب أن يطابق تذكرة 'بوابة الدفع الإلكتروني' دلالياً بنسبة عالية.
    - التحقق من عمل فلتر النوع (type=tickets مقابل type=interactions).
    """
    # 1. إنشاء تذكرة حول الدفع
    payment_ticket = Ticket(
        contact_id=sample_contact.id,
        assigned_to_user_id=test_user.id,
        subject="مشكلة في بوابة الدفع الإلكتروني والعمليات البنكية",
        description="تعذر إتمام عملية الشراء بواسطة البطاقات البنكية في سلة المشتريات",
        status=TicketStatus.OPEN,
        priority=TicketPriority.URGENT,
    )
    db_session.add(payment_ticket)
    await db_session.flush()
    await db_session.refresh(payment_ticket)

    # 2. إنشاء محادثة حول الشحن والتوصيل
    shipping_interaction = Interaction(
        contact_id=sample_contact.id,
        user_id=test_user.id,
        channel=InteractionChannel.WHATSAPP,
        summary="تتبع الشحنة ومتابعة التوصيل",
        raw_text="العميل يسأل: أين وصلت طلبيتي ولماذا تأخرت شركة الشحن في التسليم؟",
    )
    db_session.add(shipping_interaction)
    await db_session.flush()
    await db_session.refresh(shipping_interaction)

    # توليد المتجهات الرياضية
    @asynccontextmanager
    async def session_factory_mock():
        yield db_session

    task_ctx = {"session_factory": session_factory_mock}
    await generate_ticket_embedding_task(task_ctx, payment_ticket.id)
    await generate_interaction_embedding_task(task_ctx, shipping_interaction.id)

    # البحث عن السداد (دلالياً يطابق التذكرة)
    response_tickets = await auth_client.get(
        "/search/api?q=سداد الفواتير والمشتريات&type=tickets&min_score=0.3"
    )
    assert response_tickets.status_code == 200
    data_tickets = response_tickets.json()
    assert data_tickets["total_results"] >= 1
    found_ticket = next(
        (item for item in data_tickets["items"] if item["id"] == payment_ticket.id), None
    )
    assert found_ticket is not None
    assert found_ticket["target_type"] == "ticket"
    assert found_ticket["similarity_score"] > 0.3
    assert "بوابة الدفع" in found_ticket["title"]

    # البحث عن الشحن (دلالياً يطابق المحادثة)
    response_shipping = await auth_client.get(
        "/search/api?q=متابعة الطرود والتوصيل&type=interactions&min_score=0.3"
    )
    assert response_shipping.status_code == 200
    data_shipping = response_shipping.json()
    assert data_shipping["total_results"] >= 1
    found_interaction = next(
        (item for item in data_shipping["items"] if item["id"] == shipping_interaction.id), None
    )
    assert found_interaction is not None
    assert found_interaction["target_type"] == "interaction"
    assert found_interaction["similarity_score"] > 0.3
    assert "تتبع الشحنة" in found_interaction["title"]

    # التأكد من عزل الفلاتر: البحث عن الشحن في قسم التذاكر فقط لا يعيد تفاعل الشحن
    response_isolation = await auth_client.get(
        "/search/api?q=متابعة الطرود والتوصيل&type=tickets&min_score=0.5"
    )
    assert response_isolation.status_code == 200
    data_isolation = response_isolation.json()
    assert not any(item["id"] == shipping_interaction.id for item in data_isolation["items"])


@pytest.mark.asyncio
async def test_search_page_htmx_with_live_results(
    auth_client: AsyncClient,
    db_session: AsyncSession,
    sample_contact: Contact,
    test_user: User,
):
    """التحقق من إرجاع بطاقات النتائج عبر HTMX عند البحث الفعلي."""
    ticket = Ticket(
        contact_id=sample_contact.id,
        assigned_to_user_id=test_user.id,
        subject="استرجاع المبالغ المالية للحساب",
        description="طلب استرداد القيمة بعد إلغاء الطلب من المتجر",
        status=TicketStatus.OPEN,
        priority=TicketPriority.MEDIUM,
    )
    db_session.add(ticket)
    await db_session.flush()
    await db_session.refresh(ticket)

    @asynccontextmanager
    async def session_factory_mock():
        yield db_session

    await generate_ticket_embedding_task({"session_factory": session_factory_mock}, ticket.id)

    response = await auth_client.get(
        "/search?q=استرجاع المبالغ&type=tickets&min_score=0.3",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "<!DOCTYPE html>" not in response.text
    assert "استرجاع المبالغ المالية" in response.text
    assert "تطابق" in response.text
