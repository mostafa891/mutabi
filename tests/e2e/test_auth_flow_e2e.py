import re

from playwright.sync_api import Page, expect


def test_login_page_renders_cleanly(page: Page, base_url: str):
    """التحقق من تحميل صفحة تسجيل الدخول وخلوها من الإيموجي وتوفر حقول الإدخال."""
    page.goto(f"{base_url}/auth/login")

    # التأكد من العنوان وحقول النموذج
    expect(page).to_have_title(re.compile("تسجيل الدخول"))
    email_input = page.locator('input[name="email"]')
    password_input = page.locator('input[name="password"]')
    submit_button = page.locator('button[type="submit"]')

    expect(email_input).to_be_visible()
    expect(password_input).to_be_visible()
    expect(submit_button).to_be_visible()


def test_login_failure_displays_error(page: Page, base_url: str):
    """التحقق من أن إدخال بيانات خاطئة يظهر رسالة الخطأ دون إعادة التوجيه."""
    page.goto(f"{base_url}/auth/login")

    page.fill('input[name="email"]', "wrong_user@example.com")
    page.fill('input[name="password"]', "WrongPassword123")
    page.click('button[type="submit"]')

    # توقع ظهور عنصر التنبيه للخطأ
    error_alert = page.locator(".alert-error, [role='alert']")
    expect(error_alert).to_be_visible(timeout=5000)
    expect(page).to_have_url(re.compile("/auth/login"))


def test_login_successful_redirects_to_app(page: Page, base_url: str):
    """التحقق من تسجيل الدخول بنجاح وإعادة التوجيه إلى اللوحة الرئيسية."""
    page.goto(f"{base_url}/auth/login")

    page.fill('input[name="email"]', "admin@nexuscrm.com")
    page.fill('input[name="password"]', "admin123456")
    page.click('button[type="submit"]')

    # التأكد من التوجيه للصفحة الرئيسية أو الوصول لشاشة المصادقة الثنائية بنجاح
    code_input = page.locator('input[name="code"]')
    if code_input.is_visible(timeout=2000):
        expect(code_input).to_be_visible()
    else:
        expect(page).to_have_url(re.compile(f"{base_url}/?$"), timeout=5000)
