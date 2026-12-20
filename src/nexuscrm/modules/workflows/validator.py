"""
NexusCRM Workflow Graph DAG Validator.
Validates directed acyclic graphs (DAGs) for workflow structural and logical integrity before database persistence.
"""

from typing import Any


class WorkflowGraphValidator:
    """Topological and logical integrity validator for workflow graphs."""

    VALID_NODE_TYPES = {"trigger", "action", "condition", "delay"}

    @classmethod
    def validate(cls, graph: dict[str, Any] | None) -> tuple[bool, list[str]]:
        """
        Validate the entire graph and return (is_valid, errors).
        If the errors list is empty, the graph is valid.
        """
        errors: list[str] = []

        if not graph or not isinstance(graph, dict):
            return False, ["مخطط مسار العمل غير صالح أو فارغ."]

        nodes = graph.get("nodes")
        if nodes is None or not isinstance(nodes, list):
            return False, ["حقل العقد (nodes) غير موجود أو ليس قائمة صالحة."]

        if len(nodes) == 0:
            return False, ["يجب أن يحتوي مسار العمل على عقدة مشغل (Trigger) واحدة على الأقل."]

        # 1. التحقق من تفرد المعرفات وصحة أنواع العقد
        node_ids: set[str] = set()
        node_map: dict[str, dict[str, Any]] = {}
        trigger_nodes: list[dict[str, Any]] = []

        for idx, node in enumerate(nodes):
            if not isinstance(node, dict):
                errors.append(f"العقدة رقم {idx + 1} ليست كائناً صالحاً.")
                continue

            nid = str(node.get("id", "")).strip()
            if not nid:
                errors.append(f"العقدة رقم {idx + 1} تفتقر إلى معرف فريد (id).")
                continue

            if nid in node_ids:
                errors.append(f"تكرار في معرف العقدة: المعرف '{nid}' مستخدم أكثر من مرة.")
            node_ids.add(nid)
            node_map[nid] = node

            ntype = str(node.get("type", "")).strip()
            if ntype not in cls.VALID_NODE_TYPES:
                errors.append(
                    f"نوع العقدة '{nid}' ({ntype}) غير معتمد. الأنواع المسموحة: {', '.join(sorted(cls.VALID_NODE_TYPES))}."
                )

            if ntype == "trigger":
                trigger_nodes.append(node)

        # 2. التحقق من وجود مشغل واحد فقط
        if len(trigger_nodes) == 0:
            errors.append("يجب أن يحتوي المسار على عقدة مشغل بداية (Trigger) واحدة.")
        elif len(trigger_nodes) > 1:
            trigger_ids = [str(t.get("id")) for t in trigger_nodes]
            errors.append(
                f"لا يمكن أن يحتوي المسار على أكثر من مشغل واحد. المشغلات الموجودة: {', '.join(trigger_ids)}."
            )

        # 3. التحقق من سلامة التوصيلات والروابط
        adjacency_list: dict[str, list[str]] = {nid: [] for nid in node_ids}
        incoming_counts: dict[str, int] = dict.fromkeys(node_ids, 0)

        for nid, node in node_map.items():
            ntype = str(node.get("type", "")).strip()
            next_id = str(node.get("next")).strip() if node.get("next") else None
            on_true = str(node.get("on_true")).strip() if node.get("on_true") else None
            on_false = str(node.get("on_false")).strip() if node.get("on_false") else None

            # منع التوصيل الذاتي
            if next_id == nid or on_true == nid or on_false == nid:
                errors.append(f"العقدة '{nid}' موصولة بنفسها (Self-Loop)، وهذا غير مسموح.")

            # فحص عقدة الشرط (Condition Node)
            if ntype == "condition":
                if on_true and on_false and on_true == on_false:
                    errors.append(
                        f"في عقدة الشرط '{nid}': لا يمكن ربط فرع الإيجاب (صحيح) وفرع السلب (خاطئ) بنفس العقدة المستهدفة '{on_true}'."
                    )

                targets = []
                if on_true:
                    if on_true not in node_ids:
                        errors.append(
                            f"العقدة '{nid}' ترتبط بعقدة غير موجودة في فرع (صحيح): '{on_true}'."
                        )
                    else:
                        targets.append(on_true)

                if on_false:
                    if on_false not in node_ids:
                        errors.append(
                            f"العقدة '{nid}' ترتبط بعقدة غير موجودة في فرع (خاطئ): '{on_false}'."
                        )
                    else:
                        targets.append(on_false)

                for t in targets:
                    adjacency_list[nid].append(t)
                    incoming_counts[t] += 1

            # فحص العقد التسلسلية (Trigger / Action / Delay)
            else:
                if next_id:
                    if next_id not in node_ids:
                        errors.append(f"العقدة '{nid}' ترتبط بعقدة تالية غير موجودة: '{next_id}'.")
                    else:
                        adjacency_list[nid].append(next_id)
                        incoming_counts[next_id] += 1

        # منع أي اتصال وارد لعقدة المشغل (Trigger Node cannot have incoming links)
        if trigger_nodes:
            main_trigger_id = str(trigger_nodes[0].get("id"))
            if incoming_counts.get(main_trigger_id, 0) > 0:
                errors.append(
                    f"عقدة البداية المشغلة '{main_trigger_id}' لا يمكن أن تتلقى أي اتصالات واردة من عقد أخرى."
                )

        # 4. كشف الحلقات التكرارية (Cycle Detection using DFS)
        # نستخدم خوارزمية البحث في العمق ذات الثلاث حالات (White=0, Gray=1, Black=2)
        WHITE, GRAY, BLACK = 0, 1, 2
        visit_state = dict.fromkeys(node_ids, WHITE)
        path_stack: list[str] = []
        cycles_found: list[list[str]] = []

        def dfs(current: str):
            visit_state[current] = GRAY
            path_stack.append(current)

            for neighbor in adjacency_list.get(current, []):
                if visit_state[neighbor] == GRAY:
                    # اكتشاف حلقة دائرية مغلقة
                    cycle_start_idx = path_stack.index(neighbor)
                    cycle_path = path_stack[cycle_start_idx:] + [neighbor]
                    cycles_found.append(cycle_path)
                elif visit_state[neighbor] == WHITE:
                    dfs(neighbor)

            path_stack.pop()
            visit_state[current] = BLACK

        for nid in sorted(node_ids):
            if visit_state[nid] == WHITE:
                dfs(nid)

        if cycles_found:
            for cycle in cycles_found:
                cycle_str = " ➔ ".join(cycle)
                errors.append(f"اكتشاف حلقة تكرارية لانهائية ممنوعة (Cycle Detected): {cycle_str}.")

        # 5. فحص العقد المعلقة وغير القابلة للوصول (Isolated / Unreachable Nodes)
        # التحقق من أن جميع العقد يمكن الوصول إليها انطلاقاً من عقدة المشغل الوحيدة
        if len(trigger_nodes) == 1:
            main_trigger_id = str(trigger_nodes[0].get("id"))
            reachable: set[str] = set()
            queue = [main_trigger_id]

            while queue:
                curr = queue.pop(0)
                if curr not in reachable:
                    reachable.add(curr)
                    for nxt in adjacency_list.get(curr, []):
                        if nxt not in reachable:
                            queue.append(nxt)

            unreachable = node_ids - reachable
            if unreachable:
                sorted_unreachable = sorted(unreachable)
                errors.append(
                    f"توجد عقد غير متصلة بالمسار الرئيسي وغير قابلة للوصول: {', '.join(sorted_unreachable)}."
                )

        return len(errors) == 0, errors
