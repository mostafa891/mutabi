"""
=============================================================================
NexusCRM Test Suite: Tickets & SLA Strict Hardening (بروتوكول الوضع الصارم)
=============================================================================
يغطي هذا الملف الاختبارات الميدانية الصارمة للـ 7 ثغرات المعمارية والمنطقية:
1. Anti-Whitewashing Invariant: منع تبييض خرق الـ SLA بعد حدوثه عبر التجميد/الاستئناف.
2. Weekend Pause Inflation Prevention: حساب ثواني العمل الفعلية واستبعاد عطلة نهاية الأسبوع.
3. Mid-flight Priority Escalation: إعادة حساب الموعد النهائي استناداً لتاريخ الإنشاء الأصلي.
4. Atomic Ticket Claim Race & Conflict: منع السباق الذري وإرجاع HTTP 409 Conflict.
5. Fake Pending Pause Guard: حظر تجميد التذكرة بدون ذكر سبب الانتظار (HTTP 422).
6. Strict RBAC Assignment Guard: منع إسناد التذاكر لحسابات ROOT أو VIEWER وحظر التحويل بدون سبب.
7. Whisper Notes Internal Isolation: عزل الملاحظات الداخلية بصرياً وخلفياً وحمايتها من التسريب.
=============================================================================
"""

import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token, hash_password
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.tickets.models import (
    Ticket,
    TicketComment,
    TicketPriority,
    TicketStatus,
)
from nexuscrm.modules.tickets.schemas import TicketCommentCreate, TicketCreate
from nexuscrm.modules.tickets.service import ticket_service
from nexuscrm.modules.tickets.services.sla_engine import (
    add_business_seconds,
    apply_ticket_status_and_priority_sla,
    calculate_business_seconds_between,
)


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """عميل مصادق بدور AGENT (المستخدم الأساسي)."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
async def sample_contact(db_session: AsyncSession) -> Contact:
    """عميل اختباري معزول."""
    contact = Contact(
        name="عميل اختبار الوضع الصارم",
        phone="+966500998877",
        email="strict_client@example.com",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
        priority="high",
    )
    db_session.add(contact)
    await db_session.commit()
    await db_session.refresh(contact)
    return contact


@pytest.fixture
async def second_agent(db_session: AsyncSession) -> User:
    """موظف دعم فني ثانٍ بدور AGENT لاختبار التنافس على سحب التذاكر."""
    user = User(
        email="agent_competitor@nexuscrm.com",
        hashed_password=hash_password("Pass1234!"),
        full_name="Agent Competitor",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def viewer_user(db_session: AsyncSession) -> User:
    """مستخدم بدور VIEWER للتحقق من منع إسناد التذاكر لحسابات المشاهدة."""
    user = User(
        email="viewer_user@nexuscrm.com",
        hashed_password=hash_password("Pass1234!"),
        full_name="Viewer User",
        role=UserRole.VIEWER,
        is_active=True,
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def root_user(db_session: AsyncSession) -> User:
    """مستخدم بدور ROOT للتحقق من منع إسناد تذاكر الدعم التشغيلي للإدارة العليا."""
    user = User(
        email="root_exec@nexuscrm.com",
        hashed_password=hash_password("Pass1234!"),
        full_name="Root Executive",
        role=UserRole.ROOT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


# =============================================================================
# 1. Anti-Whitewashing Invariant Test
# =============================================================================
async def test_anti_whitewashing_invariant(
    db_session: AsyncSession,
    sample_contact: Contact,
):
    """
    التحقق من استحالة تبييض خرق الـ SLA (Anti-Whitewashing):
    إذا تم وسم التذكرة بـ is_sla_breached = True بسبب تجاوز المهلة،
    فإن تجميد التذكرة (pending_customer) ثم استئنافها (in_progress)
    مستحيل أن يعيد is_sla_breached إلى False.
    """
    ticket = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة مخترقة للـ SLA لا تقبل التبييض",
            priority=TicketPriority.URGENT,
        ),
    )

    # محاكاة خرق الـ SLA يدوياً وتوثيقه
    ticket.is_sla_breached = True
    await db_session.commit()
    await db_session.refresh(ticket)
    assert ticket.is_sla_breached is True

    # 1. تجميد التذكرة إلى PENDING_CUSTOMER
    apply_ticket_status_and_priority_sla(
        ticket=ticket,
        new_status=TicketStatus.PENDING_CUSTOMER,
        now_utc=datetime.now(UTC),
    )
    await db_session.commit()
    assert ticket.is_sla_breached is True, "لا يجوز مسح خرق الـ SLA عند التجميد!"

    # 2. استئناف التذكرة إلى IN_PROGRESS
    apply_ticket_status_and_priority_sla(
        ticket=ticket,
        new_status=TicketStatus.IN_PROGRESS,
        now_utc=datetime.now(UTC),
    )
    await db_session.commit()
    assert ticket.is_sla_breached is True, "لا يجوز تبييض خرق الـ SLA عند الاستئناف!"


# =============================================================================
# 2. Weekend Pause Inflation Prevention Test
# =============================================================================
def test_weekend_pause_inflation_prevention():
    """
    التحقق من احتساب ثواني التجميد وفق ساعات العمل الرسمية فقط:
    إذا جُمدت التذكرة مساء الخميس واستؤنفت صباح الأحد (خلال عطلة الجمعة والسبت)،
    يجب أن تكون ثواني التجميد المحتسبة مساوية لساعات العمل الرسمية فقط،
    دون تضخيمها بالساعات الـ 48 الخاصة بعطلة نهاية الأسبوع.
    """
    tz = ZoneInfo("Africa/Cairo")
    # الخميس 2026-11-12 الساعة 16:00 (ساعة واحدة قبل نهاية دوام 17:00)
    pause_start = datetime(2026, 11, 12, 16, 0, tzinfo=tz)
    # الأحد 2026-11-15 الساعة 10:00 (ساعة واحدة بعد بداية دوام 09:00)
    resume_end = datetime(2026, 11, 15, 10, 0, tzinfo=tz)

    business_sec = calculate_business_seconds_between(pause_start, resume_end, tz=tz)

    # المتوقع: ساعة واحدة من الخميس (3600 ثانية) + صفر من الجمعة والسبت + ساعة واحدة من الأحد (3600 ثانية) = 7200 ثانية
    assert business_sec == 7200, f"المتوقع 7200 ثانية عمل فعلية، ولكن تم حساب: {business_sec}"


# =============================================================================
# 3. Mid-Flight Priority Escalation Test
# =============================================================================
async def test_mid_flight_priority_escalation(
    db_session: AsyncSession,
    sample_contact: Contact,
):
    """
    التحقق من إعادة حساب الـ SLA عند تصعيد الأولوية في منتصف المسار:
    إنشاء تذكرة بأولوية LOW (مهلة 40 ساعة)، وتعيين تاريخ إنشائها قبل 10 ساعات عمل.
    عند تصعيد الأولوية إلى URGENT (مهلة 4 ساعات عمل)، يجب أن يُعاد حساب المهلة
    استناداً إلى تاريخ الإنشاء الأصلي، مما يؤدي فوراً إلى وسمها بـ is_sla_breached = True.
    """
    tz = ZoneInfo("Africa/Cairo")
    now_cairo = datetime(2026, 11, 8, 14, 0, tzinfo=tz)
    # تاريخ إنشاء قبل 10 ساعات عمل
    created_at_cairo = datetime(2026, 11, 5, 10, 0, tzinfo=tz)

    ticket = Ticket(
        contact_id=sample_contact.id,
        subject="تذكرة تصعيد أولوية",
        priority=TicketPriority.LOW,
        status=TicketStatus.OPEN,
        created_at=created_at_cairo.astimezone(UTC),
        sla_deadline=add_business_seconds(created_at_cairo, 40 * 3600, tz=tz),
        is_sla_breached=False,
    )
    db_session.add(ticket)
    await db_session.commit()
    await db_session.refresh(ticket)

    # تصعيد الأولوية إلى URGENT في منتصف المسار
    apply_ticket_status_and_priority_sla(
        ticket=ticket,
        new_priority=TicketPriority.URGENT,
        now_utc=now_cairo.astimezone(UTC),
    )
    await db_session.commit()

    assert ticket.priority == TicketPriority.URGENT
    # بما أن المهلة للأولوية URGENT هي 4 ساعات عمل ومرت 10 ساعات، يجب أن توصف كمخترقة فوراً
    assert ticket.is_sla_breached is True, "يجب وسم التذكرة كمخترقة فورياً بعد تصعيد الأولوية!"


# =============================================================================
# 4. Atomic Ticket Claim Race and Conflict Test
# =============================================================================
async def test_atomic_ticket_claim_race_and_conflict(
    auth_client: AsyncClient,
    sample_contact: Contact,
    second_agent: User,
    db_session: AsyncSession,
    test_user: User,
):
    """
    التحقق من سحب التذاكر الذري ومنع التنافس (Atomic Ticket Claim with 409 Conflict):
    1. الموظف الأول يسحب التذكرة غير المسندة بنجاح (200 OK وتعيين assigned_to_user_id).
    2. محاولة الموظف الثاني سحب نفس التذكرة تُرفض بكود HTTP 409 Conflict مع رسالة تحذيرية.
    """
    # إنشاء تذكرة وتفريغ الإسناد لتصبح غير مسندة تماماً
    ticket = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة غير مسندة لاختبار السحب الذري",
            priority=TicketPriority.MEDIUM,
        ),
    )
    ticket.assigned_to_user_id = None
    await db_session.commit()
    await db_session.refresh(ticket)
    # تخزين المعرفات وتوليد التوكن قبل تفريغ الجلسة
    ticket_id = ticket.id
    agent_2_id = second_agent.id
    token_agent_2 = create_access_token(subject=agent_2_id)

    # 1. سحب التذكرة بواسطة الموظف الأول عبر auth_client (test_user)
    claim_resp_1 = await auth_client.post(
        f"/tickets/{ticket_id}/claim",
        headers={"HX-Request": "true"},
    )
    assert claim_resp_1.status_code == 200
    assert "ticketUpdated" in claim_resp_1.headers.get("HX-Trigger", "")

    # التأكد من تحديث قاعدة البيانات
    db_session.expire_all()
    fresh_ticket = await db_session.get(Ticket, ticket_id)
    assert fresh_ticket.assigned_to_user_id == test_user.id
    assert fresh_ticket.status == TicketStatus.IN_PROGRESS

    # 2. محاولة سحب نفس التذكرة من قبل الموظف الثاني (second_agent)
    agent_2_client = AsyncClient(
        transport=auth_client._transport,
        base_url=str(auth_client.base_url),
        cookies={settings.COOKIE_NAME: token_agent_2},
    )

    claim_resp_2 = await agent_2_client.post(
        f"/tickets/{ticket_id}/claim",
        headers={"HX-Request": "true"},
    )
    # يجب إرجاع 409 Conflict لأنها سُحبت بالفعل
    assert claim_resp_2.status_code == 409
    trigger_data = json.loads(claim_resp_2.headers.get("HX-Trigger", "{}"))
    assert "سبقك الزميل" in trigger_data.get("showToast", {}).get("message", "")


# =============================================================================
# 5. Fake Pending Pause Rejected Test
# =============================================================================
async def test_fake_pending_pause_rejected(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """
    التحقق من حارس التجميد الكاذب (Fake Pending Pause Guard):
    يُرفض تحويل التذكرة إلى PENDING_CUSTOMER بدون تسجيل سبب الانتظار (HTTP 422).
    وعند تزويد سبب الانتظار، يُقبل التجميد بنجاح ويُسجل كملاحظة داخلية.
    """
    ticket = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة لاختبار حارس التجميد",
            priority=TicketPriority.MEDIUM,
        ),
    )

    # 1. محاولة التجميد بدون سبب -> يجب رفضها بـ 422
    fail_resp = await auth_client.patch(
        f"/tickets/{ticket.id}/status",
        data={"status": "pending_customer"},
        headers={"HX-Request": "true"},
    )
    assert fail_resp.status_code == 422
    trigger_fail = json.loads(fail_resp.headers.get("HX-Trigger", "{}"))
    assert "لا يمكن تجميد التذكرة" in trigger_fail.get("showToast", {}).get("message", "")

    # 2. التجميد مع سبب صالح -> يجب قبوله بنجاح 200
    success_resp = await auth_client.patch(
        f"/tickets/{ticket.id}/status",
        data={
            "status": "pending_customer",
            "pending_reason": "بانتظار تزويدنا برقم الفاتورة وصورة الخطأ من العميل",
        },
        headers={"HX-Request": "true"},
    )
    assert success_resp.status_code == 200

    # التحقق من تسجيل الملاحظة الداخلية بسبب التجميد
    stmt = (
        select(TicketComment)
        .where(TicketComment.ticket_id == ticket.id)
        .order_by(TicketComment.id.desc())
    )
    comment = (await db_session.execute(stmt)).scalars().first()
    assert comment is not None
    assert "بانتظار تزويدنا برقم الفاتورة" in comment.content
    assert comment.is_internal is True


# =============================================================================
# 6. Strict RBAC Assignment Guard Test
# =============================================================================
async def test_rbac_assignment_guard(
    auth_client: AsyncClient,
    sample_contact: Contact,
    viewer_user: User,
    root_user: User,
    second_agent: User,
    test_user: User,
    db_session: AsyncSession,
):
    """
    التحقق من قواعد الصلاحيات الصارمة لإسناد التذاكر (Strict RBAC):
    1. يمنع إسناد تذكرة لحساب من نوع VIEWER (رفض بكود 400).
    2. يمنع إسناد تذكرة لحساب من نوع ROOT من قبل موظف عادي (رفض بكود 403).
    3. يمنع تحويل التذكرة من موظف لآخر بدون ذكر سبب التحويل (رفض بكود 400).
    """
    ticket = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة لاختبار قيود الإسناد والصلاحيات",
            priority=TicketPriority.LOW,
        ),
    )
    # تعيين التذكرة للمستخدم الحالي ليملك صلاحية تحويلها
    ticket.assigned_to_user_id = test_user.id
    await db_session.commit()
    await db_session.refresh(ticket)

    # 1. محاولة الإسناد لمشاهد (VIEWER)
    viewer_resp = await auth_client.patch(
        f"/tickets/{ticket.id}/assign",
        data={"assigned_to_user_id": viewer_user.id},
    )
    assert viewer_resp.status_code == 400
    assert "حسابات المشاهدة" in viewer_resp.text

    # 2. محاولة الإسناد لمسؤول أعلى (ROOT) من قبل AGENT
    root_resp = await auth_client.patch(
        f"/tickets/{ticket.id}/assign",
        data={"assigned_to_user_id": root_user.id},
    )
    assert root_resp.status_code == 403
    assert "ROOT" in root_resp.text

    # 3. محاولة تحويل التذكرة لزميل آخر (AGENT) بدون ذكر سبب التحويل
    no_reason_resp = await auth_client.patch(
        f"/tickets/{ticket.id}/assign",
        data={"assigned_to_user_id": second_agent.id},
    )
    assert no_reason_resp.status_code == 400
    assert "سبب التحويل" in no_reason_resp.text

    # 4. التحويل مع ذكر سبب التحويل ينجح
    valid_transfer_resp = await auth_client.patch(
        f"/tickets/{ticket.id}/assign",
        data={
            "assigned_to_user_id": second_agent.id,
            "transfer_reason": "التذكرة تقع ضمن اختصاص الزميل في مشاكل السيرفرات",
        },
    )
    assert valid_transfer_resp.status_code == 200


# =============================================================================
# 7. Whisper Notes Internal Isolation Test
# =============================================================================
async def test_whisper_note_internal_isolation(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
    test_user: User,
):
    """
    التحقق من عزل الملاحظات السرية والهمسات الداخلية (Whisper Notes Isolation):
    الملاحظات الداخلية (is_internal=True) تظهر بنمط مميز باللون الأصفر التحذيري
    (bg-warning/15 border-warning/40) وشارة صريحة (ملاحظة داخلية سرية / Whisper Note).
    """
    ticket = await ticket_service.create_ticket(
        db=db_session,
        ticket_in=TicketCreate(
            contact_id=sample_contact.id,
            subject="تذكرة لاختبار الملاحظات الداخلية",
            priority=TicketPriority.MEDIUM,
        ),
    )

    # إضافة ملاحظة داخلية سرية
    await ticket_service.add_comment(
        db=db_session,
        ticket_id=ticket.id,
        comment_in=TicketCommentCreate(
            content="ملاحظة سرية لفريق العمل: العميل مستاء ويجب الحذر في الصياغة.",
            is_internal=True,
        ),
        user_id=test_user.id,
    )

    # جلب تفاصيل التذكرة عبر نافذة التفاصيل HTMX Modal
    drawer_resp = await auth_client.get(
        f"/tickets/{ticket.id}",
        headers={"HX-Request": "true"},
    )
    assert drawer_resp.status_code == 200

    # التحقق من تطبيق فئات التصميم الدلالي الداخلي
    assert "bg-warning/15" in drawer_resp.text or "border-warning/40" in drawer_resp.text
    assert "ملاحظة داخلية" in drawer_resp.text or "Whisper" in drawer_resp.text
    assert "ملاحظة سرية لفريق العمل" in drawer_resp.text
