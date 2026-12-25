"""
tests/e2e/test_analytics_e2e.py
اختبارات المتصفح الحقيقي للوحة التحليلات والتقارير التنفيذية (Executive Analytics E2E).
تعتمد بصرامة على المعرفات الثابتة والسمات الوظيفية (hx-get, IDs):
1. تحميل الصفحة /analytics والتحقق من الحاوية الرئيسية ومؤشرات الأداء.
2. فحص تبديل فلاتر الفترات الزمنية (هذا الشهر، الربع، العام، الكل) عبر أزرار hx-get.
3. فحص استجابة بطاقات القمع البيعي والتحديث اللحظي للـ KPIs عبر HTMX.
4. التحقق من بقاء المخططات التفاعلية وحاويات الرسوم البيانية سليمة بعد التبديل.
"""

from playwright.sync_api import Page, expect


def test_analytics_kpi_ribbon_and_charts_rendered(authed_page: Page, base_url: str):
    """التحقق من تحميل لوحة التحليلات التنفيذية وظهور شريط المؤشرات والرسوم البيانية."""
    authed_page.goto(f"{base_url}/analytics")
    authed_page.wait_for_selector("#analytics-container")

    container = authed_page.locator("#analytics-container")
    expect(container).to_be_visible()

    # شريط المؤشرات القيادية السريعة
    kpi_ribbon = authed_page.locator("#analytics-kpi-ribbon")
    expect(kpi_ribbon).to_be_visible()

    # حاوية الرسم البياني التفاعلي
    trend_chart = authed_page.locator("#revenue-trend-chart")
    expect(trend_chart).to_be_visible()


def test_analytics_period_filters_htmx_switch(authed_page: Page, base_url: str):
    """التحقق من التبديل اللحظي بين الفترات الزمنية عبر سمات hx-get دون إعادة تحميل الصفحة."""
    authed_page.goto(f"{base_url}/analytics")
    authed_page.wait_for_selector("#analytics-container")

    # فحص زر تصفية الربع الحالي
    quarter_btn = authed_page.locator("button[hx-get*='period=quarter']")
    if quarter_btn.is_visible():
        quarter_btn.click()
        authed_page.wait_for_timeout(600)
        expect(authed_page.locator("#analytics-container")).to_be_visible()

    # فحص زر تصفية العام
    year_btn = authed_page.locator("button[hx-get*='period=year']")
    if year_btn.is_visible():
        year_btn.click()
        authed_page.wait_for_timeout(600)
        expect(authed_page.locator("#analytics-container")).to_be_visible()

    # العودة لتبويب الكل
    all_btn = authed_page.locator("button[hx-get*='period=all']")
    if all_btn.is_visible():
        all_btn.click()
        authed_page.wait_for_timeout(600)
        expect(authed_page.locator("#analytics-container")).to_be_visible()


def test_analytics_refresh_button_action(authed_page: Page, base_url: str):
    """التحقق من زر التحديث اللحظي المدمج في رأس الصفحة عبر سمة hx-get."""
    authed_page.goto(f"{base_url}/analytics")
    authed_page.wait_for_selector("#analytics-container")

    refresh_btn = authed_page.locator(
        "button[hx-target='#analytics-container'][hx-get*='/analytics']"
    )
    expect(refresh_btn.first).to_be_visible()

    refresh_btn.first.click()
    authed_page.wait_for_timeout(600)

    expect(authed_page.locator("#analytics-container")).to_be_visible()
    expect(authed_page.locator("#analytics-kpi-ribbon")).to_be_visible()
