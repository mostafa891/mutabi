"""
NexusCRM — AI Support Copilot Integration Tests.
Verifies RAG context assembly, drawer rendering, and chat message exchanges.
"""

import random

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.contacts.models import ContactSource, ContactStage
from nexuscrm.modules.contacts.schemas import ContactCreate
from nexuscrm.modules.contacts.service import contact_service
from nexuscrm.modules.tickets.models import TicketPriority
from nexuscrm.modules.tickets.schemas import TicketCreate
from nexuscrm.modules.tickets.service import ticket_service


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """تجهيز عميل مصادق لمستخدم الاختبار."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.mark.asyncio
async def test_copilot_drawer_unauthenticated_redirects(client: AsyncClient):
    """التحقق من تحويل غير المسجلين لصفحة الدخول عند طلب الدرج."""
    resp = await client.get("/ai/copilot/drawer", follow_redirects=False)
    assert resp.status_code == 303
    assert "/auth/login" in resp.headers["location"]


@pytest.mark.asyncio
async def test_copilot_drawer_renders_default(auth_client: AsyncClient):
    """التحقق من عرض الدرج الجانبي بنجاح مع رسالة الترحيب وأزرار الاقتراحات السريعة."""
    resp = await auth_client.get("/ai/copilot/drawer")
    assert resp.status_code == 200
    assert "Mutabi Copilot" in resp.text
    assert "copilot-messages" in resp.text
    assert "copilot-chat-form" in resp.text
    assert "أهلاً بك" in resp.text


@pytest.mark.asyncio
async def test_copilot_drawer_with_contact_context(
    auth_client: AsyncClient,
    db_session: AsyncSession,
):
    """التحقق من حقن سياق العميل في رأس الدرج عند فتحه من صفحة تفاصيل العميل."""
    rnd = random.randint(100000, 999999)
    contact = await contact_service.create_contact(
        db_session,
        ContactCreate(
            name="سلطان المهيدب",
            company="شركة أراماتيك للتجارة",
            email=f"sultan_{rnd}@aramatic.sa",
            phone=f"+966509{rnd}",
            stage=ContactStage.LEAD,
            source=ContactSource.WEBSITE,
        ),
    )

    resp = await auth_client.get(f"/ai/copilot/drawer?contact_id={contact.id}")
    assert resp.status_code == 200
    assert "سلطان المهيدب" in resp.text
    assert "شركة أراماتيك للتجارة" in resp.text


@pytest.mark.asyncio
async def test_copilot_drawer_with_ticket_context(
    auth_client: AsyncClient,
    db_session: AsyncSession,
    test_user: User,
):
    """التحقق من حقن سياق التذكرة في رأس الدرج عند فتحه من صفحة التذاكر."""
    rnd = random.randint(100000, 999999)
    contact = await contact_service.create_contact(
        db_session,
        ContactCreate(
            name="عميل اختبار التذاكر",
            email=f"ticket_copilot_{rnd}@example.com",
            phone=f"+966508{rnd}",
            stage=ContactStage.LEAD,
            source=ContactSource.WEBSITE,
            owner_id=test_user.id,
        ),
    )
    ticket = await ticket_service.create_ticket(
        db_session,
        TicketCreate(
            contact_id=contact.id,
            subject="تأخر استلام كود التفعيل الرقمي",
            description="لم يصل كود التفعيل بعد الدفع بساعتين",
            priority=TicketPriority.HIGH,
            assigned_to_user_id=test_user.id,
        ),
    )

    resp = await auth_client.get(f"/ai/copilot/drawer?ticket_id={ticket.id}")
    assert resp.status_code == 200
    assert f"تذكرة #{ticket.id}" in resp.text


@pytest.mark.asyncio
async def test_copilot_chat_empty_message_rejected(auth_client: AsyncClient):
    """التحقق من رفض الرسائل الفارغة بكود 400."""
    resp = await auth_client.post("/ai/copilot/chat", data={"message": "   "})
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_copilot_chat_returns_message_bubble(auth_client: AsyncClient):
    """التحقق من إرجاع فقاعات محادثة DaisyUI تحتوي على سؤال المستخدم ورد المساعد."""
    resp = await auth_client.post(
        "/ai/copilot/chat",
        data={"message": "مشكلة في خصم المبلغ من بطاقة الفيزا بدون تأكيد الطلب"},
    )
    assert resp.status_code == 200
    assert "chat chat-end" in resp.text
    assert "chat chat-start" in resp.text
    assert "مشكلة في خصم المبلغ من بطاقة الفيزا" in resp.text
    assert "بوابة الدفع" in resp.text or "Mutabi Copilot" in resp.text


@pytest.mark.asyncio
async def test_copilot_chat_analytical_question_routing(auth_client: AsyncClient):
    """التحقق من توجيه السؤال الإحصائي إلى مسار التحليل الحي وعدم إرجاع صفقات مبيعات."""
    resp = await auth_client.post(
        "/ai/copilot/chat",
        data={"message": "ايه اكتر مشكله بتعرض ليها العملاء في النظام؟"},
    )
    assert resp.status_code == 200
    assert "chat chat-start" in resp.text
    # يجب أن يحتوي الرد على إحصاءات التذاكر
    assert "إحصاءات" in resp.text or "التذاكر" in resp.text
    # لا يجوز أن يحتوي الرد على صفقات مرتبطة في مسار المبيعات
    assert "صفقات مرتبطة في مسار المبيعات" not in resp.text


@pytest.mark.asyncio
async def test_copilot_chat_sales_question_routing(auth_client: AsyncClient):
    """التحقق من توجيه سؤال المبيعات إلى مسار الصفقات."""
    resp = await auth_client.post(
        "/ai/copilot/chat",
        data={"message": "ما هي أكبر صفقة مبيعات قيد التفاوض؟"},
    )
    assert resp.status_code == 200
    assert "chat chat-start" in resp.text
    assert "صفقات" in resp.text or "صفقة" in resp.text
