"""Contract tests for authentication, RBAC hierarchy, and team offboarding."""

import pathlib
import re
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token, decode_access_token, hash_password
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.auth.service import auth_service
from nexuscrm.modules.contacts.models import Contact
from nexuscrm.modules.pipeline.models import Deal, DealStage
from nexuscrm.modules.team.service import atomic_suspend_and_handover_user, team_service
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus


@pytest.fixture
async def root_user(db_session: AsyncSession) -> User:
    user = User(
        email="root_b01_test@nexuscrm.com",
        hashed_password=hash_password("RootSecret123!"),
        full_name="المالك الأساسي",
        role=UserRole.ROOT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def admin_user(db_session: AsyncSession) -> User:
    user = User(
        email="admin_b01_test@nexuscrm.com",
        hashed_password=hash_password("AdminSecret123!"),
        full_name="مدير النظام الأول",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def second_admin(db_session: AsyncSession) -> User:
    user = User(
        email="admin2_b01_test@nexuscrm.com",
        hashed_password=hash_password("AdminSecret123!"),
        full_name="مدير النظام الثاني",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def target_agent(db_session: AsyncSession) -> User:
    user = User(
        email="target_agent_b01@nexuscrm.com",
        hashed_password=hash_password("AgentSecret123!"),
        full_name="المندوب المستقيل",
        role=UserRole.AGENT,
        is_active=True,
        monthly_quota=Decimal("50000.00"),
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def backup_agent(db_session: AsyncSession) -> User:
    user = User(
        email="backup_agent_b01@nexuscrm.com",
        hashed_password=hash_password("AgentSecret123!"),
        full_name="المندوب البديل",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


# ==============================================================================
# Tier 1 & Tier 4 — UI/UX, HTMX Contracts, Strict Undefined, Double-Submit Protection
# ==============================================================================


def test_tier1_tier4_submit_buttons_have_hx_disabled_elt():
    """التحقق من أن كافة أزرار الإرسال في قوالب Auth و Team تتضمن hx-disabled-elt لمنع النقر المزدوج."""
    template_files = [
        pathlib.Path("src/nexuscrm/templates/auth/partials/login_form.html"),
        pathlib.Path("src/nexuscrm/templates/auth/partials/login_2fa.html"),
        pathlib.Path("src/nexuscrm/templates/team/partials/create_member_modal.html"),
        pathlib.Path("src/nexuscrm/templates/team/partials/edit_member_modal.html"),
    ]
    missing = []
    for f in template_files:
        content = f.read_text(encoding="utf-8")
        # search for submit button without hx-disabled-elt
        for match in re.finditer(r'<button[^>]*type=["\']submit["\'][^>]*>', content):
            btn_tag = match.group(0)
            if "hx-disabled-elt" not in btn_tag:
                missing.append(f"{f.name}: {btn_tag}")

    assert not missing, "Submit buttons missing hx-disabled-elt='this':\n" + "\n".join(missing)


def test_tier1_zero_raw_unicode_emojis_in_auth_and_team():
    """التحقق من انعدام الإيموجي النصية العشوائية في واجهات Auth و Team (Pure SVG Only)."""
    emoji_pattern = re.compile(r"[\U00010000-\U0010ffff]|[\u2600-\u26ff]|[\u2700-\u27bf]")
    paths = list(pathlib.Path("src/nexuscrm/templates/auth").rglob("*.html")) + list(
        pathlib.Path("src/nexuscrm/templates/team").rglob("*.html")
    )
    emojis_found = []
    for p in paths:
        text = p.read_text(encoding="utf-8")
        for line_no, line in enumerate(text.splitlines(), start=1):
            if emoji_pattern.search(line):
                emojis_found.append(f"{p.name}:{line_no} -> {line.strip()}")

    assert not emojis_found, "Found raw emojis in templates:\n" + "\n".join(emojis_found)


# ==============================================================================
# Tier 2 — ORM & DB Integrity
# ==============================================================================


@pytest.mark.asyncio
async def test_tier2_orm_types_and_soft_delete_isolation(
    db_session: AsyncSession,
    target_agent: User,
):
    """فحص سلامة الأنواع المالية Numeric(12,2) وعزل السجلات المحذوفة ناعماً في استعلامات العهدة."""
    # 1. Decimal type check for quota
    assert isinstance(target_agent.monthly_quota, Decimal)

    # عميل نشط للاختبار
    contact = Contact(
        name="عميل اختبار العهدة",
        owner_id=target_agent.id,
    )
    # عميل محذوف ناعماً
    deleted_contact = Contact(
        name="عميل محذوف ناعماً",
        owner_id=target_agent.id,
        is_deleted=True,
    )
    db_session.add_all([contact, deleted_contact])
    await db_session.flush()

    # صفقة محذوفة ناعماً
    deleted_deal = Deal(
        title="صفقة محذوفة ناعماً",
        value=Decimal("10000.00"),
        stage=DealStage.LEAD,
        contact_id=contact.id,
        assigned_to_user_id=target_agent.id,
        is_deleted=True,
    )
    db_session.add(deleted_deal)
    await db_session.flush()

    # إعادة تهيئة كاش الجلسة لضمان إعادة قراءة العلاقات النظيفة
    db_session.expire_all()

    # 3. List team members should ignore soft-deleted items in counts
    members = await team_service.list_team_members(db_session, search="المندوب المستقيل")
    assert len(members) == 1
    m = members[0]
    assert m["deals_count"] == 0
    assert m["contacts_count"] == 1  # only active contact counted


# ==============================================================================
# Tier 3 — Rule 26: Mass Transfer & Closed Deals/Tickets Ownership Preservation
# ==============================================================================


@pytest.mark.asyncio
async def test_tier3_rule26_closed_ownership_preserved_on_offboarding(
    db_session: AsyncSession,
    admin_user: User,
    target_agent: User,
    backup_agent: User,
):
    """
    القاعدة 26:
    1. عند وجود صفقات نشطة وتذاكر مفتوحة وعملاء، يُحظر الإيقاف دون تحديد موظف بديل (409 Conflict).
    2. عند نقل العهدة، يتم نقل الصفقات النشطة والتذاكر المفتوحة وجهات الاتصال للموظف البديل.
    3. الصفقات المغلقة (WON / LOST) والتذاكر المغلقة (RESOLVED / CLOSED) تظل باسم الموظف الموقوف لحماية تقارير YTD.
    """
    # عميل مملوك
    contact = Contact(
        name="شركة الأفق للتقنية",
        owner_id=target_agent.id,
    )
    db_session.add(contact)
    await db_session.flush()

    # صفقات: 1 نشطة، 1 فائزة مغلقة
    active_deal = Deal(
        title="صفقة تطوير البنية التحتية",
        value=Decimal("25000.00"),
        stage=DealStage.PROPOSAL,
        contact_id=contact.id,
        assigned_to_user_id=target_agent.id,
    )
    closed_won_deal = Deal(
        title="صفقة توريد خوادم سنوية مغلقة",
        value=Decimal("80000.00"),
        stage=DealStage.WON,
        contact_id=contact.id,
        assigned_to_user_id=target_agent.id,
    )
    # تذاكر: 1 مفتوحة، 1 محلولة
    open_ticket = Ticket(
        subject="مشكلة بطء في لوحة الكانبان",
        priority=TicketPriority.HIGH,
        status=TicketStatus.IN_PROGRESS,
        contact_id=contact.id,
        assigned_to_user_id=target_agent.id,
    )
    resolved_ticket = Ticket(
        subject="طلب استعادة كلمة مرور",
        priority=TicketPriority.LOW,
        status=TicketStatus.RESOLVED,
        contact_id=contact.id,
        assigned_to_user_id=target_agent.id,
    )

    db_session.add_all([active_deal, closed_won_deal, open_ticket, resolved_ticket])
    await db_session.flush()

    # 1. محاولة التعطيل بدون بديل تفشل مع 409 Conflict
    with pytest.raises(Exception) as exc_info:
        await atomic_suspend_and_handover_user(
            session=db_session,
            actor=admin_user,
            target_user_id=target_agent.id,
            reassign_to_user_id=None,
        )
    assert "409" in str(exc_info.value) or exc_info.value.status_code == 409

    # 2. التعطيل مع تحديد الموظف البديل
    handover = await atomic_suspend_and_handover_user(
        session=db_session,
        actor=admin_user,
        target_user_id=target_agent.id,
        reassign_to_user_id=backup_agent.id,
    )
    assert handover["transferred_deals"] == 1
    assert handover["transferred_tickets"] == 1
    assert handover["transferred_contacts"] == 1

    # تحديث السجلات من الجلسة
    await db_session.refresh(active_deal)
    await db_session.refresh(closed_won_deal)
    await db_session.refresh(open_ticket)
    await db_session.refresh(resolved_ticket)
    await db_session.refresh(contact)
    await db_session.refresh(target_agent)

    # التحقق الحاسم من القاعدة 26:
    # أ. الكيانات النشطة انتقلت للبديل:
    assert active_deal.assigned_to_user_id == backup_agent.id
    assert open_ticket.assigned_to_user_id == backup_agent.id
    assert contact.owner_id == backup_agent.id

    # ب. الكيانات المغلقة بقيت باسم الموظف الموقوف حفاظاً على السجل التاريخي:
    assert closed_won_deal.assigned_to_user_id == target_agent.id
    assert resolved_ticket.assigned_to_user_id == target_agent.id

    # ج. الموظف أصبح غير نشط وزاد إصدار التوكن:
    assert target_agent.is_active is False
    assert target_agent.token_version >= 2


# ==============================================================================
# Tier 3 — Rule 27 & token_version: Immediate Token Revocation
# ==============================================================================


@pytest.mark.asyncio
async def test_tier3_rule27_token_version_embedded_and_invalidates_session(
    client: AsyncClient,
    db_session: AsyncSession,
    target_agent: User,
):
    """
    القاعدة 27:
    التأكد من أن issue_tokens يحقن ver (token_version) داخل الـ Access Token،
    وعند رفع token_version للمستخدم، يتم رفض التوكن القديم فوراً وحظر الوصول (303 Redirect to login).
    """
    # 1. إصدار توكنات طبيعية عبر issue_tokens
    access_token, refresh_token = await auth_service.issue_tokens(target_agent)

    # التحقق من أن التوكن يحمل Claim "ver"
    payload = decode_access_token(access_token)
    assert payload is not None
    assert "ver" in payload, "Token payload must contain 'ver' claim for immediate invalidation"
    assert payload["ver"] == target_agent.token_version

    # 2. التحقق من أن التوكن صالح ويعمل قبل التعطيل
    client.cookies.set(settings.COOKIE_NAME, access_token)
    profile_resp = await client.get("/profile")
    assert profile_resp.status_code == 200

    # 3. رفع token_version للمستخدم
    target_agent.token_version = target_agent.token_version + 1
    await db_session.flush()

    # 4. محاولة الوصول بنفس التوكن القديم يجب أن تفشل فوراً (إعادة توجيه 303 للـ login)
    stale_resp = await client.get("/profile", follow_redirects=False)
    assert stale_resp.status_code == 303
    assert "/auth/login" in stale_resp.headers.get("location", "")


# ==============================================================================
# Tier 3 — RBAC Hierarchy & Separation of Powers
# ==============================================================================


@pytest.mark.asyncio
async def test_tier3_rbac_hierarchy_and_forbidden_actions(
    client: AsyncClient,
    db_session: AsyncSession,
    root_user: User,
    admin_user: User,
    second_admin: User,
    target_agent: User,
):
    """
    فحص التراتبية الهرمية الصارمة:
    1. الموظف (Agent) لا يدخل /team (403).
    2. المدير (Admin) لا يستطيع تعطيل مدير آخر (Admin) (403).
    3. المدير (Admin) لا يستطيع تعطيل حساب الجذر (Root) (403).
    4. حساب الجذر (Root) يستطيع تعطيل المدير ونقل العهدة بنجاح (200).
    """
    # 1. Agent accessing /team -> 403
    agent_token = create_access_token(
        subject=target_agent.id, token_version=target_agent.token_version
    )
    client.cookies.set(settings.COOKIE_NAME, agent_token)
    resp = await client.get("/team")
    assert resp.status_code == 403

    # 2. Admin attempting to deactivate another Admin -> 403
    admin_token = create_access_token(subject=admin_user.id, token_version=admin_user.token_version)
    client.cookies.set(settings.COOKIE_NAME, admin_token)
    deactivate_admin = await client.post(
        f"/team/{second_admin.id}/toggle-status",
        headers={"HX-Request": "true"},
    )
    assert deactivate_admin.status_code == 403

    # 3. Admin attempting to deactivate Root -> 403
    deactivate_root = await client.post(
        f"/team/{root_user.id}/toggle-status",
        headers={"HX-Request": "true"},
    )
    assert deactivate_root.status_code == 403

    # 4. Root deactivating Admin -> 200 OK
    root_token = create_access_token(subject=root_user.id, token_version=root_user.token_version)
    client.cookies.set(settings.COOKIE_NAME, root_token)
    root_action = await client.post(
        f"/team/{second_admin.id}/toggle-status",
        headers={"HX-Request": "true"},
    )
    assert root_action.status_code == 200
