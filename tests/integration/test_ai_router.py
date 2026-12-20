"""اختبارات التكامل لموجهات الذكاء الاصطناعي (AI Router Integration Tests)."""

from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.contacts.models import Contact
from nexuscrm.modules.interactions.models import Interaction
from nexuscrm.modules.pipeline.models import Deal


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """تجهيز عميل مصادق يحمل HttpOnly Cookie لمستخدم مسجل."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.mark.asyncio
async def test_get_ai_extract_modal(auth_client: AsyncClient):
    """التحقق من إرجاع نافذة الاستخراج الذكي للمستخدم."""
    response = await auth_client.get("/ai/extract/modal")
    assert response.status_code == 200
    assert "استخراج ذكي بالذكاء الاصطناعي" in response.text
    assert 'name="text_content"' in response.text
    assert 'name="audio_file"' in response.text


@pytest.mark.asyncio
async def test_ai_extract_empty_fails(auth_client: AsyncClient):
    """التحقق من رفض إرسال طلب استخراج بدون نص أو صوت."""
    response = await auth_client.post(
        "/ai/extract",
        data={"text_content": ""},
    )
    assert response.status_code == 400
    assert "يرجى كتابة نص المحادثة" in response.text


@pytest.mark.asyncio
async def test_ai_extract_success_returns_human_review_modal(auth_client: AsyncClient):
    """التحقق من نجاح الاستخراج وإرجاع نافذة المراجعة البشرية."""
    text = "تواصل الأستاذ طارق العتيبي هاتف 0509988776 يريد نظام لإدارة المبيعات بقيمة 20000 ريال وهو مهتم ومتحمس"
    response = await auth_client.post(
        "/ai/extract",
        data={"text_content": text},
    )
    assert response.status_code == 200
    assert "مراجعة واعتماد البيانات المستخرجة" in response.text
    assert "طارق العتيبي" in response.text
    assert "0509988776" in response.text
    assert "20000" in response.text


@pytest.mark.asyncio
async def test_ai_review_commit_saves_records(auth_client: AsyncClient, db_session: AsyncSession):
    """التحقق من حفظ بيانات العميل والصفقة والتفاعل المعتمدة في قاعدة البيانات."""
    payload = {
        "contact_name": "عبدالله الرويلي",
        "contact_phone": "0551122334",
        "contact_email": "abdullah.r@example.com",
        "company_name": "مجموعة الرويلي للتجارة",
        "job_title": "الرئيس التنفيذي",
        "deal_title": "توريد منظومة NexusCRM السحابية",
        "deal_value": "75000.00",
        "deal_currency": "SAR",
        "stage": "qualified",
        "customer_sentiment": "positive",
        "interaction_summary": "مكالمة تمهيدية ممتازة تم الاتفاق فيها على إرسال العقد.",
        "raw_text": "نص المكالمة المباشر تم الاتفاق على التعاقد.",
        "channel": "whatsapp",
    }

    response = await auth_client.post(
        "/ai/review/commit",
        data=payload,
    )
    assert response.status_code == 204
    assert "HX-Trigger" in response.headers
    assert "closeAiModal" in response.headers["HX-Trigger"]

    # التحقق من وجود العميل في قاعدة البيانات
    contact_stmt = select(Contact).where(Contact.email == "abdullah.r@example.com")
    contact = (await db_session.execute(contact_stmt)).scalar_one_or_none()
    assert contact is not None
    assert contact.name == "عبدالله الرويلي"
    assert contact.company == "مجموعة الرويلي للتجارة"

    # التحقق من مؤشر صحة العميل (Health Score)
    assert contact.health_score > 50

    # التحقق من وجود الصفقة
    deal_stmt = select(Deal).where(Deal.contact_id == contact.id)
    deal = (await db_session.execute(deal_stmt)).scalar_one_or_none()
    assert deal is not None
    assert deal.value == Decimal("75000.00")
    assert deal.currency == "SAR"

    # التحقق من وجود التفاعل
    inter_stmt = select(Interaction).where(
        Interaction.contact_id == contact.id,
        Interaction.normalized_msa_summary == payload["interaction_summary"],
    )
    interaction = (await db_session.execute(inter_stmt)).scalar_one_or_none()
    assert interaction is not None
    assert interaction.ai_sentiment == "positive"
    assert interaction.normalized_msa_summary == payload["interaction_summary"]
