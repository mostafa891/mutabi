import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import is_in_nested_transaction
from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.modules.interactions.models import Interaction, InteractionChannel
from nexuscrm.modules.tickets.models import TicketPriority
from nexuscrm.modules.workflows.models import (
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowStepStatus,
)
from nexuscrm.modules.workflows.repository import workflow_repository

logger = logging.getLogger(__name__)


def get_nested_value(data: dict[str, Any], path: str) -> Any:
    """
    Extract a nested value from a dict or object using a dotted path (e.g., 'contact.stage' or 'cart.total').
    Hardened against SSTI / object traversal attacks:
    - Blocks any path segment starting with an underscore ('_') such as '__class__', '__mro__', or '_sa_instance_state'.
    - Blocks callable attributes and methods.
    - Supports latest webhook output aliases such as 'last_webhook.status', 'last_webhook.body.id', or 'webhook.status'.
    """
    if path.startswith("webhook.") and "last_webhook" in data:
        path = "last_webhook." + path.split(".", 1)[1]

    keys = path.split(".")
    current: Any = data
    for k in keys:
        clean_k = k.strip()
        if not clean_k or clean_k.startswith("_"):
            return None

        if isinstance(current, dict):
            current = current.get(clean_k)
        elif hasattr(current, clean_k):
            current = getattr(current, clean_k)
        else:
            return None

        if current is None or callable(current):
            break

    if current is None and isinstance(data, dict):
        if path.startswith("contact."):
            root_k = path.split(".", 1)[1]
            current = data.get(root_k)
        elif path.startswith("deal."):
            root_k = path.split(".", 1)[1]
            deal_aliases = {
                "id": "deal_id",
                "value": "deal_value",
                "stage": "deal_stage",
                "title": "deal_title",
            }
            current = data.get(root_k)
            if current is None and root_k in deal_aliases:
                current = data.get(deal_aliases[root_k])
        elif path.startswith("ticket."):
            root_k = path.split(".", 1)[1]
            ticket_aliases = {"id": "ticket_id", "title": "subject"}
            current = data.get(ticket_aliases.get(root_k, root_k))
        elif path.startswith("agent."):
            root_k = path.split(".", 1)[1]
            if root_k == "name":
                current = (
                    data.get("agent_name")
                    or data.get("assigned_to_name")
                    or data.get("assignee_name")
                )
            else:
                current = data.get(f"agent_{root_k}") or data.get(root_k)
        elif isinstance(data.get("contact"), dict):
            current = data["contact"].get(path)

    return current if not callable(current) else None


def evaluate_condition(config: dict[str, Any], context: dict[str, Any]) -> bool:
    """
    Evaluate an IF/ELSE condition against a context field, operator, and target value.
    Supports: equals, not_equals, gt, gte, lt, lte, contains, not_contains, is_empty, is_not_empty.
    """
    field_path = config.get("field", "")
    operator = str(config.get("operator", "equals")).lower().strip()
    target_value = config.get("value")

    actual_value = get_nested_value(context, field_path)

    # معالجة الشروط الخاصة بالقوائم والفراغ
    if operator in ("is_empty", "empty"):
        return (
            actual_value is None or actual_value == "" or actual_value == [] or actual_value == {}
        )

    if operator in ("is_not_empty", "not_empty"):
        return (
            actual_value is not None
            and actual_value != ""
            and actual_value != []
            and actual_value != {}
        )

    # مقارنات المساواة
    if operator in ("equals", "==", "eq"):
        return str(actual_value).lower() == str(target_value).lower()

    if operator in ("not_equals", "!=", "neq"):
        return str(actual_value).lower() != str(target_value).lower()

    # مقارنات التضمين (Contains)
    if operator == "contains":
        if isinstance(actual_value, list):
            return target_value in actual_value
        return str(target_value).lower() in str(actual_value or "").lower()

    if operator == "not_contains":
        if isinstance(actual_value, list):
            return target_value not in actual_value
        return str(target_value).lower() not in str(actual_value or "").lower()

    # مقارنات القوائم والمجموعات (In List)
    if operator in ("in_list", "in"):
        if isinstance(actual_value, list) and not isinstance(target_value, list):
            return str(target_value or "").strip().lower() in [
                str(x).strip().lower() for x in actual_value
            ]
        if isinstance(target_value, list):
            candidates = [str(x).strip().lower() for x in target_value]
        elif isinstance(target_value, str):
            candidates = [x.strip().lower() for x in target_value.split(",")]
        else:
            candidates = [str(target_value).strip().lower()]
        return str(actual_value or "").strip().lower() in candidates

    if operator in ("not_in_list", "not_in"):
        if isinstance(actual_value, list) and not isinstance(target_value, list):
            return str(target_value or "").strip().lower() not in [
                str(x).strip().lower() for x in actual_value
            ]
        if isinstance(target_value, list):
            candidates = [str(x).strip().lower() for x in target_value]
        elif isinstance(target_value, str):
            candidates = [x.strip().lower() for x in target_value.split(",")]
        else:
            candidates = [str(target_value).strip().lower()]
        return str(actual_value or "").strip().lower() not in candidates

    # مقارنات الأرقام والقيم (Numeric)
    try:
        act_num = float(actual_value)
        tar_num = float(target_value)
        if operator in ("gt", ">"):
            return act_num > tar_num
        if operator in ("gte", ">="):
            return act_num >= tar_num
        if operator in ("lt", "<"):
            return act_num < tar_num
        if operator in ("lte", "<="):
            return act_num <= tar_num
    except (ValueError, TypeError):
        logger.warning(
            "فشل تحويل القيم إلى أرقام للمقارنة: actual=%s, target=%s",
            actual_value,
            target_value,
        )
        return False

    return False


def interpolate_context(template: str, context: dict[str, Any]) -> str:
    """
    Interpolate dynamic context variables inside template strings, e.g.:
    'Hello {{contact.name}}, thanks for reaching out' -> 'Hello Ahmed, thanks for reaching out'.
    """
    if not template or "{{" not in template:
        return template

    def replacer(match: re.Match) -> str:
        var_name = match.group(1).strip()
        # فحص أمني صارم: حظر أي محاولات استدعاء دوال أو وصول لكائنات داخلية أو حقن كود
        if any(ch in var_name for ch in "()[]'\":;\\") or any(
            part.startswith("_") for part in var_name.split(".")
        ):
            return ""
        val = get_nested_value(context, var_name)
        return str(val) if val is not None else ""

    return re.sub(r"\{\{([^}]+)\}\}", replacer, template)


def normalize_workflow_graph(graph: dict[str, Any]) -> dict[str, Any]:
    """
    Automatically convert a raw Drawflow export into the canonical graph format (nodes & connections)
    when passed directly as {"drawflow": {"Home": {"data": ...}}}.
    """
    if not isinstance(graph, dict):
        return {"nodes": [], "connections": []}

    if "nodes" in graph and isinstance(graph["nodes"], list):
        return graph

    if "drawflow" in graph and isinstance(graph["drawflow"], dict):
        data_nodes = graph["drawflow"].get("Home", {}).get("data", {})
        nodes = []
        connections = []

        for node_id, n in data_nodes.items():
            node_type = str(n.get("name") or n.get("class") or n.get("type") or "action")
            clean_type = node_type.replace("node-", "").strip().lower()
            if clean_type not in ("trigger", "condition", "delay", "action"):
                if "trigger" in clean_type:
                    clean_type = "trigger"
                elif "condition" in clean_type:
                    clean_type = "condition"
                elif "delay" in clean_type:
                    clean_type = "delay"
                else:
                    clean_type = "action"

            config = n.get("data") or {}
            node_dict = {
                "id": str(n.get("id") or node_id),
                "type": clean_type,
                "name": str(n.get("name") or clean_type),
                "config": config,
                "data": config,
            }

            outputs = n.get("outputs", {})
            for out_key, out_val in outputs.items():
                out_idx = 0 if out_key == "output_1" else (1 if out_key == "output_2" else 0)
                conns = out_val.get("connections", []) if isinstance(out_val, dict) else []
                for c in conns:
                    target_node = str(c.get("node"))
                    connections.append(
                        {
                            "from": str(node_dict["id"]),
                            "to": target_node,
                            "output_index": out_idx,
                        }
                    )

            nodes.append(node_dict)

        return {"nodes": nodes, "connections": connections}

    return graph


class WorkflowExecutionEngine:
    """
    Workflow execution engine responsible for graph traversal, condition evaluation,
    action execution, durable delays, and recording every step in the audit log.
    """

    MAX_STEPS_GUARD: int = 50  # سقف أمان لمنع الحلقات اللانهائية

    @staticmethod
    def resolve_node_config(node: dict[str, Any]) -> dict[str, Any]:
        """Merge node configuration from both 'data' and 'config' fields for canvas and raw graph compatibility."""
        cfg = {}
        if isinstance(node.get("data"), dict):
            cfg.update(node["data"])
        if isinstance(node.get("config"), dict):
            cfg.update(node["config"])
        return cfg

    @staticmethod
    def resolve_next_node_id(
        node: dict[str, Any],
        graph: dict[str, Any],
        branch: str = "default",
    ) -> str | None:
        """
        Resolve the next node ID from direct node attributes or graph connections.
        Guards against false-branch fallthrough so unconnected condition branches terminate safely.
        """
        node_type = str(node.get("type", "")).lower().strip()
        is_condition = node_type == "condition" or branch in ("true", "false")

        # 1. فحص الحقول المباشرة في العقدة
        if branch == "true" and node.get("on_true"):
            return str(node["on_true"])
        if branch == "false" and node.get("on_false"):
            return str(node["on_false"])
        if branch == "default" and node.get("next"):
            return str(node["next"])

        # 2. فحص شبكة الأسلاك والروابط (Connections Array)
        node_id = str(node.get("id"))
        connections = graph.get("connections", [])
        if isinstance(connections, list):
            for conn in connections:
                if str(conn.get("from")) == node_id:
                    out_idx = conn.get("output_index", 0)
                    if branch == "true" and str(out_idx) in ("0", 0, None):
                        return str(conn.get("to"))
                    elif branch == "false" and str(out_idx) in ("1", 1):
                        return str(conn.get("to"))
                    elif branch == "default" and not is_condition:
                        return str(conn.get("to"))

            # ملاذ أخير: للعقد التسلسلية فقط (Trigger / Action / Delay) وليس لعقد الشروط المنطقية!
            # إذا كانت العقدة شرطاً، لا نأخذ وصلة عشوائية أبداً بل نرجع None لينتهي الفرع غير المتصل بسلام.
            if not is_condition:
                for conn in connections:
                    if str(conn.get("from")) == node_id:
                        return str(conn.get("to"))

        return None

    async def execute_run(
        self,
        db: AsyncSession,
        run_id: int,
        redis_pool: Any = None,
    ) -> WorkflowRun | None:
        """
        Execute a workflow run step by step until completion or a durable delay node.
        """
        run = await workflow_repository.get_run_by_id(db, run_id)
        if not run:
            logger.warning("جلسة تشغيل غير موجودة: run_id=%s", run_id)
            return None

        if run.status in (WorkflowRunStatus.COMPLETED, WorkflowRunStatus.CANCELLED):
            logger.info("الجلسة مكتملة أو ملغاة مسبقاً: run_id=%s, status=%s", run_id, run.status)
            return run

        workflow = run.workflow
        is_test_mode = bool(run.context_data and run.context_data.get("test_mode"))
        if (
            not workflow
            or getattr(workflow, "is_deleted", False)
            or (not workflow.is_active and not is_test_mode)
        ):
            logger.warning("المسار معطل أو محذوف أو غير موجود: run_id=%s", run_id)
            await workflow_repository.update_run(
                db,
                run,
                status=WorkflowRunStatus.CANCELLED,
                current_node_id=None,
                error_message="المسار الأصلي معطل أو محذوف",
                completed=True,
                clear_resume_at=True,
            )
            return run

        # تحديث حالة الجلسة إلى RUNNING إن كانت WAITING
        if run.status != WorkflowRunStatus.RUNNING:
            run = await workflow_repository.update_run(db, run, status=WorkflowRunStatus.RUNNING)

        # تجميد لقطة المخطط (_graph_snapshot) وحقن بيانات العميل والـ trigger_type في السياق
        ctx = dict(run.context_data or {})
        ctx_updated = False
        if "trigger_type" not in ctx and getattr(workflow, "trigger_type", None) is not None:
            ctx["trigger_type"] = (
                workflow.trigger_type.value
                if hasattr(workflow.trigger_type, "value")
                else str(workflow.trigger_type)
            )
            ctx_updated = True
        if getattr(run, "contact", None) is not None:
            contact_obj = run.contact
            contact_dict = (
                dict(ctx.get("contact") or {}) if isinstance(ctx.get("contact"), dict) else {}
            )
            contact_dict.setdefault("id", contact_obj.id)
            contact_dict.setdefault("name", getattr(contact_obj, "name", "") or "")
            contact_dict.setdefault("email", getattr(contact_obj, "email", "") or "")
            contact_dict.setdefault("phone", getattr(contact_obj, "phone", "") or "")
            contact_dict.setdefault("company", getattr(contact_obj, "company", "") or "")
            st = getattr(contact_obj, "stage", None)
            if st is not None:
                contact_dict.setdefault("stage", st.value if hasattr(st, "value") else str(st))
            ctx["contact"] = contact_dict
            ctx_updated = True

        if (
            "_graph_snapshot" in ctx
            and isinstance(ctx["_graph_snapshot"], dict)
            and ctx["_graph_snapshot"]
        ):
            raw_graph = ctx["_graph_snapshot"]
        else:
            raw_graph = workflow.workflow_graph
            ctx["_graph_snapshot"] = raw_graph
            ctx_updated = True

        if ctx_updated:
            run = await workflow_repository.update_run(db, run, context_data=ctx)

        normalized_graph = normalize_workflow_graph(raw_graph)
        nodes = normalized_graph.get("nodes", [])
        if not nodes:
            logger.info("المسار لا يحتوي على أي عقد، يتم إنهاؤه فوراً: run_id=%s", run_id)
            return await workflow_repository.update_run(
                db, run, status=WorkflowRunStatus.COMPLETED, completed=True
            )

        node_map: dict[str, dict[str, Any]] = {str(n["id"]): n for n in nodes}

        # تحديد العقدة الحالية للبدء
        current_node_id = str(run.current_node_id) if run.current_node_id else None
        if not current_node_id:
            # البدء من أول عقدة أو عقدة من نوع trigger
            start_node = next((n for n in nodes if n.get("type") == "trigger"), nodes[0])
            current_node_id = str(start_node["id"])

        steps_count = 0

        try:
            while current_node_id and steps_count < self.MAX_STEPS_GUARD:
                steps_count += 1
                if current_node_id not in node_map:
                    logger.info("العقدة %s غير موجودة في المخطط، اكتمل المسار.", current_node_id)
                    await workflow_repository.update_run(
                        db,
                        run,
                        status=WorkflowRunStatus.COMPLETED,
                        current_node_id=None,
                        completed=True,
                    )
                    break

                node = node_map[current_node_id]
                node_type = str(node.get("type", "action")).lower()
                node_config = self.resolve_node_config(node)

                # 1. عقدة المشغل (Trigger Node)
                if node_type == "trigger":
                    await workflow_repository.log_step(
                        db,
                        run_id=run.id,
                        node_id=str(node["id"]),
                        node_type="trigger",
                        action_name="trigger_activated",
                        input_data=node_config,
                        output_data={
                            "status": "activated",
                            "started_at": datetime.now(UTC).isoformat(),
                        },
                        status=WorkflowStepStatus.SUCCESS,
                    )
                    current_node_id = self.resolve_next_node_id(node, normalized_graph, "default")

                # 2. عقدة الشرط (Condition Node)
                elif node_type == "condition":
                    result = evaluate_condition(node_config, run.context_data)
                    branch = "true" if result else "false"
                    next_node_id = self.resolve_next_node_id(node, normalized_graph, branch)

                    await workflow_repository.log_step(
                        db,
                        run_id=run.id,
                        node_id=str(node["id"]),
                        node_type="condition",
                        action_name="evaluate_condition",
                        input_data=node_config,
                        output_data={"condition_met": result, "branch_taken": next_node_id},
                        status=WorkflowStepStatus.SUCCESS,
                    )
                    current_node_id = next_node_id

                # 3. عقدة التأخير الزمني (Delay Node)
                elif node_type == "delay":

                    def _safe_int(val: Any) -> int:
                        try:
                            return int(float(val)) if val not in (None, "") else 0
                        except (ValueError, TypeError):
                            return 0

                    minutes = _safe_int(node_config.get("minutes", 0))
                    hours = _safe_int(node_config.get("hours", 0))
                    days = _safe_int(node_config.get("days", 0))
                    seconds = _safe_int(
                        node_config.get("delay_seconds") or node_config.get("seconds", 0)
                    )

                    # إذا حُددت الدقائق أو الساعات، نجمعها مع الثواني ما لم تكن delay_seconds مطابقة للمجموع الكلي
                    base_seconds = (days * 86400) + (hours * 3600) + (minutes * 60)
                    if base_seconds and seconds == base_seconds:
                        total_seconds = base_seconds
                    else:
                        total_seconds = base_seconds + seconds

                    if total_seconds <= 0:
                        total_seconds = 60  # دقيقة كحد أدنى افتراضي

                    resume_node_id = self.resolve_next_node_id(node, normalized_graph, "default")

                    await workflow_repository.log_step(
                        db,
                        run_id=run.id,
                        node_id=str(node["id"]),
                        node_type="delay",
                        action_name="wait_delay",
                        input_data=node_config,
                        output_data={
                            "delay_seconds": total_seconds,
                            "resume_at": (
                                datetime.now(UTC) + timedelta(seconds=total_seconds)
                            ).isoformat(),
                            "next_node": resume_node_id,
                            "simulated": is_test_mode,
                        },
                        status=WorkflowStepStatus.SUCCESS,
                    )

                    # في وضع الاختبار التجريبي، نحاكي التأخير ونكمل فوراً لعرض كامل المخطط
                    if is_test_mode:
                        current_node_id = resume_node_id
                    else:
                        resume_at = datetime.now(UTC) + timedelta(seconds=total_seconds)

                        # تعليق الجلسة وتحديد العقدة القادمة للاستئناف مع توثيق موعد الاستئناف
                        run = await workflow_repository.update_run(
                            db,
                            run=run,
                            status=WorkflowRunStatus.WAITING,
                            current_node_id=resume_node_id,
                            resume_at=resume_at,
                        )

                        # جدولة استئناف المسار في طابور Redis عبر ARQ مع المعالجة الذاتية للاتصال
                        active_redis = redis_pool
                        if active_redis is None:
                            try:
                                from nexuscrm.workers.queue import get_arq_pool

                                active_redis = await get_arq_pool()
                            except Exception as r_exc:
                                logger.debug("تعذر جلب redis_pool لجدولة التأخير: %s", r_exc)

                        if active_redis and resume_node_id:
                            try:
                                await active_redis.enqueue_job(
                                    "resume_workflow_run_task",
                                    run.id,
                                    _defer_by=timedelta(seconds=total_seconds),
                                )
                                logger.info(
                                    "تمت جدولة استئناف المسار [run_id=%s] في Redis بعد %s ثانية (resume_at=%s).",
                                    run.id,
                                    total_seconds,
                                    resume_at,
                                )
                            except Exception as q_err:
                                logger.warning(
                                    "فشل إدراج مهمة التأخير في طابور Redis [run_id=%s]: %s",
                                    run.id,
                                    q_err,
                                )

                        # الخروج من حلقة التنفيذ حتى يحين موعد الاستئناف
                        return run

                # 4. عقدة الإجراء (Action Node)
                elif node_type == "action":
                    action_name = (
                        node_config.get("action")
                        or node_config.get("action_type")
                        or node.get("name")
                        or "generic_action"
                    )
                    action_output = await self._execute_action(db, node_config, run)

                    # تحديث سياق المتغيرات بمخرجات هذا الإجراء
                    run.context_data[f"action_{node['id']}"] = action_output

                    # إذا كان الإجراء طلب Webhook، نوفر النتيجة تحت المفتاح القياسي الموحد last_webhook
                    act_name_lower = str(action_name).lower()
                    act_status_str = (
                        str(action_output.get("status", "")).lower()
                        if isinstance(action_output, dict)
                        else ""
                    )
                    if "webhook" in act_name_lower or (
                        isinstance(action_output, dict)
                        and action_output.get("action") == "webhook_outbound"
                    ):
                        real_status_code = action_output.get("status_code")
                        if real_status_code is None:
                            real_status_code = (
                                200 if act_status_str in ("delivered", "simulated") else 0
                            )
                        run.context_data["last_webhook"] = {
                            "status": real_status_code,
                            "status_code": real_status_code,
                            "body": action_output.get("body"),
                            "data": action_output.get("data") or action_output.get("body"),
                            "status_text": action_output.get("status", "delivered"),
                            "error": action_output.get("error"),
                        }

                    failed_action_statuses = {
                        "failed",
                        "missing_phone",
                        "gateway_error",
                        "invalid_url",
                        "blocked_by_security",
                        "http_error",
                        "network_failed",
                        "missing_config",
                        "error",
                    }
                    if act_status_str == "skipped":
                        step_status = WorkflowStepStatus.SKIPPED
                    elif act_status_str in failed_action_statuses or (
                        isinstance(action_output, dict) and action_output.get("sent") is False
                    ):
                        step_status = WorkflowStepStatus.FAILED
                    else:
                        step_status = WorkflowStepStatus.SUCCESS

                    await workflow_repository.log_step(
                        db,
                        run_id=run.id,
                        node_id=str(node["id"]),
                        node_type="action",
                        action_name=action_name,
                        input_data=node_config,
                        output_data=action_output,
                        status=step_status,
                        error_message=(
                            action_output.get("error")
                            if step_status == WorkflowStepStatus.FAILED
                            and isinstance(action_output, dict)
                            else None
                        ),
                    )
                    current_node_id = self.resolve_next_node_id(node, normalized_graph, "default")

                else:
                    raise ValueError(f"نوع العقدة غير مدعوم في محرك المسارات: '{node_type}'")

                # تحديث العقدة الحالية في قاعدة البيانات مع كل خطوة
                await workflow_repository.update_run(
                    db,
                    run=run,
                    current_node_id=current_node_id,
                    context_data=run.context_data,
                )

            # إذا انتهت العقد بالكامل
            if not current_node_id:
                logger.info("اكتملت جميع خطوات المسار بنجاح [run_id=%s].", run.id)
                run = await workflow_repository.update_run(
                    db,
                    run=run,
                    status=WorkflowRunStatus.COMPLETED,
                    current_node_id=None,
                    completed=True,
                )
            elif steps_count >= self.MAX_STEPS_GUARD:
                logger.error(
                    "تجاوز المسار سقف الخطوات المسموح به (%s) [run_id=%s]، حلقة لا نهائية محتملة.",
                    self.MAX_STEPS_GUARD,
                    run.id,
                )
                run = await workflow_repository.update_run(
                    db,
                    run=run,
                    status=WorkflowRunStatus.FAILED,
                    error_message=f"تجاوز الحد الأقصى المسموح للخطوات ({self.MAX_STEPS_GUARD}) - تم إيقاف الحلقة اللانهائية",
                    completed=True,
                )

            return run

        except Exception as exc:
            logger.exception("خطأ أثناء تنفيذ مسار العمل [run_id=%s]: %s", run_id, exc)
            in_nested = is_in_nested_transaction(db)
            if isinstance(exc, SQLAlchemyError) and not in_nested and hasattr(db, "rollback"):
                try:
                    await db.rollback()
                except Exception:
                    pass
            try:
                await workflow_repository.log_step(
                    db,
                    run_id=run_id,
                    node_id=current_node_id or "error_node",
                    node_type="error",
                    action_name="execution_error",
                    input_data={},
                    output_data={"error": str(exc)},
                    status=WorkflowStepStatus.FAILED,
                    error_message=str(exc),
                )
            except SQLAlchemyError:
                if not in_nested and hasattr(db, "rollback"):
                    await db.rollback()
                    await workflow_repository.log_step(
                        db,
                        run_id=run_id,
                        node_id=current_node_id or "error_node",
                        node_type="error",
                        action_name="execution_error",
                        input_data={},
                        output_data={"error": str(exc)},
                        status=WorkflowStepStatus.FAILED,
                        error_message=str(exc),
                    )
            fresh_run = await workflow_repository.get_run_by_id(db, run_id)
            if fresh_run:
                return await workflow_repository.update_run(
                    db,
                    run=fresh_run,
                    status=WorkflowRunStatus.FAILED,
                    error_message=str(exc),
                )
            return None

    async def resume_delayed_workflow(
        self,
        db: AsyncSession,
        run_id: int,
        start_node_id: str | None = None,
        redis_pool: Any = None,
        allow_retry: bool = False,
    ) -> WorkflowRun:
        """
        Resume a waiting or failed workflow run from a specific node.
        Protected by an atomic pessimistic row lock and idempotency checks against ARQ/reconciliation races.
        """
        # 1. قفل تشاؤمي ذري فوري للسجل لمنع قراءته في نفس الجزء من الثانية
        stmt = select(WorkflowRun).where(WorkflowRun.id == run_id).with_for_update()
        res = await db.execute(stmt)
        run = res.scalar_one_or_none()
        if not run:
            raise ValueError(f"جلسة التشغيل رقم {run_id} غير موجودة.")

        # 2. حارس عدم التكرار والتصادم (Idempotency & Race Condition Guard):
        # إذا سبق للمسار أن استؤنف وتحول إلى RUNNING أو COMPLETED، نخرج فوراً بسلام
        allowed_statuses = (
            (WorkflowRunStatus.WAITING, WorkflowRunStatus.FAILED)
            if allow_retry
            else (WorkflowRunStatus.WAITING,)
        )
        if run.status not in allowed_statuses:
            logger.info(
                "تخطي استئناف المسار [run_id=%s] لأنه ليس في حالة WAITING (الحالة الحالية: %s).",
                run.id,
                run.status,
            )
            return run

        # 3. التحقق الحتمي من حلول موعد الاستئناف (resume_at <= now)
        if not allow_retry and run.resume_at:
            now = datetime.now(UTC)
            resume_at_aware = (
                run.resume_at.replace(tzinfo=UTC) if run.resume_at.tzinfo is None else run.resume_at
            )
            if resume_at_aware > now + timedelta(seconds=2):
                logger.warning(
                    "محاولة استئناف مبكرة ملغاة للمسار [run_id=%s]: موعد الاستئناف %s لم يحن بعد (الوقت الحالي: %s).",
                    run.id,
                    run.resume_at,
                    now,
                )
                return run

        # 4. فحص الحالة الحية للعميل (JIT State Verification)
        if run.contact_id:
            contact = await db.get(Contact, run.contact_id)
            if not contact or getattr(contact, "is_deleted", False):
                logger.info(
                    "إلغاء استئناف المسار [run_id=%s] لأن العميل [id=%s] محذوف ناعماً أو غير موجود.",
                    run_id,
                    run.contact_id,
                )
                return await workflow_repository.update_run(
                    db,
                    run=run,
                    status=WorkflowRunStatus.CANCELLED,
                    current_node_id=None,
                    error_message="تم إلغاء المسار تلقائياً لأن العميل محذوف ناعماً أثناء فترة الانتظار.",
                    completed=True,
                    clear_resume_at=True,
                )

        # إذا انتهى المسار بعد عقدة Delay طرفية ولا توجد عقدة تالية، نُكمله فوراً دون إعادة التشغيل من Trigger
        effective_start_node = str(start_node_id) if start_node_id else run.current_node_id
        if not effective_start_node and not allow_retry:
            return await workflow_repository.update_run(
                db,
                run=run,
                status=WorkflowRunStatus.COMPLETED,
                current_node_id=None,
                completed=True,
                clear_resume_at=True,
            )

        # 5. فور بدء الاستئناف: تحويل الحالة إلى RUNNING وتصفير run.resume_at = None
        # لحماية أي عقد تأخير ثانية تالية في نفس المسار من التاريخ القديم!
        run = await workflow_repository.update_run(
            db,
            run=run,
            status=WorkflowRunStatus.RUNNING,
            current_node_id=effective_start_node,
            error_message=None if allow_retry else run.error_message,
            clear_resume_at=True,
        )

        res = await self.execute_run(db, run.id, redis_pool=redis_pool)
        return res or run

    async def retry_failed_run(
        self,
        db: AsyncSession,
        run_id: int,
        redis_pool: Any = None,
    ) -> WorkflowRun:
        """
        Retry a previously failed workflow run starting only from the failed node
        without re-executing prior successful steps.
        """
        run = await workflow_repository.get_run_by_id(db, run_id)
        if not run:
            raise ValueError(f"جلسة التشغيل رقم {run_id} غير موجودة.")

        failed_node_id = None
        logs = await workflow_repository.list_step_logs(db, run_id)
        for log in reversed(logs):
            if log.status == WorkflowStepStatus.FAILED:
                failed_node_id = str(log.node_id)
                break

        if not failed_node_id and run.current_node_id:
            failed_node_id = str(run.current_node_id)

        return await self.resume_delayed_workflow(
            db,
            run_id=run.id,
            start_node_id=failed_node_id,
            redis_pool=redis_pool,
            allow_retry=True,
        )

    async def _execute_action(
        self,
        db: AsyncSession,
        config: dict[str, Any],
        run: WorkflowRun,
    ) -> dict[str, Any]:
        """Execute a concrete system action based on the configured action type."""
        from sqlalchemy import select

        action_type = str(config.get("action") or config.get("action_type") or "").strip().lower()

        # استخراج أو توفير جهة اتصال ملائمة
        is_test_mode = bool(run.context_data and run.context_data.get("test_mode"))
        target_contact_id = run.contact_id
        if not target_contact_id and is_test_mode:
            sample_cid = (
                await db.execute(select(Contact.id).where(Contact.is_deleted.is_(False)).limit(1))
            ).scalar_one_or_none()
            target_contact_id = sample_cid

        # 1. تحديث مرحلة العميل (Update Contact Stage)
        if action_type in (
            "update_contact_stage",
            "contact.update_stage",
            "contact.stage_update",
            "stage.update",
        ):
            target_stage_str = config.get("stage")
            if not target_stage_str:
                return {"error": "حقل المرحلة مطلوب", "status": "failed"}

            # في وضع الاختبار التجريبي، نحاكي تغيير المرحلة دون تعديل قاعدة البيانات الحقيقية
            if is_test_mode:
                return {
                    "action": "update_contact_stage",
                    "contact_id": target_contact_id or 99999,
                    "new_stage": target_stage_str,
                    "status": "success",
                    "simulated": True,
                    "mode": "dry_run",
                }

            if not target_contact_id:
                return {
                    "action": "update_contact_stage",
                    "status": "skipped",
                    "reason": "no_target_contact",
                }

            contact = await db.get(Contact, target_contact_id)
            if contact:
                try:
                    new_stage = ContactStage(target_stage_str)
                    contact.stage = new_stage
                    if is_in_nested_transaction(db):
                        await db.flush()
                    else:
                        await db.commit()
                    return {
                        "action": "update_contact_stage",
                        "contact_id": target_contact_id,
                        "new_stage": new_stage.value,
                        "status": "success",
                    }
                except ValueError:
                    return {"error": f"مرحلة غير صالحة: {target_stage_str}", "status": "failed"}

            return {
                "action": "update_contact_stage",
                "status": "skipped",
                "reason": "contact_not_found",
            }

        # 2. إنشاء تذكرة دعم فني جديدة (Create Ticket with SLA & Least-Loaded Auto-Assignment)
        elif action_type in ("create_ticket", "ticket.create", "new_ticket"):
            subject = interpolate_context(
                config.get("subject", "تذكرة آلية من مسار العمل"),
                run.context_data,
            )
            description = interpolate_context(
                config.get("description", "تم إنشاء التذكرة تلقائياً عبر مسار الأتمتة التفاعلي."),
                run.context_data,
            )
            priority_str = config.get("priority", "medium")
            priority = getattr(TicketPriority, str(priority_str).upper(), TicketPriority.MEDIUM)

            # في وضع الاختبار التجريبي، نحاكي فتح التذكرة بأمان تام دون كتابة في قاعدة البيانات
            if is_test_mode:
                return {
                    "action": "create_ticket",
                    "ticket_id": 99999,
                    "subject": subject,
                    "priority": priority.value,
                    "contact_id": target_contact_id or 99999,
                    "assigned_to_user_id": config.get("assigned_to_user_id"),
                    "status": "created",
                    "simulated": True,
                    "mode": "dry_run",
                }

            if not target_contact_id:
                return {
                    "action": "create_ticket",
                    "status": "skipped",
                    "reason": "no_target_contact",
                }

            from nexuscrm.modules.tickets.schemas import TicketCreate
            from nexuscrm.modules.tickets.service import ticket_service

            ticket_in = TicketCreate(
                contact_id=target_contact_id,
                subject=subject,
                description=description,
                priority=priority,
                assigned_to_user_id=config.get("assigned_to_user_id"),
            )
            created_ticket = await ticket_service.create_ticket(db, ticket_in)
            return {
                "action": "create_ticket",
                "ticket_id": created_ticket.id,
                "subject": created_ticket.subject,
                "priority": created_ticket.priority.value,
                "contact_id": target_contact_id,
                "assigned_to_user_id": created_ticket.assigned_to_user_id,
                "status": "created",
            }

        # 3. إنشاء صفقة وفرصة بيعية جديدة في الكانبان (Create Deal / Opportunity in Pipeline)
        elif action_type in ("create_deal", "deal.create", "new_deal", "pipeline.create_deal"):
            from decimal import Decimal

            from nexuscrm.modules.pipeline.schemas import DealCreate
            from nexuscrm.modules.pipeline.service import deal_service

            title = interpolate_context(
                config.get("title") or "فرصة بيعية: {{contact.name}}",
                run.context_data,
            )
            value = Decimal(str(config.get("value") or "0.00"))
            currency = str(config.get("currency") or "SAR")
            stage_str = str(config.get("stage") or "lead").lower()
            try:
                deal_stage = ContactStage(stage_str)
            except ValueError:
                deal_stage = ContactStage.LEAD

            probability = int(config.get("probability", 50))
            notes = interpolate_context(
                config.get("notes") or "تم فتح الصفقة آلياً عبر مسار العمل",
                run.context_data,
            )

            # في وضع الاختبار التجريبي، نحاكي إنشاء الصفقة دون حفظها في قاعدة البيانات
            if is_test_mode:
                return {
                    "action": "create_deal",
                    "deal_id": 99999,
                    "title": title,
                    "value": float(value),
                    "stage": deal_stage.value,
                    "contact_id": target_contact_id or 99999,
                    "status": "created",
                    "simulated": True,
                    "mode": "dry_run",
                }

            if not target_contact_id:
                return {"action": "create_deal", "status": "skipped", "reason": "no_target_contact"}

            deal_in = DealCreate(
                contact_id=target_contact_id,
                title=title,
                value=value,
                currency=currency,
                stage=deal_stage,
                probability=probability,
                notes=notes,
                assigned_to_user_id=config.get("assigned_to_user_id"),
            )
            try:
                created_deal = await deal_service.create_deal(db, deal_in)
                return {
                    "action": "create_deal",
                    "deal_id": created_deal.id,
                    "title": created_deal.title,
                    "value": float(created_deal.value),
                    "stage": created_deal.stage.value,
                    "contact_id": target_contact_id,
                    "status": "created",
                }
            except Exception as exc:
                logger.warning("تعذر إنشاء الصفقة من المسار: %s", exc)
                return {
                    "action": "create_deal",
                    "status": "skipped",
                    "reason": str(exc),
                }

        # 3. تسجيل تفاعل/نشاط في سجل العميل (Create Interaction / Log Interaction)
        elif action_type in ("create_interaction", "interaction.create", "log_interaction"):
            summary = interpolate_context(
                config.get("summary", "إجراء آلي من المسار"), run.context_data
            )
            raw_text = interpolate_context(
                config.get("details", "") or config.get("raw_text", ""), run.context_data
            )

            # في وضع الاختبار التجريبي، نحاكي تدوين التفاعل دون حفظه في قاعدة البيانات
            if is_test_mode:
                return {
                    "action": "log_interaction",
                    "summary": summary,
                    "contact_id": target_contact_id or 99999,
                    "status": "recorded",
                    "simulated": True,
                    "mode": "dry_run",
                }

            if target_contact_id:
                try:
                    interaction = Interaction(
                        contact_id=target_contact_id,
                        summary=summary,
                        raw_text=raw_text or summary,
                        channel=InteractionChannel.NOTES,
                    )
                    db.add(interaction)
                    if is_in_nested_transaction(db):
                        await db.flush()
                    else:
                        await db.commit()
                except Exception as exc:
                    if not is_in_nested_transaction(db):
                        await db.rollback()
                    logger.debug("تعذر حفظ التفاعل في قاعدة البيانات: %s", exc)

            return {
                "action": "log_interaction",
                "summary": summary,
                "contact_id": target_contact_id,
                "status": "recorded",
            }

        # 4. إرسال رسالة واتساب (Send WhatsApp)
        elif action_type in ("send_whatsapp", "whatsapp.send", "action_whatsapp"):
            from nexuscrm.modules.workflows.actions_executor import WorkflowExternalActions

            return await WorkflowExternalActions.execute_send_whatsapp(
                node_data=config,
                context=run.context_data,
                interpolate_fn=interpolate_context,
            )

        # 5. إرسال بريد إلكتروني (Send Email)
        elif action_type in ("send_email", "email.send", "action_email"):
            from nexuscrm.modules.workflows.actions_executor import WorkflowExternalActions

            return await WorkflowExternalActions.execute_send_email(
                node_data=config,
                context=run.context_data,
                interpolate_fn=interpolate_context,
            )

        # 6. إرسال إشعار تليجرام فوري (Send Telegram Notification)
        elif action_type in ("send_telegram", "telegram.send", "action_telegram", "telegram"):
            from nexuscrm.modules.workflows.actions_executor import WorkflowExternalActions

            return await WorkflowExternalActions.execute_send_telegram(
                node_data=config,
                context=run.context_data,
                interpolate_fn=interpolate_context,
            )

        # 7. بث تنبيه أو إشعار للنظام (Broadcast Notification)
        elif action_type in (
            "notification.broadcast",
            "notification_broadcast",
            "broadcast_notification",
        ):
            msg = interpolate_context(
                config.get("message", "تنبيه آلي من مسار العمل"), run.context_data
            )
            is_dry_run = bool(run.context_data and run.context_data.get("test_mode"))
            logger.info(
                "Workflow broadcast notification [run_id=%s, dry_run=%s]: %s",
                run.id,
                is_dry_run,
                msg,
            )
            return {
                "action": "notification_broadcast",
                "message": msg,
                "status": "simulated" if is_dry_run else "broadcasted",
                "mode": "dry_run" if is_dry_run else "live",
            }

        # 7. استدعاء Webhook خارجي موثق وموقع أمنياً (Signed Outbound Webhook)
        elif action_type in (
            "outgoing_webhook",
            "webhook.call",
            "call_webhook",
            "webhook",
            "outbound_webhook",
        ):
            from nexuscrm.modules.workflows.actions_executor import WorkflowExternalActions

            return await WorkflowExternalActions.execute_outbound_webhook(
                node_data=config,
                context=run.context_data,
                interpolate_fn=interpolate_context,
            )

        # إجراء افتراضي عام
        return {"action": action_type or "unknown", "status": "executed", "config": config}


workflow_engine = WorkflowExecutionEngine()
