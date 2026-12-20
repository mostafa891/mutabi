"""
PostgreSQL repository for semantic and hybrid search queries.
Uses pgvector HNSW indexes with cosine distance alongside ILIKE, trigram, and FTS matching.
"""

import re

from sqlalchemy import and_, case, literal, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactEmbedding
from nexuscrm.modules.interactions.models import Interaction, InteractionEmbedding
from nexuscrm.modules.pipeline.models import Deal, DealEmbedding
from nexuscrm.modules.tickets.models import Ticket, TicketEmbedding


def _build_safe_arabic_regex(token: str) -> str | None:
    """Build an escaped regex matching Arabic letter variants (alef hamza, teh marbuta, alef maksura)."""
    escaped = re.escape(token)
    has_arabic = bool(re.search(r"[\u0600-\u06FF]", token))
    if not has_arabic:
        return None

    pattern = escaped
    pattern = re.sub(r"[إأآٱا]", "[إأآا]", pattern)
    pattern = re.sub(r"[ةه]", "[ةه]", pattern)
    pattern = re.sub(r"[يى]", "[يى]", pattern)
    return pattern if pattern != escaped else None


def _normalize_arabic_for_sql(text_val: str) -> str:
    """Normalize Arabic alef, teh marbuta, and alef maksura to match PostgreSQL translate()."""
    return re.sub(r"[إأآٱ]", "ا", text_val).replace("ة", "ه").replace("ى", "ي")


class SearchRepository:
    """Repository for semantic and hybrid search queries across PostgreSQL tables."""

    async def search_tickets(
        self,
        db: AsyncSession,
        query_vector: list[float],
        query_text: str | None = None,
        min_similarity: float = 0.50,
        limit: int = 25,
        actor: User | None = None,
    ) -> list[tuple[Ticket, float]]:
        """
        Hybrid search across support tickets:
        1. Computes semantic cosine similarity when a query vector is available.
        2. Combines direct ILIKE text matching on subject and description.
        3. Excludes soft-deleted tickets.
        """
        has_valid_vec = bool(query_vector and any(f != 0.0 for f in query_vector))
        if has_valid_vec:
            distance_expr = TicketEmbedding.embedding.cosine_distance(query_vector)
            similarity_expr = case(
                (TicketEmbedding.embedding.is_not(None), 1.0 - distance_expr),
                else_=0.75,
            ).label("similarity")
        else:
            similarity_expr = literal(0.75).label("similarity")

        match_conditions = []
        if has_valid_vec:
            match_conditions.append(
                and_(
                    TicketEmbedding.embedding.is_not(None),
                    (1.0 - distance_expr) >= min_similarity,
                )
            )

        if query_text and query_text.strip():
            raw_q = query_text.strip()
            match_conditions.append(Ticket.subject.ilike(f"%{raw_q}%"))
            match_conditions.append(Ticket.description.ilike(f"%{raw_q}%"))
            # تفكيك الكلمات المفتاحية الأساسية للبحث المتقاطع
            tokens = [t.strip() for t in re.split(r"[\s,\.-]+", raw_q) if len(t.strip()) >= 3]
            for token in tokens:
                match_conditions.append(Ticket.subject.ilike(f"%{token}%"))
                match_conditions.append(Ticket.description.ilike(f"%{token}%"))
                safe_pat = _build_safe_arabic_regex(token)
                if safe_pat:
                    match_conditions.append(Ticket.subject.op("~*")(safe_pat))
                    match_conditions.append(Ticket.description.op("~*")(safe_pat))

        if not match_conditions:
            return []

        where_conditions = [Ticket.is_deleted.is_(False), or_(*match_conditions)]
        if actor and getattr(actor, "role", None) not in (UserRole.ADMIN, UserRole.ROOT):
            where_conditions.append(
                or_(
                    Ticket.assigned_to_user_id == actor.id,
                    Ticket.assigned_to_user_id.is_(None),
                )
            )

        stmt = (
            select(Ticket, similarity_expr)
            .outerjoin(TicketEmbedding, Ticket.id == TicketEmbedding.ticket_id)
            .options(
                selectinload(Ticket.contact.and_(Contact.is_deleted.is_(False))),
                selectinload(Ticket.assigned_to),
            )
            .where(*where_conditions)
            .order_by(similarity_expr.desc())
            .limit(limit)
        )

        result = await db.execute(stmt)
        return [(row[0], float(row[1])) for row in result.all()]

    async def search_tickets_rrf(
        self,
        db: AsyncSession,
        query_text: str,
        query_vector: list[float] | None = None,
        limit: int = 25,
        actor: User | None = None,
    ) -> list[tuple[Ticket, float]]:
        """
        Three-way hybrid search using Reciprocal Rank Fusion (RRF) for support tickets:
        1. Partial subject/description matching via pg_trgm.
        2. Full-text search ranking via FTS (ts_rank_cd).
        3. Semantic similarity via pgvector cosine distance.
        """
        clean_q = query_text.strip() if query_text else ""
        if not clean_q:
            return []

        has_vec = bool(query_vector and any(f != 0.0 for f in query_vector))
        vector_str = f"[{','.join(str(f) for f in query_vector)}]" if has_vec else ""

        is_admin = not actor or getattr(actor, "role", None) in (UserRole.ADMIN, UserRole.ROOT)
        actor_id = getattr(actor, "id", None)
        norm_q = _normalize_arabic_for_sql(clean_q)

        sql = f"""
        WITH
        trgm_matches AS (
            SELECT id,
                   ROW_NUMBER() OVER (
                       ORDER BY GREATEST(
                           similarity(subject, :query),
                           similarity(COALESCE(description, ''), :query),
                           word_similarity(:norm_query, translate(COALESCE(subject, ''), 'إأآٱةى', 'اااهي')),
                           word_similarity(:norm_query, translate(COALESCE(description, ''), 'إأآٱةى', 'اااهي'))
                       ) DESC
                   ) as r_trgm
            FROM tickets
            WHERE is_deleted = false
              AND (:is_admin = true OR assigned_to_user_id = :actor_id OR assigned_to_user_id IS NULL)
              AND (
                  similarity(subject, :query) > 0.25
                  OR similarity(COALESCE(description, ''), :query) > 0.25
                  OR word_similarity(:norm_query, translate(COALESCE(subject, ''), 'إأآٱةى', 'اااهي')) > 0.35
                  OR word_similarity(:norm_query, translate(COALESCE(description, ''), 'إأآٱةى', 'اااهي')) > 0.35
              )
            LIMIT 40
        ),
        fts_matches AS (
            SELECT id,
                   ROW_NUMBER() OVER (ORDER BY ts_rank_cd(to_tsvector('simple', COALESCE(subject, '') || ' ' || COALESCE(description, '')), plainto_tsquery('simple', :query)) DESC) as r_fts
            FROM tickets
            WHERE is_deleted = false
              AND (:is_admin = true OR assigned_to_user_id = :actor_id OR assigned_to_user_id IS NULL)
              AND to_tsvector('simple', COALESCE(subject, '') || ' ' || COALESCE(description, '')) @@ plainto_tsquery('simple', :query)
            LIMIT 40
        )
        {
            '''
        , vec_matches AS (
            SELECT t.id,
                   ROW_NUMBER() OVER (ORDER BY te.embedding <=> CAST(:vector_str AS vector)) as r_vec
            FROM tickets t
            JOIN ticket_embeddings te ON t.id = te.ticket_id
            WHERE t.is_deleted = false AND te.embedding IS NOT NULL
              AND (:is_admin = true OR t.assigned_to_user_id = :actor_id OR t.assigned_to_user_id IS NULL)
              AND (te.embedding <=> CAST(:vector_str AS vector)) < 0.42
            LIMIT 40
        )'''
            if has_vec
            else ""
        }
        , combined_scores AS (
            SELECT id, 1.0 / (60.0 + r_trgm) as score FROM trgm_matches
            UNION ALL
            SELECT id, 1.0 / (60.0 + r_fts) as score FROM fts_matches
            {
            '''UNION ALL SELECT id, 1.0 / (60.0 + r_vec) as score FROM vec_matches'''
            if has_vec
            else ""
        }
        ),
        rrf_final AS (
            SELECT id, SUM(score) as total_rrf
            FROM combined_scores
            GROUP BY id
            ORDER BY total_rrf DESC
            LIMIT :limit
        )
        SELECT t.id, r.total_rrf
        FROM rrf_final r
        JOIN tickets t ON t.id = r.id
        ORDER BY r.total_rrf DESC;
        """

        try:
            params = {
                "query": clean_q,
                "norm_query": norm_q,
                "limit": limit,
                "is_admin": is_admin,
                "actor_id": actor_id,
            }
            if has_vec:
                params["vector_str"] = vector_str
            res = await db.execute(text(sql), params)
            rows = res.all()
            if not rows:
                return await self.search_tickets(
                    db, query_vector or [], clean_q, limit=limit, actor=actor
                )

            ticket_ids = [r[0] for r in rows]
            scores_map = {r[0]: float(r[1]) for r in rows}

            tickets_res = await db.execute(
                select(Ticket)
                .options(
                    selectinload(Ticket.contact.and_(Contact.is_deleted.is_(False))),
                    selectinload(Ticket.assigned_to),
                )
                .where(Ticket.id.in_(ticket_ids))
            )
            tickets_dict = {t.id: t for t in tickets_res.scalars().all()}

            results = []
            for tid in ticket_ids:
                if tid in tickets_dict:
                    results.append((tickets_dict[tid], scores_map[tid]))
            return results
        except Exception:
            try:
                await db.rollback()
            except Exception:
                pass
            return await self.search_tickets(
                db, query_vector or [], clean_q, limit=limit, actor=actor
            )

    async def search_interactions(
        self,
        db: AsyncSession,
        query_vector: list[float],
        query_text: str | None = None,
        min_similarity: float = 0.50,
        limit: int = 25,
        actor: User | None = None,
    ) -> list[tuple[Interaction, float]]:
        """
        Hybrid search across customer interactions:
        1. Computes semantic cosine similarity when a query vector is available.
        2. Combines direct text matching on summary and raw_text.
        3. Excludes soft-deleted interactions.
        """
        has_valid_vec = bool(query_vector and any(f != 0.0 for f in query_vector))
        if has_valid_vec:
            distance_expr = InteractionEmbedding.embedding.cosine_distance(query_vector)
            similarity_expr = case(
                (InteractionEmbedding.embedding.is_not(None), 1.0 - distance_expr),
                else_=0.75,
            ).label("similarity")
        else:
            similarity_expr = literal(0.75).label("similarity")

        match_conditions = []
        if has_valid_vec:
            match_conditions.append(
                and_(
                    InteractionEmbedding.embedding.is_not(None),
                    (1.0 - distance_expr) >= min_similarity,
                )
            )

        if query_text and query_text.strip():
            raw_q = query_text.strip()
            match_conditions.append(Interaction.summary.ilike(f"%{raw_q}%"))
            match_conditions.append(Interaction.raw_text.ilike(f"%{raw_q}%"))
            tokens = [t.strip() for t in re.split(r"[\s,\.-]+", raw_q) if len(t.strip()) >= 3]
            for token in tokens:
                match_conditions.append(Interaction.summary.ilike(f"%{token}%"))
                match_conditions.append(Interaction.raw_text.ilike(f"%{token}%"))
                safe_pat = _build_safe_arabic_regex(token)
                if safe_pat:
                    match_conditions.append(Interaction.summary.op("~*")(safe_pat))
                    match_conditions.append(Interaction.raw_text.op("~*")(safe_pat))

        if not match_conditions:
            return []

        where_conditions = [Interaction.is_deleted.is_(False), or_(*match_conditions)]
        if actor and getattr(actor, "role", None) not in (UserRole.ADMIN, UserRole.ROOT):
            where_conditions.append(Interaction.user_id == actor.id)

        stmt = (
            select(Interaction, similarity_expr)
            .outerjoin(InteractionEmbedding, Interaction.id == InteractionEmbedding.interaction_id)
            .options(
                selectinload(Interaction.contact.and_(Contact.is_deleted.is_(False))),
                selectinload(Interaction.user),
            )
            .where(*where_conditions)
            .order_by(similarity_expr.desc())
            .limit(limit)
        )

        result = await db.execute(stmt)
        return [(row[0], float(row[1])) for row in result.all()]

    async def search_contacts(
        self,
        db: AsyncSession,
        query_vector: list[float],
        query_text: str | None = None,
        min_similarity: float = 0.50,
        limit: int = 25,
        actor: User | None = None,
    ) -> list[tuple[Contact, float]]:
        """
        Hybrid search across contacts:
        1. Computes semantic cosine similarity when a query vector is available.
        2. Combines direct text matching on name, company, notes, and job_title.
        3. Excludes soft-deleted contacts.
        """
        has_valid_vec = bool(query_vector and any(f != 0.0 for f in query_vector))
        if has_valid_vec:
            distance_expr = ContactEmbedding.embedding.cosine_distance(query_vector)
            similarity_expr = case(
                (ContactEmbedding.embedding.is_not(None), 1.0 - distance_expr),
                else_=0.75,
            ).label("similarity")
        else:
            similarity_expr = literal(0.75).label("similarity")

        match_conditions = []
        if has_valid_vec:
            match_conditions.append(
                and_(
                    ContactEmbedding.embedding.is_not(None),
                    (1.0 - distance_expr) >= min_similarity,
                )
            )

        if query_text and query_text.strip():
            raw_q = query_text.strip()
            match_conditions.append(Contact.name.ilike(f"%{raw_q}%"))
            match_conditions.append(Contact.company.ilike(f"%{raw_q}%"))
            match_conditions.append(Contact.notes.ilike(f"%{raw_q}%"))
            match_conditions.append(Contact.job_title.ilike(f"%{raw_q}%"))
            tokens = [t.strip() for t in re.split(r"[\s,\.-]+", raw_q) if len(t.strip()) >= 3]
            for token in tokens:
                match_conditions.append(Contact.name.ilike(f"%{token}%"))
                match_conditions.append(Contact.company.ilike(f"%{token}%"))
                match_conditions.append(Contact.notes.ilike(f"%{token}%"))
                safe_pat = _build_safe_arabic_regex(token)
                if safe_pat:
                    match_conditions.append(Contact.name.op("~*")(safe_pat))
                    match_conditions.append(Contact.company.op("~*")(safe_pat))

        if not match_conditions:
            return []

        where_conditions = [Contact.is_deleted.is_(False), or_(*match_conditions)]
        if actor and getattr(actor, "role", None) not in (UserRole.ADMIN, UserRole.ROOT):
            where_conditions.append(or_(Contact.owner_id == actor.id, Contact.owner_id.is_(None)))

        stmt = (
            select(Contact, similarity_expr)
            .outerjoin(ContactEmbedding, Contact.id == ContactEmbedding.contact_id)
            .where(*where_conditions)
            .order_by(similarity_expr.desc())
            .limit(limit)
        )

        result = await db.execute(stmt)
        return [(row[0], float(row[1])) for row in result.all()]

    async def search_contacts_rrf(
        self,
        db: AsyncSession,
        query_text: str,
        query_vector: list[float] | None = None,
        limit: int = 25,
        actor: User | None = None,
    ) -> list[tuple[Contact, float]]:
        """
        Three-way hybrid search using Reciprocal Rank Fusion (RRF) for contacts:
        1. Partial text/number matching via pg_trgm.
        2. Full-text search ranking via FTS (ts_rank_cd).
        3. Semantic similarity via pgvector cosine distance.
        """
        clean_q = query_text.strip() if query_text else ""
        if not clean_q:
            return []

        has_vec = bool(query_vector and any(f != 0.0 for f in query_vector))
        vector_str = f"[{','.join(str(f) for f in query_vector)}]" if has_vec else ""

        is_admin = not actor or getattr(actor, "role", None) in (UserRole.ADMIN, UserRole.ROOT)
        actor_id = getattr(actor, "id", None)
        norm_q = _normalize_arabic_for_sql(clean_q)

        sql = f"""
        WITH
        trgm_matches AS (
            SELECT id,
                   ROW_NUMBER() OVER (
                       ORDER BY GREATEST(
                           similarity(name, :query),
                           similarity(COALESCE(company, ''), :query),
                           word_similarity(:norm_query, translate(COALESCE(name, ''), 'إأآٱةى', 'اااهي')),
                           word_similarity(:norm_query, translate(COALESCE(company, ''), 'إأآٱةى', 'اااهي'))
                       ) DESC
                   ) as r_trgm
            FROM contacts
            WHERE is_deleted = false
              AND (:is_admin = true OR owner_id = :actor_id OR owner_id IS NULL)
              AND (
                  similarity(name, :query) > 0.25
                  OR similarity(COALESCE(company, ''), :query) > 0.25
                  OR word_similarity(:norm_query, translate(COALESCE(name, ''), 'إأآٱةى', 'اااهي')) > 0.35
                  OR word_similarity(:norm_query, translate(COALESCE(company, ''), 'إأآٱةى', 'اااهي')) > 0.35
                  OR phone ILIKE :phone_query
              )
            LIMIT 40
        ),
        fts_matches AS (
            SELECT id,
                   ROW_NUMBER() OVER (ORDER BY ts_rank_cd(to_tsvector('simple', COALESCE(name, '') || ' ' || COALESCE(company, '') || ' ' || COALESCE(notes, '')), plainto_tsquery('simple', :query)) DESC) as r_fts
            FROM contacts
            WHERE is_deleted = false
              AND (:is_admin = true OR owner_id = :actor_id OR owner_id IS NULL)
              AND to_tsvector('simple', COALESCE(name, '') || ' ' || COALESCE(company, '') || ' ' || COALESCE(notes, '')) @@ plainto_tsquery('simple', :query)
            LIMIT 40
        )
        {
            '''
        , vec_matches AS (
            SELECT c.id,
                   ROW_NUMBER() OVER (ORDER BY ce.embedding <=> CAST(:vector_str AS vector)) as r_vec
            FROM contacts c
            JOIN contact_embeddings ce ON c.id = ce.contact_id
            WHERE c.is_deleted = false AND ce.embedding IS NOT NULL
              AND (:is_admin = true OR c.owner_id = :actor_id OR c.owner_id IS NULL)
              AND (ce.embedding <=> CAST(:vector_str AS vector)) < 0.42
            LIMIT 40
        )'''
            if has_vec
            else ""
        }
        , combined_scores AS (
            SELECT id, 1.0 / (60.0 + r_trgm) as score FROM trgm_matches
            UNION ALL
            SELECT id, 1.0 / (60.0 + r_fts) as score FROM fts_matches
            {
            '''UNION ALL SELECT id, 1.0 / (60.0 + r_vec) as score FROM vec_matches'''
            if has_vec
            else ""
        }
        ),
        rrf_final AS (
            SELECT id, SUM(score) as total_rrf
            FROM combined_scores
            GROUP BY id
            ORDER BY total_rrf DESC
            LIMIT :limit
        )
        SELECT c.id, r.total_rrf
        FROM rrf_final r
        JOIN contacts c ON c.id = r.id
        ORDER BY r.total_rrf DESC;
        """

        try:
            params = {
                "query": clean_q,
                "norm_query": norm_q,
                "phone_query": f"%{clean_q}%",
                "limit": limit,
                "is_admin": is_admin,
                "actor_id": actor_id,
            }
            if has_vec:
                params["vector_str"] = vector_str
            res = await db.execute(text(sql), params)
            rows = res.all()
            if not rows:
                return await self.search_contacts(
                    db, query_vector or [], clean_q, limit=limit, actor=actor
                )

            contact_ids = [r[0] for r in rows]
            scores_map = {r[0]: float(r[1]) for r in rows}

            contacts_res = await db.execute(select(Contact).where(Contact.id.in_(contact_ids)))
            contacts_dict = {c.id: c for c in contacts_res.scalars().all()}

            results = []
            for cid in contact_ids:
                if cid in contacts_dict:
                    results.append((contacts_dict[cid], scores_map[cid]))
            return results
        except Exception:
            try:
                await db.rollback()
            except Exception:
                pass
            return await self.search_contacts(
                db, query_vector or [], clean_q, limit=limit, actor=actor
            )

    async def search_deals(
        self,
        db: AsyncSession,
        query_vector: list[float],
        query_text: str | None = None,
        min_similarity: float = 0.50,
        limit: int = 25,
        actor: User | None = None,
    ) -> list[tuple[Deal, float]]:
        """
        Hybrid search across deals:
        1. Computes semantic cosine similarity when a query vector is available.
        2. Combines direct ILIKE text matching on title and notes.
        3. Excludes soft-deleted deals.
        """
        has_valid_vec = bool(query_vector and any(f != 0.0 for f in query_vector))
        if has_valid_vec:
            distance_expr = DealEmbedding.embedding.cosine_distance(query_vector)
            similarity_expr = case(
                (DealEmbedding.embedding.is_not(None), 1.0 - distance_expr),
                else_=0.75,
            ).label("similarity")
        else:
            similarity_expr = literal(0.75).label("similarity")

        match_conditions = []
        if has_valid_vec:
            match_conditions.append(
                and_(
                    DealEmbedding.embedding.is_not(None),
                    (1.0 - distance_expr) >= min_similarity,
                )
            )

        if query_text and query_text.strip():
            raw_q = query_text.strip()
            match_conditions.append(Deal.title.ilike(f"%{raw_q}%"))
            match_conditions.append(Deal.notes.ilike(f"%{raw_q}%"))
            tokens = [t.strip() for t in re.split(r"[\s,\.-]+", raw_q) if len(t.strip()) >= 3]
            for token in tokens:
                match_conditions.append(Deal.title.ilike(f"%{token}%"))
                match_conditions.append(Deal.notes.ilike(f"%{token}%"))
                safe_pat = _build_safe_arabic_regex(token)
                if safe_pat:
                    match_conditions.append(Deal.title.op("~*")(safe_pat))
                    match_conditions.append(Deal.notes.op("~*")(safe_pat))

        if not match_conditions:
            return []

        where_conditions = [Deal.is_deleted.is_(False), or_(*match_conditions)]
        if actor and getattr(actor, "role", None) not in (UserRole.ADMIN, UserRole.ROOT):
            where_conditions.append(Deal.assigned_to_user_id == actor.id)

        stmt = (
            select(Deal, similarity_expr)
            .outerjoin(DealEmbedding, Deal.id == DealEmbedding.deal_id)
            .options(
                selectinload(Deal.contact.and_(Contact.is_deleted.is_(False))),
                selectinload(Deal.assigned_to),
            )
            .where(*where_conditions)
            .order_by(similarity_expr.desc())
            .limit(limit)
        )

        result = await db.execute(stmt)
        return [(row[0], float(row[1])) for row in result.all()]

    async def search_deals_rrf(
        self,
        db: AsyncSession,
        query_text: str,
        query_vector: list[float] | None = None,
        limit: int = 25,
        actor: User | None = None,
    ) -> list[tuple[Deal, float]]:
        """
        Three-way hybrid search using Reciprocal Rank Fusion (RRF) for deals:
        1. Partial title, notes, and reference_id matching via pg_trgm.
        2. Full-text search ranking via FTS (ts_rank_cd).
        3. Semantic similarity via pgvector cosine distance.
        """
        clean_q = query_text.strip() if query_text else ""
        if not clean_q:
            return []

        has_vec = bool(query_vector and any(f != 0.0 for f in query_vector))
        vector_str = f"[{','.join(str(f) for f in query_vector)}]" if has_vec else ""

        is_admin = not actor or getattr(actor, "role", None) in (UserRole.ADMIN, UserRole.ROOT)
        actor_id = getattr(actor, "id", None)
        norm_q = _normalize_arabic_for_sql(clean_q)

        sql = f"""
        WITH
        trgm_matches AS (
            SELECT id,
                   ROW_NUMBER() OVER (
                       ORDER BY GREATEST(
                           similarity(title, :query),
                           similarity(COALESCE(notes, ''), :query),
                           word_similarity(:norm_query, translate(COALESCE(title, ''), 'إأآٱةى', 'اااهي')),
                           word_similarity(:norm_query, translate(COALESCE(notes, ''), 'إأآٱةى', 'اااهي'))
                       ) DESC
                   ) as r_trgm
            FROM deals
            WHERE is_deleted = false
              AND (:is_admin = true OR assigned_to_user_id = :actor_id)
              AND (
                  similarity(title, :query) > 0.25
                  OR similarity(COALESCE(notes, ''), :query) > 0.25
                  OR word_similarity(:norm_query, translate(COALESCE(title, ''), 'إأآٱةى', 'اااهي')) > 0.35
                  OR word_similarity(:norm_query, translate(COALESCE(notes, ''), 'إأآٱةى', 'اااهي')) > 0.35
                  OR reference_id ILIKE :ref_query
              )
            LIMIT 40
        ),
        fts_matches AS (
            SELECT id,
                   ROW_NUMBER() OVER (ORDER BY ts_rank_cd(to_tsvector('simple', COALESCE(title, '') || ' ' || COALESCE(notes, '') || ' ' || COALESCE(reference_id, '')), plainto_tsquery('simple', :query)) DESC) as r_fts
            FROM deals
            WHERE is_deleted = false
              AND (:is_admin = true OR assigned_to_user_id = :actor_id)
              AND to_tsvector('simple', COALESCE(title, '') || ' ' || COALESCE(notes, '') || ' ' || COALESCE(reference_id, '')) @@ plainto_tsquery('simple', :query)
            LIMIT 40
        )
        {
            '''
        , vec_matches AS (
            SELECT d.id,
                   ROW_NUMBER() OVER (ORDER BY de.embedding <=> CAST(:vector_str AS vector)) as r_vec
            FROM deals d
            JOIN deal_embeddings de ON d.id = de.deal_id
            WHERE d.is_deleted = false AND de.embedding IS NOT NULL
              AND (:is_admin = true OR d.assigned_to_user_id = :actor_id)
              AND (de.embedding <=> CAST(:vector_str AS vector)) < 0.42
            LIMIT 40
        )'''
            if has_vec
            else ""
        }
        , combined_scores AS (
            SELECT id, 1.0 / (60.0 + r_trgm) as score FROM trgm_matches
            UNION ALL
            SELECT id, 1.0 / (60.0 + r_fts) as score FROM fts_matches
            {
            '''UNION ALL SELECT id, 1.0 / (60.0 + r_vec) as score FROM vec_matches'''
            if has_vec
            else ""
        }
        ),
        rrf_final AS (
            SELECT id, SUM(score) as total_rrf
            FROM combined_scores
            GROUP BY id
            ORDER BY total_rrf DESC
            LIMIT :limit
        )
        SELECT d.id, r.total_rrf
        FROM rrf_final r
        JOIN deals d ON d.id = r.id
        ORDER BY r.total_rrf DESC;
        """

        try:
            params = {
                "query": clean_q,
                "norm_query": norm_q,
                "ref_query": f"%{clean_q}%",
                "limit": limit,
                "is_admin": is_admin,
                "actor_id": actor_id,
            }
            if has_vec:
                params["vector_str"] = vector_str
            res = await db.execute(text(sql), params)
            rows = res.all()
            if not rows:
                return await self.search_deals(
                    db, query_vector or [], clean_q, limit=limit, actor=actor
                )

            deal_ids = [r[0] for r in rows]
            scores_map = {r[0]: float(r[1]) for r in rows}

            deals_res = await db.execute(
                select(Deal)
                .options(
                    selectinload(Deal.contact.and_(Contact.is_deleted.is_(False))),
                    selectinload(Deal.assigned_to),
                )
                .where(Deal.id.in_(deal_ids))
            )
            deals_dict = {d.id: d for d in deals_res.scalars().all()}

            results = []
            for did in deal_ids:
                if did in deals_dict:
                    results.append((deals_dict[did], scores_map[did]))
            return results
        except Exception:
            try:
                await db.rollback()
            except Exception:
                pass
            return await self.search_deals(
                db, query_vector or [], clean_q, limit=limit, actor=actor
            )


search_repository = SearchRepository()
