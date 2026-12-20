import pytest
from bs4 import BeautifulSoup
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


async def test_main_page_dom_contract(auth_client: AsyncClient):
    """
    التحقق من عقد واجهة المستخدم (DOM Contract):
    التأكد من أن جميع الحاويات والأهداف (Targets) التي تطلبها أزرار HTMX موجودة في الصفحة الرئيسية بالـ ID الدقيق.
    """
    resp = await auth_client.get("/contacts")
    assert resp.status_code == 200
    soup = BeautifulSoup(resp.text, "html.parser")

    # 1. الحاوية الرئيسية لجدول العملاء (Target الأساسي)
    table_container = soup.find(id="contacts-table-container")
    assert table_container is not None, "عنصر #contacts-table-container مفقود في الصفحة الرئيسية!"

    # 1.1 شريط بطاقات المراحل التفاعلي (Stats Ribbon Container)
    stats_container = soup.find(id="stats-ribbon-container")
    assert stats_container is not None, "عنصر #stats-ribbon-container مفقود في الصفحة الرئيسية!"
    assert stats_container.get("hx-get") == "/contacts/stats-ribbon"
    assert "contactSaved from:body" in stats_container.get("hx-trigger", "")

    # 2. حقل البحث الحي وتوافقه مع الحاوية
    search_input = soup.find(id="contact-search-input")
    assert search_input is not None
    assert search_input.get("hx-target") == "#contacts-table-container"

    # 3. فلتر المرحلة وتوافقه مع الحاوية
    stage_select = soup.find(id="stage-filter-select")
    assert stage_select is not None
    assert stage_select.get("hx-target") == "#contacts-table-container"

    # 4. تبويبات العملاء النشطين وسلة المحذوفات
    active_tab = soup.find(id="tab-active-contacts")
    assert active_tab is not None
    assert active_tab.get("hx-target") == "#contacts-table-container"

    trash_tab = soup.find(id="tab-trash-contacts")
    assert trash_tab is not None
    assert trash_tab.get("hx-target") == "#contacts-table-container"

    # 5. الحاويات المنبثقة (Modals)
    contact_modal = soup.find(id="contact_modal")
    assert contact_modal is not None
    assert soup.find(id="contact-modal-body") is not None, (
        "حاوية #contact-modal-body مفقودة داخل contact_modal!"
    )

    delete_modal = soup.find(id="delete_modal")
    assert delete_modal is not None
    assert soup.find(id="delete-contact-name") is not None
    assert soup.find(id="confirm-delete-btn") is not None


async def test_get_new_contact_modal_form_contract(auth_client: AsyncClient):
    """التحقق من أن فورم الإضافة المسترجع عبر HTMX يحتوي على الحقول والأهداف الصحيحة."""
    resp = await auth_client.get("/contacts/new", headers={"HX-Request": "true"})
    assert resp.status_code == 200
    soup = BeautifulSoup(resp.text, "html.parser")

    form = soup.find("form", id="contact-form")
    assert form is not None, "الفورم #contact-form غير موجود في قالب المودال!"
    assert form.get("hx-post") == "/contacts"

    # التأكد من وجود الحقول الأساسية
    assert soup.find("input", {"name": "name"}) is not None
    assert soup.find("input", {"name": "phone"}) is not None
    assert soup.find("input", {"name": "email"}) is not None
    assert soup.find("select", {"name": "stage"}) is not None
    assert soup.find("select", {"name": "source"}) is not None
    assert soup.find("textarea", {"name": "notes"}) is not None


async def test_create_contact_duplicate_shows_error_in_modal_contract(auth_client: AsyncClient):
    """
    التحقق من حل الخطأ الصامت:
    عند إرسال بيانات مكررة (400)، يجب على السيرفر:
    1. إعادة توجيه الاستبدال إلى المودال عبر ترويسة HX-Retarget: #contact-modal-body.
    2. عرض رسالة الخطأ بشكل واضح داخل #contact-form-alert.
    3. الاحتفاظ بالبيانات التي كتبها المستخدم دون مسحها.
    """
    # 1. إنشاء العميل الأول
    await auth_client.post(
        "/contacts",
        data={"name": "العميل الأصلي", "email": "unique_first@test.com", "phone": "+966500000001"},
        headers={"HX-Request": "true"},
    )

    # 2. محاولة إنشاء عميل مكرر بنفس البريد
    payload = {
        "name": "العميل المكرر الجديد",
        "email": "unique_first@test.com",
        "phone": "+966500000002",
        "notes": "ملاحظات هامة يجب ألا تُمسح",
    }
    resp = await auth_client.post("/contacts", data=payload, headers={"HX-Request": "true"})

    # تحقق من كود الاستجابة والترويسات المسؤولة عن توجيه الخطأ للـ Modal
    assert resp.status_code == 400
    assert resp.headers.get("HX-Retarget") == "#contact-modal-body", (
        "يجب أن ترجع استجابة الخطأ ترويسة HX-Retarget='#contact-modal-body' ليتم عرض الخطأ داخل الـ Modal بدلاً من استبدال الجدول!"
    )
    assert resp.headers.get("HX-Reswap") == "innerHTML"

    # فحص الـ DOM المُرجع داخل الـ Modal
    soup = BeautifulSoup(resp.text, "html.parser")

    # أ) التحقق من ظهور تنبيه الخطأ
    alert = soup.find(id="contact-form-alert")
    assert alert is not None
    assert "يوجد عميل مسجل بالفعل بنفس البريد الإلكتروني" in alert.text

    # ب) التحقق من عدم مسح بيانات المستخدم
    name_input = soup.find("input", {"name": "name"})
    assert name_input.get("value") == "العميل المكرر الجديد"

    phone_input = soup.find("input", {"name": "phone"})
    assert phone_input.get("value") == "+966500000002"

    notes_textarea = soup.find("textarea", {"name": "notes"})
    assert "ملاحظات هامة يجب ألا تُمسح" in notes_textarea.text


async def test_create_contact_duplicate_phone_shows_error_in_modal(auth_client: AsyncClient):
    """التحقق من إظهار تنبيه تكرار رقم الهاتف داخل الـ Modal والاحتفاظ بالبيانات."""
    # عميل أولي
    await auth_client.post(
        "/contacts",
        data={"name": "العميل الأول هاتف", "phone": "+966599999999"},
        headers={"HX-Request": "true"},
    )

    # محاولة إضافة عميل آخر بنفس الهاتف
    payload = {"name": "عميل آخر", "phone": "+966599999999"}
    resp = await auth_client.post("/contacts", data=payload, headers={"HX-Request": "true"})

    assert resp.status_code == 400
    assert resp.headers.get("HX-Retarget") == "#contact-modal-body"

    soup = BeautifulSoup(resp.text, "html.parser")
    alert = soup.find(id="contact-form-alert")
    assert "يوجد عميل مسجل بالفعل بنفس رقم الهاتف" in alert.text
    assert soup.find("input", {"name": "name"}).get("value") == "عميل آخر"


async def test_create_contact_success_triggers_contact_saved(auth_client: AsyncClient):
    """التحقق من أن الإضافة الناجحة ترجع كود 201 وترويسة contactSaved وتُرجع جدول العملاء."""
    payload = {
        "name": "شركة النجاح المعتمدة الفريدة",
        "email": "success_contract_unique@test.com",
        "phone": "+966588887766",
        "stage": "qualified",
    }
    resp = await auth_client.post("/contacts", data=payload, headers={"HX-Request": "true"})

    assert resp.status_code == 201
    assert "contactSaved" in resp.headers.get("HX-Trigger", "")

    soup = BeautifulSoup(resp.text, "html.parser")
    assert soup.find(id="contacts-table-body") is not None
    assert "شركة النجاح المعتمدة" in resp.text
    assert "مؤهل" in resp.text


async def test_trash_and_restore_ui_contract(
    auth_client: AsyncClient,
    test_user: User,
    db_session: AsyncSession,
):
    """التحقق من دورة حياة الحذف الناعم والاسترجاع عبر ترويسات HTMX وعقد الـ DOM بصلاحيات الإدارة."""
    test_user.role = UserRole.ROOT
    await db_session.flush()
    # 1. إنشاء عميل
    create_resp = await auth_client.post(
        "/contacts",
        data={"name": "عميل للحذف", "email": "to_delete@test.com"},
        headers={"HX-Request": "true"},
    )
    assert create_resp.status_code == 201

    # استخراج ID العميل من الاستجابة
    soup = BeautifulSoup(create_resp.text, "html.parser")
    first_row = soup.find("tr", id=lambda x: x and x.startswith("contact-row-"))
    assert first_row is not None
    contact_id = first_row["id"].replace("contact-row-", "")

    # 2. حذف العميل
    del_resp = await auth_client.delete(f"/contacts/{contact_id}")
    assert del_resp.status_code == 200
    assert "contactDeleted" in del_resp.headers.get("HX-Trigger", "")

    # 3. تصفح سلة المحذوفات
    trash_resp = await auth_client.get(
        "/contacts",
        params={"view_deleted": "true"},
        headers={"HX-Request": "true"},
    )
    assert trash_resp.status_code == 200
    trash_soup = BeautifulSoup(trash_resp.text, "html.parser")

    # التأكد من وجود تنبيه سلة المحذوفات
    assert "أنت تتصفح سلة المحذوفات" in trash_resp.text

    # التأكد من وجود زر الاسترجاع وزر الحذف النهائي
    restore_btn = trash_soup.find("button", {"title": lambda t: t and "استرجاع" in t})
    assert restore_btn is not None
    assert f"/contacts/{contact_id}/restore" in restore_btn.get("hx-post", "")

    permanent_btn = trash_soup.find("button", {"title": lambda t: t and "حذف نهائي" in t})
    assert permanent_btn is not None

    # 4. استرجاع العميل من سلة المحذوفات
    restore_resp = await auth_client.post(
        f"/contacts/{contact_id}/restore?from_trash=true",
        headers={"HX-Request": "true"},
    )
    assert restore_resp.status_code == 200
    assert "contactRestored" in restore_resp.headers.get("HX-Trigger", "")


async def test_edit_contact_modal_prefills_existing_data(auth_client: AsyncClient):
    """التحقق من أن نافذة تعديل العميل تفتح محمّلة ببياناته الحالية بدقة في الحقول."""
    # 1. إنشاء عميل أولي
    create_resp = await auth_client.post(
        "/contacts",
        data={
            "name": "شركة الابتكار الرقمي",
            "email": "digital@innovation.sa",
            "phone": "+966509876543",
            "stage": "proposal",
            "source": "website",
            "notes": "تفاصيل المشروع السحابي المبدئية",
        },
        headers={"HX-Request": "true"},
    )
    assert create_resp.status_code == 201
    soup = BeautifulSoup(create_resp.text, "html.parser")
    row = soup.find("tr", id=lambda x: x and x.startswith("contact-row-"))
    contact_id = row["id"].replace("contact-row-", "")

    # 2. جلب فورم التعديل عبر HTMX
    edit_resp = await auth_client.get(
        f"/contacts/{contact_id}/edit", headers={"HX-Request": "true"}
    )
    assert edit_resp.status_code == 200

    edit_soup = BeautifulSoup(edit_resp.text, "html.parser")
    form = edit_soup.find("form", id="contact-form")
    assert form is not None
    assert form.get("hx-patch") == f"/contacts/{contact_id}"

    # فحص تعبئة الحقول
    assert edit_soup.find("input", {"name": "name"}).get("value") == "شركة الابتكار الرقمي"
    assert edit_soup.find("input", {"name": "email"}).get("value") == "digital@innovation.sa"
    assert edit_soup.find("input", {"name": "phone"}).get("value") == "+966509876543"
    assert "تفاصيل المشروع السحابي المبدئية" in edit_soup.find("textarea", {"name": "notes"}).text

    # فحص خيار المرحلة المحددة
    selected_stage = edit_soup.find("select", {"name": "stage"}).find("option", selected=True)
    assert selected_stage is not None
    assert selected_stage.get("value") == "proposal"


async def test_edit_contact_submit_updates_row_and_triggers_saved(auth_client: AsyncClient):
    """التحقق من أن تعديل العميل يستبدل سطر الجدول فقط بنجاح ويرسل ترويسة contactSaved."""
    create_resp = await auth_client.post(
        "/contacts",
        data={"name": "العميل قبل التعديل", "email": "before_edit@test.com", "stage": "lead"},
        headers={"HX-Request": "true"},
    )
    soup = BeautifulSoup(create_resp.text, "html.parser")
    contact_id = soup.find("tr", id=lambda x: x and x.startswith("contact-row-"))["id"].replace(
        "contact-row-", ""
    )

    # إرسال طلب PATCH
    patch_resp = await auth_client.patch(
        f"/contacts/{contact_id}",
        data={"name": "العميل بعد التعديل الشامل", "stage": "won"},
        headers={"HX-Request": "true"},
    )
    assert patch_resp.status_code == 200
    assert "contactSaved" in patch_resp.headers.get("HX-Trigger", "")

    patch_soup = BeautifulSoup(patch_resp.text, "html.parser")
    assert "العميل بعد التعديل الشامل" in patch_soup.text
    assert "صفقة ناجحة" in patch_soup.text


async def test_edit_contact_duplicate_email_shows_error_in_modal(auth_client: AsyncClient):
    """التحقق من أن محاولة تعديل إيميل عميل لبريد عميل آخر ترتد كخطأ 400 داخل المودال."""
    # عميل أ
    await auth_client.post(
        "/contacts",
        data={"name": "عميل أول مستقر", "email": "first_existing@test.com"},
        headers={"HX-Request": "true"},
    )
    # عميل ب
    create_b = await auth_client.post(
        "/contacts",
        data={"name": "عميل ثان للتعديل", "email": "second_to_edit@test.com"},
        headers={"HX-Request": "true"},
    )
    soup_b = BeautifulSoup(create_b.text, "html.parser")
    contact_b_id = soup_b.find("tr", id=lambda x: x and x.startswith("contact-row-"))["id"].replace(
        "contact-row-", ""
    )

    # محاولة تعديل إيميل العميل ب ليصبح مثل إيميل العميل أ
    patch_resp = await auth_client.patch(
        f"/contacts/{contact_b_id}",
        data={"email": "first_existing@test.com"},
        headers={"HX-Request": "true"},
    )
    assert patch_resp.status_code == 400
    assert patch_resp.headers.get("HX-Retarget") == "#contact-modal-body"
    assert "يوجد عميل مسجل بالفعل بنفس البريد الإلكتروني" in patch_resp.text


async def test_validation_error_missing_both_phone_and_email(auth_client: AsyncClient):
    """التحقق من رفض إضافة عميل بدون هاتف وبدون إيميل وإظهار التنبيه في المودال."""
    resp = await auth_client.post(
        "/contacts",
        data={"name": "عميل بدون وسيلة تواصل"},
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 400
    assert resp.headers.get("HX-Retarget") == "#contact-modal-body"
    assert "يجب توفير رقم هاتف أو بريد إلكتروني واحد على الأقل للعميل" in resp.text


async def test_validation_error_empty_name(auth_client: AsyncClient):
    """التحقق من رفض الاسم الفارغ أو المسافات فقط وإرجاع التنبيه في المودال."""
    resp = await auth_client.post(
        "/contacts",
        data={"name": "   ", "email": "valid_email@test.com"},
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 400
    assert resp.headers.get("HX-Retarget") == "#contact-modal-body"
    assert "اسم العميل لا يمكن أن يكون فارغاً" in resp.text


async def test_validation_error_short_phone_format(auth_client: AsyncClient):
    """التحقق من رفض رقم الهاتف القصير جداً (أقل من 7 أرقام)."""
    resp = await auth_client.post(
        "/contacts",
        data={"name": "عميل هاتف خاطئ", "phone": "12345"},
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 400
    assert resp.headers.get("HX-Retarget") == "#contact-modal-body"
    assert "رقم الهاتف يجب أن يحتوي على 7 أرقام على الأقل" in resp.text


async def test_live_search_and_empty_state_contract(auth_client: AsyncClient):
    """التحقق من استجابة البحث الحي بحالة عدم وجود نتائج (Empty State) مع زر إعادة الضبط."""
    resp = await auth_client.get(
        "/contacts",
        params={"query": "اسم_مستحيل_وجوده_نهائيا_xyz_999"},
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 200
    soup = BeautifulSoup(resp.text, "html.parser")

    # التأكد من ظهور حالة عدم وجود نتائج
    assert "لا توجد جهات اتصال تطابق بحثك" in resp.text
    reset_btn = soup.find("button", string=lambda s: s and "إعادة ضبط الفلاتر" in s)
    assert reset_btn is not None
    assert reset_btn.get("hx-target") == "#contacts-table-container"


async def test_trash_empty_state_contract(auth_client: AsyncClient):
    """التحقق من أن فتح سلة المحذوفات الفارغة يعرض كارت Empty State المخصص لسلة المحذوفات."""
    resp = await auth_client.get(
        "/contacts",
        params={"view_deleted": "true", "query": "بحث_فارغ_مستحيل"},
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 200
    assert "سلة المحذوفات فارغة" in resp.text
    assert "العودة إلى العملاء النشطين" in resp.text


async def test_get_contact_detail_page_contract(auth_client: AsyncClient):
    """التحقق من أن صفحة تفاصيل العميل المستقلة GET /contacts/{id} تعرض بيانات العميل بوضوح."""
    # إنشاء عميل
    create_resp = await auth_client.post(
        "/contacts",
        data={
            "name": "مؤسسة النجم الساطع",
            "email": "bright_star@test.com",
            "phone": "+966544433221",
            "stage": "won",
            "notes": "عميل VIP معتمد",
        },
        headers={"HX-Request": "true"},
    )
    assert create_resp.status_code == 201
    soup = BeautifulSoup(create_resp.text, "html.parser")
    contact_id = soup.find("tr", id=lambda x: x and x.startswith("contact-row-"))["id"].replace(
        "contact-row-", ""
    )

    # جلب صفحة التفاصيل
    detail_resp = await auth_client.get(f"/contacts/{contact_id}")
    assert detail_resp.status_code == 200
    assert "text/html" in detail_resp.headers.get("content-type", "")

    detail_soup = BeautifulSoup(detail_resp.text, "html.parser")
    assert "مؤسسة النجم الساطع" in detail_soup.text
    assert "bright_star@test.com" in detail_soup.text
    assert "+966544433221" in detail_soup.text
    assert "صفقة ناجحة" in detail_soup.text
    assert "عميل VIP معتمد" in detail_soup.text


async def test_permanent_delete_contact_purges_from_db(
    auth_client: AsyncClient,
    test_user: User,
    db_session: AsyncSession,
):
    """التحقق من أن الحذف النهائي يمسح العميل تماماً من قاعدة البيانات بصلاحية الجذر."""
    test_user.role = UserRole.ROOT
    await db_session.flush()
    # 1. إنشاء عميل
    create_resp = await auth_client.post(
        "/contacts",
        data={"name": "عميل للحذف النهائي", "email": "purge_me@test.com"},
        headers={"HX-Request": "true"},
    )
    assert create_resp.status_code == 201
    soup = BeautifulSoup(create_resp.text, "html.parser")
    contact_id = soup.find("tr", id=lambda x: x and x.startswith("contact-row-"))["id"].replace(
        "contact-row-", ""
    )

    # 2. نقله لسلة المحذوفات أولاً (حذف ناعم)
    soft_del = await auth_client.delete(f"/contacts/{contact_id}")
    assert soft_del.status_code == 200

    # 3. حذفه نهائياً بلا رجعة
    purge_resp = await auth_client.delete(f"/contacts/{contact_id}/permanent")
    assert purge_resp.status_code == 200
    assert "contactPurged" in purge_resp.headers.get("HX-Trigger", "")

    # 4. التأكد من أن جلب تفاصيله يرجع 404 لأنه مُسح تماماً
    check_resp = await auth_client.get(f"/contacts/{contact_id}")
    assert check_resp.status_code == 404


async def test_restore_conflict_prevented_when_active_duplicate_exists(auth_client: AsyncClient):
    """
    التحقق من سد ثغرة تكرار العملاء عند الاسترجاع:
    إذا تم حذف عميل ناعماً، ثم إنشاء عميل جديد بنفس البريد،
    ثم محاولة استرجاع العميل القديم، يجب على النظام منع الاسترجاع
    وإرسال إشعار تعارض للمستخدم مع إبقاء العميل القديم في السلة وعدم تعديل الصفوف.
    """
    # 1. إنشاء العميل الأول (أ)
    resp_a = await auth_client.post(
        "/contacts",
        data={
            "name": "العميل أ الأصلي",
            "email": "conflict_test@domain.com",
            "phone": "+966500000088",
        },
        headers={"HX-Request": "true"},
    )
    assert resp_a.status_code == 201
    soup_a = BeautifulSoup(resp_a.text, "html.parser")
    id_a = soup_a.find("tr", id=lambda x: x and x.startswith("contact-row-"))["id"].replace(
        "contact-row-", ""
    )

    # 2. حذف العميل الأول ناعماً إلى سلة المحذوفات
    del_a = await auth_client.delete(f"/contacts/{id_a}")
    assert del_a.status_code == 200

    # 3. إنشاء عميل جديد آخر (ب) بنفس البريد الإلكتروني
    resp_b = await auth_client.post(
        "/contacts",
        data={
            "name": "العميل ب البديل",
            "email": "conflict_test@domain.com",
            "phone": "+966500000099",
        },
        headers={"HX-Request": "true"},
    )
    assert resp_b.status_code == 201

    # 4. محاولة استرجاع العميل الأول (أ) من سلة المحذوفات
    restore_conflict = await auth_client.post(
        f"/contacts/{id_a}/restore?from_trash=true",
        headers={"HX-Request": "true"},
    )

    # التحقق من رفض الاسترجاع وعدم تكرار السجلات
    assert restore_conflict.status_code == 400
    import json

    trigger_data = json.loads(restore_conflict.headers.get("HX-Trigger", "{}"))
    assert "showToast" in trigger_data
    assert "مسجل حالياً مع العميل النشط 'العميل ب البديل'" in trigger_data["showToast"]["message"]

    # 5. التأكد من أن العميل أ ما زال في سلة المحذوفات
    detail_a = await auth_client.get(f"/contacts/{id_a}")
    assert detail_a.status_code == 200
    assert "في سلة المحذوفات" in detail_a.text


async def test_stats_ribbon_dynamic_update_contract(auth_client: AsyncClient):
    """
    التحقق من عقد شريط الإحصائيات والأرقام التفاعلية (Stats Ribbon & Badges Contract):
    1. التأكد من إرجاع الأرقام الدقيقة عبر GET /contacts/stats-ribbon.
    2. التأكد من إرجاع شارات التبويبات بنمط Out-Of-Band (hx-swap-oob="true").
    3. التأكد من تحديث أرقام المراحل والشارات عند إضافة وحذف واسترجاع العملاء.
    """
    # 1. فحص الإحصائيات قبل أي عملية
    resp_init = await auth_client.get("/contacts/stats-ribbon", headers={"HX-Request": "true"})
    assert resp_init.status_code == 200
    soup_init = BeautifulSoup(resp_init.text, "html.parser")
    init_active = int(soup_init.find(id="active-badge").text)
    init_lead = int(soup_init.find(id="stat-lead-count").text)
    init_won = int(soup_init.find(id="stat-won-count").text)
    init_trash = int(soup_init.find(id="trash-badge").text)
    assert init_won >= 0

    # التحقق من أن الشارات تحمل hx-swap-oob="true"
    assert soup_init.find(id="active-badge").get("hx-swap-oob") == "true"
    assert soup_init.find(id="trash-badge").get("hx-swap-oob") == "true"

    # 2. إضافة عميل جديد في مرحلة LEAD
    add_resp = await auth_client.post(
        "/contacts",
        data={"name": "عميل إحصائية محتمل", "email": "stat_lead@crm.com", "stage": "lead"},
        headers={"HX-Request": "true"},
    )
    assert add_resp.status_code == 201
    assert "contactSaved" in add_resp.headers.get("HX-Trigger", "")

    # جلب شريط الإحصائيات بعد الإضافة والتحقق من زيادة LEAD والنشطين
    resp_after_add = await auth_client.get("/contacts/stats-ribbon", headers={"HX-Request": "true"})
    soup_after_add = BeautifulSoup(resp_after_add.text, "html.parser")
    assert int(soup_after_add.find(id="active-badge").text) == init_active + 1
    assert int(soup_after_add.find(id="stat-lead-count").text) == init_lead + 1

    # استخراج معرف العميل المضاف
    soup_add_table = BeautifulSoup(add_resp.text, "html.parser")
    contact_row = soup_add_table.find("tr", id=lambda x: x and x.startswith("contact-row-"))
    new_contact_id = contact_row["id"].replace("contact-row-", "")

    # 3. حذف العميل ناعماً إلى سلة المحذوفات
    del_resp = await auth_client.delete(f"/contacts/{new_contact_id}")
    assert del_resp.status_code == 200
    assert "contactDeleted" in del_resp.headers.get("HX-Trigger", "")

    # جلب شريط الإحصائيات بعد الحذف والتحقق من نقص LEAD ونقص النشطين وزيادة المحذوفات
    resp_after_del = await auth_client.get("/contacts/stats-ribbon", headers={"HX-Request": "true"})
    soup_after_del = BeautifulSoup(resp_after_del.text, "html.parser")
    assert int(soup_after_del.find(id="active-badge").text) == init_active
    assert int(soup_after_del.find(id="stat-lead-count").text) == init_lead
    assert int(soup_after_del.find(id="trash-badge").text) == init_trash + 1

    # 4. استرجاع العميل من سلة المحذوفات
    restore_resp = await auth_client.post(f"/contacts/{new_contact_id}/restore?from_trash=true")
    assert restore_resp.status_code == 200
    assert "contactRestored" in restore_resp.headers.get("HX-Trigger", "")

    # جلب شريط الإحصائيات بعد الاسترجاع والتحقق من عودة الأرقام
    resp_after_restore = await auth_client.get(
        "/contacts/stats-ribbon", headers={"HX-Request": "true"}
    )
    soup_after_restore = BeautifulSoup(resp_after_restore.text, "html.parser")
    assert int(soup_after_restore.find(id="active-badge").text) == init_active + 1
    assert int(soup_after_restore.find(id="stat-lead-count").text) == init_lead + 1
    assert int(soup_after_restore.find(id="trash-badge").text) == init_trash

    # 5. التحقق من وجود بطاقات جميع المراحل الست (مؤهل وصفقة خاسرة)
    assert soup_after_restore.find(id="stat-qualified-count") is not None, (
        "بطاقة مرحلة مؤهل مفقودة في شريط الإحصائيات!"
    )
    assert soup_after_restore.find(id="stat-lost-count") is not None, (
        "بطاقة مرحلة صفقة خاسرة مفقودة في شريط الإحصائيات!"
    )


async def test_edit_contact_qualified_and_lost_and_from_detail_contract(auth_client: AsyncClient):
    """
    التحقق من إنشاء وتعديل العميل إلى مراحل مؤهل (Qualified) وصفقة خاسرة (Lost)
    والتأكد من عمل التعديل من صفحة التفاصيل (from_detail=true) دون حدوث أخطاء 500.
    """
    # 1. إنشاء عميل بمرحلة QUALIFIED
    create_resp = await auth_client.post(
        "/contacts",
        data={"name": "عميل مرحلة مؤهل", "email": "qualified_user@test.com", "stage": "qualified"},
        headers={"HX-Request": "true"},
    )
    assert create_resp.status_code == 201

    soup_create = BeautifulSoup(create_resp.text, "html.parser")
    row = soup_create.find("tr", id=lambda x: x and x.startswith("contact-row-"))
    contact_id = row["id"].replace("contact-row-", "")

    # التأكد من ظهور شارة مؤهل في سطر الجدول
    assert "مؤهل" in row.text

    # 2. تعديل مرحلة العميل إلى صفقة خاسرة (LOST) مع الحفاظ على نفس الإيميل
    patch_resp = await auth_client.patch(
        f"/contacts/{contact_id}",
        data={"name": "عميل مرحلة مؤهل", "email": "qualified_user@test.com", "stage": "lost"},
        headers={"HX-Request": "true"},
    )
    assert patch_resp.status_code == 200
    assert "صفقة خاسرة" in patch_resp.text
    assert "contactSaved" in patch_resp.headers.get("HX-Trigger", "")

    # 3. التحقق من طلب فورم التعديل من صفحة التفاصيل (?from_detail=true)
    edit_form_resp = await auth_client.get(
        f"/contacts/{contact_id}/edit?from_detail=true",
        headers={"HX-Request": "true"},
    )
    assert edit_form_resp.status_code == 200
    soup_form = BeautifulSoup(edit_form_resp.text, "html.parser")
    form = soup_form.find("form", id="contact-form")
    assert "from_detail=true" in form.get("hx-patch", "")
    assert form.get("hx-target") == "#contact-modal-body"

    # 4. حفظ التعديل من صفحة التفاصيل
    detail_patch_resp = await auth_client.patch(
        f"/contacts/{contact_id}?from_detail=true",
        data={"name": "عميل مرحلة مؤهل معدل", "email": "qualified_user@test.com", "stage": "won"},
        headers={"HX-Request": "true"},
    )
    assert detail_patch_resp.status_code == 200
    assert "contactSaved" in detail_patch_resp.headers.get("HX-Trigger", "")
