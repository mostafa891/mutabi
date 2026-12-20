from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.modules.contacts.repository import ContactRepository
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.pipeline.repository import DealRepository


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """تجهيز عميل مصادق يحمل HttpOnly Cookie لمستخدم مسجل."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


async def test_pipeline_page_renders_html(auth_client: AsyncClient):
    """التحقق من أن صفحة الكانبان GET /pipeline تُعرض بنجاح كود 200 مع الصفقات."""
    response = await auth_client.get("/pipeline")
    assert response.status_code == 200
    assert "text/html" in response.headers.get("content-type", "")
    assert "مسار المبيعات" in response.text
    assert "عميل محتمل" in response.text
    assert "صفقة ناجحة" in response.text


async def test_pipeline_page_htmx_partial(auth_client: AsyncClient):
    """التحقق من جلب لوحة الكانبان كـ Partial عبر HTMX."""
    response = await auth_client.get("/pipeline", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert "kanban-column-lead" in response.text
    assert "kanban-column-won" in response.text


async def test_create_and_update_deal_via_pipeline(auth_client: AsyncClient):
    """التحقق من إنشاء صفقة بيعية جديدة ونقلها بين المراحل وتفاصيلها."""
    # 1. إنشاء عميل أولاً لربط الصفقة به
    create_contact_resp = await auth_client.post(
        "/contacts",
        data={
            "name": "شركة التقنية للحلول المتقدمة",
            "phone": "+966544332211",
            "email": "deals_contact@example.com",
            "stage": "lead",
        },
        headers={"HX-Request": "true"},
    )
    assert create_contact_resp.status_code == 201

    contacts_list = (await auth_client.get("/contacts/api/all")).json()
    contact = next(c for c in contacts_list if c["email"] == "deals_contact@example.com")
    contact_id = contact["id"]

    # 2. جلب نموذج إضافة صفقة جديدة GET /pipeline/deals/new
    form_resp = await auth_client.get("/pipeline/deals/new", headers={"HX-Request": "true"})
    assert form_resp.status_code == 200
    assert "إضافة صفقة بيعية جديدة" in form_resp.text

    # 3. إنشاء صفقة جديدة POST /pipeline/deals مع تحديد العملة
    deal_resp = await auth_client.post(
        "/pipeline/deals",
        data={
            "title": "عقد توريد خوادم سحابية",
            "value": "45000.00",
            "currency": "USD",
            "stage": "proposal",
            "contact_id": str(contact_id),
            "notes": "تم إرسال العرض للرئيس التنفيذي",
        },
        headers={"HX-Request": "true"},
    )
    assert deal_resp.status_code == 201
    assert "dealSaved" in deal_resp.headers.get("HX-Trigger", "")
    assert "عقد توريد خوادم سحابية" in deal_resp.text
    assert "USD" in deal_resp.text

    # 4. جلب صفحة الكانبان للتأكد من وجود الصفقة والعملة
    board_page = await auth_client.get("/pipeline", headers={"HX-Request": "true"})
    assert "عقد توريد خوادم سحابية" in board_page.text
    assert "USD" in board_page.text


async def test_deal_detail_page_and_update(auth_client: AsyncClient):
    """التحقق من فتح صفحة تفاصيل الصفقة GET /pipeline/deals/{id} وتعديل بياناتها."""
    # إنشاء عميل
    await auth_client.post(
        "/contacts",
        data={
            "name": "مؤسسة النور الدولية",
            "email": "alnoor@example.com",
            "stage": "qualified",
        },
        headers={"HX-Request": "true"},
    )
    contact = next(
        c
        for c in (await auth_client.get("/contacts/api/all")).json()
        if c["email"] == "alnoor@example.com"
    )

    # إنشاء صفقة
    deal_resp = await auth_client.post(
        "/pipeline/deals",
        data={
            "title": "مشروع التحول الرقمي",
            "value": "80000.00",
            "stage": "negotiation",
            "contact_id": str(contact["id"]),
            "notes": "مفاوضات على الدفعات",
        },
        headers={"HX-Request": "true"},
    )
    assert deal_resp.status_code == 201
    assert "مشروع التحول الرقمي" in deal_resp.text

    import re

    match = re.search(r'href="/pipeline/deals/(\d+)"[^>]*>\s*مشروع التحول الرقمي', deal_resp.text)
    assert match is not None
    deal_id = int(match.group(1))

    detail_resp = await auth_client.get(f"/pipeline/deals/{deal_id}")
    assert detail_resp.status_code == 200
    assert "مشروع التحول الرقمي" in detail_resp.text
    assert "80,000.00" in detail_resp.text
    assert "مؤسسة النور الدولية" in detail_resp.text

    # تعديل بيانات الصفقة
    patch_resp = await auth_client.patch(
        f"/pipeline/deals/{deal_id}",
        data={
            "title": "مشروع التحول الرقمي - النسخة الكاملة",
            "value": "95000.00",
            "probability": "85",
            "notes": "تمت الموافقة المبدئية",
        },
        headers={"HX-Request": "true"},
    )
    assert patch_resp.status_code == 200
    assert "مشروع التحول الرقمي - النسخة الكاملة" in patch_resp.text
    assert "95,000.00" in patch_resp.text


async def test_update_contact_stage_compatibility(auth_client: AsyncClient):
    """التحقق من التوافقية السابقة مع تحديث مرحلة جهة الاتصال."""
    create_resp = await auth_client.post(
        "/contacts",
        data={
            "name": "عميل تجربة التوافقية",
            "phone": "+966555999881",
            "email": "compat_test@example.com",
            "stage": "lead",
        },
        headers={"HX-Request": "true"},
    )
    assert create_resp.status_code == 201

    contacts_list = (await auth_client.get("/contacts/api/all")).json()
    created_contact = next(c for c in contacts_list if c["email"] == "compat_test@example.com")
    contact_id = created_contact["id"]

    patch_resp = await auth_client.patch(
        f"/pipeline/contacts/{contact_id}/stage",
        data={"stage": "won"},
        headers={"HX-Request": "true"},
    )
    assert patch_resp.status_code == 200
    assert "stageChanged" in patch_resp.headers.get("HX-Trigger", "")


async def test_delete_deal_via_pipeline(auth_client: AsyncClient):
    """التحقق من الحذف الناعم للصفقة وتحديث الإحصائيات وظهورها في ملف العميل."""
    import re

    # 1. إنشاء عميل
    c_resp = await auth_client.post(
        "/contacts",
        data={"name": "عميل تجربة حذف الصفقة", "email": "del_deal@example.com"},
        headers={"HX-Request": "true"},
    )
    assert c_resp.status_code == 201
    contact = next(
        c
        for c in (await auth_client.get("/contacts/api/all")).json()
        if c["email"] == "del_deal@example.com"
    )

    # 2. إنشاء صفقة
    d_resp = await auth_client.post(
        "/pipeline/deals",
        data={
            "title": "صفقة للاختبار والحذف",
            "value": "25000",
            "stage": "proposal",
            "contact_id": str(contact["id"]),
        },
        headers={"HX-Request": "true"},
    )
    assert d_resp.status_code == 201

    match = re.search(r'href="/pipeline/deals/(\d+)"[^>]*>\s*صفقة للاختبار والحذف', d_resp.text)
    assert match is not None
    deal_id = int(match.group(1))

    # 3. التأكد من ظهور الصفقة في ملف العميل
    contact_page = await auth_client.get(f"/contacts/{contact['id']}")
    assert contact_page.status_code == 200
    assert "صفقة للاختبار والحذف" in contact_page.text

    # 4. حذف الصفقة
    del_resp = await auth_client.delete(f"/pipeline/deals/{deal_id}")
    assert del_resp.status_code == 200

    # 5. التأكد من اختفائها من تفاصيل الصفقة (ترجع 404 لأنها محذوفة ناعماً)
    get_del = await auth_client.get(f"/pipeline/deals/{deal_id}")
    assert get_del.status_code == 404


async def test_deal_expected_close_date_and_duplicate_validation(auth_client: AsyncClient):
    """التحقق من حفظ تاريخ الإغلاق المتوقع ومنع إنشاء صفقات مكررة نشطة لنفس العميل."""
    import re

    # 1. إنشاء عميل جديد
    await auth_client.post(
        "/contacts",
        data={
            "name": "شركة الأفق للاستشارات",
            "email": "horizon@example.com",
            "stage": "lead",
        },
        headers={"HX-Request": "true"},
    )
    contact = next(
        c
        for c in (await auth_client.get("/contacts/api/all")).json()
        if c["email"] == "horizon@example.com"
    )

    # 2. إنشاء صفقة مع تاريخ إغلاق متوقع
    resp1 = await auth_client.post(
        "/pipeline/deals",
        data={
            "title": "عقد صيانة سنوي",
            "value": "15000",
            "stage": "lead",
            "contact_id": str(contact["id"]),
            "expected_close_date": "2026-12-31",
        },
        headers={"HX-Request": "true"},
    )
    assert resp1.status_code == 201

    match = re.search(r'href="/pipeline/deals/(\d+)"[^>]*>\s*عقد صيانة سنوي', resp1.text)
    assert match is not None
    deal_id = int(match.group(1))

    # التحقق من ظهور التاريخ في صفحة التفاصيل
    detail_resp = await auth_client.get(f"/pipeline/deals/{deal_id}")
    assert detail_resp.status_code == 200
    assert "2026-12-31" in detail_resp.text

    # 3. محاولة إنشاء صفقة مكررة بنفس الاسم وهي مفتوحة لنفس العميل (يجب أن تفشل برمز 400)
    dup_resp = await auth_client.post(
        "/pipeline/deals",
        data={
            "title": "عقد صيانة سنوي",
            "value": "20000",
            "stage": "qualified",
            "contact_id": str(contact["id"]),
        },
        headers={"HX-Request": "true"},
    )
    assert dup_resp.status_code == 400
    assert "توجد بالفعل صفقة نشطة ومفتوحة بنفس العنوان" in dup_resp.text

    # 4. إغلاق الصفقة الأولى (Won)
    stage_resp = await auth_client.patch(
        f"/pipeline/deals/{deal_id}/stage",
        data={"stage": "won"},
        headers={"HX-Request": "true"},
    )
    assert stage_resp.status_code == 200

    # 5. الآن يمكن إنشاء صفقة جديدة بنفس العنوان (لأن السابقة أغلقت)
    renew_resp = await auth_client.post(
        "/pipeline/deals",
        data={
            "title": "عقد صيانة سنوي",
            "value": "22000",
            "stage": "qualified",
            "contact_id": str(contact["id"]),
        },
        headers={"HX-Request": "true"},
    )
    assert renew_resp.status_code == 201


async def test_create_deal_modal_with_contact_id(auth_client: AsyncClient):
    """التحقق من تحديد العميل مسبقاً عند طلب نافذة إضافة صفقة من صفحة العميل."""
    # إنشاء عميل
    await auth_client.post(
        "/contacts",
        data={
            "name": "المهندس عمر خليل",
            "phone": "+966551234567",
            "email": "omar_kh@example.com",
            "stage": "qualified",
        },
        headers={"HX-Request": "true"},
    )
    contacts_resp = await auth_client.get("/contacts/api/all?query=omar_kh@example.com")
    assert contacts_resp.status_code == 200
    contacts_list = contacts_resp.json()
    assert len(contacts_list) > 0
    contact = contacts_list[0]

    modal_resp = await auth_client.get(f"/pipeline/deals/new?contact_id={contact['id']}")
    assert modal_resp.status_code == 200
    assert f'value="{contact["id"]}" selected' in modal_resp.text


async def test_create_deal_with_custom_fields(auth_client: AsyncClient):
    """التحقق من إنشاء صفقة بحقول مخصصة واسترجاعها بنجاح."""
    # 1. إنشاء العميل
    await auth_client.post(
        "/contacts",
        data={"name": "عميل تجربة صفقات مخصصة", "email": "deal_cf@example.com"},
        headers={"HX-Request": "true"},
    )
    contacts_list = (await auth_client.get("/contacts/api/all?query=deal_cf@example.com")).json()
    contact_id = contacts_list[0]["id"]

    import urllib.parse

    # 2. إنشاء صفقة مع حقول مخصصة
    deal_body = urllib.parse.urlencode(
        {
            "title": "صفقة توريد معدات برمجية",
            "value": "45000.00",
            "currency": "SAR",
            "contact_id": str(contact_id),
            "stage": "lead",
            "cf_key": ["طريقة الدفع", "فترة الضمان"],
            "cf_value": ["دفعتين", "سنتين شامل الدعم"],
        },
        doseq=True,
    )
    resp = await auth_client.post(
        "/pipeline/deals",
        content=deal_body,
        headers={"HX-Request": "true", "content-type": "application/x-www-form-urlencoded"},
    )
    assert resp.status_code == 201
    assert "صفقة توريد معدات برمجية" in resp.text


async def test_deals_table_view_rendering(auth_client: AsyncClient):
    """التحقق من أن عرض جدول الصفقات GET /pipeline?view_type=table يعمل بسلاسة."""
    # طلب كامل
    resp = await auth_client.get("/pipeline?view_type=table")
    assert resp.status_code == 200
    assert "deals-table-container" in resp.text
    assert "overflow-y-auto" in resp.text
    assert "flex-1 min-h-0" in resp.text
    assert "القيمة المالية" in resp.text
    assert "الاحتمالية" in resp.text

    # طلب HTMX Partial
    htmx_resp = await auth_client.get("/pipeline?view_type=table", headers={"HX-Request": "true"})
    assert htmx_resp.status_code == 200
    assert "deals-table-container" in htmx_resp.text
    assert "overflow-y-auto" in htmx_resp.text
    assert "<!DOCTYPE html>" not in htmx_resp.text


async def test_deals_trash_bin_and_lifecycle(
    auth_client: AsyncClient,
    test_user: User,
    db_session: AsyncSession,
):
    """التحقق من دورة حياة سلة المحذوفات للصفقات: حذف ناعم، استرجاع، وحذف نهائي بصلاحية الجذر."""
    test_user.role = UserRole.ROOT
    await db_session.flush()
    import re

    # 1. إنشاء عميل
    await auth_client.post(
        "/contacts",
        data={"name": "عميل تجربة سلة صفقات 888", "email": "deal_trash_888@example.com"},
        headers={"HX-Request": "true"},
    )
    c_list = (await auth_client.get("/contacts/api/all?query=deal_trash_888@example.com")).json()
    contact_id = c_list[0]["id"]

    # 2. إنشاء صفقة
    d_resp = await auth_client.post(
        "/pipeline/deals",
        data={
            "title": "صفقة سلة المهملات 888",
            "value": "77000",
            "stage": "qualified",
            "contact_id": str(contact_id),
        },
        headers={"HX-Request": "true"},
    )
    assert d_resp.status_code == 201
    match = re.search(r'href="/pipeline/deals/(\d+)"[^>]*>\s*صفقة سلة المهملات 888', d_resp.text)
    assert match is not None
    deal_id = int(match.group(1))

    # 3. حذف ناعم للصفقة DELETE /pipeline/deals/{id}
    del_resp = await auth_client.delete(
        f"/pipeline/deals/{deal_id}", headers={"HX-Request": "true"}
    )
    assert del_resp.status_code == 200
    assert "dealDeleted" in del_resp.headers.get("HX-Trigger", "")

    # 4. التأكد من ظهورها في سلة المحذوفات GET /pipeline?view_deleted=true
    trash_resp = await auth_client.get(
        "/pipeline?view_deleted=true&search=888", headers={"HX-Request": "true"}
    )
    assert trash_resp.status_code == 200
    assert "صفقة سلة المهملات 888" in trash_resp.text
    assert "استرجاع" in trash_resp.text
    assert "نهائي" in trash_resp.text

    # 5. استرجاع الصفقة POST /pipeline/deals/{id}/restore
    restore_resp = await auth_client.post(
        f"/pipeline/deals/{deal_id}/restore", headers={"HX-Request": "true"}
    )
    assert restore_resp.status_code == 200
    assert "dealRestored" in restore_resp.headers.get("HX-Trigger", "")

    # 6. التأكد من عودتها لجدول الصفقات النشط
    active_resp = await auth_client.get(
        "/pipeline?view_type=table&search=888", headers={"HX-Request": "true"}
    )
    assert active_resp.status_code == 200
    assert "صفقة سلة المهملات 888" in active_resp.text

    # 7. حذف ناعم ثم حذف نهائي DELETE /pipeline/deals/{id}/purge
    await auth_client.delete(f"/pipeline/deals/{deal_id}", headers={"HX-Request": "true"})
    purge_resp = await auth_client.delete(
        f"/pipeline/deals/{deal_id}/purge", headers={"HX-Request": "true"}
    )
    assert purge_resp.status_code == 200
    assert "dealPurged" in purge_resp.headers.get("HX-Trigger", "")

    # 8. التأكد من إزالتها كلياً من سلة المحذوفات
    trash_again = await auth_client.get(
        "/pipeline?view_deleted=true&search=888", headers={"HX-Request": "true"}
    )
    assert trash_again.status_code == 200
    assert "صفقة سلة المهملات 888" not in trash_again.text


@pytest.mark.asyncio
async def test_deals_csv_export_and_bulk_operations(
    auth_client: AsyncClient,
    db_session: AsyncSession,
    test_user: User,
):
    """التحقق من تصدير الصفقات بصيغة CSV وتنفيذ العمليات الجماعية (تغيير مرحلة وحذف جماعي)."""
    test_user.role = UserRole.ADMIN
    await db_session.flush()

    contact_repo = ContactRepository()
    test_contact = await contact_repo.create(
        db_session,
        Contact(
            name="عميل اختبار الصفقات المجمعة",
            email="bulk_deals@example.com",
            stage=ContactStage.LEAD,
        ),
    )

    # 1. إنشاء صفقتين للاختبار الجماعي
    resp1 = await auth_client.post(
        "/pipeline/deals",
        data={
            "title": "صفقة جماعية 1",
            "value": "20000",
            "stage": "lead",
            "contact_id": str(test_contact.id),
        },
        headers={"HX-Request": "true"},
    )
    assert resp1.status_code == 201

    resp2 = await auth_client.post(
        "/pipeline/deals",
        data={
            "title": "صفقة جماعية 2",
            "value": "30000",
            "stage": "lead",
            "contact_id": str(test_contact.id),
        },
        headers={"HX-Request": "true"},
    )
    assert resp2.status_code == 201

    # استخراج المعرفات
    import re

    match1 = re.search(r'href="/pipeline/deals/(\d+)"[^>]*>\s*صفقة جماعية 1', resp1.text)
    match2 = re.search(r'href="/pipeline/deals/(\d+)"[^>]*>\s*صفقة جماعية 2', resp2.text)
    assert match1 is not None and match2 is not None
    id1, id2 = int(match1.group(1)), int(match2.group(1))

    # 2. اختبار تصدير CSV
    export_resp = await auth_client.get("/pipeline/export/csv")
    assert export_resp.status_code == 200
    assert "text/csv" in export_resp.headers["Content-Type"]
    assert "صفقة جماعية 1" in export_resp.text
    assert "صفقة جماعية 2" in export_resp.text

    # 3. اختبار التحديث الجماعي للمرحلة إلى WON
    bulk_stage_resp = await auth_client.post(
        "/pipeline/bulk/stage",
        data={"deal_ids": f"{id1},{id2}", "stage": "won"},
        headers={"HX-Request": "true"},
    )
    assert bulk_stage_resp.status_code == 200
    assert "dealSaved" in bulk_stage_resp.headers.get("HX-Trigger", "")

    # التأكد من تحديث مرحلتهما
    detail1 = await auth_client.get(f"/pipeline/deals/{id1}")
    assert detail1.status_code == 200
    assert "won" in detail1.text.lower()

    # 4. اختبار الحذف الجماعي الناعم
    bulk_del_resp = await auth_client.post(
        "/pipeline/bulk/delete",
        data={"deal_ids": f"{id1},{id2}"},
        headers={"HX-Request": "true"},
    )
    assert bulk_del_resp.status_code == 200
    assert "dealDeleted" in bulk_del_resp.headers.get("HX-Trigger", "")

    # التأكد من اختفائهما من الجدول النشط
    table_resp = await auth_client.get("/pipeline?view_type=table", headers={"HX-Request": "true"})
    assert table_resp.status_code == 200
    assert "صفقة جماعية 1" not in table_resp.text


@pytest.mark.asyncio
async def test_sortable_kanban_move_and_oob_swaps(
    auth_client: AsyncClient,
    db_session: AsyncSession,
):
    """
    التحقق من كفاءة endpoint نقل بطاقات الكانبان (SortableJS Drag & Drop):
    1. نقل صفقة بنجاح واستلام استجابة Out-Of-Band Swaps لرؤوس الأعمدة وإجمالي المبيعات.
    2. التحقق من ترويسة HX-Trigger لإطلاق إشعار Toast وتحديث الحالة.
    3. التحقق من قاعدة الـ Rich Domain: رفض نقل صفقة بقيمة صفرية إلى 'won' وإرجاع 422 مع Toast خطأ.
    """
    contact_repo = ContactRepository()
    test_contact = await contact_repo.create(
        db_session,
        Contact(
            name="عميل اختبار الكانبان الذكي",
            email="kanban_sortable@example.com",
            stage=ContactStage.LEAD,
        ),
    )

    # 1. إنشاء صفقة عادية بقيمة مالية
    create_resp = await auth_client.post(
        "/pipeline/deals",
        data={
            "title": "صفقة نظام الكانبان المتقدم",
            "value": "45000",
            "stage": "lead",
            "contact_id": str(test_contact.id),
        },
        headers={"HX-Request": "true"},
    )
    assert create_resp.status_code == 201

    deal_repo = DealRepository()
    deals = await deal_repo.list_all(db_session)
    target_deal = next(d for d in deals if d.title == "صفقة نظام الكانبان المتقدم")
    deal_id = target_deal.id

    # 2. نقل الصفقة من lead إلى negotiation عبر PATCH /pipeline/deals/{id}/move
    move_resp = await auth_client.patch(
        f"/pipeline/deals/{deal_id}/move",
        data={
            "from_stage": "lead",
            "to_stage": "negotiation",
            "position": "0",
        },
        headers={"HX-Request": "true"},
    )
    assert move_resp.status_code == 200

    # فحص الـ Out-Of-Band Swaps
    body = move_resp.text
    assert 'id="stage-header-lead"' in body
    assert 'id="stage-header-negotiation"' in body
    assert 'hx-swap-oob="true"' in body
    assert 'id="pipeline-header-badges"' in body
    assert 'id="pipeline-active-badge"' in body

    # فحص ترويسة HX-Trigger
    hx_trigger = move_resp.headers.get("HX-Trigger", "")
    assert "dealSaved" in hx_trigger
    assert "stageChanged" in hx_trigger
    assert "showToast" in hx_trigger
    assert "success" in hx_trigger

    # 3. إنشاء صفقة بقيمة 0 واختبار الـ Rich Domain Invariant عند النقل لـ WON
    zero_deal = await deal_repo.create(
        db_session,
        Deal(
            title="صفقة صفرية تجريبية",
            value=Decimal("0.00"),
            stage=ContactStage.LEAD,
            contact_id=test_contact.id,
        ),
    )

    reject_resp = await auth_client.patch(
        f"/pipeline/deals/{zero_deal.id}/move",
        data={
            "from_stage": "lead",
            "to_stage": "won",
            "position": "0",
        },
        headers={"HX-Request": "true"},
    )
    assert reject_resp.status_code == 422
    reject_trigger = reject_resp.headers.get("HX-Trigger", "")
    assert "showToast" in reject_trigger
    assert "error" in reject_trigger
