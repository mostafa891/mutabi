"""
Semantic and hybrid search service.
Coordinates query embedding generation, repository queries, and result ranking.
"""

import logging
import math
import time
from urllib.parse import quote

from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.embedding_service import EmbeddingService
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.search.repository import SearchRepository, search_repository
from nexuscrm.modules.search.schemas import SearchResponse, SearchResultItem, SearchTargetType

logger = logging.getLogger(__name__)


def _safe_score_and_pct(
    score: float | None,
    default: float = 0.70,
    is_rrf: bool = False,
) -> tuple[float, int]:
    """Safely convert a similarity or RRF score to a normalized score and percentage, guarding against NaN/None."""
    if score is None or math.isnan(score):
        clean_score = default
    else:
        clean_score = float(score)

    # إذا كانت الدرجة ناتجة من دمج RRF الترتيبي صراحة، تُطبع بنطاق نسبي بديهي للواجهة
    if is_rrf and 0.0 < clean_score < 0.15:
        pct = max(55, min(99, int(round((clean_score / 0.045) * 95))))
        clean_score = round(pct / 100.0, 3)
    else:
        pct = max(0, min(100, int(round(clean_score * 100))))
    return round(clean_score, 3), pct


class SearchService:
    """Service orchestrating semantic and hybrid search queries and result aggregation."""

    def __init__(self, repo: SearchRepository = search_repository):
        self.repo = repo

    async def _search_ticket_items(
        self,
        db: AsyncSession,
        query_vector: list[float],
        clean_query: str,
        min_similarity: float,
        limit: int,
        actor: User | None = None,
    ) -> list[SearchResultItem]:
        ticket_rows = []
        used_rrf = False
        try:
            ticket_rows = await self.repo.search_tickets_rrf(
                db=db,
                query_text=clean_query,
                query_vector=query_vector,
                limit=limit,
                actor=actor,
            )
            if ticket_rows:
                used_rrf = True
        except Exception:
            ticket_rows = []

        if not ticket_rows:
            ticket_rows = await self.repo.search_tickets(
                db=db,
                query_vector=query_vector,
                query_text=clean_query,
                min_similarity=min_similarity,
                limit=limit,
                actor=actor,
            )
            used_rrf = False

        items: list[SearchResultItem] = []
        for ticket, score in ticket_rows:
            is_rrf_row = bool(used_rrf and score is not None and 0.0 < float(score) < 0.15)
            clean_score, pct = _safe_score_and_pct(score, default=0.75, is_rrf=is_rrf_row)
            variant = "success" if pct >= 80 else ("warning" if pct >= 65 else "neutral")
            snippet = (
                ticket.description[:250] if ticket.description else "لا يوجد وصف إضافي للتذكرة."
            )
            items.append(
                SearchResultItem(
                    id=ticket.id,
                    target_type="ticket",
                    type_label="تذكرة دعم فني",
                    title=ticket.subject,
                    snippet=snippet,
                    similarity_score=clean_score,
                    similarity_percent=pct,
                    badge_variant=variant,
                    url=f"/tickets?search={quote(ticket.subject, safe='')}",
                    created_at=ticket.created_at,
                    contact_name=ticket.contact.name if ticket.contact else None,
                    match_reason="بحث هجين (RRF)" if is_rrf_row else "تطابق دلالي بالمعنى",
                    metadata={
                        "status": ticket.status.value,
                        "priority": ticket.priority.value,
                    },
                )
            )
        return items

    async def _search_interaction_items(
        self,
        db: AsyncSession,
        query_vector: list[float],
        clean_query: str,
        min_similarity: float,
        limit: int,
        actor: User | None = None,
    ) -> list[SearchResultItem]:
        interaction_rows = await self.repo.search_interactions(
            db=db,
            query_vector=query_vector,
            query_text=clean_query,
            min_similarity=min_similarity,
            limit=limit,
            actor=actor,
        )
        items: list[SearchResultItem] = []
        for inter, score in interaction_rows:
            clean_score, pct = _safe_score_and_pct(score, default=0.70)
            variant = "primary" if pct >= 80 else ("secondary" if pct >= 65 else "neutral")
            title = inter.summary or f"محادثة عبر {inter.channel.value}"
            snippet = inter.raw_text[:250] if inter.raw_text else ""
            url = f"/contacts/{inter.contact_id}" if inter.contact_id else "/contacts"
            items.append(
                SearchResultItem(
                    id=inter.id,
                    target_type="interaction",
                    type_label="محادثة / تفاعل",
                    title=title,
                    snippet=snippet,
                    similarity_score=clean_score,
                    similarity_percent=pct,
                    badge_variant=variant,
                    url=url,
                    created_at=inter.created_at,
                    contact_name=inter.contact.name if inter.contact else None,
                    match_reason="تطابق دلالي بالمعنى",
                    metadata={
                        "channel": inter.channel.value,
                    },
                )
            )
        return items

    async def _search_contact_items(
        self,
        db: AsyncSession,
        query_vector: list[float],
        clean_query: str,
        min_similarity: float,
        limit: int,
        actor: User | None = None,
    ) -> list[SearchResultItem]:
        # محاولة البحث عبر محرك RRF الثلاثي الهجين أولاً لدقة استرجاع وسرعة فائقة
        contact_rows = []
        used_rrf = False
        try:
            contact_rows = await self.repo.search_contacts_rrf(
                db=db,
                query_text=clean_query,
                query_vector=query_vector,
                limit=limit,
                actor=actor,
            )
            if contact_rows:
                used_rrf = True
        except Exception:
            contact_rows = []

        if not contact_rows:
            contact_rows = await self.repo.search_contacts(
                db=db,
                query_vector=query_vector,
                query_text=clean_query,
                min_similarity=min_similarity,
                limit=limit,
                actor=actor,
            )
            used_rrf = False
        items: list[SearchResultItem] = []
        for contact, score in contact_rows:
            is_rrf_row = bool(used_rrf and score is not None and 0.0 < float(score) < 0.15)
            clean_score, pct = _safe_score_and_pct(score, default=0.70, is_rrf=is_rrf_row)
            variant = "info" if pct >= 80 else ("secondary" if pct >= 65 else "neutral")
            title = f"{contact.name} ({contact.company})" if contact.company else contact.name
            snippet_parts = []
            if contact.job_title:
                snippet_parts.append(contact.job_title)
            if contact.notes:
                snippet_parts.append(contact.notes[:180])
            elif contact.phone or contact.email:
                snippet_parts.append(f"{contact.phone or ''} | {contact.email or ''}")
            snippet = " — ".join(snippet_parts) if snippet_parts else "لا توجد ملاحظات مسجلة."
            url = f"/contacts/{contact.id}"
            items.append(
                SearchResultItem(
                    id=contact.id,
                    target_type="contact",
                    type_label="عميل",
                    title=title,
                    snippet=snippet,
                    similarity_score=clean_score,
                    similarity_percent=pct,
                    badge_variant=variant,
                    url=url,
                    created_at=contact.created_at,
                    contact_name=contact.name,
                    match_reason="بحث هجين (RRF)" if is_rrf_row else "تطابق دلالي بالمعنى",
                    metadata={
                        "stage": contact.stage.value,
                        "source": contact.source.value,
                        "phone": contact.phone or "",
                        "email": contact.email or "",
                        "company": contact.company or "",
                    },
                )
            )
        return items

    async def _search_deal_items(
        self,
        db: AsyncSession,
        query_vector: list[float],
        clean_query: str,
        min_similarity: float,
        limit: int,
        actor: User | None = None,
    ) -> list[SearchResultItem]:
        deal_rows = []
        used_rrf = False
        try:
            deal_rows = await self.repo.search_deals_rrf(
                db=db,
                query_text=clean_query,
                query_vector=query_vector,
                limit=limit,
                actor=actor,
            )
            if deal_rows:
                used_rrf = True
        except Exception:
            deal_rows = []

        if not deal_rows:
            deal_rows = await self.repo.search_deals(
                db=db,
                query_vector=query_vector,
                query_text=clean_query,
                min_similarity=min_similarity,
                limit=limit,
                actor=actor,
            )
            used_rrf = False

        items: list[SearchResultItem] = []
        for deal, score in deal_rows:
            is_rrf_row = bool(used_rrf and score is not None and 0.0 < float(score) < 0.15)
            clean_score, pct = _safe_score_and_pct(score, default=0.70, is_rrf=is_rrf_row)
            variant = "accent" if pct >= 80 else ("secondary" if pct >= 65 else "neutral")
            title = f"{deal.title} ({deal.value:,.2f} {deal.currency})"
            snippet_parts = []
            if deal.stage:
                stage_val = deal.stage.value if hasattr(deal.stage, "value") else str(deal.stage)
                snippet_parts.append(f"المرحلة: {stage_val}")
            if deal.notes:
                snippet_parts.append(deal.notes[:180])
            if deal.lost_reason:
                snippet_parts.append(f"سبب الخسارة: {deal.lost_reason}")
            snippet = " — ".join(snippet_parts) if snippet_parts else "صفقة مسجلة في مسار المبيعات."
            url = f"/pipeline/deals/{deal.id}"
            items.append(
                SearchResultItem(
                    id=deal.id,
                    target_type="deal",
                    type_label="صفقة بيعية",
                    title=title,
                    snippet=snippet,
                    similarity_score=clean_score,
                    similarity_percent=pct,
                    badge_variant=variant,
                    url=url,
                    created_at=deal.created_at,
                    contact_name=deal.contact.name if deal.contact else None,
                    match_reason="بحث هجين (RRF)" if is_rrf_row else "تطابق دلالي بالمعنى",
                    metadata={
                        "stage": deal.stage.value
                        if hasattr(deal.stage, "value")
                        else str(deal.stage),
                        "value": str(deal.value),
                        "currency": deal.currency,
                    },
                )
            )
        return items

    async def search(
        self,
        db: AsyncSession,
        query: str,
        actor: User | None = None,
        target_type: SearchTargetType = SearchTargetType.ALL,
        min_similarity: float = 0.50,
        limit: int = 30,
        text_only: bool = False,
    ) -> SearchResponse:
        """
        Execute a search query:
        1. Embed the query into a 384-dimensional vector via EmbeddingService (unless text_only is True).
        2. Query the target repositories per target_type (an empty vector triggers text-only matching).
        3. Merge results and sort by similarity score descending.
        4. Measure execution latency in milliseconds.

        text_only provides an instant path without loading the embedding model or calling
        external APIs, suitable for Omnibar typeahead.
        """
        start_time = time.perf_counter()
        clean_query = query.strip()
        if not clean_query:
            return SearchResponse(
                query="",
                target_type=target_type,
                total_results=0,
                execution_time_ms=0.0,
                items=[],
            )

        # المتجه الفارغ => المستودع ينفذ ILIKE/Trigram فقط (بحث نصي فوري، بلا تحميل نموذج)
        query_vector = [] if text_only else await EmbeddingService.embed_query(clean_query)
        items: list[SearchResultItem] = []

        if target_type in (SearchTargetType.ALL, SearchTargetType.TICKETS):
            items.extend(
                await self._search_ticket_items(
                    db, query_vector, clean_query, min_similarity, limit, actor=actor
                )
            )

        if target_type in (SearchTargetType.ALL, SearchTargetType.INTERACTIONS):
            items.extend(
                await self._search_interaction_items(
                    db, query_vector, clean_query, min_similarity, limit, actor=actor
                )
            )

        if target_type in (SearchTargetType.ALL, SearchTargetType.CONTACTS):
            items.extend(
                await self._search_contact_items(
                    db, query_vector, clean_query, min_similarity, limit, actor=actor
                )
            )

        if target_type in (SearchTargetType.ALL, SearchTargetType.DEALS):
            items.extend(
                await self._search_deal_items(
                    db, query_vector, clean_query, min_similarity, limit, actor=actor
                )
            )

        items.sort(key=lambda x: x.similarity_score, reverse=True)
        final_items = items[:limit]

        exec_time = round((time.perf_counter() - start_time) * 1000, 2)
        logger.info(
            "اكتمل البحث الدلالي بنجاح [الاستعلام: '%s', النتائج: %d, الزمن: %s ms]",
            clean_query,
            len(final_items),
            exec_time,
        )

        return SearchResponse(
            query=clean_query,
            target_type=target_type,
            total_results=len(final_items),
            execution_time_ms=exec_time,
            items=final_items,
        )


search_service = SearchService(repo=search_repository)
