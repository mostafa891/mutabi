"""
NexusCRM — Workflow Security and Graph Validation Engine.
Protects workflows against SSRF vulnerabilities and enforces directed acyclic graph (DAG) integrity.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, status

from nexuscrm.core.security import is_safe_webhook_url


def validate_webhook_url_ssrf_safe(url: str) -> None:
    """Strictly validate a webhook URL and block internal networks or loopback addresses (SSRF guard)."""
    is_safe, reason = is_safe_webhook_url(url)
    if not is_safe:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"الرابط غير آمن ومحظور لمنع هجمات الـ SSRF: {reason}",
        )


def validate_dag_cycles_and_reachability(  # noqa: C901
    nodes: dict[str, dict[str, Any]] | list[dict[str, Any]],
    adj: dict[str, list[str]] | None = None,
) -> list[str]:
    """
    Validate a directed acyclic graph (DAG) for infinite cycles and isolated/unreachable nodes.
    Returns a list of detected validation errors, if any.
    """
    errors: list[str] = []

    # تطبيع العقد واستخراج المعرفات
    node_ids: set[str] = set()
    node_map: dict[str, dict[str, Any]] = {}
    triggers: list[str] = []

    if isinstance(nodes, dict):
        for nid, ninfo in nodes.items():
            node_ids.add(nid)
            node_map[nid] = ninfo
            if isinstance(ninfo, dict) and ninfo.get("type") == "trigger":
                triggers.append(nid)
    elif isinstance(nodes, list):
        for ninfo in nodes:
            if isinstance(ninfo, dict):
                nid = str(ninfo.get("id"))
                node_ids.add(nid)
                node_map[nid] = ninfo
                if ninfo.get("type") == "trigger":
                    triggers.append(nid)

    # بناء قائمة التجاور
    adjacency: dict[str, list[str]] = {}
    if adj is not None:
        adjacency = {k: list(v) for k, v in adj.items()}
    else:
        for nid, ninfo in node_map.items():
            adjacency[nid] = []
            if ninfo.get("next"):
                adjacency[nid].append(str(ninfo["next"]))
            if ninfo.get("on_true"):
                adjacency[nid].append(str(ninfo["on_true"]))
            if ninfo.get("on_false"):
                adjacency[nid].append(str(ninfo["on_false"]))

    # 1. كشف الحلقات التكرارية (Cycle detection using 3-color DFS)
    WHITE, GRAY, BLACK = 0, 1, 2
    state = dict.fromkeys(node_ids, WHITE)
    path_stack: list[str] = []
    cycles: list[list[str]] = []

    def dfs(u: str):
        state[u] = GRAY
        path_stack.append(u)
        for v in adjacency.get(u, []):
            if v in state:
                if state[v] == GRAY:
                    idx = path_stack.index(v)
                    cycles.append(path_stack[idx:] + [v])
                elif state[v] == WHITE:
                    dfs(v)
        path_stack.pop()
        state[u] = BLACK

    for nid in sorted(node_ids):
        if state[nid] == WHITE:
            dfs(nid)

    if cycles:
        for c in cycles:
            errors.append(f"اكتشاف حلقة تكرارية لانهائية ممنوعة (Cycle Detected): {' ➔ '.join(c)}.")

    # 2. فحص العقد المعزولة وغير القابلة للوصول انطلاقاً من المشغل
    if len(triggers) == 1:
        start_trigger = triggers[0]
        reachable: set[str] = set()
        queue = [start_trigger]
        while queue:
            curr = queue.pop(0)
            if curr not in reachable:
                reachable.add(curr)
                for nxt in adjacency.get(curr, []):
                    if nxt not in reachable:
                        queue.append(nxt)
        unreachable = node_ids - reachable
        if unreachable:
            sorted_un = sorted(unreachable)
            errors.append(
                f"توجد عقد معزولة غير متصلة بالمسار الرئيسي وغير قابلة للوصول: {', '.join(sorted_un)}."
            )
    elif len(triggers) == 0:
        errors.append("يجب أن يحتوي المسار على عقدة مشغل بداية (Trigger) واحدة.")
    else:
        errors.append("لا يمكن أن يحتوي المسار على أكثر من مشغل واحد.")

    return errors
