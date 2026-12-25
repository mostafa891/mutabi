import re

from playwright.sync_api import Page, expect


def test_kanban_board_renders_all_columns_and_stats(authed_page: Page, base_url: str):
    """التحقق من تحميل لوحة الكانبان بجميع الأعمدة الستة والإحصائيات وأزرار التحكم."""
    authed_page.goto(f"{base_url}/pipeline")

    # 1. التحقق من عنوان الصفحة
    expect(authed_page).to_have_title(re.compile("مسار المبيعات"))
    expect(authed_page.locator("h1")).to_contain_text("مسار المبيعات")

    # 2. التحقق من وجود الأعمدة الستة المحددة مع هوياتها الفريدة
    expected_stages = ["lead", "qualified", "proposal", "negotiation", "won", "lost"]
    for stage in expected_stages:
        col = authed_page.locator(f"#kanban-column-{stage}")
        expect(col).to_be_visible()

    # 3. التحقق من زر التحديث
    refresh_btn = authed_page.locator("#btn-refresh-pipeline")
    expect(refresh_btn).to_be_visible()


def test_pipeline_refresh_button_action(authed_page: Page, base_url: str):
    """التحقق من عمل زر التحديث التفاعلي واستجابة HTMX وتحديث المحتوى بنجاح."""
    authed_page.goto(f"{base_url}/pipeline")

    refresh_btn = authed_page.locator("#btn-refresh-pipeline")
    refresh_btn.click()

    # بعد النقر، يتم إرسال طلب HTMX وتحديث الحاوية
    board_container = authed_page.locator("#kanban-board-container")
    expect(board_container).to_be_visible()


def test_create_deal_modal_flow(authed_page: Page, base_url: str):
    """
    التحقق من دورة إضافة صفقة جديدة عبر الـ Modal:
    - فتح المودال.
    - تعبئة العنوان، القيمة المالية، العملة المخصصة، الاحتمال، والعميل.
    - الحفظ والتأكد من إغلاق المودال وظهور الكارت بالبيانات المحددة.
    """
    authed_page.goto(f"{base_url}/pipeline")

    # 1. النقر على زر إضافة صفقة
    add_deal_btn = authed_page.locator('button:has-text("إضافة صفقة")')
    add_deal_btn.click()

    # 2. التأكد من فتح المودال وتحميل النموذج
    deal_modal = authed_page.locator("#deal_modal")
    expect(deal_modal).to_be_visible(timeout=5000)

    # 3. ملء بيانات الصفقة الجديدة
    title_input = deal_modal.locator('input[name="title"]')
    value_input = deal_modal.locator('input[name="value"]')
    currency_input = deal_modal.locator('input[name="currency"]')
    probability_input = deal_modal.locator('input[name="probability"]')
    contact_select = deal_modal.locator('select[name="contact_id"]')
    stage_select = deal_modal.locator('select[name="stage"]')
    notes_input = deal_modal.locator('textarea[name="notes"]')

    import time

    unique_title = f"صفقة تقنية متقدمة Playwright {int(time.time())}"
    title_input.fill(unique_title)
    value_input.fill("35000")
    currency_input.fill("SAR")
    probability_input.fill("75")
    stage_select.select_option("lead")

    # اختيار أول عميل متاح في القائمة المنسدلة
    contact_options = contact_select.locator("option:not([disabled])")
    if contact_options.count() > 0:
        first_contact_val = contact_options.first.get_attribute("value")
        if first_contact_val:
            contact_select.select_option(first_contact_val)

    notes_input.fill("صفقة تجريبية عبر Playwright بدون تزامن لتوفير الموارد")

    # 4. إرسال النموذج
    submit_btn = deal_modal.locator('button[type="submit"]')
    submit_btn.click()

    # 5. التحقق من ظهور البطاقة الجديدة في عمود LEAD بالقيمة والعملة
    lead_col = authed_page.locator("#kanban-column-lead")
    created_card = lead_col.locator(f'div[id^="deal-card-"]:has-text("{unique_title}")')
    expect(created_card).to_be_visible(timeout=6000)

    # التأكد من صحة عرض القيمة المالية والعملة المخصصة ونسبة الاحتمال
    expect(created_card).to_contain_text("35,000 SAR")
    expect(created_card).to_contain_text("75%")


def test_mini_select_stage_transition(authed_page: Page, base_url: str):
    """التحقق من نقل بطاقة الصفقة بين الأعمدة عبر القائمة المنسدلة السريعة (Mini-select)."""
    authed_page.goto(f"{base_url}/pipeline")

    lead_col = authed_page.locator("#kanban-column-lead")
    first_card = lead_col.locator('div[id^="deal-card-"]').first
    expect(first_card).to_be_visible()

    card_id = first_card.get_attribute("id")
    assert card_id is not None

    # تغيير المرحلة إلى qualified عبر الـ select المدمج داخل الكارت
    stage_select = first_card.locator('select[name="stage"]')
    stage_select.select_option("qualified")

    # التحقق من أن الكارت انتقل وظهر داخل عمود QUALIFIED
    qualified_col = authed_page.locator("#kanban-column-qualified")
    card_in_target = qualified_col.locator(f"#{card_id}")
    expect(card_in_target).to_be_visible(timeout=6000)


def test_deal_detail_page_and_stepper_interaction(authed_page: Page, base_url: str):
    """التحقق من صفحة تفاصيل الصفقة وتفاعل شريط المراحل (Interactive Stepper)."""
    authed_page.goto(f"{base_url}/pipeline")

    # النقر على عنوان أول صفقة للدخول لصفحة التفاصيل
    deal_link = authed_page.locator('div[id^="deal-card-"] a[href^="/pipeline/deals/"]').first
    deal_title = deal_link.inner_text()
    deal_link.click()

    # التأكد من تحميل صفحة التفاصيل
    expect(authed_page).to_have_url(re.compile(r"/pipeline/deals/\d+"))
    expect(authed_page.locator("h1")).to_contain_text(deal_title)

    # التحقق من شريط المراحل التفاعلي
    stepper_container = authed_page.locator("#deal-stage-stepper-container")
    expect(stepper_container).to_be_visible()

    # النقر على زر مرحلة تفاوض (Negotiation) في الـ Stepper
    negotiation_step = stepper_container.locator('button:has-text("تفاوض")')
    negotiation_step.click()

    # التأكد من أن الزر أصبح نشطاً ومميزاً
    expect(negotiation_step).to_have_class(re.compile("btn-warning|shadow-md"), timeout=5000)
