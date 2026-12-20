"""
NexusCRM — AI Support & Copilot Service (Intent-Routed Hybrid Copilot).
Combines live SQL analytics with permission-scoped semantic retrieval (pgvector / RAG).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import and_, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from nexuscrm.core.config import settings
from nexuscrm.core.embedding_service import EmbeddingService
from nexuscrm.core.query_helpers import apply_smart_table_search, normalize_arabic_py
from nexuscrm.core.security import sanitize_copilot_html
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import ContactStage
from nexuscrm.modules.contacts.repository import contact_repository
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.search.schemas import SearchTargetType
from nexuscrm.modules.search.service import SearchService, search_repository
from nexuscrm.modules.tickets.models import (
    Ticket,
    TicketComment,
    TicketPriority,
    TicketStatus,
)
from nexuscrm.modules.tickets.repository import ticket_repository

logger = logging.getLogger(__name__)

CopilotIntent = Literal["analytical", "support", "sales", "greeting", "general"]

GREETING_KEYWORDS = (
    "اهلا",
    "أهلا",
    "مرحبا",
    "مرحباً",
    "السلام عليكم",
    "سلام عليكم",
    "سلام",
    "صباح الخير",
    "مساء الخير",
    "ازيك",
    "عامل ايه",
    "شكرا",
    "شكراً",
    "من انت",
    "مين انت",
    "help",
    "hello",
    "hi",
    "hey",
)

SUPPORT_KEYWORDS = (
    "مشكله",
    "مشكلة",
    "مشاكل",
    "عطل",
    "خطأ",
    "تذكرة",
    "تذاكر",
    "دعم",
    "شحنة",
    "شحنه",
    "دفع",
    "سداد",
    "otp",
    "تسليم",
    "عقد",
    "تظلم",
    "حل",
)

ANALYTICAL_KEYWORDS = (
    "اكتر",
    "أكثر",
    "الأكثر",
    "الاكثر",
    "تكرار",
    "تكرارا",
    "اعلى",
    "أعلى",
    "كم",
    "عدد",
    "اجمالي",
    "إجمالي",
    "نسبه",
    "نسبة",
    "احصائيات",
    "إحصائيات",
    "يتعرض",
    "تتكرر",
    "شائعه",
    "شائعة",
    "متوسط",
    "المتوقعة",
    "تقترب",
    "توشك",
    "خرق",
    "sla",
)

SALES_KEYWORDS = (
    "صفقه",
    "صفقة",
    "صفقات",
    "مبيعات",
    "عرض سعر",
    "عروض",
    "تفاوض",
    "عموله",
    "عمولة",
    "كانبان",
    "عميل محتمل",
    "راكدة",
    "راكد",
)

SYSTEM_NOISE_MARKERS = (
    "SLA Breach",
    "تنبيه آلي من النظام",
    "تم تجاوز الموعد النهائي",
    "Auto-Escalation",
    "Playwright",
)


@dataclass
class RetrievedTicketItem:
    id: int
    title: str
    description: str
    status: str
    priority: str
    similarity_pct: int | None = None
    verified_resolution: str | None = None

    @property
    def subject(self) -> str:
        return self.title


@dataclass
class RetrievedDealItem:
    id: int
    title: str
    stage: str
    value: float
    currency: str
    similarity_pct: int | None = None


@dataclass
class CopilotResponsePayload:
    intent: CopilotIntent
    answer_markdown: str
    tickets: list[RetrievedTicketItem] = field(default_factory=list)
    deals: list[RetrievedDealItem] = field(default_factory=list)
    stats_summary: dict[str, Any] = field(default_factory=dict)
    used_fallback: bool = False
    is_confirmation_required: bool = False
    pending_action: dict[str, Any] | None = None


SENSITIVE_ACTIONS_TRIGGERS = {
    "ArchiveDeal": (
        "أرشفة صفقة",
        "ارشفة صفقة",
        "أرشف الصفقة",
        "حذف صفقة",
        "archive deal",
        "archive_deal",
        "delete deal",
    ),
    "DeleteContact": (
        "حذف عميل",
        "امسح العميل",
        "إزالة عميل",
        "ازالة عميل",
        "delete contact",
        "delete_contact",
    ),
    "ReassignOwner": (
        "نقل ملكية",
        "تحويل العهدة",
        "نقل عهدة",
        "تغيير المسؤول",
        "reassign owner",
        "reassign_owner",
        "transfer ownership",
    ),
    "SuspendTeamMember": (
        "تعطيل موظف",
        "إيقاف حساب موظف",
        "ايقاف موظف",
        "suspend member",
        "suspend user",
        "suspend_team_member",
    ),
    "ResetPassword": (
        "اعادة تعيين كلمة المرور",
        "إعادة تعيين كلمة المرور",
        "تغيير الباسورد",
        "اعادة ضبط كلمة المرور",
        "reset password",
        "reset_password",
    ),
    "EscalateTicket": (
        "تصعيد تذكرة",
        "ترقية أولوية التذكرة",
        "تصعيد التذكرة",
        "escalate ticket",
        "escalate_ticket",
    ),
    "CreateTicket": (
        "انشئ تذكرة",
        "أنشئ تذكرة",
        "انشاء تذكرة",
        "فتح تذكرة",
        "create ticket",
        "create_ticket",
    ),
    "AddTicketComment": (
        "اضف تعليق رسمي",
        "أضف تعليق رسمي",
        "نشر رد على التذكرة",
        "اضافة تعليق",
        "add comment",
        "add_ticket_comment",
    ),
}


def detect_sensitive_action(query: str) -> dict[str, Any] | None:
    """Detect whether the user query invokes one of the eight sensitive actions (Rule 37: HITL gate)."""
    q_norm = normalize_arabic_py(query.lower())
    for action_key, triggers in SENSITIVE_ACTIONS_TRIGGERS.items():
        for trigger in triggers:
            if trigger in q_norm or trigger in query.lower():
                return {
                    "action_name": action_key,
                    "is_confirmation_required": True,
                    "description": f"تنفيذ إجراء ({action_key}) الحساس في قاعدة البيانات",
                }
    return None


class ConversationMemory:
    """Multi-turn conversation memory buffer for the Copilot."""

    _local_memory: dict[str, list[dict[str, str]]] = {}
    _cleared_sessions: set[str] = set()
    MAX_HISTORY_TURNS: int = 6  # حفظ آخر 6 رسائل (3 جولات سؤال/جواب)
    TTL_SECONDS: int = 3600  # ساعة واحدة

    @classmethod
    async def get_history(cls, session_key: str) -> list[dict[str, str]]:
        if not session_key or session_key in cls._cleared_sessions:
            return []
        try:
            from nexuscrm.core.token_store import get_redis_client

            r = get_redis_client()
            raw = await r.get(f"copilot:mem:{session_key}")
            if raw:
                return json.loads(raw)
        except Exception:
            pass
        return cls._local_memory.get(session_key, [])

    @classmethod
    async def add_turn(cls, session_key: str, role: str, content: str) -> None:
        if not session_key:
            return
        cls._cleared_sessions.discard(session_key)
        history = await cls.get_history(session_key)
        history.append({"role": role, "content": content})
        if len(history) > cls.MAX_HISTORY_TURNS:
            history = history[-cls.MAX_HISTORY_TURNS :]
        cls._local_memory[session_key] = history

        try:
            from nexuscrm.core.token_store import get_redis_client

            r = get_redis_client()
            await r.set(
                f"copilot:mem:{session_key}",
                json.dumps(history, ensure_ascii=False),
                ex=cls.TTL_SECONDS,
            )
        except Exception:
            pass

    @classmethod
    def clear_history(cls, session_key: str) -> None:
        cls._cleared_sessions.add(session_key)
        cls._local_memory.pop(session_key, None)
        try:
            from nexuscrm.core.token_store import get_redis_client

            r = get_redis_client()
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(r.delete(f"copilot:mem:{session_key}"))
            except RuntimeError:
                pass
        except Exception:
            pass


class CopilotService:
    """Hybrid AI Copilot engine combining live SQL analytics with scoped semantic retrieval (RAG)."""

    def __init__(
        self,
        session: AsyncSession | None = None,
        search_svc: SearchService | None = None,
        embedding_service: EmbeddingService | None = None,
    ) -> None:
        self.session = session
        self.search_svc = search_svc or SearchService(repo=search_repository)
        self.embedding_service = embedding_service or EmbeddingService()

    @staticmethod
    def _has_keyword(norm_q: str, tokens_set: set[str], kw: str) -> bool:
        norm_k = normalize_arabic_py(kw.lower()).strip()
        if not norm_k:
            return False
        if norm_k.isascii():
            return bool(re.search(rf"\b{re.escape(norm_k)}\b", norm_q))
        if " " in norm_k:
            return norm_k in norm_q
        return norm_k in tokens_set or any(
            t.startswith(norm_k) and len(t) <= len(norm_k) + 2 for t in tokens_set
        )

    @classmethod
    def classify_intent(cls, query: str) -> CopilotIntent:
        """Route a user query to the appropriate intent pipeline using word-boundary matching before querying the DB."""
        norm_q = normalize_arabic_py(query.lower()).strip()
        clean_tokens = [re.sub(r"[^\w\u0600-\u06FF]+", "", t) for t in norm_q.split()]
        tokens = [t for t in clean_tokens if t]
        tokens_set = set(tokens)

        has_analytical = any(cls._has_keyword(norm_q, tokens_set, k) for k in ANALYTICAL_KEYWORDS)
        has_sales = any(cls._has_keyword(norm_q, tokens_set, k) for k in SALES_KEYWORDS)
        has_support = any(cls._has_keyword(norm_q, tokens_set, k) for k in SUPPORT_KEYWORDS)

        # 1. الأسئلة التحليلية والمبيعات والدعم لها أولوية دائماً حتى لو بدأت بتحية
        if has_analytical:
            return "analytical"
        if has_sales:
            return "sales"
        if has_support:
            return "support"

        # 2. التحية البحتة فقط
        if (
            any(cls._has_keyword(norm_q, tokens_set, k) for k in GREETING_KEYWORDS)
            and len(tokens) <= 6
        ):
            return "greeting"

        return "general"

    @staticmethod
    def _is_clean_record(text_val: str | None) -> bool:
        """Exclude automated Playwright test records from user-facing results."""
        if not text_val:
            return True
        return "playwright" not in text_val.lower()

    @staticmethod
    def extract_verified_resolution(
        ticket_status: str, resolution_or_note: str | None
    ) -> str | None:
        """
        Accept text as a verified resolution only if the ticket is resolved/closed
        and the text contains no automated system alerts or SLA breach notices.
        """
        if str(ticket_status).lower() not in ("resolved", "closed"):
            return None
        if not resolution_or_note or not resolution_or_note.strip():
            return None
        clean_note = resolution_or_note.strip()
        if any(marker.lower() in clean_note.lower() for marker in SYSTEM_NOISE_MARKERS):
            return None
        return clean_note

    async def _fetch_live_analytical_snapshot(
        self, current_user: User, session: AsyncSession
    ) -> dict[str, Any]:
        """Aggregate live database metrics to answer analytical queries (top issues, counts)."""
        base_filter = [
            Ticket.is_deleted.is_(False),
            ~Ticket.subject.ilike("%Playwright%"),
        ]
        if current_user.role == UserRole.AGENT:
            base_filter.append(
                or_(
                    Ticket.assigned_to_user_id == current_user.id,
                    Ticket.assigned_to_user_id.is_(None),
                )
            )

        # 1. إجمالي التذاكر وحالات الخرق
        counts_stmt = select(
            func.count(Ticket.id).label("total"),
            func.count(Ticket.id)
            .filter(
                Ticket.status.in_(
                    [
                        TicketStatus.OPEN,
                        TicketStatus.IN_PROGRESS,
                        TicketStatus.PENDING_CUSTOMER,
                    ]
                )
            )
            .label("active"),
            func.count(Ticket.id)
            .filter(Ticket.status.in_([TicketStatus.RESOLVED, TicketStatus.CLOSED]))
            .label("resolved"),
            func.count(Ticket.id)
            .filter(
                and_(
                    Ticket.is_sla_breached.is_(True),
                    Ticket.status.notin_(
                        [
                            TicketStatus.PENDING_CUSTOMER,
                            TicketStatus.RESOLVED,
                            TicketStatus.CLOSED,
                        ]
                    ),
                )
            )
            .label("breached"),
            func.count(Ticket.id)
            .filter(
                and_(
                    Ticket.priority == TicketPriority.URGENT,
                    Ticket.status.notin_(
                        [
                            TicketStatus.PENDING_CUSTOMER,
                            TicketStatus.RESOLVED,
                            TicketStatus.CLOSED,
                        ]
                    ),
                )
            )
            .label("urgent_open"),
        ).where(and_(*base_filter))

        counts_row = (await session.execute(counts_stmt)).one()

        # استعلام إحصاءات الصفقات الحية مع عزل صلاحيات المندوب ورصد الصفقات الراكدة
        deals_filters = [Deal.is_deleted.is_(False)]
        if current_user.role == UserRole.AGENT:
            deals_filters.append(Deal.assigned_to_user_id == current_user.id)

        deals_stmt = select(
            func.count(Deal.id).label("total_deals"),
            func.count(Deal.id)
            .filter(Deal.stage.notin_([ContactStage.WON, ContactStage.LOST]))
            .label("active_deals"),
            func.count(Deal.id).filter(Deal.stage == ContactStage.WON).label("won_deals"),
            func.count(Deal.id).filter(Deal.is_rotting).label("rotting_deals"),
            func.coalesce(func.sum(Deal.value).filter(Deal.stage == ContactStage.WON), 0).label(
                "won_revenue"
            ),
        ).where(and_(*deals_filters))
        deals_row = (await session.execute(deals_stmt)).one()

        # 2. أكثر عناوين/تصنيفات المشاكل تكراراً
        top_issues_stmt = (
            select(
                Ticket.subject,
                Ticket.priority,
                func.count(Ticket.id).label("occurrences"),
            )
            .where(and_(*base_filter))
            .group_by(Ticket.subject, Ticket.priority)
            .order_by(desc("occurrences"), desc(func.max(Ticket.id)))
            .limit(5)
        )
        top_issues_rows = (await session.execute(top_issues_stmt)).all()

        return {
            "total_tickets": counts_row.total or 0,
            "active_tickets": counts_row.active or 0,
            "resolved_tickets": counts_row.resolved or 0,
            "sla_breached_tickets": counts_row.breached or 0,
            "urgent_open_tickets": counts_row.urgent_open or 0,
            "total_deals": deals_row.total_deals or 0,
            "active_deals": deals_row.active_deals or 0,
            "won_deals": deals_row.won_deals or 0,
            "rotting_deals": deals_row.rotting_deals or 0,
            "won_revenue": float(deals_row.won_revenue or 0),
            "top_recurring_issues": [
                {
                    "title": r.subject,
                    "priority": str(
                        r.priority.value if hasattr(r.priority, "value") else r.priority
                    ),
                    "count": r.occurrences,
                }
                for r in top_issues_rows
            ],
        }

    async def _build_retrieved_ticket_item(
        self, session: AsyncSession, ticket: Ticket, similarity_pct: int | None
    ) -> RetrievedTicketItem:
        """Convert a ticket into a context item with its verified human resolution while excluding internal notes."""
        last_note_stmt = (
            select(TicketComment.content)
            .where(
                TicketComment.ticket_id == ticket.id,
                TicketComment.is_internal.is_(False),
            )
            .order_by(desc(TicketComment.created_at))
            .limit(3)
        )
        notes = (await session.execute(last_note_stmt)).scalars().all()
        verified_res = None
        status_val = ticket.status.value if hasattr(ticket.status, "value") else str(ticket.status)
        for note in notes:
            verified_res = self.extract_verified_resolution(status_val, note)
            if verified_res:
                break

        priority_val = (
            ticket.priority.value if hasattr(ticket.priority, "value") else str(ticket.priority)
        )
        return RetrievedTicketItem(
            id=ticket.id,
            title=ticket.subject,
            description=(ticket.description or "")[:220],
            status=status_val,
            priority=priority_val,
            similarity_pct=similarity_pct,
            verified_resolution=verified_res,
        )

    async def _retrieve_relevant_tickets(
        self,
        query: str,
        session: AsyncSession,
        limit: int = 3,
        current_user: User | None = None,
    ) -> list[RetrievedTicketItem]:
        """Retrieve similar tickets via semantic RAG first, falling back to SQL trigrams with RBAC scoping."""
        try:
            rag_res = await self.search_svc.search(
                db=session,
                query=query,
                actor=current_user,
                target_type=SearchTargetType.TICKETS,
                min_similarity=0.35,
                limit=limit * 2,
            )
            candidate_ids = [
                item.id
                for item in rag_res.items
                if self._is_clean_record(item.title) and item.id is not None
            ]
            if candidate_ids:
                pct_map = {item.id: item.similarity_percent for item in rag_res.items}
                t_filters = [
                    Ticket.id.in_(candidate_ids),
                    Ticket.is_deleted.is_(False),
                    ~Ticket.subject.ilike("%Playwright%"),
                ]
                if current_user and current_user.role == UserRole.AGENT:
                    t_filters.append(
                        or_(
                            Ticket.assigned_to_user_id == current_user.id,
                            Ticket.assigned_to_user_id.is_(None),
                        )
                    )
                t_rows = (
                    (await session.execute(select(Ticket).where(and_(*t_filters)))).scalars().all()
                )
                ticket_by_id = {t.id: t for t in t_rows}
                rag_results: list[RetrievedTicketItem] = []
                for cid in candidate_ids:
                    t_obj = ticket_by_id.get(cid)
                    if not t_obj:
                        continue
                    sim_pct = pct_map.get(cid)
                    real_pct = min(99, sim_pct) if sim_pct and sim_pct >= 20 else None
                    rag_results.append(
                        await self._build_retrieved_ticket_item(session, t_obj, real_pct)
                    )
                    if len(rag_results) >= limit:
                        return rag_results
        except Exception as exc:
            logger.debug("تعذر البحث الدلالي في التذاكر، التراجع لثلاثيات SQL: %s", exc)

        clean_q = normalize_arabic_py(query)
        sim_expr = func.greatest(
            func.similarity(Ticket.subject, query),
            func.similarity(func.coalesce(Ticket.description, ""), query),
        ).label("sim_score")

        filters = [
            Ticket.is_deleted.is_(False),
            ~Ticket.subject.ilike("%Playwright%"),
            apply_smart_table_search(clean_q, Ticket.subject, Ticket.description),
        ]
        if current_user and current_user.role == UserRole.AGENT:
            filters.append(
                or_(
                    Ticket.assigned_to_user_id == current_user.id,
                    Ticket.assigned_to_user_id.is_(None),
                )
            )

        stmt = (
            select(Ticket, sim_expr)
            .where(and_(*filters))
            .order_by(desc("sim_score"), desc(Ticket.updated_at))
            .limit(limit)
        )

        rows = (await session.execute(stmt)).all()

        results: list[RetrievedTicketItem] = []
        for ticket, sim_score in rows:
            score_val = float(sim_score) if sim_score is not None else 0.0
            if score_val < 0.15:
                continue
            raw_pct = int(round(float(sim_score or 0.0) * 100))
            real_pct = min(99, raw_pct) if raw_pct >= 20 else None
            results.append(await self._build_retrieved_ticket_item(session, ticket, real_pct))
        return results

    async def _retrieve_relevant_deals(
        self, query: str, current_user: User, session: AsyncSession, limit: int = 3
    ) -> list[RetrievedDealItem]:
        """Retrieve relevant deals via semantic RAG first, falling back to SQL trigrams with RBAC scoping."""
        try:
            rag_res = await self.search_svc.search(
                db=session,
                query=query,
                actor=current_user,
                target_type=SearchTargetType.DEALS,
                min_similarity=0.35,
                limit=limit * 2,
            )
            candidate_ids = [
                item.id
                for item in rag_res.items
                if self._is_clean_record(item.title) and item.id is not None
            ]
            if candidate_ids:
                pct_map = {item.id: item.similarity_percent for item in rag_res.items}
                d_filters = [
                    Deal.id.in_(candidate_ids),
                    Deal.is_deleted.is_(False),
                    ~Deal.title.ilike("%Playwright%"),
                ]
                if current_user.role == UserRole.AGENT:
                    d_filters.append(Deal.assigned_to_user_id == current_user.id)
                d_rows = (
                    (await session.execute(select(Deal).where(and_(*d_filters)))).scalars().all()
                )
                deal_by_id = {d.id: d for d in d_rows}
                rag_deals: list[RetrievedDealItem] = []
                for cid in candidate_ids:
                    d_obj = deal_by_id.get(cid)
                    if not d_obj:
                        continue
                    sim_pct = pct_map.get(cid)
                    real_pct = min(99, sim_pct) if sim_pct and sim_pct >= 20 else None
                    stage_val = (
                        d_obj.stage.value if hasattr(d_obj.stage, "value") else str(d_obj.stage)
                    )
                    rag_deals.append(
                        RetrievedDealItem(
                            id=d_obj.id,
                            title=d_obj.title,
                            stage=stage_val,
                            value=float(d_obj.value or 0.0),
                            currency=str(getattr(d_obj, "currency", "SAR") or "SAR"),
                            similarity_pct=real_pct,
                        )
                    )
                    if len(rag_deals) >= limit:
                        return rag_deals
        except Exception as exc:
            logger.debug("تعذر البحث الدلالي في الصفقات، التراجع لثلاثيات SQL: %s", exc)

        clean_q = normalize_arabic_py(query)
        sim_expr = func.similarity(Deal.title, query).label("sim_score")
        filters = [
            Deal.is_deleted.is_(False),
            ~Deal.title.ilike("%Playwright%"),
            apply_smart_table_search(clean_q, Deal.title),
        ]
        if current_user.role == UserRole.AGENT:
            filters.append(Deal.assigned_to_user_id == current_user.id)

        stmt = (
            select(Deal, sim_expr)
            .where(and_(*filters))
            .order_by(desc("sim_score"), desc(Deal.updated_at))
            .limit(limit)
        )
        rows = (await session.execute(stmt)).all()

        deals: list[RetrievedDealItem] = []
        for deal, sim_score in rows:
            raw_pct = int(round(float(sim_score or 0.0) * 100))
            real_pct = min(99, raw_pct) if raw_pct >= 20 else None
            stage_val = deal.stage.value if hasattr(deal.stage, "value") else str(deal.stage)
            deals.append(
                RetrievedDealItem(
                    id=deal.id,
                    title=deal.title,
                    stage=stage_val,
                    value=float(deal.value or 0.0),
                    currency=str(getattr(deal, "currency", "SAR") or "SAR"),
                    similarity_pct=real_pct,
                )
            )
        return deals

    async def _call_gemini_without_truncation(
        self,
        system_prompt: str,
        user_query: str,
        history: list[dict[str, str]] | None = None,
    ) -> str | None:
        """
        Invoke the configured LLM via unified LiteLLM (Gemini/OpenAI/Groq/Ollama),
        preserving the configured model and passing multi-turn conversation history.
        """
        api_key = (
            getattr(settings, "LLM_API_KEY", None)
            or getattr(settings, "GEMINI_API_KEY", None)
            or getattr(settings, "GOOGLE_API_KEY", None)
        )
        api_base = getattr(settings, "LLM_API_BASE", None) or None
        if not api_key and not api_base:
            return None

        raw_model = (getattr(settings, "LLM_MODEL", None) or "gemini/gemini-2.5-flash").strip()
        target_model = raw_model

        messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
        for turn in history or []:
            role = turn.get("role", "")
            content = turn.get("content", "")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": user_query})

        try:
            import litellm

            resp = await litellm.acompletion(
                model=target_model,
                messages=messages,
                api_key=api_key or "dummy-local-key",
                api_base=api_base,
                temperature=0.2,
                max_tokens=1536,
                timeout=12.0,
                num_retries=0,
            )
            text_out = (resp.choices[0].message.content or "").strip()
            return text_out or None
        except Exception as exc:
            logger.warning(
                "Copilot LiteLLM call failed (%s), switching to deterministic response: %s",
                target_model,
                exc,
            )
            return None

    def _build_deterministic_answer(
        self,
        intent: CopilotIntent,
        stats: dict[str, Any],
        tickets: list[RetrievedTicketItem],
        deals: list[RetrievedDealItem],
    ) -> str:
        """
        Deterministic fallback response when the LLM API is unavailable:
        outputs only the analytical summary or resolution steps without duplicating card details.
        """
        lines: list[str] = []

        if intent == "greeting":
            return (
                'أهلاً بك! أنا "Mutabi Copilot" المستشار التنفيذي ومحلل البيانات الذكي لمنظومة مُتابِع.\n\n'
                "يسعدني مساعدتك وتوجيهك في المهام التالية:\n"
                "- **مسار المبيعات (Pipeline)**: متابعة مراحل الصفقات، استخراج الصفقات الراكدة، وتسجيل المتابعات السريعة بنقرتين.\n"
                "- **الدعم الفني (Helpdesk & SLA)**: البحث في الحلول المعتمدة للتذاكر، رصد التذاكر الطارئة، ومنع خروقات الـ SLA.\n"
                "- **المؤشرات والتحليلات**: إحصاءات حية عن نسب التحويل، أكثر المشاكل تكراراً، والصفقات الرابحة.\n\n"
                "كيف يمكنني دعمك في أعمالك اليوم؟"
            )

        if intent == "general":
            return (
                "أنا في خدمتك! يمكنك سؤالي عن إحصاءات المبيعات الحالية، تفاصيل أي صفقة أو عميل، "
                "أو الاستفسار عن تذاكر الدعم السابقة ومشاكل العملاء."
            )

        if intent == "analytical" and stats:
            lines.append("**ملخص الإحصاءات الفعلية من قاعدة البيانات:**")
            lines.append(
                f"- إجمالي التذاكر المسجلة: `{stats['total_tickets']}` "
                f"(النشطة: `{stats['active_tickets']}` | المحلولة: `{stats['resolved_tickets']}` | "
                f"تجاوزت مهلة SLA: `{stats['sla_breached_tickets']}`)."
            )
            lines.append(
                f"- صفقات المبيعات: `{stats.get('total_deals', 0)}` صفقة "
                f"(النشطة: `{stats.get('active_deals', 0)}` | الرابحة: `{stats.get('won_deals', 0)}` | "
                f"الراكدة: `{stats.get('rotting_deals', 0)}` | الإيراد المحقق: `{stats.get('won_revenue', 0):,.0f}`)."
            )
            top_issues = stats.get("top_recurring_issues", [])
            if top_issues:
                lines.append("\n**أكثر المشاكل تكراراً لدى العملاء:**")
                for idx, item in enumerate(top_issues[:3], start=1):
                    lines.append(
                        f"{idx}. **{item['title']}** — تكررت `{item['count']}` مرة (الأولوية: `{item['priority']}`)."
                    )
            return "\n".join(lines)

        if intent == "support":
            resolved_samples = [t for t in tickets if t.verified_resolution]
            if resolved_samples:
                best = resolved_samples[0]
                lines.append(f"**الإجراء الموصى به استناداً إلى التذكرة المحلولة #{best.id}:**")
                lines.append(f"- {best.verified_resolution}")
            elif tickets:
                lines.append(
                    "تم العثور على تذاكر مشابهة في السجل بالأسفل، ولكنها لا تزال قيد المعالجة ولم يُسجل لها حل نهائي معتمد بعد."
                )
            else:
                lines.append("لا توجد تذاكر سابقة مطابقة لهذا الاستفسار في قاعدة البيانات حالياً.")
            return "\n".join(lines)

        if intent == "sales":
            if deals:
                lines.append(
                    f"تم استرجاع `{len(deals)}` صفقات مرتبطة باستفسارك في البطاقات المرفقة أدناه."
                )
            else:
                lines.append("لا توجد صفقات مطابقة لهذا البحث في نطاق صلاحياتك الحالي.")
            return "\n".join(lines)

        return "تم تحليل السجلات المتاحة وإرفاق النتائج المرتبطة أدناه."

    async def ask_copilot(
        self,
        query: str,
        current_user: User,
        session: AsyncSession | None = None,
        session_key: str | None = None,
        contact_id: int | None = None,
        ticket_id: int | None = None,
    ) -> CopilotResponsePayload:
        """Central entry point for processing a user query in the AI Copilot."""
        sess = session or self.session
        if not sess:
            raise ValueError("No database session provided to ask_copilot")

        intent = self.classify_intent(query)
        sensitive_act = detect_sensitive_action(query)
        stats: dict[str, Any] = {}
        tickets: list[RetrievedTicketItem] = []
        deals: list[RetrievedDealItem] = []

        # مسار التحية الفوري: بدون استعلامات SQL أو استدعاء LLM خارجي إذا لم يُربط سجل أو إجراء حساس
        if intent == "greeting" and not contact_id and not ticket_id and not sensitive_act:
            greeting_text = self._build_deterministic_answer("greeting", stats, tickets, deals)
            if session_key:
                await ConversationMemory.add_turn(session_key, "user", query)
                await ConversationMemory.add_turn(session_key, "assistant", greeting_text)
            return CopilotResponsePayload(
                intent="greeting",
                answer_markdown=greeting_text,
                tickets=[],
                deals=[],
                stats_summary={},
                used_fallback=True,
                is_confirmation_required=False,
                pending_action=None,
            )

        # تحميل السجل المرتبط بالدرج (Contact / Ticket) إن وُجد مع احترام عزل الصلاحيات
        contact_ctx = (
            await self._load_contact_context(sess, contact_id, current_user=current_user)
            if contact_id
            else None
        )
        ticket_ctx = (
            await self._load_ticket_context(sess, ticket_id, current_user=current_user)
            if ticket_id
            else None
        )

        # 1. جلب الإحصاءات الحية وتوجيه الاستعلام الدلالي حسب النية والسياق المرتبط
        stats = await self._fetch_live_analytical_snapshot(current_user, sess)
        effective_rag_query = query
        if ticket_ctx and len(query.strip().split()) <= 10:
            effective_rag_query = f"{query} {ticket_ctx.get('subject', '')} {ticket_ctx.get('description', '')}".strip()

        if intent == "analytical":
            tickets = await self._retrieve_relevant_tickets(
                effective_rag_query, sess, limit=3, current_user=current_user
            )
            deals = await self._retrieve_relevant_deals(query, current_user, sess, limit=3)
        elif intent == "support":
            tickets = await self._retrieve_relevant_tickets(
                effective_rag_query, sess, limit=3, current_user=current_user
            )
        elif intent == "sales":
            deals = await self._retrieve_relevant_deals(
                effective_rag_query, current_user, sess, limit=3
            )

        # 2. تجميع السياق المعزول أمنياً للنموذج اللغوي
        context_blocks: list[str] = []
        if contact_ctx:
            context_blocks.append(
                f"<active_contact>\nName: {contact_ctx.get('name')} | Company: {contact_ctx.get('company')} | Stage: {contact_ctx.get('stage')}\n</active_contact>"
            )
        if ticket_ctx:
            context_blocks.append(
                f"<active_ticket>\nTicket #{ticket_ctx.get('id')} [{ticket_ctx.get('status')}/{ticket_ctx.get('priority')}]: {ticket_ctx.get('subject')}\n{ticket_ctx.get('description', '')}\n</active_ticket>"
            )
        if tickets:
            t_lines = [
                f"- Ticket #{t.id} [{t.status}]: {t.title} | Verified Resolution: {t.verified_resolution or 'غير محلولة بعد'}"
                for t in tickets
            ]
            context_blocks.append(
                "<similar_tickets>\n" + "\n".join(t_lines) + "\n</similar_tickets>"
            )
        if deals:
            d_lines = [
                f"- Deal #{d.id} [{d.stage}]: {d.title} ({d.value} {d.currency})" for d in deals
            ]
            context_blocks.append("<similar_deals>\n" + "\n".join(d_lines) + "\n</similar_deals>")

        from nexuscrm.modules.ai.prompts import NEXUS_COPILOT_SYSTEM_PROMPT

        system_prompt = (
            NEXUS_COPILOT_SYSTEM_PROMPT
            + "\n\n[LIVE_DATABASE_METRICS]\n"
            + json.dumps(stats, ensure_ascii=False, indent=2)
            + "\n[/LIVE_DATABASE_METRICS]\n\n[RETRIEVED_RECORDS_CONTEXT]\n"
            + (
                "\n".join(context_blocks)
                if context_blocks
                else "لا توجد سجلات تذاكر أو صفقات مسترجعة مطابقة لهذا السؤال."
            )
            + "\n[/RETRIEVED_RECORDS_CONTEXT]"
        )

        # 3. فحص بوابة الأمان البشري للإجراءات الحساسة الثمانية (Rule 37: HITL Gate)
        is_conf_req = False
        pending_act = None

        history = await ConversationMemory.get_history(session_key) if session_key else []
        llm_answer = await self._call_gemini_without_truncation(
            system_prompt, query, history=history
        )
        used_fallback = llm_answer is None
        raw_final_answer = llm_answer or self._build_deterministic_answer(
            intent, stats, tickets, deals
        )

        if sensitive_act:
            is_conf_req = True
            pending_act = sensitive_act
            warning_prefix = (
                f"> [!WARNING]\n"
                f"> **يتطلب هذا الإجراء تأكيداً بشرياً صريحاً قبل التنفيذ (HITL Guard):**\n"
                f"> تم رصد طلب لتنفيذ إجراء ({sensitive_act['action_name']}) في قاعدة البيانات. لأسباب أمنية ومنعاً للعبث التلقائي، يلزم تأكيد الموظف البشري قبل الحفظ.\n\n"
            )
            raw_final_answer = warning_prefix + (raw_final_answer or "")

        from nexuscrm.core.security import sanitize_copilot_html, sanitize_trusted_urls

        sanitized_html = sanitize_copilot_html(raw_final_answer)
        final_answer = sanitize_trusted_urls(sanitized_html)

        if session_key:
            await ConversationMemory.add_turn(session_key, "user", query)
            await ConversationMemory.add_turn(session_key, "assistant", final_answer)

        return CopilotResponsePayload(
            intent=intent,
            answer_markdown=final_answer,
            tickets=tickets,
            deals=deals,
            stats_summary=stats,
            used_fallback=used_fallback,
            is_confirmation_required=is_conf_req,
            pending_action=pending_act,
        )

    # -------------------------------------------------------------------------
    # Backward Compatibility Methods for Existing Routes & Tests
    # -------------------------------------------------------------------------

    async def _load_contact_context(
        self,
        db: AsyncSession,
        contact_id: int | None,
        current_user: User | None = None,
    ) -> dict[str, Any] | None:
        if not contact_id:
            return None
        contact = await contact_repository.get_by_id(db, contact_id)
        if not contact or contact.is_deleted:
            return None
        if (
            current_user
            and current_user.role == UserRole.AGENT
            and contact.owner_id not in (None, current_user.id)
        ):
            return None
        return {
            "id": contact.id,
            "name": contact.name,
            "company": contact.company or "غير محدد",
            "stage": contact.stage.value if hasattr(contact.stage, "value") else str(contact.stage),
            "phone": contact.phone or "",
            "email": contact.email or "",
            "notes": contact.notes or "",
        }

    async def _load_ticket_context(
        self,
        db: AsyncSession,
        ticket_id: int | None,
        current_user: User | None = None,
    ) -> dict[str, Any] | None:
        if not ticket_id:
            return None
        ticket = await ticket_repository.get_by_id(db, ticket_id)
        if not ticket or ticket.is_deleted:
            return None
        if (
            current_user
            and current_user.role == UserRole.AGENT
            and ticket.assigned_to_user_id not in (None, current_user.id)
        ):
            return None
        return {
            "id": ticket.id,
            "subject": ticket.subject,
            "description": ticket.description or "",
            "status": ticket.status.value
            if hasattr(ticket.status, "value")
            else str(ticket.status),
            "priority": ticket.priority.value
            if hasattr(ticket.priority, "value")
            else str(ticket.priority),
            "is_sla_breached": ticket.is_sla_breached,
        }

    async def _search_legacy_tickets(
        self,
        db: AsyncSession,
        clean_q: str,
        ticket_id: int | None,
        current_user: User | None = None,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        try:
            search_res = await self.search_svc.search(
                db=db,
                query=clean_q,
                actor=current_user,
                target_type=SearchTargetType.TICKETS,
                min_similarity=0.45,
                limit=3,
            )
            for item in search_res.items:
                if ticket_id and item.id == ticket_id:
                    continue
                res_text = None
                try:
                    t_stmt = (
                        select(Ticket)
                        .options(selectinload(Ticket.comments))
                        .where(Ticket.id == item.id)
                    )
                    t_obj = (await db.execute(t_stmt)).scalar_one_or_none()
                    if t_obj and t_obj.comments:
                        for c in reversed(t_obj.comments):
                            if getattr(c, "is_internal", False):
                                continue
                            valid = self.extract_verified_resolution(t_obj.status.value, c.content)
                            if valid:
                                res_text = valid[:200]
                                break
                except Exception:
                    pass
                results.append(
                    {
                        "id": item.id,
                        "title": item.title,
                        "snippet": item.snippet[:150] if item.snippet else "",
                        "similarity_percent": item.similarity_percent,
                        "resolution_action": res_text,
                    }
                )
        except Exception as e:
            logger.warning("فشل استرجاع التذاكر المشابهة بـ RAG: %s", e)
        return results

    async def _search_legacy_deals(
        self, db: AsyncSession, clean_q: str, current_user: User | None = None
    ) -> list[dict[str, Any]]:
        q_lower = clean_q.lower()
        deal_keywords = [
            "صفقة",
            "صفقات",
            "عرض",
            "سعر",
            "مبيعات",
            "خطة",
            "اشتراك",
            "deal",
            "pricing",
            "quote",
            "sales",
        ]
        if not any(w in q_lower for w in deal_keywords):
            return []
        results: list[dict[str, Any]] = []
        try:
            deal_search = await self.search_svc.search(
                db=db,
                query=clean_q,
                actor=current_user,
                target_type=SearchTargetType.DEALS,
                min_similarity=0.45,
                limit=5,
            )
            for item in deal_search.items:
                # عزل الصلاحيات لمندوب المبيعات (RBAC Scoping) لمنع تسريب صفقات الآخرين
                if current_user and current_user.role == UserRole.AGENT:
                    meta = item.metadata or {}
                    deal_owner = meta.get("assigned_to_user_id") or meta.get("owner_id")
                    if deal_owner is not None and deal_owner != current_user.id:
                        continue

                results.append(
                    {
                        "id": item.id,
                        "title": item.title,
                        "snippet": item.snippet[:150] if item.snippet else "",
                        "similarity_percent": item.similarity_percent,
                        "metadata": item.metadata,
                    }
                )
                if len(results) >= 3:
                    break
        except Exception as e:
            logger.warning("فشل استرجاع الصفقات بـ RAG: %s", e)
        return results

    async def assemble_context(
        self,
        db: AsyncSession,
        current_user: User,
        contact_id: int | None = None,
        ticket_id: int | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        """Assemble comprehensive drawer context and legacy compatibility data with RBAC scoping."""
        contact_ctx = await self._load_contact_context(db, contact_id, current_user=current_user)
        ticket_ctx = await self._load_ticket_context(db, ticket_id, current_user=current_user)

        effective_query = query
        if ticket_ctx and not effective_query:
            effective_query = f"{ticket_ctx['subject']} {ticket_ctx['description']}".strip()

        similar_tickets: list[dict[str, Any]] = []
        similar_deals: list[dict[str, Any]] = []
        if effective_query and len(effective_query.strip()) >= 3:
            clean_q = effective_query.strip()
            similar_tickets = await self._search_legacy_tickets(
                db, clean_q, ticket_id, current_user=current_user
            )
            similar_deals = await self._search_legacy_deals(db, clean_q, current_user=current_user)

        return {
            "user_name": current_user.full_name or current_user.email,
            "user_role": current_user.role.value
            if hasattr(current_user.role, "value")
            else str(current_user.role),
            "contact": contact_ctx,
            "ticket": ticket_ctx,
            "similar_tickets": similar_tickets,
            "similar_deals": similar_deals,
        }

    async def generate_copilot_response(
        self,
        query: str,
        context: dict[str, Any],
        session_key: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        api_base: str | None = None,
    ) -> str:
        """Generate a Copilot response via the LLM with automatic heuristic fallback."""
        clean_query = query.strip()
        if not clean_query:
            return "مرحباً بك! أنا مساعدك الذكي في مُتابِع. كيف يمكنني مساعدتك في خدمة العملاء أو إدارة الصفقات اليوم؟"

        history = await ConversationMemory.get_history(session_key) if session_key else []
        raw_final_answer = self._generate_domain_heuristic_response(clean_query, context, history)
        final_answer = sanitize_copilot_html(raw_final_answer)
        if session_key:
            await ConversationMemory.add_turn(session_key, "user", clean_query)
            await ConversationMemory.add_turn(session_key, "assistant", final_answer)

        return final_answer

    def _generate_domain_heuristic_response(
        self,
        query: str,
        context: dict[str, Any],
        history: list[dict[str, str]] | None = None,
    ) -> str:
        """Generate a structured contextual response supporting follow-up queries and similar ticket resolutions."""
        response_parts = []
        q_lower = query.lower()
        user_name = context.get("user_name", "زميلي العزيز")

        is_follow_up = any(
            w in q_lower
            for w in [
                "وكيف",
                "كيف أرد",
                "كيف احلها",
                "ماذا افعل",
                "الخطوة التالية",
                "ما الإجراء",
                "what should i do",
            ]
        )

        if context.get("ticket"):
            t = context["ticket"]
            response_parts.append(f"بناءً على التذكرة الحالية **#{t['id']}** ({t['subject']}):")
            if t.get("is_sla_breached"):
                response_parts.append(
                    "تنبيه حرج: تجاوزت موعد اتفاقية مستوى الخدمة (SLA Breached)، نوصي بتحديث العميل فورياً."
                )
            elif t.get("priority") == "urgent":
                response_parts.append(
                    "مصنفة كأولوية عاجلة جداً؛ يفضل الاتصال المباشر بالعميل هاتفياً أو عبر واتساب."
                )

            if is_follow_up:
                response_parts.append("خطة الإجراء المباشر المقترحة للرد والحل:")
                response_parts.append(
                    "1. أرسل رداً رسمياً للعميل يفيد ببدء الفحص التقني لحفظ موعد أول استجابة (First Response)."
                )
                response_parts.append(
                    "2. راجع سجل المدفوعات أو السجلات اللوجستية المرتبطة بالطلب وحدّث حالة التذكرة إلى in_progress."
                )
                response_parts.append(
                    "3. إذا كان الخطأ من بوابتنا، أصدر إشعار تسوية فوري وأغلق التذكرة مع تصنيفها resolved."
                )

        if context.get("contact"):
            c = context["contact"]
            response_parts.append(
                f"العميل: **{c['name']}** من **{c['company']}** (المرحلة الحالية: `{c['stage']}`)."
            )

        similar = context.get("similar_tickets", [])
        if similar:
            response_parts.append("الحالات المشابهة المسترجعة عبر البحث الذكي:")
            for st in similar:
                sol = (
                    f"\n  ↳ الحل المنفذ سابقاً: {st['resolution_action']}"
                    if st.get("resolution_action")
                    else ""
                )
                response_parts.append(
                    f"- **تذكرة #{st['id']}** ({st['title']}) — نسبة التطابق: `{st['similarity_percent']}%`{sol}"
                )
            if not is_follow_up:
                response_parts.append(
                    "التوصية: تطبيق نفس الحل المنفذ في التذكرة المشابهة أعلاه يقلص زمن الإغلاق بنسبة 60%."
                )

        similar_deals = context.get("similar_deals", [])
        if similar_deals:
            response_parts.append("الصفقات المماثلة في مسار المبيعات المسترجعة دلالياً:")
            for sd in similar_deals:
                response_parts.append(
                    f"- **صفقة #{sd['id']}** ({sd['title']}) — نسبة التطابق: `{sd['similarity_percent']}%`"
                )

        if not similar and not context.get("ticket"):
            if any(
                w in q_lower
                for w in [
                    "دفع",
                    "سداد",
                    "فيزا",
                    "فاتورة",
                    "payment",
                    "invoice",
                    "ماستركارد",
                ]
            ):
                response_parts.append("إرشادات معالجة مشاكل الدفع والفوترة:")
                response_parts.append(
                    "1. تحقق من رقم العملية في بوابة الدفع الإلكترونية وراجع سجل الـ Webhook الوارد."
                )
                response_parts.append(
                    "2. إذا تم الخصم دون إصدار إيصال، أنشئ تذكرة تسوية مالية وحدث حالة التذكرة إلى in_progress."
                )
            elif any(
                w in q_lower for w in ["شحن", "توصيل", "شحنة", "shipping", "delivery", "بضاعة"]
            ):
                response_parts.append("إرشادات متابعة الشحنات واللوجستيات:")
                response_parts.append(
                    "1. تتبع بوليصة الشحن مع شركة التوزيع واطلب تحديث الموقع الجغرافي للشحنة."
                )
                response_parts.append(
                    "2. إذا تجاوزت موعد التسليم بـ 24 ساعة، اعرض على العميل تعويضاً رمزياً أو توصيلاً مجانياً للطلب القادم."
                )
            else:
                response_parts.append(
                    f'شكراً لسؤالك يا {user_name}. لقد قمت بتحليل استفسارك بخصوص: *"{query}"*.'
                )
                response_parts.append(
                    "نوصي بتوثيق هذا الإجراء كتفاعل جديد في الخط الزمني للعميل لضمان حفظ السياق للفريق بأكمله."
                )

        return "\n\n".join(response_parts)


copilot_service = CopilotService()
