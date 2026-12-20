"""اختبارات الوحدة لمحرك تنفيذ مسارات العمل والتحويل الطوبولوجي وتأمين المتغيرات."""

from nexuscrm.modules.workflows.engine import (
    WorkflowExecutionEngine,
    evaluate_condition,
    get_nested_value,
    interpolate_context,
    normalize_workflow_graph,
)
from nexuscrm.modules.workflows.service import WorkflowEngineService


def test_get_nested_value_security_and_traversal():
    """التحقق من استخراج القيم المتداخلة ومنع ثغرات SSTI واستدعاء الكائنات الداخلية."""
    data = {
        "contact": {
            "name": "سارة أحمد",
            "email": "sara@example.com",
            "metadata": {"vip_score": 95},
        },
        "_private_secret": "hacked",
    }

    # 1. استخراج سليم
    assert get_nested_value(data, "contact.name") == "سارة أحمد"
    assert get_nested_value(data, "contact.metadata.vip_score") == 95

    # 2. حماية أمنية: حظر الوصول للسمات المحمية والخاصة
    assert get_nested_value(data, "_private_secret") is None
    assert get_nested_value(data, "contact.__class__") is None
    assert get_nested_value(data, "__mro__") is None

    # 3. عدم وجود المفتاح
    assert get_nested_value(data, "contact.phone") is None


def test_interpolate_context_sanitization():
    """التحقق من تعويض المتغيرات والتعقيم ضد حقن الأكواد."""
    context = {
        "contact": {"name": "أحمد", "stage": "qualified"},
        "deal": {"value": 5000},
    }

    # تعويض سليم
    text = "مرحباً {{contact.name}}، صفقتك بقيمة {{deal.value}} ر.س أصبحت {{contact.stage}}."
    result = interpolate_context(text, context)
    assert result == "مرحباً أحمد، صفقتك بقيمة 5000 ر.س أصبحت qualified."

    # محاولة حقن غير آمنة
    malicious = "{{contact.__class__.__bases__}} {{alert('xss')}}"
    sanitized = interpolate_context(malicious, context)
    assert "__class__" not in sanitized
    assert "alert" not in sanitized


def test_evaluate_condition_comprehensive():
    """التحقق من كافة العمليات المنطقية للشروط."""
    ctx = {
        "score": 80,
        "status": "active",
        "tags": ["enterprise", "saas"],
        "empty_field": "",
        "none_field": None,
    }

    # مقارنات رقمية
    assert evaluate_condition({"field": "score", "operator": "gt", "value": 70}, ctx) is True
    assert evaluate_condition({"field": "score", "operator": ">=", "value": 80}, ctx) is True
    assert evaluate_condition({"field": "score", "operator": "lt", "value": 90}, ctx) is True
    assert evaluate_condition({"field": "score", "operator": "<=", "value": 80}, ctx) is True
    assert evaluate_condition({"field": "score", "operator": "gt", "value": 100}, ctx) is False

    # مقارنات نصية ومساواة
    assert (
        evaluate_condition({"field": "status", "operator": "equals", "value": "active"}, ctx)
        is True
    )
    assert (
        evaluate_condition({"field": "status", "operator": "!=", "value": "dormant"}, ctx) is True
    )

    # قوائم وتضمين
    assert (
        evaluate_condition({"field": "tags", "operator": "contains", "value": "saas"}, ctx) is True
    )
    assert (
        evaluate_condition({"field": "tags", "operator": "not_contains", "value": "retail"}, ctx)
        is True
    )
    assert (
        evaluate_condition(
            {"field": "status", "operator": "in_list", "value": ["active", "pending"]}, ctx
        )
        is True
    )
    assert (
        evaluate_condition(
            {"field": "status", "operator": "not_in_list", "value": "blocked,dormant"}, ctx
        )
        is True
    )

    # فحص الفراغ
    assert evaluate_condition({"field": "empty_field", "operator": "is_empty"}, ctx) is True
    assert evaluate_condition({"field": "none_field", "operator": "is_empty"}, ctx) is True
    assert evaluate_condition({"field": "status", "operator": "is_not_empty"}, ctx) is True


def test_normalize_workflow_graph_drawflow_conversion():
    """التحقق من تحويل مخطط Drawflow الخام إلى صيغة المخطط المعياري لنظام NexusCRM."""
    raw_drawflow = {
        "drawflow": {
            "Home": {
                "data": {
                    "1": {
                        "id": 1,
                        "name": "trigger",
                        "data": {"action": "contact.created"},
                        "outputs": {
                            "output_1": {"connections": [{"node": "2", "input": "input_1"}]}
                        },
                    },
                    "2": {
                        "id": 2,
                        "name": "node-condition",
                        "data": {"field": "score", "operator": ">=", "value": 50},
                        "outputs": {
                            "output_1": {"connections": [{"node": "3", "input": "input_1"}]},
                            "output_2": {"connections": [{"node": "4", "input": "input_1"}]},
                        },
                    },
                    "3": {
                        "id": 3,
                        "name": "action",
                        "data": {"action": "send_email"},
                        "outputs": {},
                    },
                    "4": {
                        "id": 4,
                        "name": "action",
                        "data": {"action": "send_whatsapp"},
                        "outputs": {},
                    },
                }
            }
        }
    }

    normalized = normalize_workflow_graph(raw_drawflow)
    assert "nodes" in normalized
    assert "connections" in normalized
    assert len(normalized["nodes"]) == 4
    assert len(normalized["connections"]) == 3

    # التحقق من نوع العقد
    types = {n["id"]: n["type"] for n in normalized["nodes"]}
    assert types["1"] == "trigger"
    assert types["2"] == "condition"
    assert types["3"] == "action"
    assert types["4"] == "action"


def test_workflow_infinite_loop_trigger_depth_guard():
    """التحقق من حظر الحلقات التكرارية العابرة للمسارات لمنع الاستدعاءات الدائرية المتتالية."""
    # حدث أصلي قادم من موظف أو طلب API خارجي
    external_context = {"source": "web_form", "_trigger_depth": 0}
    assert (
        WorkflowEngineService.can_trigger_event("contact.stage_changed", external_context) is True
    )

    # حدث قادم من مسار عمل آخر (_workflow_origin)
    internal_workflow_context = {"source": "workflow_action", "_workflow_origin": True}
    assert (
        WorkflowEngineService.can_trigger_event("contact.stage_changed", internal_workflow_context)
        is False
    )

    # حدث تجاوز عمق الإطلاق المسموح (_trigger_depth >= 1)
    deep_trigger_context = {"_trigger_depth": 2}
    assert WorkflowEngineService.can_trigger_event("deal.won", deep_trigger_context) is False


def test_resolve_next_node_id_branching():
    """التحقق من دقة توجيه مسار العقد التالية بحسب نوع الفرع (true, false, default)."""
    node = {
        "id": "cond_1",
        "type": "condition",
        "on_true": "action_yes",
        "on_false": "action_no",
        "next": "action_default",
    }
    graph = {"nodes": [node], "connections": []}

    assert WorkflowExecutionEngine.resolve_next_node_id(node, graph, branch="true") == "action_yes"
    assert WorkflowExecutionEngine.resolve_next_node_id(node, graph, branch="false") == "action_no"
    assert (
        WorkflowExecutionEngine.resolve_next_node_id(node, graph, branch="default")
        == "action_default"
    )
