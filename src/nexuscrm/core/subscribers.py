"""
NexusCRM — Core Event Subscribers.
Connects workflow automation, vector re-indexing, and post-sale onboarding to domain events.
"""

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.database import is_in_nested_transaction
from nexuscrm.core.event_bus import event_bus
from nexuscrm.core.events import CustomerEvent, EventTypes

logger = logging.getLogger(__name__)


async def handle_workflow_trigger(event: CustomerEvent, db: AsyncSession | None = None) -> None:
    """
    Dispatch domain events (`deal.stage_changed`, `ticket.created`, `ticket.sla_breached`, `contact.created`)
    to the workflow automation engine.
    """
    try:
        from nexuscrm.modules.workflows.models import WorkflowTriggerType
        from nexuscrm.modules.workflows.service import workflow_service

        trigger_map: dict[str, WorkflowTriggerType] = {
            EventTypes.DEAL_STAGE_CHANGED: WorkflowTriggerType.DEAL_STAGE_CHANGED,
            EventTypes.TICKET_CREATED: WorkflowTriggerType.TICKET_CREATED,
            EventTypes.TICKET_SLA_BREACHED: WorkflowTriggerType.TICKET_SLA_BREACHED,
            EventTypes.CONTACT_CREATED: WorkflowTriggerType.CONTACT_CREATED,
        }

        wf_trigger = trigger_map.get(event.name)
        if wf_trigger:
            redis_pool = None
            try:
                from nexuscrm.workers.queue import get_arq_pool

                redis_pool = await get_arq_pool()
            except Exception as r_err:
                logger.debug("Redis pool unavailable in handle_workflow_trigger: %s", r_err)

            # استخدام جلسة مستقلة إذا كانت الجلسة المُمرّرة مغلقة أو غير صالحة
            # (تحدث في اختبارات transaction-rollback التي تغلق الـ context manager قبل نشر الأحداث)
            if db is None or not db.is_active:
                from nexuscrm.core.database import async_session_factory

                async with async_session_factory() as standalone_session:
                    await workflow_service.dispatch_event(
                        db=standalone_session,
                        trigger_type=wf_trigger,
                        payload=event.payload,
                        contact_id=event.contact_id,
                        redis_pool=redis_pool,
                    )
            else:
                await workflow_service.dispatch_event(
                    db=db,
                    trigger_type=wf_trigger,
                    payload=event.payload,
                    contact_id=event.contact_id,
                    redis_pool=redis_pool,
                )
            logger.debug(
                "تم توجيه حدث الدومين '%s' لمحرك مسارات العمل بنجاح (contact_id=%s)",
                event.name,
                event.contact_id,
            )
    except Exception as exc:
        logger.warning(
            "تعثر توجيه حدث الدومين '%s' لمحرك مسارات العمل: %s",
            event.name,
            exc,
            exc_info=True,
        )


async def handle_outcome_reindexing_on_win(
    event: CustomerEvent,
    db: AsyncSession | None = None,
) -> None:
    """
    Enqueue background re-indexing of a contact's interactions when a deal is won (`deal.won`)
    to enrich outcome-aware semantic search.
    """
    if event.name != EventTypes.DEAL_WON or not event.contact_id:
        return

    try:
        from nexuscrm.workers.queue import get_arq_pool

        pool = await get_arq_pool()
        if pool:
            await pool.enqueue_job("reindex_contact_interactions_on_win_task", event.contact_id)
            logger.info(
                "تم إدراج مهمة إعادة فهرسة تفاعلات العميل بنجاح: contact_id=%s",
                event.contact_id,
            )
    except Exception as exc:
        logger.warning(
            "تعذر إدراج مهمة إعادة الفهرسة عند كسب الصفقة (contact_id=%s): %s",
            event.contact_id,
            exc,
            exc_info=True,
        )


async def handle_deal_won_onboarding_ticket(
    event: CustomerEvent,
    db: AsyncSession | None = None,
) -> None:
    """
    Create an automated post-sale onboarding/delivery ticket when a deal is won (`deal.won`),
    assigning priority and business-hours SLA deadline (idempotent per `deal_id`).
    """
    if event.name != EventTypes.DEAL_WON or not event.contact_id:
        return

    payload = event.payload or {}
    deal_id = payload.get("deal_id")
    deal_title = payload.get("title") or payload.get("deal_title") or "صفقة رابحة"
    deal_value = float(payload.get("value") or payload.get("deal_value") or 0)
    deal_ref = payload.get("reference_id") or (f"DL-{deal_id}" if deal_id else "")

    from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus
    from nexuscrm.modules.tickets.repository import ticket_repository
    from nexuscrm.modules.tickets.services.sla_engine import SLAEngineService

    # الأولوية طارئة إن كانت الصفقة كبرى (50,000 ر.س فأكثر)، وإلا عالية
    priority = TicketPriority.URGENT if deal_value >= 50000 else TicketPriority.HIGH
    deadline = SLAEngineService.calculate_business_sla_deadline(priority)

    subject = f"تنفيذ وتسليم الصفقة: {deal_title}"
    if deal_ref:
        subject += f" [{deal_ref}]"

    deal_currency = str(payload.get("currency") or settings.DEFAULT_CURRENCY)
    description = (
        f"تذكرة تسليم وتنفيذ آلية أُنشئت تلقائياً فور فوز الصفقة.\n"
        f"• قيمة الصفقة: {deal_value:,.2f} {deal_currency}\n"
        f"• المرجع: {deal_ref or '-'}\n"
        f"• مطلوب: بدء إجراءات التفعيل والربط وتسليم مخرجات العقد للعميل."
    )

    try:

        async def _persist(session: AsyncSession, should_commit: bool = False):
            if deal_id:
                import asyncio

                from sqlalchemy import select

                existing_stmt = select(Ticket.id).where(
                    Ticket.deal_id == deal_id,
                    Ticket.is_deleted.is_(False),
                )
                exec_res = await session.execute(existing_stmt)
                if hasattr(exec_res, "scalar_one_or_none"):
                    res_val = exec_res.scalar_one_or_none()
                    if asyncio.iscoroutine(res_val):
                        res_val = await res_val

                    if isinstance(res_val, int):
                        logger.info(
                            "تذكرة التنفيذ للصفقة #%s موجودة مسبقاً (ticket_id=%s)، تخطي التكرار الإلزامي.",
                            deal_id,
                            res_val,
                        )
                        return

            assigned_user = await ticket_repository.get_least_loaded_agent(session)
            ticket = Ticket(
                contact_id=event.contact_id,
                deal_id=deal_id,
                subject=subject,
                description=description,
                status=TicketStatus.OPEN,
                priority=priority,
                sla_deadline=deadline,
                assigned_to_user_id=assigned_user or event.actor_user_id,
            )
            add_res = session.add(ticket)
            if hasattr(add_res, "__await__"):
                await add_res
            if should_commit:
                await session.commit()
            else:
                await session.flush()
            logger.info(
                "تم إنشاء تذكرة التنفيذ التلقائية للصفقة #%s بنجاح (ticket_id=%s)",
                deal_id,
                ticket.id,
            )

        if db is not None:
            in_nested = is_in_nested_transaction(db)
            await _persist(db, should_commit=not in_nested)
        else:
            from nexuscrm.core.database import async_session_factory

            async with async_session_factory() as session:
                await _persist(session, should_commit=True)
    except Exception as exc:
        logger.warning(
            "تعذر إنشاء تذكرة التنفيذ لحدث فوز الصفقة (deal_id=%s): %s",
            deal_id,
            exc,
            exc_info=True,
        )


async def handle_deal_embedding_index(
    event: CustomerEvent,
    db: AsyncSession | None = None,
) -> None:
    """Enqueue deal embedding generation when a deal is created or won."""
    deal_id = event.payload.get("deal_id") if isinstance(event.payload, dict) else None
    if not deal_id:
        return
    try:
        from nexuscrm.workers.queue import enqueue_deal_embedding

        await enqueue_deal_embedding(int(deal_id))
    except Exception as exc:
        logger.debug("تعذر إدراج مهمة فهرسة الصفقة #%s: %s", deal_id, exc)


def register_core_subscribers() -> None:
    """Register all core domain event subscribers on the central `event_bus`."""
    # تسجيل مستمع الأتمتة لكافة أحداث التغيير
    event_bus.subscribe(EventTypes.DEAL_STAGE_CHANGED, handle_workflow_trigger)
    event_bus.subscribe(EventTypes.TICKET_CREATED, handle_workflow_trigger)
    event_bus.subscribe(EventTypes.TICKET_SLA_BREACHED, handle_workflow_trigger)
    event_bus.subscribe(EventTypes.CONTACT_CREATED, handle_workflow_trigger)

    # فهرسة الصفقات تلقائياً في pgvector عند الإنشاء والفوز
    event_bus.subscribe(EventTypes.DEAL_CREATED, handle_deal_embedding_index)
    event_bus.subscribe(EventTypes.DEAL_WON, handle_deal_embedding_index)

    # تسجيل مستمع إعادة الفهرسة المتجهية عند كسب الصفقة
    event_bus.subscribe(EventTypes.DEAL_WON, handle_outcome_reindexing_on_win)

    # تسجيل مستمع تحويل الصفقات الرابحة إلى تذاكر تسليم وتنفيذ
    event_bus.subscribe(EventTypes.DEAL_WON, handle_deal_won_onboarding_ticket)

    logger.info("✅ تم تسجيل المستمعين الأساسيين في NexusEventBus بنجاح!")
