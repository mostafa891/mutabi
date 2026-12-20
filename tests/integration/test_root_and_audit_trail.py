import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.dependencies import require_admin, require_root
from nexuscrm.core.security import create_access_token, hash_password
from nexuscrm.modules.audit.models import AuditLog
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.team.schemas import MemberCreate, MemberUpdate
from nexuscrm.modules.team.service import team_service


@pytest.fixture
async def root_user(db_session: AsyncSession) -> User:
    """تجهيز مستخدم مالك النظام (ROOT Superuser id=1 أو role=ROOT) للاختبار."""
    uid = uuid.uuid4().hex[:8]
    user = User(
        email=f"root_{uid}@nexuscrm.com",
        hashed_password=hash_password("RootMasterKey2026!"),
        full_name="مالك النظام (Break-Glass ROOT)",
        role=UserRole.ROOT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def standard_admin(db_session: AsyncSession) -> User:
    """تجهيز مدير عمليات عادي (Admin وليس Root)."""
    uid = uuid.uuid4().hex[:8]
    user = User(
        email=f"admin_{uid}@nexuscrm.com",
        hashed_password=hash_password("AdminPassWord123!"),
        full_name="مدير العمليات اليومية",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def peer_admin(db_session: AsyncSession) -> User:
    """تجهيز مدير نظام ثانٍ لاختبار الفصل بين السلطات (Admin vs Admin)."""
    uid = uuid.uuid4().hex[:8]
    user = User(
        email=f"peer_admin_{uid}@nexuscrm.com",
        hashed_password=hash_password("PeerAdminPass123!"),
        full_name="مدير المبيعات الزميل",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
def root_client(client: AsyncClient, root_user: User) -> AsyncClient:
    """عميل HTTP مصادق يحمل كوكيز حساب الجذر ROOT."""
    token = create_access_token(subject=root_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
def admin_client_test(client: AsyncClient, standard_admin: User) -> AsyncClient:
    """عميل HTTP مصادق يحمل كوكيز مدير النظام العادي."""
    token = create_access_token(subject=standard_admin.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


# ==============================================================================
# 1. اختبارات واجهة المستخدم لشريط تحذير الـ ROOT (UX Safety Banner)
# ==============================================================================


async def test_root_superuser_banner_displayed(root_client: AsyncClient):
    """التحقق من ظهور الشريط التحذيري الكهرماني/الأحمر الفاخر عند تسجيل دخول الـ ROOT."""
    response = await root_client.get("/team")
    assert response.status_code == 200
    assert "Root Superuser Warning Banner" in response.text
    assert "BREAK-GLASS" in response.text
    assert "وضع الجذر النشط" in response.text or "Active Root Mode" in response.text


async def test_admin_does_not_see_root_banner(admin_client_test: AsyncClient):
    """التحقق من عدم ظهور شريط الـ Break-Glass لحسابات الـ Admin العادية."""
    response = await admin_client_test.get("/team")
    assert response.status_code == 200
    assert "Root Superuser Warning Banner" not in response.text
    assert "BREAK-GLASS" not in response.text


# ==============================================================================
# 2. اختبارات حصانة حساب الجذر ومنع التعدي (ROOT Immutability & Anti-Lockout)
# ==============================================================================


async def test_admin_cannot_demote_or_deactivate_root(
    db_session: AsyncSession,
    standard_admin: User,
    root_user: User,
):
    """التحقق من منع أي Admin عادي من تعديل بيانات أو صلاحيات حساب الـ ROOT (403 Forbidden)."""
    with pytest.raises(Exception) as exc_info:
        await team_service.update_member(
            db=db_session,
            user_id=root_user.id,
            member_in=MemberUpdate(full_name="مخترق الحساب", role=UserRole.AGENT),
            actor=standard_admin,
        )
    assert exc_info.value.status_code == 403
    assert "حساب الجذر (Root) محمي" in exc_info.value.detail


async def test_admin_cannot_toggle_root_status(
    db_session: AsyncSession,
    standard_admin: User,
    root_user: User,
):
    """التحقق من حظر تجميد أو تعطيل حساب الجذر مطلقاً لمنع قفل النظام."""
    with pytest.raises(Exception) as exc_info:
        await team_service.toggle_status(
            db=db_session,
            user_id=root_user.id,
            actor=standard_admin,
        )
    assert exc_info.value.status_code == 403
    assert "حساب الجذر (Root) محمي ولا يمكن تعطيله" in exc_info.value.detail


async def test_root_cannot_demote_or_deactivate_itself(
    db_session: AsyncSession,
    root_user: User,
):
    """حتى المالك نفسه ممنوع برمجياً من تخفيض رتبته عن ROOT أو تعطيل نفسه لمنع قفل النظام."""
    with pytest.raises(Exception) as exc_info:
        await team_service.update_member(
            db=db_session,
            user_id=root_user.id,
            member_in=MemberUpdate(role=UserRole.AGENT),
            actor=root_user,
        )
    assert exc_info.value.status_code == 400
    assert "لا يمكن تخفيض رتبة حساب الجذر" in exc_info.value.detail


# ==============================================================================
# 3. اختبارات الفصل بين السلطات (Separation of Duties: Admin cannot fire Admin)
# ==============================================================================


async def test_admin_cannot_modify_or_demote_peer_admin(
    db_session: AsyncSession,
    standard_admin: User,
    peer_admin: User,
):
    """التحقق من أن الأدمن لا يمكنه عزل أدمن زميل له (حصري للـ ROOT)."""
    with pytest.raises(Exception) as exc_info:
        await team_service.update_member(
            db=db_session,
            user_id=peer_admin.id,
            member_in=MemberUpdate(role=UserRole.AGENT),
            actor=standard_admin,
        )
    assert exc_info.value.status_code == 403
    assert "حصري لحساب الجذر (Root)" in exc_info.value.detail


async def test_admin_cannot_create_root_user(
    db_session: AsyncSession,
    standard_admin: User,
):
    """التحقق من حظر أي Admin من إنشاء مستخدم جديد برتبة ROOT."""
    with pytest.raises(Exception) as exc_info:
        await team_service.create_member(
            db=db_session,
            member_in=MemberCreate(
                email="fake_root@nexuscrm.com",
                password="FakePassword123!",
                role=UserRole.ROOT,
            ),
            actor=standard_admin,
        )
    assert exc_info.value.status_code == 403
    assert "محصورة حصرياً بحساب الجذر" in exc_info.value.detail


# ==============================================================================
# 4. اختبارات بوابات الصلاحية (Dependencies Guards: require_root & require_admin)
# ==============================================================================


async def test_require_root_guard(
    root_user: User,
    standard_admin: User,
    test_user: User,
):
    """التحقق من أن require_root تقبل ROOT فقط وترفض Admin و Agent."""
    # 1. المالك يمر بنجاح
    validated_root = await require_root(root_user)
    assert validated_root.id == root_user.id

    # 2. المدير العادي يُرفض بـ 403
    with pytest.raises(Exception) as exc_admin:
        await require_root(standard_admin)
    assert exc_admin.value.status_code == 403
    assert "حصرية لحساب الجذر الأساسي" in exc_admin.value.detail

    # 3. الموظف العادي يُرفض بـ 403
    with pytest.raises(Exception) as exc_agent:
        await require_root(test_user)
    assert exc_agent.value.status_code == 403


async def test_require_admin_guard_accepts_both_root_and_admin(
    root_user: User,
    standard_admin: User,
    test_user: User,
):
    """التحقق من أن require_admin تقبل كلاً من ROOT و ADMIN وترفض AGENT."""
    assert (await require_admin(root_user)).id == root_user.id
    assert (await require_admin(standard_admin)).id == standard_admin.id

    with pytest.raises(Exception) as exc_agent:
        await require_admin(test_user)
    assert exc_agent.value.status_code == 403


# ==============================================================================
# 5. اختبارات سجل التدقيق الجنائي غير القابل للتعديل (Forensic Audit Trail)
# ==============================================================================


async def test_audit_log_recorded_on_member_creation(
    db_session: AsyncSession,
    standard_admin: User,
):
    """التحقق من كتابة سجل تدقيق مفصل في جدول audit_logs عند إنشاء موظف."""
    new_member = await team_service.create_member(
        db=db_session,
        member_in=MemberCreate(
            email="audit_trainee@nexuscrm.com",
            full_name="متدرب جديد",
            password="StrongPassword123!",
            role=UserRole.AGENT,
        ),
        actor=standard_admin,
    )

    # التحقق من وجود السجل في جدول audit_logs
    stmt = (
        select(AuditLog)
        .where(AuditLog.entity_type == "user")
        .where(AuditLog.entity_id == new_member.id)
    )
    result = await db_session.execute(stmt)
    log_entry = result.scalar_one_or_none()

    assert log_entry is not None
    assert log_entry.action == "CREATE"
    assert log_entry.user_email == standard_admin.email
    assert log_entry.user_role == "admin"
    assert log_entry.changes["email"]["new"] == "audit_trainee@nexuscrm.com"
    assert log_entry.changes["role"]["new"] == "agent"


async def test_audit_log_recorded_on_member_update(
    db_session: AsyncSession,
    root_user: User,
    peer_admin: User,
):
    """التحقق من تسجيل التعديلات وسجل الفوارق (JSONB changes) عند تعديل الموظف."""
    await team_service.update_member(
        db=db_session,
        user_id=peer_admin.id,
        member_in=MemberUpdate(full_name="مدير المبيعات المعتمد"),
        actor=root_user,
    )

    timeline = await audit_service.get_entity_timeline(
        db=db_session,
        entity_type="user",
        entity_id=peer_admin.id,
    )

    assert len(timeline) >= 1
    update_log = timeline[0]
    assert update_log.action == "UPDATE"
    assert update_log.user_email == root_user.email
    assert "full_name" in update_log.changes
    assert update_log.changes["full_name"]["new"] == "مدير المبيعات المعتمد"
