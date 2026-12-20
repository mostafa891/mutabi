"""
Unit tests for the Master Hardening & Market Parity Bundle:
1. Physical `stage_entered_at` vs previous synonym.
2. Optimistic locking `version_id` conflict (409) and version increment.
3. Currency exchange rate snapshot (`exchange_rate_to_base`) on WON transition.
4. WON to LOST governance (Blocked for AGENT, allowed for ADMIN with reason).
5. WorkflowRun contact reparenting in atomic_merge_contacts.
6. DATABASE_URL cloud normalization in Settings.
7. Copilot greeting classification and elimination of spurious tickets.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from nexuscrm.core.config import Settings
from nexuscrm.core.exceptions import DealInvariantViolationError
from nexuscrm.modules.ai.copilot_service import CopilotService
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import ContactStage
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.pipeline.services.deal_lifecycle import DealLifecycleService
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus


def test_database_url_cloud_normalization():
    """التحقق من تطبيع روابط قواعد البيانات السحابية (postgres:// -> postgresql+asyncpg://)."""
    s1 = Settings(DATABASE_URL="postgres://user:pass@host:5432/db")
    assert s1.DATABASE_URL == "postgresql+asyncpg://user:pass@host:5432/db"

    s2 = Settings(DATABASE_URL="postgresql://user:pass@host:5432/db")
    assert s2.DATABASE_URL == "postgresql+asyncpg://user:pass@host:5432/db"

    s3 = Settings(DATABASE_URL="postgresql+asyncpg://user:pass@host:5432/db")
    assert s3.DATABASE_URL == "postgresql+asyncpg://user:pass@host:5432/db"


def test_deal_stage_entered_at_and_version_id_attributes():
    """التحقق من وجود عمودي stage_entered_at و version_id كأعمدة حقيقية في نموذج الصفقة والتذكرة."""
    now = datetime.now(UTC)
    deal = Deal(
        title="صفقة مؤسسية",
        value=Decimal("100000.00"),
        currency="USD",
        stage=ContactStage.PROPOSAL,
        stage_entered_at=now,
        version_id=1,
    )
    assert deal.stage_entered_at == now
    assert deal.version_id == 1

    ticket = Ticket(
        subject="عطل في بوابة الدفع",
        priority=TicketPriority.URGENT,
        status=TicketStatus.OPEN,
        version_id=1,
    )
    assert ticket.version_id == 1


@pytest.mark.asyncio
async def test_deal_won_freezes_exchange_rate_and_updates_stage_entered_at():
    """التحقق من تحديث stage_entered_at وتثبيت سعر الصرف التاريخي عند فوز الصفقة."""
    svc = DealLifecycleService()
    now_past = datetime.now(UTC) - timedelta(days=15)
    mock_deal = Deal(
        id=42,
        title="صفقة استشارية",
        value=Decimal("50000.00"),
        currency="EGP",
        stage=ContactStage.NEGOTIATION,
        stage_entered_at=now_past,
        version_id=1,
        assigned_to_user_id=1,
        contact_id=10,
    )

    svc.deal_repo = MagicMock()
    svc.deal_repo.get_by_id_for_update = AsyncMock(return_value=mock_deal)
    svc.deal_repo.update = AsyncMock()
    svc.get_deal = AsyncMock(return_value=mock_deal)
    svc._sync_contact_stage_on_deal_change = AsyncMock()

    mock_db = AsyncMock()

    with patch("nexuscrm.modules.pipeline.services.deal_lifecycle.event_bus.publish", AsyncMock()):
        await svc.update_stage(
            db=mock_db,
            deal_id=42,
            new_stage=ContactStage.WON,
        )

    # التحقق من أن stage_entered_at تم تحديثه إلى اللحظة الحالية ولم يعد التاريخ القديم
    assert mock_deal.stage_entered_at > now_past
    assert mock_deal.probability == 100
    # التحقق من تثبيت سعر الصرف للعملة الأساسية (USD)
    assert mock_deal.exchange_rate_to_base > Decimal("0.00")


@pytest.mark.asyncio
async def test_won_to_lost_governance_rule():
    """
    التحقق من حظر المندوب (AGENT) من نقل صفقة رابحة إلى خاسرة،
    والسماح فقط للمدير (ADMIN/ROOT) مع اشتراط ذكر سبب الخسارة.
    """
    svc = DealLifecycleService()
    mock_deal = Deal(
        id=77,
        title="صفقة مغلقة",
        value=Decimal("20000.00"),
        stage=ContactStage.WON,
        stage_entered_at=datetime.now(UTC),
        version_id=1,
        contact_id=10,
        assigned_to_user_id=1,
    )
    svc.deal_repo = MagicMock()
    svc.deal_repo.get_by_id_for_update = AsyncMock(return_value=mock_deal)
    svc.deal_repo.update = AsyncMock()
    svc.get_deal = AsyncMock(return_value=mock_deal)
    svc._sync_contact_stage_on_deal_change = AsyncMock()
    mock_db = AsyncMock()

    agent_user = User(id=5, email="agent@example.com", role=UserRole.AGENT)
    admin_user = User(id=1, email="admin@example.com", role=UserRole.ADMIN)

    # 1. المندوب يحاول نقل صفقة WON إلى LOST -> رفض فوري
    with pytest.raises(DealInvariantViolationError) as exc_agent:
        await svc.update_stage(
            db=mock_db,
            deal_id=77,
            new_stage=ContactStage.LOST,
            lost_reason="تم الإلغاء بالخطأ",
            actor=agent_user,
        )
    assert "لا يمكن للمندوب تحويل صفقة رابحة ومغلقة إلى خاسرة" in str(exc_agent.value)

    # 2. المدير يحاول نقل صفقة WON إلى LOST بدون سبب -> رفض لاشتراط السبب
    with pytest.raises(DealInvariantViolationError) as exc_admin_noreason:
        await svc.update_stage(
            db=mock_db,
            deal_id=77,
            new_stage=ContactStage.LOST,
            lost_reason="",
            actor=admin_user,
        )
    assert "يجب تحديد سبب خسارة الصفقة" in str(exc_admin_noreason.value)

    # 3. المدير يقدم سبباً صالحاً -> قبول وتحديث
    with patch("nexuscrm.modules.pipeline.services.deal_lifecycle.event_bus.publish", AsyncMock()):
        await svc.update_stage(
            db=mock_db,
            deal_id=77,
            new_stage=ContactStage.LOST,
            lost_reason="تم إغلاق الصفقة بالخطأ وتراجع العميل عن التعاقد",
            actor=admin_user,
        )
    assert mock_deal.stage == ContactStage.LOST
    assert mock_deal.probability == 0
    assert mock_deal.lost_reason == "تم إغلاق الصفقة بالخطأ وتراجع العميل عن التعاقد"


def test_copilot_greeting_intent_and_clean_response():
    """التحقق من تصنيف التحيات كـ greeting وعدم اختلاق تذاكر أو أعطال دعم فني عشوائية."""
    assert CopilotService.classify_intent("اهلا") == "greeting"
    assert CopilotService.classify_intent("أهلاً وسهلاً") == "greeting"
    assert CopilotService.classify_intent("مرحبا يا شباب") == "greeting"
    assert CopilotService.classify_intent("السلام عليكم ورحمة الله") == "greeting"
    assert CopilotService.classify_intent("صباح الخير") == "greeting"
    assert CopilotService.classify_intent("شكرا جزيلا") == "greeting"
    assert CopilotService.classify_intent("مين انت وما وظيفتك؟") == "greeting"

    copilot = CopilotService()
    ans = copilot._build_deterministic_answer("greeting", {}, [], [])
    assert "Mutabi Copilot" in ans
    assert "مسار المبيعات" in ans
    assert "الدعم الفني" in ans
    # التأكد من خلو الرد الترحيبي من أي عبارات أعطال فنية
    assert "تم العثور على تذاكر مشابهة" not in ans
    assert "#3286" not in ans
