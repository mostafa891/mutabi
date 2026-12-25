from playwright.sync_api import Page, expect


def test_interaction_timeline_end_to_end_flow(authed_page: Page, base_url: str):
    """
    التحقق من دورة العمل الكاملة للخط الزمني في المتصفح الحقيقي (Playwright):
    1. الانتقال من قائمة العملاء /contacts إلى صفحة تفاصيل أول عميل.
    2. التأكد من ظهور حاوية الخط الزمني وسجل الأنشطة (Activity Timeline).
    3. تسجيل مكالمة جديدة وإرسالها عبر HTMX.
    4. ظهور بطاقة النشاط الجديدة فورياً في قمة التايم لاين بأيقونة SVG.
    5. حذف النشاط عبر الزر المخصص وتأكيد الحوار واختفاء العنصر فورياً.
    """
    # 1. الدخول إلى صفحة جهات الاتصال ثم النقر على أول عميل
    authed_page.goto(f"{base_url}/contacts")
    first_contact_link = authed_page.locator('tbody tr td a[href^="/contacts/"]').first
    expect(first_contact_link).to_be_visible()
    first_contact_link.click()

    # الانتظار حتى تحميل صفحة تفاصيل العميل
    authed_page.wait_for_selector("#interaction-timeline-container")

    # 2. التأكد من ظهور حاوية التايم لاين ونموذج الإدخال
    timeline_container = authed_page.locator("#interaction-timeline-container")
    expect(timeline_container).to_be_visible()

    log_form = authed_page.locator("#interaction-log-form")
    expect(log_form).to_be_visible()

    # 3. تعبئة نموذج تسجيل التفاعل (اختيار مكالمة)
    authed_page.locator("label:has(#channel-phone)").click()
    import time

    unique_summary = f"مكالمة هاتفية تمهيدية E2E تجريبية {int(time.time() * 1000)}"
    authed_page.fill("#interaction-summary", unique_summary)
    authed_page.fill("#interaction-raw-text", "تمت مناقشة بنود العرض التوضيحي مع العميل بنجاح.")

    # 4. الضغط على زر التسجيل
    authed_page.locator("#submit-interaction-btn").click()

    # 5. التأكد من ظهور الحدث الجديد فورياً في التايم لاين
    new_item = authed_page.locator(f".timeline-item:has-text('{unique_summary}')")
    expect(new_item).to_be_visible()
    expect(new_item).to_contain_text("تمت مناقشة بنود العرض التوضيحي مع العميل بنجاح.")
    expect(new_item).to_contain_text("مكالمة هاتفية")

    # التأكد من استخدام أيقونة SVG في عنصر التايم لاين وخلوه من الإيموجي
    expect(new_item.locator("svg").first).to_be_visible()

    # 6. اختبار حذف النشاط مع قبول حوار التأكيد
    authed_page.on("dialog", lambda dialog: dialog.accept())
    delete_btn = new_item.locator("button[hx-delete]")
    expect(delete_btn).to_be_visible()
    delete_btn.click()

    # التأكد من اختفاء عنصر النشاط من الواجهة
    expect(new_item).to_have_count(0)
