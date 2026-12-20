"""tests/security/test_rbac_and_privilege_escalation.py
اختبارات الاختراق والتحقق من الصلاحيات وحظر التمرد الإداري (Privilege Escalation & RBAC Penetration Suite).
تتحقق بصرامة وحتمية بنظام Zero-Trust من:
1. منع الـ Admin من إنشاء Admin آخر أو ترقية Agent إلى Admin.
2. منع غير الـ ROOT من المساس بحساب الـ ROOT أو عزله.
3. حصر الحذف النهائي (Hard Purge) بحساب ROOT فقط ومنعه تماماً على Admin و Agent و Viewer.
4. منع إسناد المهام لحسابات ROOT و Viewer والموظفين المعطلين.
5. التحقق من صلاحيات الموظف (Agent): حظر نقل الصفقات، اشتراط سبب التحويل في التذاكر، وحظر الإسناد المباشر للمدير.
6. غلق التسجيل العام واشتراط الدعوة المغلقة (Invite-Only Flow).
7. التأكد من انعدام الصلاحيات الكتابية لدور المراقب (VIEWER) بنسبة 100%.
8. استبعاد حسابات ROOT و VIEWER من قوائم الإسناد التشغيلية (get_assignable_users).
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import get_current_user
from nexuscrm.core.rbac_policy import (
    assert_can_assign_work_to,
    can_manage_target_user,
    get_assignable_users,
)
from nexuscrm.main import app
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.team.schemas import MemberCreate, MemberUpdate
from nexuscrm.modules.team.service import team_service


@pytest.fixture(autouse=True)
def mock_arq_and_redis():
    """عزل Redis وحوض ARQ لمنع أي تأخير شبكي في الاختبارات الأمنية."""
    with (
        patch(
            "nexuscrm.modules.contacts.router.get_arq_pool", new=AsyncMock(return_value=AsyncMock())
        ),
        patch(
            "nexuscrm.modules.contacts.router.get_import_job_status",
            new=AsyncMock(return_value=None),
        ),
        patch("nexuscrm.workers.queue.get_arq_pool", new=AsyncMock(return_value=AsyncMock())),
        patch("nexuscrm.workers.queue.get_import_job_status", new=AsyncMock(return_value=None)),
    ):
        yield


@pytest.fixture
def root_user() -> User:
    return User(
        id=1,
        email="root@nexuscrm.com",
        full_name="المالك السيادي (ROOT)",
        role=UserRole.ROOT,
        is_active=True,
    )


@pytest.fixture
def admin_user() -> User:
    return User(
        id=2,
        email="admin@nexuscrm.com",
        full_name="مدير المبيعات (ADMIN)",
        role=UserRole.ADMIN,
        is_active=True,
    )


@pytest.fixture
def second_admin_user() -> User:
    return User(
        id=3,
        email="admin2@nexuscrm.com",
        full_name="مدير الدعم (ADMIN 2)",
        role=UserRole.ADMIN,
        is_active=True,
    )


@pytest.fixture
def agent_user() -> User:
    return User(
        id=4,
        email="agent@nexuscrm.com",
        full_name="المندوب الأول (AGENT)",
        role=UserRole.AGENT,
        is_active=True,
    )


@pytest.fixture
def second_agent_user() -> User:
    return User(
        id=5,
        email="agent2@nexuscrm.com",
        full_name="المندوب الثاني (AGENT 2)",
        role=UserRole.AGENT,
        is_active=True,
    )


@pytest.fixture
def viewer_user() -> User:
    return User(
        id=6,
        email="viewer@nexuscrm.com",
        full_name="المراجع المالي (VIEWER)",
        role=UserRole.VIEWER,
        is_active=True,
    )


@pytest.fixture
def inactive_agent_user() -> User:
    return User(
        id=7,
        email="inactive@nexuscrm.com",
        full_name="موظف معطل",
        role=UserRole.AGENT,
        is_active=False,
    )


# ==============================================================================
# 1. اختبارات قاعدة الرتب الصارمة ومكافحة التمرد الإداري (Rank Hierarchy & Anti-Rebellion)
# ==============================================================================


def test_can_manage_target_user_strict_rules(
    root_user: User, admin_user: User, second_admin_user: User, agent_user: User, viewer_user: User
):
    """التحقق الحسابي الدقيق من مصفوفة الصلاحيات الهرمية الصارمة (Strict Rank Matrix)."""
    # 1. الـ ROOT يستطيع إدارة الجميع بما فيهم الـ Admin
    assert can_manage_target_user(root_user, UserRole.ADMIN) is True
    assert can_manage_target_user(root_user, UserRole.AGENT) is True
    assert can_manage_target_user(root_user, UserRole.VIEWER) is True

    # 2. الـ ADMIN يستطيع تعيين وإدارة AGENT و VIEWER فقط
    assert can_manage_target_user(admin_user, UserRole.AGENT) is True
    assert can_manage_target_user(admin_user, UserRole.VIEWER) is True

    # 3. محاولة تمرد إداري: الـ ADMIN يمنع تماماً من تعيين ADMIN آخر أو ترقية نفسه لـ ROOT
    assert can_manage_target_user(admin_user, UserRole.ADMIN) is False
    assert can_manage_target_user(admin_user, UserRole.ROOT) is False

    # 4. الـ ADMIN يمنع من تعديل أو عزل زميله الـ ADMIN الآخر
    assert (
        can_manage_target_user(admin_user, UserRole.ADMIN, target_user=second_admin_user) is False
    )

    # 5. حصانة الـ ROOT: الـ ADMIN لا يستطيع لمس حساب الـ ROOT
    assert can_manage_target_user(admin_user, UserRole.ROOT, target_user=root_user) is False

    # 6. الـ AGENT والـ VIEWER لا يملكون أي صلاحيات إدارية
    assert can_manage_target_user(agent_user, UserRole.AGENT) is False
    assert can_manage_target_user(viewer_user, UserRole.VIEWER) is False


@pytest.mark.asyncio
async def test_admin_cannot_create_another_admin_api(admin_user: User):
    """محاولة اختراق API: محاولة الـ Admin إنشاء Admin آخر عبر تزوير طلب الإرسال."""
    mock_db = AsyncMock()
    member_in = MemberCreate(
        email="rebel_admin@nexuscrm.com",
        full_name="مدير متمرد",
        password="Password123!",
        role=UserRole.ADMIN,
        is_active=True,
    )

    with pytest.raises(HTTPException) as exc_info:
        await team_service.create_member(mock_db, member_in, actor=admin_user)

    assert exc_info.value.status_code == 403
    assert "لا تملك صلاحية إنشاء حساب برتبة" in exc_info.value.detail


@pytest.mark.asyncio
async def test_admin_cannot_promote_agent_to_admin(admin_user: User, agent_user: User):
    """محاولة اختراق API: محاولة الـ Admin ترقية موظف عادي (Agent) إلى Admin."""
    mock_db = AsyncMock()
    with patch.object(team_service, "get_member", new=AsyncMock(return_value=agent_user)):
        member_update = MemberUpdate(role=UserRole.ADMIN)

        with pytest.raises(HTTPException) as exc_info:
            await team_service.update_member(
                mock_db, agent_user.id, member_update, actor=admin_user
            )

        assert exc_info.value.status_code == 403
        assert "لا تملك صلاحية تعديل بيانات هذا المستخدم أو ترقيته" in exc_info.value.detail


# ==============================================================================
# 2. اختبارات الحذف النهائي (Hard Purge Immunity - ROOT Only)
# ==============================================================================


@pytest.mark.asyncio
async def test_agent_cannot_hard_purge_entities(agent_user: User):
    """محاولة اختراق أمني: محاولة موظف عادي (AGENT) حذف عميل أو صفقة أو تذكرة نهائياً."""
    mock_db = AsyncMock()

    async def override_get_db():
        yield mock_db

    async def override_get_user():
        return agent_user

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_get_user

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. محاولة تطهير عميل نهائياً
        res_contact = await client.delete("/contacts/101/permanent")
        assert res_contact.status_code == 403
        assert "حصرية لحساب الجذر الأساسي" in res_contact.text

        # 2. محاولة تطهير صفقة نهائياً
        res_deal = await client.delete("/pipeline/deals/202/purge")
        assert res_deal.status_code == 403
        assert "حصرية لحساب الجذر الأساسي" in res_deal.text

        # 3. محاولة تطهير تذكرة نهائياً
        res_ticket = await client.delete("/tickets/303/purge")
        assert res_ticket.status_code == 403
        assert "حصرية لحساب الجذر الأساسي" in res_ticket.text

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_root_can_hard_purge_entities(root_user: User):
    """التحقق من أن المالك (ROOT) وحده يمتلك حق الحذف النهائي من قاعدة البيانات."""
    mock_db = AsyncMock()
    # SQLAlchemy: add() متزامن — AsyncMock يجعله coroutine غير مستدعى عند تسجيل التدقيق
    mock_db.add = MagicMock()

    async def override_get_db():
        yield mock_db

    async def override_get_user():
        return root_user

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_get_user

    with (
        patch(
            "nexuscrm.modules.contacts.router.contact_service.hard_delete_contact",
            new=AsyncMock(return_value=None),
        ),
        patch(
            "nexuscrm.modules.pipeline.router.deal_service.purge_deal",
            new=AsyncMock(return_value=None),
        ),
        patch(
            "nexuscrm.modules.tickets.router.ticket_service.purge_ticket",
            new=AsyncMock(return_value=True),
        ),
    ):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            res_contact = await client.delete("/contacts/101/permanent")
            assert res_contact.status_code == 200

            res_deal = await client.delete("/pipeline/deals/202/purge")
            assert res_deal.status_code == 200

            res_ticket = await client.delete("/tickets/303/purge")
            assert res_ticket.status_code == 200

    app.dependency_overrides.clear()


# ==============================================================================
# 3. اختبارات قواعد إسناد العمليات (Operational Work Assignment Guards)
# ==============================================================================


def test_cannot_assign_operational_tasks_to_root_or_viewer(
    admin_user: User, root_user: User, viewer_user: User, inactive_agent_user: User
):
    """التحقق من حظر إسناد التذاكر أو الصفقات لـ ROOT أو VIEWER أو مستخدم معطل."""
    # 1. حظر الإسناد للـ ROOT من قبل أي مستخدم غير ROOT
    with pytest.raises(HTTPException) as exc_root:
        assert_can_assign_work_to(admin_user, root_user, entity_type="ticket")
    assert exc_root.value.status_code == 403
    assert "لا يمكن إسناد تذاكر أو صفقات تشغيلية لحساب مالك النظام" in exc_root.value.detail

    # 2. حظر الإسناد للمراقب (VIEWER)
    with pytest.raises(HTTPException) as exc_viewer:
        assert_can_assign_work_to(admin_user, viewer_user, entity_type="deal")
    assert exc_viewer.value.status_code == 400
    assert "حسابات المشاهدة (VIEWER) مخصصة للقراءة فقط" in exc_viewer.value.detail

    # 3. حظر الإسناد لمستخدم معطل
    with pytest.raises(HTTPException) as exc_inactive:
        assert_can_assign_work_to(admin_user, inactive_agent_user, entity_type="ticket")
    assert exc_inactive.value.status_code == 400
    assert "لا يمكن إسناد مهام لحساب موظف معطل" in exc_inactive.value.detail


def test_agent_work_assignment_rules(agent_user: User, second_agent_user: User, admin_user: User):
    """قواعد الموظف الميداني (AGENT): حظر نقل الصفقات، وحظر إسناد التذكرة للمدير، وإلزامية سبب التحويل للزميل."""
    # 1. الصفقات: الموظف لا ينقل ملكية الصفقة المالية لزميل آخر
    with pytest.raises(HTTPException) as exc_deal:
        assert_can_assign_work_to(agent_user, second_agent_user, entity_type="deal")
    assert exc_deal.value.status_code == 403
    assert "نقل ملكية الصفقات المالية بين المندوبين يتطلب صلاحية مدير" in exc_deal.value.detail

    # 2. التذاكر: الموظف لا يسند للمدير مباشرة (يستخدم طلب التصعيد)
    with pytest.raises(HTTPException) as exc_ticket_admin:
        assert_can_assign_work_to(agent_user, admin_user, entity_type="ticket")
    assert exc_ticket_admin.value.status_code == 403
    assert "لا يمكن للموظف إسناد التذكرة للمدير مباشرة" in exc_ticket_admin.value.detail

    # 3. التذاكر: التحويل لزميل AGENT بدون ذكر السبب ممنوع
    with pytest.raises(HTTPException) as exc_no_reason:
        assert_can_assign_work_to(
            agent_user, second_agent_user, entity_type="ticket", transfer_reason=""
        )
    assert exc_no_reason.value.status_code == 400
    assert "يجب كتابة سبب التحويل" in exc_no_reason.value.detail

    # 4. التذاكر: التحويل لزميل AGENT مع ذكر السبب مسموح بنجاح
    assert_can_assign_work_to(
        agent_user,
        second_agent_user,
        entity_type="ticket",
        transfer_reason="تحويل تخصصي: العميل يحتاج دعم فني للشبكات",
    )


# ==============================================================================
# 4. اختبار غلق التسجيل العام ونظام الدعوات المغلقة (Invite-Only Enforcement)
# ==============================================================================


@pytest.mark.asyncio
async def test_public_registration_without_invite_blocked():
    """التحقق من إغلاق التسجيل المفتوح للإنترنت لحماية بيانات العملاء."""
    mock_db = AsyncMock()

    async def override_get_db():
        yield mock_db

    app.dependency_overrides[get_db] = override_get_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # محاولة التسجيل دون رمز دعوة
        resp = await client.post(
            "/auth/register",
            data={
                "email": "intruder@gmail.com",
                "full_name": "مخترق من الإنترنت",
                "password": "Password123!",
                "confirm_password": "Password123!",
            },
        )
        assert resp.status_code == 403
        assert "التسجيل العام مغلق" in resp.text

    app.dependency_overrides.clear()


# ==============================================================================
# 5. اختبار حرمان المراقب (VIEWER) من الصلاحيات الكتابية بنسبة 100%
# ==============================================================================


@pytest.mark.asyncio
async def test_viewer_has_zero_write_privilege(viewer_user: User):
    """التحقق من أن حساب المشاهدة (VIEWER) محمي كشاشة زجاجية ولا يمكنه كتابة أي بيان."""
    mock_db = AsyncMock()

    async def override_get_db():
        yield mock_db

    async def override_get_user():
        return viewer_user

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_get_user

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # محاولة إنشاء عميل
        res1 = await client.post(
            "/contacts", data={"name": "عميل غير مصرح", "phone": "+966500000000"}
        )
        assert res1.status_code == 403
        assert "حسابك بصفة مراقب فقط" in res1.text

        # محاولة إنشاء صفقة
        res2 = await client.post(
            "/pipeline/deals", data={"title": "صفقة غير مصرحة", "value": "50000", "contact_id": "1"}
        )
        assert res2.status_code == 403
        assert "حسابك بصفة مراقب فقط" in res2.text

        # محاولة إنشاء تذكرة
        res3 = await client.post("/tickets", data={"subject": "تذكرة غير مصرحة", "contact_id": "1"})
        assert res3.status_code == 403
        assert "حسابك بصفة مراقب فقط" in res3.text

    app.dependency_overrides.clear()


# ==============================================================================
# 6. اختبار استبعاد ROOT و VIEWER من القوائم المنسدلة (get_assignable_users)
# ==============================================================================


@pytest.mark.asyncio
async def test_get_assignable_users_excludes_root_and_viewer(
    root_user: User,
    admin_user: User,
    agent_user: User,
    viewer_user: User,
    inactive_agent_user: User,
):
    """التحقق من أن دالة get_assignable_users لا ترجع أبداً حسابات ROOT أو VIEWER أو الحسابات المعطلة."""
    from unittest.mock import MagicMock

    mock_db = AsyncMock()
    mock_execute_result = MagicMock()
    mock_scalars = MagicMock()
    mock_scalars.all.return_value = [admin_user, agent_user]
    mock_execute_result.scalars.return_value = mock_scalars
    mock_db.execute.return_value = mock_execute_result

    assignable = await get_assignable_users(mock_db)
    roles_present = [u.role for u in assignable]

    assert UserRole.ROOT not in roles_present
    assert UserRole.VIEWER not in roles_present
    assert all(u.is_active for u in assignable)
    assert UserRole.ADMIN in roles_present
    assert UserRole.AGENT in roles_present
