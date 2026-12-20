from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from nexuscrm.modules.workflows.models import (
    WorkflowRunStatus,
    WorkflowStepStatus,
    WorkflowTriggerType,
)


class WorkflowNode(BaseModel):
    """Schema for a single node in a workflow graph (Drawflow node)."""

    id: str = Field(..., description="معرف فريد للعقدة مثل node_1 أو delay_30m")
    type: str = Field(
        ...,
        description="نوع العقدة: trigger, action, condition, delay",
    )
    name: str | None = Field(default=None, description="اسم توضيحي للعقدة")
    config: dict[str, Any] = Field(
        default_factory=dict,
        description="إعدادات العقدة مثل مدة التأخير أو قالب الرسالة أو معايير الشرط",
    )
    next: str | None = Field(
        default=None,
        description="معرف العقدة التالية في المسار التسلسلي",
    )
    on_true: str | None = Field(
        default=None,
        description="معرف العقدة التالية في حال تحقق الشرط (True branch)",
    )
    on_false: str | None = Field(
        default=None,
        description="معرف العقدة التالية في حال عدم تحقق الشرط (False branch)",
    )


class WorkflowGraph(BaseModel):
    """Schema representing the complete workflow graph topology."""

    nodes: list[WorkflowNode] = Field(
        default_factory=list,
        description="قائمة بجميع العقد المكونة للمسار والروابط بينها",
    )


class WorkflowBase(BaseModel):
    """Base fields shared across workflow schemas."""

    name: str = Field(
        ...,
        min_length=2,
        max_length=150,
        description="اسم المسار",
    )
    description: str | None = Field(
        default=None,
        description="وصف تفصيلي للمسار",
    )
    trigger_type: WorkflowTriggerType = Field(
        ...,
        description="نوع الحدث المشغل للمسار",
    )
    trigger_config: dict[str, Any] = Field(
        default_factory=dict,
        description="شروط وفلاتر تفعيل المشغل",
    )
    workflow_graph: dict[str, Any] = Field(
        default_factory=dict,
        description="المخطط الشبكي للعقد والروابط",
    )
    is_active: bool = Field(
        default=True,
        description="حالة تفعيل المسار",
    )


class WorkflowCreate(WorkflowBase):
    """Schema for creating a new workflow."""

    pass


class WorkflowUpdate(BaseModel):
    """Schema for partially updating an existing workflow."""

    name: str | None = Field(default=None, min_length=2, max_length=150)
    description: str | None = None
    trigger_type: WorkflowTriggerType | None = None
    trigger_config: dict[str, Any] | None = None
    workflow_graph: dict[str, Any] | None = None
    is_active: bool | None = None


class WorkflowGraphUpdate(BaseModel):
    """Schema for updating the workflow node and edge graph from the visual builder."""

    workflow_graph: dict[str, Any] = Field(
        ...,
        description="كائن JSON يحتوي على مصفوفة nodes بالروابط والإعدادات",
    )


class WorkflowRead(WorkflowBase):
    """Response schema for reading a workflow."""

    id: int
    created_by_user_id: int | None = None
    is_deleted: bool
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


class WorkflowFilter(BaseModel):
    """Search and filtering options for querying workflows."""

    search: str | None = None
    trigger_type: WorkflowTriggerType | None = None
    is_active: bool | None = None
    only_deleted: bool = False
    include_deleted: bool = False
    limit: int = Field(default=50, ge=1, le=200)
    skip: int = Field(default=0, ge=0)


class WorkflowRunCreate(BaseModel):
    """Schema for starting a new workflow run."""

    workflow_id: int
    contact_id: int | None = None
    context_data: dict[str, Any] = Field(default_factory=dict)


class WorkflowRunRead(BaseModel):
    """Response schema for reading a workflow execution run."""

    id: int
    workflow_id: int
    contact_id: int | None = None
    status: WorkflowRunStatus
    current_node_id: str | None = None
    context_data: dict[str, Any] = Field(default_factory=dict)
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


class WorkflowStepLogRead(BaseModel):
    """Response schema for reading a workflow step execution log."""

    id: int
    workflow_run_id: int
    node_id: str
    node_type: str
    action_name: str | None = None
    input_data: dict[str, Any] = Field(default_factory=dict)
    output_data: dict[str, Any] = Field(default_factory=dict)
    status: WorkflowStepStatus
    error_message: str | None = None
    executed_at: datetime

    model_config = ConfigDict(from_attributes=True)
