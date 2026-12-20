import asyncio
import logging
from typing import Any

from arq.connections import RedisSettings
from arq.cron import cron
from arq.worker import Worker

from nexuscrm.core.config import settings
from nexuscrm.core.database import async_session_factory
from nexuscrm.workers.tasks import (
    check_sla_deadlines_task,
    execute_workflow_run_task,
    generate_contact_embedding_task,
    generate_deal_embedding_task,
    generate_interaction_embedding_task,
    generate_ticket_embedding_task,
    import_contacts_csv_task,
    reconcile_waiting_workflows_task,
    reindex_contact_interactions_on_win_task,
    resume_workflow_run_task,
    send_daily_morning_digest_task,
    send_ticket_reply_email_task,
)

logger = logging.getLogger(__name__)


# -----------------------------------------------------------------------------
# ترقيع دالة Worker.close التابعة لمكتبة arq لتنادي aclose() الحديثة في redis-py 5.x
# لمعالجة تحذير انتهاء الصلاحية (DeprecationWarning) برمجياً من جذوره.
# -----------------------------------------------------------------------------
async def _safe_worker_close(self: Worker) -> None:
    if not self._pool:
        return
    await asyncio.gather(*self.tasks.values())
    await self.pool.delete(self.health_check_key)
    if self.on_shutdown:
        await self.on_shutdown(self.ctx)
    if hasattr(self.pool, "aclose"):
        await self.pool.aclose(close_connection_pool=True)
    else:
        await self.pool.close(close_connection_pool=True)
    self._pool = None


Worker.close = _safe_worker_close


async def startup(ctx: dict[str, Any]) -> None:
    """
    Initialize worker context on startup by binding the async SQLAlchemy session factory
    to `ctx['session_factory']`.
    """
    logger.info("جارٍ إقلاع معالج المهام الخلفية (NexusCRM ARQ Worker)...")
    if "session_factory" not in ctx:
        ctx["session_factory"] = async_session_factory
    logger.info("تم تجهيز اتصال قاعدة البيانات وجاهزية استقبال المهام.")


async def shutdown(ctx: dict[str, Any]) -> None:
    """Log clean shutdown of the ARQ background worker."""
    logger.info("إغلاق معالج المهام الخلفية (NexusCRM ARQ Worker) بأمان.")


class WorkerSettings:
    """
    ARQ worker configuration class loaded by `arq nexuscrm.workers.worker.WorkerSettings`.
    """

    # قائمة الدوال والمهام المسموح للـ Worker بتنفيذها
    functions = [
        import_contacts_csv_task,
        generate_ticket_embedding_task,
        generate_interaction_embedding_task,
        generate_contact_embedding_task,
        generate_deal_embedding_task,
        check_sla_deadlines_task,
        execute_workflow_run_task,
        resume_workflow_run_task,
        reconcile_waiting_workflows_task,
        send_ticket_reply_email_task,
        reindex_contact_interactions_on_win_task,
        send_daily_morning_digest_task,
    ]

    # المهام الدورية المجدولة (SLA Guard ومصالحة الـ Workflows وموجز الصباح)
    cron_jobs = [
        cron(
            check_sla_deadlines_task,
            second=0,  # تشغيل كل دقيقة على رأس الدقيقة
            run_at_startup=True,
        ),
        cron(
            reconcile_waiting_workflows_task,
            minute={0, 10, 20, 30, 40, 50},  # فحص دوري كل 10 دقائق
            run_at_startup=False,
        ),
        cron(
            send_daily_morning_digest_task,
            hour=8,  # تشغيل يومي في الساعة 8 صباحاً
            minute=0,
            run_at_startup=False,
        ),
    ]

    # إعدادات الاتصال بـ Redis
    redis_settings = RedisSettings.from_dsn(settings.REDIS_URL)

    # دوال دورة حياة التشغيل والإيقاف
    on_startup = startup
    on_shutdown = shutdown

    # عدد المهام المتزامنة المسموح بها في نفس الوقت لكل Worker
    max_jobs = 10

    # الحد الأقصى لوقت تنفيذ المهمة قبل اعتبارها معلقة (بالثواني)
    job_timeout = 600  # 10 دقائق لمعالجة الملفات الكبيرة

    # مدة الاحتفاظ بنتيجة المهمة داخل Redis بعد اكتمالها (بالثواني)
    keep_result = 3600  # ساعة واحدة لتمكين المستخدم من الاطلاع على النتيجة
