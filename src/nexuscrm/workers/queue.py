import asyncio
import json
import logging
from typing import Any

from arq.connections import ArqRedis, RedisSettings, create_pool
from arq.jobs import Job, JobStatus

from nexuscrm.core.config import settings
from nexuscrm.modules.contacts.csv_schemas import CSVImportRequest

logger = logging.getLogger(__name__)

# حوض اتصالات ARQ لكل كائن Event Loop (يمنع التعارض بين Loops مختلفة في الاختبارات)
_arq_pools: dict[asyncio.AbstractEventLoop, ArqRedis] = {}


async def get_arq_pool() -> ArqRedis:
    """
    Return an `ArqRedis` connection pool bound to the running event loop.
    Prunes pools belonging to closed loops (such as E2E worker thread loops) automatically.
    """
    current_loop = asyncio.get_running_loop()

    for loop in list(_arq_pools):
        if loop.is_closed():
            _arq_pools.pop(loop, None)

    pool = _arq_pools.get(current_loop)
    if pool is None:
        redis_settings = RedisSettings.from_dsn(settings.REDIS_URL)
        redis_settings.conn_retries = 1
        redis_settings.conn_retry_delay = 0.2
        redis_settings.conn_timeout = 1
        pool = await create_pool(redis_settings)
        _arq_pools[current_loop] = pool
    return pool


async def close_arq_pool() -> None:
    """Close all active `ArqRedis` connection pools during server shutdown."""
    for loop, pool in list(_arq_pools.items()):
        try:
            await pool.close()
        except Exception:
            pass
        _arq_pools.pop(loop, None)


async def enqueue_contact_import(request_data: CSVImportRequest) -> str:
    """
    Enqueue a CSV contact import job in Redis and return its `job_id` immediately.
    """
    pool = await get_arq_pool()
    job = await pool.enqueue_job(
        "import_contacts_csv_task",
        temp_file_id=request_data.temp_file_id,
        column_mapping=request_data.column_mapping,
        duplicate_policy=request_data.duplicate_policy.value,
        default_stage=request_data.default_stage.value,
        error_handling_strategy=request_data.error_handling_strategy.value,
    )
    if not job or not job.job_id:
        raise RuntimeError("تعذر تسجيل مهمة الاستيراد في طابور Redis.")

    # تسجيل الحالة الأولية للمهمة بنسبة أولية
    init_progress = {
        "status": "queued",
        "processed": 0,
        "percent": 5,
        "result": None,
        "error": None,
    }
    await pool.set(f"import_progress:{job.job_id}", json.dumps(init_progress), ex=3600)
    logger.info(f"تم إدراج مهمة استيراد CSV في طابور ARQ بنجاح [المهمة: {job.job_id}]")
    return job.job_id


async def enqueue_ticket_embedding(ticket_id: int) -> str | None:
    """Enqueue a background job to generate a ticket embedding."""
    try:
        pool = await get_arq_pool()
        job = await pool.enqueue_job("generate_ticket_embedding_task", ticket_id=ticket_id)
        return job.job_id if job else None
    except Exception as exc:
        logger.warning("تعذر إدراج مهمة متجه التذكرة في طابور ARQ: %s", exc)
        return None


async def enqueue_interaction_embedding(interaction_id: int) -> str | None:
    """Enqueue a background job to generate an interaction embedding."""
    try:
        pool = await get_arq_pool()
        job = await pool.enqueue_job(
            "generate_interaction_embedding_task", interaction_id=interaction_id
        )
        return job.job_id if job else None
    except Exception as exc:
        logger.warning("تعذر إدراج مهمة متجه التفاعل في طابور ARQ: %s", exc)
        return None


async def enqueue_contact_embedding(contact_id: int) -> str | None:
    """Enqueue a background job to generate a contact embedding."""
    try:
        pool = await get_arq_pool()
        job = await pool.enqueue_job("generate_contact_embedding_task", contact_id=contact_id)
        return job.job_id if job else None
    except Exception as exc:
        logger.warning("تعذر إدراج مهمة متجه العميل في طابور ARQ: %s", exc)
        return None


async def enqueue_deal_embedding(deal_id: int) -> str | None:
    """Enqueue a background job to generate a deal embedding."""
    try:
        pool = await get_arq_pool()
        job = await pool.enqueue_job("generate_deal_embedding_task", deal_id=deal_id)
        return job.job_id if job else None
    except Exception as exc:
        logger.warning("تعذر إدراج مهمة متجه الصفقة في طابور ARQ: %s", exc)
        return None


async def enqueue_check_sla_deadlines() -> str | None:
    """Enqueue an SLA deadline check and escalation job on ARQ."""
    try:
        pool = await get_arq_pool()
        job = await pool.enqueue_job("check_sla_deadlines_task")
        return job.job_id if job else None
    except Exception as exc:
        logger.warning("تعذر إدراج مهمة فحص مهل الـ SLA في طابور ARQ: %s", exc)
        return None


async def get_import_job_status(job_id: str) -> dict[str, Any]:
    """
    Fetch real-time status and progress for a CSV import job from Redis and ARQ:
    - Checks `job.result_info()` first to surface worker failures immediately.
    - Returns a status dict containing `status`, `processed`, `percent`, `result`, and `error` (plus `total_rows` when recorded).
    """
    pool = await get_arq_pool()
    job = Job(job_id, pool)

    # 1. فحص فشل المهمة المباشر في ARQ أولاً لتفادي التعليق في طابور الانتظار
    try:
        result_info = await job.result_info()
        if result_info is not None and not result_info.success:
            return {
                "status": "failed",
                "processed": 0,
                "percent": 0,
                "result": None,
                "error": f"فشلت المعالجة في الخادم الخلفي: {result_info.result}",
            }
    except Exception:
        pass

    # 2. فحص بيانات التقدم المحفوظة في Redis
    raw_progress = await pool.get(f"import_progress:{job_id}")
    if raw_progress:
        try:
            data = json.loads(raw_progress)
            if "percent" not in data or data["percent"] is None:
                st = data.get("status")
                if st == "completed":
                    data["percent"] = 100
                elif st == "queued":
                    data["percent"] = 5
                elif st == "processing":
                    processed = data.get("processed", 0)
                    total = data.get("total_rows", 0)
                    data["percent"] = (
                        min(95, max(10, int((processed / total) * 100))) if total else 50
                    )
                else:
                    data["percent"] = 0
            return data
        except Exception:
            pass

    # 3. فحص كائن Job في ARQ مباشرة كخيار بديل
    arq_status = await job.status()

    if arq_status == JobStatus.not_found:
        return {
            "status": "not_found",
            "processed": 0,
            "percent": 0,
            "result": None,
            "error": "لم يتم العثور على مهمة بهذا المعرف أو انتهت صلاحيتها.",
        }

    if arq_status == JobStatus.queued:
        return {"status": "queued", "processed": 0, "percent": 5, "result": None, "error": None}

    if arq_status == JobStatus.in_progress:
        return {
            "status": "processing",
            "processed": 0,
            "percent": 30,
            "result": None,
            "error": None,
        }

    if arq_status == JobStatus.complete:
        try:
            result = await job.result()
            return {
                "status": "completed",
                "processed": 0,
                "percent": 100,
                "result": result,
                "error": None,
            }
        except Exception as e:
            return {
                "status": "failed",
                "processed": 0,
                "percent": 0,
                "result": None,
                "error": str(e),
            }

    return {
        "status": str(arq_status.value),
        "processed": 0,
        "percent": 0,
        "result": None,
        "error": None,
    }


async def enqueue_ticket_reply_email(
    to_email: str,
    ticket_id: int,
    ticket_subject: str,
    reply_content: str,
) -> str | None:
    """Enqueue a background email notification job for a ticket reply."""
    try:
        pool = await get_arq_pool()
        job = await pool.enqueue_job(
            "send_ticket_reply_email_task",
            to_email=to_email,
            ticket_id=ticket_id,
            ticket_subject=ticket_subject,
            reply_content=reply_content,
        )
        return job.job_id if job else None
    except Exception as exc:
        logger.warning("فشل إدراج مهمة إرسال بريد الرد في طابور ARQ: %s", exc)
        return None
