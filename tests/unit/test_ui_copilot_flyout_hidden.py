"""
اختبار الوحدة للتحقق من أن لوحة Copilot مخفية تماماً بحالة hidden افتراضياً في base.html.
يضمن عدم ظهور أي نافذة أو شات في وجه المستخدم في المنتصف عند تسجيل الدخول.
"""

import re
from pathlib import Path


def test_copilot_flyout_is_hidden_by_default():
    base_html_path = Path("src/nexuscrm/templates/base.html")
    assert base_html_path.exists(), "ملف base.html غير موجود!"
    content = base_html_path.read_text(encoding="utf-8")

    # التحقق من وجود aside المعرف لـ copilot-flyout
    assert 'id="copilot-flyout"' in content

    # التحقق الحاسم: احتواء العنصر على فئة hidden الصريحة
    match = re.search(r'<aside[^>]*id="copilot-flyout"[^>]*class="([^"]*)"', content, re.DOTALL)
    assert match, "لم يتم العثور على وسم aside لـ copilot-flyout!"
    classes = match.group(1).split()
    assert "hidden" in classes, (
        "يجب أن تحتوي لوحة copilot-flyout على فئة hidden لمنع ظهورها المفاجئ!"
    )

    # التحقق من وجود زر إغلاق في الرأس التمهيدي
    assert 'onclick="window.closeCopilot()"' in content
