import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import require_admin
from nexuscrm.core.i18n import LocalizedDict, get_request_translator
from nexuscrm.core.templates import templates
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.team.schemas import MemberCreate, MemberUpdate
from nexuscrm.modules.team.service import team_service

router = APIRouter(prefix="/team", tags=["Team Management"])


def _format_member_validation_error(err: Exception) -> str:
    """Translate staff validation errors into clear Arabic messages without raw Pydantic internals."""
    if isinstance(err, ValidationError) and err.errors():
        locs = {str(part) for item in err.errors() for part in item.get("loc", ())}
        if "email" in locs:
            return "صيغة البريد الإلكتروني غير صالحة أو تستخدم نطاقاً محجوزاً؛ يرجى إدخال بريد إلكتروني مهني صحيح."
        if "password" in locs:
            return "كلمة المرور يجب أن تتكون من 8 أحرف على الأقل."
        if "role" in locs:
            return "الصلاحية المختارة غير صالحة."
    return "يرجى التأكد من صحة البيانات المدخلة (البريد الإلكتروني وكلمة المرور 8 أحرف على الأقل)."


ROOT_META = LocalizedDict(
    key_mappings={"label": "role_root_label", "description": "role_root_desc"},
    defaults={
        "label": "حساب الجذر (Root)",
        "badge_class": "badge-error",
        "description": "المالك الأساسي للنظام - صلاحيات غير قابلة للعزل وتدقيق شامل",
    },
)
ADMIN_META = LocalizedDict(
    key_mappings={"label": "role_admin_label", "description": "role_admin_desc"},
    defaults={
        "label": "مدير النظام",
        "badge_class": "badge-neutral",
        "description": "صلاحيات كاملة لإدارة الموظفين، الإعدادات، والمسارات",
    },
)
AGENT_META = LocalizedDict(
    key_mappings={"label": "role_agent_label", "description": "role_agent_desc"},
    defaults={
        "label": "وكيل مبيعات ودعم",
        "badge_class": "badge-info",
        "description": "إدارة العملاء، الصفقات، وحل تذاكر الدعم الفني",
    },
)
VIEWER_META = LocalizedDict(
    key_mappings={"label": "role_viewer_label", "description": "role_viewer_desc"},
    defaults={
        "label": "مراقب تقارير",
        "badge_class": "badge-ghost",
        "description": "صلاحية استعراض البيانات والإحصائيات فقط دون تعديل",
    },
)

ROLE_METADATA = {
    UserRole.ROOT: ROOT_META,
    "root": ROOT_META,
    UserRole.ADMIN: ADMIN_META,
    "admin": ADMIN_META,
    UserRole.AGENT: AGENT_META,
    "agent": AGENT_META,
    UserRole.VIEWER: VIEWER_META,
    "viewer": VIEWER_META,
}


@router.get("")
async def team_dashboard(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(require_admin)],
    search: str | None = None,
    role: str | None = None,
    status: str | None = None,
    view_mode: str = "table",
):
    """Render the admin-only team management dashboard with search and filtering."""
    members = await team_service.list_team_members(db, search=search, role=role, status=status)
    kpis = await team_service.get_team_kpis(db)

    context = {
        "request": request,
        "current_user": current_user,
        "members": members,
        "kpis": kpis,
        "role_metadata": ROLE_METADATA,
        "roles": [UserRole.ROOT, UserRole.ADMIN, UserRole.AGENT, UserRole.VIEWER],
        "search": search or "",
        "selected_role": role or "all",
        "selected_status": status or "all",
        "view_mode": view_mode or "table",
    }

    if request.headers.get("HX-Request") and not request.headers.get("HX-Boosted"):
        return templates.TemplateResponse(
            request=request,
            name="team/partials/team_table.html",
            context=context,
        )

    return templates.TemplateResponse(
        request=request,
        name="team/list.html",
        context=context,
    )


@router.get("/new")
async def new_member_form(
    request: Request,
    current_user: Annotated[User, Depends(require_admin)],
):
    """Render the new staff member creation modal form."""
    available_roles = (
        [UserRole.ROOT, UserRole.ADMIN, UserRole.AGENT, UserRole.VIEWER]
        if current_user.role == UserRole.ROOT
        else [UserRole.AGENT, UserRole.VIEWER]
    )
    return templates.TemplateResponse(
        request=request,
        name="team/partials/create_member_modal.html",
        context={
            "request": request,
            "current_user": current_user,
            "roles": available_roles,
            "role_metadata": ROLE_METADATA,
        },
    )


@router.post("")
async def create_member(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(require_admin)],
):
    """Create a new staff member account."""
    form_data = await request.form()
    email = str(form_data.get("email", "")).strip()
    full_name = str(form_data.get("full_name", "")).strip()
    password = str(form_data.get("password", "")).strip()
    role_str = str(form_data.get("role", UserRole.AGENT.value)).strip()

    try:
        member_in = MemberCreate(
            email=email,
            full_name=full_name or None,
            password=password,
            role=UserRole(role_str),
            is_active=True,
        )
        await team_service.create_member(db, member_in, actor=current_user, request=request)
    except (ValidationError, ValueError) as err:
        error_msg = _format_member_validation_error(err)

        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": error_msg, "type": "error"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=error_msg)
    except HTTPException as exc:
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": exc.detail, "type": "error"},
                status_code=exc.status_code,
            )
        raise

    if request.headers.get("HX-Request"):
        _ = get_request_translator(request)
        return Response(
            status_code=status.HTTP_204_NO_CONTENT,
            headers={
                "HX-Trigger": json.dumps(
                    {
                        "memberSaved": True,
                        "showToast": {
                            "message": _("toast_member_created"),
                            "type": "success",
                        },
                    }
                ),
            },
        )

    return RedirectResponse(url="/team", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/{user_id}/detail")
async def member_detail_modal(
    request: Request,
    user_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(require_admin)],
):
    """Render the staff member detail modal showing workload and activity history."""
    member = await team_service.get_member(db, user_id)
    deals, tickets, contacts = await team_service.get_member_owned_records(db, member.id)

    return templates.TemplateResponse(
        request=request,
        name="team/partials/member_detail_modal.html",
        context={
            "request": request,
            "current_user": current_user,
            "member": member,
            "deals": deals,
            "tickets": tickets,
            "contacts": contacts,
            "role_metadata": ROLE_METADATA,
        },
    )


@router.get("/{user_id}/edit")
async def edit_member_modal(
    request: Request,
    user_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(require_admin)],
):
    """Render the staff member edit modal for profile and permission updates."""
    member = await team_service.get_member(db, user_id)
    available_roles = (
        [UserRole.ROOT, UserRole.ADMIN, UserRole.AGENT, UserRole.VIEWER]
        if current_user.role == UserRole.ROOT
        else [UserRole.AGENT, UserRole.VIEWER]
    )
    return templates.TemplateResponse(
        request=request,
        name="team/partials/edit_member_modal.html",
        context={
            "request": request,
            "current_user": current_user,
            "member": member,
            "roles": available_roles,
            "role_metadata": ROLE_METADATA,
        },
    )


@router.patch("/{user_id}")
async def update_member(
    request: Request,
    user_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(require_admin)],
):
    """Partially update staff profile and permissions, supporting workload handover and validation handling."""
    form_data = await request.form()

    full_name = form_data.get("full_name")
    role_str = form_data.get("role")
    password = form_data.get("password")
    is_active_raw = form_data.get("is_active")
    raw_reassign = form_data.get("reassign_to_user_id")
    reassign_to_user_id = (
        int(str(raw_reassign).strip())
        if raw_reassign is not None and str(raw_reassign).strip().isdigit()
        else None
    )

    parsed_is_active: bool | None = None
    if is_active_raw is not None:
        if isinstance(is_active_raw, bool):
            parsed_is_active = is_active_raw
        else:
            parsed_is_active = str(is_active_raw).strip().lower() in ("true", "1", "on", "yes")

    try:
        member_in = MemberUpdate(
            full_name=str(full_name).strip()
            if full_name is not None and str(full_name).strip()
            else None,
            role=UserRole(str(role_str).strip()) if role_str else None,
            password=str(password).strip() if password and str(password).strip() else None,
            is_active=parsed_is_active,
        )
        await team_service.update_member(
            db,
            user_id,
            member_in,
            actor=current_user,
            request=request,
            reassign_to_user_id=reassign_to_user_id,
        )
    except (ValidationError, ValueError) as err:
        error_msg = _format_member_validation_error(err)

        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": error_msg, "type": "error"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=error_msg)
    except HTTPException as exc:
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": exc.detail, "type": "error"},
                status_code=exc.status_code,
            )
        raise

    if request.headers.get("HX-Request"):
        _ = get_request_translator(request)
        return Response(
            status_code=status.HTTP_204_NO_CONTENT,
            headers={
                "HX-Trigger": json.dumps(
                    {
                        "memberSaved": True,
                        "showToast": {
                            "message": _("toast_member_updated"),
                            "type": "success",
                        },
                    }
                ),
            },
        )

    return RedirectResponse(url="/team", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/{user_id}/toggle-status")
async def toggle_member_status(
    request: Request,
    user_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(require_admin)],
    view_mode: str = "table",
    reassign_to_user_id: Annotated[int | None, Query()] = None,
):
    """Toggle staff account active status and render the active view template with mandatory workload handover."""
    if reassign_to_user_id is None:
        try:
            form = await request.form()
            raw_reassign = form.get("reassign_to_user_id")
            if raw_reassign and str(raw_reassign).isdigit():
                reassign_to_user_id = int(raw_reassign)
        except Exception:
            pass

    updated_user = await team_service.toggle_status(
        db, user_id, actor=current_user, request=request, reassign_to_user_id=reassign_to_user_id
    )
    deals_count, tickets_count, contacts_count = await team_service.get_member_owned_counts(
        db, updated_user.id
    )

    total_tasks = deals_count + tickets_count
    workload_level = "high" if total_tasks > 15 else ("medium" if total_tasks > 7 else "low")

    item = {
        "user": updated_user,
        "deals_count": deals_count,
        "tickets_count": tickets_count,
        "contacts_count": contacts_count,
        "total_tasks": total_tasks,
        "workload_level": workload_level,
    }

    template_name = (
        "team/partials/member_card.html"
        if view_mode == "cards"
        else "team/partials/member_row.html"
    )

    kpis = await team_service.get_team_kpis(db)

    _ = get_request_translator(request)
    return templates.TemplateResponse(
        request=request,
        name=template_name,
        context={
            "request": request,
            "current_user": current_user,
            "item": item,
            "role_metadata": ROLE_METADATA,
        },
        headers={
            "HX-Trigger": json.dumps(
                {
                    "teamKpis": kpis,
                    "memberSaved": True,
                    "showToast": {
                        "message": _("toast_member_status_toggled"),
                        "type": "success" if updated_user.is_active else "warning",
                    },
                }
            ),
        },
    )


@router.get("/audit-logs")
async def team_audit_logs(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(require_admin)],
    action: str | None = None,
    entity_type: str | None = None,
    page: int = 1,
    limit: int = 25,
):
    """Render forensic audit logs for sensitive administrative actions."""
    from nexuscrm.modules.audit.repository import audit_repository

    safe_limit = max(10, min(limit, 100))
    safe_page = max(1, page)
    skip = (safe_page - 1) * safe_limit

    filter_action = None if not action or action == "all" else action
    filter_entity = None if not entity_type or entity_type == "all" else entity_type

    logs = await audit_repository.list_recent(
        db,
        action=filter_action,
        entity_type=filter_entity,
        skip=skip,
        limit=safe_limit,
    )
    total_count = await audit_repository.count_filtered(
        db,
        action=filter_action,
        entity_type=filter_entity,
    )
    total_pages = max(1, (total_count + safe_limit - 1) // safe_limit)

    context = {
        "request": request,
        "current_user": current_user,
        "logs": logs,
        "action": action or "all",
        "entity_type": entity_type or "all",
        "page": safe_page,
        "total_pages": total_pages,
        "total_count": total_count,
        "limit": safe_limit,
    }

    if request.headers.get("HX-Request"):
        return templates.TemplateResponse(
            request=request,
            name="team/partials/audit_logs_table.html",
            context=context,
        )

    kpis = await team_service.get_team_kpis(db)
    full_context = {
        **context,
        "kpis": kpis,
        "members": [],
        "role_metadata": ROLE_METADATA,
        "roles": [UserRole.ROOT, UserRole.ADMIN, UserRole.AGENT, UserRole.VIEWER],
        "selected_role": "audit",
        "view_mode": "table",
        "search": "",
        "selected_status": "all",
    }
    return templates.TemplateResponse(
        request=request,
        name="team/list.html",
        context=full_context,
    )
