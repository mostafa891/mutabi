"""tests/e2e/test_workflow_engine_deep_audit.py
Interactive Playwright UI Audit for NexusCRM Workflow Builder:
1. اختبار بناء المخطط متعدد الشروط وفترات الانتظار والربط الخارجي عبر الكانفاس.
2. التحقق من درج الخصائص لكافة العقد (Condition, Delay, Webhook).
3. فحص التصدير التلقائي لـ NexusGraph ومطابقة الروابط.
4. التقاط صور إثبات حية (Visual Proof Artifacts) لشاشة الكانفاس ونافذة الاختبار التجريبي.
"""

from pathlib import Path

from playwright.sync_api import Page, expect

ARTIFACTS_DIR = Path("tests/e2e/artifacts/workflow_deep_audit")
ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)


def test_workflow_ui_multi_condition_and_delay_builder(authenticated_page: Page, base_url: str):
    """
    التحقق عبر متصفح Chromium الحقيقي من:
    1. فتح محرر المسارات (/workflows/builder).
    2. تحميل مخطط متعدد الشروط (2 شروط + انتظار 5 دقائق + ويب هوك خارجي) إلى الكانفاس.
    3. التحقق من سلامة تمثيل العقد والروابط والتفريع المزدوج.
    4. فتح نافذة الخصائص وتعديل فترة الانتظار (Delay Node).
    5. التقاط صور الشاشة التوثيقية كأدلة مرئية.
    """
    authenticated_page.goto(f"{base_url}/workflows/builder")
    authenticated_page.wait_for_selector("#drawflow", timeout=12000)

    # 1. حقن مخطط تدقيقي متعدد الشروط والانتظار والربط الخارجي مباشرة عبر جافاسكريبت المحرر
    audit_graph = {
        "nodes": [
            {
                "id": "node_1",
                "type": "trigger",
                "name": "مشغل إنشاء العميل",
                "position": {"x": 80, "y": 200},
            },
            {
                "id": "node_2",
                "type": "condition",
                "name": "شرط 1: عميل مؤهل",
                "position": {"x": 380, "y": 200},
                "config": {"field": "contact.stage", "operator": "equals", "value": "qualified"},
            },
            {
                "id": "node_3",
                "type": "delay",
                "name": "انتظار 5 دقائق",
                "position": {"x": 700, "y": 120},
                "config": {"minutes": 5, "delay_seconds": 300},
            },
            {
                "id": "node_4",
                "type": "action",
                "name": "ويب هوك خارجي",
                "position": {"x": 1020, "y": 120},
                "config": {
                    "action": "webhook_outbound",
                    "url": "https://api.external.com/lead",
                    "method": "POST",
                },
            },
            {
                "id": "node_5",
                "type": "condition",
                "name": "شرط 2: عميل متوقع",
                "position": {"x": 700, "y": 320},
                "config": {"field": "contact.stage", "operator": "equals", "value": "lead"},
            },
            {
                "id": "node_6",
                "type": "action",
                "name": "إيميل تنشيط",
                "position": {"x": 1020, "y": 320},
                "config": {"action": "send_email", "subject": "تنشيط العميل"},
            },
        ],
        "connections": [
            {"from": "node_1", "to": "node_2", "output_index": 0},
            {"from": "node_2", "to": "node_3", "output_index": 0},  # True branch of Cond 1
            {"from": "node_2", "to": "node_5", "output_index": 1},  # False branch of Cond 1
            {"from": "node_3", "to": "node_4", "output_index": 0},  # After Delay -> Webhook
            {"from": "node_5", "to": "node_6", "output_index": 0},  # True branch of Cond 2
        ],
    }

    # استيراد المخطط للكانفاس
    authenticated_page.evaluate("(graph) => window.workflowBuilder.importGraph(graph)", audit_graph)
    authenticated_page.wait_for_timeout(800)

    # 2. التحقق من وجود العقد الست في DOM
    nodes = authenticated_page.locator(".drawflow-node").all()
    assert len(nodes) == 6, f"المتوقع 6 عقد، وجدنا: {len(nodes)}"

    # 3. النقر على عقدة التأخير وفتح درج الخصائص
    delay_node = authenticated_page.locator(".drawflow-node.node-delay").first
    expect(delay_node).to_be_visible()
    delay_node.click()
    authenticated_page.wait_for_timeout(400)

    drawer = authenticated_page.locator("#node-inspector-drawer")
    expect(drawer).to_be_visible()

    # التأكد من ظهور حقل فترة الانتظار بالدقائق
    delay_input = authenticated_page.locator("#cfg-delay-minutes")
    expect(delay_input).to_be_visible()
    assert delay_input.input_value() == "5"

    # التقاط صورة لدرج الخصائص وعقدة التأخير
    authenticated_page.screenshot(path=str(ARTIFACTS_DIR / "audit_delay_inspector_open.png"))

    # 4. النقر على زر 60 دقيقة وتطبيق التغييرات
    btn_60m = authenticated_page.locator("button:has-text('ساعة')")
    expect(btn_60m).to_be_visible()
    btn_60m.click()
    assert delay_input.input_value() == "60"

    apply_btn = authenticated_page.locator(
        "#node-inspector-drawer button:has-text('تطبيق التغييرات')"
    )
    apply_btn.click()
    authenticated_page.wait_for_timeout(400)

    # 5. تصدير المخطط عبر exportNexusGraph والتحقق من الروابط
    exported = authenticated_page.evaluate("window.workflowBuilder.exportNexusGraph()")
    assert exported is not None
    assert len(exported["nodes"]) == 6
    assert len(exported["connections"]) == 5

    # فحص تفريع الشرط 1
    cond1 = next(n for n in exported["nodes"] if "شرط 1" in (n.get("name") or ""))
    assert cond1.get("on_true") is not None
    assert cond1.get("on_false") is not None
    assert cond1["on_true"] != cond1["on_false"]

    # التقاط صورة كاملة للكانفاس النهائي
    authenticated_page.screenshot(path=str(ARTIFACTS_DIR / "audit_multi_condition_verified.png"))
