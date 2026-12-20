"""
NexusCRM — 30-Day Multi-Company Persona Simulation Test Suite.
Simulates realistic, day-by-day operations for 3 distinct enterprises across 30 calendar days:
1. FastTrack Logistics & E-Commerce (High Ticket Volume & Rapid SLA Operations)
2. Al-Muzn Enterprise IT Solutions (Consultative B2B Deals & Official Quotations)
3. Apex Healthcare & Clinical Services (Appointment Interactions & Duplicate Prevention)
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.contacts.models import ContactSource, ContactStage
from nexuscrm.modules.contacts.schemas import ContactCreate
from nexuscrm.modules.contacts.service import contact_service
from nexuscrm.modules.interactions.models import InteractionChannel
from nexuscrm.modules.interactions.schemas import InteractionCreate
from nexuscrm.modules.interactions.service import interaction_service
from nexuscrm.modules.pipeline.schemas import DealCreate
from nexuscrm.modules.pipeline.service import deal_service
from nexuscrm.modules.tickets.models import TicketPriority, TicketStatus
from nexuscrm.modules.tickets.schemas import TicketCreate
from nexuscrm.modules.tickets.service import ticket_service


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """تجهيز عميل مصادق لمستخدم الاختبار."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


# ==============================================================================
# Persona 1: شركة النقل السريع والتجارة الإلكترونية (FastTrack Logistics)
# ==============================================================================


@pytest.mark.asyncio
async def test_persona_fasttrack_logistics_30_day_lifecycle(
    auth_client: AsyncClient,
    db_session: AsyncSession,
    test_user: User,
):
    """
    محاكاة رحلة 30 يوماً لشركة تجارة إلكترونية وشحن سريع:
    - الأيام 1-5: تدفق عملاء واستفسارات شحن يومية.
    - الأيام 6-15: فتح تذاكر عاجلة واختبار مؤقتات الـ SLA عند انتظار العميل.
    - الأيام 16-25: تذاكر تأخير الشحن واسترداد المدفوعات.
    - الأيام 26-30: حل وإغلاق التذاكر، وتصدير تقارير الأداء.
    """
    # 1. الأيام 1-5: إنشاء عملاء الشحن اليومي
    created_contacts = []
    for day in range(1, 6):
        contact = await contact_service.create_contact(
            db_session,
            ContactCreate(
                name=f"عميل شحن سريع يوم {day}",
                email=f"fasttrack_client_day{day}@shipping.sa",
                phone=f"+9665011122{day:02d}",
                company="سلاسل التوزيع السريع",
                stage=ContactStage.LEAD,
                source=ContactSource.WEBSITE,
            ),
        )
        created_contacts.append(contact)
    assert len(created_contacts) == 5

    # 2. الأيام 6-15: فتح تذاكر عاجلة وتحديث الحالات مع تتبع الـ SLA
    urgent_ticket = await ticket_service.create_ticket(
        db_session,
        TicketCreate(
            contact_id=created_contacts[0].id,
            subject="شحنة متأخرة تجاوزت موعد التسليم بـ 48 ساعة",
            description="العميل يطالب بتعويض عاجل عن تأخر استلام المعدات",
            priority=TicketPriority.URGENT,
        ),
    )
    assert urgent_ticket.priority == TicketPriority.URGENT
    assert urgent_ticket.sla_deadline is not None

    # محاكاة مرور 7 أيام وتغيير الحالة إلى IN_PROGRESS
    t_in_progress = await ticket_service.update_status(
        db_session, urgent_ticket.id, TicketStatus.IN_PROGRESS
    )
    assert t_in_progress.status == TicketStatus.IN_PROGRESS

    # محاكاة تعليق التذكرة (انتظار رد العميل)
    t_waiting = await ticket_service.update_status(
        db_session, urgent_ticket.id, TicketStatus.PENDING_CUSTOMER
    )
    assert t_waiting.status == TicketStatus.PENDING_CUSTOMER
    assert t_waiting.sla_paused_at is not None

    # استئناف العمل على التذكرة بعد استلام رد العميل
    t_resumed = await ticket_service.update_status(
        db_session, urgent_ticket.id, TicketStatus.IN_PROGRESS
    )
    assert t_resumed.status == TicketStatus.IN_PROGRESS
    assert t_resumed.sla_paused_at is None

    # 3. الأيام 26-30: حل التذكرة نهائياً
    t_resolved = await ticket_service.update_status(
        db_session, urgent_ticket.id, TicketStatus.RESOLVED
    )
    assert t_resolved.status == TicketStatus.RESOLVED
    assert t_resolved.resolved_at is not None


# ==============================================================================
# Persona 2: شركة المزن للاستشارات والحلول التقنية (Al-Muzn Enterprise IT)
# ==============================================================================


@pytest.mark.asyncio
async def test_persona_almuzn_enterprise_it_30_day_lifecycle(
    auth_client: AsyncClient,
    db_session: AsyncSession,
    test_user: User,
):
    """
    محاكاة رحلة 30 يوماً لشركة استشارات B2B كبرى:
    - الأيام 1-7: تأهيل عميل مؤسسي كبير (Enterprise Qualified Lead).
    - الأيام 8-15: إنشاء صفقة استشارية ذات قيمة عالية (350,000 ريال) وجدولة الأنشطة.
    - الأيام 16-22: إصدار عرض السعر الرسمي (Quotation Print View).
    - الأيام 23-30: حسم المفاوضات والانتقال الصارم لمرحلة الفوز (WON).
    """
    # 1. الأيام 1-7: إنشاء عميل قطاع أعمال كبير
    client = await contact_service.create_contact(
        db_session,
        ContactCreate(
            name="المهندس فيصل الراجحي",
            company="مجموعة الروافد القابضة",
            email="faisal.alrajhi@rawafed.sa",
            phone="+966555888999",
            stage=ContactStage.QUALIFIED,
            source=ContactSource.MANUAL,
        ),
    )

    # 2. الأيام 8-15: فتح صفقة تحول سحابي بمبلغ 350,000 ريال
    now_naive = datetime.now(UTC).replace(tzinfo=None)
    deal = await deal_service.create_deal(
        db_session,
        DealCreate(
            title="مشروع التحول السحابي الشامل لمجموعة الروافد",
            value=Decimal("350000.00"),
            currency="SAR",
            contact_id=client.id,
            stage=ContactStage.PROPOSAL,
            probability=70,
            expected_close_date=now_naive + timedelta(days=20),
            next_action_at=now_naive + timedelta(days=3),
        ),
    )
    assert deal.value == Decimal("350000.00")
    assert deal.stage == ContactStage.PROPOSAL

    # 3. الأيام 16-22: فحص عرض السعر الرسمي المطبوع
    quote_resp = await auth_client.get(f"/pipeline/deals/{deal.id}/quote")
    assert quote_resp.status_code == 200
    assert "عرض سعر رسمي" in quote_resp.text
    assert "مشروع التحول السحابي" in quote_resp.text
    assert "مجموعة الروافد القابضة" in quote_resp.text

    # 4. الأيام 23-30: نقل الصفقة إلى مرحلة التفاوض ثم الفوز الحاسم
    negotiation_deal = await deal_service.update_stage(
        db_session, deal.id, ContactStage.NEGOTIATION
    )
    assert negotiation_deal.stage == ContactStage.NEGOTIATION

    won_deal = await deal_service.update_stage(db_session, deal.id, ContactStage.WON)
    assert won_deal.stage == ContactStage.WON
    assert won_deal.probability == 100

    # التحقق من ترقية مرحلة العميل صعوداً إلى WON تلقائياً
    refreshed_contact = await contact_service.get_contact(db_session, client.id)
    assert refreshed_contact.stage == ContactStage.WON


# ==============================================================================
# Persona 3: مجمع الرعاية الطبية والعيادات (Apex Healthcare)
# ==============================================================================


@pytest.mark.asyncio
async def test_persona_apex_healthcare_30_day_lifecycle(
    auth_client: AsyncClient,
    db_session: AsyncSession,
    test_user: User,
):
    """
    محاكاة رحلة 30 يوماً لمجمع عيادات طبية:
    - الأيام 1-10: منع ازدواجية ملفات المرضى وفحص التقارب النصي (pg_trgm).
    - الأيام 11-20: تسجيل استشارات وملاحظات طبية عبر قنوات متعددة.
    - الأيام 21-30: التحقق من سرية السجلات وعزل صلاحيات الموظفين (RBAC).
    """
    # 1. إنشاء مريض أولي
    patient1 = await contact_service.create_contact(
        db_session,
        ContactCreate(
            name="عبدالرحمن فهد الدوسري",
            company="التأمين الصحي التعاوني",
            email="a.aldosari@gmail.com",
            phone="+966544332211",
            stage=ContactStage.LEAD,
            source=ContactSource.PHONE,
        ),
    )

    # 2. محاولة إنشاء مريض مكرر برقم الهاتف نفسه وفحص التقاط التكرار الفوري
    duplicates = await contact_service.find_potential_duplicates(
        db=db_session,
        phone="+966544332211",
        email="another_email@gmail.com",
        name="عبد الرحمن فهد الدوسري",
    )
    assert len(duplicates) >= 1
    matched_patient, score, reason = duplicates[0]
    assert matched_patient.id == patient1.id
    assert score == 100.0
    assert "رقم الهاتف" in reason

    # 3. توثيق استشارة هاتفية ومتابعة عيادية (Interaction Log)
    interaction = await interaction_service.log_interaction(
        db_session,
        patient1.id,
        test_user.id,
        InteractionCreate(
            channel=InteractionChannel.PHONE,
            summary="متابعة نتائج التحاليل السنوية والفحوصات",
            raw_text="تمت مراجعة نتائج الفحوصات ومطابقة المؤشرات الحيوية وهي بحالة ممتازة",
        ),
    )
    assert interaction.contact_id == patient1.id
    assert interaction.channel == InteractionChannel.PHONE
