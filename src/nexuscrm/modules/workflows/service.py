import logging
from collections.abc import Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.modules.contacts.repository import contact_repository
from nexuscrm.modules.workflows.engine import (
    evaluate_condition,
    workflow_engine,
)
from nexuscrm.modules.workflows.models import (
    Workflow,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowStepLog,
    WorkflowTriggerType,
)
from nexuscrm.modules.workflows.repository import (
    WorkflowRepository,
    workflow_repository,
)
from nexuscrm.modules.workflows.schemas import (
    WorkflowCreate,
    WorkflowFilter,
    WorkflowUpdate,
)

logger = logging.getLogger(__name__)


class WorkflowService:
    """
    Workflow service layer coordinating the repository, execution engine, and event dispatcher.
    """

    def __init__(self, repository: WorkflowRepository = workflow_repository):
        self.repo = repository

    async def get_workflow(
        self,
        db: AsyncSession,
        workflow_id: int,
        include_deleted: bool = False,
    ) -> Workflow | None:
        """Fetch a workflow by ID."""
        return await self.repo.get_by_id(db, workflow_id, include_deleted=include_deleted)

    async def list_workflows(
        self,
        db: AsyncSession,
        filters: WorkflowFilter,
    ) -> tuple[list[Workflow], int]:
        """List and search workflows with pagination and filtering support."""
        items, total = await self.repo.search_workflows(db, filters)
        return list(items), total

    async def create_workflow(
        self,
        db: AsyncSession,
        data: WorkflowCreate,
        user_id: int | None = None,
    ) -> Workflow:
        """Create a new workflow after validating the graph payload."""
        # التحقق من أن المخطط الشبكي يحتوي على عقد صالحة
        graph = data.workflow_graph
        if not isinstance(graph, dict):
            raise ValueError("مخطط المسار يجب أن يكون كائن JSON صالح.")

        return await self.repo.create_workflow(db, data, user_id=user_id)

    async def update_workflow(
        self,
        db: AsyncSession,
        workflow_id: int,
        data: WorkflowUpdate,
    ) -> Workflow | None:
        """Update an existing workflow."""
        workflow = await self.repo.get_by_id(db, workflow_id)
        if not workflow:
            return None

        update_data = data.model_dump(exclude_unset=True)
        return await self.repo.update_workflow(db, workflow, update_data)

    async def delete_workflow(
        self,
        db: AsyncSession,
        workflow_id: int,
    ) -> bool:
        """Soft-delete a workflow."""
        workflow = await self.repo.get_by_id(db, workflow_id)
        if not workflow:
            return False
        await self.repo.soft_delete_workflow(db, workflow)
        return True

    async def restore_workflow(
        self,
        db: AsyncSession,
        workflow_id: int,
    ) -> Workflow | None:
        """Restore a soft-deleted workflow from trash."""
        workflow = await self.repo.get_by_id(db, workflow_id, include_deleted=True)
        if not workflow or not workflow.is_deleted:
            return None
        return await self.repo.restore_workflow(db, workflow)

    async def toggle_active_status(
        self,
        db: AsyncSession,
        workflow_id: int,
    ) -> Workflow | None:
        """Toggle a workflow's active state (enabled/disabled)."""
        workflow = await self.repo.get_by_id(db, workflow_id)
        if not workflow:
            return None
        return await self.repo.update_workflow(db, workflow, {"is_active": not workflow.is_active})

    # -------------------------------------------------------------
    # موزع الأحداث وتشغيل المسارات (Event Dispatcher)
    # -------------------------------------------------------------

    async def dispatch_event(
        self,
        db: AsyncSession,
        trigger_type: WorkflowTriggerType,
        payload: dict[str, Any],
        contact_id: int | None = None,
        redis_pool: Any = None,
    ) -> list[WorkflowRun]:
        """
        Central event dispatcher invoked when a domain event occurs:
        1. Enforces the cascade depth cap (_automation_depth < 3) as a ping-pong loop guard.
        2. Finds active workflows matching the trigger and skips any already executed in this chain.
        3. Evaluates optional trigger filters (trigger_config).
        4. Opens a WorkflowRun with accumulated loop-guard context.
        5. Executes immediately or enqueues onto the Redis ARQ pool.
        """
        MAX_AUTOMATION_DEPTH = 3
        current_depth = int(payload.get("_automation_depth", 0))
        if current_depth >= MAX_AUTOMATION_DEPTH:
            logger.warning(
                "تم إيقاف تشغيل المسارات التلقائية لتجاوز الحد الأقصى للعمق المترابط (_automation_depth=%s >= %s) لمنع الحلقات المتداخلة (Cross-Workflow Ping-Pong Guard).",
                current_depth,
                MAX_AUTOMATION_DEPTH,
            )
            return []

        executed_workflow_ids = set(payload.get("_executed_workflow_ids") or [])

        active_workflows = await self.repo.list_active_by_trigger(db, trigger_type)
        started_runs: list[WorkflowRun] = []

        if not active_workflows:
            logger.debug("لا توجد مسارات نشطة للحدث: %s", trigger_type.value)
            return started_runs

        for wf in active_workflows:
            # حماية منع الحلقات المتداخلة (Ping-Pong Loop Guard): منع إعادة تشغيل نفس المسار في نفس السلسلة السببية
            if wf.id in executed_workflow_ids:
                logger.warning(
                    "تم تخطي المسار [id=%s, name='%s'] لمنع الدوران التكراري العكسي (Re-entrant Workflow Ping-Pong).",
                    wf.id,
                    wf.name,
                )
                continue

            # فحص فلتر المشغل إن وجد في إعدادات المسار
            if wf.trigger_config:
                if not self._matches_trigger_filter(wf.trigger_config, payload):
                    logger.debug(
                        "تم تخطي المسار [%s] لعدم تطابق شروط المشغل مع الحدث.",
                        wf.name,
                    )
                    continue

            # إعداد سياق التشغيل مع تتبع العمق وقائمة المسارات المنفذة في هذه السلسلة
            run_context = dict(payload)
            run_context["_automation_depth"] = current_depth + 1
            run_context["_executed_workflow_ids"] = list(executed_workflow_ids | {wf.id})

            # إنشاء جلسة تشغيل جديدة
            run = await self.repo.create_run(
                db,
                workflow_id=wf.id,
                contact_id=contact_id,
                context_data=run_context,
            )

            # التنفيذ: إذا وُجد redis_pool يتم الإرسال للخلفية، وإلا يُنفذ مباشرة
            if redis_pool:
                await redis_pool.enqueue_job("execute_workflow_run_task", run.id)
                logger.info("تم إرسال تشغيل المسار [run_id=%s] إلى طابور Redis.", run.id)
            else:
                await workflow_engine.execute_run(db, run.id, redis_pool=None)

            started_runs.append(run)

        return started_runs

    def _matches_trigger_filter(
        self,
        trigger_config: dict[str, Any],
        payload: dict[str, Any],
    ) -> bool:
        """
        Check whether an event payload satisfies the trigger filter conditions.
        Supports simple key-value dictionary matching as well as advanced condition operators.
        """
        if "field" in trigger_config and "operator" in trigger_config:
            return evaluate_condition(trigger_config, payload)

        # مطابقة مفاتيح وقيم القاموس
        for key, expected_value in trigger_config.items():
            actual_value = payload.get(key)
            if actual_value != expected_value:
                return False
        return True

    async def execute_run_now(
        self,
        db: AsyncSession,
        run_id: int,
        redis_pool: Any = None,
    ) -> WorkflowRun | None:
        """Execute a specific workflow run immediately."""
        return await workflow_engine.execute_run(db, run_id, redis_pool=redis_pool)

    async def trigger_test_run(
        self,
        db: AsyncSession,
        workflow_id: int,
        initiated_by: str = "مدير النظام",
    ) -> tuple[Workflow, WorkflowRun, list[WorkflowStepLog]] | None:
        """
        Run a live test execution of a workflow using a sample payload:
        - Fetches the first active contact via ContactRepository for realistic context.
        - Creates a WorkflowRun in test mode.
        - Executes the graph via the engine and returns the workflow, run, and step logs.
        """
        workflow = await self.repo.get_by_id(db, workflow_id)
        if not workflow:
            return None

        # استرجاع عميل نشط عبر مستودع العملاء وفق مبادئ المعمارية النظيفة
        active_contacts = await contact_repository.list_all(db, limit=1)
        sample_contact = active_contacts[0] if active_contacts else None

        sample_context = {
            "test_mode": True,
            "initiated_by": initiated_by,
            "contact": {
                "name": sample_contact.name if sample_contact else "عميل تجريبي",
                "email": sample_contact.email if sample_contact else "test@example.com",
                "phone": sample_contact.phone if sample_contact else "+966500000000",
                "stage": sample_contact.stage.value if sample_contact else "lead",
            },
            "order": {"total": 750, "items": 2},
        }

        run = await self.repo.create_run(
            db,
            workflow_id=workflow.id,
            contact_id=sample_contact.id if sample_contact else None,
            context_data=sample_context,
        )

        executed_run = await workflow_engine.execute_run(db, run.id)
        step_logs = await self.repo.list_step_logs(db, run.id)
        return workflow, executed_run or run, list(step_logs)

    async def list_runs(
        self,
        db: AsyncSession,
        workflow_id: int | None = None,
        contact_id: int | None = None,
        status: WorkflowRunStatus | None = None,
        limit: int = 50,
        skip: int = 0,
    ) -> Sequence[WorkflowRun]:
        """List workflow execution runs."""
        return await self.repo.list_runs(
            db,
            workflow_id=workflow_id,
            contact_id=contact_id,
            status=status,
            limit=limit,
            skip=skip,
        )

    async def get_run_by_id(
        self,
        db: AsyncSession,
        run_id: int,
    ) -> WorkflowRun | None:
        """Fetch workflow run details by ID."""
        return await self.repo.get_run_by_id(db, run_id)

    async def list_step_logs(
        self,
        db: AsyncSession,
        run_id: int,
    ) -> Sequence[WorkflowStepLog]:
        """Fetch executed step logs for a workflow run."""
        return await self.repo.list_step_logs(db, run_id)

    async def get_first_workflow_id(self, db: AsyncSession) -> int | None:
        """Fetch the ID of the first non-deleted workflow."""
        return await self.repo.get_first_active_id(db)


workflow_service = WorkflowService()


class WorkflowEngineService:
    """
    Unified workflow engine service exposing programmatic helpers
    for execution, resumption, event loop guards, and run retries.
    """

    @staticmethod
    def can_trigger_event(event_name: str, context: dict[str, Any]) -> bool:
        """
        Guard against cross-workflow infinite loops.
        Blocks automatic triggering if the context originated from another workflow (_workflow_origin or _trigger_depth >= 1).
        """
        if context.get("_workflow_origin") is True:
            return False
        if context.get("_trigger_depth", 0) >= 1:
            return False
        return True

    @staticmethod
    def interpolate_context(template: str, context: dict[str, Any]) -> str:
        """Safely interpolate context variables via the execution engine helper."""
        from nexuscrm.modules.workflows.engine import interpolate_context

        return interpolate_context(template, context)

    @classmethod
    async def execute_workflow(
        cls,
        db: AsyncSession,
        workflow_id: int,
        context: dict[str, Any],
        contact_id: int | None = None,
        arq_redis: Any = None,
    ) -> WorkflowRun:
        """
        Execute a workflow immediately with a given payload and context, optionally passing arq_redis for durable scheduling.
        """
        exec_context = dict(context)
        exec_context.setdefault("_workflow_origin", True)

        run = await workflow_repository.create_run(
            db,
            workflow_id=workflow_id,
            contact_id=contact_id,
            context_data=exec_context,
        )
        res = await workflow_engine.execute_run(db, run.id, redis_pool=arq_redis)
        return res or run

    @classmethod
    async def resume_delayed_workflow(
        cls,
        db: AsyncSession,
        run_id: int,
        start_node_id: str | None = None,
        arq_redis: Any = None,
    ) -> WorkflowRun:
        """Resume a waiting workflow run from the specified node."""
        return await workflow_engine.resume_delayed_workflow(
            db, run_id=run_id, start_node_id=start_node_id, redis_pool=arq_redis
        )

    @classmethod
    async def retry_failed_run(
        cls,
        db: AsyncSession,
        run_id: int,
        arq_redis: Any = None,
    ) -> WorkflowRun:
        """Retry a failed workflow run from its failed node without repeating earlier steps."""
        return await workflow_engine.retry_failed_run(db, run_id=run_id, redis_pool=arq_redis)
