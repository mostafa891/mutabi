from pathlib import Path

from playwright.sync_api import Page, expect

ARTIFACTS_DIR = Path(__file__).resolve().parent / "artifacts"
ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)

FORBIDDEN_EMOJIS = ["👥", "📊", "🎫", "⚡", "🔐", "🔒", "✉️", "✉", "💰", "💼", "🏢", "📈"]


def test_login_page_standards(page: Page, base_url: str):
    """
    التحقق من المعايير القياسية لصفحة تسجيل الدخول (Unauthenticated):
    - اتجاه RTL واللغة العربية في وسم html.
    - وجود عنوان رئيسي واحد فقط (Single <h1>).
    - وسم <title> معبر يوضح شاشة الدخول.
    - خلو الصفحة تماماً من أي إيموجي محظور.
    """
    page.goto(f"{base_url}/auth/login")
    assert page.locator("html").get_attribute("dir") == "rtl"
    assert page.locator("html").get_attribute("lang") == "ar"
    assert page.locator("h1").count() == 1
    assert "تسجيل الدخول" in page.title()

    login_text = page.content()
    for emoji in FORBIDDEN_EMOJIS:
        assert emoji not in login_text, f"تم اكتشاف إيموجي محظور في صفحة الدخول: {emoji}"


def test_authenticated_pages_standards(authed_page: Page, base_url: str):
    """
    التحقق من المعايير القياسية لجميع الصفحات الداخلية المحمية:
    - خلو الصفحات من أي إيموجي محظور.
    - وجود عنوان رئيسي واحد فقط (Single <h1>) في كل صفحة.
    - اتجاه RTL واللغة العربية في وسم html.
    - الاعتماد الكامل على أيقونات SVG المتجهة (SVG count >= 2).
    """
    pages_to_check = [
        ("/", "لوحة التحكم"),
        ("/contacts", "جهات الاتصال"),
        ("/pipeline", "مسار المبيعات"),
        ("/tickets", "تذاكر الدعم الفني"),
        ("/workflows", "مسارات العمل"),
    ]

    for path, title_fragment in pages_to_check:
        authed_page.goto(f"{base_url}{path}")
        content = authed_page.content()
        for emoji in FORBIDDEN_EMOJIS:
            assert emoji not in content, f"تم اكتشاف إيموجي محظور في {path}: {emoji}"

        assert authed_page.locator("html").get_attribute("dir") == "rtl"
        assert authed_page.locator("html").get_attribute("lang") == "ar"
        assert authed_page.locator("h1").count() == 1, f"يجب وجود h1 واحد فقط في {path}"
        assert title_fragment in authed_page.title(), f"عنوان الصفحة {path} غير مطابق"
        assert authed_page.locator("svg").count() >= 2, f"يجب وجود أيقونات SVG في {path}"

    # فحص محتوى نافذة استيراد CSV
    authed_page.goto(f"{base_url}/contacts")
    authed_page.locator("#import-csv-btn").click()
    expect(authed_page.locator("#import_modal")).to_be_visible()
    modal_content = authed_page.locator("#import-modal-body").inner_text()
    for emoji in FORBIDDEN_EMOJIS:
        assert emoji not in modal_content, f"تم اكتشاف إيموجي محظور في نافذة استيراد CSV: {emoji}"


def test_standards_no_letter_avatars(authed_page: Page, base_url: str):
    """
    التحقق من منع النمط القديم (Letter Avatar - أول حرف من الاسم):
    - جميع كروت وجداول العملاء والصفقات تستخدم Profile Silhouette SVG ناعم داخل إطار avatar.
    """
    for path in ["/contacts", "/pipeline"]:
        authed_page.goto(f"{base_url}{path}")
        avatars = authed_page.locator(".avatar").all()
        for avatar in avatars:
            media_count = avatar.locator("svg").count() + avatar.locator("img").count()
            # التأكد من وجود أيقونة SVG أو صورة في الأفاتار وعدم وجود نصوص أحادية منفردة
            assert media_count >= 1, (
                f"الأفاتار في {path} لا يحتوي على أيقونة SVG متجهة أو صورة شخصية"
            )
            raw_text = avatar.inner_text().strip()
            assert len(raw_text) != 1, (
                f"تم اكتشاف Letter Avatar محظور بحرف فردي: '{raw_text}' في {path}"
            )


def test_standards_unique_ids_on_interactive_elements(authed_page: Page, base_url: str):
    """
    التحقق من خلو الصفحات من تكرار الـ IDs (Unique IDs) لضمان التوافقية وسهولة الاختبار والوصولية.
    """
    for path in ["/", "/contacts", "/pipeline"]:
        authed_page.goto(f"{base_url}{path}")
        ids = authed_page.evaluate("""
            () => {
                const elements = Array.from(document.querySelectorAll('[id]'));
                const idCounts = {};
                elements.forEach(el => {
                    const id = el.id.trim();
                    if (id) {
                        idCounts[id] = (idCounts[id] || 0) + 1;
                    }
                });
                return Object.entries(idCounts).filter(([_, count]) => count > 1).map(([id, _]) => id);
            }
        """)
        assert ids == [], f"تم اكتشاف عناصر متكررة بنفس الـ ID في {path}: {ids}"


def test_responsive_mobile_viewport(authed_page: Page, base_url: str):
    """
    التحقق من تجاوب لوحة الكانبان على شاشات الموبايل (عرض 390px):
    - الحفاظ على عرض الأعمدة الأدنى دون تكسير التصميم.
    - دعم التمرير الأفقي السلس (overflow-x-auto).
    """
    authed_page.set_viewport_size({"width": 390, "height": 844})
    authed_page.goto(f"{base_url}/pipeline")

    lead_col = authed_page.locator("#kanban-column-lead")
    expect(lead_col).to_be_visible()

    scrollable_container = authed_page.locator(".overflow-x-auto").first
    expect(scrollable_container).to_be_visible()


def test_responsive_desktop_and_tablet_contacts_view(authed_page: Page, base_url: str):
    """
    التحقق من تجاوب صفحة العملاء على شاشات التابلت (768px) والشاشات الكبيرة (1440px):
    - ظهور شريط الفلاتر والبحث وزر الاستيراد.
    - عدم وجود أخطاء في العرض.
    """
    # 1. شاشة التابلت
    authed_page.set_viewport_size({"width": 768, "height": 1024})
    authed_page.goto(f"{base_url}/contacts")
    expect(authed_page.locator("#contacts-table-container")).to_be_visible()
    expect(authed_page.locator("#import-csv-btn")).to_be_visible()

    # 2. الشاشة الكبيرة
    authed_page.set_viewport_size({"width": 1440, "height": 900})
    authed_page.goto(f"{base_url}/contacts")
    expect(authed_page.locator("#contacts-table-container")).to_be_visible()


def test_capture_visual_documentation_snapshot(authed_page: Page, base_url: str):
    """
    التقاط لقطات شاشة مرئية عالية الدقة (Living Visual Documentation):
    - حفظ لقطة لوحة الكانبان.
    - حفظ لقطة صفحة العملاء.
    - حفظ لقطة نافذة استيراد ملفات CSV.
    """
    authed_page.set_viewport_size({"width": 1440, "height": 900})

    # 1. لوحة الكانبان
    authed_page.goto(f"{base_url}/pipeline")
    authed_page.wait_for_selector("#kanban-board-container")
    kanban_shot = ARTIFACTS_DIR / "pipeline_kanban_board.png"
    authed_page.screenshot(path=str(kanban_shot), full_page=True)
    assert kanban_shot.exists() and kanban_shot.stat().st_size > 1000

    # 2. جدول جهات الاتصال
    authed_page.goto(f"{base_url}/contacts")
    authed_page.wait_for_selector("#contacts-table-container")
    contacts_shot = ARTIFACTS_DIR / "contacts_list_view.png"
    authed_page.screenshot(path=str(contacts_shot), full_page=True)
    assert contacts_shot.exists() and contacts_shot.stat().st_size > 1000

    # 3. نافذة استيراد CSV
    authed_page.locator("#import-csv-btn").click()
    expect(authed_page.locator("#import_modal")).to_be_visible()
    import_shot = ARTIFACTS_DIR / "csv_import_modal.png"
    authed_page.screenshot(path=str(import_shot))
    assert import_shot.exists() and import_shot.stat().st_size > 1000
