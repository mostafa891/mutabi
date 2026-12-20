import logging
from collections.abc import Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.event_bus import event_bus
from nexuscrm.core.events import CustomerEvent, EventTypes
from nexuscrm.core.exceptions import ContactNotFoundError, DuplicateContactError
from nexuscrm.core.security import sanitize_csv_cell
from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.modules.contacts.repository import ContactRepository, contact_repository
from nexuscrm.modules.contacts.schemas import (
    ContactCreate,
    ContactFilter,
    ContactUpdate,
    normalize_phone_e164,  # noqa: F401
)

logger = logging.getLogger(__name__)


class ContactService:
    """
    Contact service layer handling business logic, duplicate checks,
    and logging while delegating persistence to `ContactRepository`.
    """

    def __init__(self, contact_repo: ContactRepository = contact_repository):
        self.contact_repo = contact_repo

    async def create_contact(
        self,
        db: AsyncSession,
        contact_in: ContactCreate,
    ) -> Contact:
        """
        Create a new contact:
        1. Verify no active contact exists with the same email.
        2. Verify no active contact exists with the same phone.
        3. Persist the new contact, enqueue embedding, and publish `CONTACT_CREATED`.
        """
        # 1. التحقق من السجلات النشطة (منع التكرار النشط)
        if contact_in.email:
            if await self.contact_repo.exists_by_email(db, contact_in.email):
                raise DuplicateContactError("البريد الإلكتروني", contact_in.email)

        if contact_in.phone:
            if await self.contact_repo.exists_by_phone(db, contact_in.phone):
                raise DuplicateContactError("رقم الهاتف", contact_in.phone)

        new_contact = Contact(
            name=contact_in.name,
            phone=contact_in.phone,
            email=contact_in.email,
            stage=contact_in.stage,
            source=contact_in.source,
            notes=contact_in.notes,
            company=contact_in.company,
            job_title=contact_in.job_title,
            owner_id=contact_in.owner_id,
            priority=contact_in.priority,
            last_contacted_at=contact_in.last_contacted_at,
            custom_fields=contact_in.custom_fields,
        )
        created = await self.contact_repo.create(db, new_contact)
        logger.info(
            f"تم إنشاء عميل جديد بنجاح: id={created.id}, name='{created.name}', stage={created.stage.value}"
        )
        try:
            from nexuscrm.workers.queue import enqueue_contact_embedding

            await enqueue_contact_embedding(created.id)
        except Exception:
            pass

        # نشر حدث تسجيل عميل جديد في الناقل الحدثي المركزي (يتولى إطلاق مسارات العمل وإعادة الفهرسة)
        try:
            await event_bus.publish(
                CustomerEvent(
                    name=EventTypes.CONTACT_CREATED,
                    contact_id=created.id,
                    actor_user_id=created.owner_id,
                    payload={
                        "contact_id": created.id,
                        "name": created.name,
                        "email": created.email,
                        "phone": created.phone,
                        "stage": created.stage.value,
                        "company": created.company,
                        "source": (
                            created.source.value
                            if hasattr(created.source, "value")
                            else str(created.source)
                        ),
                    },
                ),
                db=db,
            )
        except Exception as exc:
            logger.warning(
                "فشل نشر حدث العميل الجديد في الناقل الحدثي [id=%s]: %s", created.id, exc
            )

        return created

    async def get_contact(
        self,
        db: AsyncSession,
        contact_id: int,
        include_deleted: bool = False,
    ) -> Contact:
        """Fetch a contact by ID or raise `ContactNotFoundError` if missing."""
        contact = await self.contact_repo.get_by_id(db, contact_id, include_deleted=include_deleted)
        if not contact:
            logger.warning(f"محاولة الوصول لعميل غير موجود: id={contact_id}")
            raise ContactNotFoundError(contact_id)
        return contact

    async def update_contact(
        self,
        db: AsyncSession,
        contact_id: int,
        contact_in: ContactUpdate,
    ) -> Contact:
        """
        Partially update a contact:
        - Validate email and phone uniqueness against other active contacts.
        - Apply only the fields explicitly provided in `contact_in`.
        """
        contact = await self.get_contact(db, contact_id)
        update_data = contact_in.model_dump(exclude_unset=True)

        if (
            "email" in update_data
            and update_data["email"]
            and update_data["email"] != contact.email
        ):
            if await self.contact_repo.exists_by_email(
                db, update_data["email"], exclude_id=contact_id
            ):
                raise DuplicateContactError("البريد الإلكتروني", update_data["email"])

        if (
            "phone" in update_data
            and update_data["phone"]
            and update_data["phone"] != contact.phone
        ):
            if await self.contact_repo.exists_by_phone(
                db, update_data["phone"], exclude_id=contact_id
            ):
                raise DuplicateContactError("رقم الهاتف", update_data["phone"])

        for field, value in update_data.items():
            setattr(contact, field, value)

        updated = await self.contact_repo.update(db, contact)
        logger.info(
            f"تم تحديث بيانات العميل بنجاح: id={updated.id}, fields={list(update_data.keys())}"
        )
        if {"name", "company", "job_title", "notes"} & set(update_data.keys()):
            try:
                from nexuscrm.workers.queue import enqueue_contact_embedding

                await enqueue_contact_embedding(updated.id)
            except Exception:
                pass
        return updated

    async def update_stage(
        self,
        db: AsyncSession,
        contact_id: int,
        new_stage: ContactStage,
    ) -> Contact:
        """Update a contact's sales pipeline stage (Kanban stage update)."""
        contact = await self.get_contact(db, contact_id)
        old_stage = contact.stage
        if old_stage != new_stage:
            contact.stage = new_stage
            await self.contact_repo.update(db, contact)
            logger.info(
                f"تم تغيير مرحلة العميل: id={contact.id}, from='{old_stage.value}' to='{new_stage.value}'"
            )
        return contact

    async def guard_contact_deletion(self, db: AsyncSession, contact_id: int) -> None:
        """Block contact deletion if active deals or open tickets exist, using an atomic row lock."""
        from fastapi import HTTPException
        from sqlalchemy import func, select

        from nexuscrm.modules.contacts.models import Contact
        from nexuscrm.modules.pipeline.models import Deal
        from nexuscrm.modules.tickets.models import Ticket, TicketStatus

        # قفل صف العميل ذرياً لمنع إضافة صفقات أو تذاكر متزامنة أثناء فحص الحذف (TOCTOU Orphan Protection)
        lock_stmt = (
            select(Contact)
            .where(Contact.id == contact_id, Contact.is_deleted.is_(False))
            .with_for_update()
        )
        locked_contact = (await db.execute(lock_stmt)).scalar_one_or_none()
        if not locked_contact:
            raise ContactNotFoundError(contact_id)

        active_deals_count = await db.scalar(
            select(func.count(Deal.id)).where(
                Deal.contact_id == contact_id,
                Deal.is_deleted.is_(False),
                Deal.stage.notin_(["won", "lost"]),
            )
        )

        if isinstance(active_deals_count, int) and active_deals_count > 0:
            raise HTTPException(
                status_code=409,
                detail=f"لا يمكن نقل العميل للسلة لوجود ({active_deals_count}) صفقات نشطة مرتبطة به في مسار المبيعات.",
            )

        open_tickets_count = await db.scalar(
            select(func.count(Ticket.id)).where(
                Ticket.contact_id == contact_id,
                Ticket.is_deleted.is_(False),
                Ticket.status.in_(
                    [TicketStatus.OPEN, TicketStatus.IN_PROGRESS, TicketStatus.PENDING_CUSTOMER]
                ),
            )
        )
        if isinstance(open_tickets_count, int) and open_tickets_count > 0:
            raise HTTPException(
                status_code=409,
                detail=f"لا يمكن نقل العميل للسلة لوجود ({open_tickets_count}) تذاكر دعم فني مفتوحة باسمه.",
            )

    async def verify_contact_access_scope(
        self,
        db: AsyncSession,
        contact: Contact,
        user: Any,
        require_write: bool = False,
    ) -> None:
        """
        Enforce derived contact access scope:
        - ROOT / ADMIN: full read and write access to all contacts.
        - VIEWER: read-only access to all contacts.
        - AGENT:
          * Write access if `contact.owner_id == user.id` or unassigned.
          * Read access if owner, or via derived ownership (assigned deal or ticket).
        """
        from fastapi import HTTPException, status
        from sqlalchemy import select

        from nexuscrm.modules.auth.models import UserRole
        from nexuscrm.modules.pipeline.models import Deal
        from nexuscrm.modules.tickets.models import Ticket

        role_val = user.role.value if hasattr(user.role, "value") else str(user.role)
        if role_val in (UserRole.ROOT.value, UserRole.ADMIN.value, "root", "admin"):
            return

        if role_val in (UserRole.VIEWER.value, "viewer"):
            if require_write:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="حساب المشاهدة (VIEWER) لا يملك صلاحية التعديل على بيانات العميل.",
                )
            return

        # فحص المالك المباشر (AGENT Scope)
        if contact.owner_id == user.id or contact.owner_id is None:
            return

        if require_write:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="لا تملك صلاحية تعديل البيانات الأساسية لعميل يتبع مندوباً آخر.",
            )

        # فحص الملكية المشتقة للقراءة (Derived Read Access)
        deal_exists = await db.scalar(
            select(
                select(Deal.id)
                .where(
                    Deal.contact_id == contact.id,
                    Deal.assigned_to_user_id == user.id,
                    Deal.is_deleted.is_(False),
                )
                .exists()
            )
        )
        if deal_exists:
            return

        ticket_exists = await db.scalar(
            select(
                select(Ticket.id)
                .where(
                    Ticket.contact_id == contact.id,
                    Ticket.assigned_to_user_id == user.id,
                    Ticket.is_deleted.is_(False),
                )
                .exists()
            )
        )
        if ticket_exists:
            return

        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="عذراً، هذا العميل مسند لموظف آخر وخارج نطاق صلاحياتك المباشرة.",
        )

    async def soft_delete_contact(
        self,
        db: AsyncSession,
        contact_id: int,
    ) -> Contact:
        """
        Soft-delete a contact by moving it to the trash:
        - Enforces deletion guards (blocks contacts with active deals or open tickets).
        - Cascades soft deletion atomically to closed deals and remaining tickets.
        """
        await self.guard_contact_deletion(db, contact_id)
        contact = await self.get_contact(db, contact_id)
        deleted = await self.contact_repo.soft_delete(db, contact)

        # أرشفة وحذف صفقات وتذاكر العميل ناعماً
        from datetime import UTC, datetime

        from sqlalchemy import select

        from nexuscrm.modules.pipeline.models import Deal
        from nexuscrm.modules.tickets.models import Ticket

        now = datetime.now(UTC)

        deals_stmt = select(Deal).where(Deal.contact_id == contact_id, Deal.is_deleted.is_(False))
        deals_res = await db.execute(deals_stmt)
        deals = deals_res.scalars().all() if hasattr(deals_res, "scalars") else []
        for deal in deals:
            deal.is_deleted = True
            deal.deleted_at = now

        tickets_stmt = select(Ticket).where(
            Ticket.contact_id == contact_id, Ticket.is_deleted.is_(False)
        )
        tickets_res = await db.execute(tickets_stmt)
        tickets = tickets_res.scalars().all() if hasattr(tickets_res, "scalars") else []
        for ticket in tickets:
            ticket.is_deleted = True
            ticket.deleted_at = now

        await db.commit()

        logger.info(
            f"تم حذف العميل ناعماً مع أرشفة صفقاته وتذاكره: id={deleted.id}, name='{deleted.name}'"
        )
        return deleted

    async def restore_contact(
        self,
        db: AsyncSession,
        contact_id: int,
    ) -> Contact:
        """
        Restore a soft-deleted contact from the trash:
        - Ensures no active contact holds the same email or phone to avoid conflicts.
        - Cascades restoration to the contact's soft-deleted deals and tickets.
        """
        contact = await self.get_contact(db, contact_id, include_deleted=True)

        if contact.email:
            existing_active_email = await self.contact_repo.get_by_email(db, contact.email)
            if existing_active_email and existing_active_email.id != contact.id:
                raise DuplicateContactError(
                    "البريد الإلكتروني",
                    f"{contact.email} — مسجل حالياً مع العميل النشط '{existing_active_email.name}'",
                )

        if contact.phone:
            existing_active_phone = await self.contact_repo.get_by_phone(db, contact.phone)
            if existing_active_phone and existing_active_phone.id != contact.id:
                raise DuplicateContactError(
                    "رقم الهاتف",
                    f"{contact.phone} — مسجل حالياً مع العميل النشط '{existing_active_phone.name}'",
                )

        restored = await self.contact_repo.restore(db, contact)

        # استرجاع صفقات وتذاكر العميل المرتبطة
        from sqlalchemy import select

        from nexuscrm.modules.pipeline.models import Deal
        from nexuscrm.modules.tickets.models import Ticket

        deals_stmt = select(Deal).where(Deal.contact_id == contact_id, Deal.is_deleted.is_(True))
        deals_res = await db.execute(deals_stmt)
        for deal in deals_res.scalars().all():
            deal.is_deleted = False
            deal.deleted_at = None

        tickets_stmt = select(Ticket).where(
            Ticket.contact_id == contact_id, Ticket.is_deleted.is_(True)
        )
        tickets_res = await db.execute(tickets_stmt)
        for ticket in tickets_res.scalars().all():
            ticket.is_deleted = False
            ticket.deleted_at = None

        await db.commit()

        logger.info(
            f"تم استرجاع العميل وصفقاته وتذاكره بنجاح: id={restored.id}, name='{restored.name}'"
        )
        return restored

    async def hard_delete_contact(
        self,
        db: AsyncSession,
        contact_id: int,
    ) -> None:
        """Permanently delete a contact from the database."""
        contact = await self.get_contact(db, contact_id, include_deleted=True)
        await self.contact_repo.hard_delete(db, contact)
        logger.warning(
            f"تم حذف العميل نهائياً من قاعدة البيانات: id={contact_id}, name='{contact.name}'"
        )

    async def list_contacts(
        self,
        db: AsyncSession,
        filter_params: ContactFilter,
    ) -> tuple[Sequence[Contact], int]:
        """List contacts matching search, filter, and sorting criteria along with total count."""
        return await self.contact_repo.search(
            db=db,
            query=filter_params.query,
            stage=filter_params.stage,
            source=filter_params.source,
            owner_id=filter_params.owner_id,
            priority=filter_params.priority,
            health_category=filter_params.health_category,
            sort_by=filter_params.sort_by,
            sort_order=filter_params.sort_order,
            include_deleted=filter_params.include_deleted,
            only_deleted=filter_params.only_deleted,
            skip=filter_params.skip,
            limit=filter_params.limit,
        )

    async def list_all(
        self,
        db: AsyncSession,
        limit: int = 100,
        skip: int = 0,
    ) -> Sequence[Contact]:
        """Return an unfiltered list of contacts for dropdown selectors."""
        return await self.contact_repo.list_all(db, limit=limit, skip=skip)

    async def bulk_update_stage(
        self,
        db: AsyncSession,
        contact_ids: list[int],
        stage: ContactStage,
    ) -> int:
        """Bulk-update the pipeline stage for multiple contacts."""
        count = await self.contact_repo.bulk_update_stage(db, contact_ids, stage)
        logger.info(f"تم تحديث مرحلة {count} عملاء إلى {stage.value}")
        return count

    async def bulk_soft_delete(
        self,
        db: AsyncSession,
        contact_ids: list[int],
    ) -> int:
        """Bulk soft-delete contacts while protecting those with active deals or open tickets."""
        if not contact_ids:
            return 0

        from fastapi import HTTPException
        from sqlalchemy import select

        from nexuscrm.modules.pipeline.models import Deal
        from nexuscrm.modules.tickets.models import Ticket, TicketStatus

        # العثور على العملاء المرتبطين بصفقات نشطة
        deals_stmt = (
            select(Deal.contact_id)
            .where(
                Deal.contact_id.in_(contact_ids),
                Deal.is_deleted.is_(False),
                Deal.stage.notin_(["won", "lost"]),
            )
            .distinct()
        )
        res_deals = await db.execute(deals_stmt)
        try:
            raw_deals = res_deals.scalars().all()
        except Exception:
            raw_deals = []
        blocked_by_deals = set(raw_deals)

        # العثور على العملاء المرتبطين بتذاكر مفتوحة
        tickets_stmt = (
            select(Ticket.contact_id)
            .where(
                Ticket.contact_id.in_(contact_ids),
                Ticket.is_deleted.is_(False),
                Ticket.status.in_(
                    [TicketStatus.OPEN, TicketStatus.IN_PROGRESS, TicketStatus.PENDING_CUSTOMER]
                ),
            )
            .distinct()
        )
        res_tickets = await db.execute(tickets_stmt)
        try:
            raw_tickets = res_tickets.scalars().all()
        except Exception:
            raw_tickets = []
        blocked_by_tickets = set(raw_tickets)

        blocked_ids = blocked_by_deals.union(blocked_by_tickets)
        deletable_ids = [cid for cid in contact_ids if cid not in blocked_ids]

        if not deletable_ids:
            if blocked_ids:
                raise HTTPException(
                    status_code=409,
                    detail=f"تعذر الحذف الجماعي: كافة العملاء المحددين ({len(blocked_ids)}) يمتلكون صفقات نشطة أو تذاكر دعم فني مفتوحة.",
                )
            return 0

        count = await self.contact_repo.bulk_soft_delete(db, deletable_ids)
        logger.info(
            "تم نقل %d عملاء إلى سلة المحذوفات بنجاح (تم حماية %d عملاء لارتباطهم ببيانات نشطة)",
            count,
            len(blocked_ids),
        )
        return count

    async def stream_contacts_csv(
        self,
        db: AsyncSession,
        filter_params: ContactFilter,
        chunk_size: int = 500,
    ):
        """
        Stream a CSV export via an async chunked generator:
        - Yields a UTF-8 BOM and header row immediately.
        - Queries records in batches to prevent OOM on large datasets.
        - Sanitizes every cell against CSV formula injection (CWE-1236).
        """
        import csv
        import io

        header_output = io.StringIO()
        header_output.write("\ufeff")
        writer = csv.writer(header_output)
        writer.writerow(
            [
                "المعرف",
                "اسم العميل",
                "الشركة",
                "المسمى الوظيفي",
                "رقم الهاتف",
                "البريد الإلكتروني",
                "المرحلة",
                "الأولوية",
                "المصدر",
                "إجمالي قيمة الصفقات (ر.س)",
                "عدد الصفقات النشطة",
                "المسؤول",
                "تاريخ الإضافة",
                "آخر تواصل",
                "ملاحظات",
            ]
        )
        yield header_output.getvalue()

        stage_labels = {
            ContactStage.LEAD: "عميل محتمل",
            ContactStage.QUALIFIED: "مؤهل",
            ContactStage.PROPOSAL: "تقديم عرض",
            ContactStage.NEGOTIATION: "قيد التفاوض",
            ContactStage.WON: "صفقة ناجحة",
            ContactStage.LOST: "صفقة خاسرة",
        }

        priority_labels = {
            "high": "مرتفعة",
            "medium": "متوسطة",
            "low": "منخفضة",
        }

        skip = 0
        while True:
            batch, _ = await self.contact_repo.search(
                db=db,
                query=filter_params.query,
                stage=filter_params.stage,
                source=filter_params.source,
                priority=filter_params.priority,
                owner_id=filter_params.owner_id,
                include_deleted=filter_params.include_deleted,
                skip=skip,
                limit=chunk_size,
            )
            if not batch:
                break

            chunk_output = io.StringIO()
            chunk_writer = csv.writer(chunk_output)
            for c in batch:
                deals_val = str(c.total_deals_value)
                deals_cnt = c.active_deals_count
                owner_name = (
                    (
                        getattr(c.owner, "full_name", None)
                        or getattr(c.owner, "name", None)
                        or "غير معين"
                    )
                    if c.owner
                    else "غير معين"
                )
                stage_str = stage_labels.get(
                    c.stage, c.stage.value if hasattr(c.stage, "value") else str(c.stage)
                )
                priority_str = priority_labels.get(c.priority, c.priority or "متوسطة")
                created_str = c.created_at.strftime("%Y-%m-%d %H:%M") if c.created_at else ""
                contacted_str = (
                    c.last_contacted_at.strftime("%Y-%m-%d %H:%M") if c.last_contacted_at else ""
                )

                chunk_writer.writerow(
                    [
                        sanitize_csv_cell(c.id),
                        sanitize_csv_cell(c.name),
                        sanitize_csv_cell(c.company or ""),
                        sanitize_csv_cell(c.job_title or ""),
                        sanitize_csv_cell(c.phone or ""),
                        sanitize_csv_cell(c.email or ""),
                        sanitize_csv_cell(stage_str),
                        sanitize_csv_cell(priority_str),
                        sanitize_csv_cell(
                            c.source.value if hasattr(c.source, "value") else str(c.source)
                        ),
                        sanitize_csv_cell(deals_val),
                        sanitize_csv_cell(deals_cnt),
                        sanitize_csv_cell(owner_name),
                        sanitize_csv_cell(created_str),
                        sanitize_csv_cell(contacted_str),
                        sanitize_csv_cell(c.notes or ""),
                    ]
                )
            yield chunk_output.getvalue()
            skip += chunk_size
            if len(batch) < chunk_size:
                break

    async def export_contacts_csv(
        self,
        db: AsyncSession,
        filter_params: ContactFilter,
    ) -> str:
        """
        Generate a complete UTF-8 CSV string with BOM for matching contacts.
        Collects chunks from `stream_contacts_csv` for legacy callers.
        """
        parts = []
        async for chunk in self.stream_contacts_csv(db, filter_params):
            parts.append(chunk)
        return "".join(parts)

    async def get_pipeline_stats(self, db: AsyncSession) -> dict[str, int]:
        """Return contact counts per pipeline stage for the Kanban board and dashboard."""
        return await self.contact_repo.count_by_stage(db)

    async def count_active(self, db: AsyncSession) -> int:
        """Return the total count of active contacts directly from PostgreSQL."""
        return await self.contact_repo.count_active(db)

    async def get_deleted_count(self, db: AsyncSession) -> int:
        """Return the total count of soft-deleted contacts in the trash."""
        return await self.contact_repo.count_deleted(db)

    async def get_kanban_board_data(self, db: AsyncSession) -> dict[str, Any]:
        """Fetch Kanban board data: contacts grouped by stage with stage counts."""
        grouped_contacts = await self.contact_repo.get_contacts_grouped_by_stage(db)
        stage_counts = await self.contact_repo.count_by_stage(db)
        total_active = await self.contact_repo.count_active(db)
        return {
            "grouped_contacts": grouped_contacts,
            "stage_counts": stage_counts,
            "total_active": total_active,
            "stages": list(ContactStage),
        }

    async def find_potential_duplicates(
        self,
        db: AsyncSession,
        name: str | None = None,
        company: str | None = None,
        email: str | None = None,
        phone: str | None = None,
        exclude_id: int | None = None,
        limit: int = 5,
    ) -> list[tuple[Contact, float, str]]:
        """Detect potential duplicate contacts via exact and fuzzy text matching."""
        return await self.contact_repo.find_potential_duplicates(
            db=db,
            name=name,
            company=company,
            email=email,
            phone=phone,
            exclude_id=exclude_id,
            limit=limit,
        )

    async def merge_contacts(
        self,
        db: AsyncSession,
        primary_id: int,
        secondary_id: int,
        field_updates: dict[str, Any] | None = None,
        append_notes: bool = True,
        actor_user_id: int | None = None,
    ) -> dict[str, Any]:
        """
        Merge two duplicate contacts via the repository, publish the merge event,
        and enqueue embedding regeneration.
        """
        result = await self.contact_repo.merge_contacts(
            db=db,
            primary_id=primary_id,
            secondary_id=secondary_id,
            field_updates=field_updates,
            append_notes=append_notes,
        )

        try:
            from nexuscrm.core.events import CustomerEvent, EventTypes

            await event_bus.publish(
                CustomerEvent(
                    name=EventTypes.CONTACT_UPDATED,
                    contact_id=primary_id,
                    actor_user_id=actor_user_id,
                    payload={
                        "action": "merge",
                        "merged_secondary_id": secondary_id,
                        "deals_migrated": result["deals_migrated"],
                        "tickets_migrated": result["tickets_migrated"],
                    },
                ),
                db=db,
            )
        except Exception as exc:
            logger.warning("فشل نشر حدث دمج العميل: %s", exc)

        try:
            from nexuscrm.workers.queue import enqueue_contact_embedding

            await enqueue_contact_embedding(primary_id)
        except Exception as exc:
            logger.debug("تجاهل جدولة التضمين بعد الدمج: %s", exc)

        return result


# كائن عام جاهز للحقن في الـ Routers
contact_service = ContactService()


async def guard_and_soft_delete_contact(
    db: AsyncSession, contact_id: int, actor: Any = None
) -> None:
    """Ensure no active deals or open tickets exist, then safely soft-delete the contact."""
    await contact_service.soft_delete_contact(db, contact_id)


async def verify_contact_access_scope(
    db: AsyncSession, contact: Contact, user: Any, require_write: bool = False
) -> None:
    """Verify user access scope (direct/derived read or write) for a contact."""
    await contact_service.verify_contact_access_scope(
        db, contact, user, require_write=require_write
    )
