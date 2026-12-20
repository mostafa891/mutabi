"""اختبارات محاكاة الأعطال ومرونة النظام ومقاومة الانهيار (Chaos Engineering & Resilience Suite).

يغطي هذا الملف سيناريوهات الأعطال الواقعية وفق معايير هندسة الاعتمادية (Site Reliability Engineering):
1. انقطاع أو تعطل خدمة الذاكرة المؤقتة Redis:
   - التحقق من عمل محدد الطلبات (Rate Limiter) بنمط السماح الآمن (Fail-Open) دون إسقاط طلبات المستخدمين بكود 500.
   - التحقق من إنشاء التذاكر والعملاء بسلاسة تامة حتى لو كان طابور مهام ARQ / Redis غير متصل.
   - التحقق من معالجة مخزن الرموز (TokenStore) لانقطاع Redis بأمان.
2. انقطاع أو تعطل خدمة الذكاء الاصطناعي (AI Embedding Service):
   - التحقق من الرجوع التلقائي (Fallback) إلى الموديل المحلي FastEmbed عند تعذر الوصول لخادم الذكاء الاصطناعي الخارجي.
   - التحقق من الرجوع إلى البحث النصي المباشر (Full-Text Search / ILIKE) عند تعذر توليد المتجهات الرياضية.
3. تكرار المهام الخلفية ومقاومة الازدواجية (Worker Task Idempotency):
   - التحقق من أن تكرار تنفيذ مهام توليد المتجهات للتذاكر والعملاء لا يسبب ازدواجية السجلات في قاعدة البيانات (Upsert Guarantee).
   - التحقق من إدارة أعطال محرك مسارات العمل (Workflow Engine) وتوثيق الخطأ في سجل الجلسة (FAILED State) دون انهيار المعالج.
"""

import uuid
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.embedding_service import EmbeddingService
from nexuscrm.core.limiter import check_rate_limit
from nexuscrm.core.security import create_access_token
from nexuscrm.core.token_store import token_store
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.contacts.models import Contact, ContactEmbedding, ContactSource, ContactStage
from nexuscrm.modules.search.service import SearchService
from nexuscrm.modules.tickets.models import Ticket, TicketEmbedding, TicketPriority, TicketStatus
from nexuscrm.modules.tickets.schemas import TicketCreate
from nexuscrm.modules.tickets.service import ticket_service
from nexuscrm.modules.workflows.engine import workflow_engine
from nexuscrm.modules.workflows.models import (
    Workflow,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowTriggerType,
)
from nexuscrm.workers.queue import enqueue_ticket_embedding
from nexuscrm.workers.tasks import (
    generate_contact_embedding_task,
    generate_ticket_embedding_task,
)

# ==============================================================================
# Fixtures
# ==============================================================================


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """عميل HTTP مصادق يحمل كوكيز الجلسة."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
async def sample_contact(db_session: AsyncSession, test_user: User) -> Contact:
    """عميل مسجل للاختبار."""
    contact = Contact(
        name="سلطان النمري",
        phone="+966500000002",
        email=f"sultan_{uuid.uuid4().hex[:6]}@example.com",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
        owner_id=test_user.id,
        is_deleted=False,
    )
    db_session.add(contact)
    await db_session.flush()
    await db_session.refresh(contact)
    return contact


@pytest.fixture
async def sample_ticket(db_session: AsyncSession, sample_contact: Contact) -> Ticket:
    """تذكرة دعم مسجلة للاختبار."""
    tag = uuid.uuid4().hex[:6]
    ticket = Ticket(
        subject=f"عطل في الربط الشبكي للسيرفر {tag}",
        description="انقطاع الاتصال بين الخادم وقاعدة البيانات الرئيسية",
        priority=TicketPriority.URGENT,
        status=TicketStatus.OPEN,
        contact_id=sample_contact.id,
        is_deleted=False,
    )
    db_session.add(ticket)
    await db_session.flush()
    await db_session.refresh(ticket)
    return ticket


# ==============================================================================
# 1. اختبارات انقطاع Redis والمرونة (Redis Outage & Fail-Open)
# ==============================================================================


@pytest.mark.asyncio
async def test_redis_outage_rate_limiter_fails_open():
    """
    التحقق من أن محدد الطلبات RateLimiter يفشل بأمان (Fail-Open)
    عند تعذر الاتصال بـ Redis أو حدوث انقطاع شبكي، دون إيقاف الخدمة.
    """
    with patch("nexuscrm.core.limiter.get_redis_client") as mock_redis_getter:
        mock_client = AsyncMock()
        mock_client.eval.side_effect = ConnectionError(
            "Could not connect to Redis: Connection refused"
        )
        mock_redis_getter.return_value = mock_client

        # استدعاء دالة فحص المعدل
        is_allowed, remaining, retry_after = await check_rate_limit(
            client_id="test_client_ip",
            action="login",
            limit=5,
            window_seconds=60,
        )

        # يجب أن يسمح بالطلب (is_allowed = True) لتجنب حجب المستخدمين الأبرياء أثناء عطل Redis
        assert is_allowed is True
        assert remaining == 5
        assert retry_after == 0


@pytest.mark.asyncio
async def test_redis_outage_token_store_returns_safe_default():
    """
    التحقق من أن مخزن الرموز TokenStore يتعامل مع انقطاع Redis بسلاسة
    ويُرجع False أو معالجة آمنة دون إلقاء استثناء غير معالج.
    """
    with patch("nexuscrm.core.token_store.get_redis_client") as mock_redis_getter:
        mock_client = AsyncMock()
        mock_client.set.side_effect = ConnectionError("Redis unreachable")
        mock_client.get.side_effect = ConnectionError("Redis unreachable")
        mock_redis_getter.return_value = mock_client

        stored = await token_store.store_refresh_token(
            user_id=1,
            jti="sample_jti",
            ttl_seconds=3600,
        )
        assert stored is False

        is_valid = await token_store.is_refresh_token_valid(user_id=1, jti="sample_jti")
        # في حال انقطاع Redis المؤقت يفشل بنمط Fail-Open ويُرجع True لمنع طرد الجلسات النشطة
        assert is_valid is True


@pytest.mark.asyncio
async def test_redis_outage_enqueue_embedding_does_not_break_ticket_creation(
    db_session: AsyncSession,
    sample_contact: Contact,
):
    """
    التحقق من أن انقطاع Redis أثناء إدراج مهمة المتجهات (enqueue_ticket_embedding)
    لا يمنع إنشاء التذكرة وحفظها في قاعدة البيانات بنجاح للمستخدم.
    """
    with patch("nexuscrm.workers.queue.get_arq_pool") as mock_get_pool:
        mock_get_pool.side_effect = ConnectionError("Redis ARQ pool unavailable")

        # محاولة إدراج المهمة مباشرة
        job_id = await enqueue_ticket_embedding(ticket_id=999)
        assert job_id is None  # يفشل بنعومة ويُرجع None

        # إنشاء تذكرة كاملة عبر TicketService
        ticket_in = TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة أثناء انقطاع طابور Redis",
            description="يجب حفظ التذكرة في DB حتى لو كان Redis معطلاً",
            priority=TicketPriority.MEDIUM,
        )
        created_ticket = await ticket_service.create_ticket(db_session, ticket_in)
        assert created_ticket is not None
        assert created_ticket.id is not None
        assert created_ticket.subject == "تذكرة أثناء انقطاع طابور Redis"


# ==============================================================================
# 2. اختبارات مرونة خدمة الذكاء الاصطناعي والبحث الهجين (AI & Search Fallback)
# ==============================================================================


@pytest.mark.asyncio
async def test_embedding_service_remote_ai_outage_fallback():
    """
    التحقق من أنه عند تعيين AI_SERVICE_URL وكان الخادم الخارجي معطلاً،
    تتراجع الخدمة تلقائياً للتنفيذ المحلي عبر FastEmbed دون إلقاء خطأ.
    """
    with patch.dict("os.environ", {"AI_SERVICE_URL": "http://invalid-ai-host.local:9999"}):
        vectors = await EmbeddingService.embed_texts(["استفسار عن خطط الدعم الفني"])
        assert len(vectors) == 1
        assert len(vectors[0]) == EmbeddingService.VECTOR_DIM
        # التأكد من أن القيم أرقام حقيقية وليست أصفاراً فارغة
        assert any(v != 0.0 for v in vectors[0])


@pytest.mark.asyncio
async def test_hybrid_search_fallback_on_text_matching(
    db_session: AsyncSession,
    sample_ticket: Ticket,
):
    """
    التحقق من أن البحث الهجين يجد التذكرة بناءً على المطابقة النصية (ILIKE / Full-text)
    حتى لو كان متجه البحث صفرياً أو غير متطابق هندسياً.
    """
    search_service = SearchService()

    # محاكاة توليد متجه صفري (صفر تشابه دلالي)
    with patch.object(
        EmbeddingService,
        "embed_query",
        new_callable=AsyncMock,
        return_value=[0.0] * EmbeddingService.VECTOR_DIM,
    ):
        results = await search_service.search(
            db=db_session,
            query=sample_ticket.subject,  # كلمات موجودة في موضوع التذكرة المعنية
            min_similarity=0.99,  # قيمة مستحيلة على المتجه الصفري
        )

        assert results.total_results >= 1
        matched_ids = [item.id for item in results.items]
        assert sample_ticket.id in matched_ids


# ==============================================================================
# 3. اختبارات ثبات المهام الخلفية وتكرار التنفيذ (Worker Task Idempotency)
# ==============================================================================


@pytest.mark.asyncio
async def test_generate_ticket_embedding_task_is_idempotent(
    db_session: AsyncSession,
    sample_ticket: Ticket,
):
    """
    التحقق من خاصية الـ Idempotency:
    تنفيذ مهمة توليد المتجه لتذكرة مرتين متتاليتين ينتج عنه سجل واحد فقط
    دون حدوث IntegrityError أو تكرار الصفوف في جدول ticket_embeddings.
    """
    # تجهيز session_factory مزيف يرجع جلسة الاختبار نفسها
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def mock_session_factory():
        yield db_session

    ctx: dict[str, Any] = {"session_factory": mock_session_factory}

    # التنفيذ الأول
    res1 = await generate_ticket_embedding_task(ctx, sample_ticket.id)
    assert res1 is True

    # التنفيذ الثاني (محاكاة لإعادة تشغيل المهمة بعد انهيار مؤقت)
    res2 = await generate_ticket_embedding_task(ctx, sample_ticket.id)
    assert res2 is True

    # فحص عدد السجلات في قاعدة البيانات
    stmt = select(TicketEmbedding).where(TicketEmbedding.ticket_id == sample_ticket.id)
    embeddings = (await db_session.execute(stmt)).scalars().all()

    assert len(embeddings) == 1
    assert embeddings[0].embedding is not None
    assert len(embeddings[0].embedding) == EmbeddingService.VECTOR_DIM


@pytest.mark.asyncio
async def test_generate_contact_embedding_task_is_idempotent(
    db_session: AsyncSession,
    sample_contact: Contact,
):
    """
    التحقق من خاصية الـ Idempotency لمهمة توليد متجهات العملاء:
    التنفيذ المتكرر يحدث السجل القائم دون إدخال تكرارات.
    """
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def mock_session_factory():
        yield db_session

    ctx: dict[str, Any] = {"session_factory": mock_session_factory}

    res1 = await generate_contact_embedding_task(ctx, sample_contact.id)
    assert res1 is True

    res2 = await generate_contact_embedding_task(ctx, sample_contact.id)
    assert res2 is True

    stmt = select(ContactEmbedding).where(ContactEmbedding.contact_id == sample_contact.id)
    embeddings = (await db_session.execute(stmt)).scalars().all()

    assert len(embeddings) == 1
    assert embeddings[0].embedding is not None


@pytest.mark.asyncio
async def test_workflow_engine_graceful_failure_on_corrupt_node(
    db_session: AsyncSession,
):
    """
    التحقق من أن محرك مسارات العمل (Workflow Engine) لا ينهار عند مواجهة
    عقدة غير معروفة أو معطوبة، بل يضع الجلسة في حالة FAILED ويوثق الخطأ.
    """
    # إنشاء مسار عمل يحتوي على عقدة بنوع غير صالح
    corrupt_workflow = Workflow(
        name="مسار بعقدة تالفة",
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        workflow_graph={
            "nodes": [
                {"id": "node_1", "type": "trigger", "name": "Start", "next": "node_corrupt"},
                {"id": "node_corrupt", "type": "non_existent_node_type", "name": "Broken Node"},
            ]
        },
        is_active=True,
        is_deleted=False,
    )
    db_session.add(corrupt_workflow)
    await db_session.flush()

    run = WorkflowRun(
        workflow_id=corrupt_workflow.id,
        status=WorkflowRunStatus.RUNNING,
        context_data={"contact_id": 1},
    )
    db_session.add(run)
    await db_session.commit()

    # تشغيل الجلسة
    executed_run = await workflow_engine.execute_run(db_session, run.id)

    assert executed_run is not None
    assert executed_run.status == WorkflowRunStatus.FAILED
    assert executed_run.error_message is not None
    assert "غير مدعوم" in executed_run.error_message or "نوع العقدة" in executed_run.error_message


# ==============================================================================
# 4. اختبارات سلامة قاعدة البيانات والتراجع عند الخطأ (Transaction Integrity)
# ==============================================================================


@pytest.mark.asyncio
async def test_database_rollback_on_failed_transaction(db_session: AsyncSession):
    """
    التحقق من أن حدوث استثناء داخل معاملة قاعدة البيانات (Transaction)
    يتم التراجع عنه بنظافة (Rollback) دون تلويث الجلسة أو ترك سجلات غير مكتملة.
    """
    from sqlalchemy.exc import IntegrityError

    # محاولة إدخال مستخدم بدون الحقول الإلزامية لتوليد خطأ
    invalid_user = User(
        email=None,  # Not Null constraint violation
        hashed_password="valid_hash_123",
    )
    db_session.add(invalid_user)

    with pytest.raises(IntegrityError):
        await db_session.flush()

    # التراجع النظيف
    await db_session.rollback()

    # التأكد من أن الجلسة صالحة للاستخدام وقادرة على تنفيذ استعلام جديد
    valid_query = await db_session.execute(select(1))
    assert valid_query.scalar() == 1
