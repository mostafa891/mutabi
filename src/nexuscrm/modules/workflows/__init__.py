"""Workflows and automation engine module."""

from nexuscrm.modules.workflows.engine import (
    WorkflowExecutionEngine,
    evaluate_condition,
    interpolate_context,
    workflow_engine,
)
from nexuscrm.modules.workflows.models import (
    Workflow,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowStepLog,
    WorkflowStepStatus,
    WorkflowTriggerType,
)
from nexuscrm.modules.workflows.repository import WorkflowRepository, workflow_repository
from nexuscrm.modules.workflows.schemas import (
    WorkflowCreate,
    WorkflowFilter,
    WorkflowGraph,
    WorkflowNode,
    WorkflowRead,
    WorkflowRunCreate,
    WorkflowRunRead,
    WorkflowStepLogRead,
    WorkflowUpdate,
)
from nexuscrm.modules.workflows.service import WorkflowService, workflow_service

__all__ = [
    "Workflow",
    "WorkflowCreate",
    "WorkflowExecutionEngine",
    "WorkflowFilter",
    "WorkflowGraph",
    "WorkflowNode",
    "WorkflowRead",
    "WorkflowRepository",
    "WorkflowRun",
    "WorkflowRunCreate",
    "WorkflowRunRead",
    "WorkflowRunStatus",
    "WorkflowService",
    "WorkflowStepLog",
    "WorkflowStepLogRead",
    "WorkflowStepStatus",
    "WorkflowTriggerType",
    "WorkflowUpdate",
    "evaluate_condition",
    "interpolate_context",
    "workflow_engine",
    "workflow_repository",
    "workflow_service",
]
