"""اختبارات مصفوفة الصلاحيات (RBAC Matrix) والوقاية من ثغرات المعرفات المباشرة (IDOR / BOLA).

يغطي هذا الملف المعايير الأمنية المتقدمة وفق OWASP ASVS v4.0.3:
1. التصعيد الرأسي للصلاحيات (Vertical Privilege Escalation):
   - التحقق من تقييد حسابات المراقبين (Viewer) ومنعهم من إضافة أو تعديل أو حذف أي بيانات في النظام (403 Forbidden).
   - التحقق من سماح النظام للمراقبين (Viewer) باستعراض كافة شاشات القراءة والجداول ولوحات الكانبان والتقارير (200 OK).
   - التحقق من منع الوكلاء (Agent) والمراقبين (Viewer) من الوصول لمهام الإدارة وإدارة الفريق (Team Management) المخصصة للمدير (Admin).
2. العبث بمعرفات الكائنات (Horizontal IDOR / BOLA Prevention):
   - منع إنشاء صفقات أو تذاكر أو تسجيل تفاعلات بربطها بعملاء وهميين أو محذوفين (404 Not Found).
   - منع التلاعب بمعرفات الصفقات أو التذاكر في طلبات التحديث والحذف (404 Not Found).
   - عزل جلسات المستخدمين في Redis والتأكد من أن إلغاء الجلسات لا يمس مستخدمين آخرين.
3. حدود التحقق من الهوية (Authentication Boundaries):
   - التحقق من إعادة توجيه الطلبات غير المصادقة (303 إلى /auth/login).
   - التحقق من إرجاع ترويسة HX-Redirect عند إرسال طلبات HTMX غير مصادقة.
"""

import uuid
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token, create_refresh_token, hash_password
from nexuscrm.core.token_store import token_store
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus
from nexuscrm.modules.workflows.models import Workflow, WorkflowTriggerType

# ==============================================================================
# Fixtures لتجهيز المستخدمين بمختلف الأدوار (Admin, Agent, Viewer)
# ==============================================================================


@pytest.fixture
async def viewer_user(db_session: AsyncSession) -> User:
    """مستخدم بصلاحية مراقب تقارير فقط (Viewer)."""
    user = User(
        email=f"viewer_{uuid.uuid4().hex[:8]}@nexuscrm.com",
        hashed_password=hash_password("ViewerPass123!"),
        full_name="مراقب تقارير واحصائيات",
        role=UserRole.VIEWER,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
def viewer_client(client: AsyncClient, viewer_user: User) -> AsyncClient:
    """عميل HTTP مصادق بهوية المراقب (Viewer)."""
    token = create_access_token(subject=viewer_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
def agent_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """عميل HTTP مصادق بهوية وكيل المبيعات (Agent)."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
async def admin_user(db_session: AsyncSession) -> User:
    """مستخدم بصلاحية مدير النظام (Admin)."""
    user = User(
        email=f"admin_{uuid.uuid4().hex[:8]}@nexuscrm.com",
        hashed_password=hash_password("AdminPass123!"),
        full_name="مدير النظام الرئيسي",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
def admin_client(client: AsyncClient, admin_user: User) -> AsyncClient:
    """عميل HTTP مصادق بهوية مدير النظام (Admin)."""
    token = create_access_token(subject=admin_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
async def sample_contact(db_session: AsyncSession, test_user: User) -> Contact:
    """عميل مسجل للاختبار."""
    contact = Contact(
        name="عبدالله القحطاني",
        phone="+966500000001",
        email=f"abdullah_{uuid.uuid4().hex[:6]}@example.com",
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
async def sample_deal(db_session: AsyncSession, sample_contact: Contact) -> Deal:
    """صفقة مسجلة للاختبار."""
    deal = Deal(
        title="تجهيز خوادم سحابية",
        value=Decimal("75000.00"),
        currency="SAR",
        stage=ContactStage.NEGOTIATION,
        contact_id=sample_contact.id,
        is_deleted=False,
    )
    db_session.add(deal)
    await db_session.flush()
    await db_session.refresh(deal)
    return deal


@pytest.fixture
async def sample_ticket(db_session: AsyncSession, sample_contact: Contact) -> Ticket:
    """تذكرة دعم مسجلة للاختبار."""
    ticket = Ticket(
        subject="مشكلة في تسجيل الدخول عبر البوابة",
        description="العميل يواجه خطأ عند محاولة إدخال كود التحقق",
        priority=TicketPriority.HIGH,
        status=TicketStatus.OPEN,
        contact_id=sample_contact.id,
        is_deleted=False,
    )
    db_session.add(ticket)
    await db_session.flush()
    await db_session.refresh(ticket)
    return ticket


@pytest.fixture
async def sample_workflow(db_session: AsyncSession) -> Workflow:
    """مسار عمل مسجل للاختبار."""
    workflow = Workflow(
        name="ترحيب تلقائي بالعميل الجديد",
        description="إرسال بريد ترحيبي فور إضافة العميل",
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        workflow_graph={"nodes": [{"id": "n1", "type": "trigger", "name": "Start"}]},
        is_active=True,
        is_deleted=False,
    )
    db_session.add(workflow)
    await db_session.flush()
    await db_session.refresh(workflow)
    return workflow


# ==============================================================================
# 1. اختبارات التصعيد الرأسي: منع المراقب (Viewer) من التعديل (403 Forbidden)
# ==============================================================================


@pytest.mark.asyncio
async def test_viewer_cannot_create_contact(viewer_client: AsyncClient):
    """التحقق من رفض إضافة عميل جديد بحساب المراقب (403 Forbidden)."""
    response = await viewer_client.post(
        "/contacts",
        data={
            "name": "محاولة إضافة غير مصرحة",
            "phone": "+966599999999",
            "email": "unauthorized@test.com",
            "stage": "lead",
        },
    )
    assert response.status_code == 403
    assert "حسابك بصفة مراقب فقط" in response.text


@pytest.mark.asyncio
async def test_viewer_cannot_update_contact(viewer_client: AsyncClient, sample_contact: Contact):
    """التحقق من رفض تعديل بيانات عميل بحساب المراقب (403 Forbidden)."""
    response = await viewer_client.patch(
        f"/contacts/{sample_contact.id}",
        data={"name": "اسم معدل غير مصرح"},
    )
    assert response.status_code == 403
    assert "حسابك بصفة مراقب فقط" in response.text


@pytest.mark.asyncio
async def test_viewer_cannot_delete_contact(viewer_client: AsyncClient, sample_contact: Contact):
    """التحقق من رفض حذف عميل بحساب المراقب (403 Forbidden)."""
    response = await viewer_client.delete(f"/contacts/{sample_contact.id}")
    assert response.status_code == 403
    assert "حسابك بصفة مراقب فقط" in response.text


@pytest.mark.asyncio
async def test_viewer_cannot_create_deal(viewer_client: AsyncClient, sample_contact: Contact):
    """التحقق من رفض إنشاء صفقة مبيعات بحساب المراقب (403 Forbidden)."""
    response = await viewer_client.post(
        "/pipeline/deals",
        data={
            "title": "صفقة غير مصرحة",
            "value": "50000",
            "contact_id": str(sample_contact.id),
            "stage": "lead",
        },
    )
    assert response.status_code == 403
    assert "حسابك بصفة مراقب فقط" in response.text


@pytest.mark.asyncio
async def test_viewer_cannot_update_deal_stage(viewer_client: AsyncClient, sample_deal: Deal):
    """التحقق من رفض نقل مرحلة الصفقة بحساب المراقب (403 Forbidden)."""
    response = await viewer_client.patch(
        f"/pipeline/deals/{sample_deal.id}/stage",
        data={"stage": "closed_won"},
    )
    assert response.status_code == 403
    assert "حسابك بصفة مراقب فقط" in response.text


@pytest.mark.asyncio
async def test_viewer_cannot_delete_deal(viewer_client: AsyncClient, sample_deal: Deal):
    """التحقق من رفض حذف صفقة بحساب المراقب (403 Forbidden)."""
    response = await viewer_client.delete(f"/pipeline/deals/{sample_deal.id}")
    assert response.status_code == 403
    assert "حسابك بصفة مراقب فقط" in response.text


@pytest.mark.asyncio
async def test_viewer_cannot_create_ticket(viewer_client: AsyncClient, sample_contact: Contact):
    """التحقق من رفض إنشاء تذكرة دعم بحساب المراقب (403 Forbidden)."""
    response = await viewer_client.post(
        "/tickets",
        data={
            "contact_id": str(sample_contact.id),
            "subject": "محاولة فتح تذكرة بدون تصريح",
            "priority": "medium",
        },
    )
    assert response.status_code == 403
    assert "حسابك بصفة مراقب فقط" in response.text


@pytest.mark.asyncio
async def test_viewer_cannot_update_ticket_status(
    viewer_client: AsyncClient, sample_ticket: Ticket
):
    """التحقق من رفض تغيير حالة التذكرة بحساب المراقب (403 Forbidden)."""
    response = await viewer_client.patch(
        f"/tickets/{sample_ticket.id}/status",
        data={"status": "resolved"},
    )
    assert response.status_code == 403
    assert "حسابك بصفة مراقب فقط" in response.text


@pytest.mark.asyncio
async def test_viewer_cannot_comment_on_ticket(viewer_client: AsyncClient, sample_ticket: Ticket):
    """التحقق من رفض إضافة رد أو تعليق على التذكرة بحساب المراقب (403 Forbidden)."""
    response = await viewer_client.post(
        f"/tickets/{sample_ticket.id}/comments",
        data={"content": "تعليق غير مصرح به", "is_internal": "false"},
    )
    assert response.status_code == 403
    assert "حسابك بصفة مراقب فقط" in response.text


@pytest.mark.asyncio
async def test_viewer_cannot_delete_ticket(viewer_client: AsyncClient, sample_ticket: Ticket):
    """التحقق من رفض حذف التذكرة بحساب المراقب (403 Forbidden)."""
    response = await viewer_client.delete(f"/tickets/{sample_ticket.id}")
    assert response.status_code == 403
    assert "حسابك بصفة مراقب فقط" in response.text


@pytest.mark.asyncio
async def test_viewer_cannot_create_workflow(viewer_client: AsyncClient):
    """التحقق من رفض إنشاء مسار عمل بحساب المراقب (403 Forbidden)."""
    response = await viewer_client.post(
        "/workflows",
        data={"name": "مسار غير مصرح", "trigger_type": "contact.created"},
    )
    assert response.status_code == 403
    assert any(term in response.text for term in ["مدير النظام", "مراقب", "غير مصرح"])


@pytest.mark.asyncio
async def test_viewer_cannot_modify_workflow_graph(
    viewer_client: AsyncClient, sample_workflow: Workflow
):
    """التحقق من رفض تعديل مخطط المسار الشبكي بحساب المراقب (403 Forbidden)."""
    response = await viewer_client.put(
        f"/workflows/{sample_workflow.id}/graph",
        json={"workflow_graph": {"nodes": []}},
    )
    assert response.status_code == 403
    assert any(term in response.text for term in ["مدير النظام", "مراقب", "غير مصرح"])


@pytest.mark.asyncio
async def test_viewer_cannot_log_interaction(viewer_client: AsyncClient, sample_contact: Contact):
    """التحقق من رفض تسجيل تفاعل أو ملاحظة بحساب المراقب (403 Forbidden)."""
    response = await viewer_client.post(
        f"/contacts/{sample_contact.id}/interactions",
        data={"channel": "notes", "raw_text": "ملاحظة غير مصرح بها"},
    )
    assert response.status_code == 403
    assert "حسابك بصفة مراقب فقط" in response.text


# ==============================================================================
# 2. اختبارات السماح للمراقب بالقراءة فقط (200 OK Read-Only Matrix)
# ==============================================================================


@pytest.mark.asyncio
async def test_viewer_can_view_all_read_screens(
    viewer_client: AsyncClient,
    sample_contact: Contact,
    sample_deal: Deal,
    sample_ticket: Ticket,
    sample_workflow: Workflow,
):
    """التحقق من أن المراقب (Viewer) يستطيع استعراض جميع الشاشات والجداول والتقارير بنجاح."""
    # 1. قائمة العملاء
    resp_contacts = await viewer_client.get("/contacts")
    assert resp_contacts.status_code == 200
    assert sample_contact.name in resp_contacts.text

    # 2. صفحة تفاصيل العميل
    resp_detail = await viewer_client.get(f"/contacts/{sample_contact.id}")
    assert resp_detail.status_code == 200

    # 3. لوحة مسار المبيعات (الكانبان)
    resp_pipeline = await viewer_client.get("/pipeline")
    assert resp_pipeline.status_code == 200
    assert sample_deal.title in resp_pipeline.text

    # 4. قائمة التذاكر
    resp_tickets = await viewer_client.get("/tickets")
    assert resp_tickets.status_code == 200
    assert sample_ticket.subject in resp_tickets.text

    # 5. قائمة مسارات العمل
    resp_workflows = await viewer_client.get("/workflows")
    assert resp_workflows.status_code == 200
    assert sample_workflow.name in resp_workflows.text

    # 6. الصفحة الشخصية
    resp_profile = await viewer_client.get("/profile")
    assert resp_profile.status_code == 200


# ==============================================================================
# 3. اختبارات حظر الوكيل (Agent) من مهام المدير (Admin-Only Routes)
# ==============================================================================


@pytest.mark.asyncio
async def test_agent_cannot_access_or_mutate_team(agent_client: AsyncClient):
    """التحقق من حظر الوكيل (Agent) تماماً من لوحة إدارة الفريق ومحاولة إنشاء أعضاء جدد."""
    # استعراض لوحة الموظفين
    resp_get = await agent_client.get("/team")
    assert resp_get.status_code == 403
    assert "هذه العملية تتطلب صلاحيات مدير النظام" in resp_get.text

    # محاولة إضافة موظف جديد
    resp_post = await agent_client.post(
        "/team",
        data={
            "email": "hacker_agent@nexuscrm.com",
            "full_name": "هاكر منتحل",
            "password": "Password123!",
            "role": "admin",
        },
    )
    assert resp_post.status_code == 403
    assert "هذه العملية تتطلب صلاحيات مدير النظام" in resp_post.text


# ==============================================================================
# 4. اختبارات الوقاية من ثغرات المعرفات المباشرة (IDOR / BOLA Prevention)
# ==============================================================================


@pytest.mark.asyncio
async def test_idor_ticket_creation_with_nonexistent_contact(agent_client: AsyncClient):
    """التحقق من رفض ربط تذكرة بعميل غير موجود (Clean 404 بدون تسريب بيانات تقنية)."""
    response = await agent_client.post(
        "/tickets",
        data={
            "contact_id": "999999",  # معرف وهمي غير موجود
            "subject": "تذكرة لعميل وهمي",
            "priority": "low",
        },
    )
    assert response.status_code == 404
    assert "العميل المحدد غير موجود" in response.text


@pytest.mark.asyncio
async def test_idor_ticket_creation_with_soft_deleted_contact(
    agent_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """التحقق من رفض ربط تذكرة بعميل موجود في سلة المحذوفات (IDOR / State Bypass)."""
    sample_contact.is_deleted = True
    await db_session.flush()

    response = await agent_client.post(
        "/tickets",
        data={
            "contact_id": str(sample_contact.id),
            "subject": "تذكرة لعميل محذوف",
            "priority": "low",
        },
    )
    assert response.status_code == 404
    assert "تم حذفه مسبقاً" in response.text


@pytest.mark.asyncio
async def test_idor_interaction_logging_with_nonexistent_contact(agent_client: AsyncClient):
    """التحقق من رفض تسجيل تفاعل على عميل غير موجود (404 Not Found)."""
    response = await agent_client.post(
        "/contacts/999999/interactions",
        data={"channel": "notes", "raw_text": "محاولة حقن ملاحظة على معرف وهمي"},
    )
    assert response.status_code == 404
    assert "غير موجود" in response.text


@pytest.mark.asyncio
async def test_idor_deal_stage_update_on_nonexistent_deal(agent_client: AsyncClient):
    """التحقق من رفض تحديث مرحلة صفقة غير موجودة (404 Not Found)."""
    response = await agent_client.patch(
        "/pipeline/deals/999999/stage",
        data={"stage": "won"},
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_idor_ticket_status_update_on_nonexistent_ticket(agent_client: AsyncClient):
    """التحقق من رفض تحديث حالة تذكرة غير موجودة (404 Not Found)."""
    response = await agent_client.patch(
        "/tickets/999999/status",
        data={"status": "closed"},
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_idor_session_revocation_isolation(
    client: AsyncClient,
    test_user: User,
    viewer_user: User,
):
    """
    التحقق من عزل الجلسات: قيام المستخدم (أ) بإنهاء جلساته الأخرى لا يؤثر نهائياً
    على رموز التجديد المخزنة في Redis الخاصة بالمستخدم (ب).
    """
    # 1. إصدار وتخزين رمز تجديد للمستخدم (ب)
    user_b_refresh, jti_b = create_refresh_token(subject=viewer_user.id)

    await token_store.store_refresh_token(
        user_id=viewer_user.id,
        jti=jti_b,
        ttl_seconds=3600,
    )
    # التأكد من أنه نشط
    assert await token_store.is_refresh_token_valid(viewer_user.id, jti_b) is True

    # 2. قيام المستخدم (أ) بتسجيل الدخول وإلغاء جلساته
    user_a_token = create_access_token(subject=test_user.id)
    user_a_refresh, _ = create_refresh_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, user_a_token)
    client.cookies.set(settings.REFRESH_COOKIE_NAME, user_a_refresh)

    response = await client.post("/profile/revoke-other-sessions")
    assert response.status_code == 204

    # 3. التحقق الحاسم: رمز المستخدم (ب) ما زال نشطاً وسليماً 100%
    assert await token_store.is_refresh_token_valid(viewer_user.id, jti_b) is True


@pytest.mark.asyncio
async def test_profile_update_isolated_to_authenticated_user(
    agent_client: AsyncClient,
    test_user: User,
    viewer_user: User,
    db_session: AsyncSession,
):
    """التحقق من أن تعديل الملف الشخصي يعدل فقط حساب المستخدم الحالي ولا يمكنه المساس بأي مستخدم آخر."""
    initial_viewer_name = viewer_user.full_name

    response = await agent_client.patch(
        "/profile/info",
        data={"full_name": "سعود بن فهد المحدث"},
    )
    assert response.status_code in [200, 204, 303]

    await db_session.refresh(test_user)
    await db_session.refresh(viewer_user)

    # حساب المستخدم الحالي تم تحديثه
    assert test_user.full_name == "سعود بن فهد المحدث"
    # حساب المستخدم الآخر لم يتأثر مطلقاً
    assert viewer_user.full_name == initial_viewer_name


# ==============================================================================
# 5. اختبارات حدود المصادقة للطلبات غير المصادقة (Authentication Boundary)
# ==============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "protected_path",
    [
        "/contacts",
        "/pipeline",
        "/tickets",
        "/workflows",
        "/team",
        "/profile",
    ],
)
async def test_unauthenticated_web_requests_redirect(client: AsyncClient, protected_path: str):
    """التحقق من إعادة توجيه الزوار غير المصادقين لصفحة تسجيل الدخول (303 See Other)."""
    client.cookies.clear()
    response = await client.get(protected_path, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/auth/login"


@pytest.mark.asyncio
async def test_unauthenticated_htmx_requests_return_hx_redirect(client: AsyncClient):
    """التحقق من إرجاع ترويسة HX-Redirect عند طلب HTMX غير مصادق."""
    client.cookies.clear()
    response = await client.get("/contacts", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert response.headers.get("HX-Redirect") == "/auth/login"
