import time

from playwright.sync_api import Page, expect


def test_tickets_sla_end_to_end_flow(authed_page: Page, base_url: str):
    """
    اختبار دورة العمل الكاملة لتذاكر الدعم ومحرك SLA في المتصفح الحقيقي (Playwright):
    1. الدخول إلى صفحة التذاكر /tickets والتحقق من مؤشرات الأداء العلوية.
    2. النقر على 'فتح تذكرة جديدة' وظهور النافذة المنبثقة التفاعلية.
    3. تعبئة بيانات التذكرة مع اختيار الأولوية الطارئة واختيار عميل.
    4. حفظ التذكرة والتأكد من إغلاق المودال وظهور التذكرة فورياً في الجدول مع شارة الـ SLA.
    5. تحديث الحالة عبر الـ mini-select إلى 'قيد العمل' والتحقق من التحديث الفوري.
    6. البحث الحي عن التذكرة والتحقق من الاستجابة.
    7. حذف التذكرة مع تأكيد الحوار والتأكد من اختفائها من الجدول.
    """
    # 1. الدخول إلى صفحة التذاكر
    authed_page.goto(f"{base_url}/tickets")
    authed_page.wait_for_selector("#tickets-table-container")

    # التحقق من ظهور العناصر الأساسية
    expect(authed_page.locator("h1:has-text('تذاكر الدعم الفني')")).to_be_visible()
    expect(authed_page.locator("#ticket-stats-cards")).to_be_visible()
    expect(authed_page.locator("#btn-open-new-ticket")).to_be_visible()

    # 2. النقر على زر فتح تذكرة جديدة
    authed_page.locator("#btn-open-new-ticket").click()
    authed_page.wait_for_selector("#ticket-create-form")

    modal_form = authed_page.locator("#ticket-create-form")
    expect(modal_form).to_be_visible()

    # 3. اختيار العميل وتعبئة البيانات
    contact_select = authed_page.locator("#ticket-contact-select")
    expect(contact_select).to_be_visible()
    # اختيار أول عميل متاح في القائمة (غير الخيار الافتراضي)
    options = contact_select.locator("option:not([disabled])")
    if options.count() > 0:
        first_opt_val = options.first.get_attribute("value")
        contact_select.select_option(value=first_opt_val)

    timestamp = int(time.time())
    unique_subject = f"بلاغ دعم تقني عاجل E2E-{timestamp}"
    authed_page.fill("#ticket-subject-input", unique_subject)

    # اختيار الأولوية الطارئة (خلال 4 ساعات)
    authed_page.locator("input[name='priority'][value='urgent']").check()

    # كتابة الوصف
    authed_page.fill(
        "#ticket-description-input",
        "توقف مفاجئ في بوابة السداد وتكرار رسائل الخطأ للعملاء.",
    )

    # 4. حفظ التذكرة
    authed_page.locator("#btn-submit-ticket").click()

    # الانتظار حتى ظهور السطر الجديد في جدول التذاكر
    ticket_row = authed_page.locator(f"tr:has-text('{unique_subject}')")
    expect(ticket_row).to_be_visible()
    expect(ticket_row).to_contain_text("طارئة جداً")
    expect(ticket_row.locator("svg").first).to_be_visible()

    # 5. التحديث السريع للحالة عبر mini-select إلى 'قيد العمل'
    status_select = ticket_row.locator("select[name='status']")
    expect(status_select).to_be_visible()
    status_select.select_option(value="in_progress")

    # التحقق من أن السطر المحدث يعرض الحالة الجديدة 'قيد العمل'
    expect(status_select).to_have_value("in_progress")

    # 6. اختبار البحث الحي
    search_input = authed_page.locator("#tickets-search-input")
    search_input.fill(unique_subject)
    authed_page.wait_for_timeout(400)  # مراعاة التهدئة debounce 300ms
    expect(ticket_row).to_be_visible()

    # 7. حذف التذكرة وتأكيد الحوار
    delete_btn = ticket_row.locator(
        "button[id^='btn-delete-ticket-'], button[title='حذف'], button[title='Delete']"
    ).first
    expect(delete_btn).to_be_visible()
    delete_btn.click()

    # تأكيد الحذف في المودال
    confirm_modal_btn = authed_page.locator("#confirm-delete-ticket-btn")
    expect(confirm_modal_btn).to_be_visible()
    confirm_modal_btn.click()

    # التحقق من اختفاء التذكرة
    expect(authed_page.locator(f"tr:has-text('{unique_subject}')")).to_have_count(0)

    # 8. تفريغ البحث واختبار التنقل بين الصفحات وتغيير حجم الصفحة (Pagination)
    search_input.fill("")
    authed_page.wait_for_timeout(400)

    limit_select = authed_page.locator("#tickets-limit-select")
    expect(limit_select).to_be_visible()
    limit_select.select_option(value="10")
    authed_page.wait_for_timeout(400)

    # التحقق من ظهور أزرار التنقل بين الصفحات
    next_page_btn = authed_page.locator("#tickets-next-page-btn")
    if next_page_btn.is_visible():
        next_page_btn.click()
        authed_page.wait_for_timeout(400)
        prev_page_btn = authed_page.locator("#tickets-prev-page-btn")
        expect(prev_page_btn).to_be_visible()

    # 9. اختبار زر تصدير التذاكر إلى ملف CSV
    export_btn = authed_page.locator("#btn-export-tickets-csv")
    expect(export_btn).to_be_visible()
    export_btn.click()
    # التحقق من ظهور إشعار التوست لبدء التصدير
    toast = authed_page.locator(".toast .alert").last
    expect(toast).to_be_visible()
    expect(toast).to_contain_text("تصدير")
