from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus
from nexuscrm.modules.tickets.service import ticket_service


@pytest.fixture
async def support_agent(db_session: AsyncSession) -> User:
    """موظف دعم فني عادي."""
    user = User(
        email="support_agent_domain@nexuscrm.com",
        full_name="طارق الدعم الفني",
        hashed_password="mock_hashed_pw",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def second_agent(db_session: AsyncSession) -> User:
    """موظف دعم فني ثانٍ لاختبار إعادة الإسناد والتوزيع."""
    user = User(
        email="second_agent_domain@nexuscrm.com",
        full_name="سارة خدمة العملاء",
        hashed_password="mock_hashed_pw",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def support_manager(db_session: AsyncSession) -> User:
    """مدير دعم فني يملك صلاحية إعادة توزيع التذاكر بين الموظفين."""
    user = User(
        email="support_manager_domain@nexuscrm.com",
        full_name="فهد مدير الدعم",
        hashed_password="mock_hashed_pw",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def domain_contact(db_session: AsyncSession) -> Contact:
    """عميل مسجل في النظام للاختبارات."""
    contact = Contact(
        name="عبدالله المحمدي",
        email="abdullah@clientcorp.sa",
        phone="+966500112233",
    )
    db_session.add(contact)
    await db_session.commit()
    await db_session.refresh(contact)
    return contact


@pytest.fixture
async def unassigned_ticket(
    db_session: AsyncSession,
    domain_contact: Contact,
) -> Ticket:
    """تذكرة دعم فني جديدة في طابور الانتظار العام (غير معينة لأي موظف)."""
    ticket = Ticket(
        contact_id=domain_contact.id,
        assigned_to_user_id=None,  # غير معينة
        subject="مشكلة تقنية في إعدادات الفوترة الإلكترونية",
        description="العميل يواجه تعطل في مزامنة الفاتورة مع منصة فاتورة وهيئة الزكاة.",
        status=TicketStatus.OPEN,
        priority=TicketPriority.HIGH,
        sla_deadline=datetime.now(UTC) + timedelta(hours=24),
    )
    db_session.add(ticket)
    await db_session.commit()
    await db_session.refresh(ticket)
    return ticket


@pytest.mark.asyncio
async def test_ticket_ingestion_and_unassigned_queue_defaults(
    unassigned_ticket: Ticket,
):
    """
    اختبار منطق استقبال التذاكر (Ingestion & Triage Queue):
    - التذكرة تبدأ بحالة OPEN وتاريخ إنشاء صالح.
    - الموظف المعين هو None افتراضياً (في طابور الانتظار العام).
    - لم يسجل لها أي أول رد first_responded_at بعد.
    - لم تغلق أو تحل (resolved_at is None).
    """
    assert unassigned_ticket.id is not None
    assert unassigned_ticket.assigned_to_user_id is None
    assert unassigned_ticket.status == TicketStatus.OPEN
    assert unassigned_ticket.priority == TicketPriority.HIGH
    assert unassigned_ticket.first_responded_at is None
    assert unassigned_ticket.resolved_at is None
    assert unassigned_ticket.is_sla_breached is False


@pytest.mark.asyncio
async def test_assign_ticket_to_agent_flow(
    client: AsyncClient,
    unassigned_ticket: Ticket,
    support_agent: User,
    db_session: AsyncSession,
):
    """
    اختبار منطق إسناد التذكرة لموظف محدد عبر PATCH /tickets/{id}/assign:
    - المدير أو المشرف يحدد موظفاً ويسند التذكرة إليه.
    - التحقق من تحديث assigned_to_user_id في قاعدة البيانات.
    - التحقق من إرجاع كارت الموظف مع شارة 'تم الإسناد' وترويسة HX-Trigger.
    """
    token = create_access_token(subject=support_agent.id)
    client.cookies.set(settings.COOKIE_NAME, token)

    response = await client.patch(
        f"/tickets/{unassigned_ticket.id}/assign",
        data={"assigned_to_user_id": str(support_agent.id)},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "تم الإسناد" in response.text
    assert support_agent.full_name in response.text
    assert "ticketUpdated" in response.headers.get("HX-Trigger", "")

    # التأكد من التحديث في قاعدة البيانات
    refreshed = await ticket_service.get_ticket(db_session, unassigned_ticket.id)
    assert refreshed.assigned_to_user_id == support_agent.id
    assert refreshed.assigned_to is not None
    assert refreshed.assigned_to.email == support_agent.email


@pytest.mark.asyncio
async def test_self_assignment_assign_to_me_flow(
    client: AsyncClient,
    unassigned_ticket: Ticket,
    second_agent: User,
    db_session: AsyncSession,
):
    """
    اختبار منطق 'إسناد التذكرة لي (Assign to Me)':
    - موظف الدعم يفتح تذكرة من طابور الانتظار وينقر على 'إسناد لي'.
    - يتم إسناد التذكرة إليه مباشرة وتظهر رسالة التوست التأكيدية.
    """
    token = create_access_token(subject=second_agent.id)
    client.cookies.set(settings.COOKIE_NAME, token)

    response = await client.patch(
        f"/tickets/{unassigned_ticket.id}/assign",
        data={"assigned_to_user_id": str(second_agent.id)},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert second_agent.full_name in response.text

    refreshed = await ticket_service.get_ticket(db_session, unassigned_ticket.id)
    assert refreshed.assigned_to_user_id == second_agent.id


@pytest.mark.asyncio
async def test_reassign_ticket_and_unassign_back_to_queue(
    client: AsyncClient,
    unassigned_ticket: Ticket,
    support_agent: User,
    second_agent: User,
    support_manager: User,
    db_session: AsyncSession,
):
    """
    اختبار دورة إعادة الإسناد وإلغاء الإسناد (Reassign & Unassign Cycle):
    1. إسناد التذكرة لطارق من قِبل طارق نفسه.
    2. نقل التذكرة من طارق إلى سارة (Reassignment) بواسطة مدير النظام/الدعم.
    3. إرسال assigned_to_user_id=0 لإلغاء الإسناد وإعادتها لطابور الانتظار العام بواسطة سارة أو المدير.
    """
    token_agent = create_access_token(subject=support_agent.id)
    token_manager = create_access_token(subject=support_manager.id)
    token_second = create_access_token(subject=second_agent.id)

    # 1. إسناد لطارق بواسطة طارق نفسه
    client.cookies.set(settings.COOKIE_NAME, token_agent)
    r1 = await client.patch(
        f"/tickets/{unassigned_ticket.id}/assign",
        data={"assigned_to_user_id": str(support_agent.id)},
    )
    assert r1.status_code == 200

    # 2. إعادة الإسناد لسارة بواسطة المدير (يحظر على الموظف العادي إعادة إسناد تذكرة لزميل آخر)
    client.cookies.set(settings.COOKIE_NAME, token_manager)
    r2 = await client.patch(
        f"/tickets/{unassigned_ticket.id}/assign",
        data={"assigned_to_user_id": str(second_agent.id)},
    )
    assert r2.status_code == 200
    assert r2.json()["assigned_to_user_id"] == second_agent.id

    # 3. إلغاء الإسناد (إعادة لطابور الانتظار العام عبر 0) بواسطة سارة المسندة إليها التذكرة
    client.cookies.set(settings.COOKIE_NAME, token_second)
    r3 = await client.patch(
        f"/tickets/{unassigned_ticket.id}/assign",
        data={"assigned_to_user_id": "0"},
        headers={"HX-Request": "true"},
    )
    assert r3.status_code == 200
    assert "طابور الانتظار العام" in r3.text

    refreshed = await ticket_service.get_ticket(db_session, unassigned_ticket.id)
    assert refreshed.assigned_to_user_id is None


@pytest.mark.asyncio
async def test_assign_to_invalid_or_deleted_user_fails(
    client: AsyncClient,
    unassigned_ticket: Ticket,
    support_agent: User,
):
    """
    اختبار منع إسناد التذكرة لموظف غير موجود أو وهمي (Domain Validation):
    - إرسال ID لا ينتمي لأي مستخدم يجب أن يعيد 404 خطأ واضح.
    - إرسال قيمة غير رقمية يجب أن يعيد 400 Bad Request.
    """
    token = create_access_token(subject=support_agent.id)
    client.cookies.set(settings.COOKIE_NAME, token)

    # موظف برقم 99999 غير موجود
    r404 = await client.patch(
        f"/tickets/{unassigned_ticket.id}/assign",
        data={"assigned_to_user_id": "99999"},
    )
    assert r404.status_code == 404
    assert "غير موجود" in r404.json()["detail"]

    # نص عشوائي
    r400 = await client.patch(
        f"/tickets/{unassigned_ticket.id}/assign",
        data={"assigned_to_user_id": "invalid_id"},
    )
    assert r400.status_code == 400


@pytest.mark.asyncio
async def test_first_response_tracking_on_ticket_reply(
    client: AsyncClient,
    unassigned_ticket: Ticket,
    support_agent: User,
    db_session: AsyncSession,
):
    """
    اختبار قياس أول استجابة (First Response SLA Tracking):
    1. قبل التعليق: first_responded_at يكون None.
    2. عند قيام الموظف بإرسال أول رد: يتم تسجيل first_responded_at فورياً.
    3. عند إرسال رد ثانٍ: لا يتم تغيير تاريخ أول رد أبداً للحفاظ على قياس الـ SLA الحقيقي.
    """
    token = create_access_token(subject=support_agent.id)
    client.cookies.set(settings.COOKIE_NAME, token)

    # إرسال أول رد رسمي للعميل
    r1 = await client.post(
        f"/tickets/{unassigned_ticket.id}/comments",
        data={"content": "أهلاً بك أستاذ عبدالله، بدأنا التحقق من سجلات المزامنة الآن."},
        headers={"HX-Request": "true"},
    )
    assert r1.status_code in (200, 201)

    refreshed_1 = await ticket_service.get_ticket(db_session, unassigned_ticket.id)
    assert refreshed_1.first_responded_at is not None
    first_response_time = refreshed_1.first_responded_at

    # إرسال رد ثانٍ
    r2 = await client.post(
        f"/tickets/{unassigned_ticket.id}/comments",
        data={"content": "تم تحديث إعدادات مفتاح التشفير وطلبنا إعادة المحاولة."},
        headers={"HX-Request": "true"},
    )
    assert r2.status_code in (200, 201)

    refreshed_2 = await ticket_service.get_ticket(db_session, unassigned_ticket.id)
    # التأكد من ثبات وقت أول استجابة وعدم استبداله
    assert refreshed_2.first_responded_at == first_response_time


@pytest.mark.asyncio
async def test_resolution_and_sla_breach_calculation(
    client: AsyncClient,
    unassigned_ticket: Ticket,
    support_agent: User,
    db_session: AsyncSession,
):
    """
    اختبار منطق حل التذكرة (Resolution Lifecycle) ومهلة اتفاقية مستوى الخدمة:
    1. تغيير الحالة إلى in_progress.
    2. تغيير الحالة إلى resolved: تسجيل resolved_at تلقائياً.
    3. التأكد من خلوها من خرق الـ SLA إذا تم الحل قبل الموعد.
    """
    token = create_access_token(subject=support_agent.id)
    client.cookies.set(settings.COOKIE_NAME, token)

    # 1. نقل إلى قيد العمل
    await client.patch(
        f"/tickets/{unassigned_ticket.id}/status",
        data={"status": "in_progress"},
        headers={"HX-Request": "true"},
    )

    # 2. نقل إلى تم الحل
    await client.patch(
        f"/tickets/{unassigned_ticket.id}/status",
        data={"status": "resolved"},
        headers={"HX-Request": "true"},
    )

    refreshed = await ticket_service.get_ticket(db_session, unassigned_ticket.id)
    assert refreshed.status == TicketStatus.RESOLVED
    assert refreshed.resolved_at is not None
    assert refreshed.is_sla_breached is False


@pytest.mark.asyncio
async def test_ticket_detail_modal_renders_assignment_select_and_users(
    client: AsyncClient,
    unassigned_ticket: Ticket,
    support_agent: User,
    second_agent: User,
):
    """
    اختبار واجهة المستخدم: التأكد من أن فتح تفاصيل التذكرة عبر HTMX
    يعرض بطاقة الإسناد المحدثة مع قائمة موظفي الفريق المتاحة وزر 'إسناد لي'.
    """
    token = create_access_token(subject=support_agent.id)
    client.cookies.set(settings.COOKIE_NAME, token)

    response = await client.get(
        f"/tickets/{unassigned_ticket.id}",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    # التحقق من وجود المكون التفاعلي
    assert "ticket-assignee-card" in response.text
    assert "تعيين أو إعادة إسناد التذكرة" in response.text
    # التحقق من ظهور أسماء موظفي الفريق في القائمة المنسدلة
    assert support_agent.full_name in response.text
    assert second_agent.full_name in response.text
    # التحقق من وجود زر الإسناد السريع لي
    assert f"btn-assign-ticket-to-me-{unassigned_ticket.id}" in response.text
    assert "إسناد التذكرة لي" in response.text
