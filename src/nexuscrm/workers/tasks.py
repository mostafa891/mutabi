import html
import json
import logging
from typing import Any

from sqlalchemy import select

from nexuscrm.core.database import async_session_factory
from nexuscrm.core.embedding_service import EmbeddingService
from nexuscrm.modules.contacts.csv_schemas import (
    CSVImportRequest,
    DuplicatePolicy,
    ErrorHandlingStrategy,
)
from nexuscrm.modules.contacts.csv_service import csv_import_service
from nexuscrm.modules.contacts.models import Contact, ContactEmbedding, ContactStage
from nexuscrm.modules.interactions.models import Interaction, InteractionEmbedding
from nexuscrm.modules.pipeline.models import Deal, DealEmbedding
from nexuscrm.modules.tickets.models import Ticket, TicketEmbedding

logger = logging.getLogger(__name__)


async def import_contacts_csv_task(
    ctx: dict[str, Any],
    temp_file_id: str,
    column_mapping: dict[str, str],
    duplicate_policy: str = "skip",
    default_stage: str = "lead",
    error_handling_strategy: str = "import_and_download_errors",
) -> dict[str, Any]:
    """
    ARQ background task to process and import contact CSV files outside the FastAPI event loop,
    tracking progress in Redis and returning the import summary dict.
    """
    job_id = ctx.get("job_id", "unknown_job")
    redis = ctx.get("redis")
    session_factory = ctx.get("session_factory", async_session_factory)

    logger.info(f"بدء تنفيذ مهمة استيراد CSV [المهمة: {job_id}, الملف: {temp_file_id}]")

    # تقدير إجمالي السطور من الملف المؤقت لحساب نسبة الإنجاز اللحظية بدقة
    estimated_total = 0
    temp_file_path = csv_import_service.TEMP_UPLOAD_DIR / temp_file_id
    if temp_file_path.exists():
        try:
            with open(temp_file_path, "rb") as f:
                estimated_total = max(0, sum(1 for _ in f) - 1)
        except Exception:
            estimated_total = 0

    # تسجيل بداية المعالجة في Redis مع نسبة التقدم الأولية
    if redis:
        try:
            progress_data = {
                "status": "processing",
                "processed": 0,
                "total_rows": estimated_total,
                "percent": 5,
                "error": None,
            }
            await redis.set(f"import_progress:{job_id}", json.dumps(progress_data), ex=3600)
        except Exception as e:
            logger.warning(f"تعذر تحديث تقدم المهمة في Redis: {e}")

    # تجهيز كائن الطلب مع التحقق من القيم المدخلة
    try:
        policy_enum = DuplicatePolicy(duplicate_policy.lower())
    except ValueError:
        policy_enum = DuplicatePolicy.SKIP

    try:
        stage_enum = ContactStage(default_stage.lower())
    except ValueError:
        stage_enum = ContactStage.LEAD

    try:
        strategy_enum = ErrorHandlingStrategy(error_handling_strategy.lower())
    except ValueError:
        strategy_enum = ErrorHandlingStrategy.IMPORT_AND_DOWNLOAD_ERRORS

    request_data = CSVImportRequest(
        temp_file_id=temp_file_id,
        column_mapping=column_mapping,
        duplicate_policy=policy_enum,
        default_stage=stage_enum,
        error_handling_strategy=strategy_enum,
    )

    # دالة رد نداء لتحديث التقدم في Redis أثناء المعالجة الدفعية
    async def progress_callback(processed_count: int, total_count: int | None = None) -> None:
        target_total = total_count or estimated_total or 1
        pct = (
            min(95, max(5, int((processed_count / target_total) * 100))) if target_total > 0 else 10
        )
        if redis:
            try:
                data = {
                    "status": "processing",
                    "processed": processed_count,
                    "total_rows": target_total,
                    "percent": pct,
                    "error": None,
                }
                await redis.set(f"import_progress:{job_id}", json.dumps(data), ex=3600)
            except Exception:
                pass

    try:
        async with session_factory() as session:
            result = await csv_import_service.process_import(
                db=session,
                request_data=request_data,
                progress_callback=progress_callback,
            )

        result_dict = result.model_dump()

        # تسجيل اكتمال المعالجة بنجاح في Redis بنسبة 100%
        if redis:
            try:
                final_data = {
                    "status": "completed",
                    "processed": result.total_rows,
                    "total_rows": result.total_rows,
                    "percent": 100,
                    "result": result_dict,
                    "error": None,
                }
                await redis.set(f"import_progress:{job_id}", json.dumps(final_data), ex=3600)
            except Exception as e:
                logger.warning(f"تعذر حفظ الحالة النهائية في Redis: {e}")

        logger.info(
            f"اكتملت مهمة استيراد CSV بنجاح [المهمة: {job_id}]: "
            f"تم استيراد {result.imported_count}، تحديث {result.updated_count}، تخطي {result.skipped_count}"
        )
        return result_dict

    except Exception as exc:
        logger.exception(f"فشلت مهمة استيراد CSV [المهمة: {job_id}]: {exc}")
        if redis:
            try:
                error_data = {
                    "status": "failed",
                    "processed": 0,
                    "error": str(exc),
                }
                await redis.set(f"import_progress:{job_id}", json.dumps(error_data), ex=3600)
            except Exception:
                pass
        raise exc


async def generate_ticket_embedding_task(ctx: dict[str, Any], ticket_id: int) -> bool:
    """ARQ task to generate and upsert a support ticket's vector embedding in `ticket_embeddings`."""
    session_factory = ctx.get("session_factory", async_session_factory)
    async with session_factory() as session:
        stmt = select(Ticket).where(Ticket.id == ticket_id, Ticket.is_deleted.is_(False))
        res = await session.execute(stmt)
        ticket = res.scalar_one_or_none()
        if not ticket or getattr(ticket, "is_deleted", False) or not ticket.subject:
            logger.warning("تذكرة غير موجودة أو بدون موضوع لتوليد المتجه: %s", ticket_id)
            return False

        doc_text = EmbeddingService.build_ticket_document(
            subject=ticket.subject,
            description=ticket.description,
            priority=ticket.priority.value if ticket.priority else None,
        )
        vector = await EmbeddingService.embed_document(doc_text)

        # التحقق من وجود سجل المتجه أو إنشائه
        emb_stmt = select(TicketEmbedding).where(TicketEmbedding.ticket_id == ticket_id)
        emb_res = await session.execute(emb_stmt)
        existing_emb = emb_res.scalar_one_or_none()

        if existing_emb:
            existing_emb.embedding = vector
        else:
            new_emb = TicketEmbedding(ticket_id=ticket_id, embedding=vector)
            session.add(new_emb)

        await session.commit()
        logger.info("تم توليد وحفظ متجه التذكرة بنجاح: ticket_id=%s", ticket_id)
        return True


async def generate_interaction_embedding_task(ctx: dict[str, Any], interaction_id: int) -> bool:
    """ARQ task to generate and upsert an interaction's vector embedding in `interaction_embeddings`."""
    session_factory = ctx.get("session_factory", async_session_factory)
    async with session_factory() as session:
        stmt = select(Interaction).where(
            Interaction.id == interaction_id, Interaction.is_deleted.is_(False)
        )
        res = await session.execute(stmt)
        interaction = res.scalar_one_or_none()
        if not interaction or getattr(interaction, "is_deleted", False) or not interaction.raw_text:
            logger.warning("تفاعل غير موجود أو بدون نص لتوليد المتجه: %s", interaction_id)
            return False

        doc_text = EmbeddingService.build_interaction_document(
            raw_text=interaction.raw_text,
            summary=interaction.summary,
            channel=interaction.channel.value if interaction.channel else None,
        )
        vector = await EmbeddingService.embed_document(doc_text)

        # التحقق من وجود سجل المتجه أو إنشائه
        emb_stmt = select(InteractionEmbedding).where(
            InteractionEmbedding.interaction_id == interaction_id
        )
        emb_res = await session.execute(emb_stmt)
        existing_emb = emb_res.scalar_one_or_none()

        if existing_emb:
            existing_emb.embedding = vector
        else:
            new_emb = InteractionEmbedding(interaction_id=interaction_id, embedding=vector)
            session.add(new_emb)

        await session.commit()
        logger.info("تم توليد وحفظ متجه التفاعل بنجاح: interaction_id=%s", interaction_id)
        return True


async def generate_contact_embedding_task(ctx: dict[str, Any], contact_id: int) -> bool:
    """ARQ task to generate and upsert a contact's vector embedding in `contact_embeddings`."""
    session_factory = ctx.get("session_factory", async_session_factory)
    async with session_factory() as session:
        stmt = select(Contact).where(Contact.id == contact_id, Contact.is_deleted.is_(False))
        res = await session.execute(stmt)
        contact = res.scalar_one_or_none()
        if not contact or getattr(contact, "is_deleted", False) or not contact.name:
            logger.warning("عميل غير موجود أو بدون اسم لتوليد المتجه: %s", contact_id)
            return False

        doc_text = EmbeddingService.build_contact_document(
            name=contact.name,
            company=contact.company,
            job_title=contact.job_title,
            notes=contact.notes,
        )
        vector = await EmbeddingService.embed_document(doc_text)

        # التحقق من وجود سجل المتجه أو إنشائه
        emb_stmt = select(ContactEmbedding).where(ContactEmbedding.contact_id == contact_id)
        emb_res = await session.execute(emb_stmt)
        existing_emb = emb_res.scalar_one_or_none()

        if existing_emb:
            existing_emb.embedding = vector
        else:
            new_emb = ContactEmbedding(contact_id=contact_id, embedding=vector)
            session.add(new_emb)

        await session.commit()
        logger.info("تم توليد وحفظ متجه العميل بنجاح: contact_id=%s", contact_id)
        return True


async def generate_deal_embedding_task(ctx: dict[str, Any], deal_id: int) -> bool:
    """
    ARQ task to generate a 384-dimensional semantic vector for a deal and store it in `deal_embeddings`.
    """
    session_factory = ctx.get("session_factory", async_session_factory)
    async with session_factory() as session:
        stmt = select(Deal).where(Deal.id == deal_id, Deal.is_deleted.is_(False))
        res = await session.execute(stmt)
        deal = res.scalar_one_or_none()
        if not deal or getattr(deal, "is_deleted", False) or not deal.title:
            logger.warning("صفقة غير موجودة أو بدون عنوان لتوليد المتجه: %s", deal_id)
            return False

        contact_name = None
        if deal.contact_id:
            c_res = await session.execute(select(Contact.name).where(Contact.id == deal.contact_id))
            contact_name = c_res.scalar_one_or_none()

        stage_str = deal.stage.value if hasattr(deal.stage, "value") else str(deal.stage)
        doc_text = EmbeddingService.build_deal_document(
            title=deal.title,
            value=float(deal.value or 0),
            currency=deal.currency,
            stage=stage_str,
            notes=deal.notes,
            contact_name=contact_name,
        )
        vector = await EmbeddingService.embed_document(doc_text)

        emb_stmt = select(DealEmbedding).where(DealEmbedding.deal_id == deal_id)
        emb_res = await session.execute(emb_stmt)
        existing_emb = emb_res.scalar_one_or_none()

        if existing_emb:
            existing_emb.embedding = vector
        else:
            new_emb = DealEmbedding(deal_id=deal_id, embedding=vector)
            session.add(new_emb)

        await session.commit()
        logger.info("تم توليد وحفظ متجه الصفقة بنجاح: deal_id=%s", deal_id)
        return True


async def check_sla_deadlines_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """
    Periodic ARQ cron task that acquires a PostgreSQL advisory lock and escalates
    active tickets whose SLA deadlines have been breached.
    """
    session_factory = ctx.get("session_factory", async_session_factory)
    async with session_factory() as session:
        # قفل استشاري ذري غير معلق يمنع تكرار الفحص عبر عقد الـ Workers المتعددة
        try:
            from sqlalchemy import text

            if (
                session.bind
                and hasattr(session.bind, "dialect")
                and session.bind.dialect.name == "postgresql"
            ):
                is_locked = await session.scalar(text("SELECT pg_try_advisory_xact_lock(982341)"))
                if not is_locked:
                    logger.info("مهمة فحص SLA قيد التنفيذ على عقدة عاملة أخرى، تخطي الدورة.")
                    return {"status": "skipped_already_running"}
        except Exception:
            pass

        from nexuscrm.modules.tickets.service import ticket_service

        result = await ticket_service.check_and_escalate_sla_breaches(session)
        logger.info(
            "فحص مهل الـ SLA دورياً: تم فحص وتصعيد %s تذكرة متأخرة.",
            result.get("breached_count", 0),
        )
        return result


async def execute_workflow_run_task(ctx: dict[str, Any], run_id: int) -> bool:
    """ARQ task to execute a workflow run asynchronously in the background."""
    session_factory = ctx.get("session_factory", async_session_factory)
    redis = ctx.get("redis")
    async with session_factory() as session:
        from nexuscrm.modules.workflows.engine import workflow_engine

        logger.info("بدء تنفيذ جلسة مسار العمل في الخلفية: run_id=%s", run_id)
        run = await workflow_engine.execute_run(session, run_id, redis_pool=redis)
        return run is not None


async def resume_workflow_run_task(ctx: dict[str, Any], run_id: int) -> bool:
    """Deferred ARQ task to resume a workflow run after a delay node expires."""
    session_factory = ctx.get("session_factory", async_session_factory)
    redis = ctx.get("redis")
    async with session_factory() as session:
        from nexuscrm.modules.workflows.engine import workflow_engine

        logger.info("استئناف تنفيذ جلسة مسار العمل المؤجلة: run_id=%s", run_id)
        try:
            run = await workflow_engine.resume_delayed_workflow(
                session, run_id=run_id, redis_pool=redis
            )
            return run is not None
        except ValueError:
            logger.warning("جلسة مسار العمل المؤجلة غير موجودة: run_id=%s", run_id)
            return False


async def reconcile_waiting_workflows_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """
    Periodic reconciliation cron task:
    - Finds `WAITING` workflow runs whose `resume_at` has passed beyond a 15-second grace window.
    - Locks rows with `.with_for_update(skip_locked=True)` to avoid contention with direct ARQ jobs.
    - Resumes due runs via `workflow_engine.resume_delayed_workflow`.
    """
    from datetime import UTC, datetime, timedelta

    session_factory = ctx.get("session_factory", async_session_factory)
    redis = ctx.get("redis")
    reconciled_count = 0
    now = datetime.now(UTC)
    grace_cutoff = now - timedelta(seconds=15)

    async with session_factory() as session:
        from nexuscrm.modules.workflows.engine import workflow_engine
        from nexuscrm.modules.workflows.models import WorkflowRun, WorkflowRunStatus

        stmt = (
            select(WorkflowRun)
            .where(
                WorkflowRun.status == WorkflowRunStatus.WAITING,
                WorkflowRun.current_node_id.is_not(None),
                WorkflowRun.resume_at.is_not(None),
                WorkflowRun.resume_at <= grace_cutoff,
            )
            .with_for_update(skip_locked=True)
        )
        res = await session.execute(stmt)
        waiting_runs = res.scalars().all()

        for run in waiting_runs:
            try:
                logger.info(
                    "استرداد جلسة مسار معلقة عبر مهمة المصالحة الدورية: run_id=%s (resume_at=%s)",
                    run.id,
                    run.resume_at,
                )
                await workflow_engine.resume_delayed_workflow(
                    session, run_id=run.id, start_node_id=run.current_node_id, redis_pool=redis
                )
                reconciled_count += 1
            except Exception as exc:
                await session.rollback()
                logger.warning("تعذر استرداد جلسة المسار [run_id=%s]: %s", run.id, exc)

    return {"reconciled_count": reconciled_count}


async def send_ticket_reply_email_task(
    ctx: dict[str, Any],
    to_email: str,
    ticket_id: int,
    ticket_subject: str,
    reply_content: str,
) -> dict[str, Any]:
    """ARQ task to send a ticket reply email notification via SMTP or dry-run mode."""
    from nexuscrm.core.mailer import mailer_service

    subject = f"رد بخصوص التذكرة #{ticket_id}: {ticket_subject}"
    return await mailer_service.send_email(
        to_email=to_email,
        subject=subject,
        plain_body=reply_content,
        context={"ticket_id": ticket_id},
    )


async def reindex_contact_interactions_on_win_task(ctx: dict[str, Any], contact_id: int) -> bool:
    """
    ARQ outcome re-indexing task: when a deal is won, re-embeds all of the contact's
    interactions tagged with the won-deal context to improve semantic search and copilot recall.
    """
    session_factory = ctx.get("session_factory", async_session_factory)
    async with session_factory() as session:
        # جلب العميل وتفاعلاته
        stmt = select(Interaction).where(
            Interaction.contact_id == contact_id, Interaction.is_deleted.is_(False)
        )
        res = await session.execute(stmt)
        interactions = res.scalars().all()
        if not interactions:
            return False

        contact_stmt = select(Contact).where(Contact.id == contact_id)
        contact_res = await session.execute(contact_stmt)
        contact = contact_res.scalar_one_or_none()
        contact_name = contact.name if contact else "عميل"
        company_name = contact.company if contact else ""

        for inter in interactions:
            channel_str = (
                inter.channel.value if hasattr(inter.channel, "value") else str(inter.channel)
            )
            envelope = (
                f"[نوع السجل: تفاعل مبيعات ناجح] | [العميل: {contact_name} ({company_name or 'بدون شركة'})] | "
                f"[المرحلة: صفقة رابحة WON] | [القناة: {channel_str}] | "
                f"[الملخص: {inter.summary or ''}] | [المحتوى: {inter.raw_text}]"
            ).strip()

            vector = await EmbeddingService.embed_document(envelope)

            emb_stmt = select(InteractionEmbedding).where(
                InteractionEmbedding.interaction_id == inter.id
            )
            emb_res = await session.execute(emb_stmt)
            existing_emb = emb_res.scalar_one_or_none()

            if existing_emb:
                existing_emb.embedding = vector
            else:
                session.add(InteractionEmbedding(interaction_id=inter.id, embedding=vector))

        await session.commit()
        logger.info(
            "تمت إعادة فهرسة %s تفاعل للعميل contact_id=%s بعد الفوز بالصفقة WON.",
            len(interactions),
            contact_id,
        )
        return True


async def send_daily_morning_digest_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """
    Daily morning cockpit digest cron task:
    - Collects due follow-ups, rotting deals, and urgent/breached SLA tickets.
    - Uses a daily Redis idempotency key and PostgreSQL advisory lock to prevent duplicate sends.
    - Dispatches the summary via Telegram/logs when enabled.
    """
    from datetime import UTC, datetime

    import httpx

    from nexuscrm.core.config import settings
    from nexuscrm.modules.pipeline.service import deal_service
    from nexuscrm.modules.tickets.repository import ticket_repository

    redis = ctx.get("redis")
    today_str = datetime.now(UTC).strftime("%Y-%m-%d")
    today_key = f"morning_digest:global:{today_str}"

    if redis:
        try:
            already_sent = await redis.get(today_key)
            if already_sent:
                logger.info(
                    "تم إرسال الموجز الصباحي مسبقاً لهذا اليوم (%s)، تخطي الإرسال المتكرر.",
                    today_str,
                )
                return {"status": "skipped_already_sent", "date": today_str}
        except Exception as e:
            logger.debug("تعذر قراءة كاش Redis للموجز الصباحي: %s", e)

    session_factory = ctx.get("session_factory", async_session_factory)
    async with session_factory() as session:
        # قفل استشاري يمنع تشغيل الموجز من عدة عمال في نفس اللحظة
        try:
            from sqlalchemy import text

            if (
                session.bind
                and hasattr(session.bind, "dialect")
                and session.bind.dialect.name == "postgresql"
            ):
                is_locked = await session.scalar(text("SELECT pg_try_advisory_xact_lock(982342)"))
                if not is_locked:
                    logger.info("مهمة الموجز الصباحي قيد التنفيذ على عقدة أخرى، تخطي الدورة.")
                    return {"status": "skipped_already_running"}
        except Exception:
            pass

        cockpit = await deal_service.get_morning_cockpit_deals(session, limit=10)
        due_followups = cockpit.get("due_followups", [])
        rotting_deals = cockpit.get("rotting_deals", [])
        critical_tickets = await ticket_repository.get_critical_sla_tickets(
            session, hours_threshold=2
        )

        # صياغة محتوى الموجز الصباحي بصيغة نظيفة ومباشرة
        lines = [
            "📋 <b>موجز الصباح اليومي | قمرة القيادة NexusCRM</b>",
            f"التاريخ: {today_str}",
            "────────────────────────",
            f"<b>متابعات المبيعات المستحقة اليوم:</b> {len(due_followups)}",
        ]
        for d in due_followups[:3]:
            contact_name = html.escape(str(d.contact.name if d.contact else "بدون عميل"))
            ref_id = html.escape(str(getattr(d, "reference_id", f"DL-{d.id}")))
            deal_title = html.escape(str(d.title))
            lines.append(f"  • {ref_id}: {deal_title} ({contact_name})")

        lines.extend(
            [
                "",
                f"<b>صفقات مهددة بالركود (Rotting):</b> {len(rotting_deals)}",
            ]
        )
        for d in rotting_deals[:3]:
            contact_name = html.escape(str(d.contact.name if d.contact else "بدون عميل"))
            ref_id = html.escape(str(getattr(d, "reference_id", f"DL-{d.id}")))
            deal_title = html.escape(str(d.title))
            lines.append(f"  • {ref_id}: {deal_title} ({contact_name})")

        lines.extend(
            [
                "",
                f"<b>تذاكر حرجة توشك على خرق SLA:</b> {len(critical_tickets)}",
            ]
        )
        for t in critical_tickets[:3]:
            contact_name = html.escape(str(t.contact.name if t.contact else "بدون عميل"))
            ticket_subject = html.escape(str(t.subject))
            lines.append(f"  • #{t.id}: {ticket_subject} ({contact_name})")

        lines.extend(
            [
                "────────────────────────",
                "انطلق إلى لوحة التحكم لبدء يومك.",
            ]
        )

        digest_text = "\n".join(lines)
        dispatched_telegram = False

        if (
            settings.TELEGRAM_ENABLED
            and settings.TELEGRAM_BOT_TOKEN
            and settings.TELEGRAM_DEFAULT_CHAT_ID
        ):
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    resp = await client.post(
                        f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendMessage",
                        json={
                            "chat_id": settings.TELEGRAM_DEFAULT_CHAT_ID,
                            "text": digest_text,
                            "parse_mode": "HTML",
                            "disable_web_page_preview": True,
                        },
                    )
                    resp.raise_for_status()
                dispatched_telegram = True
                if redis:
                    try:
                        await redis.set(today_key, "1", ex=86400)
                    except Exception:
                        pass
            except Exception as exc:
                safe_err = (
                    str(exc).replace(settings.TELEGRAM_BOT_TOKEN, "***")
                    if settings.TELEGRAM_BOT_TOKEN
                    else str(exc)
                )
                logger.error("فشل إرسال موجز الصباح عبر تليجرام: %s", safe_err)
        else:
            logger.info("محاكاة موجز الصباح اليومي (Dry-run):\n%s", digest_text)

        return {
            "status": "success",
            "due_followups_count": len(due_followups),
            "rotting_deals_count": len(rotting_deals),
            "critical_tickets_count": len(critical_tickets),
            "telegram_dispatched": dispatched_telegram,
        }
