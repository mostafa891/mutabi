import json
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token, hash_password
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.modules.pipeline.models import Deal


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
def agent_client(client: AsyncClient, test_user: User) -> AsyncClient:
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
async def admin_user(db_session: AsyncSession) -> User:
    user = User(
        email=f"admin_{uuid.uuid4().hex[:8]}@nexuscrm.com",
        hashed_password=hash_password("AdminPass123!"),
        full_name="مدير النظام",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def root_user(db_session: AsyncSession) -> User:
    user = User(
        email=f"root_{uuid.uuid4().hex[:8]}@nexuscrm.com",
        hashed_password=hash_password("RootPass123!"),
        full_name="المستخدم الجذر",
        role=UserRole.ROOT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def sample_contact(db_session: AsyncSession) -> Contact:
    contact = Contact(
        name="شركة التقنية المتقدمة",
        phone="+966500000099",
        email=f"tech_{uuid.uuid4().hex[:6]}@example.com",
    )
    db_session.add(contact)
    await db_session.commit()
    await db_session.refresh(contact)
    return contact


@pytest.mark.asyncio
async def test_lost_deal_requires_loss_reason_mandatory_edge_case_12(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """
    اختبار الحالة الشاذة رقم 12:
    يُمنع انتقال أي صفقة إلى LOST بدون تقديم سبب خسارة إجباري، ويرد السيرفر بـ 422.
    """
    deal = Deal(
        title="صفقة توريد معدات برمجية",
        value=50000,
        currency="SAR",
        stage=ContactStage.NEGOTIATION,
        probability=70,
        contact_id=sample_contact.id,
    )
    db_session.add(deal)
    await db_session.commit()
    await db_session.refresh(deal)

    # محاولة النقل إلى LOST بدون سبب خسارة (عبر move)
    resp = await auth_client.patch(
        f"/pipeline/deals/{deal.id}/move",
        data={
            "to_stage": "lost",
            "from_stage": "negotiation",
        },
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 422
    trigger_data = json.loads(resp.headers.get("HX-Trigger", "{}"))
    assert "سبب الخسارة إجباري" in trigger_data.get("showToast", {}).get("message", "")

    # محاولة النقل عبر /stage بدون سبب خسارة
    resp_stage = await auth_client.patch(
        f"/pipeline/deals/{deal.id}/stage",
        data={
            "stage": "lost",
        },
        headers={"HX-Request": "true"},
    )
    assert resp_stage.status_code == 422
    assert "سبب الخسارة إجباري" in resp_stage.text

    # النقل مع توفير سبب خسارة نظامي
    resp_valid = await auth_client.patch(
        f"/pipeline/deals/{deal.id}/move",
        data={
            "to_stage": "lost",
            "from_stage": "negotiation",
            "lost_reason": "السعر مرتفع مقارنة بالمنافس",
        },
        headers={"HX-Request": "true"},
    )
    assert resp_valid.status_code == 200
    await db_session.refresh(deal)
    assert deal.stage == ContactStage.LOST
    assert deal.lost_reason == "السعر مرتفع مقارنة بالمنافس"


@pytest.mark.asyncio
async def test_from_stage_untrusted_and_oob_badges_returned(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """
    اختبار عدم الوثوق بـ from_stage القادم من المتصفح،
    والتحقق من عودة شارات الترويسة العليا pipeline-header-badges في رد الـ OOB.
    """
    deal = Deal(
        title="صفقة ترخيص سحابي",
        value=30000,
        currency="SAR",
        stage=ContactStage.QUALIFIED,
        probability=50,
        contact_id=sample_contact.id,
    )
    db_session.add(deal)
    await db_session.commit()
    await db_session.refresh(deal)

    # نرسل from_stage مزيفاً (مثلاً 'lead' بينما الحقيقي 'qualified')
    resp = await auth_client.patch(
        f"/pipeline/deals/{deal.id}/move",
        data={
            "from_stage": "lead",  # كاذب من المتصفح القديم
            "to_stage": "proposal",
        },
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 200
    content = resp.text

    # يجب أن يتم تحديث رأس عمود qualified (المرحلة الفعلية القديمة) وليس lead
    assert 'id="stage-header-qualified"' in content
    assert 'id="stage-header-proposal"' in content

    # شارات الترويسة العليا يجب أن تكون مدمجة بـ hx-swap-oob
    assert 'id="pipeline-header-badges"' in content
    assert 'id="pipeline-total-deals"' in content
    assert 'id="pipeline-total-value"' in content


@pytest.mark.asyncio
async def test_agent_auto_claims_unassigned_deal_on_move(
    agent_client: AsyncClient,
    test_user: User,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """
    اختبار قاعدة التملك التلقائي (Auto-Claim):
    إذا قام مندوب AGENT بتحريك صفقة غير مسندة (assigned_to_user_id is None)،
    يقوم السيرفر تلقائياً بإسناد ملكيتها له وتسجيل ذلك في سجلات التدقيق الجنائي.
    """
    deal = Deal(
        title="صفقة واردة من موقع الويب غير مسندة",
        value=15000,
        currency="SAR",
        stage=ContactStage.LEAD,
        assigned_to_user_id=None,
        contact_id=sample_contact.id,
    )
    db_session.add(deal)
    await db_session.commit()
    await db_session.refresh(deal)

    # المندوب يحرك الصفقة إلى مرحلة مؤهل
    resp = await agent_client.patch(
        f"/pipeline/deals/{deal.id}/move",
        data={
            "to_stage": "qualified",
        },
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 200

    await db_session.refresh(deal)
    # التحقق من أن المندوب تملك الصفقة تلقائياً
    assert deal.assigned_to_user_id == test_user.id


@pytest.mark.asyncio
async def test_hard_purge_strictly_restricted_to_root(
    client: AsyncClient,
    admin_user: User,
    root_user: User,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """
    اختبار حصر الحذف النهائي Hard Purge بـ ROOT فقط:
    المشرف ADMIN يُرفض بـ 403 Forbidden، بينما ROOT يستطيع الحذف النهائي بنجاح.
    """
    deal = Deal(
        title="صفقة مهملة للحذف النهائي",
        value=5000,
        currency="SAR",
        stage=ContactStage.LOST,
        lost_reason="ملغاة",
        contact_id=sample_contact.id,
        is_deleted=True,  # محذوفة ناعماً في سلة المهملات
    )
    db_session.add(deal)
    await db_session.commit()
    await db_session.refresh(deal)

    # 1. محاولة المشرف ADMIN الحذف النهائي (يجب أن تفشل برمز 403)
    admin_token = create_access_token(subject=admin_user.id)
    client.cookies.set(settings.COOKIE_NAME, admin_token)
    admin_resp = await client.delete(f"/pipeline/deals/{deal.id}/purge")
    assert admin_resp.status_code == 403

    # 2. محاولة المستخدم الجذر ROOT (يجب أن تنجح برمز 200)
    root_token = create_access_token(subject=root_user.id)
    client.cookies.set(settings.COOKIE_NAME, root_token)
    root_resp = await client.delete(f"/pipeline/deals/{deal.id}/purge")
    assert root_resp.status_code == 200
    assert "dealPurged" in root_resp.headers.get("HX-Trigger", "")
