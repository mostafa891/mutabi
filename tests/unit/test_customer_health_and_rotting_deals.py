"""
=============================================================================
Unit Tests: Customer Health Category & Deal Rotting / Reference Engine
Tests the core institutional health rules and activity-based selling logic
=============================================================================
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from nexuscrm.modules.contacts.models import Contact, ContactStage, CustomerHealthCategory
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus


def test_customer_health_golden():
    """العميل الذهبي: LTV مرتفع (>= 50,000) وبدون أي تذاكر SLA مخترقة."""
    contact = Contact(name="شركة التقنية الذهبية", email="vip@gold.com")
    deal1 = Deal(title="عقد سنوي", value=Decimal("35000.00"), stage=ContactStage.WON)
    deal2 = Deal(title="توسعة ترخيص", value=Decimal("20000.00"), stage=ContactStage.PROPOSAL)
    contact.deals = [deal1, deal2]
    contact.tickets = []

    health = contact.customer_health
    assert health["status"] == CustomerHealthCategory.GOLDEN
    assert health["code"] == "golden"
    assert "ذهب" in health["label"]


def test_customer_health_at_risk():
    """العميل في خطر: صفقات نشطة ولكن يعاني من تذكرة دعم متأخرة عن الـ SLA."""
    contact = Contact(name="شركة الأفق المتطورة", email="contact@afaq.com")
    deal = Deal(
        title="مشروع البنية التحتية", value=Decimal("25000.00"), stage=ContactStage.NEGOTIATION
    )
    contact.deals = [deal]

    ticket = Ticket(
        subject="عطل في السيرفر الرئيسي",
        priority=TicketPriority.URGENT,
        status=TicketStatus.OPEN,
        is_sla_breached=True,
    )
    contact.tickets = [ticket]

    health = contact.customer_health
    assert health["status"] == CustomerHealthCategory.AT_RISK
    assert health["code"] == "at_risk"
    assert health["alert"] is not None


def test_customer_health_draining():
    """العميل المستنزف: استهلاك دعم فني مرتفع (>=5 تذاكر) دون عائد مالي كاف (<5,000)."""
    contact = Contact(name="عميل الدعم المكثف", email="user@draining.com")
    contact.deals = [Deal(title="استشارة صغيرة", value=Decimal("500.00"), stage=ContactStage.WON)]

    tickets = [
        Ticket(subject=f"استفسار رقم {i}", status=TicketStatus.OPEN, is_sla_breached=False)
        for i in range(5)
    ]
    contact.tickets = tickets

    health = contact.customer_health
    assert health["status"] == CustomerHealthCategory.DRAINING
    assert health["code"] == "draining"


def test_customer_health_standard():
    """العميل القياسي: في طور النمو دون خروقات أو استنزاف."""
    contact = Contact(name="شركة المسار النامي", email="info@standard.com")
    contact.deals = [
        Deal(title="صفقة أولية", value=Decimal("8000.00"), stage=ContactStage.QUALIFIED)
    ]
    contact.tickets = [Ticket(subject="طلب معلومات", status=TicketStatus.RESOLVED)]

    health = contact.customer_health
    assert health["status"] == CustomerHealthCategory.STANDARD
    assert health["code"] == "standard"


def test_deal_is_rotting_by_stage_decay():
    """اختبار ركود الصفقة بناءً على تجاوز مدة المرحلة البيعية (Stage Decay)."""
    deal = Deal(title="صفقة مرحلة الاستكشاف", stage=ContactStage.LEAD)
    now = datetime.now(UTC)

    # 1. صفقة أنشئت قبل يومين (أقل من حد مرحلة LEAD وهو 7 أيام)
    deal.updated_at = now - timedelta(days=2)
    assert deal.is_rotting is False

    # 2. صفقة أنشئت قبل 10 أيام في مرحلة LEAD دون تحديث
    deal.updated_at = now - timedelta(days=10)
    assert deal.is_rotting is True


def test_deal_is_rotting_by_overdue_next_action():
    """اختبار ركود الصفقة لتجاوز موعد المتابعة القادم (Overdue next_action_at)."""
    deal = Deal(title="صفقة العرض المالي", stage=ContactStage.PROPOSAL)
    now = datetime.now(UTC)
    deal.updated_at = now - timedelta(days=1)

    # موعد المتابعة غداً -> ليست راكدة
    deal.next_action_at = now + timedelta(days=1)
    assert deal.is_rotting is False

    # موعد المتابعة حل أمس ولم يتم -> راكدة فوراً
    deal.next_action_at = now - timedelta(hours=3)
    assert deal.is_rotting is True


def test_deal_won_or_lost_never_rotting():
    """الصفقات الفائزة أو الخاسرة لا تُعتبر راكدة إطلاقاً."""
    now = datetime.now(UTC)
    deal_won = Deal(title="صفقة مكتملة", stage=ContactStage.WON)
    deal_won.updated_at = now - timedelta(days=60)
    deal_won.next_action_at = now - timedelta(days=30)
    assert deal_won.is_rotting is False

    deal_lost = Deal(title="صفقة ملغاة", stage=ContactStage.LOST, lost_reason="السعر")
    deal_lost.updated_at = now - timedelta(days=60)
    assert deal_lost.is_rotting is False


def test_deal_effective_probability_normal_and_decay():
    """اختبار تلاشي احتمالية الفوز الأسي عند ركود الصفقة (Exponential Probability Decay)."""
    now = datetime.now(UTC)
    deal = Deal(title="صفقة استشارية", stage=ContactStage.LEAD, probability=80)

    # 1. صفقة نشطة ضمن المدى المسموح (يومان في مرحلة LEAD التي حدها 7 أيام)
    deal.updated_at = now - timedelta(days=2)
    assert deal.effective_probability == 80

    # 2. صفقة تجاوزت حد المرحلة بـ 10 أيام (17 يوماً في LEAD -> 10 أيام overdue)
    # decay = exp(-0.05 * 10) = exp(-0.5) ≈ 0.60653 -> 80 * 0.60653 ≈ 48.52 -> 49%
    deal.updated_at = now - timedelta(days=17)
    assert deal.effective_probability == 49

    # 3. صفقات فائزة أو خاسرة تحتفظ باحتماليتها الأصلية دون تلاشي
    deal_won = Deal(title="صفقة رابحة", stage=ContactStage.WON, probability=100)
    deal_won.updated_at = now - timedelta(days=100)
    assert deal_won.effective_probability == 100
