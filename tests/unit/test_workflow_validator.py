from nexuscrm.modules.workflows.validator import WorkflowGraphValidator


def test_validator_valid_linear_workflow():
    """اختبار مسار خطي سليم من المشغل إلى الإجراء."""
    graph = {
        "nodes": [
            {"id": "node_1", "type": "trigger", "name": "بداية", "next": "node_2"},
            {"id": "node_2", "type": "action", "name": "إرسال بريد", "next": "node_3"},
            {"id": "node_3", "type": "delay", "name": "انتظار يوم", "next": None},
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(graph)
    assert is_valid is True
    assert len(errors) == 0


def test_validator_valid_branching_workflow():
    """اختبار مسار سليم يحتوي على تفريع شرطي إلى عقدتين مختلفتين."""
    graph = {
        "nodes": [
            {"id": "node_1", "type": "trigger", "name": "بداية", "next": "node_cond"},
            {
                "id": "node_cond",
                "type": "condition",
                "name": "فحص العميل",
                "on_true": "node_vip",
                "on_false": "node_regular",
            },
            {"id": "node_vip", "type": "action", "name": "إشعار VIP", "next": None},
            {"id": "node_regular", "type": "action", "name": "إشعار عادي", "next": None},
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(graph)
    assert is_valid is True
    assert len(errors) == 0


def test_validator_empty_and_invalid_structures():
    """اختبار المخططات الفارغة أو غير المتوافقة هيكلياً."""
    assert WorkflowGraphValidator.validate(None)[0] is False
    assert WorkflowGraphValidator.validate({})[0] is False
    assert WorkflowGraphValidator.validate({"nodes": []})[0] is False


def test_validator_condition_true_and_false_pointing_to_same_target():
    """اختبار الحالة المكتشفة: منع ربط طرفي الشرط (صحيح وخاطئ) بنفس العقدة."""
    graph = {
        "nodes": [
            {"id": "node_1", "type": "trigger", "name": "بداية", "next": "node_cond"},
            {
                "id": "node_cond",
                "type": "condition",
                "name": "شرط",
                "on_true": "node_action",
                "on_false": "node_action",  # خطأ عبثي!
            },
            {"id": "node_action", "type": "action", "name": "إجراء", "next": None},
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(graph)
    assert is_valid is False
    assert any("لا يمكن ربط فرع الإيجاب" in err for err in errors)


def test_validator_cycle_detection():
    """اختبار كشف الحلقات التكرارية اللانهائية (A -> B -> A)."""
    graph = {
        "nodes": [
            {"id": "node_1", "type": "trigger", "name": "بداية", "next": "node_2"},
            {"id": "node_2", "type": "action", "name": "إجراء 1", "next": "node_3"},
            {"id": "node_3", "type": "action", "name": "إجراء 2", "next": "node_2"},  # حلقة!
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(graph)
    assert is_valid is False
    assert any("اكتشاف حلقة تكرارية لانهائية" in err for err in errors)


def test_validator_self_loop():
    """اختبار منع ربط العقدة بنفسها مباشرة."""
    graph = {
        "nodes": [
            {"id": "node_1", "type": "trigger", "name": "بداية", "next": "node_2"},
            {"id": "node_2", "type": "action", "name": "إجراء ذاتي", "next": "node_2"},
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(graph)
    assert is_valid is False
    assert any("موصولة بنفسها" in err for err in errors)


def test_validator_multiple_triggers():
    """اختبار منع وجود أكثر من عقدة بداية مشغلة واحدة."""
    graph = {
        "nodes": [
            {"id": "node_t1", "type": "trigger", "name": "مشغل 1", "next": "node_action"},
            {"id": "node_t2", "type": "trigger", "name": "مشغل 2", "next": "node_action"},
            {"id": "node_action", "type": "action", "name": "إجراء", "next": None},
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(graph)
    assert is_valid is False
    assert any("لا يمكن أن يحتوي المسار على أكثر من مشغل واحد" in err for err in errors)


def test_validator_incoming_to_trigger():
    """اختبار منع اتصال أي عقدة بعقدة المشغل الأولية."""
    graph = {
        "nodes": [
            {"id": "node_1", "type": "trigger", "name": "بداية", "next": "node_2"},
            {"id": "node_2", "type": "action", "name": "إجراء", "next": "node_1"},
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(graph)
    assert is_valid is False
    assert any("عقدة البداية المشغلة" in err for err in errors)


def test_validator_unreachable_orphan_nodes():
    """اختبار اكتشاف العقد المعلقة التائهة غير المتصلة بالمسار."""
    graph = {
        "nodes": [
            {"id": "node_1", "type": "trigger", "name": "بداية", "next": "node_2"},
            {"id": "node_2", "type": "action", "name": "إجراء", "next": None},
            {"id": "orphan_node", "type": "action", "name": "عقدة تائهة", "next": None},
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(graph)
    assert is_valid is False
    assert any("توجد عقد غير متصلة بالمسار الرئيسي" in err for err in errors)
    assert any("orphan_node" in err for err in errors)


def test_validator_invalid_target_id():
    """اختبار الإشارة إلى عقدة هدف غير موجودة في المخطط."""
    graph = {
        "nodes": [
            {"id": "node_1", "type": "trigger", "name": "بداية", "next": "non_existent_node"},
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(graph)
    assert is_valid is False
    assert any("غير موجودة" in err for err in errors)


def test_validator_duplicate_node_ids():
    """اختبار منع تكرار معرفات العقد داخل نفس المخطط."""
    graph = {
        "nodes": [
            {"id": "node_1", "type": "trigger", "name": "بداية", "next": "node_2"},
            {"id": "node_2", "type": "action", "name": "إجراء 1", "next": None},
            {"id": "node_2", "type": "action", "name": "إجراء مكرر المعرف", "next": None},
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(graph)
    assert is_valid is False
    assert any("تكرار في معرف العقدة" in err for err in errors)


def test_validator_invalid_node_type():
    """اختبار رفض أنواع العقد غير المعتمدة."""
    graph = {
        "nodes": [
            {"id": "node_1", "type": "trigger", "name": "بداية", "next": "node_bad"},
            {"id": "node_bad", "type": "unknown_ai_magic", "name": "عقدة غير شرعية", "next": None},
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(graph)
    assert is_valid is False
    assert any("غير معتمد" in err for err in errors)


def test_validator_missing_node_id():
    """اختبار رفض العقد التي تفتقر لمعرف id."""
    graph = {
        "nodes": [
            {"type": "trigger", "name": "بداية بدون معرف"},
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(graph)
    assert is_valid is False
    assert any("تفتقر إلى معرف فريد" in err for err in errors)


def test_validator_indirect_multi_hop_cycle():
    """اختبار كشف الحلقات التكرارية غير المباشرة متعددة القفزات (A -> B -> C -> D -> B)."""
    graph = {
        "nodes": [
            {"id": "node_a", "type": "trigger", "name": "بداية", "next": "node_b"},
            {"id": "node_b", "type": "action", "name": "خطوة ب", "next": "node_c"},
            {"id": "node_c", "type": "delay", "name": "انتظار ج", "next": "node_d"},
            {
                "id": "node_d",
                "type": "action",
                "name": "خطوة د",
                "next": "node_b",
            },  # دوران يعود إلى B!
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(graph)
    assert is_valid is False
    assert any("اكتشاف حلقة تكرارية لانهائية" in err for err in errors)
    assert any("node_b ➔ node_c ➔ node_d ➔ node_b" in err for err in errors)


def test_validator_condition_missing_targets():
    """اختبار رفض عقد الشرط التي تشير إلى أهداف غير موجودة في كلا الفرعين."""
    graph = {
        "nodes": [
            {"id": "node_1", "type": "trigger", "name": "بداية", "next": "node_cond"},
            {
                "id": "node_cond",
                "type": "condition",
                "name": "شرط",
                "on_true": "ghost_true_node",
                "on_false": "ghost_false_node",
            },
        ]
    }
    is_valid, errors = WorkflowGraphValidator.validate(graph)
    assert is_valid is False
    assert any("ترتبط بعقدة غير موجودة في فرع (صحيح)" in err for err in errors)
    assert any("ترتبط بعقدة غير موجودة في فرع (خاطئ)" in err for err in errors)
