from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from nexuscrm.core.database import is_in_nested_transaction
from nexuscrm.core.repository import BaseRepository
from nexuscrm.modules.workflows.models import (
    Workflow,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowStepLog,
    WorkflowStepStatus,
    WorkflowTriggerType,
)
from nexuscrm.modules.workflows.schemas import WorkflowCreate, WorkflowFilter

_UNSET: Any = object()


async def _persist_changes(db: AsyncSession, obj: Any | None = None) -> None:
    """Safely persist changes: flush only inside nested SAVEPOINT transactions to avoid premature context closure."""
    in_nested = is_in_nested_transaction(db)
    if in_nested:
        await db.flush()
    else:
        await db.commit()
        if obj is not None:
            await db.refresh(obj)


class WorkflowRepository(BaseRepository[Workflow]):
    """
    Data repository for the workflows and automation engine.
    Manages queries for workflow templates, active execution runs, and step logs.
    """

    def __init__(self):
        super().__init__(Workflow)

    async def get_by_id(
        self,
        db: AsyncSession,
        workflow_id: int,
        include_deleted: bool = False,
    ) -> Workflow | None:
        """Fetch a workflow by ID with its creator eagerly loaded."""
        stmt = (
            select(Workflow)
            .options(selectinload(Workflow.created_by))
            .where(Workflow.id == workflow_id)
        )
        if not include_deleted:
            stmt = stmt.where(Workflow.is_deleted.is_(False))
        result = await db.execute(stmt)
        return result.scalars().first()

    async def list_active_by_trigger(
        self,
        db: AsyncSession,
        trigger_type: WorkflowTriggerType,
    ) -> Sequence[Workflow]:
        """
        Fetch all active workflows bound to a given trigger type
        for immediate execution when the event fires.
        """
        stmt = (
            select(Workflow)
            .where(
                Workflow.trigger_type == trigger_type,
                Workflow.is_active.is_(True),
                Workflow.is_deleted.is_(False),
            )
            .order_by(Workflow.created_at.asc())
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    async def search_workflows(
        self,
        db: AsyncSession,
        filters: WorkflowFilter,
    ) -> tuple[Sequence[Workflow], int]:
        """Search and filter workflows by trigger type and active status, returning items and total count."""
        stmt = select(Workflow).options(selectinload(Workflow.created_by))

        if filters.only_deleted:
            stmt = stmt.where(Workflow.is_deleted.is_(True))
        elif not filters.include_deleted:
            stmt = stmt.where(Workflow.is_deleted.is_(False))

        if filters.trigger_type:
            stmt = stmt.where(Workflow.trigger_type == filters.trigger_type)
        if filters.is_active is not None:
            stmt = stmt.where(Workflow.is_active == filters.is_active)
        if filters.search and filters.search.strip():
            search_term = f"%{filters.search.strip()}%"
            stmt = stmt.where(
                or_(
                    Workflow.name.ilike(search_term),
                    Workflow.description.ilike(search_term),
                )
            )

        # حساب الإجمالي
        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = (await db.execute(count_stmt)).scalar() or 0

        # الترقيم والترتيب
        stmt = stmt.order_by(Workflow.created_at.desc()).offset(filters.skip).limit(filters.limit)
        items = (await db.execute(stmt)).scalars().all()

        return items, total

    async def create_workflow(
        self,
        db: AsyncSession,
        data: WorkflowCreate,
        user_id: int | None = None,
    ) -> Workflow:
        """Create a new workflow record."""
        workflow = Workflow(
            name=data.name,
            description=data.description,
            trigger_type=data.trigger_type,
            trigger_config=data.trigger_config,
            workflow_graph=data.workflow_graph,
            is_active=data.is_active,
            created_by_user_id=user_id,
        )
        return await self.create(db, workflow)

    async def update_workflow(
        self,
        db: AsyncSession,
        workflow: Workflow,
        update_data: dict[str, Any],
    ) -> Workflow:
        """Update fields on an existing workflow record."""
        for field, value in update_data.items():
            if hasattr(workflow, field) and value is not None:
                setattr(workflow, field, value)
        return await self.update(db, workflow)

    async def soft_delete_workflow(
        self,
        db: AsyncSession,
        workflow: Workflow,
    ) -> None:
        """Soft-delete a workflow."""
        workflow.soft_delete()
        await db.commit()

    async def restore_workflow(
        self,
        db: AsyncSession,
        workflow: Workflow,
    ) -> Workflow:
        """Restore a soft-deleted workflow from trash."""
        workflow.restore()
        return await self.update(db, workflow)

    # -------------------------------------------------------------
    # إدارة جلسات التشغيل (Workflow Runs)
    # -------------------------------------------------------------

    async def create_run(
        self,
        db: AsyncSession,
        workflow_id: int,
        contact_id: int | None = None,
        context_data: dict[str, Any] | None = None,
        current_node_id: str | None = None,
        status: WorkflowRunStatus = WorkflowRunStatus.RUNNING,
    ) -> WorkflowRun:
        """Create a new execution run for a workflow."""
        run = WorkflowRun(
            workflow_id=workflow_id,
            contact_id=contact_id,
            status=status,
            current_node_id=current_node_id,
            context_data=context_data or {},
        )
        db.add(run)
        await _persist_changes(db, run)
        return run

    async def get_run_by_id(
        self,
        db: AsyncSession,
        run_id: int,
    ) -> WorkflowRun | None:
        """Fetch a workflow run by ID with workflow, contact, and step logs eagerly loaded."""
        stmt = (
            select(WorkflowRun)
            .options(
                selectinload(WorkflowRun.workflow),
                selectinload(WorkflowRun.contact),
                selectinload(WorkflowRun.step_logs),
            )
            .where(WorkflowRun.id == run_id)
        )
        result = await db.execute(stmt)
        return result.scalars().first()

    async def list_runs(
        self,
        db: AsyncSession,
        workflow_id: int | None = None,
        contact_id: int | None = None,
        status: WorkflowRunStatus | None = None,
        limit: int = 50,
        skip: int = 0,
    ) -> Sequence[WorkflowRun]:
        """List workflow runs filtered by workflow, contact, or status."""
        stmt = (
            select(WorkflowRun)
            .options(
                selectinload(WorkflowRun.workflow),
                selectinload(WorkflowRun.contact),
            )
            .order_by(WorkflowRun.created_at.desc())
        )
        if workflow_id:
            stmt = stmt.where(WorkflowRun.workflow_id == workflow_id)
        if contact_id:
            stmt = stmt.where(WorkflowRun.contact_id == contact_id)
        if status:
            stmt = stmt.where(WorkflowRun.status == status)

        stmt = stmt.offset(skip).limit(limit)
        result = await db.execute(stmt)
        return result.scalars().all()

    async def update_run(
        self,
        db: AsyncSession,
        run: WorkflowRun,
        status: WorkflowRunStatus | None = None,
        current_node_id: Any = _UNSET,
        context_data: dict[str, Any] | None = None,
        error_message: Any = _UNSET,
        completed: bool = False,
        resume_at: datetime | None = None,
        clear_resume_at: bool = False,
    ) -> WorkflowRun:
        """Update workflow run status, current node, context data, and resume timestamp."""
        if status is not None:
            run.status = status
        if current_node_id is not _UNSET:
            run.current_node_id = current_node_id
        if context_data is not None:
            from sqlalchemy.orm.attributes import flag_modified

            run.context_data = dict(context_data)
            flag_modified(run, "context_data")
        if error_message is not _UNSET:
            run.error_message = error_message
        if completed:
            run.completed_at = datetime.now(UTC)
        if resume_at is not None:
            run.resume_at = resume_at
        elif clear_resume_at:
            run.resume_at = None

        await _persist_changes(db, run)
        return run

    # -------------------------------------------------------------
    # سجل حركات التدقيق (Workflow Step Logs)
    # -------------------------------------------------------------

    async def log_step(
        self,
        db: AsyncSession,
        run_id: int,
        node_id: str,
        node_type: str,
        action_name: str | None,
        input_data: dict[str, Any],
        output_data: dict[str, Any],
        status: WorkflowStepStatus = WorkflowStepStatus.SUCCESS,
        error_message: str | None = None,
    ) -> WorkflowStepLog:
        """Record a step execution entry in the audit log."""
        log = WorkflowStepLog(
            workflow_run_id=run_id,
            node_id=node_id,
            node_type=node_type,
            action_name=action_name,
            input_data=input_data,
            output_data=output_data,
            status=status,
            error_message=error_message,
        )
        db.add(log)
        await _persist_changes(db, log)
        return log

    async def list_step_logs(
        self,
        db: AsyncSession,
        run_id: int,
    ) -> Sequence[WorkflowStepLog]:
        """Fetch all step execution logs for a run ordered chronologically."""
        stmt = (
            select(WorkflowStepLog)
            .where(WorkflowStepLog.workflow_run_id == run_id)
            .order_by(WorkflowStepLog.executed_at.asc(), WorkflowStepLog.id.asc())
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    async def get_first_active_id(self, db: AsyncSession) -> int | None:
        """Fetch the ID of the first non-deleted workflow to open the builder automatically."""
        stmt = (
            select(Workflow.id)
            .where(Workflow.is_deleted.is_(False))
            .order_by(Workflow.id.asc())
            .limit(1)
        )
        return (await db.execute(stmt)).scalar_one_or_none()


workflow_repository = WorkflowRepository()
