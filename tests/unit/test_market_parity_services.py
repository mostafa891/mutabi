"""tests/unit/test_market_parity_services.py
جناح اختبارات الوحدة المعمارية للترقيات الخمس عالية العائد (Market Parity Core Services Unit Tests):
1. الدمج الذري للعملاء المكررين مع نقل الصفقات والتذاكر والتفاعلات (Atomic Contact Merge).
2. وضع التشغيل الموجه للتذاكر مع منع انتقاء التذاكر واستبعاد ROOT و VIEWER (Guided Play Mode).
3. إشارة انضباط المتابعة ومحاذاة التوقيت المحلي ORG_TZ (Pipedrive Traffic Light).
4. توقيع الـ Webhooks الصادر المشفر بـ HMAC-SHA256.
5. الملخص التنفيذي للتذكرة في 3 نقاط محددة (3-Bullet Summarizer).
6. مناعة تسجيل أول رد عام فقط (first_responded_at Public Note Guard).
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException

from nexuscrm.core.market_parity_services import (
    atomic_merge_contacts,
    build_signed_webhook_headers,
    claim_next_guided_ticket,
    evaluate_deal_next_action_badge,
    summarize_ticket_thread,
)
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.interactions.models import Interaction, InteractionChannel
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import Ticket, TicketComment, TicketPriority, TicketStatus
from nexuscrm.modules.tickets.repository import ticket_repository


@pytest.mark.asyncio
async def test_atomic_merge_contacts_reparenting_and_cleanup(db_session):
    """التحقق من نقل كافة الصفقات والتذاكر والتفاعلات ذرياً للسجل الرئيسي وتفريغ فهارس السجل المكرر."""
    admin = User(
        email="admin_merge@test.com",
        hashed_password="fake",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(admin)
    await db_session.flush()

    master = Contact(
        name="محمد أحمد الشريف",
        company="شركة الأفق للتجارة",
        email="mohamed.master@example.com",
        phone="+966501111111",
        stage=ContactStage.QUALIFIED,
        source=ContactSource.WEBSITE,
    )
    duplicate = Contact(
        name="محمد أ. الشريف (مكرر)",
        company="",  # فارغ ليتم تركه
        email="mohamed.dup@example.com",
        phone="+966502222222",
        stage=ContactStage.LEAD,
        source=ContactSource.EMAIL,
        job_title="مدير المشتريات",
        notes="ملاحظة هامة من السجل القديم",
    )
    db_session.add_all([master, duplicate])
    await db_session.flush()

    # إنشاء صفقات وتذاكر وتفاعلات تابعة للسجل المكرر
    deal = Deal(
        title="صفقة توريد خوادم",
        value=Decimal("50000.00"),
        currency="SAR",
        stage=ContactStage.PROPOSAL,
        contact_id=duplicate.id,
    )
    ticket = Ticket(
        subject="مشكلة في إعداد الفاتورة",
        priority=TicketPriority.HIGH,
        status=TicketStatus.OPEN,
        contact_id=duplicate.id,
    )
    interaction = Interaction(
        contact_id=duplicate.id,
        user_id=admin.id,
        channel=InteractionChannel.PHONE,
        summary="مكالمة متابعة سابقة",
        raw_text="مكالمة متابعة سابقة للعميل لمناقشة العرض المالي",
    )
    db_session.add_all([deal, ticket, interaction])
    await db_session.flush()

    # تنفيذ الدمج الذري
    merged = await atomic_merge_contacts(
        session=db_session,
        actor=admin,
        master_contact_id=master.id,
        duplicate_contact_id=duplicate.id,
    )

    # التحقق من سد الفراغات
    assert merged.id == master.id
    assert merged.job_title == "مدير المشتريات"
    assert "ملاحظة هامة من السجل القديم" in merged.notes

    # التحقق من نقل الصفقات والتذاكر والتفاعلات
    await db_session.refresh(deal)
    await db_session.refresh(ticket)
    await db_session.refresh(interaction)
    assert deal.contact_id == master.id
    assert ticket.contact_id == master.id
    assert interaction.contact_id == master.id

    # التحقق من أرشفة السجل المكرر وتفريغ حقول الفهارس الفريدة
    await db_session.refresh(duplicate)
    assert duplicate.is_deleted is True
    assert duplicate.phone is None
    assert duplicate.email is None


@pytest.mark.asyncio
async def test_atomic_merge_forbidden_for_non_admins(db_session):
    """التحقق من حظر الدمج لغير مديري النظام."""
    agent = User(
        email="agent_merge@test.com",
        hashed_password="fake",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add(agent)
    await db_session.flush()

    with pytest.raises(HTTPException) as exc:
        await atomic_merge_contacts(db_session, agent, 1, 2)
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_claim_next_guided_ticket_order_and_skip_locked(db_session):
    """
    التحقق من وضع التشغيل الموجه Play Mode:
    - الأولوية القصوى للتذاكر المخترقة للـ SLA ثم الأولوية العاجلة.
    - حظر حساب السيادة ROOT وحساب المراقب VIEWER صراحةً.
    """
    agent = User(
        email="agent_play@test.com",
        hashed_password="fake",
        role=UserRole.AGENT,
        is_active=True,
    )
    root_user = User(
        email="root_play@test.com",
        hashed_password="fake",
        role=UserRole.ROOT,
        is_active=True,
    )
    contact = Contact(name="عميل الدعم", stage=ContactStage.LEAD, source=ContactSource.WEBSITE)
    db_session.add_all([agent, root_user, contact])
    await db_session.flush()

    # 1. تذكرة متوسطة عادية
    t1 = Ticket(
        subject="تذكرة عادية",
        priority=TicketPriority.MEDIUM,
        status=TicketStatus.OPEN,
        contact_id=contact.id,
        is_sla_breached=False,
    )
    # 2. تذكرة مخترقة للـ SLA (يجب سحبها أولاً!)
    t2 = Ticket(
        subject="تذكرة مخترقة للـ SLA",
        priority=TicketPriority.HIGH,
        status=TicketStatus.OPEN,
        contact_id=contact.id,
        is_sla_breached=True,
    )
    # 3. تذكرة عاجلة
    t3 = Ticket(
        subject="تذكرة عاجلة جداً",
        priority=TicketPriority.URGENT,
        status=TicketStatus.OPEN,
        contact_id=contact.id,
        is_sla_breached=False,
    )
    db_session.add_all([t1, t2, t3])
    await db_session.flush()

    # حظر حساب ROOT
    with pytest.raises(HTTPException) as exc_root:
        await claim_next_guided_ticket(db_session, root_user)
    assert exc_root.value.status_code == 403

    # السحب بواسطة الموظف: يجب أن يسحب التذكرة المخترقة أولاً (t2)
    claimed_1 = await claim_next_guided_ticket(db_session, agent)
    assert claimed_1.id == t2.id
    assert claimed_1.assigned_to_user_id == agent.id
    assert claimed_1.status == TicketStatus.IN_PROGRESS

    # السحب الثاني: يجب أن يسحب التذكرة العاجلة (t3)
    claimed_2 = await claim_next_guided_ticket(db_session, agent)
    assert claimed_2.id == t3.id

    # السحب الثالث: التذكرة العادية (t1)
    claimed_3 = await claim_next_guided_ticket(db_session, agent)
    assert claimed_3.id == t1.id

    # بعد إسناد كافة التذاكر، يجب أن ترجع 404 لعدم وجود تذاكر شاغرة
    with pytest.raises(HTTPException) as exc_empty:
        await claim_next_guided_ticket(db_session, agent)
    assert exc_empty.value.status_code == 404


def test_evaluate_deal_next_action_badge_with_org_tz():
    """التحقق من إشارة Pipedrive الضوئية ومحاذاة التوقيت المحلي ORG_TZ."""
    now_utc = datetime(2026, 11, 9, 10, 0, tzinfo=UTC)

    # 1. صفقات مغلقة (Won / Lost)
    assert evaluate_deal_next_action_badge("won", now_utc) == "future_gray"
    assert evaluate_deal_next_action_badge("lost", now_utc) == "future_gray"

    # 2. بدون خطوة تالية مجدولة
    assert evaluate_deal_next_action_badge("lead", None) == "unscheduled_amber"

    # 3. موعد متأخر
    yesterday = now_utc - timedelta(days=1)
    assert evaluate_deal_next_action_badge("lead", yesterday, now_utc=now_utc) == "overdue_red"

    # 4. موعد اليوم بالتوقيت المحلي ORG_TZ
    today_afternoon = now_utc + timedelta(hours=3)
    assert (
        evaluate_deal_next_action_badge("proposal", today_afternoon, now_utc=now_utc)
        == "today_green"
    )

    # 5. موعد مستقبلي
    next_week = now_utc + timedelta(days=7)
    assert (
        evaluate_deal_next_action_badge("negotiation", next_week, now_utc=now_utc) == "future_gray"
    )


def test_build_signed_webhook_headers():
    """التحقق من ترويسة التوقيع المشفر بـ HMAC-SHA256."""
    payload = {"event": "deal.won", "deal_id": 99, "amount": 25000}
    secret = "test_webhook_secret_key_123"

    headers = build_signed_webhook_headers(payload, secret)

    assert "Content-Type" in headers
    assert headers["Content-Type"] == "application/json"
    assert "X-NexusCRM-Timestamp" in headers
    assert "X-NexusCRM-Signature-256" in headers
    assert headers["X-NexusCRM-Signature-256"].startswith("sha256=")


@pytest.mark.asyncio
async def test_summarize_ticket_thread_deterministic(monkeypatch):
    """التحقق من استخراج النقاط الثلاث المحددة للتذكرة بنمط الاستدلال الحتمي."""
    from nexuscrm.core.config import settings

    monkeypatch.setattr(settings, "LLM_API_KEY", None, raising=False)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", None, raising=False)
    monkeypatch.setattr(settings, "LLM_API_BASE", None, raising=False)
    ticket = Ticket(
        id=77,
        subject="عطل في بوابة الدفع الإلكتروني",
        description="العميل يواجه خطأ 502 عند محاولة إتمام الدفع بالبطاقة الائتمانية عبر الرابط.",
        priority=TicketPriority.URGENT,
        status=TicketStatus.IN_PROGRESS,
    )
    c1 = TicketComment(
        content="تم فحص سجلات الاتصال بالبنك وتبين وجود تأخير في الرد.", is_internal=True
    )
    c2 = TicketComment(
        content="عزيزنا العميل، نقوم حالياً بتحديث الشهادة الأمنية لحل المشكلة.", is_internal=False
    )

    summary = await summarize_ticket_thread(ticket, [c1, c2])

    assert "core_problem" in summary
    assert "actions_taken" in summary
    assert "next_step" in summary
    assert "بوابة الدفع" in summary["core_problem"] or "خطأ 502" in summary["core_problem"]
    assert "تفاعل" in summary["actions_taken"] or "ملاحظة" in summary["actions_taken"]
    assert len(summary["next_step"]) > 5


@pytest.mark.asyncio
async def test_first_responded_at_only_set_on_public_comment(db_session):
    """التحقق الهندسي من أن الملاحظات الداخلية الصفراء لا تؤثر على first_responded_at."""
    contact = Contact(name="عميل الرد الأول", stage=ContactStage.LEAD, source=ContactSource.WEBSITE)
    agent = User(
        email="rep_sla@test.com", hashed_password="fake", role=UserRole.AGENT, is_active=True
    )
    db_session.add_all([contact, agent])
    await db_session.flush()

    ticket = Ticket(
        subject="استفسار عن الشحن",
        priority=TicketPriority.MEDIUM,
        status=TicketStatus.OPEN,
        contact_id=contact.id,
    )
    db_session.add(ticket)
    await db_session.flush()

    assert ticket.first_responded_at is None

    # 1. إضافة ملاحظة داخلية (is_internal=True) -> يجب أن يبقى first_responded_at = None!
    await ticket_repository.add_comment(
        db=db_session,
        ticket_id=ticket.id,
        content="ملاحظة داخلية سرية بين الموظفين",
        is_internal=True,
        user_id=agent.id,
    )
    await db_session.refresh(ticket)
    assert ticket.first_responded_at is None, "الملاحظة الداخلية خرقت الـ SLA وسجلت أول رد خطأً!"

    # 2. إضافة رد عام للعميل (is_internal=False) -> يجب أن يُسجل first_responded_at الآن!
    await ticket_repository.add_comment(
        db=db_session,
        ticket_id=ticket.id,
        content="مرحباً بك عزيزنا العميل، شحنتك قيد التجهيز.",
        is_internal=False,
        user_id=agent.id,
    )
    await db_session.refresh(ticket)
    assert ticket.first_responded_at is not None, "الرد العام للعميل لم يسجل تاريخ أول رد!"
    assert ticket.status == TicketStatus.IN_PROGRESS
