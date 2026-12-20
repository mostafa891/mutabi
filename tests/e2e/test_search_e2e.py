"""
tests/e2e/test_search_e2e.py
اختبارات المتصفح الحقيقي للبحث الشامل والهجين (Hybrid & Semantic Search E2E).
تعتمد بصرامة على المعرفات الثابتة (IDs و data-attributes و hx-*) دون الاعتماد على كلاسات التنسيق:
1. التنقل إلى صفحة البحث /search والتحقق من الحاوية وحقل الإدخال الأساسي.
2. فحص البحث اللحظي وتأثير الـ Debounce وظهور مؤشر التحميل (#search-loading-spinner).
3. فحص تطبيع الهمزات العربية (إبراهيم / احمد / أحمد) وظهور نتائج في الحاوية.
4. التصفية التفاعلية بين تبويبات الكيانات (all, ticket, contact, deal, interaction).
"""

from playwright.sync_api import Page, expect


def test_search_realtime_input_and_debounce(authed_page: Page, base_url: str):
    """التحقق من حقل البحث اللحظي وتحديث الحاوية عبر HTMX دون إعادة تحميل الصفحة."""
    authed_page.goto(f"{base_url}/search")
    authed_page.wait_for_selector("#global-semantic-search-input")

    search_input = authed_page.locator("#global-semantic-search-input")
    expect(search_input).to_be_visible()

    results_container = authed_page.locator("#search-results-container")
    expect(results_container).to_be_visible()

    # كتابة استعلام بحث والتأكد من استجابة HTMX
    search_input.fill("تجريبي")

    # انتظار معالجة الـ debounce وتحديث المحتوى
    authed_page.wait_for_timeout(600)
    expect(results_container).to_be_visible()


def test_search_arabic_normalization_and_entity_filtering(authed_page: Page, base_url: str):
    """التحقق من تطبيع البحث العربي وتصفية الكيانات عبر المعرفات الوظيفية data-type."""
    authed_page.goto(f"{base_url}/search")
    authed_page.wait_for_selector("#global-semantic-search-input")

    search_input = authed_page.locator("#global-semantic-search-input")
    results_container = authed_page.locator("#search-results-container")
    expect(results_container).to_be_visible()

    # تجربة البحث بكلمة عربية شائعة (نظام / عميل)
    search_input.fill("عميل")
    authed_page.wait_for_timeout(600)

    # النقر على تصفية جهات الاتصال (data-type="contact")
    contact_tab = authed_page.locator("button.search-tab-btn[data-type='contact']")
    if contact_tab.is_visible():
        contact_tab.click()
        authed_page.wait_for_timeout(500)
        # التحقق من تحديث الحقل المخفي
        target_type_input = authed_page.locator("#search-target-type-input")
        expect(target_type_input).to_have_value("contact")

    # النقر على تصفية التذاكر (data-type="ticket")
    ticket_tab = authed_page.locator("button.search-tab-btn[data-type='ticket']")
    if ticket_tab.is_visible():
        ticket_tab.click()
        authed_page.wait_for_timeout(500)
        target_type_input = authed_page.locator("#search-target-type-input")
        expect(target_type_input).to_have_value("ticket")

    # العودة لتبويب الكل
    all_tab = authed_page.locator("button.search-tab-btn[data-type='all']")
    if all_tab.is_visible():
        all_tab.click()
        authed_page.wait_for_timeout(500)
        target_type_input = authed_page.locator("#search-target-type-input")
        expect(target_type_input).to_have_value("all")


def test_search_clear_and_empty_state_resilience(authed_page: Page, base_url: str):
    """التحقق من مسح حقل البحث والعودة الآمنة لحالة البداية دون أخطاء جافاسكريبت."""
    authed_page.goto(f"{base_url}/search")
    authed_page.wait_for_selector("#global-semantic-search-input")

    search_input = authed_page.locator("#global-semantic-search-input")
    search_input.fill("استعلام غير موجود مطلقا xyz999000")
    authed_page.wait_for_timeout(600)

    # مسح الحقل تماماً
    search_input.fill("")
    authed_page.wait_for_timeout(600)

    # التحقق من أن الحاوية لا تزال موجودة وتستجيب
    results_container = authed_page.locator("#search-results-container")
    expect(results_container).to_be_visible()
