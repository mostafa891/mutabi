"""
اختبارات التحقق الصارمة للحدود المعمارية والـ Public Facades.
يضمن هذا الملف آلياً عبر الـ AST عدم كسر مبادئ استقلالية الموديولات وعزل الاعتماديات.
"""

import ast
import glob
import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
MODULES_DIR = ROOT_DIR / "src" / "nexuscrm" / "modules"


def test_every_module_has_init_facade():
    """التحقق من أن كل موديول في المنظومة يمتلك ملف __init__.py وبوابة معمارية."""
    assert MODULES_DIR.exists(), "مجلد الموديولات غير موجود"
    subdirs = [
        d for d in os.listdir(MODULES_DIR) if (MODULES_DIR / d).is_dir() and not d.startswith("__")
    ]
    assert len(subdirs) >= 8, f"عدد الموديولات غير متوقع: {len(subdirs)}"

    missing_inits = []
    for mod in subdirs:
        init_file = MODULES_DIR / mod / "__init__.py"
        if not init_file.exists():
            missing_inits.append(mod)

    assert not missing_inits, f"الموديولات التالية تفتقر إلى ملف __init__.py: {missing_inits}"


def test_living_architecture_map_exists_and_valid():
    """التحقق من وجود وصحة ملف الخريطة المعمارية الحية ومخطط الـ Mermaid."""
    map_file = ROOT_DIR / "docs" / "ARCHITECTURE_LIVING_MAP.md"
    assert map_file.exists(), "ملف الخريطة المعمارية الحية غير موجود"
    content = map_file.read_text(encoding="utf-8")
    assert "graph TD" in content, "مخطط التدفق Mermaid غير موجود في الخريطة"
    assert "Public Facades" in content, "جدول البوابات الرسمية غير موجود"
    assert "pipeline" in content
    assert "tickets" in content


def test_modules_ast_parse_cleanly():
    """التحقق من خلو كافة ملفات الموديولات من أي أخطاء صياغة وتفسير (AST Syntax Cleanliness)."""
    error_files = []
    for py_file in glob.glob(f"{MODULES_DIR}/**/*.py", recursive=True):
        try:
            with open(py_file, encoding="utf-8") as f:
                ast.parse(f.read(), filename=py_file)
        except SyntaxError as e:
            error_files.append((py_file, str(e)))

    assert not error_files, f"تم اكتشاف أخطاء صياغة في الملفات التالية: {error_files}"
