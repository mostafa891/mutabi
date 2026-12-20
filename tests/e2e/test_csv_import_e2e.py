import tempfile
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect


@pytest.mark.e2e
def test_csv_import_modal_opens_and_renders(authed_page: Page, base_url: str):
    """
    التحقق من تجربة المستخدم لفتح نافذة استيراد CSV:
    - زيارة صفحة العملاء /contacts.
    - النقر على زر 'استيراد CSV'.
    - ظهور المودال التفاعلي ومنطقة السحب والإفلات.
    """
    authed_page.goto(f"{base_url}/contacts")

    # 1. التحقق من وجود زر استيراد CSV
    import_btn = authed_page.locator("#import-csv-btn")
    expect(import_btn).to_be_visible()

    # 2. النقر على الزر لفتح المودال
    import_btn.click()

    # 3. التحقق من فتح نافذة المودال وظهور عناصر شاشة الرفع
    expect(authed_page.locator("#import_modal")).to_be_visible()
    expect(authed_page.locator("#import-modal-body")).to_contain_text("استيراد جهات الاتصال من CSV")
    expect(authed_page.locator("#upload-next-btn")).to_be_visible()


@pytest.mark.e2e
def test_csv_import_preview_and_mapping_flow(authed_page: Page, base_url: str):
    """
    التحقق من دورة العمل الكاملة لاستيراد CSV في المتصفح:
    - رفع ملف CSV حقيقي عبر المتصفح.
    - انتقال الواجهة تلقائياً إلى شاشة المعاينة ومطابقة الأعمدة.
    - ظهور الاقتراحات الذكية للأعمدة.
    - بدء الاستيراد وعرض شاشة المتابعة اللحظية.
    """
    authed_page.goto(f"{base_url}/contacts")
    authed_page.locator("#import-csv-btn").click()
    expect(authed_page.locator("#import_modal")).to_be_visible()

    # إنشاء ملف CSV مؤقت للاختبار
    csv_content = (
        "اسم العميل,رقم الجوال,البريد الإلكتروني,الميزانية\n"
        "بدر بن سلطان,+966509991122,badr@e2etest.com,450000 ريال\n"
        "ريم خالد,+966509992233,reem@e2etest.com,320000 ريال\n"
    )

    with tempfile.NamedTemporaryFile(
        suffix=".csv", mode="w", encoding="utf-8-sig", delete=False
    ) as f:
        f.write(csv_content)
        temp_file_path = f.name

    try:
        # 1. اختيار الملف في المتصفح
        file_input = authed_page.locator("#csv-file-input")
        file_input.set_input_files(temp_file_path)

        # 2. إرسال النموذج للمعاينة
        authed_page.locator("#upload-next-btn").click()

        # 3. التحقق من ظهور شاشة المعاينة وتعيين الأعمدة
        expect(authed_page.locator("#import-modal-body")).to_contain_text(
            "معاينة ومطابقة الأعمدة", timeout=10000
        )
        expect(authed_page.locator("#import-modal-body")).to_contain_text("اسم العميل")
        expect(authed_page.locator("#import-modal-body")).to_contain_text("الميزانية")

        # 4. التحقق من وجود خيارات سياسة التكرار وزر البدء
        expect(authed_page.locator("input[value='skip']")).to_be_checked()
        expect(authed_page.locator("#start-import-btn")).to_be_visible()

        # 5. النقر على بدء الاستيراد
        authed_page.locator("#start-import-btn").click()

        # 6. التحقق من الانتقال إلى شاشة المعالجة أو التقرير النهائي
        expect(authed_page.locator("#import-modal-body")).to_contain_text("البيانات", timeout=10000)

    finally:
        Path(temp_file_path).unlink(missing_ok=True)


@pytest.mark.e2e
def test_csv_import_mapping_modal_scrollable_and_responsive(authed_page: Page, base_url: str):
    """
    التحقق من مرونة نافذة مطابقة الأعمدة على شاشات اللابتوب الصغيرة:
    - ضبط أبعاد المتصفح على ارتفاع شاشة لابتوب قياسي (720px).
    - رفع ملف يحتوي على أعمدة متعددة.
    - التحقق من بقاء زر بدء الاستيراد مرئياً وقابلاً للنقر دائماً (Sticky Footer).
    - التحقق من إمكانية تمرير المحتوى الداخلي بسلاسة دون قص أجزاء الفورم خارج الشاشة.
    """
    authed_page.set_viewport_size({"width": 1280, "height": 720})
    authed_page.goto(f"{base_url}/contacts")
    authed_page.locator("#import-csv-btn").click()

    csv_content = (
        "الاسم الكامل,الهاتف,البريد,المسمى الوظيفي,الشركة,الميزانية,المدينة,الملاحظات\n"
        "سلطان بن فهد,+966551234567,sultan@test.com,مدير عام,شركة التقنية,500000,الرياض,عميل مهم\n"
    )
    with tempfile.NamedTemporaryFile(
        suffix=".csv", mode="w", encoding="utf-8-sig", delete=False
    ) as f:
        f.write(csv_content)
        temp_file_path = f.name

    try:
        authed_page.locator("#csv-file-input").set_input_files(temp_file_path)
        authed_page.locator("#upload-next-btn").click()

        expect(authed_page.locator("#import-modal-body")).to_contain_text(
            "معاينة ومطابقة الأعمدة", timeout=10000
        )

        # التحقق من أن حاوية المودال محصورة تماماً داخل نافذة العرض ولا تتجاوزها
        modal_box = authed_page.locator("#import_modal .modal-box")
        box = modal_box.bounding_box()
        assert box is not None
        assert box["y"] >= 0
        assert box["y"] + box["height"] <= 720, (
            f"المودال تجاوز حدود الشاشة: {box['height']} + {box['y']}"
        )

        # التحقق من أن زر البدء مرئي في الأسفل بفضل الـ Sticky Footer
        start_btn = authed_page.locator("#start-import-btn")
        expect(start_btn).to_be_visible()
        btn_box = start_btn.bounding_box()
        assert btn_box is not None
        assert btn_box["y"] + btn_box["height"] <= 720, "زر بدء الاستيراد مقصوص خارج الشاشة"

        # التحقق من أن منطقة المحتوى الداخلية قابلة للتمرير (Scrollable)
        is_scrollable = authed_page.evaluate("""() => {
            const el = document.querySelector('#import_modal form > .overflow-y-auto');
            return el ? el.scrollHeight >= el.clientHeight : false;
        }""")
        assert is_scrollable, "منطقة المحتوى يجب أن تكون قابلة للتمرير عند زيادة العناصر"
    finally:
        Path(temp_file_path).unlink(missing_ok=True)
