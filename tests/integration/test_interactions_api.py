import random

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.interactions.models import InteractionChannel
from nexuscrm.modules.interactions.repository import interaction_repo


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """تجهيز عميل مصادق يحمل كوكيز الجلسة لمستخدم الاختبار."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
async def sample_contact(db_session: AsyncSession) -> Contact:
    """إنشاء عميل اختباري في قاعدة البيانات."""
    rnd = random.randint(100000, 999999)
    contact = Contact(
        name=f"عميل تجريبي للتفاعلات {rnd}",
        phone=f"+966500{rnd}",
        email=f"interaction_user_{rnd}@example.com",
        stage=ContactStage.LEAD,
        source=ContactSource.WHATSAPP,
        priority="medium",
    )
    db_session.add(contact)
    await db_session.commit()
    await db_session.refresh(contact)
    return contact


async def test_get_interaction_timeline_empty(
    auth_client: AsyncClient,
    sample_contact: Contact,
):
    """التحقق من جلب الخط الزمني لعميل جديد بدون تفاعلات سابقة."""
    response = await auth_client.get(
        f"/contacts/{sample_contact.id}/interactions/timeline",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "text/html" in response.headers.get("content-type", "")
    assert "interaction-timeline-container" in response.text
    assert "timeline-items-list" in response.text
    assert "إضافة العميل إلى النظام" in response.text


async def test_log_interaction_htmx_success(
    auth_client: AsyncClient,
    sample_contact: Contact,
    db_session: AsyncSession,
):
    """التحقق من تسجيل نشاط جديد عبر HTMX وتحديث موعد آخر تواصل."""
    response = await auth_client.post(
        f"/contacts/{sample_contact.id}/interactions",
        data={
            "channel": "phone",
            "summary": "مكالمة هاتفية أولى",
            "raw_text": "تم الاتفاق على إرسال عرض السعر للعميل غداً",
        },
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 201
    assert "interaction-item-" in response.text
    assert "مكالمة هاتفية أولى" in response.text
    assert "تم الاتفاق على إرسال عرض السعر" in response.text
    assert "HX-Trigger" in response.headers
    assert "interactionLogged" in response.headers["HX-Trigger"]

    # التحقق من تحديث last_contacted_at للعميل
    await db_session.refresh(sample_contact)
    assert sample_contact.last_contacted_at is not None


async def test_log_interaction_validation_error(
    auth_client: AsyncClient,
    sample_contact: Contact,
):
    """التحقق من رفض إضافة تفاعل بدون تفاصيل (نص فارغ)."""
    response = await auth_client.post(
        f"/contacts/{sample_contact.id}/interactions",
        data={
            "channel": "notes",
            "summary": "عنوان فقط",
            "raw_text": "   ",
        },
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 400
    assert "يرجى كتابة تفاصيل" in response.text


async def test_log_interaction_json_api(
    auth_client: AsyncClient,
    sample_contact: Contact,
):
    """التحقق من تسجيل تفاعل واسترجاع رد JSON للـ API العادي."""
    response = await auth_client.post(
        f"/contacts/{sample_contact.id}/interactions",
        data={
            "channel": "whatsapp",
            "summary": "رسالة واتساب",
            "raw_text": "أرسلنا رابط النظام للعميل",
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["contact_id"] == sample_contact.id
    assert data["channel"] == "whatsapp"
    assert data["summary"] == "رسالة واتساب"
    assert data["raw_text"] == "أرسلنا رابط النظام للعميل"


async def test_delete_interaction_htmx(
    auth_client: AsyncClient,
    sample_contact: Contact,
    test_user: User,
    db_session: AsyncSession,
):
    """التحقق من الحذف الناعم للتفاعل واستجابة HTMX المناسبة."""
    interaction = await interaction_repo.create_interaction(
        db=db_session,
        contact_id=sample_contact.id,
        user_id=test_user.id,
        channel=InteractionChannel.MEETING,
        summary="اجتماع ملغي",
        raw_text="اجتماع تم بالخطأ ويجب حذفه",
    )

    response = await auth_client.delete(
        f"/contacts/{sample_contact.id}/interactions/{interaction.id}",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "interactionDeleted" in response.headers.get("HX-Trigger", "")

    # التأكد من الحذف الناعم في قاعدة البيانات
    not_found = await interaction_repo.get_by_id(db_session, interaction.id)
    assert not_found is None

    deleted_item = await interaction_repo.get_by_id(
        db_session, interaction.id, include_deleted=True
    )
    assert deleted_item is not None
    assert deleted_item.is_deleted is True


async def test_contact_detail_page_includes_timeline(
    auth_client: AsyncClient,
    sample_contact: Contact,
):
    """التحقق من احتواء صفحة العميل المستقلة GET /contacts/{id} على حاوية الخط الزمني ونموذج الإدخال."""
    response = await auth_client.get(f"/contacts/{sample_contact.id}")
    assert response.status_code == 200
    assert "interaction-timeline-container" in response.text
    assert "interaction-log-form" in response.text
    assert "timeline-items-list" in response.text
