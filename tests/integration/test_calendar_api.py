"""
tests/integration/test_calendar_api.py
اختبارات التحصين الأمني والتكاملي لمسار تقويم iCalendar (RFC 5545 Feed Router).
تتحقق بصرامة من:
1. توكن صالح يعيد كود 200 وصيغة RFC 5545 صحيحة مع ترويسة Cache-Control: no-store.
2. توكن مزور أو عشوائي تالف يعيد 401 Unauthorized فوراً.
3. إبطال الرابط فوراً عند تعطيل حساب الموظف (is_active = False).
4. إبطال الرابط فوراً عند تدوير إصدار التوكن (token_version) بعد سحب الجلسات وإخلاء الطرف.
5. تطهير مدخلات ومسميات الصفقات والتذاكر من محارف \r\n لمنع ثغرات iCalendar CRLF Injection.
6. نقطة النهاية الموثقة /calendar/feed-info تعيد الروابط الرسمية للموظف المصادق.
"""

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.calendar.service import generate_calendar_token
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import (
    Ticket,
    TicketPriority,
    TicketStatus,
)


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
async def sample_contact(db_session: AsyncSession) -> Contact:
    contact = Contact(
        name="عميل متابعات التقويم",
        phone="+966500334455",
        email="cal_contact@example.com",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
    )
    db_session.add(contact)
    await db_session.commit()
    await db_session.refresh(contact)
    return contact


# ==============================================================================
# 1. Valid Token & RFC 5545 Format & Cache-Control
# ==============================================================================


@pytest.mark.asyncio
async def test_calendar_valid_token_returns_rfc5545_and_cache_control(
    client: AsyncClient,
    db_session: AsyncSession,
    test_user: User,
    sample_contact: Contact,
):
    # إضافة صفقة وتذكرة بمواعيد محددة
    future_time = datetime.now(UTC) + timedelta(days=2)
    deal = Deal(
        title="جلسة عرض النظام السحابي",
        value=85000.0,
        currency="SAR",
        stage=ContactStage.PROPOSAL,
        contact_id=sample_contact.id,
        assigned_to_user_id=test_user.id,
        next_action_at=future_time.replace(tzinfo=None),
    )
    ticket = Ticket(
        subject="طلب استفسار عن مواصفات الخادم",
        description="تفاصيل التذكرة",
        status=TicketStatus.OPEN,
        priority=TicketPriority.HIGH,
        contact_id=sample_contact.id,
        assigned_to_user_id=test_user.id,
        sla_deadline=future_time,
    )
    db_session.add_all([deal, ticket])
    await db_session.commit()

    token = generate_calendar_token(
        test_user.id, test_user.email, token_version=getattr(test_user, "token_version", 1) or 1
    )

    response = await client.get(f"/calendar/feed/{token}.ics")
    assert response.status_code == 200
    assert "text/calendar" in response.headers["content-type"]
    assert "no-store" in response.headers.get("cache-control", "")

    body = response.text
    for raw_line in body.split("\r\n"):
        assert len(raw_line.encode("utf-8")) <= 75, f"Line exceeds 75 octets: {raw_line!r}"
    unfolded = body.replace("\r\n ", "")
    assert "BEGIN:VCALENDAR" in unfolded
    assert "VERSION:2.0" in unfolded
    assert "BEGIN:VEVENT" in unfolded
    assert "جلسة عرض النظام السحابي" in unfolded
    assert "طلب استفسار عن مواصفات الخادم" in unfolded
    assert "END:VCALENDAR" in unfolded


# ==============================================================================
# 2. Forged / Tampered Token Rejected with 401
# ==============================================================================


@pytest.mark.asyncio
async def test_calendar_tampered_token_rejected(
    client: AsyncClient,
    test_user: User,
):
    token = generate_calendar_token(test_user.id, test_user.email)
    tampered_token = token[:-4] + "dead"

    response = await client.get(f"/calendar/feed/{tampered_token}.ics")
    assert response.status_code == 401

    # توكن عشوائي غير مطابق للمواصفات
    res_random = await client.get("/calendar/feed/invalid_random_string_123.ics")
    assert res_random.status_code == 401


# ==============================================================================
# 3. Deactivated User Token Revoked Immediately
# ==============================================================================


@pytest.mark.asyncio
async def test_calendar_deactivated_user_token_revoked(
    client: AsyncClient,
    db_session: AsyncSession,
    test_user: User,
):
    token = generate_calendar_token(test_user.id, test_user.email)

    # تعطيل حساب الموظف
    test_user.is_active = False
    await db_session.commit()

    response = await client.get(f"/calendar/feed/{token}.ics")
    assert response.status_code == 401


# ==============================================================================
# 4. Token Rotation (token_version) Invalidation
# ==============================================================================


@pytest.mark.asyncio
async def test_calendar_rotated_token_version_invalidates_old_token(
    client: AsyncClient,
    db_session: AsyncSession,
    test_user: User,
):
    # إصدار توكن بالنسخة الأولى
    old_token = generate_calendar_token(test_user.id, test_user.email, token_version=1)

    # تدوير إصدار التوكن بعد سحب الجلسات (offboarding / session revoke)
    test_user.token_version = 2
    await db_session.commit()

    # التوكن القديم يجب أن يُرفض فوراً
    response_old = await client.get(f"/calendar/feed/{old_token}.ics")
    assert response_old.status_code == 401

    # التوكن الجديد بالنسخة 2 يجب أن يُقبل
    new_token = generate_calendar_token(test_user.id, test_user.email, token_version=2)
    response_new = await client.get(f"/calendar/feed/{new_token}.ics")
    assert response_new.status_code == 200


# ==============================================================================
# 5. CRLF / iCalendar Injection Prevention
# ==============================================================================


@pytest.mark.asyncio
async def test_calendar_crlf_injection_sanitization(
    client: AsyncClient,
    db_session: AsyncSession,
    test_user: User,
    sample_contact: Contact,
):
    # محاولة حقن خواص iCalendar خبيثة عبر اسم الصفقة
    malicious_title = (
        "صفقة عادية\r\nATTENDEE;CN=Attacker:mailto:hacker@evil.com\r\nSUMMARY:الصفقة المقرصنة"
    )
    deal = Deal(
        title=malicious_title,
        value=50000.0,
        currency="SAR",
        stage=ContactStage.PROPOSAL,
        contact_id=sample_contact.id,
        assigned_to_user_id=test_user.id,
        next_action_at=(datetime.now(UTC) + timedelta(days=1)).replace(tzinfo=None),
    )
    db_session.add(deal)
    await db_session.commit()

    token = generate_calendar_token(
        test_user.id, test_user.email, token_version=getattr(test_user, "token_version", 1) or 1
    )

    response = await client.get(f"/calendar/feed/{token}.ics")
    assert response.status_code == 200
    content = response.text

    # التحقق من أن الأسطر المكسورة لم تحقن كسطر منفصل يبدأ بـ ATTENDEE أو SUMMARY مستقل
    lines = content.split("\r\n")
    for line in lines:
        if line.startswith("ATTENDEE"):
            pytest.fail("تم اكتشاف سطر iCalendar تم حقنه بنجاح عبر ثغرة CRLF Injection!")

    # التأكد من تطهير محارف \r\n إلى \n آمنة وتجاوز الفواصل المنقوطة داخل الخاصية (بعد فك طي RFC 5545)
    unfolded = content.replace("\r\n ", "")
    assert (
        "SUMMARY:متابعة صفقة: صفقة عادية\\nATTENDEE\\;CN=Attacker:mailto:hacker@evil.com"
        in unfolded
    )


# ==============================================================================
# 6. Feed Info Endpoint for Authenticated User
# ==============================================================================


@pytest.mark.asyncio
async def test_calendar_feed_info_endpoint(
    auth_client: AsyncClient,
    test_user: User,
):
    response = await auth_client.get("/calendar/feed-info")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert "token" in data
    assert f"/calendar/feed/{data['token']}.ics" in data["feed_url"]
    assert "webcal://" in data["webcal_url"]
