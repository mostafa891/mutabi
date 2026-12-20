"""tests/unit/test_deep_page_inspector.py
اختبارات الوحدة للمخططات القياسية ومحرك الفيزياء الهندسية في deep_page_inspector.
"""

import pathlib
import sys

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.deep_page_inspector import JS_VISUAL_PHYSICS_AUDITOR, PAGE_BLUEPRINTS  # noqa: E402


def test_blueprints_cover_all_core_pages():
    """التحقق من تغطية المخططات المرجعية للـ 7 شاشات الأساسية بالكامل."""
    expected_pages = {
        "dashboard",
        "contacts",
        "pipeline",
        "tickets",
        "workflows",
        "analytics",
        "login",
    }
    assert expected_pages.issubset(set(PAGE_BLUEPRINTS.keys()))


def test_blueprint_schema_integrity():
    """التحقق من سلامة واكتمال الحقول الإلزامية لكل مخطط صفحة."""
    for key, blueprint in PAGE_BLUEPRINTS.items():
        assert "url" in blueprint, f"المسار url مفقود في مخطط {key}"
        assert "title" in blueprint, f"العنوان title مفقود في مخطط {key}"
        assert "domain_purpose" in blueprint, f"الهدف domain_purpose مفقود في مخطط {key}"
        assert len(blueprint.get("mandatory_ui_components", [])) > 0, (
            f"المكونات الإلزامية فارغة في {key}"
        )
        assert len(blueprint.get("mandatory_functional_actions", [])) > 0, (
            f"الإجراءات الوظيفية فارغة في {key}"
        )

        for comp in blueprint["mandatory_ui_components"]:
            assert "name" in comp and "selector" in comp

        for action in blueprint["mandatory_functional_actions"]:
            assert "id" in action and "title" in action and "expected_behavior" in action


def test_visual_physics_auditor_script_rules():
    """التحقق من احتواء دالة الفيزياء الرياضية على قواعد الفحص الست الحتمية."""
    assert "HORIZONTAL_PAGE_OVERFLOW" in JS_VISUAL_PHYSICS_AUDITOR
    assert "STUCK_BODY_OVERFLOW_HIDDEN" in JS_VISUAL_PHYSICS_AUDITOR
    assert "UNDERSIZED_CLICK_TARGET" in JS_VISUAL_PHYSICS_AUDITOR
    assert "ELEMENT_OCCLUDED_BY_OVERLAY" in JS_VISUAL_PHYSICS_AUDITOR
    assert "MISALIGNED_ROW_HEIGHTS" in JS_VISUAL_PHYSICS_AUDITOR
    assert "RTL_BIDI_CORRUPTION_RISK" in JS_VISUAL_PHYSICS_AUDITOR
    assert "elementFromPoint" in JS_VISUAL_PHYSICS_AUDITOR
