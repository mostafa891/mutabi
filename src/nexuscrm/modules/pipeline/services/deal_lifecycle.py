"""
=============================================================================
Service: DealLifecycleService
=============================================================================
Single Responsibility:
    Manage deal stage transitions, enforce transition guards, and publish domain events.

State Machine & Invariants Contract:
    [Lead / Qualified / Proposal / Negotiation] --(move_to: WON)----> [WON]
        * Guard: value > 0 and contact_id is not None
        * Side Effects: Emit DEAL_WON event -> Triggers Vector Reindexing

    [Any Active Stage] --(move_to: LOST)--------------------------> [LOST]
        * Guard: lost_reason is not None and len(lost_reason.strip()) >= 3
        * Side Effects: Emit DEAL_LOST event

    [WON] --(attempt downgrade: LOST)-----------------------------> [BLOCKED for non-admin]
        * Guard: Agents cannot downgrade a WON deal to LOST (ADMIN/ROOT only with lost_reason)

Strict Prohibitions:
    - Do not write raw SQL queries directly (use DealRepository).
    - Do not invoke external protocols (SMTP, Telegram, ARQ) directly (use EventBus).
=============================================================================
"""

import logging
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from nexuscrm.core.config import settings
from nexuscrm.core.event_bus import event_bus
from nexuscrm.core.events import CustomerEvent, EventTypes
from nexuscrm.core.exceptions import (
    ContactNotFoundError,
    DealInvariantViolationError,
    DealNotFoundError,
)
from nexuscrm.core.pipeline_config import STAGE_DEFAULT_PROBABILITIES
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.modules.contacts.repository import ContactRepository, contact_repository
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.pipeline.repository import DealRepository, deal_repository
from nexuscrm.modules.pipeline.schemas import DealCreate, DealUpdate

logger = logging.getLogger(__name__)


def _to_naive_utc(dt: datetime | None) -> datetime | None:
    """Safely convert a datetime to naive UTC for timestamp-without-timezone columns."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(UTC).replace(tzinfo=None)
    return dt


class DealLifecycleService:
    """Service managing deal lifecycles and Kanban stage transitions."""

    def __init__(
        self,
        deal_repo: DealRepository | None = None,
        contact_repo: ContactRepository | None = None,
    ):
        self.deal_repo = deal_repo or deal_repository
        self.contact_repo = contact_repo or contact_repository

    async def get_deal(
        self,
        db: AsyncSession,
        deal_id: int,
        include_deleted: bool = False,
    ) -> Deal:
        """Fetch a deal by ID or raise DealNotFoundError if missing."""
        deal = await self.deal_repo.get_by_id(db, deal_id, include_deleted=include_deleted)
        if not deal:
            raise DealNotFoundError(deal_id)
        return deal

    async def get_contact_deals(
        self,
        db: AsyncSession,
        contact_id: int,
        include_deleted: bool = False,
    ) -> list[Deal]:
        """Fetch all deals belonging to a specific contact."""
        return await self.deal_repo.get_by_contact_id(
            db, contact_id, include_deleted=include_deleted
        )

    async def create_deal(
        self,
        db: AsyncSession,
        deal_in: DealCreate,
    ) -> Deal:
        """Create a new sales deal linked to a contact."""
        # قفل صف العميل ذرياً (Row-Level Lock عبر with_for_update) لمنع سباقات البيانات (TOCTOU Race Conditions)
        stmt = (
            select(Contact)
            .where(Contact.id == deal_in.contact_id, Contact.is_deleted.is_(False))
            .with_for_update()
        )
        res = await db.execute(stmt)
        contact = res.scalar_one_or_none()
        if not contact:
            raise ContactNotFoundError(deal_in.contact_id)

        # منع تكرار نفس عنوان الصفقة المفتوحة لنفس العميل مباشرة عبر استعلام EXISTS في PostgreSQL
        if await self.deal_repo.exists_open_deal_with_title(db, deal_in.contact_id, deal_in.title):
            raise ValueError(
                f"توجد بالفعل صفقة نشطة ومفتوحة بنفس العنوان '{deal_in.title}' لهذا العميل."
            )

        # حظر إنشاء صفقة فائزة بقيمة صفرية أو سالبة (Anti-Exploit: 0 SAR WON Deal Gaming)
        if deal_in.stage == ContactStage.WON and deal_in.value <= Decimal("0.00"):
            raise ValueError(
                "لا يمكن إنشاء صفقة في مرحلة الفوز (WON) بقيمة مالية تساوي صفراً أو أقل."
            )

        # الاحتمالية: اعتماد تقدير المستخدم؛ وإذا تُركت دون تحديد يُعتمد الاقتراح الاسترشادي
        probability = (
            deal_in.probability
            if deal_in.probability is not None
            else STAGE_DEFAULT_PROBABILITIES.get(deal_in.stage, 50)
        )

        currency = deal_in.currency or settings.DEFAULT_CURRENCY

        # توليد الرمز المرجعي التسلسلي DL-YYYY-XXXX تلقائياً بأمان لمنع أي تضارب
        reference_id = deal_in.reference_id
        if not reference_id:
            try:
                if db.bind and hasattr(db.bind, "dialect") and db.bind.dialect.name == "postgresql":
                    await db.execute(text("SELECT pg_advisory_xact_lock(742190)"))
            except Exception:
                pass

            year = datetime.now(UTC).year
            from sqlalchemy import func

            max_id_stmt = select(func.coalesce(func.max(Deal.id), 0))
            max_id = (await db.execute(max_id_stmt)).scalar() or 0
            candidate_num = max_id + 1
            reference_id = f"DL-{year}-{candidate_num:04d}"
            # ضمان عدم وجود تضارب مسبق مع السجلات
            while (
                await db.execute(select(Deal.id).where(Deal.reference_id == reference_id))
            ).scalar_one_or_none():
                candidate_num += 1
                reference_id = f"DL-{year}-{candidate_num:04d}"

        deal = Deal(
            title=deal_in.title,
            reference_id=reference_id,
            value=deal_in.value,
            currency=currency,
            stage=deal_in.stage,
            probability=probability,
            expected_close_date=_to_naive_utc(deal_in.expected_close_date),
            next_action_at=_to_naive_utc(deal_in.next_action_at),
            notes=deal_in.notes,
            lost_reason=deal_in.lost_reason,
            ai_detected_loss_reason=deal_in.ai_detected_loss_reason,
            contact_id=deal_in.contact_id,
            assigned_to_user_id=deal_in.assigned_to_user_id,
            custom_fields=deal_in.custom_fields,
        )
        created_deal = await self.deal_repo.create(db, deal)

        # مزامنة مرحلة العميل مع الصفقة المنشأة مع حماية العميل الفائز (WON) من التراجع
        if contact.stage != deal_in.stage:
            if contact.stage != ContactStage.WON:
                contact.stage = deal_in.stage
                await self.contact_repo.update(db, contact)

        logger.info(
            f"تم إنشاء صفقة جديدة بنجاح: id={created_deal.id}, title='{created_deal.title}'"
        )

        # نشر حدث إنشاء الصفقة في الناقل الحدثي المركزي
        stage_val = (
            created_deal.stage.value
            if hasattr(created_deal.stage, "value")
            else str(created_deal.stage)
        )
        await event_bus.publish(
            CustomerEvent(
                name=EventTypes.DEAL_CREATED,
                contact_id=created_deal.contact_id,
                actor_user_id=created_deal.assigned_to_user_id,
                payload={
                    "deal_id": created_deal.id,
                    "title": created_deal.title,
                    "value": float(created_deal.value or 0),
                    "currency": created_deal.currency,
                    "stage": stage_val,
                },
            ),
            db=db,
        )

        return created_deal

    def _validate_deal_lockdown_invariants(
        self,
        deal: Deal,
        update_data: dict,
        is_admin_or_root: bool,
    ) -> None:
        """Validate closed-deal lockdown invariants, financial fields, and loss reasons (Rules 8-9)."""
        if deal.stage in (ContactStage.WON, ContactStage.LOST):
            financial_fields = {"value", "currency"}
            attempted_financial = financial_fields.intersection(update_data.keys())
            if attempted_financial and not is_admin_or_root:
                for f in attempted_financial:
                    if getattr(deal, f) != update_data[f]:
                        raise DealInvariantViolationError(
                            f"لا يمكن تعديل الحقول المالية ({f}) لصفقة مغلقة ({deal.stage.value}) إلا بواسطة مدير النظام."
                        )

            if "stage" in update_data and update_data["stage"] != deal.stage:
                if not is_admin_or_root:
                    raise DealInvariantViolationError(
                        f"لا يمكن تغيير مرحلة صفقة مغلقة ({deal.stage.value}) إلا بواسطة مدير النظام."
                    )

        if "stage" in update_data and update_data["stage"] != deal.stage:
            target_stage = update_data["stage"]
            if target_stage == ContactStage.LOST:
                lost_reason = update_data.get("lost_reason") or deal.lost_reason
                if not lost_reason or len(str(lost_reason).strip()) < 3:
                    raise DealInvariantViolationError(
                        "يجب تحديد سبب خسارة الصفقة (3 أحرف على الأقل) عند نقلها لمرحلة LOST."
                    )
            elif target_stage == ContactStage.WON:
                deal_val = update_data.get("value") if "value" in update_data else deal.value
                if not deal_val or deal_val <= Decimal("0.00"):
                    raise DealInvariantViolationError(
                        "لا يمكن نقل الصفقة لمرحلة الفوز (WON) بقيمة مالية تساوي صفراً."
                    )

    async def update_deal(
        self,
        db: AsyncSession,
        deal_id: int,
        deal_in: DealUpdate,
        actor: User | None = None,
    ) -> Deal:
        """Partially update deal fields while enforcing closed-deal lockdown rules (Rules 8-9)."""
        deal = await self.get_deal(db, deal_id)
        update_data = deal_in.model_dump(exclude_unset=True)

        is_admin_or_root = bool(actor and actor.role in (UserRole.ADMIN, UserRole.ROOT))
        self._validate_deal_lockdown_invariants(deal, update_data, is_admin_or_root)

        if "contact_id" in update_data and update_data["contact_id"]:
            contact = await self.contact_repo.get_by_id(db, update_data["contact_id"])
            if not contact:
                raise ContactNotFoundError(update_data["contact_id"])

        if "title" in update_data and update_data["title"]:
            new_title = str(update_data["title"]).strip()
            target_contact_id = update_data.get("contact_id") or deal.contact_id
            target_stage = update_data.get("stage") or deal.stage
            if target_stage not in (ContactStage.WON, ContactStage.LOST):
                if await self.deal_repo.exists_open_deal_with_title(
                    db, target_contact_id, new_title, exclude_deal_id=deal.id
                ):
                    raise ValueError(
                        f"توجد بالفعل صفقة نشطة ومفتوحة بنفس العنوان '{new_title}' لهذا العميل."
                    )

        stage_changed = False
        target_stage_for_sync = None
        if "stage" in update_data and update_data["stage"] != deal.stage:
            stage_changed = True
            target_stage_for_sync = update_data["stage"]
            deal.stage_entered_at = datetime.now(UTC)

        if "expected_close_date" in update_data:
            update_data["expected_close_date"] = _to_naive_utc(update_data["expected_close_date"])
        if "next_action_at" in update_data:
            update_data["next_action_at"] = _to_naive_utc(update_data["next_action_at"])

        for field, value in update_data.items():
            setattr(deal, field, value)

        if stage_changed and target_stage_for_sync:
            await self._sync_contact_stage_on_deal_change(db, deal, target_stage_for_sync)

        updated = await self.deal_repo.update(db, deal)
        logger.info(f"تم تحديث بيانات الصفقة: id={updated.id}")
        return updated

    async def _sync_contact_stage_on_deal_change(
        self,
        db: AsyncSession,
        deal: Deal,
        new_stage: ContactStage,
        commit: bool = True,
    ) -> None:
        """Synchronize the linked contact's stage using upward promotion rules."""
        if not deal.contact_id:
            return
        contact = await self.contact_repo.get_by_id(db, deal.contact_id)
        if not contact:
            return

        changed = False
        if new_stage == ContactStage.WON:
            contact.stage = ContactStage.WON
            changed = True
        elif new_stage == ContactStage.LOST:
            has_other_active = False
            if contact.deals:
                has_other_active = any(
                    d.id != deal.id
                    and not getattr(d, "is_deleted", False)
                    and d.stage not in (ContactStage.WON, ContactStage.LOST)
                    for d in contact.deals
                )
            if not has_other_active and contact.stage != ContactStage.WON:
                contact.stage = ContactStage.LOST
                changed = True
        elif contact.stage not in (ContactStage.WON, new_stage):
            contact.stage = new_stage
            changed = True

        if changed:
            if commit:
                await self.contact_repo.update(db, contact)
            else:
                db.add(contact)
                await db.flush()

    async def update_stage(  # noqa: C901
        self,
        db: AsyncSession,
        deal_id: int,
        new_stage: ContactStage,
        lost_reason: str | None = None,
        actor: User | None = None,
        next_action_at: datetime | None = None,
        commit: bool = True,
    ) -> Deal:
        """
        Update a deal's stage in the sales pipeline:
        - Automatically sets probability on WON/LOST transitions.
        - Persists lost_reason when transitioning to LOST.
        - Synchronizes the linked contact's stage while protecting WON contacts from downgrades.
        - Updates stage_entered_at independently so note edits do not reset rotting timers.
        - Captures the dated exchange rate snapshot to base currency upon deal closure.
        - Blocks non-admin agents from downgrading WON deals to LOST (ADMIN/ROOT allowed with reason).
        """
        deal = await self.deal_repo.get_by_id_for_update(db, deal_id)
        if not deal:
            raise DealNotFoundError(deal_id)
        old_stage = deal.stage
        old_stage_str = old_stage.value if hasattr(old_stage, "value") else str(old_stage)
        new_stage_str = new_stage.value if hasattr(new_stage, "value") else str(new_stage)
        if old_stage != new_stage:
            # حظر تخفيض صفقة رابحة (WON) أو تغييرها (State Invariant Guard)
            if old_stage == ContactStage.WON and new_stage != ContactStage.WON:
                is_admin_or_root = bool(actor and actor.role in (UserRole.ADMIN, UserRole.ROOT))
                if new_stage == ContactStage.LOST:
                    if not is_admin_or_root:
                        raise DealInvariantViolationError(
                            "لا يمكن تخفيض أو تعديل مرحلة صفقة فائزة: لا يمكن للمندوب تحويل صفقة رابحة ومغلقة إلى خاسرة حفاظاً على السجلات المالية "
                            "(يمكن لمدير النظام فقط تعديلها مع ذكر سبب الخسارة)."
                        )
                    if not lost_reason or len(str(lost_reason).strip()) < 3:
                        raise DealInvariantViolationError(
                            "يجب تحديد سبب خسارة الصفقة (3 أحرف على الأقل) عند نقلها لمرحلة LOST."
                        )
                else:
                    raise DealInvariantViolationError(
                        "لا يمكن تخفيض أو تعديل مرحلة صفقة فائزة (WON) تم إغلاقها بنجاح."
                    )

            if new_stage == ContactStage.WON and deal.value <= Decimal("0.00"):
                raise DealInvariantViolationError(
                    "لا يمكن نقل الصفقة لمرحلة الفوز (WON) بقيمة مالية تساوي صفراً."
                )
            if new_stage == ContactStage.LOST and (
                not lost_reason or len(str(lost_reason).strip()) < 3
            ):
                raise DealInvariantViolationError(
                    "يجب تحديد سبب خسارة الصفقة (3 أحرف على الأقل) عند نقلها لمرحلة LOST."
                )

            deal.stage = new_stage
            # تحديث وقت دخول المرحلة الحقيقي المستقل
            deal.stage_entered_at = datetime.now(UTC)

            if new_stage in (ContactStage.WON, ContactStage.LOST):
                deal.next_action_at = None
            elif next_action_at is not None:
                now_utc = datetime.now(UTC)
                target_act = (
                    next_action_at if next_action_at.tzinfo else next_action_at.replace(tzinfo=UTC)
                )
                if target_act.date() < now_utc.date():
                    raise DealInvariantViolationError(
                        "تاريخ المتابعة القادم يجب أن يكون اليوم أو في المستقبل."
                    )
                deal.next_action_at = _to_naive_utc(target_act)

            if new_stage == ContactStage.WON:
                deal.probability = 100
                deal.lost_reason = None
                # تثبيت سعر الصرف المؤرخ للعملة الأساسية لحظة إغلاق الصفقة (Dated Exchange Rate Snapshot)
                base_curr = (getattr(settings, "DEFAULT_CURRENCY", "USD") or "USD").upper()
                deal_curr = (deal.currency or base_curr).upper()
                if deal_curr == base_curr:
                    deal.exchange_rate_to_base = Decimal("1.000000")
                elif (
                    deal.exchange_rate_to_base == Decimal("1.000000")
                    or deal.exchange_rate_to_base is None
                ):
                    default_rates = {
                        "USD": Decimal("1.000000"),
                        "EGP": Decimal("0.020500"),  # ~49 EGP per USD
                        "SAR": Decimal("0.266667"),  # 3.75 SAR per USD
                        "AED": Decimal("0.272260"),  # 3.67 AED per USD
                        "EUR": Decimal("1.085000"),
                        "KWD": Decimal("3.250000"),
                    }
                    if base_curr == "USD":
                        deal.exchange_rate_to_base = default_rates.get(
                            deal_curr, Decimal("1.000000")
                        )
                    elif base_curr == "EGP":
                        c_usd = default_rates.get(deal_curr, Decimal("1.000000"))
                        egp_usd = default_rates.get("EGP", Decimal("0.020500"))
                        deal.exchange_rate_to_base = round(c_usd / egp_usd, 6)
                    elif base_curr == "SAR":
                        c_usd = default_rates.get(deal_curr, Decimal("1.000000"))
                        sar_usd = default_rates.get("SAR", Decimal("0.266667"))
                        deal.exchange_rate_to_base = round(c_usd / sar_usd, 6)
                    else:
                        deal.exchange_rate_to_base = Decimal("1.000000")
            elif new_stage == ContactStage.LOST:
                deal.probability = 0
                if lost_reason:
                    deal.lost_reason = lost_reason.strip()
            else:
                deal.probability = STAGE_DEFAULT_PROBABILITIES.get(new_stage, 50)
                deal.lost_reason = None
            if commit:
                await self.deal_repo.update(db, deal)
            else:
                db.add(deal)
                await db.flush()

            await self._sync_contact_stage_on_deal_change(db, deal, new_stage, commit=commit)

            deal = await self.get_deal(db, deal_id)
            logger.info(
                f"تم تحديث مرحلة الصفقة: id={deal.id}, from='{old_stage_str}' to='{new_stage_str}', probability={deal.probability}%"
            )

            # نشر أحداث الدومين الموحدة عبر الناقل الحدثي المركزي (Event-Driven Reactive Core)
            await event_bus.publish(
                CustomerEvent(
                    name=EventTypes.DEAL_STAGE_CHANGED,
                    contact_id=deal.contact_id,
                    actor_user_id=deal.assigned_to_user_id,
                    payload={
                        "deal_id": deal.id,
                        "title": deal.title,
                        "value": float(deal.value or 0),
                        "currency": deal.currency,
                        "old_stage": old_stage_str,
                        "new_stage": new_stage_str,
                        "contact_id": deal.contact_id,
                        "lost_reason": deal.lost_reason,
                    },
                ),
                db=db,
            )

            # توثيق النشاط تلقائياً في الخط الزمني للعميل (Unified Activity Timeline)
            if deal.contact_id:
                try:
                    from nexuscrm.modules.interactions.models import Interaction, InteractionChannel

                    actor_name = actor.full_name or actor.email if actor else "النظام"
                    stage_trans = f"تم نقل الصفقة '{deal.title}' من مرحلة {old_stage_str} إلى مرحلة {new_stage_str} بواسطة {actor_name}."
                    if new_stage == ContactStage.LOST and deal.lost_reason:
                        stage_trans += f" (سبب الخسارة: {deal.lost_reason})"
                    timeline_interaction = Interaction(
                        contact_id=deal.contact_id,
                        user_id=actor.id if actor else None,
                        channel=InteractionChannel.NOTES,
                        summary=f"تحديث مرحلة صفقة: {deal.title}",
                        raw_text=stage_trans,
                        extracted_json={
                            "system_event": "deal_stage_changed",
                            "deal_id": deal.id,
                            "old_stage": old_stage_str,
                            "new_stage": new_stage_str,
                        },
                    )
                    res = db.add(timeline_interaction)
                    if hasattr(res, "__await__"):
                        await res
                    res_f = db.flush()
                    if hasattr(res_f, "__await__"):
                        await res_f
                except Exception as ex:
                    logger.warning(f"تعذر إنشاء نشاط زمني لتحديث مرحلة الصفقة: {ex}")

            # حدث خاص بفوز الصفقة (يستمع له محرك الفيكتور لإعادة الفهرسة وبوابة الإشعارات للمدير)
            if new_stage == ContactStage.WON and deal.contact_id:
                await event_bus.publish(
                    CustomerEvent(
                        name=EventTypes.DEAL_WON,
                        contact_id=deal.contact_id,
                        actor_user_id=deal.assigned_to_user_id,
                        payload={
                            "deal_id": deal.id,
                            "reference_id": deal.reference_id,
                            "title": deal.title,
                            "value": float(deal.value or 0),
                            "currency": deal.currency,
                        },
                    ),
                    db=db,
                )
            elif new_stage == ContactStage.LOST and deal.contact_id:
                await event_bus.publish(
                    CustomerEvent(
                        name=EventTypes.DEAL_LOST,
                        contact_id=deal.contact_id,
                        actor_user_id=deal.assigned_to_user_id,
                        payload={
                            "deal_id": deal.id,
                            "title": deal.title,
                            "value": float(deal.value or 0),
                            "lost_reason": deal.lost_reason,
                        },
                    ),
                    db=db,
                )

        return deal

    async def soft_delete_deal(
        self,
        db: AsyncSession,
        deal_id: int,
    ) -> Deal:
        """Soft-delete a deal."""
        deal = await self.get_deal(db, deal_id)
        deleted = await self.deal_repo.soft_delete(db, deal)
        logger.info(f"تم حذف الصفقة ناعماً: id={deleted.id}")
        return deleted

    async def restore_deal(
        self,
        db: AsyncSession,
        deal_id: int,
    ) -> Deal:
        """Restore a soft-deleted deal from the trash bin."""
        deal = await self.get_deal(db, deal_id, include_deleted=True)
        restored = await self.deal_repo.restore(db, deal)
        logger.info(f"تم استرجاع الصفقة من سلة المحذوفات: id={restored.id}")
        return restored

    async def purge_deal(
        self,
        db: AsyncSession,
        deal_id: int,
    ) -> None:
        """Permanently delete a deal from the database."""
        deal = await self.get_deal(db, deal_id, include_deleted=True)
        await self.deal_repo.purge(db, deal)
        logger.info(f"تم حذف الصفقة نهائياً: id={deal_id}")

    async def bulk_sync_stage_for_contact(
        self,
        db: AsyncSession,
        contact_id: int,
        new_stage: ContactStage,
    ) -> int:
        """Synchronize all open deals for a contact in a single SQL UPDATE."""
        return await self.deal_repo.bulk_sync_stage_for_contact(db, contact_id, new_stage)

    async def bulk_update_stage(
        self,
        db: AsyncSession,
        deal_ids: list[int],
        new_stage: ContactStage,
        lost_reason: str | None = None,
        actor: User | None = None,
    ) -> int:
        """Bulk-update deal stages using nested savepoints to avoid poisoning the session."""
        count = 0
        for deal_id in deal_ids:
            try:
                async with db.begin_nested():
                    await self.update_stage(
                        db,
                        deal_id,
                        new_stage,
                        lost_reason=lost_reason,
                        actor=actor,
                        commit=False,
                    )
                    count += 1
            except Exception as e:
                logger.warning("فشل تحديث مرحلة الصفقة %s ذرياً: %s", deal_id, e)
        if count > 0:
            await db.commit()
        return count

    async def bulk_soft_delete(
        self,
        db: AsyncSession,
        deal_ids: list[int],
    ) -> int:
        """Bulk soft-delete deals in a single atomic UPDATE statement."""
        if not deal_ids:
            return 0
        from datetime import UTC, datetime

        from sqlalchemy import update

        now = datetime.now(UTC)
        stmt = (
            update(Deal)
            .where(Deal.id.in_(deal_ids), Deal.is_deleted.is_(False))
            .values(is_deleted=True, deleted_at=now, updated_at=now)
        )
        res = await db.execute(stmt)
        await db.commit()
        return res.rowcount

    async def get_morning_cockpit_deals(
        self,
        db: AsyncSession,
        user_id: int | None = None,
        limit: int = 6,
    ) -> dict[str, list[Deal]]:
        """
        Retrieve deals for the morning activity-based selling cockpit:
        1. due_followups: Active deals with next_action_at due today or overdue.
        2. rotting_deals: Active deals that have exceeded their stage inactivity threshold.
        """
        now = datetime.now(UTC)
        end_of_today = now.replace(hour=23, minute=59, second=59, tzinfo=None)

        # 1. صفقات مستحقة المتابعة
        stmt_due = (
            select(Deal)
            .options(selectinload(Deal.contact), selectinload(Deal.assigned_to))
            .where(
                Deal.is_deleted.is_(False),
                Deal.stage.notin_([ContactStage.WON, ContactStage.LOST]),
                Deal.next_action_at.is_not(None),
                Deal.next_action_at <= end_of_today,
            )
            .order_by(Deal.next_action_at.asc())
            .limit(limit)
        )
        if user_id:
            stmt_due = stmt_due.where(Deal.assigned_to_user_id == user_id)
        res_due = await db.execute(stmt_due)
        due_followups = list(res_due.scalars().all())

        # 2. الصفقات النشطة لفحص الركود
        stmt_active = (
            select(Deal)
            .options(selectinload(Deal.contact), selectinload(Deal.assigned_to))
            .where(
                Deal.is_deleted.is_(False),
                Deal.stage.notin_([ContactStage.WON, ContactStage.LOST]),
            )
            .order_by(Deal.updated_at.asc())
            .limit(40)
        )
        if user_id:
            stmt_active = stmt_active.where(Deal.assigned_to_user_id == user_id)
        res_active = await db.execute(stmt_active)
        all_active = list(res_active.scalars().all())
        due_ids = {d.id for d in due_followups}
        rotting_deals = [d for d in all_active if d.is_rotting and d.id not in due_ids][:limit]

        return {
            "due_followups": due_followups,
            "rotting_deals": rotting_deals,
        }
