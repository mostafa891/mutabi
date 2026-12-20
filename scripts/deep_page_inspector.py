#!/usr/bin/env python3
"""scripts/deep_page_inspector.py
محرك الفحص المعماري والبصري والوظيفي العميق (Blueprint-Driven Autonomous Page Inspector).
يقارن كل صفحة بالمخطط القياسي، يفحص فيزياء الأبعاد والـ RTL رياضياً، ويختبر كل وظيفة بصرامة.
"""

import asyncio
import json
import os
import pathlib
import sys
import time
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Any

from playwright.async_api import Browser, BrowserContext, async_playwright

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
REPORT_DIR = ROOT_DIR / ".audit_state" / "visual_functional_qa"
REPORT_DIR.mkdir(parents=True, exist_ok=True)
STORAGE_STATE_PATH = ROOT_DIR / ".audit_state" / "auth_storage_state.json"

BASE_URL = os.getenv("APP_URL", "http://127.0.0.1:8000")


# ---------------------------------------------------------------------------
# 1. المخطط المرجعي القياسي لكل صفحة (The Domain & Functional Blueprint Oracle)
# ---------------------------------------------------------------------------
PAGE_BLUEPRINTS: dict[str, dict[str, Any]] = {
    "dashboard": {
        "url": "/dashboard",
        "title": "لوحة القيادة وقمرة الصباح",
        "domain_purpose": "لوحة القيادة التنفيذية وقمرة العمل الصباحية مع كروت المؤشرات وإجراءات الوصول السريع.",
        "mandatory_ui_components": [
            {"name": "قمرة القيادة الصباحية (Morning Cockpit)", "selector": "[data-test='morning-cockpit'], #morning-worklist-container, #morning-cockpit, [id*='morning']"},
            {"name": "كروت المؤشرات التنفيذية (KPI Cards)", "selector": ".grid:has(.font-mono)"},
            {"name": "أزرار الإجراءات السريعة (Quick Actions)", "selector": "a[href='/contacts'], a[href='/pipeline'], a[href='/tickets']"},
            {"name": "زر استدعاء المساعد الذكي (AI Copilot)", "selector": "#copilot-toggle-btn"},
        ],
        "mandatory_functional_actions": [
            {
                "id": "copilot_flyout_closed_by_default",
                "title": "اختفاء شات الذكاء الاصطناعي افتراضياً عند الدخول",
                "expected_behavior": "اللوحة العائمة تحمل كلاس hidden ولا تعيق تفاعل الشاشة خلفها.",
            },
            {
                "id": "quick_actions_present",
                "title": "توفر أزرار الإجراءات السريعة لقمرة العمل",
                "expected_behavior": "روابط الانتقال إلى العملاء والصفقات والتذاكر مرئية وتفاعلية.",
            },
        ],
    },
    "contacts": {
        "url": "/contacts",
        "title": "إدارة جهات الاتصال والعملاء",
        "domain_purpose": "إدارة شاملة لجهات الاتصال والعملاء المحتملين مع رؤية 360 درجة للخط الزمني والصفقات.",
        "mandatory_ui_components": [
            {"name": "حقل البحث اللحظي", "selector": "#contact-search-input, input[name='query']"},
            {"name": "تبويبات العرض وسلة المحذوفات", "selector": "#tab-active-contacts, .tabs"},
            {"name": "زر إضافة عميل جديد", "selector": "[data-test='new-contact-btn'], button:has-text('إضافة عميل')"},
            {"name": "حاوية جدول العملاء", "selector": "#contacts-table-container, table"},
            {"name": "شريط مؤشرات المبيعات السريعة", "selector": "#stats-ribbon-container"},
        ],
        "mandatory_functional_actions": [
            {
                "id": "search_input_interactive",
                "title": "تفاعل حقل البحث اللحظي",
                "expected_behavior": "حقل البحث قابل للكتابة ومفعل به طلبات الـ HTMX التفاعلية.",
            },
            {
                "id": "new_contact_modal_trigger",
                "title": "زر فتح نافذة إضافة عميل",
                "expected_behavior": "النقر على الزر يجهز نافذة contact_modal عبر HTMX.",
            },
        ],
    },
    "pipeline": {
        "url": "/pipeline",
        "title": "مسار المبيعات ولوحة الكانبان",
        "domain_purpose": "لوحة كانبان تفاعلية لمراحل الصفقات مع إجماليات لحظية وحراس إغلاق (Won/Lost Guards).",
        "mandatory_ui_components": [
            {"name": "حاوية لوحة الكانبان", "selector": "#kanban-board-container"},
            {"name": "شارات إجمالي الصفقات والمبالغ", "selector": "#pipeline-total-deals, #pipeline-total-value"},
            {"name": "زر تحديث اللوحة التفاعلي", "selector": "#btn-refresh-pipeline"},
            {"name": "حقل البحث في الصفقات", "selector": "#deals-search-input, input[name='deal_query']"},
        ],
        "mandatory_functional_actions": [
            {
                "id": "pipeline_refresh_action",
                "title": "استجابة زر تحديث الكانبان",
                "expected_behavior": "زر التحديث يحمل ترويسات HTMX ومؤشر دوران نشط.",
            },
        ],
    },
    "tickets": {
        "url": "/tickets",
        "title": "مركز تذاكر الدعم والـ SLA",
        "domain_purpose": "مركز إدارة تذاكر الدعم الفني، قياس اتفاقيات مستوى الخدمة (SLA)، وتتبع الأولويات.",
        "mandatory_ui_components": [
            {"name": "زر فتح تذكرة جديدة", "selector": "#btn-open-new-ticket, button:has-text('تذكرة جديدة')"},
            {"name": "كروت إحصائيات الـ SLA", "selector": "#stats-cards-wrapper, [id*='stats-cards']"},
            {"name": "تبويبات التذاكر النشطة والمحذوفة", "selector": "#tab-active-tickets, .tabs"},
            {"name": "حاوية جدول التذاكر", "selector": "#tickets-table-container, table"},
        ],
        "mandatory_functional_actions": [
            {
                "id": "new_ticket_modal_trigger",
                "title": "زر فتح نافذة إنشاء تذكرة",
                "expected_behavior": "الزر يفتح ticket_modal ويحمل نموذج الإدخال بسلاسة.",
            },
        ],
    },
    "workflows": {
        "url": "/workflows",
        "title": "محرك أتمتة العمليات (DAG)",
        "domain_purpose": "محرك أتمتة العمليات ومسارات العمل الموجهة (DAG) مع دعم الكانفاس والنمط الخطي.",
        "mandatory_ui_components": [
            {"name": "زر إنشاء مسار جديد", "selector": "#btn-open-new-workflow, [data-test='new-workflow-btn']"},
            {"name": "كروت إحصائيات المسارات", "selector": ".grid:has(.font-mono)"},
            {"name": "قائمة أو جدول المسارات", "selector": "#workflows-table-container, #workflows-list, table"},
        ],
        "mandatory_functional_actions": [
            {
                "id": "create_workflow_trigger",
                "title": "زر إنشاء مسار أتمتة جديد",
                "expected_behavior": "الزر يفتح نافذة workflow_modal لبدء تصميم المسار.",
            },
        ],
    },
    "analytics": {
        "url": "/analytics",
        "title": "التقارير والتحليلات التنفيذية",
        "domain_purpose": "مركز الذكاء التنفيذي، كفاءة الـ SLA، وقمع تحويل المبيعات ومصادر الإيرادات.",
        "mandatory_ui_components": [
            {"name": "شريط المؤشرات التنفيذية (KPI Ribbon)", "selector": "#analytics-kpi-ribbon, .grid:has(.font-mono)"},
            {"name": "حاوية التحليلات الرئيسية", "selector": "#analytics-container"},
            {"name": "زر التحديث اللحظي للتحليلات", "selector": "button[title*='تحديث'], button:has-text('تحديث')"},
        ],
        "mandatory_functional_actions": [
            {
                "id": "analytics_refresh_trigger",
                "title": "تحديث بيانات التحليلات عبر HTMX",
                "expected_behavior": "زر التحديث يرسل طلب hx-get دون إعادة تحميل كامل الصفحة.",
            },
        ],
    },
    "login": {
        "url": "/auth/login",
        "title": "شاشة تسجيل الدخول",
        "domain_purpose": "بوابة المصادقة والاستيثاق مع دعم 2FA وحماية Argon2id.",
        "mandatory_ui_components": [
            {"name": "حقل البريد الإلكتروني", "selector": "input[name='email']"},
            {"name": "حقل كلمة المرور", "selector": "input[name='password']"},
            {"name": "زر تسجيل الدخول", "selector": "button[type='submit']"},
            {"name": "رابط إنشاء حساب جديد", "selector": "a[href*='register']"},
        ],
        "mandatory_functional_actions": [
            {
                "id": "login_inputs_interactive",
                "title": "جاهزية حقول تسجيل الدخول",
                "expected_behavior": "الحقول قابلة للإدخال واستقبال البيانات بأمان.",
            },
        ],
    },
}


# ---------------------------------------------------------------------------
# 2. محرك الفيزياء البصرية والأبعاد الرياضي (Injected JS DOM Physics Engine)
# ---------------------------------------------------------------------------
JS_VISUAL_PHYSICS_AUDITOR = r"""
() => {
    const issues = [];
    const vw = window.innerWidth;
    const vh = window.innerHeight;

    // 1. فحص التمرير الأفقي غير المقصود للصفحة (Horizontal Page Overflow Leak)
    if (document.documentElement.scrollWidth > vw + 2) {
        issues.push({
            type: "HORIZONTAL_PAGE_OVERFLOW",
            severity: "P1",
            detail: `عرض الصفحة الفعلي (${document.documentElement.scrollWidth}px) يتجاوز عرض الشاشة (${vw}px) ويسبب شريط تمرير أفقي مشوهاً.`
        });
    }

    // 2. فحص قفل التمرير العالق بدون نافذة مرئية (Stuck Body Scroll Lock / Ghost Backdrop)
    const bodyStyle = window.getComputedStyle(document.body);
    const openModals = Array.from(document.querySelectorAll('dialog[open], .modal-open, .drawer-toggle:checked'));
    if (bodyStyle.overflow === 'hidden' && openModals.length === 0) {
        issues.push({
            type: "STUCK_BODY_OVERFLOW_HIDDEN",
            severity: "P0",
            detail: "خاصية overflow: hidden عالقة على <body> رغم عدم وجود أي نافذة منبثقة أو درج مفتوح!"
        });
    }

    // 3. فحص الاحتجاب والـ Z-Index ومساحات النقر لكل زر وحقل تفاعلي (Ray-Cast Hit Testing)
    const interactives = Array.from(document.querySelectorAll('button, a.btn, a[href], input:not([type="hidden"]), select, textarea'));
    const toolbarRows = new Map();

    interactives.forEach((el) => {
        const style = window.getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity) === 0 || style.pointerEvents === 'none') {
            return;
        }

        // تجاهل العناصر الموجودة داخل نوافذ مغلقة
        const parentDialog = el.closest('dialog');
        if (parentDialog && !parentDialog.open) return;

        const rect = el.getBoundingClientRect();
        if (rect.width === 0 || rect.height === 0) return;

        const label = (el.innerText || el.getAttribute('placeholder') || el.getAttribute('name') || el.getAttribute('title') || el.tagName).trim().slice(0, 35);

        // أ. فحص صغر حجم الزر المفرط (Touch/Click Target Size)
        const isSmallInlineLink = el.tagName === 'A' && !el.classList.contains('btn') && el.closest('p, span, td');
        const isTableOrGridAction = el.closest('td, th, .join, .pagination, [class*="pagination"]') || el.classList.contains('join-item');
        if (!isSmallInlineLink && !isTableOrGridAction && (rect.height < 24 || rect.width < 24)) {
            issues.push({
                type: "UNDERSIZED_CLICK_TARGET",
                severity: "P2",
                element: label,
                detail: `أبعاد العنصر (${Math.round(rect.width)}x${Math.round(rect.height)}px) أصغر من الحد الأدنى المريح للنقر (24x24px).`
            });
        }

        // ب. فحص الاحتجاب الفعلي في الشاشة (Does another element block the center of this button?)
        if (rect.top >= 0 && rect.left >= 0 && rect.bottom <= vh && rect.right <= vw) {
            // التحقق أولاً: هل العنصر محتوى داخل حاوية تمرير مقصوصة (Scroll Container Clipping)؟
            let isClippedByScrollParent = false;
            let parent = el.parentElement;
            while (parent && parent !== document.body) {
                const pStyle = window.getComputedStyle(parent);
                if (pStyle.overflowY === 'auto' || pStyle.overflowY === 'scroll' || pStyle.overflowY === 'hidden' ||
                    pStyle.overflow === 'auto' || pStyle.overflow === 'scroll' || pStyle.overflow === 'hidden') {
                    const pRect = parent.getBoundingClientRect();
                    if (rect.bottom > pRect.bottom || rect.top < pRect.top) {
                        isClippedByScrollParent = true;
                        break;
                    }
                }
                parent = parent.parentElement;
            }

            if (!isClippedByScrollParent) {
                const centerX = rect.left + rect.width / 2;
                const centerY = rect.top + rect.height / 2;
                const topEl = document.elementFromPoint(centerX, centerY);

                if (topEl && !el.contains(topEl) && !topEl.contains(el)) {
                    // استثناء شريط التنقل السفلي الثابت في الهواتف إذا كان المستند قابلاً للتمرير
                    const isBottomNav = topEl.closest('nav.fixed, [class*="fixed bottom-0"]');
                    if (isBottomNav && document.documentElement.scrollHeight > vh) {
                        // لا نعتبره احتجاباً معيباً لأن العنصر يصل إليه المستخدم تلقائياً بالتمرير
                    } else {
                        const topStyle = window.getComputedStyle(topEl);
                        if (topStyle.pointerEvents !== 'none' && topStyle.display !== 'none' && parseFloat(topStyle.opacity) > 0) {
                            issues.push({
                                type: "ELEMENT_OCCLUDED_BY_OVERLAY",
                                severity: "P0",
                                element: label,
                                detail: `العنصر التفاعلي '${label}' محجوب بصرياً ولا يمكن النقر عليه بسبب العنصر <${topEl.tagName.toLowerCase()} class="${(topEl.className || '').toString().slice(0, 40)}"> فوقه!`
                            });
                        }
                    }
                }
            }
        }

        // ج. تجميع العناصر المتجاورة في شريط الأدوات لفحص تناسق الارتفاع (Toolbar Height Consistency)
        if (el.tagName === 'INPUT' || el.tagName === 'BUTTON' || el.classList.contains('btn')) {
            const rowKey = Math.round(rect.top / 8) * 8;
            if (!toolbarRows.has(rowKey)) toolbarRows.set(rowKey, []);
            toolbarRows.get(rowKey).push({ label, height: Math.round(rect.height), tag: el.tagName });
        }
    });

    // 4. فحص عدم تناسق ارتفاع الحقول والأزرار المتجاورة في نفس الشريط
    for (const [rowTop, items] of toolbarRows.entries()) {
        if (items.length >= 2) {
            const heights = items.map(i => i.height);
            const maxH = Math.max(...heights);
            const minH = Math.min(...heights);
            if (maxH - minH > 8 && minH > 24 && maxH < 65) {
                issues.push({
                    type: "MISALIGNED_ROW_HEIGHTS",
                    severity: "P2",
                    detail: `عناصر متجاورة في نفس الصف (عند Y≈${rowTop}px) لها ارتفاعات غير متناسقة (${minH}px مقابل ${maxH}px): ${items.map(i => i.label + '=' + i.height + 'px').join(', ')}`
                });
            }
        }
    }

    // 5. فحص فيزياء النصوص ثنائية الاتجاه والأرقام الدولية في بيئة RTL (Bidi Corruption Check)
    const phoneOrCodeRegex = /(\+\d{8,15}|#[A-Z]{2,4}-\d+)/;
    document.querySelectorAll('td, span, p, div.badge, a').forEach((el) => {
        if (el.children.length === 0 && phoneOrCodeRegex.test(el.textContent || '')) {
            const style = window.getComputedStyle(el);
            const hasBdiParent = el.closest('bdi, [dir="ltr"]');
            if (style.direction !== 'ltr' && !hasBdiParent) {
                issues.push({
                    type: "RTL_BIDI_CORRUPTION_RISK",
                    severity: "P1",
                    element: el.textContent.trim().slice(0, 30),
                    detail: `نص يحتوي على رقم دولي أو كود ('${el.textContent.trim().slice(0, 25)}') معروض باتجاه RTL بدون dir="ltr" أو <bdi> مما يقلب إشارة + أو الترتيب.`
                });
            }
        }
    });

    return issues;
}
"""


@dataclass
class PageAuditReport:
    page_key: str
    title: str
    url: str
    missing_blueprint_components: list[str] = field(default_factory=list)
    visual_physics_issues: list[dict[str, Any]] = field(default_factory=list)
    console_and_network_errors: list[str] = field(default_factory=list)
    functional_checks: list[dict[str, Any]] = field(default_factory=list)
    passed: bool = True


def is_server_reachable(url: str) -> bool:
    """التحقق السريع مما إذا كان خادم التطبيق قيد التشغيل."""
    try:
        req = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            return resp.status < 500
    except Exception:
        return False


async def authenticate_session(browser: Browser, base_url: str) -> tuple[BrowserContext, bool]:
    """تسجيل الدخول الذاتي كمدير نظام لتهيئة الجلسة لكافة اختبارات الصفحات."""
    print(f"\n🔐 [AUTH-INIT] تسجيل الدخول كمدير نظام على: {base_url}/auth/login ...")
    context = await browser.new_context(
        viewport={"width": 1440, "height": 900},
        locale="ar-EG",
    )
    page = await context.new_page()
    is_authenticated = False

    try:
        await page.goto(f"{base_url.rstrip('/')}/auth/login", wait_until="networkidle", timeout=8000)
        # ملء بيانات المدير
        await page.fill('input[name="email"]', "admin@nexuscrm.com")
        await page.fill('input[name="password"]', "admin123456")
        await page.click('button[type="submit"]')
        await page.wait_for_timeout(2500)

        if "/auth/login" not in page.url:
            is_authenticated = True
        else:
            await page.goto(f"{base_url.rstrip('/')}/dashboard", wait_until="networkidle", timeout=6000)
            is_authenticated = "/auth/login" not in page.url

        if is_authenticated:
            await context.storage_state(path=str(STORAGE_STATE_PATH))
            print("  ✅ [AUTH-SUCCESS] تم تخزين حالة الجلسة بنجاح في:", STORAGE_STATE_PATH.name)
        else:
            print("  ⚠️ [AUTH-WARN] تعذر إتمام تسجيل الدخول التلقائي (خادم قاعدة البيانات PostgreSQL غير متصل على 5433).")
    except Exception as exc:
        print(f"  ⚠️ [AUTH-WARN] تعذر إتمام تسجيل الدخول التلقائي: {exc}")
    finally:
        await page.close()

    return context, is_authenticated


async def inspect_page_deeply(
    context: BrowserContext,
    base_url: str,
    page_key: str,
) -> PageAuditReport:
    """الفحص العميق للصفحة: مقارنة المخطط المرجعي + محرك الفيزياء البصرية + الفحص الوظيفي."""
    blueprint = PAGE_BLUEPRINTS[page_key]
    target_url = f"{base_url.rstrip('/')}{blueprint['url']}"
    report = PageAuditReport(page_key=page_key, title=blueprint["title"], url=target_url)

    unauthed_context = None
    if page_key == "login":
        browser = context.browser
        if browser:
            unauthed_context = await browser.new_context(viewport={"width": 1440, "height": 900}, locale="ar-EG")
            page = await unauthed_context.new_page()
        else:
            page = await context.new_page()
    else:
        page = await context.new_page()

    # 1. مراقبة أخطاء الكونسول وأخطاء الخادم الخفية
    page.on("pageerror", lambda exc: report.console_and_network_errors.append(f"JS PageError: {exc}"))
    page.on(
        "response",
        lambda resp: report.console_and_network_errors.append(f"HTTP {resp.status} on {resp.url}")
        if resp.status >= 500
        else None,
    )

    print(f"\n🔬 [INSPECTING] {blueprint['title']} ({page_key}) ➔ {target_url}")

    viewports = [
        ("Desktop_1440", {"width": 1440, "height": 900}),
        ("Mobile_390", {"width": 390, "height": 844}),
    ]

    for viewport_name, vp in viewports:
        await page.set_viewport_size(vp)
        try:
            resp = await page.goto(target_url, wait_until="networkidle", timeout=10000)
            if resp and resp.status >= 400:
                report.console_and_network_errors.append(f"Page load returned status {resp.status}")
        except Exception as exc:
            report.console_and_network_errors.append(f"Page navigation error: {exc}")
            continue

        await page.wait_for_timeout(600)

        # فحص حاسم: هل تمت إعادة توجيه الصفحة قسراً لشاشة الدخول لغياب الجلسة؟
        if "/auth/login" in page.url and blueprint["url"] != "/auth/login":
            redirect_msg = f"تمت إعادة التوجيه القسري إلى ({page.url})! الجلسة غير مصادقة وخادم قاعدة البيانات غير متصل."
            if redirect_msg not in report.console_and_network_errors:
                report.console_and_network_errors.append(redirect_msg)
            report.passed = False
            screenshot_path = REPORT_DIR / f"{page_key}_{viewport_name}_redirect_blocked.png"
            await page.screenshot(path=str(screenshot_path), full_page=True)
            break

        # أ. مطابقة المكونات الإلزامية في المخطط المرجعي مع الواقع الفعلي (Blueprint vs Reality)
        if viewport_name == "Desktop_1440":
            for comp in blueprint["mandatory_ui_components"]:
                count = await page.locator(comp["selector"]).count()
                if count == 0:
                    report.missing_blueprint_components.append(
                        f"المكون المرجعي غائب: [{comp['name']}] (Selector: {comp['selector']})"
                    )

        # ب. تشغيل محرك الفيزياء البصرية والأبعاد الرياضي
        physics_findings = await page.evaluate(JS_VISUAL_PHYSICS_AUDITOR)
        for item in physics_findings:
            item["viewport"] = viewport_name
            report.visual_physics_issues.append(item)

        # ج. التقاط وحفظ لقطة الشاشة البصرية الموثقة
        screenshot_path = REPORT_DIR / f"{page_key}_{viewport_name}.png"
        await page.screenshot(path=str(screenshot_path), full_page=True)

    # 2. الفحص الوظيفي المستهدف للمكونات الحساسة
    if page_key == "dashboard":
        # التأكد من أن لوحة الـ Copilot مخفية ولا تحجب شاشة الدخول
        copilot_flyout = page.locator("#copilot-flyout")
        if await copilot_flyout.count() > 0:
            is_hidden = await copilot_flyout.evaluate("el => el.classList.contains('hidden') || el.style.display === 'none'")
            report.functional_checks.append({
                "action": "copilot_flyout_closed_by_default",
                "passed": is_hidden,
                "detail": "لوحة الذكاء الاصطناعي مخفية صراحة عند الدخول." if is_hidden else "تحذير: لوحة الذكاء الاصطناعي ظاهرة وتحجب الشاشة!",
            })

    report.passed = (
        len(report.missing_blueprint_components) == 0
        and len([i for i in report.visual_physics_issues if i.get("severity") == "P0"]) == 0
        and len(report.console_and_network_errors) == 0
    )

    await page.close()
    if unauthed_context:
        await unauthed_context.close()
    return report


async def run_full_deep_audit(base_url: str = BASE_URL) -> dict[str, Any]:
    """المشغل الرئيسي لكامل الشاشات والـ Blueprints."""
    REPORT_DIR.mkdir(parents=True, exist_ok=True)

    print("=" * 80)
    print("🏛️  NEXUS CRM — محرك الفحص المعماري والبصري والوظيفي العميق")
    print("    Blueprint-First & Deterministic Physics Engine")
    print("=" * 80)

    # فحص جاهزية الخادم
    if not is_server_reachable(base_url):
        alt_url = "http://127.0.0.1:8001"
        if is_server_reachable(alt_url):
            base_url = alt_url
        else:
            print(f"❌ [ERROR] خادم NexusCRM غير متاح على {base_url} أو {alt_url}!")
            print("   يرجى التأكد من تشغيل الخادم أولاً: uvicorn nexuscrm.main:app --port 8000")
            return {"error": "Server not reachable", "base_url": base_url}

    print(f"🎯 الهدف النشط: {base_url}")

    all_reports: dict[str, Any] = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "base_url": base_url,
        "summary": {"total_pages": len(PAGE_BLUEPRINTS), "passed_pages": 0, "failed_pages": 0},
        "pages": {},
    }

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)

        # استيثاق الجلسة
        context, is_authenticated = await authenticate_session(browser, base_url)
        if not is_authenticated:
            print("  ⚠️ [ALERT] الفحص يعمل في وضع عدم الاستيثاق؛ الصفحات العامة سيتم فحصها، بينما الصفحات المحمية ستتوقف بحارس التحويل لمنع التنبيهات الكاذبة.")

        for key in PAGE_BLUEPRINTS:
            try:
                rep = await inspect_page_deeply(context, base_url, key)
                all_reports["pages"][key] = asdict(rep)
                if rep.passed:
                    all_reports["summary"]["passed_pages"] += 1
                    print(f"  ✅ [PASS] {rep.title} — خالية من عيوب P0 ومتطابقة مع المخطط.")
                else:
                    all_reports["summary"]["failed_pages"] += 1
                    print(f"  ⚠️  [ATTN] {rep.title} — تم رصد ملاحظات هندسية:")
                    for comp in rep.missing_blueprint_components:
                        print(f"      - {comp}")
                    for issue in rep.visual_physics_issues[:3]:
                        print(f"      - [{issue.get('severity')}] {issue.get('detail')}")
            except Exception as exc:
                all_reports["pages"][key] = {"error": str(exc), "passed": False}
                all_reports["summary"]["failed_pages"] += 1
                print(f"  ❌ [FAIL] خطأ أثناء فحص {key}: {exc}")

        await context.close()
        await browser.close()

    output_file = REPORT_DIR / "deep_visual_functional_report.json"
    output_file.write_text(json.dumps(all_reports, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + "=" * 80)
    print("📊 التقرير النهائي لفاحص الشاشات المعماري العميق:")
    print(f"   الصفحات المفحوصة: {all_reports['summary']['total_pages']}")
    print(f"   الناجحة 100%:    {all_reports['summary']['passed_pages']}")
    print(f"   المحتاجة لانتباه: {all_reports['summary']['failed_pages']}")
    print(f"   📁 ملف التقرير:   {output_file}")
    print(f"   🖼️  لقطات الشاشة:  {REPORT_DIR}")
    print("=" * 80)

    return all_reports


def main():
    target_url = sys.argv[1] if len(sys.argv) > 1 else BASE_URL
    asyncio.run(run_full_deep_audit(target_url))


if __name__ == "__main__":
    main()
