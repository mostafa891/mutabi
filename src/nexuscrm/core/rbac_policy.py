"""src/nexuscrm/core/rbac_policy.py
Enterprise RBAC policy engine enforcing role hierarchy and operational separation.
Provides rules for user management, work assignment, and SLA integrity protection.
"""

import logging
from collections.abc import Sequence

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.modules.auth.models import User, UserRole

logger = logging.getLogger(__name__)

# أوزان الرتب لتحديد التراتبية الهرمية الصارمة (Strict Rank Hierarchy)
ROLE_WEIGHT: dict[UserRole, int] = {
    UserRole.VIEWER: 10,
    UserRole.AGENT: 20,
    UserRole.ADMIN: 30,
    UserRole.ROOT: 40,
}


def can_manage_target_user(
    actor: User,
    target_role: UserRole,
    target_user: User | None = None,
) -> bool:
    """Check whether `actor` is authorized to create, edit, or promote `target_user` to `target_role`.

    Rules:
    1. The `ROOT` account (or user id 1) can only be modified by itself / `ROOT`.
    2. Actors cannot create, promote, or edit ranks equal to or above their own (strictly lower rank rule).
    3. Only `ROOT` can create, edit, or demote `ADMIN` accounts.
    4. `ADMIN` can manage `AGENT` and `VIEWER` accounts only, not peer `ADMIN`s.
    5. `AGENT` and `VIEWER` have no user-management privileges.
    """
    # 1. حصانة حساب الـ ROOT
    if target_user and (target_user.role == UserRole.ROOT or target_user.id == 1):
        if actor.role != UserRole.ROOT and actor.id != target_user.id:
            return False

    # 2. سلطة الـ ROOT المطلقة
    if actor.role == UserRole.ROOT:
        return True

    # 3. سلطة الـ ADMIN المقيدة بالرتب الأدنى حصراً
    if actor.role == UserRole.ADMIN:
        # منع التعديل على زميل Admin آخر
        if (
            target_user
            and target_user.role in (UserRole.ADMIN, UserRole.ROOT)
            and actor.id != target_user.id
        ):
            return False

        # منع إنشاء أو ترقية أي مستخدم إلى ADMIN أو ROOT
        return ROLE_WEIGHT[target_role] < ROLE_WEIGHT[UserRole.ADMIN]

    # 4. باقي الرتب تفتقر للصلاحيات الإدارية
    return False


def assert_can_assign_work_to(
    actor: User,
    assignee: User,
    entity_type: str = "ticket",
    transfer_reason: str | None = None,
) -> None:
    """Validate operational ticket or deal assignment rules.

    Rules:
    - Inactive accounts cannot be assigned work (`400 Bad Request`).
    - Read-only `VIEWER` accounts cannot be assigned work (`400 Bad Request`).
    - Non-`ROOT` actors cannot assign operational work to `ROOT` (`403 Forbidden`).
    - `AGENT` restrictions:
        * Deals: cannot reassign ownership to another user (requires `ADMIN`).
        * Tickets: cannot assign directly to `ADMIN`/`ROOT` (must escalate) and must provide a `transfer_reason` when reassigning to a peer `AGENT`.
    """
    if not assignee.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="لا يمكن إسناد مهام لحساب موظف معطل.",
        )

    if assignee.role == UserRole.VIEWER:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="حسابات المشاهدة (VIEWER) مخصصة للقراءة فقط ولا تستقبل مهام أو تذاكر تشغيلية.",
        )

    if assignee.role == UserRole.ROOT and actor.role != UserRole.ROOT:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="لا يمكن إسناد تذاكر أو صفقات تشغيلية لحساب مالك النظام (ROOT) لتجنب تشويه إحصائيات الـ SLA.",
        )

    if actor.role == UserRole.AGENT:
        if entity_type == "deal" and assignee.id != actor.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="نقل ملكية الصفقات المالية بين المندوبين يتطلب صلاحية مدير (ADMIN).",
            )

        if entity_type == "ticket":
            if assignee.role in (UserRole.ADMIN, UserRole.ROOT):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="لا يمكن للموظف إسناد التذكرة للمدير مباشرة؛ يرجى استخدام خيار 'طلب تصعيد التذكرة'.",
                )
            if assignee.id != actor.id:
                # تحويل لزميل AGENT آخر يتطلب حتماً إبداء السبب
                if not transfer_reason or not str(transfer_reason).strip():
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="يجب كتابة سبب التحويل عند تحويل التذكرة لزميل آخر لتوثيق دورة العمل.",
                    )


async def get_assignable_users(db: AsyncSession) -> Sequence[User]:
    """Return active users eligible for operational assignment (`ADMIN` and `AGENT` only).

    Automatically excludes `ROOT` and `VIEWER` accounts from assignment lists.
    """
    stmt = (
        select(User)
        .where(
            User.role.in_([UserRole.ADMIN, UserRole.AGENT]),
            User.is_active.is_(True),
        )
        .order_by(User.full_name, User.email)
    )
    result = await db.execute(stmt)
    return result.scalars().all()
