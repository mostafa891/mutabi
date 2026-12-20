import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token, hash_password
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.team.service import team_service


@pytest.fixture
async def admin_user(db_session: AsyncSession) -> User:
    """تجهيز مستخدم مدير نظام (Admin) للاختبار."""
    user = User(
        email="super_admin_test@nexuscrm.com",
        hashed_password=hash_password("SuperSecretAdmin123!"),
        full_name="المدير التنفيذي للفرع",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
def admin_client(client: AsyncClient, admin_user: User) -> AsyncClient:
    """عميل HTTP مصادق يحمل كوكيز صلاحية المدير."""
    token = create_access_token(subject=admin_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
def agent_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """عميل HTTP مصادق يحمل كوكيز صلاحية وكيل (Agent وليس Admin)."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


async def test_team_page_accessible_by_admin(admin_client: AsyncClient):
    """تحقق من قدرة المدير على تصفح صفحة فريق العمل بنجاح (200 OK)."""
    response = await admin_client.get("/team")
    assert response.status_code == 200
    assert "فريق العمل والموظفين" in response.text
    assert "إضافة موظف جديد" in response.text
    assert "super_admin_test@nexuscrm.com" in response.text


async def test_team_page_forbidden_for_agent(agent_client: AsyncClient):
    """تحقق من حظر وصول الموظف العادي (Agent) لصفحة إدارة الفريق (403 Forbidden)."""
    response = await agent_client.get("/team")
    assert response.status_code == 403
    assert "هذه العملية تتطلب صلاحيات مدير النظام" in response.text


async def test_team_page_redirect_for_unauthenticated(client: AsyncClient):
    """تحقق من إعادة توجيه غير المسجلين لصفحة تسجيل الدخول (303)."""
    response = await client.get("/team", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/auth/login"


async def test_create_new_member_flow(
    admin_client: AsyncClient,
    db_session: AsyncSession,
):
    """تحقق من إنشاء موظف جديد بنجاح وتخزينه في قاعدة البيانات."""
    payload = {
        "email": "salman.sales@nexuscrm.com",
        "full_name": "سلمان الدوسري",
        "password": "StrongPassword2026!",
        "role": "agent",
    }
    response = await admin_client.post(
        "/team",
        data=payload,
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 204
    assert "memberSaved" in response.headers.get("HX-Trigger", "")

    # فحص وجود الموظف في قاعدة البيانات
    member = await team_service.user_repo.get_by_email(db_session, "salman.sales@nexuscrm.com")
    assert member is not None
    assert member.full_name == "سلمان الدوسري"
    assert member.role == UserRole.AGENT
    assert member.is_active is True


async def test_create_member_duplicate_email_fails(
    admin_client: AsyncClient,
    admin_user: User,
):
    """تحقق من رفض تكرار البريد الإلكتروني للموظف وإرجاع تنبيه 400."""
    payload = {
        "email": admin_user.email,  # نفس البريد
        "full_name": "شخص منتحل",
        "password": "StrongPassword2026!",
        "role": "agent",
    }
    response = await admin_client.post(
        "/team",
        data=payload,
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 400
    assert "مسجل مسبقاً" in response.text


async def test_toggle_member_status(
    admin_client: AsyncClient,
    test_user: User,
    db_session: AsyncSession,
):
    """تحقق من قدرة المدير على تجميد وتفعيل حساب الموظف."""
    assert test_user.is_active is True

    # 1. تجميد الحساب
    response = await admin_client.post(f"/team/{test_user.id}/toggle-status")
    assert response.status_code == 200
    assert "معطل مؤقتاً" in response.text

    await db_session.refresh(test_user)
    assert test_user.is_active is False

    # 2. إعادة تفعيل الحساب
    response2 = await admin_client.post(f"/team/{test_user.id}/toggle-status")
    assert response2.status_code == 200
    assert "نشط ومفعل" in response2.text

    await db_session.refresh(test_user)
    assert test_user.is_active is True


async def test_admin_cannot_deactivate_self(
    admin_client: AsyncClient,
    admin_user: User,
):
    """تحقق من حظر تعطيل المدير لحسابه الشخصي."""
    response = await admin_client.post(f"/team/{admin_user.id}/toggle-status")
    assert response.status_code == 400
    assert "لا يمكن للمدير تعطيل حسابه الشخصي" in response.text


async def test_member_detail_modal(
    admin_client: AsyncClient,
    admin_user: User,
):
    """تحقق من عرض نافذة تفاصيل الموظف ومؤشرات مهامه بنجاح."""
    response = await admin_client.get(f"/team/{admin_user.id}/detail")
    assert response.status_code == 200
    assert "تاريخ الانضمام" in response.text
    assert "الصفقات المكلف بها" in response.text
    assert "تذاكر الدعم" in response.text


async def test_update_member_info(
    admin_client: AsyncClient,
    admin_user: User,
    test_user: User,
    db_session: AsyncSession,
):
    """تحقق من تعديل اسم ودور الموظف بنجاح من قبل الإدارة العليا (ROOT)."""
    admin_user.role = UserRole.ROOT
    await db_session.flush()
    payload = {
        "full_name": "سارة القحطاني المحدث",
        "role": "admin",
        "is_active": "true",
    }
    response = await admin_client.patch(
        f"/team/{test_user.id}",
        data=payload,
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 204

    await db_session.refresh(test_user)
    assert test_user.full_name == "سارة القحطاني المحدث"
    assert test_user.role == UserRole.ADMIN


async def test_team_search_filter(admin_client: AsyncClient, admin_user: User):
    """تحقق من فلترة وبحث الموظفين بالاسم عبر HTMX."""
    response = await admin_client.get(
        f"/team?search={admin_user.email}",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert admin_user.email in response.text


async def test_team_role_filter(admin_client: AsyncClient, admin_user: User):
    """تحقق من فلترة الموظفين حسب الدور (admin / agent)."""
    response = await admin_client.get(
        "/team?role=admin",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert admin_user.email in response.text


async def test_team_cards_view(admin_client: AsyncClient, admin_user: User):
    """تحقق من تفعيل نمط بطاقات الفريق (Cards View)."""
    response = await admin_client.get(
        "/team?view_mode=cards",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert f"member-card-{admin_user.id}" in response.text


async def test_audit_logs_accessible_by_admin(
    admin_client: AsyncClient,
    admin_user: User,
    db_session: AsyncSession,
):
    """تحقق من قدرة المدير على استعراض سجلات التدقيق الجنائي عبر HTMX."""
    from nexuscrm.modules.audit.models import AuditLog

    log_entry = AuditLog(
        user_id=admin_user.id,
        user_email=admin_user.email,
        user_role=admin_user.role.value,
        action="security.login",
        entity_type="user",
        entity_id=admin_user.id,
        summary="تم تسجيل دخول المدير بنجاح",
        ip_address="127.0.0.1",
    )
    db_session.add(log_entry)
    await db_session.flush()

    response = await admin_client.get("/team/audit-logs", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert "سجل العمليات والتدقيق الجنائي" in response.text
    assert admin_user.email in response.text
    assert "security.login" in response.text


async def test_audit_logs_forbidden_for_agent(agent_client: AsyncClient):
    """تحقق من حظر وصول الموظف العادي لسجلات التدقيق (403 Forbidden)."""
    response = await agent_client.get("/team/audit-logs")
    assert response.status_code == 403
    assert "هذه العملية تتطلب صلاحيات مدير النظام" in response.text
