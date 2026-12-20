import logging

from fastapi import HTTPException, Request, status
from sqlalchemy import case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.rbac_policy import can_manage_target_user
from nexuscrm.core.security import hash_password
from nexuscrm.core.token_store import token_store
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.auth.repository import user_repository
from nexuscrm.modules.contacts.models import Contact
from nexuscrm.modules.pipeline.models import Deal, DealStage
from nexuscrm.modules.team.schemas import MemberCreate, MemberUpdate
from nexuscrm.modules.tickets.models import Ticket, TicketStatus

logger = logging.getLogger(__name__)


async def _count_user_workload(session: AsyncSession, user_id: int) -> tuple[int, int, int]:
    """Count active deals, open tickets, and owned contacts assigned to a user."""
    active_deals_count = (
        await session.scalar(
            select(func.count(Deal.id)).where(
                Deal.assigned_to_user_id == user_id,
                Deal.is_deleted.is_(False),
                Deal.stage.notin_([DealStage.WON, DealStage.LOST]),
            )
        )
        or 0
    )
    open_tickets_count = (
        await session.scalar(
            select(func.count(Ticket.id)).where(
                Ticket.assigned_to_user_id == user_id,
                Ticket.is_deleted.is_(False),
                Ticket.status.notin_([TicketStatus.RESOLVED, TicketStatus.CLOSED]),
            )
        )
        or 0
    )
    owned_contacts_count = (
        await session.scalar(
            select(func.count(Contact.id)).where(
                Contact.owner_id == user_id,
                Contact.is_deleted.is_(False),
            )
        )
        or 0
    )
    return int(active_deals_count), int(open_tickets_count), int(owned_contacts_count)


async def _lock_users_for_handover(
    session: AsyncSession,
    target_user_id: int,
    reassign_to_user_id: int | None,
) -> tuple[User, User | None]:
    """Lock target and backup user rows in deterministic ID order to prevent deadlocks."""
    if reassign_to_user_id is not None and reassign_to_user_id == target_user_id:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "يجب اختيار موظف بديل مختلف عن الموظف الموقوف."
        )

    user_ids = (
        sorted([target_user_id, reassign_to_user_id])
        if reassign_to_user_id is not None
        else [target_user_id]
    )
    rows = (
        (
            await session.execute(
                select(User).where(User.id.in_(user_ids)).order_by(User.id.asc()).with_for_update()
            )
        )
        .scalars()
        .all()
    )
    locked_map = {u.id: u for u in rows}
    target = locked_map.get(target_user_id)
    if not target:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "المستخدم غير موجود.")

    backup_user = locked_map.get(reassign_to_user_id) if reassign_to_user_id is not None else None
    return target, backup_user


async def _validate_and_transfer_workload(
    session: AsyncSession,
    target: User,
    backup_user: User | None,
    reassign_to_user_id: int | None,
    action_label: str = "إيقاف الموظف",
) -> tuple[int, int, int]:
    """Validate workload ownership and atomically transfer records to an active AGENT or ADMIN user."""
    active_deals_count, open_tickets_count, owned_contacts_count = await _count_user_workload(
        session, target.id
    )

    if (
        active_deals_count > 0 or open_tickets_count > 0 or owned_contacts_count > 0
    ) and not reassign_to_user_id:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"لا يمكن {action_label} وفي عهدته ({active_deals_count} صفقات نشطة) و({open_tickets_count} تذاكر مفتوحة) و({owned_contacts_count} عملاء). "
            "يرجى تحديد موظف بديل لنقل العهدة إليه أولاً.",
        )

    if reassign_to_user_id:
        if (
            not backup_user
            or not backup_user.is_active
            or backup_user.role in (UserRole.VIEWER, UserRole.ROOT)
        ):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "الموظف البديل يجب أن يكون حساباً نشطاً برتبة AGENT أو ADMIN.",
            )

        await session.execute(
            update(Deal)
            .where(
                Deal.assigned_to_user_id == target.id,
                Deal.is_deleted.is_(False),
                Deal.stage.notin_([DealStage.WON, DealStage.LOST]),
            )
            .values(assigned_to_user_id=backup_user.id)
        )
        await session.execute(
            update(Ticket)
            .where(
                Ticket.assigned_to_user_id == target.id,
                Ticket.is_deleted.is_(False),
                Ticket.status.notin_([TicketStatus.RESOLVED, TicketStatus.CLOSED]),
            )
            .values(assigned_to_user_id=backup_user.id)
        )
        await session.execute(
            update(Contact)
            .where(
                Contact.owner_id == target.id,
                Contact.is_deleted.is_(False),
            )
            .values(owner_id=backup_user.id)
        )

    return active_deals_count, open_tickets_count, owned_contacts_count


async def _revoke_user_sessions(user: User) -> None:
    """Bump token_version and revoke all active user sessions in Redis."""
    user.token_version = (getattr(user, "token_version", 1) or 1) + 1
    try:
        await token_store.revoke_all_user_tokens(user.id)
    except Exception as err:
        logger.warning(f"تعذر إبطال جلسات المستخدم {user.id} من Redis: {err}")


async def atomic_suspend_and_handover_user(
    session: AsyncSession,
    actor: User | None,
    target_user_id: int,
    reassign_to_user_id: int | None = None,
) -> dict[str, int]:
    """
    Atomically suspend a staff member with mandatory workload handover:
    1. Prevent self-suspension or suspending an equal/higher role.
    2. Inspect active deals and open tickets owned by the user.
    3. Require an active replacement user for atomic handover under deterministic row locking.
    4. Bump token_version to immediately invalidate active browser sessions.
    """
    if actor and actor.id == target_user_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "لا يمكنك تعطيل حسابك الشخصي.")

    target, backup_user = await _lock_users_for_handover(
        session, target_user_id, reassign_to_user_id
    )

    if actor and not can_manage_target_user(actor, target.role, target):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "لا تملك صلاحية تعطيل هذا الحساب.")

    (
        active_deals_count,
        open_tickets_count,
        owned_contacts_count,
    ) = await _validate_and_transfer_workload(
        session=session,
        target=target,
        backup_user=backup_user,
        reassign_to_user_id=reassign_to_user_id,
        action_label="إيقاف الموظف",
    )

    target.is_active = False
    target.token_version = (getattr(target, "token_version", 1) or 1) + 1
    await session.flush()

    try:
        await token_store.revoke_all_user_tokens(target.id)
    except Exception as err:
        logger.warning(f"تعذر إبطال جلسات المستخدم {target.id} من Redis: {err}")

    return {
        "transferred_deals": int(active_deals_count),
        "transferred_tickets": int(open_tickets_count),
        "transferred_contacts": int(owned_contacts_count),
    }


class TeamService:
    """Service for team management, staff permissions, and workload distribution."""

    def __init__(self):
        self.user_repo = user_repository

    async def list_team_members(
        self,
        db: AsyncSession,
        search: str | None = None,
        role: str | None = None,
        status: str | None = None,
    ) -> list[dict]:
        """
        Fetch staff members with SQL-aggregated workload KPIs:
        - Filter by name or email.
        - Filter by role (Root / Admin / Agent / Viewer).
        - Filter by account status (active / inactive).
        """
        stmt = select(User).order_by(
            case(
                (User.role == UserRole.ROOT, 0),
                (User.role == UserRole.ADMIN, 1),
                (User.role == UserRole.AGENT, 2),
                else_=3,
            ),
            User.created_at.asc(),
        )
        if search and search.strip():
            q_like = f"%{search.strip()}%"
            stmt = stmt.where(or_(User.full_name.ilike(q_like), User.email.ilike(q_like)))

        if role and role != "all":
            try:
                role_enum = UserRole(role)
            except ValueError:
                return []
            stmt = stmt.where(User.role == role_enum)

        if status == "active":
            stmt = stmt.where(User.is_active.is_(True))
        elif status == "inactive":
            stmt = stmt.where(User.is_active.is_(False))

        result = await db.execute(stmt)
        users = list(result.scalars().all())
        if not users:
            return []

        user_ids = [u.id for u in users]
        deal_rows = (
            await db.execute(
                select(Deal.assigned_to_user_id, func.count(Deal.id))
                .where(Deal.assigned_to_user_id.in_(user_ids), Deal.is_deleted.is_(False))
                .group_by(Deal.assigned_to_user_id)
            )
        ).all()
        active_deal_rows = (
            await db.execute(
                select(
                    Deal.assigned_to_user_id,
                    func.count(Deal.id),
                    func.coalesce(func.sum(Deal.value), 0),
                )
                .where(
                    Deal.assigned_to_user_id.in_(user_ids),
                    Deal.is_deleted.is_(False),
                    Deal.stage.notin_([DealStage.WON, DealStage.LOST]),
                )
                .group_by(Deal.assigned_to_user_id)
            )
        ).all()
        ticket_rows = (
            await db.execute(
                select(Ticket.assigned_to_user_id, func.count(Ticket.id))
                .where(Ticket.assigned_to_user_id.in_(user_ids), Ticket.is_deleted.is_(False))
                .group_by(Ticket.assigned_to_user_id)
            )
        ).all()
        contact_rows = (
            await db.execute(
                select(Contact.owner_id, func.count(Contact.id))
                .where(Contact.owner_id.in_(user_ids), Contact.is_deleted.is_(False))
                .group_by(Contact.owner_id)
            )
        ).all()

        deals_map = {uid: int(cnt) for uid, cnt in deal_rows if uid is not None}
        active_deals_map = {uid: int(cnt) for uid, cnt, _ in active_deal_rows if uid is not None}
        deals_value_map = {
            uid: float(val or 0) for uid, _, val in active_deal_rows if uid is not None
        }
        tickets_map = {uid: int(cnt) for uid, cnt in ticket_rows if uid is not None}
        contacts_map = {uid: int(cnt) for uid, cnt in contact_rows if uid is not None}

        members = []
        for u in users:
            deals_count = deals_map.get(u.id, 0)
            active_deals_count = active_deals_map.get(u.id, 0)
            deals_value = deals_value_map.get(u.id, 0.0)
            tickets_count = tickets_map.get(u.id, 0)
            contacts_count = contacts_map.get(u.id, 0)

            total_tasks = deals_count + tickets_count
            workload_level = "low"
            if total_tasks > 15:
                workload_level = "high"
            elif total_tasks > 7:
                workload_level = "medium"

            members.append(
                {
                    "user": u,
                    "deals_count": deals_count,
                    "active_deals_count": active_deals_count,
                    "deals_value": deals_value,
                    "tickets_count": tickets_count,
                    "contacts_count": contacts_count,
                    "total_tasks": total_tasks,
                    "workload_level": workload_level,
                }
            )

        return members

    async def get_team_kpis(self, db: AsyncSession) -> dict:
        """Compute aggregate team KPIs via direct SQL aggregation."""
        stmt = select(
            func.count(User.id).label("total_count"),
            func.count(User.id).filter(User.is_active.is_(True)).label("active_count"),
            func.count(User.id).filter(User.role == UserRole.ROOT).label("roots_count"),
            func.count(User.id).filter(User.role == UserRole.ADMIN).label("admins_count"),
            func.count(User.id).filter(User.role == UserRole.AGENT).label("agents_count"),
        )
        row = (await db.execute(stmt)).one()
        total = int(row.total_count or 0)
        active = int(row.active_count or 0)

        return {
            "total_count": total,
            "active_count": active,
            "inactive_count": total - active,
            "roots_count": int(row.roots_count or 0),
            "admins_count": int(row.admins_count or 0),
            "agents_count": int(row.agents_count or 0),
        }

    async def get_member(self, db: AsyncSession, user_id: int) -> User:
        """Fetch a specific staff member by ID."""
        user = await self.user_repo.get_by_id(db, user_id)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="الموظف غير موجود في النظام",
            )
        return user

    async def create_member(
        self,
        db: AsyncSession,
        member_in: MemberCreate,
        actor: User | None = None,
        request: Request | None = None,
    ) -> User:
        """Create a new staff member after email validation, Argon2id hashing, and role hierarchy checks."""
        # التحقق المركزي الصارم من صلاحية إنشاء الرتبة (Strict Rank Creation Rule)
        if actor and not can_manage_target_user(actor, member_in.role):
            if member_in.role == UserRole.ROOT:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="إنشاء حسابات برتبة الجذر (ROOT) محصورة حصرياً بحساب الجذر الأساسي.",
                )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"لا تملك صلاحية إنشاء حساب برتبة ({member_in.role.value}). مقتصرة على الرتب الأعلى.",
            )

        clean_email = member_in.email.strip().lower()
        if await self.user_repo.exists_by_email(db, clean_email):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"البريد الإلكتروني '{clean_email}' مسجل مسبقاً لموظف آخر",
            )

        new_user = User(
            email=clean_email,
            hashed_password=hash_password(member_in.password),
            full_name=member_in.full_name.strip() if member_in.full_name else None,
            role=member_in.role,
            is_active=member_in.is_active,
        )
        created_user = await self.user_repo.create(db, new_user)
        logger.info(
            f"تم إنشاء موظف جديد: id={created_user.id}, email={created_user.email}, role={created_user.role}"
        )

        # تسجيل التدقيق الجنائي
        await audit_service.log_event(
            db=db,
            action="CREATE",
            entity_type="user",
            entity_id=created_user.id,
            actor=actor,
            summary=f"إنشاء حساب موظف جديد: {created_user.email} بدور ({created_user.role.value})",
            changes={
                "email": {"old": None, "new": created_user.email},
                "role": {"old": None, "new": created_user.role.value},
                "is_active": {"old": None, "new": created_user.is_active},
            },
            request=request,
        )
        await db.commit()
        return created_user

    @staticmethod
    def _validate_update_permissions(
        actor: User | None, user: User, member_in: MemberUpdate
    ) -> None:
        """Enforce root account immutability, separation of duties, and hierarchical role permissions."""
        if user.role == UserRole.ROOT or user.id == 1:
            if actor and actor.id != user.id and actor.role != UserRole.ROOT:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="حساب الجذر (Root) محمي ولا يمكن لأي Admin عادي تعديل بياناته أو صلاحياته.",
                )
            if member_in.role is not None and member_in.role != UserRole.ROOT:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="لا يمكن تخفيض رتبة حساب الجذر الأساسي لمنع قفل النظام (System Lockout).",
                )
            if member_in.is_active is False:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="لا يمكن تعطيل حساب الجذر الأساسي لمنع قفل النظام.",
                )

        if (
            user.role == UserRole.ADMIN
            and actor
            and actor.role != UserRole.ROOT
            and actor.id != user.id
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="تعديل بيانات مدراء النظام أو عزلهم هو إجراء حصري لحساب الجذر (Root).",
            )

        target_role = member_in.role if member_in.role is not None else user.role
        if actor and not can_manage_target_user(actor, target_role, user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"لا تملك صلاحية تعديل بيانات هذا المستخدم أو ترقيته إلى رتبة ({target_role.value}).",
            )

        if member_in.role == UserRole.ROOT and (not actor or actor.role != UserRole.ROOT):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="الترقية إلى رتبة الجذر (Root) محصورة بحساب الجذر نفسه.",
            )

    async def update_member(
        self,
        db: AsyncSession,
        user_id: int,
        member_in: MemberUpdate,
        actor: User | None = None,
        request: Request | None = None,
        reassign_to_user_id: int | None = None,
    ) -> User:
        """Update staff details while enforcing root protection and workload handover on suspension or demotion."""
        user = await self.get_member(db, user_id)
        self._validate_update_permissions(actor, user, member_in)

        changes: dict = {}
        sessions_revoked = False

        # 5. توجيه التعطيل عبر بوابة الإيقاف الذري ونقل العهدة الإلزامي
        if member_in.is_active is False and user.is_active:
            await atomic_suspend_and_handover_user(
                session=db,
                actor=actor,
                target_user_id=user.id,
                reassign_to_user_id=reassign_to_user_id,
            )
            changes["is_active"] = {"old": True, "new": False}
            sessions_revoked = True
        elif member_in.is_active is not None and member_in.is_active != user.is_active:
            changes["is_active"] = {"old": user.is_active, "new": member_in.is_active}
            user.is_active = member_in.is_active

        # 6. فرض نقل العهدة عند تخفيض رتبة الموظف إلى VIEWER
        if member_in.role == UserRole.VIEWER and user.role != UserRole.VIEWER:
            target_locked, backup_user = await _lock_users_for_handover(
                db, user.id, reassign_to_user_id
            )
            await _validate_and_transfer_workload(
                session=db,
                target=target_locked,
                backup_user=backup_user,
                reassign_to_user_id=reassign_to_user_id,
                action_label="تخفيض رتبة الموظف إلى مراقب",
            )

        if member_in.full_name is not None and member_in.full_name != user.full_name:
            changes["full_name"] = {"old": user.full_name, "new": member_in.full_name}
            user.full_name = member_in.full_name.strip() if member_in.full_name else None

        if member_in.role is not None and member_in.role != user.role:
            changes["role"] = {"old": user.role.value, "new": member_in.role.value}
            user.role = member_in.role

        if member_in.password:
            changes["password"] = {"old": "******", "new": "******"}
            user.hashed_password = hash_password(member_in.password)

        if not sessions_revoked and ("password" in changes or "role" in changes):
            await _revoke_user_sessions(user)

        updated_user = await self.user_repo.update(db, user)
        logger.info(f"تم تحديث بيانات الموظف: id={updated_user.id}")

        if changes:
            await audit_service.log_event(
                db=db,
                action="UPDATE",
                entity_type="user",
                entity_id=updated_user.id,
                actor=actor,
                summary=f"تعديل بيانات الموظف {updated_user.email} (الحقول: {', '.join(changes.keys())})",
                changes=changes,
                request=request,
            )
            await db.commit()

        return updated_user

    async def toggle_status(
        self,
        db: AsyncSession,
        user_id: int,
        actor: User,
        request: Request | None = None,
        reassign_to_user_id: int | None = None,
    ) -> User:
        """Toggle account status (active / suspended) with root protection and mandatory handover to active staff."""
        if user_id == actor.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="لا يمكن للمدير تعطيل حسابه الشخصي النشط",
            )

        user = await self.get_member(db, user_id)

        # حظر تعطيل Root
        if user.role == UserRole.ROOT or user.id == 1:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="حساب الجذر (Root) محمي ولا يمكن تعطيله مطلقاً لمنع قفل النظام.",
            )

        # الفصل بين السلطات: Admin لا يعطل Admin
        if user.role == UserRole.ADMIN and actor.role != UserRole.ROOT:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="تجميد أو عزل مدراء النظام هو إجراء حصري لحساب الجذر (Root).",
            )

        if user.is_active:
            # تعليق الحساب مع نقل العهدة الإلزامي
            handover_res = await atomic_suspend_and_handover_user(
                session=db,
                actor=actor,
                target_user_id=user_id,
                reassign_to_user_id=reassign_to_user_id,
            )
            summary_msg = f"تعطيل حساب الموظف {user.email}"
            transferred_parts = []
            if handover_res["transferred_deals"]:
                transferred_parts.append(f"{handover_res['transferred_deals']} صفقة")
            if handover_res["transferred_tickets"]:
                transferred_parts.append(f"{handover_res['transferred_tickets']} تذكرة")
            if handover_res.get("transferred_contacts"):
                transferred_parts.append(f"{handover_res['transferred_contacts']} عميل")
            if transferred_parts:
                summary_msg += f" ونقل ({' و '.join(transferred_parts)}) إلى البديل"

            await audit_service.log_event(
                db=db,
                action="UPDATE",
                entity_type="user",
                entity_id=user.id,
                actor=actor,
                summary=summary_msg,
                changes={"is_active": {"old": True, "new": False}},
                request=request,
            )
            await db.commit()
            return user
        else:
            # تفعيل الحساب المعطل
            user.is_active = True
            user.token_version = (getattr(user, "token_version", 1) or 1) + 1
            updated = await self.user_repo.update(db, user)
            logger.info(f"تم تفعيل الموظف {user_id}")

            await audit_service.log_event(
                db=db,
                action="UPDATE",
                entity_type="user",
                entity_id=updated.id,
                actor=actor,
                summary=f"تفعيل حساب الموظف {updated.email}",
                changes={"is_active": {"old": False, "new": True}},
                request=request,
            )
            await db.commit()
            return updated

    async def get_member_owned_records(
        self, db: AsyncSession, member_id: int
    ) -> tuple[list[Deal], list[Ticket], list[Contact]]:
        """Fetch non-deleted deals, tickets, and contacts assigned to a team member."""
        deals = list(
            (
                await db.execute(
                    select(Deal)
                    .where(Deal.assigned_to_user_id == member_id, Deal.is_deleted.is_(False))
                    .order_by(Deal.id.desc())
                )
            )
            .scalars()
            .all()
        )
        tickets = list(
            (
                await db.execute(
                    select(Ticket)
                    .where(Ticket.assigned_to_user_id == member_id, Ticket.is_deleted.is_(False))
                    .order_by(Ticket.id.desc())
                )
            )
            .scalars()
            .all()
        )
        contacts = list(
            (
                await db.execute(
                    select(Contact)
                    .where(Contact.owner_id == member_id, Contact.is_deleted.is_(False))
                    .order_by(Contact.id.desc())
                )
            )
            .scalars()
            .all()
        )
        return deals, tickets, contacts

    async def get_member_owned_counts(
        self, db: AsyncSession, member_id: int
    ) -> tuple[int, int, int]:
        """Count non-deleted deals, tickets, and contacts assigned to a team member."""
        deals_count = (
            await db.scalar(
                select(func.count(Deal.id)).where(
                    Deal.assigned_to_user_id == member_id,
                    Deal.is_deleted.is_(False),
                )
            )
            or 0
        )
        tickets_count = (
            await db.scalar(
                select(func.count(Ticket.id)).where(
                    Ticket.assigned_to_user_id == member_id,
                    Ticket.is_deleted.is_(False),
                )
            )
            or 0
        )
        contacts_count = (
            await db.scalar(
                select(func.count(Contact.id)).where(
                    Contact.owner_id == member_id,
                    Contact.is_deleted.is_(False),
                )
            )
            or 0
        )
        return int(deals_count), int(tickets_count), int(contacts_count)


team_service = TeamService()
