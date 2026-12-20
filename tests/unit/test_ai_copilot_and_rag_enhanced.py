"""
اختبارات الوحدة لترقية معمارية الـ RAG، البحث الدلالي في الصفقات، والذاكرة السياقية المتعددة.
"""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from nexuscrm.modules.ai.copilot_service import ConversationMemory, CopilotService
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.modules.pipeline.models import Deal, DealEmbedding
from nexuscrm.modules.search.schemas import SearchResponse, SearchResultItem, SearchTargetType
from nexuscrm.modules.tickets.models import Ticket, TicketComment, TicketPriority, TicketStatus


@pytest.mark.asyncio
async def test_conversation_memory_add_and_retrieve():
    """التحقق من عمل الذاكرة التتابعية وحفظ الأدوار مع الحد الأقصى للجولات."""
    session_key = "test_user_123_session_abc"
    ConversationMemory.clear_history(session_key)

    # إضافة 8 جولات (أكثر من الحد الأقصى 6)
    for i in range(1, 9):
        role = "user" if i % 2 != 0 else "assistant"
        await ConversationMemory.add_turn(session_key, role, f"Message {i}")

    history = await ConversationMemory.get_history(session_key)
    # يجب أن تحتفظ بآخر 6 رسائل فقط
    assert len(history) == 6
    assert history[0]["content"] == "Message 3"
    assert history[-1]["content"] == "Message 8"
    assert history[-1]["role"] == "assistant"

    ConversationMemory.clear_history(session_key)
    assert await ConversationMemory.get_history(session_key) == []


@pytest.mark.asyncio
async def test_deal_embedding_model_structure():
    """التحقق من بنية نموذج DealEmbedding وربطه بـ Deal."""
    deal = Deal(
        title="صفقة رخصة سنوية للشركات",
        value=Decimal("50000.00"),
        currency="SAR",
        stage=ContactStage.QUALIFIED,
        contact_id=1,
    )
    vector_mock = [0.1] * 384
    emb = DealEmbedding(deal_id=1, embedding=vector_mock, deal=deal)

    assert emb.deal_id == 1
    assert len(emb.embedding) == 384
    assert emb.deal.title == "صفقة رخصة سنوية للشركات"


@pytest.mark.asyncio
async def test_copilot_assemble_context_with_resolution_and_deals():
    """التحقق من تجميع السياق الشامل مع استرجاع حلول التذاكر السابقة والصفقات المشابهة."""
    mock_db = AsyncMock()
    mock_search = AsyncMock()

    # محاكاة نتائج بحث التذاكر
    mock_search.search.side_effect = [
        SearchResponse(
            query="مشكلة دفع",
            target_type=SearchTargetType.TICKETS,
            total_results=1,
            execution_time_ms=5.0,
            items=[
                SearchResultItem(
                    id=10,
                    target_type="ticket",
                    type_label="تذكرة دعم فني",
                    title="عطل بوابة الدفع الراجحي",
                    snippet="المبلغ تم خصمه ولم تصدر الفاتورة",
                    similarity_score=0.88,
                    similarity_percent=88,
                    url="/tickets/10",
                )
            ],
        ),
        # محاكاة نتائج بحث الصفقات
        SearchResponse(
            query="مشكلة دفع في صفقة اشتراك سنوي",
            target_type=SearchTargetType.DEALS,
            total_results=1,
            execution_time_ms=4.0,
            items=[
                SearchResultItem(
                    id=20,
                    target_type="deal",
                    type_label="صفقة بيعية",
                    title="تجديد اشتراك سنوي (15,000 SAR)",
                    snippet="المرحلة: negotiation",
                    similarity_score=0.82,
                    similarity_percent=82,
                    url="/pipeline/deals/20",
                )
            ],
        ),
    ]

    # محاكاة كائن التذكرة السابقة مع تعليق الحل
    mock_prev_ticket = Ticket(
        id=10,
        subject="عطل بوابة الدفع الراجحي",
        status=TicketStatus.RESOLVED,
        priority=TicketPriority.HIGH,
        contact_id=1,
    )
    mock_comment = TicketComment(
        id=1,
        ticket_id=10,
        content="تم حل المشكلة عبر تحديث سجل Webhook وإعادة إصدار الإيصال للعميل.",
    )
    mock_prev_ticket.comments = [mock_comment]

    mock_db_result = MagicMock()
    mock_db_result.scalar_one_or_none.return_value = mock_prev_ticket
    mock_db.execute.return_value = mock_db_result

    user = User(id=1, email="agent@nexuscrm.com", role=UserRole.AGENT, full_name="فهد المندوب")
    copilot = CopilotService(search_svc=mock_search)

    ctx = await copilot.assemble_context(
        db=mock_db,
        current_user=user,
        query="مشكلة دفع في صفقة اشتراك سنوي",
    )

    assert len(ctx["similar_tickets"]) == 1
    assert ctx["similar_tickets"][0]["id"] == 10
    assert "Webhook" in (ctx["similar_tickets"][0]["resolution_action"] or "")
    assert len(ctx["similar_deals"]) == 1
    assert ctx["similar_deals"][0]["id"] == 20
    assert ctx["similar_deals"][0]["similarity_percent"] == 82


@pytest.mark.asyncio
async def test_copilot_domain_heuristic_response_context_retention():
    """التحقق من عدم فقدان المولد المحلي للسياق عند طرح أسئلة تتابعية (Follow-up Questions)."""
    copilot = CopilotService()
    ticket = Ticket(
        id=42,
        subject="فشل استلام كود التحقق OTP",
        status=TicketStatus.OPEN,
        priority=TicketPriority.URGENT,
        contact_id=5,
        is_sla_breached=False,
    )
    contact = Contact(id=5, name="سلطان الدوسري", company="شركة السحاب")

    context = {
        "user_name": "سارة المشرفة",
        "user_role": "agent",
        "ticket": {
            "id": ticket.id,
            "subject": ticket.subject,
            "status": "open",
            "priority": "urgent",
            "is_sla_breached": False,
        },
        "contact": {
            "id": contact.id,
            "name": contact.name,
            "company": contact.company,
            "stage": "lead",
        },
        "similar_tickets": [
            {
                "id": 18,
                "title": "تأخر رسائل OTP مع مزود الاتصالات",
                "similarity_percent": 91,
                "resolution_action": "تم التبديل لمسار SMS الاحتياطي وتفعيل التحقق عبر الإيميل.",
            }
        ],
        "similar_deals": [],
    }

    # السؤال التتابعي: كيف أحلها؟
    resp = copilot._generate_domain_heuristic_response(
        query="وكيف أرد عليه وأحل المشكلة؟",
        context=context,
    )

    # التحقق من أن الرد لم يكن عاماً بل احتوى سياق التذكرة والحل المقترح
    assert "#42" in resp
    assert "فشل استلام كود التحقق OTP" in resp
    assert "سلطان الدوسري" in resp
    assert "خطة الإجراء المباشر المقترحة للرد والحل" in resp
    assert "التبديل لمسار SMS الاحتياطي" in resp
