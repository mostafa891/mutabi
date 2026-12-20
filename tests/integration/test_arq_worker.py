import random
import uuid

import pytest
from arq.worker import create_worker
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from nexuscrm.core.config import settings
from nexuscrm.modules.contacts.csv_schemas import CSVImportRequest, DuplicatePolicy
from nexuscrm.modules.contacts.csv_service import csv_import_service
from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.workers.queue import enqueue_contact_import, get_arq_pool, get_import_job_status
from nexuscrm.workers.worker import WorkerSettings

test_engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
isolated_session_factory = async_sessionmaker(
    test_engine, class_=AsyncSession, expire_on_commit=False
)


@pytest.fixture(autouse=True)
async def _clean_arq_queue():
    """تفريغ طابور arq:queue قبل وبعد كل اختبار لمنع تعليق burst بمهام مؤجلة مستقبلية."""
    pool = await get_arq_pool()
    await pool.delete("arq:queue")
    yield
    await pool.delete("arq:queue")


@pytest.mark.asyncio
async def test_enqueue_and_initial_status():
    """التحقق من إدراج مهمة استيراد في طابور ARQ وقراءة حالتها الأولية (queued)."""
    uid = uuid.uuid4().hex[:6]
    rand_digits = random.randint(1000000, 9999999)
    csv_bytes = (
        f"الاسم,الهاتف,البريد\nأحمد علي,+96655{rand_digits},ahmed_{uid}@arqtest.com\n".encode()
    )
    preview = await csv_import_service.generate_preview(csv_bytes, "test_queue.csv")

    request_data = CSVImportRequest(
        temp_file_id=preview.temp_file_id,
        column_mapping={"الاسم": "name", "الهاتف": "phone", "البريد": "email"},
        duplicate_policy=DuplicatePolicy.SKIP,
        default_stage=ContactStage.LEAD,
    )

    # إدراج المهمة
    job_id = await enqueue_contact_import(request_data)
    assert job_id is not None
    assert len(job_id) > 0

    # فحص الحالة الأولية
    status_info = await get_import_job_status(job_id)
    assert status_info["status"] in ["queued", "processing", "completed"]

    # تنظيف الطابور بتشغيل الـ worker للمهمة التجريبية الأولى
    worker = create_worker(
        WorkerSettings, burst=True, ctx={"session_factory": isolated_session_factory}
    )
    await worker.main()
    await worker.close()


@pytest.mark.asyncio
async def test_worker_processes_job_end_to_end(db_session: AsyncSession):
    """
    التحقق من دورة المعالجة الكاملة للمهمة الخلفية عبر الـ Worker:
    - إدراج المهمة في طابور Redis.
    - تشغيل الـ Worker لتنفيذ المهمة في الخلفية.
    - التحقق من تحديث الحالة إلى completed وتخزين السجلات في PostgreSQL.
    """
    uid = uuid.uuid4().hex[:6]
    rand_num = random.randint(1000000, 9999999)
    email_1 = f"rajhi_{uid}@arqtest.com"
    email_2 = f"noura_{uid}@arqtest.com"
    phone_1 = f"+96651{rand_num}"
    phone_2 = f"+96652{rand_num}"

    csv_bytes = (
        "الاسم الكامل,الهاتف,البريد الإلكتروني,المدينة,الميزانية\n"
        f"سليمان الراجحي,{phone_1},{email_1},الرياض,5000000\n"
        f"نورة العبدالله,{phone_2},{email_2},جدة,1500000\n"
    ).encode()

    preview = await csv_import_service.generate_preview(csv_bytes, "worker_e2e.csv")

    request_data = CSVImportRequest(
        temp_file_id=preview.temp_file_id,
        column_mapping={
            "الاسم الكامل": "name",
            "الهاتف": "phone",
            "البريد الإلكتروني": "email",
            "المدينة": "custom_fields:المدينة",
            "الميزانية": "custom_fields:الميزانية",
        },
        duplicate_policy=DuplicatePolicy.SKIP,
        default_stage=ContactStage.QUALIFIED,
    )

    job_id = await enqueue_contact_import(request_data)

    # تشغيل الـ Worker في وضع Burst mode لمعالجة المهام الموجودة في الطابور وإنهاء الدورة
    worker = create_worker(
        WorkerSettings, burst=True, ctx={"session_factory": isolated_session_factory}
    )
    await worker.main()
    await worker.close()

    # التحقق من الحالة بعد انتهاء الـ Worker
    job_status = await get_import_job_status(job_id)
    assert job_status["status"] == "completed"
    assert job_status["result"] is not None
    assert job_status["result"]["imported_count"] == 2
    assert job_status["result"]["total_rows"] == 2

    # التحقق من إدخال السجلات فعلياً في قاعدة البيانات
    stmt = select(Contact).where(Contact.email == email_1)
    contact = (await db_session.execute(stmt)).scalar_one()
    assert contact.name == "سليمان الراجحي"
    assert contact.phone == phone_1
    assert contact.stage == ContactStage.QUALIFIED
    assert contact.custom_fields["المدينة"] == "الرياض"
    assert contact.custom_fields["الميزانية"] == "5000000"


@pytest.mark.asyncio
async def test_worker_handles_job_failure_cleanly():
    """التحقق من قدرة الـ Worker على التعامل مع الأخطاء وتسجيلها كـ failed دون انهيار."""
    # إرسال طلب بملف غير موجود لاختبار سيناريو الفشل
    request_data = CSVImportRequest(
        temp_file_id=f"{uuid.uuid4().hex}.csv",
        column_mapping={"الاسم": "name"},
        duplicate_policy=DuplicatePolicy.SKIP,
        default_stage=ContactStage.LEAD,
    )

    job_id = await enqueue_contact_import(request_data)

    worker = create_worker(
        WorkerSettings, burst=True, ctx={"session_factory": isolated_session_factory}
    )
    await worker.main()
    await worker.close()

    job_status = await get_import_job_status(job_id)
    assert job_status["status"] == "failed"
    assert job_status["error"] is not None
    assert "انتهت صلاحية" in job_status["error"] or "FileNotFoundError" in str(job_status["error"])
