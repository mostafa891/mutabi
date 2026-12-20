import io
import json
import uuid

import pytest
from arq.connections import RedisSettings, create_pool
from httpx import AsyncClient

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.contacts.csv_service import csv_import_service


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """تجهيز عميل مصادق يحمل HttpOnly Cookie لمستخدم مسجل."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.mark.asyncio
async def test_get_import_modal_endpoint(auth_client: AsyncClient):
    """التحقق من إرجاع نافذة رفع ملف CSV للمستخدم المسجل."""
    response = await auth_client.get("/contacts/import/modal")
    assert response.status_code == 200
    assert "استيراد جهات الاتصال من CSV" in response.text
    assert 'type="file"' in response.text
    assert 'name="file"' in response.text


@pytest.mark.asyncio
async def test_upload_invalid_file_extension(auth_client: AsyncClient):
    """التحقق من رفض صيغ الملفات غير المدعومة (مثل PDF أو صور)."""
    fake_file = io.BytesIO(b"%PDF-1.4 fake content")
    response = await auth_client.post(
        "/contacts/import/upload",
        files={"file": ("document.pdf", fake_file, "application/pdf")},
    )
    assert response.status_code == 200
    assert "صيغة الملف غير مدعومة" in response.text


@pytest.mark.asyncio
async def test_upload_valid_csv_generates_mapping_view(auth_client: AsyncClient):
    """التحقق من رفع ملف CSV صالح وتوليد جدول المعاينة ومطابقة الأعمدة."""
    csv_data = (
        "الاسم الكامل,رقم الجوال,البريد الإلكتروني,الميزانية المتوقعة\n"
        "عبدالرحمن السعيد,+966531112233,abdulrahman@test.com,950000 ريال\n"
    ).encode("utf-8-sig")

    file_obj = io.BytesIO(csv_data)
    response = await auth_client.post(
        "/contacts/import/upload",
        files={"file": ("clients_sample.csv", file_obj, "text/csv")},
    )

    assert response.status_code == 200
    html = response.text
    assert "معاينة ومطابقة الأعمدة" in html
    assert "clients_sample.csv" in html
    assert "temp_file_id" in html
    assert "الاسم الكامل" in html
    assert "الميزانية المتوقعة" in html
    # فحص الاقتراح الذكي للحقول
    assert 'value="name"' in html
    assert 'value="phone"' in html
    assert 'value="email"' in html
    assert "custom_fields:الميزانية المتوقعة" in html


@pytest.mark.asyncio
async def test_confirm_import_job_enqueues_and_returns_progress(auth_client: AsyncClient):
    """التحقق من إرسال تأكيد الاستيراد وتوليد معرف المهمة وشاشة التقدم اللحظي."""
    # 1. تجهيز ملف معاينة
    csv_bytes = "الاسم,الهاتف,البريد\nماجد المهندس,+966541112233,majed@test.com\n".encode()
    preview = await csv_import_service.generate_preview(csv_bytes, "confirm_test.csv")

    # 2. إرسال تأكيد الاستيراد
    form_data = {
        "temp_file_id": preview.temp_file_id,
        "duplicate_policy": "skip",
        "default_stage": "qualified",
        "mapping__الاسم": "name",
        "mapping__الهاتف": "phone",
        "mapping__البريد": "email",
    }

    response = await auth_client.post("/contacts/import/confirm", data=form_data)
    assert response.status_code == 200
    html = response.text
    assert "جارٍ معالجة واستيراد البيانات في الخلفية" in html
    assert "import/status/" in html
    assert 'hx-trigger="every 1s"' in html


@pytest.mark.asyncio
async def test_get_import_status_completed(auth_client: AsyncClient):
    """التحقق من فحص حالة مهمة مكتملة وإرجاع تقرير النجاح مع ترويسة HX-Trigger."""
    # محاكاة حفظ نتيجة مهمة مكتملة في Redis
    fake_job_id = f"test_job_{uuid.uuid4().hex}"
    pool = await create_pool(RedisSettings.from_dsn(settings.REDIS_URL))
    result_data = {
        "status": "completed",
        "processed": 5,
        "result": {
            "total_rows": 5,
            "imported_count": 4,
            "updated_count": 0,
            "skipped_count": 1,
            "error_count": 0,
            "errors": [],
        },
        "error": None,
    }
    await pool.set(f"import_progress:{fake_job_id}", json.dumps(result_data), ex=60)
    await pool.aclose()

    response = await auth_client.get(f"/contacts/import/status/{fake_job_id}")
    assert response.status_code == 200
    assert response.headers.get("HX-Trigger") == "contactSaved"
    assert "اكتمل استيراد البيانات بنجاح!" in response.text
    assert "جديد تمت إضافته" in response.text
    assert "4" in response.text


@pytest.mark.asyncio
async def test_download_rejected_csv_endpoint(auth_client: AsyncClient):
    """التحقق من تنزيل ملف السطور المرفوضة عبر نقطة النهاية المخصصة."""
    # 1. إنشاء ملف أخطاء تجريبي
    fake_file_id = f"rejected_test_{uuid.uuid4().hex}.csv"
    fake_path = csv_import_service.TEMP_UPLOAD_DIR / fake_file_id
    fake_path.write_text("الاسم,سبب الرفض\nعميل مجهول,لا يوجد هاتف أو بريد\n", encoding="utf-8-sig")

    try:
        response = await auth_client.get(f"/contacts/import/rejected/{fake_file_id}")
        assert response.status_code == 200
        assert "text/csv" in response.headers.get("content-type", "")
        assert "rejected_contacts_for_review.csv" in response.headers.get("content-disposition", "")
        assert "عميل مجهول" in response.text
    finally:
        if fake_path.exists():
            fake_path.unlink()


@pytest.mark.asyncio
async def test_confirm_import_abort_strategy(auth_client: AsyncClient):
    """التحقق من تعامل المسار مع خيار العميل بإلغاء الاستيراد لمراجعة الملف الأصلي."""
    csv_bytes = "الاسم,الهاتف\nعميل,+966500000000\n".encode()
    preview = await csv_import_service.generate_preview(csv_bytes, "abort_req_test.csv")

    form_data = {
        "temp_file_id": preview.temp_file_id,
        "error_handling_strategy": "abort",
        "duplicate_policy": "skip",
        "default_stage": "lead",
    }

    response = await auth_client.post("/contacts/import/confirm", data=form_data)
    assert response.status_code == 200
    assert "تم إلغاء عملية الاستيراد بناءً على اختيارك" in response.text


@pytest.mark.asyncio
async def test_import_progress_displays_determinate_percentage(auth_client: AsyncClient):
    """التحقق من أن شريط التقدم يحتوي على قيمة ونسبة مئوية واضحة بدلاً من الحركة المعلقة."""
    fake_job_id = f"test_prog_{uuid.uuid4().hex}"
    pool = await create_pool(RedisSettings.from_dsn(settings.REDIS_URL))
    prog_data = {
        "status": "processing",
        "processed": 50,
        "total_rows": 100,
        "percent": 50,
        "result": None,
        "error": None,
    }
    await pool.set(f"import_progress:{fake_job_id}", json.dumps(prog_data), ex=60)
    await pool.aclose()

    response = await auth_client.get(f"/contacts/import/status/{fake_job_id}")
    assert response.status_code == 200
    assert 'value="50"' in response.text
    assert 'max="100"' in response.text
    assert "50%" in response.text
    assert "50 من أصل 100 سجل" in response.text


@pytest.mark.asyncio
async def test_active_import_banner_and_dismiss(auth_client: AsyncClient, test_user: User):
    """التحقق من ظهور شريط التنبيه عند وجود مهمة نشطة وإمكانية إخفائه."""
    fake_job_id = f"test_banner_{uuid.uuid4().hex}"
    pool = await create_pool(RedisSettings.from_dsn(settings.REDIS_URL))
    prog_data = {
        "status": "processing",
        "processed": 10,
        "total_rows": 50,
        "percent": 20,
        "result": None,
        "error": None,
    }
    await pool.set(f"import_progress:{fake_job_id}", json.dumps(prog_data), ex=60)
    await pool.set(f"active_import_user:{test_user.id}", fake_job_id, ex=60)
    await pool.aclose()

    # 1. زيارة صفحة العملاء يجب أن تظهر شريط المهمة النشطة
    res = await auth_client.get("/contacts")
    assert res.status_code == 200
    assert "active-import-banner" in res.text
    assert "عملية استيراد CSV جارية في الخلفية" in res.text
    assert "20%" in res.text

    # 2. إخفاء التنبيه عبر DELETE
    del_res = await auth_client.delete(f"/contacts/import/dismiss/{fake_job_id}")
    assert del_res.status_code == 200

    # 3. التحقق من مسحه من Redis
    pool = await create_pool(RedisSettings.from_dsn(settings.REDIS_URL))
    saved_key = await pool.get(f"active_import_user:{test_user.id}")
    await pool.aclose()
    assert saved_key is None
