"""Contract tests for AI copilot HITL confirmation, analytics safety, and scheduled digests."""

import os
import re
import uuid
from decimal import Decimal
from unittest.mock import MagicMock, patch

import jinja2
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.core.templates import templates
from nexuscrm.modules.ai.copilot_service import (
    detect_sensitive_action,
)
from nexuscrm.modules.ai.schemas import ExtractedCRMDataSchema
from nexuscrm.modules.analytics.service import analytics_service
from nexuscrm.modules.audit.models import AuditLog
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.pipeline.models import Deal, DealStage
from nexuscrm.workers.tasks import send_daily_morning_digest_task

# =============================================================================
# FIXTURES
# =============================================================================


@pytest.fixture
async def ai_admin_user(db_session: AsyncSession) -> User:
    user = User(
        email=f"ai_admin_{uuid.uuid4().hex[:8]}@nexuscrm.com",
        hashed_password="hashed_pw_test",
        full_name="مدير الذكاء والتحليلات",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def ai_agent_user(db_session: AsyncSession) -> User:
    user = User(
        email=f"ai_agent_{uuid.uuid4().hex[:8]}@nexuscrm.com",
        hashed_password="hashed_pw_test",
        full_name="مندوب المبيعات المختص",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def ai_other_agent_user(db_session: AsyncSession) -> User:
    user = User(
        email=f"ai_other_{uuid.uuid4().hex[:8]}@nexuscrm.com",
        hashed_password="hashed_pw_test",
        full_name="مندوب مبيعات آخر",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
def admin_client(client: AsyncClient, ai_admin_user: User) -> AsyncClient:
    token = create_access_token(subject=ai_admin_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
def agent_client(client: AsyncClient, ai_agent_user: User) -> AsyncClient:
    token = create_access_token(subject=ai_agent_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


# =============================================================================
# TIER 1: STRICT JINJA2 TEMPLATE RENDERING
# =============================================================================


def test_tier1_strict_jinja2_rendering_ai_and_analytics_templates():
    """التحقق من خلو جميع قوالب الذكاء والتحليلات من أي أخطاء أو متغيرات مفقودة تحت StrictUndefined."""
    strict_env = jinja2.Environment(
        loader=templates.env.loader,
        undefined=jinja2.StrictUndefined,
        autoescape=True,
    )
    for name, func in templates.env.globals.items():
        strict_env.globals[name] = func
    for name, func in templates.env.filters.items():
        strict_env.filters[name] = func

    mock_request = MagicMock()
    mock_request.url.path = "/ai"
    mock_request.query_params = {}
    mock_request.headers = {}
    mock_request.state = MagicMock()

    mock_admin = User(
        id=1,
        email="admin@nexuscrm.com",
        full_name="المدير العام",
        role=UserRole.ADMIN,
        is_active=True,
    )

    # 1. ai/partials/hitl_action_result.html
    tmpl_hitl = strict_env.get_template("ai/partials/hitl_action_result.html")
    html_hitl_ok = tmpl_hitl.render(
        request=mock_request,
        action_name="ArchiveDeal",
        confirmed=True,
    )
    assert "تم الاعتماد" in html_hitl_ok
    assert "ArchiveDeal" in html_hitl_ok
    assert "HITL Logged" in html_hitl_ok

    html_hitl_cancel = tmpl_hitl.render(
        request=mock_request,
        action_name="ResetPassword",
        confirmed=False,
    )
    assert "تم الإلغاء" in html_hitl_cancel
    assert "ResetPassword" in html_hitl_cancel

    # 2. ai/partials/review_error_alert.html
    tmpl_err = strict_env.get_template("ai/partials/review_error_alert.html")
    html_err = tmpl_err.render(
        request=mock_request,
        error="اسم العميل حقل إلزامي للاعتماد.",
    )
    assert "اسم العميل حقل إلزامي للاعتماد." in html_err

    # 3. ai/partials/extract_modal.html
    tmpl_extract = strict_env.get_template("ai/partials/extract_modal.html")
    html_extract = tmpl_extract.render(
        request=mock_request,
        error=None,
    )
    assert "مختبر الاستخراج الذكي" in html_extract or "Omni-Modal" in html_extract
    assert "hx-disabled-elt" in html_extract

    # 4. ai/partials/human_review_modal.html
    tmpl_review = strict_env.get_template("ai/partials/human_review_modal.html")
    extraction_mock = ExtractedCRMDataSchema(
        contact_name="خالد السعيد",
        contact_phone="+966551234567",
        contact_email="khaled@saeed.sa",
        company_name="شركة السعيد للتجارة",
        job_title="المدير التنفيذي",
        deal_title="توريد حلول سحابية للمؤسسة",
        deal_value=Decimal("75000.00"),
        deal_currency="SAR",
        suggested_stage="proposal",
        customer_sentiment="positive",
        key_objections=["الموعد النهائي ضيق"],
        interaction_summary="تم الاتفاق المبدئي على الشروط الفنية بانتظار العرض المالي.",
        raw_text="نص المحادثة المستخرج بالكامل هنا...",
    )
    html_review = tmpl_review.render(
        request=mock_request,
        data=extraction_mock,
    )
    assert "خالد السعيد" in html_review
    assert "شركة السعيد للتجارة" in html_review
    assert "75000" in html_review
    assert "hx-disabled-elt" in html_review

    # 5. ai/partials/copilot_message.html
    tmpl_copilot = strict_env.get_template("ai/partials/copilot_message.html")
    sample_ticket = {
        "id": 88,
        "title": "عطل في لوحة القيادة",
        "snippet": "الرسوم البيانية لا تُعرض بالشكل المطلوب في متصفح سفاري.",
        "similarity_percent": 92,
        "resolution_action": "تحديث حزمة الرسومات وإعادة بناء ملفات الـ JS.",
    }
    sample_deal = {
        "id": 99,
        "title": "عقد صيانة سنوي لمنظومة السيرفرات",
        "snippet": "المرحلة: تفاوض",
        "similarity_percent": 85,
        "value": 120000.0,
        "currency": "SAR",
    }
    html_copilot = tmpl_copilot.render(
        request=mock_request,
        user_message="ما هو حل مشكلة الرسوم البيانية؟",
        bot_reply="استناداً إلى السجلات المعتمدة، إليك خطوات الحل:",
        payload=None,
        similar_tickets=[sample_ticket],
        similar_deals=[sample_deal],
        is_confirmation_required=True,
        pending_action={"action_name": "ResetPassword"},
    )
    assert "عطل في لوحة القيادة" in html_copilot
    assert "عقد صيانة سنوي" in html_copilot
    assert "بوابة التأكيد البشري الإلزامية (HITL Gate)" in html_copilot
    assert "ResetPassword" in html_copilot
    assert "تأكيد واعتماد الإجراء" in html_copilot
    assert "hx-disabled-elt" in html_copilot
    assert "<bdi dir=" in html_copilot

    # 6. ai/partials/copilot_drawer.html
    tmpl_drawer = strict_env.get_template("ai/partials/copilot_drawer.html")
    html_drawer = tmpl_drawer.render(
        request=mock_request,
        current_user=mock_admin,
        copilot_context={
            "contact": {"name": "أحمد السالم", "company": "مجموعة السالم"},
            "ticket": {"id": 105, "priority": "urgent"},
        },
        contact_id=10,
        ticket_id=105,
    )
    assert "Mutabi Copilot" in html_drawer
    assert "أحمد السالم" in html_drawer
    assert "مجموعة السالم" in html_drawer

    # 7. analytics/partials/drilldown_table.html
    tmpl_drilldown = strict_env.get_template("analytics/partials/drilldown_table.html")
    drilldown_deals = [
        {
            "id": 101,
            "title": "توريد تجهيزات تقنية",
            "value": 45000.0,
            "contact_name": "مؤسسة الأفق",
            "contact_id": 12,
            "assignee_name": "مندوب المبيعات",
            "assignee_avatar": None,
            "age_days": 21,  # > 14 days
            "created_at": "2026-11-01",
        }
    ]

    # Active stage (lead) with age_days > 14 -> renders badge-error
    html_dd_lead = tmpl_drilldown.render(
        request=mock_request,
        deals=drilldown_deals,
        stage="lead",
    )
    assert "توريد تجهيزات تقنية" in html_dd_lead
    assert "badge-error" in html_dd_lead
    assert "<bdi dir=" in html_dd_lead
    assert "tabular-nums" in html_dd_lead

    # Terminal state (won) with age_days > 14 -> MUST NOT render badge-error!
    html_dd_won = tmpl_drilldown.render(
        request=mock_request,
        deals=drilldown_deals,
        stage="won",
    )
    assert "توريد تجهيزات تقنية" in html_dd_won
    assert "badge-error" not in html_dd_won
    assert "badge-ghost opacity-60" in html_dd_won
    assert "<bdi dir=" in html_dd_won

    # Terminal state (lost) with age_days > 14 -> MUST NOT render badge-error!
    html_dd_lost = tmpl_drilldown.render(
        request=mock_request,
        deals=drilldown_deals,
        stage="lost",
    )
    assert "badge-error" not in html_dd_lost
    assert "badge-ghost opacity-60" in html_dd_lost

    # 8. analytics/partials/content.html
    tmpl_analytics_content = strict_env.get_template("analytics/partials/content.html")
    mock_analytics_payload = {
        "summary": {
            "won_revenue": 250000.0,
            "won_count": 5,
            "pipeline_value": 420000.0,
            "total_deals": 18,
            "win_rate": 27.8,
            "sla_compliance": 92.0,
        },
        "sla_metrics": {
            "total": 50,
            "resolved": 45,
            "within_sla": 41,
            "compliance_pct": 92.0,
            "avg_resolution_hours": 3.4,
            "avg_first_response_hours": 1.2,
            "breached": 4,
        },
        "funnel_steps": [
            {
                "stage": "lead",
                "count": 18,
                "value": 420000.0,
                "avg_days": 4.2,
                "width_pct": 100,
                "conv_rate": 100.0,
                "is_bottleneck": False,
            },
            {
                "stage": "won",
                "count": 5,
                "value": 250000.0,
                "avg_days": 12.5,
                "width_pct": 28,
                "conv_rate": 27.8,
                "is_bottleneck": False,
            },
        ],
        "loss_reasons": [
            {"reason": "الميزانية غير كافية", "count": 3, "lost_value": 75000.0},
        ],
        "trend_chart": {
            "labels": ["أكتوبر", "نوفمبر"],
            "datasets": [
                {"name": "الإيرادات", "values": [120000, 250000]},
            ],
        },
        "leaderboard": {
            "sales_reps": [
                {
                    "id": 1,
                    "name": "أحمد مندوب",
                    "full_name": "أحمد مندوب",
                    "email": "ahmed@example.com",
                    "avatar_url": None,
                    "deals_won": 5,
                    "won_value": 250000.0,
                },
            ],
            "support_reps": [
                {
                    "id": 2,
                    "name": "سارة دعم",
                    "full_name": "سارة دعم",
                    "email": "sara@example.com",
                    "avatar_url": None,
                    "resolved": 12,
                    "compliance": 95,
                },
            ],
        },
        "lead_sources": [
            {"source": "whatsapp", "count": 12, "pct": 66.7},
        ],
        "aging_deals": [],
    }
    html_content = tmpl_analytics_content.render(
        request=mock_request,
        analytics=mock_analytics_payload,
        period="month",
    )
    assert "250,000" in html_content
    assert "420,000" in html_content
    assert "27.8%" in html_content
    assert "92" in html_content


# =============================================================================
# TIER 2: BACKEND ARCHITECTURE, ZERO LAZY LOADING & RBAC SCOPING
# =============================================================================


@pytest.mark.asyncio
async def test_tier2_analytics_stage_drilldown_zero_lazy_and_rbac(
    db_session: AsyncSession,
    ai_admin_user: User,
    ai_agent_user: User,
    ai_other_agent_user: User,
):
    """التحقق من التحميل المسبق Eager Loading وعزل الصلاحيات واستبعاد المحذوفات في drilldown_deals."""
    contact_1 = Contact(
        name="عميل اختبار 1",
        email=f"contact1_{uuid.uuid4().hex[:6]}@example.com",
        phone="0501111111",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
        owner_id=ai_agent_user.id,
    )
    contact_2 = Contact(
        name="عميل اختبار 2",
        email=f"contact2_{uuid.uuid4().hex[:6]}@example.com",
        phone="0502222222",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
        owner_id=ai_other_agent_user.id,
    )
    db_session.add_all([contact_1, contact_2])
    await db_session.flush()

    # صفقة المندوب 1
    deal_agent1 = Deal(
        title="صفقة المندوب الأول",
        value=Decimal("50000.00"),
        currency="SAR",
        stage=DealStage.LEAD,
        contact_id=contact_1.id,
        assigned_to_user_id=ai_agent_user.id,
    )
    # صفقة المندوب 2
    deal_agent2 = Deal(
        title="صفقة المندوب الثاني",
        value=Decimal("80000.00"),
        currency="SAR",
        stage=DealStage.LEAD,
        contact_id=contact_2.id,
        assigned_to_user_id=ai_other_agent_user.id,
    )
    # صفقة محذوفة ناعماً للمندوب 1
    deal_deleted = Deal(
        title="صفقة محذوفة ناعماً",
        value=Decimal("30000.00"),
        currency="SAR",
        stage=DealStage.LEAD,
        contact_id=contact_1.id,
        assigned_to_user_id=ai_agent_user.id,
        is_deleted=True,
    )
    db_session.add_all([deal_agent1, deal_agent2, deal_deleted])
    await db_session.commit()

    # 1. المندوب 1 يطلب تفاصيل المرحلة: يجب ألا يرى إلا صفقته فقط، واستبعاد المحذوف
    agent_deals = await analytics_service.get_stage_drilldown_deals(
        db=db_session,
        stage_name="lead",
        period="all",
        current_user=ai_agent_user,
    )
    agent_deal_titles = [d["title"] for d in agent_deals]
    assert "صفقة المندوب الأول" in agent_deal_titles
    assert "صفقة المندوب الثاني" not in agent_deal_titles
    assert "صفقة محذوفة ناعماً" not in agent_deal_titles
    # فحص التحميل المسبق للعلاقات
    assert agent_deals[0]["contact_name"] == "عميل اختبار 1"
    assert agent_deals[0]["assignee_name"] == ai_agent_user.full_name

    # 2. المدير العام يطلب تفاصيل المرحلة: يرى صفقات المندوبين معاً، مع استبعاد المحذوف
    admin_deals = await analytics_service.get_stage_drilldown_deals(
        db=db_session,
        stage_name="lead",
        period="all",
        current_user=ai_admin_user,
    )
    admin_deal_titles = [d["title"] for d in admin_deals]
    assert "صفقة المندوب الأول" in admin_deal_titles
    assert "صفقة المندوب الثاني" in admin_deal_titles
    assert "صفقة محذوفة ناعماً" not in admin_deal_titles


@pytest.mark.asyncio
async def test_tier2_analytics_executive_summary_zero_division_safety(
    db_session: AsyncSession,
    ai_admin_user: User,
):
    """التحقق من حسابات المؤشرات التنفيذية وحمايتها من أخطاء القسمة على الصفر عند فراغ البيانات."""
    # استدعاء الخدمة على فترة لا تحتوي بيانات
    empty_period_analytics = await analytics_service.get_executive_analytics(
        db=db_session,
        period="today",
        current_user=ai_admin_user,
    )
    assert empty_period_analytics is not None
    summary = empty_period_analytics["summary"]
    assert summary["win_rate"] >= 0.0
    assert summary["sla_compliance"] >= 0.0
    assert summary["total_deals"] >= 0
    assert summary["won_revenue"] >= 0.0

    # التحقق من سلامة خطوات القمع
    funnel = empty_period_analytics["funnel_steps"]
    assert len(funnel) == len(analytics_service.STAGE_ORDER)
    for step in funnel:
        assert step["conv_rate"] >= 0.0
        assert step["avg_days"] >= 0.0


# =============================================================================
# TIER 3: STRICT DOMAIN HARDENING (RULES 37-40 & FAILURE MODE 15)
# =============================================================================


def test_tier3_rule37_sensitive_action_detection():
    """التحقق من كشف الإجراءات الحساسة الثمانية وتفعيل بوابة التأكيد البشري HITL."""
    test_cases = [
        ("أريد أرشفة صفقة العميل رقم 54", "ArchiveDeal"),
        ("يرجى حذف عميل من النظام", "DeleteContact"),
        ("نود نقل ملكية حسابات العميل", "ReassignOwner"),
        ("ساعدني في اعادة تعيين كلمة المرور", "ResetPassword"),
        ("قم بتنفيذ suspend_team_member للموظف", "SuspendTeamMember"),
        ("افتح تذكرة دعم فني جديدة للعميل", "CreateTicket"),
        ("يرجى تصعيد تذكرة الدعم العاجلة", "EscalateTicket"),
        ("أضف تعليق رسمي على التذكرة #100", "AddTicketComment"),
    ]

    for query, expected_action in test_cases:
        detected = detect_sensitive_action(query)
        assert detected is not None, f"فشل كشف الإجراء الحساس في السؤال: {query}"
        assert detected["action_name"] == expected_action
        assert detected["is_confirmation_required"] is True

    # الأسئلة العادية يجب ألا تفعل بوابة التأكيد
    safe_query = "ما هي نسبة الصفقات الرابحة هذا الشهر؟"
    assert detect_sensitive_action(safe_query) is None


@pytest.mark.asyncio
async def test_tier3_rule37_confirm_action_endpoint_audit_logging(
    admin_client: AsyncClient,
    db_session: AsyncSession,
    ai_admin_user: User,
):
    """التحقق من توثيق قرارات التأكيد والإلغاء في سجل الرقابة (Audit Trail) عند استدعاء /ai/confirm-action."""
    # 1. تأكيد الإجراء الحساس (confirmed=true)
    resp_confirm = await admin_client.post(
        "/ai/confirm-action",
        data={
            "action_name": "ResetPassword",
            "confirmed": "true",
        },
    )
    assert resp_confirm.status_code == 200
    assert "تم الاعتماد" in resp_confirm.text
    assert "ResetPassword" in resp_confirm.text

    # التحقق من وجود سجل التدقيق المقابل
    audit_confirm_stmt = (
        select(AuditLog)
        .where(
            AuditLog.action == "AI_HITL_CONFIRMED",
            AuditLog.user_id == ai_admin_user.id,
        )
        .order_by(AuditLog.created_at.desc())
        .limit(1)
    )
    audit_confirm = (await db_session.execute(audit_confirm_stmt)).scalar_one_or_none()
    assert audit_confirm is not None
    assert "ResetPassword" in audit_confirm.summary

    # 2. إلغاء الإجراء الحساس (confirmed=false)
    resp_reject = await admin_client.post(
        "/ai/confirm-action",
        data={
            "action_name": "ArchiveDeal",
            "confirmed": "false",
        },
    )
    assert resp_reject.status_code == 200
    assert "تم الإلغاء" in resp_reject.text
    assert "ArchiveDeal" in resp_reject.text

    audit_reject_stmt = (
        select(AuditLog)
        .where(
            AuditLog.action == "AI_HITL_REJECTED",
            AuditLog.user_id == ai_admin_user.id,
        )
        .order_by(AuditLog.created_at.desc())
        .limit(1)
    )
    audit_reject = (await db_session.execute(audit_reject_stmt)).scalar_one_or_none()
    assert audit_reject is not None
    assert "ArchiveDeal" in audit_reject.summary


@pytest.mark.asyncio
async def test_tier3_rule40_telegram_digest_task_safe_fallback():
    """التحقق من عمل مهمة موجز الصباح اليومية بدون انهيار عند تعطل أو غياب توكن تليجرام."""
    # تنفيذ المهمة مع تعطيل تليجرام
    with patch.object(settings, "TELEGRAM_ENABLED", False):
        res = await send_daily_morning_digest_task(ctx={})
        assert res["status"] == "success"
        assert res["telegram_dispatched"] is False

    # تنفيذ المهمة مع تفعيل تليجرام ولكن مع تعذر الاتصال بالشبكة
    with (
        patch.object(settings, "TELEGRAM_ENABLED", True),
        patch.object(settings, "TELEGRAM_BOT_TOKEN", "fake_bot_token"),
        patch.object(settings, "TELEGRAM_DEFAULT_CHAT_ID", "123456789"),
        patch("httpx.AsyncClient.post", side_effect=Exception("Connection timed out")),
    ):
        res_fallback = await send_daily_morning_digest_task(ctx={})
        assert res_fallback["status"] == "success"
        assert res_fallback["telegram_dispatched"] is False


# =============================================================================
# TIER 4: UX CONTRACT, PURE SVG, ZERO EMOJIS & DOUBLE-SUBMIT PROTECTION
# =============================================================================


def test_tier4_ux_contract_pure_svg_and_zero_emojis():
    """التحقق التام من خلو قوالب وملفات AI و Analytics من أي Emoji نصي خام واعتماد Pure SVG حصراً."""
    emoji_regex = re.compile(r"[\U00010000-\U0010ffff]|[\u2600-\u27bf]")
    inspected_dirs = [
        "src/nexuscrm/templates/ai",
        "src/nexuscrm/templates/analytics",
        "src/nexuscrm/modules/ai",
        "src/nexuscrm/modules/analytics",
    ]

    for d in inspected_dirs:
        for root, _, files in os.walk(d):
            for f in files:
                if f.endswith((".html", ".py")):
                    full_p = os.path.join(root, f)
                    with open(full_p, encoding="utf-8", errors="ignore") as fp:
                        content = fp.read()
                        matches = emoji_regex.findall(content)
                        assert not matches, f"تم اكتشاف إيموجي نصي في {full_p}: {matches}"


def test_tier4_double_submit_protection():
    """التحقق من توفر حماية التكرار hx-disabled-elt في نماذج الذكاء والتحليلات."""
    review_modal_path = "src/nexuscrm/templates/ai/partials/human_review_modal.html"
    with open(review_modal_path, encoding="utf-8") as f:
        content = f.read()
        assert "hx-disabled-elt=" in content

    copilot_msg_path = "src/nexuscrm/templates/ai/partials/copilot_message.html"
    with open(copilot_msg_path, encoding="utf-8") as f:
        content = f.read()
        assert 'hx-disabled-elt="this"' in content

    extract_modal_path = "src/nexuscrm/templates/ai/partials/extract_modal.html"
    with open(extract_modal_path, encoding="utf-8") as f:
        content = f.read()
        assert "hx-disabled-elt=" in content
