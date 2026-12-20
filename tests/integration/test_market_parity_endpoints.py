"""tests/integration/test_market_parity_endpoints.py
اختبارات التكامل لنقاط نهاية ترقيات التكافؤ مع السوق العالمي (Market Parity HTTP Endpoints Integration):
1. نقطة نهاية سحب التذكرة التالية (POST /tickets/play-next) وحظر ROOT و VIEWER.
2. نقطة نهاية تلخيص التذكرة في 3 نقاط (POST /tickets/{id}/summarize).
3. نقطة نهاية الدمج الذري للعملاء (POST /contacts/merge).
"""

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus


@pytest.fixture
def auth_headers_factory():
    def _create(user: User):
        token = create_access_token(subject=user.id)
        return {
            "Authorization": f"Bearer {token}",
            "Cookie": f"{settings.COOKIE_NAME}={token}",
            "HX-Request": "true",
        }

    return _create


@pytest.mark.asyncio
async def test_play_next_ticket_endpoint_flow_and_rbac(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_headers_factory,
):
    """التحقق من سحب التذكرة عبر POST /tickets/play-next وحظر حساب ROOT والمراقب."""
    agent = User(
        email="agent_api_play@test.com", hashed_password="fake", role=UserRole.AGENT, is_active=True
    )
    root_user = User(
        email="root_api_play@test.com", hashed_password="fake", role=UserRole.ROOT, is_active=True
    )
    viewer = User(
        email="viewer_api_play@test.com",
        hashed_password="fake",
        role=UserRole.VIEWER,
        is_active=True,
    )
    contact = Contact(
        name="عميل اختبار الـ Play", stage=ContactStage.LEAD, source=ContactSource.WEBSITE
    )
    db_session.add_all([agent, root_user, viewer, contact])
    await db_session.flush()

    ticket = Ticket(
        subject="تذكرة عاجلة في الطابور",
        priority=TicketPriority.URGENT,
        status=TicketStatus.OPEN,
        contact_id=contact.id,
    )
    db_session.add(ticket)
    await db_session.flush()

    # 1. فحص حظر حساب ROOT
    res_root = await client.post("/tickets/play-next", headers=auth_headers_factory(root_user))
    assert res_root.status_code == 403
    assert "حساب السيادة والمراقب محظوران" in res_root.text

    # 2. فحص حظر حساب VIEWER
    res_viewer = await client.post("/tickets/play-next", headers=auth_headers_factory(viewer))
    assert res_viewer.status_code == 403
    assert "حساب السيادة والمراقب محظوران" in res_viewer.text

    # 3. فحص نجاح سحب التذكرة للموظف
    res_agent = await client.post("/tickets/play-next", headers=auth_headers_factory(agent))
    assert res_agent.status_code == 200
    assert "HX-Trigger" in res_agent.headers
    assert "ticketUpdated" in res_agent.headers["HX-Trigger"]
    assert "تذكرة عاجلة في الطابور" in res_agent.text
    assert "تلخيص المحادثة في 3 نقاط" in res_agent.text

    # 4. بعد سحب كافة التذاكر، إرجاع تنبيه إرشادي
    res_empty = await client.post("/tickets/play-next", headers=auth_headers_factory(agent))
    assert res_empty.status_code == 200
    assert "لا توجد تذاكر غير مسندة في الطابور حالياً" in res_empty.text


@pytest.mark.asyncio
async def test_summarize_ticket_endpoint(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_headers_factory,
):
    """التحقق من نقطة نهاية تلخيص التذكرة في 3 نقاط محددة."""
    agent = User(
        email="agent_summary@test.com", hashed_password="fake", role=UserRole.AGENT, is_active=True
    )
    contact = Contact(name="عميل التلخيص", stage=ContactStage.LEAD, source=ContactSource.WEBSITE)
    db_session.add_all([agent, contact])
    await db_session.flush()

    ticket = Ticket(
        subject="مشكلة في تجديد الاشتراك السنوي",
        description="العميل يحاول التجديد بالبطاقة ولكن يظهر خطأ عدم كفاية الرصيد رغم تأكيده لوجود الرصيد.",
        priority=TicketPriority.HIGH,
        status=TicketStatus.OPEN,
        contact_id=contact.id,
    )
    db_session.add(ticket)
    await db_session.flush()

    res = await client.post(f"/tickets/{ticket.id}/summarize", headers=auth_headers_factory(agent))
    assert res.status_code == 200
    assert "جوهر المشكلة:" in res.text
    assert "ما تم تنفيذه حتى الآن:" in res.text
    assert "الإجراء المطلوب الآن:" in res.text


@pytest.mark.asyncio
async def test_quick_atomic_merge_endpoint(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_headers_factory,
):
    """التحقق من نقطة نهاية الدمج الذري للعملاء عبر POST /contacts/merge."""
    admin = User(
        email="admin_endpoint_merge@test.com",
        hashed_password="fake",
        role=UserRole.ADMIN,
        is_active=True,
    )
    agent = User(
        email="agent_endpoint_merge@test.com",
        hashed_password="fake",
        role=UserRole.AGENT,
        is_active=True,
    )

    master = Contact(
        name="سجل رئيسي",
        email="m1@test.com",
        phone="+966591111111",
        stage=ContactStage.QUALIFIED,
        source=ContactSource.WEBSITE,
    )
    duplicate = Contact(
        name="سجل مكرر",
        email="m2@test.com",
        phone="+966592222222",
        stage=ContactStage.LEAD,
        source=ContactSource.EMAIL,
    )
    db_session.add_all([admin, agent, master, duplicate])
    await db_session.flush()

    # 1. الموظف غير مخول بالدمج
    res_agent = await client.post(
        "/contacts/merge",
        data={"master_id": master.id, "duplicate_id": duplicate.id},
        headers=auth_headers_factory(agent),
    )
    assert res_agent.status_code == 403
    assert "دمج العملاء متاح لمديري النظام فقط" in res_agent.text

    # 2. نجاح الدمج للمدير
    res_admin = await client.post(
        "/contacts/merge",
        data={"master_id": master.id, "duplicate_id": duplicate.id},
        headers=auth_headers_factory(admin),
    )
    assert res_admin.status_code == 200
    assert "HX-Trigger" in res_admin.headers
    assert "contactSaved" in res_admin.headers["HX-Trigger"]

    # التحقق من أرشفة السجل المكرر وتفريغ هاتفه وبريده
    await db_session.refresh(duplicate)
    assert duplicate.is_deleted is True
    assert duplicate.phone is None
    assert duplicate.email is None
