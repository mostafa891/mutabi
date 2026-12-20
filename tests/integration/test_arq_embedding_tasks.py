"""
tests/integration/test_arq_embedding_tasks.py
اختبارات تكاملية شاملة وحتمية لمهام توليد المتجهات الدلالية وإرسال الإيميلات في الـ ARQ Workers:
1. generate_ticket_embedding_task (توليد وتحديث، استبعاد is_deleted، والتعامل الآمن مع السجلات غير الموجودة).
2. generate_interaction_embedding_task (توليد وتحديث، استبعاد is_deleted، والتعامل الآمن).
3. generate_contact_embedding_task (توليد وتحديث، استبعاد is_deleted، والتعامل الآمن).
4. generate_deal_embedding_task (توليد وتحديث، استبعاد is_deleted، والتعامل الآمن).
5. reindex_contact_interactions_on_win_task (إعادة فهرسة تفاعلات العميل عند كسب الصفقة واستبعاد المحذوف).
6. send_ticket_reply_email_task (إرسال إيميل الرد عبر Mailer وتأكيد التسليم).
"""

from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.embedding_service import EmbeddingService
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
from nexuscrm.modules.pipeline.models import Deal, DealEmbedding
from nexuscrm.modules.tickets.models import (
    Ticket,
    TicketEmbedding,
    TicketPriority,
    TicketStatus,
)
from nexuscrm.workers.tasks import (
    generate_contact_embedding_task,
    generate_deal_embedding_task,
    generate_interaction_embedding_task,
    generate_ticket_embedding_task,
    reindex_contact_interactions_on_win_task,
    send_ticket_reply_email_task,
)

DETERMINISTIC_VECTOR = [0.05] * 384


class DummySessionContext:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def __aenter__(self) -> AsyncSession:
        return self.session

    async def __aexit__(self, *args):
        pass


@pytest.fixture
def test_ctx(db_session: AsyncSession):
    return {"session_factory": lambda: DummySessionContext(db_session)}


@pytest.fixture(autouse=True)
def mock_embedding_model():
    """محاكاة حتمية وسريعة لنموذج التضمين الرياضي (R^384) لمنع أي بطء أو تنزيل نماذج شبكية."""
    with patch.object(
        EmbeddingService,
        "embed_document",
        new=AsyncMock(return_value=DETERMINISTIC_VECTOR),
    ) as mock:
        yield mock


@pytest.fixture
async def sample_contact(db_session: AsyncSession) -> Contact:
    contact = Contact(
        name="عميل اختبار التضمين",
        phone="+966500998877",
        email="embed_contact@example.com",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
    )
    db_session.add(contact)
    await db_session.commit()
    await db_session.refresh(contact)
    return contact


# ==============================================================================
# 1. Ticket Embedding Task Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_ticket_embedding_lifecycle_and_soft_delete(
    db_session: AsyncSession,
    sample_contact: Contact,
    test_user: User,
    test_ctx: dict,
):
    ticket = Ticket(
        subject="مشكلة فنية في الربط البرمجي للـ API",
        description="تفاصيل التذكرة الفنية",
        status=TicketStatus.OPEN,
        priority=TicketPriority.HIGH,
        contact_id=sample_contact.id,
        assigned_to_user_id=test_user.id,
    )
    db_session.add(ticket)
    await db_session.commit()
    ticket_id = ticket.id

    ctx = test_ctx

    # 1. التوليد الأولي
    success = await generate_ticket_embedding_task(ctx, ticket_id)
    assert success is True

    stmt = select(TicketEmbedding).where(TicketEmbedding.ticket_id == ticket_id)
    emb_res = await db_session.execute(stmt)
    emb = emb_res.scalar_one_or_none()
    assert emb is not None
    assert len(emb.embedding) == 384

    # 2. التحديث الثاني (Idempotent update)
    success_update = await generate_ticket_embedding_task(ctx, ticket_id)
    assert success_update is True

    # 3. استبعاد السجل المحذوف ناعماً
    ticket.is_deleted = True
    await db_session.commit()
    success_deleted = await generate_ticket_embedding_task(ctx, ticket_id)
    assert success_deleted is False

    # 4. السجل غير الموجود يعيد False بأمان دون انهيار الـ Worker
    success_not_found = await generate_ticket_embedding_task(ctx, 9999999)
    assert success_not_found is False


# ==============================================================================
# 2. Interaction Embedding Task Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_interaction_embedding_lifecycle_and_soft_delete(
    db_session: AsyncSession,
    sample_contact: Contact,
    test_user: User,
    test_ctx: dict,
):
    interaction = Interaction(
        contact_id=sample_contact.id,
        user_id=test_user.id,
        channel=InteractionChannel.PHONE,
        raw_text="مكالمة هاتفية لمناقشة تجديد العقد السنوي",
        summary="ملخص المكالمة السريعة",
    )
    db_session.add(interaction)
    await db_session.commit()
    interaction_id = interaction.id

    ctx = test_ctx

    # 1. التوليد الأولي
    success = await generate_interaction_embedding_task(ctx, interaction_id)
    assert success is True

    stmt = select(InteractionEmbedding).where(InteractionEmbedding.interaction_id == interaction_id)
    res = await db_session.execute(stmt)
    emb = res.scalar_one_or_none()
    assert emb is not None
    assert len(emb.embedding) == 384

    # 2. السجل المحذوف ناعماً
    interaction.is_deleted = True
    await db_session.commit()
    assert await generate_interaction_embedding_task(ctx, interaction_id) is False

    # 3. سجل غير موجود
    assert await generate_interaction_embedding_task(ctx, 9999999) is False


# ==============================================================================
# 3. Contact Embedding Task Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_contact_embedding_lifecycle_and_soft_delete(
    db_session: AsyncSession,
    test_ctx: dict,
):
    contact = Contact(
        name="سارة المنصور",
        phone="+966555443322",
        email="sara_almansoor@example.com",
        stage=ContactStage.QUALIFIED,
        company="شركة الأفق للتقنية",
        job_title="مدير التقنية",
        notes="مفتاح قرار الشراء والميزانية السنوية",
    )
    db_session.add(contact)
    await db_session.commit()
    contact_id = contact.id

    ctx = test_ctx

    # 1. توليد المتجه
    success = await generate_contact_embedding_task(ctx, contact_id)
    assert success is True

    stmt = select(ContactEmbedding).where(ContactEmbedding.contact_id == contact_id)
    res = await db_session.execute(stmt)
    emb = res.scalar_one_or_none()
    assert emb is not None
    assert len(emb.embedding) == 384

    # 2. الحذف الناعم
    contact.is_deleted = True
    await db_session.commit()
    assert await generate_contact_embedding_task(ctx, contact_id) is False

    # 3. غير موجود
    assert await generate_contact_embedding_task(ctx, 9999999) is False


# ==============================================================================
# 4. Deal Embedding Task Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_deal_embedding_lifecycle_and_soft_delete(
    db_session: AsyncSession,
    sample_contact: Contact,
    test_user: User,
    test_ctx: dict,
):
    deal = Deal(
        title="عقد توريد البرمجيات المؤسسية",
        value=150000.0,
        currency="SAR",
        stage=ContactStage.PROPOSAL,
        contact_id=sample_contact.id,
        assigned_to_user_id=test_user.id,
        notes="مراجعة مسودة العقد القانوني",
    )
    db_session.add(deal)
    await db_session.commit()
    deal_id = deal.id

    ctx = test_ctx

    # 1. توليد المتجه
    success = await generate_deal_embedding_task(ctx, deal_id)
    assert success is True

    stmt = select(DealEmbedding).where(DealEmbedding.deal_id == deal_id)
    res = await db_session.execute(stmt)
    emb = res.scalar_one_or_none()
    assert emb is not None
    assert len(emb.embedding) == 384

    # 2. الحذف الناعم
    deal.is_deleted = True
    await db_session.commit()
    assert await generate_deal_embedding_task(ctx, deal_id) is False

    # 3. غير موجود
    assert await generate_deal_embedding_task(ctx, 9999999) is False


# ==============================================================================
# 5. Outcome Reindexing on Deal Win
# ==============================================================================


@pytest.mark.asyncio
async def test_reindex_contact_interactions_on_win_task(
    db_session: AsyncSession,
    sample_contact: Contact,
    test_user: User,
    test_ctx: dict,
):
    inter1 = Interaction(
        contact_id=sample_contact.id,
        user_id=test_user.id,
        channel=InteractionChannel.EMAIL,
        raw_text="تم إرسال عرض السعر المعدل",
        summary="عرض السعر",
    )
    inter2 = Interaction(
        contact_id=sample_contact.id,
        user_id=test_user.id,
        channel=InteractionChannel.MEETING,
        raw_text="اجتماع توقيع الاتفاقية",
        summary="اجتماع توقيع",
        is_deleted=True,  # محذوف ناعماً
    )
    db_session.add_all([inter1, inter2])
    await db_session.commit()

    ctx = test_ctx
    success = await reindex_contact_interactions_on_win_task(ctx, sample_contact.id)
    assert success is True

    # التحقق من أن inter1 النشط تم توليد متجه له
    stmt1 = select(InteractionEmbedding).where(InteractionEmbedding.interaction_id == inter1.id)
    res1 = await db_session.execute(stmt1)
    assert res1.scalar_one_or_none() is not None

    # التحقق من أن inter2 المحذوف ناعماً تم استبعاده
    stmt2 = select(InteractionEmbedding).where(InteractionEmbedding.interaction_id == inter2.id)
    res2 = await db_session.execute(stmt2)
    assert res2.scalar_one_or_none() is None

    # عميل ليس لديه تفاعلات
    assert await reindex_contact_interactions_on_win_task(ctx, 9999999) is False


# ==============================================================================
# 6. Ticket Reply Email Task
# ==============================================================================


@pytest.mark.asyncio
async def test_send_ticket_reply_email_task_execution():
    from nexuscrm.core.mailer import mailer_service

    with patch.object(
        mailer_service,
        "send_email",
        new=AsyncMock(return_value={"status": "sent", "to": "client@example.com", "dry_run": True}),
    ) as mock_send:
        ctx = {}
        res = await send_ticket_reply_email_task(
            ctx=ctx,
            to_email="client@example.com",
            ticket_id=42,
            ticket_subject="استفسار عن الفاتورة",
            reply_content="تم حل المشكلة وتعديل الفاتورة بنجاح.",
        )

        assert res["status"] == "sent"
        assert res["to"] == "client@example.com"
        mock_send.assert_awaited_once()
