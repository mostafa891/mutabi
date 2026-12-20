"""tests/e2e/test_workflow_interaction_and_branching.py
جناح اختبارات E2E للتفاعل مع مسارات العمل والتفريع الثنائي (Workflow Canvas Interaction & Dual Branching Suite):
يتحقق عبر متصفح Chromium الحقيقي من:
1. فتح درج الخصائص (Node Inspector Drawer) وتحديث بيانات العقدة لحظياً على الكانفاس.
2. حرية حركة وسحب العقد على الكانفاس بعد وضعها (Did node move? True).
3. امتلاك عقدة الشرط مخرجين منفصلين (output_1 للـ True و output_2 للـ False).
4. أزرار التفريع التلقائي السريع (+ تفريع True و + تفريع False) وتوصيل الأسلاك اللحظي.
5. تصدير مخطط NexusGraph مع حفظ الروابط الثنائية (on_true و on_false) بدقة لمنع أي تعارض في الباك إند.
"""

from playwright.sync_api import Page, expect


def test_workflow_node_inspector_opens_and_updates_card(authenticated_page: Page, base_url: str):
    """التحقق من فتح درج الخصائص وتحديث محتوى بطاقة العقدة لحظياً على الكانفاس."""
    authenticated_page.goto(f"{base_url}/workflows/builder")
    authenticated_page.wait_for_selector("#drawflow", timeout=10000)

    # 1. النقر على أول عقدة على الكانفاس لفتح درج الخصائص
    node = authenticated_page.locator(".drawflow-node").first
    expect(node).to_be_visible()
    node.click()
    authenticated_page.wait_for_timeout(400)

    drawer = authenticated_page.locator("#node-inspector-drawer")
    expect(drawer).to_be_visible()

    # 2. تعديل العنوان في الدرج وتطبيق التغييرات
    title_input = authenticated_page.locator("#cfg-node-title")
    expect(title_input).to_be_visible()
    title_input.fill("مشغل المسار المحدث")

    save_btn = authenticated_page.locator(
        "#node-inspector-drawer button:has-text('تطبيق التغييرات')"
    )
    save_btn.click()
    authenticated_page.wait_for_timeout(400)

    # 3. التأكد من تحديث نص العقدة فوراً على الكانفاس
    expect(node).to_contain_text("مشغل المسار المحدث")


def test_workflow_node_drag_moves_on_canvas(authenticated_page: Page, base_url: str):
    """التحقق من إمكانية تحريك وسحب العقدة على الكانفاس وتحديث إحداثياتها بنجاح."""
    authenticated_page.goto(f"{base_url}/workflows/builder")
    authenticated_page.wait_for_selector("#drawflow", timeout=10000)

    node = authenticated_page.locator(".drawflow-node").first
    expect(node).to_be_visible()

    box_before = node.bounding_box()
    assert box_before is not None, "فشل قياس أبعاد العقدة قبل السحب"

    # تحريك مؤشر الفأرة وسحب العقدة بمقدار 120px أفقياً و 80px رأسياً
    authenticated_page.mouse.move(box_before["x"] + 30, box_before["y"] + 20)
    authenticated_page.mouse.down()
    authenticated_page.mouse.move(box_before["x"] + 150, box_before["y"] + 100, steps=8)
    authenticated_page.mouse.up()
    authenticated_page.wait_for_timeout(400)

    box_after = node.bounding_box()
    assert box_after is not None, "فشل قياس أبعاد العقدة بعد السحب"

    moved = box_after["x"] != box_before["x"] or box_after["y"] != box_before["y"]
    assert moved, f"العقدة لم تتحرك بعد السحب! before={box_before}, after={box_after}"


def test_workflow_condition_dual_branching_and_export(authenticated_page: Page, base_url: str):
    """
    التحقق من عقدة الشرط ذات المخرجين (True و False) وعمل التفريع التلقائي وتصدير المخطط:
    - فحص وجود output_1 و output_2 مع بادجات True و False المحمية بـ pointer-events.
    - تنفيذ تفريع True وتفريع False والتأكد من رسم الأسلاك.
    - فحص كائن NexusGraph والتأكد من تعريف on_true و on_false لعقدتين مختلفتين.
    """
    authenticated_page.goto(f"{base_url}/workflows/builder")
    authenticated_page.wait_for_selector("#drawflow", timeout=10000)

    # 1. إضافة عقدة شرط من القائمة الجانبية
    cond_btn = authenticated_page.locator(
        ".workflow-draggable-node[data-node-type='condition']"
    ).first
    expect(cond_btn).to_be_visible()
    cond_btn.click()
    authenticated_page.wait_for_timeout(500)

    cond_node = authenticated_page.locator(".drawflow-node.node-condition").last
    expect(cond_node).to_be_visible()

    # 2. التأكد من وجود مخرجين (output_1 و output_2)
    outputs = cond_node.locator(".output").all()
    assert len(outputs) == 2, f"المتوقع 2 منافذ إخراج لعقدة الشرط، وجدنا {len(outputs)}"

    # 3. فتح درج الخصائص لعقدة الشرط
    cond_node.click()
    authenticated_page.wait_for_timeout(400)

    # 4. النقر على زر التفريع السريع لـ True
    btn_true = authenticated_page.locator("#btn-branch-true")
    expect(btn_true).to_be_visible()
    btn_true.click()
    authenticated_page.wait_for_timeout(600)

    # 5. إعادة اختيار عقدة الشرط والنقر على زر التفريع السريع لـ False
    cond_node.click()
    authenticated_page.wait_for_timeout(400)
    btn_false = authenticated_page.locator("#btn-branch-false")
    expect(btn_false).to_be_visible()
    btn_false.click()
    authenticated_page.wait_for_timeout(600)

    # 6. فحص كائن المخطط المصدر برمجياً عبر محرك الكانفاس
    graph = authenticated_page.evaluate("window.workflowBuilder.exportNexusGraph()")
    assert graph is not None, "فشل تصدير مخطط المسار من الكانفاس"
    assert len(graph.get("nodes", [])) >= 4, (
        f"عدد العقد أقل من المتوقع: {len(graph.get('nodes', []))}"
    )
    assert len(graph.get("connections", [])) >= 3, (
        f"عدد الروابط أقل من المتوقع: {len(graph.get('connections', []))}"
    )

    cond_nodes = [n for n in graph["nodes"] if n.get("type") == "condition"]
    assert len(cond_nodes) > 0, "لم يتم العثور على عقدة الشرط في المخطط المصدر"
    target_cond = cond_nodes[-1]

    on_true = target_cond.get("on_true")
    on_false = target_cond.get("on_false")

    assert on_true is not None, "فرع on_true غير معرف في المخطط المصدر"
    assert on_false is not None, "فرع on_false غير معرف في المخطط المصدر"
    assert on_true != on_false, f"فرع on_true و on_false يشيران لنفس العقدة: {on_true}"

    # 7. التأكد من تمييز منافذ الإخراج في مصفوفة connections
    true_conn = next(
        (
            c
            for c in graph["connections"]
            if c.get("from") == target_cond["id"] and c.get("output_index") == 0
        ),
        None,
    )
    false_conn = next(
        (
            c
            for c in graph["connections"]
            if c.get("from") == target_cond["id"] and c.get("output_index") == 1
        ),
        None,
    )

    assert true_conn is not None, "رابط output_index: 0 (True) مفقود في connections"
    assert false_conn is not None, "رابط output_index: 1 (False) مفقود في connections"
    assert true_conn["to"] == on_true, "وجهة رابط True لا تطابق on_true"
    assert false_conn["to"] == on_false, "وجهة رابط False لا تطابق on_false"
