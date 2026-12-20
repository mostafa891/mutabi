import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.modules.auth.models import User, UserRole


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """تجهيز عميل مصادق يحمل HttpOnly Cookie لمستخدم مسجل."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


async def test_list_contacts_page_renders_html(auth_client: AsyncClient):
    """التحقق من أن صفحة العملاء GET /contacts تُعرض بنجاح كود 200 للمستخدم المسجل."""
    response = await auth_client.get("/contacts")
    assert response.status_code == 200
    assert "text/html" in response.headers.get("content-type", "")
    assert "جهات الاتصال والعملاء" in response.text
    assert "إضافة عميل جديد" in response.text


async def test_get_create_form_modal(auth_client: AsyncClient):
    """التحقق من جلب نموذج إضافة عميل للنافذة المنبثقة عبر HTMX."""
    response = await auth_client.get("/contacts/new", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert "إضافة عميل جديد" in response.text
    assert 'name="name"' in response.text


async def test_create_contact_via_htmx_success(auth_client: AsyncClient):
    """التحقق من إضافة عميل بنجاح عبر HTMX وإرجاع سطر الجدول بكود 201 وترويسة الإغلاق."""
    response = await auth_client.post(
        "/contacts",
        data={
            "name": "شركة الأفق الحديثة",
            "phone": "+966501112233",
            "email": "info@alofooq.sa",
            "stage": "lead",
            "source": "website",
            "notes": "مهتمون بالحلول السحابية",
        },
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 201
    assert "شركة الأفق الحديثة" in response.text
    assert "info@alofooq.sa" in response.text
    assert "عميل محتمل" in response.text
    assert "contactSaved" in response.headers.get("HX-Trigger", "")


async def test_create_contact_duplicate_email_fails(auth_client: AsyncClient):
    """التحقق من منع تكرار البريد الإلكتروني لعميل نشط وإرجاع تنبيه الخطأ بكود 400."""
    # إضافة العميل الأول
    await auth_client.post(
        "/contacts",
        data={"name": "العميل الأول", "email": "duplicate@test.com", "stage": "lead"},
        headers={"HX-Request": "true"},
    )

    # محاولة إضافة عميل ثان بنفس البريد
    dup_response = await auth_client.post(
        "/contacts",
        data={"name": "العميل الثاني", "email": "duplicate@test.com", "stage": "lead"},
        headers={"HX-Request": "true"},
    )
    assert dup_response.status_code == 400
    assert "يوجد عميل مسجل بالفعل بنفس البريد الإلكتروني" in dup_response.text


async def test_search_and_filter_contacts(auth_client: AsyncClient):
    """التحقق من البحث الحي عبر HTMX وإرجاع جدول النتائج المطابقة فقط."""
    # إنشاء عميلين بأسماء مختلفة
    await auth_client.post(
        "/contacts",
        data={"name": "مؤسسة الأندلس للبرمجيات", "email": "contact@alandalus.com"},
        headers={"HX-Request": "true"},
    )
    await auth_client.post(
        "/contacts",
        data={"name": "متجر الورد", "phone": "+966555444333"},
        headers={"HX-Request": "true"},
    )

    # البحث عن "الأندلس" عبر HTMX
    search_response = await auth_client.get(
        "/contacts",
        params={"query": "الأندلس"},
        headers={"HX-Request": "true"},
    )
    assert search_response.status_code == 200
    assert "مؤسسة الأندلس للبرمجيات" in search_response.text
    assert "متجر الورد" not in search_response.text


async def test_search_with_empty_stage_param_does_not_fail(auth_client: AsyncClient):
    """
    التحقق من عدم حدوث خطأ 422 عند إرسال مرحلة فارغة stage="" من نموذج المتصفح.
    """
    response = await auth_client.get(
        "/contacts",
        params={"query": "الأندلس", "stage": "", "source": ""},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "contacts-table-container" in response.text


async def test_update_contact_patch(auth_client: AsyncClient):
    """التحقق من التحديث الجزئي لبيانات العميل وتغيير مرحلة المبيعات."""
    # إنشاء العميل
    create_resp = await auth_client.post(
        "/contacts",
        data={"name": "شركة التقدم", "email": "taqadom@test.com", "stage": "lead"},
        headers={"HX-Request": "true"},
    )
    # استخراج الـ ID من السطر المُعاد
    import re

    match = re.search(r'id="contact-row-(\d+)"', create_resp.text)
    assert match is not None
    contact_id = match.group(1)

    # تحديث المرحلة والاسم
    patch_resp = await auth_client.patch(
        f"/contacts/{contact_id}",
        data={"name": "شركة التقدم العالمية", "stage": "negotiation"},
        headers={"HX-Request": "true"},
    )
    assert patch_resp.status_code == 200
    assert "شركة التقدم العالمية" in patch_resp.text
    assert "قيد التفاوض" in patch_resp.text


async def test_soft_delete_and_restore_cycle(auth_client: AsyncClient):
    """
    التحقق من دورة الحذف الناعم والاسترجاع بالكامل:
    1. حذف العميل -> يختفي من القائمة النشطة.
    2. استعراض سلة المحذوفات -> يظهر السجل مع شارة 'محذوف'.
    3. الضغط على استرجاع -> يعود العميل للحالة النشطة.
    """
    # 1. إنشاء عميل
    create_resp = await auth_client.post(
        "/contacts",
        data={"name": "عميل سيتم حذفه", "email": "to_delete@test.com"},
        headers={"HX-Request": "true"},
    )
    import re

    contact_id = re.search(r'id="contact-row-(\d+)"', create_resp.text).group(1)

    # 2. الحذف الناعم (DELETE)
    del_resp = await auth_client.delete(f"/contacts/{contact_id}")
    print("DELETE STATUS:", del_resp.status_code, del_resp.text)
    assert del_resp.status_code == 200

    # 3. التحقق من أنه اختفى من القائمة العادية
    list_active = await auth_client.get("/contacts", headers={"HX-Request": "true"})
    assert f'id="contact-row-{contact_id}"' not in list_active.text

    # 4. التحقق من ظهوره في سلة المحذوفات
    list_trash = await auth_client.get(
        "/contacts", params={"include_deleted": "true"}, headers={"HX-Request": "true"}
    )
    assert f'id="contact-row-{contact_id}"' in list_trash.text
    assert "محذوف" in list_trash.text

    # 5. استرجاع العميل
    restore_resp = await auth_client.post(
        f"/contacts/{contact_id}/restore", headers={"HX-Request": "true"}
    )
    assert restore_resp.status_code == 200

    # 6. التحقق من عودته للقائمة النشطة
    list_active_again = await auth_client.get("/contacts", headers={"HX-Request": "true"})
    assert f'id="contact-row-{contact_id}"' in list_active_again.text


async def test_api_list_contacts_json(auth_client: AsyncClient):
    """التحقق من مسار REST API الخاص بإرجاع العملاء كـ JSON لـ Swagger UI."""
    response = await auth_client.get("/contacts/api/all")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)


async def test_contact_drawer_quick_view(auth_client: AsyncClient):
    """التحقق من درج المعاينة السريعة GET /contacts/{id}/drawer."""
    import random
    import re
    import uuid

    uid = uuid.uuid4().hex[:6]
    rand_phone = f"+9665{random.randint(10000000, 99999999)}"
    create_resp = await auth_client.post(
        "/contacts",
        data={
            "name": f"شركة المسار الرقمي {uid}",
            "company": "المسار الرقمي القابضة",
            "job_title": "الرئيس التنفيذي",
            "email": f"ceo_{uid}@almasar.sa",
            "phone": rand_phone,
            "priority": "high",
            "stage": "qualified",
        },
        headers={"HX-Request": "true"},
    )
    contact_id = re.search(r'id="contact-row-(\d+)"', create_resp.text).group(1)

    drawer_resp = await auth_client.get(f"/contacts/{contact_id}/drawer")
    assert drawer_resp.status_code == 200
    assert "شركة المسار الرقمي" in drawer_resp.text
    assert "المسار الرقمي القابضة" in drawer_resp.text
    assert "الرئيس التنفيذي" in drawer_resp.text
    assert "أولوية مرتفعة" in drawer_resp.text
    assert "عرض الملف الكامل 360°" in drawer_resp.text


async def test_bulk_stage_update(auth_client: AsyncClient):
    """التحقق من تحديث مرحلة مجموعة عملاء دفعة واحدة عبر POST /contacts/bulk/stage."""
    import re

    c1 = await auth_client.post(
        "/contacts",
        data={"name": "عميل جماعي 1", "email": "bulk1@test.com", "stage": "lead"},
        headers={"HX-Request": "true"},
    )
    c2 = await auth_client.post(
        "/contacts",
        data={"name": "عميل جماعي 2", "email": "bulk2@test.com", "stage": "lead"},
        headers={"HX-Request": "true"},
    )
    id1 = int(re.search(r'id="contact-row-(\d+)"', c1.text).group(1))
    id2 = int(re.search(r'id="contact-row-(\d+)"', c2.text).group(1))

    bulk_resp = await auth_client.post(
        "/contacts/bulk/stage",
        data={"contact_ids": f"{id1},{id2}", "stage": "proposal"},
    )
    assert bulk_resp.status_code == 200
    assert "contactSaved" in bulk_resp.headers.get("HX-Trigger", "")


async def test_bulk_delete_contacts(auth_client: AsyncClient):
    """التحقق من الحذف الناعم الجماعي عبر POST /contacts/bulk/delete."""
    import re

    c1 = await auth_client.post(
        "/contacts",
        data={"name": "عميل للحذف 1", "email": "bdel1@test.com"},
        headers={"HX-Request": "true"},
    )
    c2 = await auth_client.post(
        "/contacts",
        data={"name": "عميل للحذف 2", "email": "bdel2@test.com"},
        headers={"HX-Request": "true"},
    )
    id1 = int(re.search(r'id="contact-row-(\d+)"', c1.text).group(1))
    id2 = int(re.search(r'id="contact-row-(\d+)"', c2.text).group(1))

    del_resp = await auth_client.post(
        "/contacts/bulk/delete",
        data={"contact_ids": f"{id1},{id2}"},
    )
    assert del_resp.status_code == 200
    assert "contactDeleted" in del_resp.headers.get("HX-Trigger", "")


async def test_export_contacts_csv(
    auth_client: AsyncClient,
    test_user: User,
    db_session: AsyncSession,
):
    """التحقق من تصدير العملاء إلى ملف CSV بترميز UTF-8 مع BOM لبرنامج Excel."""
    test_user.role = UserRole.ADMIN
    await db_session.flush()

    await auth_client.post(
        "/contacts",
        data={"name": "عميل التصدير", "company": "شركة التصدير", "email": "export@test.com"},
        headers={"HX-Request": "true"},
    )

    export_resp = await auth_client.get("/contacts/export")
    assert export_resp.status_code == 200
    assert "text/csv" in export_resp.headers.get("content-type", "")
    assert "attachment; filename=" in export_resp.headers.get("content-disposition", "")
    # التحقق من وجود BOM \ufeff
    assert export_resp.text.startswith("\ufeff")
    assert "اسم العميل" in export_resp.text
    assert "شركة التصدير" in export_resp.text


async def test_grid_view_renders_cards(auth_client: AsyncClient):
    """التحقق من إرجاع شبكة البطاقات عند اختيار view_type=grid."""
    await auth_client.post(
        "/contacts",
        data={"name": "عميل البطاقة", "company": "شركة البطاقات", "email": "card@test.com"},
        headers={"HX-Request": "true"},
    )

    grid_resp = await auth_client.get(
        "/contacts",
        params={"view_type": "grid"},
        headers={"HX-Request": "true"},
    )
    assert grid_resp.status_code == 200
    assert "contact-card-" in grid_resp.text
    assert "عميل البطاقة" in grid_resp.text
    assert "شركة البطاقات" in grid_resp.text


async def test_sort_contacts_endpoint(auth_client: AsyncClient):
    """التحقق من الترتيب حسب حقول مختلفة دون أي استثناءات."""
    for sort_col in ["name", "deals_value", "priority", "created_at"]:
        resp = await auth_client.get(
            "/contacts",
            params={"sort_by": sort_col, "sort_order": "asc"},
            headers={"HX-Request": "true"},
        )
        assert resp.status_code == 200
        assert "contacts-table-container" in resp.text


async def test_bulk_operations_edge_cases(auth_client: AsyncClient):
    """التحقق من متانة العمليات الجماعية عند تمرير مصفوفات فارغة أو معرفات غير موجودة."""
    # 1. تحديث مرحلة بمصفوفة معرفات فارغة
    empty_stage_resp = await auth_client.post(
        "/contacts/bulk/stage",
        data={"stage": "qualified"},
    )
    assert empty_stage_resp.status_code == 400
    assert "يجب تحديد عميل واحد على الأقل" in empty_stage_resp.json()["detail"]

    # 2. حذف جماعي بمصفوفة فارغة
    empty_del_resp = await auth_client.post(
        "/contacts/bulk/delete",
        data={},
    )
    assert empty_del_resp.status_code == 400
    assert "يجب تحديد عميل واحد على الأقل" in empty_del_resp.json()["detail"]

    # 3. تحديث مرحلة لمعرفات غير موجودة إطلاقاً في قاعدة البيانات
    non_existent_resp = await auth_client.post(
        "/contacts/bulk/stage",
        data={"contact_ids": "999991,999992", "stage": "proposal"},
    )
    assert non_existent_resp.status_code == 200
    assert "0" in non_existent_resp.headers.get("HX-Trigger", "")


async def test_csv_export_special_chars_and_bom(
    auth_client: AsyncClient,
    test_user: User,
    db_session: AsyncSession,
):
    """التحقق من تصدير الـ CSV مع رموز خاصة وعلامات ترقيم وفاصلات وترميز UTF-8 BOM."""
    test_user.role = UserRole.ADMIN
    await db_session.flush()

    import csv
    import io

    # إنشاء عميل يحتوي على فاصلات وعلامات تنصيص
    await auth_client.post(
        "/contacts",
        data={
            "name": 'شركة "النجاح", المحدودة',
            "company": "مجموعة الأفق, فرع الرياض",
            "notes": "ملاحظة تحتوي على, فواصل متعددة\nوسطر جديد",
            "stage": "qualified",
        },
        headers={"HX-Request": "true"},
    )

    resp = await auth_client.get("/contacts/export")
    assert resp.status_code == 200
    assert resp.text.startswith("\ufeff")

    # فحص قابلية قراءة الملف بمحلل CSV بدون أخطاء تكسير الحقول
    reader = csv.reader(io.StringIO(resp.text))
    rows = list(reader)
    assert len(rows) >= 2  # صف العناوين + صف البيانات على الأقل
    headers = rows[0]
    assert "اسم العميل" in headers
    assert "إجمالي قيمة الصفقات (ر.س)" in headers


async def test_create_and_read_contact_with_custom_fields(auth_client: AsyncClient):
    """التحقق من إنشاء عميل بحقول مخصصة JSONB وعرضها في صفحة التفاصيل والدرج والـ API."""
    import urllib.parse

    # 1. إنشاء العميل مع حقول مخصصة ديناميكية
    body = urllib.parse.urlencode(
        {
            "name": "شركة التطوير العقاري",
            "phone": "+966551234567",
            "email": "re@development.sa",
            "cf_key": ["الميزانية", "نوع المشروع"],
            "cf_value": ["500,000 ريال", "مجمع سكني تجاري"],
        },
        doseq=True,
    )
    create_resp = await auth_client.post(
        "/contacts",
        content=body,
        headers={"HX-Request": "true", "content-type": "application/x-www-form-urlencoded"},
    )
    assert create_resp.status_code == 201

    # استخراج معرف العميل من الاستجابة
    api_list = await auth_client.get("/contacts/api/all")
    assert api_list.status_code == 200
    created = next(c for c in api_list.json() if c["name"] == "شركة التطوير العقاري")
    assert created["custom_fields"]["الميزانية"] == "500,000 ريال"
    assert created["custom_fields"]["نوع المشروع"] == "مجمع سكني تجاري"
    contact_id = created["id"]

    # 2. فحص عرض الحقول المخصصة في صفحة التفاصيل 360°
    detail_resp = await auth_client.get(f"/contacts/{contact_id}")
    assert detail_resp.status_code == 200
    assert "الحقول المخصصة" in detail_resp.text
    assert "الميزانية" in detail_resp.text
    assert "500,000 ريال" in detail_resp.text

    # 3. فحص عرض الحقول المخصصة في درج المعاينة السريعة Drawer
    drawer_resp = await auth_client.get(f"/contacts/{contact_id}/drawer")
    assert drawer_resp.status_code == 200
    assert "الحقول المخصصة" in drawer_resp.text
    assert "نوع المشروع" in drawer_resp.text

    # 4. تحديث الحقول المخصصة عبر PATCH
    patch_body = urllib.parse.urlencode(
        {
            "name": "شركة التطوير العقاري المحدثة",
            "cf_key": ["الميزانية", "الحالة التعاقدية"],
            "cf_value": ["750,000 ريال", "تم توقيع NDA"],
        },
        doseq=True,
    )
    patch_resp = await auth_client.patch(
        f"/contacts/{contact_id}",
        content=patch_body,
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert patch_resp.status_code == 200

    # التأكد من التحديث في الـ API
    single_api = await auth_client.get(f"/contacts/api/{contact_id}")
    assert single_api.status_code == 200
    updated_data = single_api.json()
    assert updated_data["custom_fields"]["الميزانية"] == "750,000 ريال"
    assert updated_data["custom_fields"]["الحالة التعاقدية"] == "تم توقيع NDA"
