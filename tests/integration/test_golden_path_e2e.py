from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.query_helpers import apply_smart_table_search
from nexuscrm.modules.ai.copilot_service import CopilotService
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.auth.team_and_profile_service import (
    ProfileSelfUpdateSchema,
    atomic_suspend_and_handover_user,
    sanitize_copilot_html,
)
from nexuscrm.modules.contacts.models import Contact
from nexuscrm.modules.contacts.schemas import normalize_phone_e164
from nexuscrm.modules.contacts.service import (
    guard_and_soft_delete_contact,
    verify_contact_access_scope,
)
from nexuscrm.modules.dashboard.service import get_scoped_dashboard_metrics
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import Ticket
from nexuscrm.modules.tickets.services.sla_engine import (
    add_business_seconds,
    apply_ticket_status_and_priority_sla,
)
from nexuscrm.modules.workflows.security_and_engine import (
    validate_dag_cycles_and_reachability,
    validate_webhook_url_ssrf_safe,
)


@pytest.mark.asyncio
async def test_nexuscrm_full_8_screen_golden_path_integration(db_session: AsyncSession) -> None:
    """
    اختبار المسار الذهبي الشامل للشاشات الثماني (Zero-Mock 8-Screen Integration Test):
    Contacts -> Pipeline -> Workflows -> Tickets -> Dashboard -> Copilot/AI -> Profile -> Team Handover.
    """
    now_utc = datetime.now(UTC)

    # -------------------------------------------------------------------------
    # 0. تجهيز المستخدمين (ADMIN + AGENT 1 + AGENT 2)
    # -------------------------------------------------------------------------
    admin_user = User(
        email="admin_gp@nexus.local",
        full_name="مدير المبيعات",
        role=UserRole.ADMIN,
        is_active=True,
        hashed_password="hashed_dummy_password",
    )
    agent_1 = User(
        email="agent1_gp@nexus.local",
        full_name="مندوب أول",
        role=UserRole.AGENT,
        is_active=True,
        hashed_password="hashed_dummy_password",
    )
    agent_2 = User(
        email="agent2_gp@nexus.local",
        full_name="موظف دعم",
        role=UserRole.AGENT,
        is_active=True,
        hashed_password="hashed_dummy_password",
    )
    db_session.add_all([admin_user, agent_1, agent_2])
    await db_session.flush()

    # -------------------------------------------------------------------------
    # 1. الشاشة 1 (/contacts): تطبيع الهاتف E.164 والبحث العربي بدون همزات
    # -------------------------------------------------------------------------
    normalized_phone = normalize_phone_e164("٠١٠١٢٣٤٥٦٧٨", default_country_code="+20")
    assert normalized_phone == "+201012345678", "فشل تطبيع الأرقام العربية الشرقية إلى صيغة E.164"

    contact = Contact(
        name="أحمد عبد الرحمن",
        company="شركة النيل للتوريدات",
        phone=normalized_phone,
        email="ahmed@nile-supply.local",
        owner_id=agent_1.id,
        is_deleted=False,
    )
    db_session.add(contact)
    await db_session.flush()

    search_stmt = select(Contact).where(
        Contact.id == contact.id,
        apply_smart_table_search("احمد", Contact.name, Contact.company, Contact.phone),
    )
    found_contact = (await db_session.execute(search_stmt)).scalar_one_or_none()
    assert found_contact is not None, "فشل البحث العربي الموحد في مطابقة 'احمد' مع 'أحمد'"

    # -------------------------------------------------------------------------
    # 2. الشاشة 2 (/pipeline): إنشاء الصفقات، فلتر الركود بـ SQL، وحارس منع الحذف
    # -------------------------------------------------------------------------
    deal_egp = Deal(
        title="توريد خوادم مركز البيانات",
        contact_id=contact.id,
        owner_id=agent_1.id,
        stage="negotiation",
        value=Decimal("150000.00"),
        currency="EGP",
        probability=80,
        stage_entered_at=now_utc - timedelta(days=2),
        is_deleted=False,
    )
    deal_usd_rotting = Deal(
        title="عقد صيانة سحابية سنوي خاص بالإدارة",
        contact_id=contact.id,
        owner_id=admin_user.id,
        stage="negotiation",
        value=Decimal("10000.00"),
        currency="USD",
        probability=80,
        stage_entered_at=now_utc - timedelta(days=25),
        is_deleted=False,
    )
    db_session.add_all([deal_egp, deal_usd_rotting])
    await db_session.flush()

    rotting_ids = (
        (
            await db_session.execute(
                select(Deal.id).where(
                    Deal.id.in_([deal_egp.id, deal_usd_rotting.id]),
                    Deal.is_rotting.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    assert deal_usd_rotting.id in rotting_ids, (
        "فشل تعبير SQL لـ Deal.is_rotting في كشف الصفقة الراكدة"
    )
    assert deal_egp.id not in rotting_ids

    with pytest.raises(HTTPException) as exc_info:
        await guard_and_soft_delete_contact(db_session, contact.id, admin_user)
    assert exc_info.value.status_code == 409, "حارس الحذف سمح بحذف عميل يمتلك صفقات نشطة!"

    # -------------------------------------------------------------------------
    # 3. الشاشة 3 (/workflows): فحص DAG (حلقات + عقد معزولة) وحارس SSRF وتشغيل تجريبي
    # -------------------------------------------------------------------------
    bad_nodes = {
        "n1": {"type": "trigger"},
        "n2": {"type": "action"},
        "n3_orphan": {"type": "action"},
    }
    bad_adj = {"n1": ["n2"], "n2": [], "n3_orphan": []}
    dag_errors = validate_dag_cycles_and_reachability(bad_nodes, bad_adj)
    assert any("معزولة" in err for err in dag_errors)

    with pytest.raises(HTTPException) as ssrf_exc:
        validate_webhook_url_ssrf_safe("http://127.0.0.1:8000/internal")
    assert ssrf_exc.value.status_code == 403

    from nexuscrm.modules.workflows.models import Workflow, WorkflowTriggerType
    from nexuscrm.modules.workflows.service import workflow_service

    test_wf = Workflow(
        name="مسار فحص التكامل الذهبي",
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        workflow_graph={
            "nodes": [
                {"id": "node_1", "type": "trigger", "config": {}},
                {
                    "id": "node_2",
                    "type": "action",
                    "config": {
                        "action": "send_whatsapp",
                        "phone": "0501112233",
                        "message": "مرحبا",
                    },
                },
            ],
            "connections": [
                {"from": "node_1", "to": "node_2", "output_index": 0, "input_index": 0}
            ],
        },
        is_active=True,
        created_by_user_id=admin_user.id,
    )
    db_session.add(test_wf)
    await db_session.flush()

    test_run_res = await workflow_service.trigger_test_run(
        db_session, test_wf.id, initiated_by=admin_user.full_name
    )
    assert test_run_res is not None
    assert len(test_run_res[2]) >= 1, "فشل تسجيل خطوات المسار التجريبي"

    # -------------------------------------------------------------------------
    # 4. الشاشة 4 (/tickets): الفوز بالصفقة، تذكرة SLA، والقراءة المشتقة
    # -------------------------------------------------------------------------
    deal_egp.stage = "won"
    deal_egp.updated_at = now_utc

    initial_sla_due = add_business_seconds(now_utc, 4 * 3600)
    fulfillment_ticket = Ticket(
        title="تسليم وتركيب خوادم مركز البيانات",
        description="تم الفوز بالصفقة — يرجى البدء في إجراءات التركيب",
        contact_id=contact.id,
        assigned_to_id=agent_2.id,
        status="open",
        priority="urgent",
        created_at=now_utc,
        sla_due_at=initial_sla_due,
        total_paused_seconds=0,
        is_sla_breached=False,
        is_deleted=False,
    )
    db_session.add(fulfillment_ticket)
    await db_session.flush()

    # الموظف agent_2 يقرأ العميل بحكم التذكرة المشتركة، لكن يُمنع من تعديل بياناته الأساسية
    await verify_contact_access_scope(db_session, contact, agent_2, require_write=False)
    with pytest.raises(HTTPException) as write_exc:
        await verify_contact_access_scope(db_session, contact, agent_2, require_write=True)
    assert write_exc.value.status_code == 403

    pause_start = datetime(2026, 11, 8, 10, 0, tzinfo=UTC)
    apply_ticket_status_and_priority_sla(
        fulfillment_ticket, "pending", "urgent", now_utc=pause_start
    )
    resume_time = pause_start + timedelta(hours=1)
    apply_ticket_status_and_priority_sla(fulfillment_ticket, "open", "urgent", now_utc=resume_time)
    assert fulfillment_ticket.total_paused_seconds == 3600

    # -------------------------------------------------------------------------
    # 5. الشاشة 5 (/dashboard): فصل العملات، التلاشي الأسّي، وعزل المندوب
    # -------------------------------------------------------------------------
    admin_metrics = await get_scoped_dashboard_metrics(db_session, admin_user)
    assert "EGP" in admin_metrics["won_month_by_currency"]
    assert "USD" in admin_metrics["pipeline_by_currency"]
    assert Decimal("0.00") < admin_metrics["forecast_by_currency"]["USD"] < Decimal("8000.00")

    agent_metrics = await get_scoped_dashboard_metrics(db_session, agent_1)
    assert "USD" not in agent_metrics["pipeline_by_currency"]

    # -------------------------------------------------------------------------
    # 6. الشاشة 6 (/ai & /copilot): تطهير XSS وعزل صفقات المندوب في الـ RAG
    # -------------------------------------------------------------------------
    dirty_llm_output = (
        '<p>رد آمن</p><script> fetch("http://evil.local") </script><img src=x onerror="alert(1)">'
    )
    clean_html = sanitize_copilot_html(dirty_llm_output)
    assert "<script" not in clean_html.lower()
    assert "onerror" not in clean_html.lower()
    assert "<p>رد آمن</p>" in clean_html

    copilot = CopilotService(db_session)
    # المندوب agent_1 يسأل عن صفقة صيانة سحابية (المملوكة للمدير admin_user)، فيجب ألا تتسرب له!
    copilot_res = await copilot.ask_copilot("صفقة عقد صيانة سحابية", agent_1)
    leaked_ids = [d.id for d in copilot_res.deals]
    assert deal_usd_rotting.id not in leaked_ids, (
        "ثغرة RAG: تسربت صفقة المدير الخاصة إلى المندوب عبر Copilot!"
    )

    # -------------------------------------------------------------------------
    # 7. الشاشة 8 (/profile): منع تصعيد الصلاحيات الذاتي (Mass-Assignment Guard)
    # -------------------------------------------------------------------------
    valid_profile = ProfileSelfUpdateSchema(
        full_name="مندوب أول محدث",
        phone="+201099887766",
        timezone="Africa/Cairo",
        telegram_chat_id="123456789",
    )
    assert valid_profile.telegram_chat_id == "123456789"

    # محاولة حقن حقل role="ROOT" أو monthly_quota داخل تحديث البروفايل يجب أن تُرفض فوراً
    with pytest.raises(ValidationError):
        ProfileSelfUpdateSchema.model_validate(
            {
                "full_name": "مخترق",
                "role": "ROOT",
                "is_active": True,
            }
        )

    # -------------------------------------------------------------------------
    # 8. الشاشة 7 (/team): حارس إخلاء الطرف ونقل العهدة الذري عند إيقاف موظف
    # -------------------------------------------------------------------------
    # أ. منع المدير من تعطيل حسابه الشخصي
    with pytest.raises(HTTPException) as self_suspend_exc:
        await atomic_suspend_and_handover_user(db_session, admin_user, admin_user.id)
    assert self_suspend_exc.value.status_code == 400

    # ب. منع إيقاف الموظف agent_2 بدون تحديد بديل لأن في عهدته تذكرة مفتوحة (fulfillment_ticket)
    with pytest.raises(HTTPException) as orphan_workload_exc:
        await atomic_suspend_and_handover_user(
            db_session,
            actor=admin_user,
            target_user_id=agent_2.id,
            reassign_to_user_id=None,
        )
    assert orphan_workload_exc.value.status_code == 409, (
        "سمح النظام بتعطيل موظف وفي عهدته تذكرة مفتوحة بدون نقل العهدة لموظف بديل!"
    )

    # ج. الإيقاف الذري السليم مع نقل العهدة إلى agent_1 ورفع إصدار التوكن لطرد الجلسة
    old_token_ver = int(getattr(agent_2, "token_version", 1) or 1)
    handover_summary = await atomic_suspend_and_handover_user(
        db_session,
        actor=admin_user,
        target_user_id=agent_2.id,
        reassign_to_user_id=agent_1.id,
    )
    await db_session.flush()
    await db_session.refresh(fulfillment_ticket)
    await db_session.refresh(agent_2)

    assert handover_summary["transferred_tickets"] >= 1
    assert fulfillment_ticket.assigned_to_id == agent_1.id, (
        "فشل نقل التذكرة المفتوحة للموظف البديل!"
    )
    assert agent_2.is_active is False, "لم يتم تعطيل حساب الموظف بعد نقل العهدة!"
    if hasattr(agent_2, "token_version"):
        assert agent_2.token_version == old_token_ver + 1, (
            "لم يتم رفع token_version لإبطال كوكي الموظف الموقوف!"
        )
