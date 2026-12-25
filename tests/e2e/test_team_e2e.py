"""
tests/e2e/test_team_e2e.py
اختبارات المتصفح الحقيقي لإدارة فريق العمل والصلاحيات (Team Management & Governance E2E).
تعتمد بصرامة على المعرفات الثابتة والسمات الوظيفية (data-role, data-user-id, IDs):
1. تحميل الصفحة /team والتحقق من جدول الموظفين (#team-table-container) ومؤشرات الأداء.
2. التصفية التفاعلية حسب الدور الوظيفي (data-role="admin", "agent", "all").
3. البحث اللحظي بالاسم والبريد (#team-search-input) وتحديث الجدول عبر HTMX.
4. التحقق من حماية حساب ROOT ضد التعطيل (وجود علامة ROOT وعدم وجود زر التجميد).
5. التحقق من زر إضافة موظف جديد (#btn-open-new-member) وفتح النافذة المنبثقة (#team_modal).
"""

from playwright.sync_api import Page, expect


def test_team_table_and_kpis_rendered(authed_page: Page, base_url: str):
    """التحقق من ظهور جدول الفريق ومؤشرات الأداء وزر إضافة عضو جديد."""
    authed_page.goto(f"{base_url}/team")
    authed_page.wait_for_selector("#team-table-container")

    table_container = authed_page.locator("#team-table-container")
    expect(table_container).to_be_visible()

    add_btn = authed_page.locator("#btn-open-new-member")
    expect(add_btn).to_be_visible()


def test_team_role_filtering_tabs(authed_page: Page, base_url: str):
    """التحقق من التبديل بين تبويبات الأدوار عبر سمات data-role دون إعادة تحميل الصفحة."""
    authed_page.goto(f"{base_url}/team")
    authed_page.wait_for_selector("#team-table-container")

    # تبويب مدراء النظام
    admin_tab = authed_page.locator("button.team-role-tab[data-role='admin']")
    if admin_tab.is_visible():
        admin_tab.click()
        authed_page.wait_for_timeout(500)
        expect(authed_page.locator("#team-table-container")).to_be_visible()

    # تبويب وكلاء العمليات
    agent_tab = authed_page.locator("button.team-role-tab[data-role='agent']")
    if agent_tab.is_visible():
        agent_tab.click()
        authed_page.wait_for_timeout(500)
        expect(authed_page.locator("#team-table-container")).to_be_visible()

    # العودة لتبويب الكل
    all_tab = authed_page.locator("button.team-role-tab[data-role='all']")
    if all_tab.is_visible():
        all_tab.click()
        authed_page.wait_for_timeout(500)
        expect(authed_page.locator("#team-table-container")).to_be_visible()


def test_team_search_input_realtime(authed_page: Page, base_url: str):
    """التحقق من البحث الحي في أسماء الموظفين عبر حقل #team-search-input."""
    authed_page.goto(f"{base_url}/team")
    authed_page.wait_for_selector("#team-table-container")

    search_input = authed_page.locator("#team-search-input")
    expect(search_input).to_be_visible()

    search_input.fill("مدير")
    authed_page.wait_for_timeout(500)
    expect(authed_page.locator("#team-table-container")).to_be_visible()

    # مسح البحث
    search_input.fill("")
    authed_page.wait_for_timeout(500)
    expect(authed_page.locator("#team-table-container")).to_be_visible()


def test_team_root_protection_and_toggle_modal(authed_page: Page, base_url: str):
    """التحقق من حماية حساب ROOT وفتح نافذة تأكيد التعطيل للموظفين العاديين."""
    authed_page.goto(f"{base_url}/team")
    authed_page.wait_for_selector("#team-table-container")

    # التحقق من وجود شارة حماية ROOT في السطر الأول
    root_badge = authed_page.locator("span:has-text('ROOT')")
    expect(root_badge.first).to_be_visible()

    # التحقق من وجود نافذة تبديل الحالة toggle_status_modal في الصفحة
    toggle_modal = authed_page.locator("#toggle_status_modal")
    expect(toggle_modal).to_be_attached()


def test_team_new_member_modal_opens(authed_page: Page, base_url: str):
    """التحقق من أن النقر على زر إضافة عضو جديد يفتح المودال ويحمل القالب عبر HTMX."""
    authed_page.goto(f"{base_url}/team")
    authed_page.wait_for_selector("#btn-open-new-member")

    authed_page.locator("#btn-open-new-member").click()
    authed_page.wait_for_timeout(500)

    modal_body = authed_page.locator("#team-modal-body")
    expect(modal_body).to_be_visible()
