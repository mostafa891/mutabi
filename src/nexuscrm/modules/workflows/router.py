import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import get_current_user, require_admin
from nexuscrm.core.i18n import LocalizedDict
from nexuscrm.core.templates import templates
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.workflows.models import (
    WorkflowRunStatus,
    WorkflowStepStatus,
    WorkflowTriggerType,
)
from nexuscrm.modules.workflows.schemas import (
    WorkflowCreate,
    WorkflowFilter,
    WorkflowGraphUpdate,
    WorkflowUpdate,
)
from nexuscrm.modules.workflows.service import workflow_service
from nexuscrm.modules.workflows.validator import WorkflowGraphValidator

router = APIRouter(prefix="/workflows", tags=["Workflows & Automations"])

TRIGGER_METADATA = {
    WorkflowTriggerType.CONTACT_CREATED: LocalizedDict(
        key_mappings={
            "label": "trigger_contact_created_label",
            "description": "trigger_contact_created_desc",
        },
        defaults={
            "label": "إنشاء عميل جديد",
            "badge_class": "badge-primary badge-outline",
            "description": "يعمل فور تسجيل جهة اتصال جديدة في النظام",
        },
    ),
    WorkflowTriggerType.CONTACT_STAGE_CHANGED: LocalizedDict(
        key_mappings={
            "label": "trigger_contact_stage_changed_label",
            "description": "trigger_contact_stage_changed_desc",
        },
        defaults={
            "label": "تغيير مرحلة العميل",
            "badge_class": "badge-secondary badge-outline",
            "description": "يعمل عند انتقال العميل لمرحلة جديدة في خط المبيعات",
        },
    ),
    WorkflowTriggerType.DEAL_STAGE_CHANGED: LocalizedDict(
        key_mappings={
            "label": "trigger_deal_stage_changed_label",
            "description": "trigger_deal_stage_changed_desc",
        },
        defaults={
            "label": "تغيير مرحلة الصفقة",
            "badge_class": "badge-accent badge-outline",
            "description": "يعمل عند الفوز أو الخسارة في صفقة مبيعات",
        },
    ),
    WorkflowTriggerType.TICKET_CREATED: LocalizedDict(
        key_mappings={
            "label": "trigger_ticket_created_label",
            "description": "trigger_ticket_created_desc",
        },
        defaults={
            "label": "فتح تذكرة دعم",
            "badge_class": "badge-info badge-outline",
            "description": "يعمل فور تسجيل تذكرة شكوى أو طلب مساعدة",
        },
    ),
    WorkflowTriggerType.TICKET_SLA_BREACHED: LocalizedDict(
        key_mappings={
            "label": "trigger_ticket_sla_breached_label",
            "description": "trigger_ticket_sla_breached_desc",
        },
        defaults={
            "label": "خرق موعد الـ SLA",
            "badge_class": "badge-error badge-outline",
            "description": "يعمل عند تجاوز مهلة الاستجابة أو الحل للتذكرة",
        },
    ),
    WorkflowTriggerType.WEBHOOK_RECEIVED: LocalizedDict(
        key_mappings={
            "label": "trigger_webhook_received_label",
            "description": "trigger_webhook_received_desc",
        },
        defaults={
            "label": "إشارة Webhook خارجية",
            "badge_class": "badge-warning badge-outline",
            "description": "يعمل عند استقبال إشارة من متجر إلكتروني (سلة، زد، شوبيفاي)",
        },
    ),
    WorkflowTriggerType.SCHEDULED_CRON: LocalizedDict(
        key_mappings={
            "label": "trigger_scheduled_cron_label",
            "description": "trigger_scheduled_cron_desc",
        },
        defaults={
            "label": "جدولة زمنية دورية",
            "badge_class": "badge-neutral badge-outline",
            "description": "يعمل دورياً في مواعيد محددة لفحص العملاء الخاملين",
        },
    ),
    WorkflowTriggerType.MANUAL: LocalizedDict(
        key_mappings={"label": "trigger_manual_label", "description": "trigger_manual_desc"},
        defaults={
            "label": "تشغيل يدوي",
            "badge_class": "badge-ghost",
            "description": "يتم إطلاقه بطلب مباشر من موظف النظام",
        },
    ),
}


@router.get("")
async def list_workflows(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    search: Annotated[str | None, Query()] = None,
    trigger_type: Annotated[str | None, Query(alias="trigger")] = None,
    is_active: Annotated[bool | None, Query()] = None,
    view_deleted: Annotated[bool, Query()] = False,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    """List workflows with filtering, search, and execution run statistics."""
    trigger_enum = None
    if trigger_type:
        try:
            trigger_enum = WorkflowTriggerType(trigger_type)
        except ValueError:
            pass

    skip = (page - 1) * limit
    filter_obj = WorkflowFilter(
        search=search,
        trigger_type=trigger_enum,
        is_active=is_active,
        only_deleted=view_deleted,
        limit=limit,
        skip=skip,
    )

    workflows, total_count = await workflow_service.list_workflows(db, filter_obj)
    total_pages = max(1, (total_count + limit - 1) // limit)

    # حساب إحصائيات سريعة للـ KPIs والتبويبات
    all_active_filters = WorkflowFilter(only_deleted=False, is_active=True, limit=1)
    _, total_active = await workflow_service.list_workflows(db, all_active_filters)

    trash_filters = WorkflowFilter(only_deleted=True, limit=1)
    _, total_deleted = await workflow_service.list_workflows(db, trash_filters)

    recent_runs = await workflow_service.list_runs(db, limit=10)

    context = {
        "request": request,
        "current_user": current_user,
        "workflows": workflows,
        "total_count": total_count,
        "total_active": total_active,
        "total_deleted": total_deleted,
        "recent_runs": recent_runs,
        "page": page,
        "limit": limit,
        "total_pages": total_pages,
        "view_deleted": view_deleted,
        "search": search or "",
        "current_trigger": trigger_type or "",
        "trigger_metadata": TRIGGER_METADATA,
        "trigger_types": list(WorkflowTriggerType),
    }

    # دعم استبدال الجدول الجزئي بـ HTMX
    if request.headers.get("HX-Request") and not request.headers.get("HX-Boosted"):
        return templates.TemplateResponse(
            request=request,
            name="workflows/partials/workflow_table.html",
            context=context,
        )

    return templates.TemplateResponse(
        request=request,
        name="workflows/list.html",
        context=context,
    )


@router.get("/new")
async def new_workflow_modal(
    request: Request,
    current_user: Annotated[User, Depends(require_admin)],
):
    """Render the new workflow creation modal with pre-built templates (admin-only)."""
    return templates.TemplateResponse(
        request=request,
        name="workflows/partials/workflow_modal.html",
        context={
            "current_user": current_user,
            "workflow": None,
            "trigger_types": list(WorkflowTriggerType),
            "trigger_metadata": TRIGGER_METADATA,
        },
    )


@router.post("")
async def create_workflow(
    request: Request,
    current_user: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Create a new workflow from form submission or JSON graph payload."""
    form = await request.form()
    name = str(form.get("name", "")).strip()
    description = str(form.get("description", "")).strip() or None
    trigger_type_str = str(form.get("trigger_type", "contact.created"))
    graph_json_str = str(form.get("workflow_graph", "")).strip()

    if not name or len(name) < 2:
        return templates.TemplateResponse(
            request=request,
            name="components/alert.html",
            context={"error": "اسم مسار العمل مطلوب ويجب ألا يقل عن حرفين."},
            status_code=status.HTTP_400_BAD_REQUEST,
            headers={"HX-Retarget": "#workflow-modal-alert", "HX-Reswap": "innerHTML"},
        )

    try:
        trigger_enum = WorkflowTriggerType(trigger_type_str)
    except ValueError:
        return templates.TemplateResponse(
            request=request,
            name="components/alert.html",
            context={"error": f"نوع المشغل غير صالح: {trigger_type_str}"},
            status_code=status.HTTP_400_BAD_REQUEST,
            headers={"HX-Retarget": "#workflow-modal-alert", "HX-Reswap": "innerHTML"},
        )

    # فحص كائن المخطط الشبكي والتحقق من صحة DAG قبل الإنشاء
    if graph_json_str:
        try:
            workflow_graph = json.loads(graph_json_str)
        except json.JSONDecodeError:
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"error": "صيغة المخطط الشبكي JSON غير صالحة."},
                status_code=status.HTTP_400_BAD_REQUEST,
                headers={"HX-Retarget": "#workflow-modal-alert", "HX-Reswap": "innerHTML"},
            )
        if not isinstance(workflow_graph, dict):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"error": "صيغة المخطط الشبكي JSON غير صالحة."},
                status_code=status.HTTP_400_BAD_REQUEST,
                headers={"HX-Retarget": "#workflow-modal-alert", "HX-Reswap": "innerHTML"},
            )
        raw_nodes = workflow_graph.get("nodes")
        graph_to_validate = workflow_graph
        if (
            isinstance(raw_nodes, list)
            and raw_nodes
            and all(isinstance(n, dict) for n in raw_nodes)
            and not any(n.get("type") == "trigger" for n in raw_nodes)
        ):
            first_id = str(raw_nodes[0].get("id", "")).strip()
            graph_to_validate = {
                **workflow_graph,
                "nodes": [
                    {
                        "id": "__synthetic_trigger__",
                        "type": "trigger",
                        "next": first_id or None,
                    },
                    *raw_nodes,
                ],
            }
        is_valid, validation_errors = WorkflowGraphValidator.validate(graph_to_validate)
        if not is_valid:
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"error": " | ".join(validation_errors)},
                status_code=status.HTTP_400_BAD_REQUEST,
                headers={"HX-Retarget": "#workflow-modal-alert", "HX-Reswap": "innerHTML"},
            )
    else:
        # مخطط افتراضي أولي
        workflow_graph = {
            "nodes": [
                {
                    "id": "node_trigger",
                    "type": "trigger",
                    "name": "بداية المسار",
                    "config": {},
                    "next": None,
                }
            ]
        }

    create_data = WorkflowCreate(
        name=name,
        description=description,
        trigger_type=trigger_enum,
        workflow_graph=workflow_graph,
        is_active=False,
    )

    new_workflow = await workflow_service.create_workflow(db, create_data, user_id=current_user.id)
    await audit_service.log_event(
        db=db,
        action="WORKFLOW_CREATED",
        entity_type="workflow",
        entity_id=new_workflow.id,
        actor=current_user,
        summary=f"تم إنشاء مسار العمل '{new_workflow.name}'",
        request=request,
    )
    await db.commit()

    # UX: فتح لوحة الرسم فور الإنشاء بدل ترك المستخدم في قائمة المسارات
    # (قاعدة No Dead Ends + NN/g #3 User Control — المستخدم يرى ما أنشأه مباشرة)
    if request.headers.get("HX-Request"):
        return Response(
            status_code=status.HTTP_204_NO_CONTENT,
            headers={
                "HX-Redirect": f"/workflows/{new_workflow.id}/builder",
                "HX-Trigger": "workflowSaved, closeModal",
            },
        )
    return RedirectResponse(
        url=f"/workflows/{new_workflow.id}/builder",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.patch("/{id}/toggle")
async def toggle_workflow_active(
    id: int,
    request: Request,
    current_user: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Toggle a workflow's active state via an inline switch."""
    workflow = await workflow_service.toggle_active_status(db, id)
    if not workflow:
        raise HTTPException(status_code=404, detail="مسار العمل غير موجود.")

    await audit_service.log_event(
        db=db,
        action="WORKFLOW_TOGGLED",
        entity_type="workflow",
        entity_id=id,
        actor=current_user,
        summary=f"تم تبديل حالة مسار العمل #{id} إلى {'نشط' if workflow.is_active else 'معطل'}",
        changes={"is_active": workflow.is_active},
        request=request,
    )
    await db.commit()

    all_active_filters = WorkflowFilter(only_deleted=False, is_active=True, limit=1)
    _, total_active = await workflow_service.list_workflows(db, all_active_filters)

    return templates.TemplateResponse(
        request=request,
        name="workflows/partials/workflow_row.html",
        context={
            "current_user": current_user,
            "workflow": workflow,
            "total_active": total_active,
            "trigger_metadata": TRIGGER_METADATA,
        },
    )


@router.delete("/{id}")
async def delete_workflow(
    id: int,
    request: Request,
    current_user: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Soft-delete a workflow and move it to trash."""
    success = await workflow_service.delete_workflow(db, id)
    if not success:
        raise HTTPException(status_code=404, detail="مسار العمل غير موجود.")

    await audit_service.log_event(
        db=db,
        action="WORKFLOW_DELETED",
        entity_type="workflow",
        entity_id=id,
        actor=current_user,
        summary=f"تم حذف مسار العمل #{id} ناعماً",
        request=request,
    )
    await db.commit()

    return Response(
        status_code=status.HTTP_204_NO_CONTENT,
        headers={"HX-Trigger": "workflowDeleted"},
    )


@router.post("/{id}/restore")
async def restore_workflow(
    id: int,
    request: Request,
    current_user: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Restore a soft-deleted workflow from trash."""
    workflow = await workflow_service.restore_workflow(db, id)
    if not workflow:
        raise HTTPException(status_code=404, detail="مسار العمل غير موجود أو غير محذوف.")

    await audit_service.log_event(
        db=db,
        action="WORKFLOW_RESTORED",
        entity_type="workflow",
        entity_id=id,
        actor=current_user,
        summary=f"تم استرجاع مسار العمل #{id} من سلة المحذوفات",
        request=request,
    )
    await db.commit()

    return Response(
        status_code=status.HTTP_204_NO_CONTENT,
        headers={"HX-Trigger": "workflowRestored"},
    )


@router.post("/{id}/test-run")
async def trigger_test_run(
    id: int,
    request: Request,
    current_user: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Trigger an immediate test run and display its execution results in a modal."""
    result = await workflow_service.trigger_test_run(
        db,
        workflow_id=id,
        initiated_by=current_user.full_name or current_user.email,
    )
    if not result:
        raise HTTPException(status_code=404, detail="مسار العمل غير موجود.")

    workflow, run, step_logs = result

    return templates.TemplateResponse(
        request=request,
        name="workflows/partials/run_detail_modal.html",
        context={
            "current_user": current_user,
            "run": run,
            "workflow": workflow,
            "step_logs": step_logs,
            "run_statuses": WorkflowRunStatus,
            "step_statuses": WorkflowStepStatus,
        },
    )


@router.get("/runs/{run_id}")
async def get_run_details(
    run_id: int,
    request: Request,
    current_user: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Render run details and chronological step logs inside an interactive modal."""
    run = await workflow_service.get_run_by_id(db, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="جلسة التشغيل غير موجودة.")

    step_logs = await workflow_service.list_step_logs(db, run.id)

    return templates.TemplateResponse(
        request=request,
        name="workflows/partials/run_detail_modal.html",
        context={
            "current_user": current_user,
            "run": run,
            "workflow": run.workflow,
            "step_logs": step_logs,
            "run_statuses": WorkflowRunStatus,
            "step_statuses": WorkflowStepStatus,
        },
    )


@router.get("/runs/{run_id}/live")
async def get_run_live_view(
    run_id: int,
    request: Request,
    current_user: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Render the Archify-style live visual workflow simulator and data-flow viewer."""
    run = await workflow_service.get_run_by_id(db, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="جلسة التشغيل غير موجودة.")

    step_logs = await workflow_service.list_step_logs(db, run.id)
    workflow = run.workflow

    # استخدام لقطة المخطط أو مخطط المسار الأصلي
    graph = (
        run.context_data.get("_graph_snapshot")
        if (run.context_data and "_graph_snapshot" in run.context_data)
        else (workflow.workflow_graph if workflow else {})
    )

    # تحويل step_logs إلى قائمة كائنات قابلة للتحويل لـ JSON
    serialized_steps = [
        {
            "id": s.id,
            "node_id": s.node_id,
            "node_type": s.node_type,
            "action_name": s.action_name,
            "status": s.status.value if hasattr(s.status, "value") else str(s.status),
            "input_data": s.input_data or {},
            "output_data": s.output_data or {},
            "error_message": s.error_message,
            "created_at": s.executed_at.strftime("%H:%M:%S")
            if getattr(s, "executed_at", None)
            else None,
        }
        for s in step_logs
    ]

    return templates.TemplateResponse(
        request=request,
        name="workflows/run_live_viewer.html",
        context={
            "request": request,
            "current_user": current_user,
            "run": run,
            "workflow": workflow,
            "graph": graph or {},
            "step_logs": serialized_steps,
            "run_statuses": WorkflowRunStatus,
            "step_statuses": WorkflowStepStatus,
        },
    )


@router.post("/runs/{run_id}/retry")
async def retry_failed_run(
    run_id: int,
    request: Request,
    current_user: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Retry a failed workflow run from the failed step without repeating prior steps."""
    run = await workflow_service.get_run_by_id(db, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="جلسة التشغيل غير موجودة.")
    if run.status != WorkflowRunStatus.FAILED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="يمكن إعادة المحاولة للجلسات المتعثرة (FAILED) فقط.",
        )

    from nexuscrm.modules.workflows.engine import workflow_engine

    await workflow_engine.retry_failed_run(db, run.id)
    await audit_service.log_event(
        db=db,
        action="WORKFLOW_RUN_RETRIED",
        entity_type="workflow_run",
        entity_id=run_id,
        actor=current_user,
        summary=f"إعادة تشغيل جلسة مسار العمل #{run_id}",
        request=request,
    )
    await db.commit()

    return RedirectResponse(
        url=f"/workflows/runs/{run_id}/live", status_code=status.HTTP_303_SEE_OTHER
    )


@router.get("/builder")
async def get_default_workflow_builder(
    current_user: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """
    Redirect directly to the builder canvas for the first workflow,
    or automatically create a default workflow if none exist.
    """
    wf_id = await workflow_service.get_first_workflow_id(db)
    if wf_id:
        return RedirectResponse(
            url=f"/workflows/{wf_id}/builder",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    # إنشاء مسار أولي إذا كانت القائمة فارغة
    first_wf = await workflow_service.create_workflow(
        db=db,
        data=WorkflowCreate(
            name="مسار الأتمتة الأساسي",
            trigger_type=WorkflowTriggerType.CONTACT_CREATED,
            description="مسار ترحيب افتراضي تم توليده تلقائياً",
            workflow_graph={
                "nodes": [
                    {
                        "id": "node_trigger",
                        "type": "trigger",
                        "name": "بداية المسار",
                        "config": {},
                        "next": None,
                    }
                ]
            },
            is_active=False,
        ),
        user_id=current_user.id,
    )
    return RedirectResponse(
        url=f"/workflows/{first_wf.id}/builder",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.get("/{id}/builder")
async def get_workflow_builder_canvas(
    id: int,
    request: Request,
    current_user: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Render the interactive visual DAG canvas for designing workflows and wiring nodes."""
    workflow = await workflow_service.get_workflow(db, id, include_deleted=False)
    if not workflow:
        raise HTTPException(status_code=404, detail="مسار العمل غير موجود.")

    return templates.TemplateResponse(
        request=request,
        name="workflows/builder.html",
        context={
            "request": request,
            "current_user": current_user,
            "workflow": workflow,
            "trigger_metadata": TRIGGER_METADATA,
        },
    )


@router.put("/{id}/graph")
async def update_workflow_graph(
    id: int,
    request: Request,
    data: WorkflowGraphUpdate,
    current_user: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Persist the workflow node-and-edge graph from the visual builder after DAG validation."""
    workflow = await workflow_service.get_workflow(db, id, include_deleted=False)
    if not workflow:
        raise HTTPException(status_code=404, detail="مسار العمل غير موجود.")

    is_valid, validation_errors = WorkflowGraphValidator.validate(data.workflow_graph)
    if not is_valid:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "message": "فشل التحقق من صحة مخطط المسار (DAG Validation Failed)",
                "errors": validation_errors,
            },
        )

    synced_trigger = None
    for n in data.workflow_graph.get("nodes", []):
        if isinstance(n, dict) and str(n.get("type", "")).lower() == "trigger":
            cand = (n.get("config") or {}).get("action") or n.get("action")
            if cand:
                try:
                    synced_trigger = WorkflowTriggerType(str(cand))
                except ValueError:
                    synced_trigger = None
            break

    update_payload: dict = {"workflow_graph": data.workflow_graph}
    if synced_trigger is not None:
        update_payload["trigger_type"] = synced_trigger

    updated_workflow = await workflow_service.update_workflow(
        db,
        id,
        WorkflowUpdate(**update_payload),
    )
    if not updated_workflow:
        raise HTTPException(status_code=404, detail="مسار العمل غير موجود.")

    await audit_service.log_event(
        db=db,
        action="WORKFLOW_GRAPH_UPDATED",
        entity_type="workflow",
        entity_id=id,
        actor=current_user,
        summary=f"تم تحديث المخطط الشبكي لمسار العمل #{id}",
        changes={"nodes_count": len(data.workflow_graph.get("nodes", []))},
        request=request,
    )
    await db.commit()

    return {
        "status": "success",
        "message": "تم حفظ مخطط المسار بنجاح في قاعدة البيانات",
        "workflow_id": id,
        "nodes_count": len(data.workflow_graph.get("nodes", [])),
    }
