# tests/integration/test_workflow_engine_100_percent.py
import sys
from datetime import UTC
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# ضمان التوافق التام مع مسارات الاستيراد المعيارية لـ NexusCRM

sys.modules.setdefault("app", sys.modules["nexuscrm"])
sys.modules.setdefault("app.modules", sys.modules["nexuscrm.modules"])
sys.modules.setdefault("app.modules.contacts", sys.modules["nexuscrm.modules.contacts"])
sys.modules.setdefault(
    "app.modules.contacts.models", sys.modules["nexuscrm.modules.contacts.models"]
)
sys.modules.setdefault("app.modules.pipeline", sys.modules["nexuscrm.modules.pipeline"])
sys.modules.setdefault(
    "app.modules.pipeline.models", sys.modules["nexuscrm.modules.pipeline.models"]
)
sys.modules.setdefault("app.modules.workflows", sys.modules["nexuscrm.modules.workflows"])
sys.modules.setdefault(
    "app.modules.workflows.models", sys.modules["nexuscrm.modules.workflows.models"]
)
sys.modules.setdefault(
    "app.modules.workflows.service", sys.modules["nexuscrm.modules.workflows.service"]
)

from app.modules.workflows.models import Workflow, WorkflowStepLog  # noqa: E402
from app.modules.workflows.service import WorkflowEngineService  # noqa: E402


@pytest.mark.asyncio
class TestWorkflowEngine100PercentAssurance:
    """حزمة التحقق الصارمة لضمان عمل محرك الـ Workflow بنسبة 100% في كافة السيناريوهات."""

    # -------------------------------------------------------------------------
    # 1. اختبار التفرع الشرطي (IF/ELSE): تنفيذ فرع True وتجاهل فرع False تماماً
    # -------------------------------------------------------------------------
    async def test_condition_node_routes_strictly_to_matching_branch(
        self, db_session: AsyncSession
    ):
        workflow_graph = {
            "drawflow": {
                "Home": {
                    "data": {
                        "1": {
                            "id": 1,
                            "name": "trigger",
                            "data": {"trigger_type": "deal.stage_changed"},
                            "inputs": {},
                            "outputs": {
                                "output_1": {"connections": [{"node": "2", "output": "input_1"}]}
                            },
                        },
                        "2": {
                            "id": 2,
                            "name": "condition",
                            "data": {"field": "deal.value", "operator": ">=", "value": "10000"},
                            "inputs": {
                                "input_1": {"connections": [{"node": "1", "input": "output_1"}]}
                            },
                            "outputs": {
                                # الفرع الموجب (True) يذهب للعقدة 3 (تحديث المرحلة لـ VIP/Won)
                                "output_1": {"connections": [{"node": "3", "output": "input_1"}]},
                                # الفرع السالب (False) يذهب للعقدة 4 (إنشاء تذكرة مراجعة)
                                "output_2": {"connections": [{"node": "4", "output": "input_1"}]},
                            },
                        },
                        "3": {
                            "id": 3,
                            "name": "log_interaction",
                            "data": {"summary": "تم تفعيل مسار كبار العملاء (High Value)"},
                            "inputs": {
                                "input_1": {"connections": [{"node": "2", "input": "output_1"}]}
                            },
                            "outputs": {},
                        },
                        "4": {
                            "id": 4,
                            "name": "log_interaction",
                            "data": {"summary": "تم تفعيل مسار الصفقات الصغيرة (Low Value)"},
                            "inputs": {
                                "input_1": {"connections": [{"node": "2", "input": "output_2"}]}
                            },
                            "outputs": {},
                        },
                    }
                }
            }
        }

        wf = Workflow(
            name="High Value Deal Router",
            trigger_type="deal.stage_changed",
            workflow_graph=workflow_graph,
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        # تشغيل المسار بصفقة قيمتها 25,000 (أكبر من 10,000 -> يجب أن تسلك الفرع 1 فقط للعقدة 3)
        context = {
            "contact": {"id": 1, "name": "شركة النور", "email": "info@noor.sa"},
            "deal": {"id": 10, "title": "رخصة سنوية", "value": 25000},
        }
        run = await WorkflowEngineService.execute_workflow(db_session, wf.id, context)

        logs = (
            await db_session.scalars(
                select(WorkflowStepLog)
                .where(WorkflowStepLog.run_id == run.id)
                .order_by(WorkflowStepLog.id)
            )
        ).all()

        executed_node_ids = [str(log.node_id) for log in logs]
        assert "1" in executed_node_ids
        assert "2" in executed_node_ids
        assert "3" in executed_node_ids  # فرع الـ True تَنفذ
        assert "4" not in executed_node_ids  # فرع الـ False لم يُنفذ مطلقاً!
        assert run.status == "completed"

    # -------------------------------------------------------------------------
    # 2. اختبار عقدة التأخير المتين (Durable Delay): التوقف عند العقدة والاستئناف لاحقاً
    # -------------------------------------------------------------------------
    async def test_durable_delay_pauses_run_and_resumes_from_next_node(
        self, db_session: AsyncSession
    ):
        workflow_graph = {
            "drawflow": {
                "Home": {
                    "data": {
                        "1": {
                            "id": 1,
                            "name": "trigger",
                            "data": {"trigger_type": "contact.created"},
                            "inputs": {},
                            "outputs": {
                                "output_1": {"connections": [{"node": "2", "output": "input_1"}]}
                            },
                        },
                        "2": {
                            "id": 2,
                            "name": "delay",
                            "data": {"delay_seconds": 7200},  # انتظار ساعتين
                            "inputs": {
                                "input_1": {"connections": [{"node": "1", "input": "output_1"}]}
                            },
                            "outputs": {
                                "output_1": {"connections": [{"node": "3", "output": "input_1"}]}
                            },
                        },
                        "3": {
                            "id": 3,
                            "name": "log_interaction",
                            "data": {"summary": "تم إرسال رسالة المتابعة بعد ساعتين"},
                            "inputs": {
                                "input_1": {"connections": [{"node": "2", "input": "output_1"}]}
                            },
                            "outputs": {},
                        },
                    }
                }
            }
        }

        wf = Workflow(
            name="Delayed Follow-up",
            trigger_type="contact.created",
            workflow_graph=workflow_graph,
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        mock_arq = AsyncMock()
        context = {"contact": {"id": 1, "name": "أحمد محمود"}}

        # المرحلة أ: التشغيل الأول يتوقف عند عقدة الـ Delay رقم 2
        run = await WorkflowEngineService.execute_workflow(
            db_session, wf.id, context, arq_redis=mock_arq
        )
        assert run.status == "waiting"
        assert str(run.current_node) == "3"  # العقدة المنتظر استئنافها بعد انتهاء المهلة
        mock_arq.enqueue_job.assert_awaited_once()

        # المرحلة ب: محاكاة استيقاظ عامل ARQ بعد ساعتين لاستئناف نفس الـ Run من العقدة 3
        from datetime import datetime, timedelta

        run.resume_at = datetime.now(UTC) - timedelta(seconds=5)
        await db_session.commit()

        resumed_run = await WorkflowEngineService.resume_delayed_workflow(
            db_session, run.id, start_node_id="3"
        )
        assert resumed_run.status == "completed"

    # -------------------------------------------------------------------------
    # 3. اختبار منع الحلقات الذاتية (Infinite Self-Trigger Loop Prevention)
    # -------------------------------------------------------------------------
    async def test_workflow_action_does_not_retrigger_infinite_loop(self, db_session: AsyncSession):
        """إذا قام مسار بتحديث مرحلة العميل، لا يجوز أن يؤدي هذا التحديث لإعادة إطلاق المسار نفسه إلى ما لا نهاية."""
        context_from_workflow = {
            "contact": {"id": 1, "stage": "qualified"},
            "_workflow_origin": True,
            "_trigger_depth": 1,
        }
        should_trigger = WorkflowEngineService.can_trigger_event(
            event_name="contact.stage_changed",
            context=context_from_workflow,
        )
        assert should_trigger is False

    # -------------------------------------------------------------------------
    # 4. اختبار تعويض المتغيرات الآمن مع القيم الفارغة (None-Safe Interpolation)
    # -------------------------------------------------------------------------
    async def test_variable_interpolation_handles_none_and_nested_jsonb_cleanly(self):
        context = {
            "contact": {
                "name": "كريم عادل",
                "company": None,  # قيمة فارغة في قاعدة البيانات
                "custom_fields": {"city": "القاهرة", "industry": "SaaS"},
            },
            "deal": {"value": Decimal("12500.50")},
        }
        template = "مرحباً {{contact.name}} من {{contact.company}} ({{contact.custom_fields.city}}) - العرض: {{deal.value}}"
        rendered = WorkflowEngineService.interpolate_context(template, context)

        assert "None" not in rendered
        assert "كريم عادل" in rendered
        assert "القاهرة" in rendered
        assert "12500.50" in rendered
