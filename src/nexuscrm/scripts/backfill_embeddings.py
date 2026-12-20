"""
Script to backfill/recompute all embeddings for contacts, tickets, and interactions
using the upgraded IBM Granite 107M Multilingual embedding engine.
"""

import asyncio

from sqlalchemy import select

from nexuscrm.core.database import async_session_factory
from nexuscrm.core.embedding_service import EmbeddingService
from nexuscrm.modules.contacts.models import Contact, ContactEmbedding
from nexuscrm.modules.interactions.models import Interaction, InteractionEmbedding
from nexuscrm.modules.pipeline.models import Deal, DealEmbedding
from nexuscrm.modules.tickets.models import Ticket, TicketEmbedding


async def backfill():
    print("🚀 Starting embedding backfill with IBM Granite...")
    async with async_session_factory() as db:
        # 1. Contacts
        contacts = (
            (await db.execute(select(Contact).where(Contact.is_deleted == False))).scalars().all()
        )
        print(f"📦 Processing {len(contacts)} contacts...")
        for c in contacts:
            doc = EmbeddingService.build_contact_document(
                name=c.name, company=c.company, job_title=c.job_title, notes=c.notes
            )
            vec = await EmbeddingService.embed_document(doc)
            emb = (
                await db.execute(
                    select(ContactEmbedding).where(ContactEmbedding.contact_id == c.id)
                )
            ).scalar_one_or_none()
            if not emb:
                emb = ContactEmbedding(contact_id=c.id, embedding=vec)
                db.add(emb)
            else:
                emb.embedding = vec

        # 2. Tickets
        tickets = (
            (await db.execute(select(Ticket).where(Ticket.is_deleted == False))).scalars().all()
        )
        print(f"🎫 Processing {len(tickets)} tickets...")
        for t in tickets:
            doc = EmbeddingService.build_ticket_document(
                subject=t.subject,
                description=t.description,
                priority=t.priority.value if hasattr(t.priority, "value") else str(t.priority),
            )
            vec = await EmbeddingService.embed_document(doc)
            emb = (
                await db.execute(select(TicketEmbedding).where(TicketEmbedding.ticket_id == t.id))
            ).scalar_one_or_none()
            if not emb:
                emb = TicketEmbedding(ticket_id=t.id, embedding=vec)
                db.add(emb)
            else:
                emb.embedding = vec

        # 3. Interactions
        interactions = (
            (await db.execute(select(Interaction).where(Interaction.is_deleted == False)))
            .scalars()
            .all()
        )
        print(f"💬 Processing {len(interactions)} interactions...")
        for i in interactions:
            doc = EmbeddingService.build_interaction_document(
                raw_text=i.raw_text,
                summary=i.summary,
                channel=i.channel.value if hasattr(i.channel, "value") else str(i.channel),
                contact_name=i.contact.name if i.contact else None,
            )
            vec = await EmbeddingService.embed_document(doc)
            emb = (
                await db.execute(
                    select(InteractionEmbedding).where(InteractionEmbedding.interaction_id == i.id)
                )
            ).scalar_one_or_none()
            if not emb:
                emb = InteractionEmbedding(interaction_id=i.id, embedding=vec)
                db.add(emb)
            else:
                emb.embedding = vec

        # 4. Deals
        deals = (await db.execute(select(Deal).where(Deal.is_deleted == False))).scalars().all()
        print(f"💼 Processing {len(deals)} deals...")
        for d in deals:
            doc = EmbeddingService.build_deal_document(
                title=d.title,
                value=float(d.value or 0),
                currency=d.currency,
                stage=d.stage.value if hasattr(d.stage, "value") else str(d.stage),
                notes=d.notes,
                contact_name=d.contact.name if d.contact else None,
            )
            vec = await EmbeddingService.embed_document(doc)
            emb = (
                await db.execute(select(DealEmbedding).where(DealEmbedding.deal_id == d.id))
            ).scalar_one_or_none()
            if not emb:
                emb = DealEmbedding(deal_id=d.id, embedding=vec)
                db.add(emb)
            else:
                emb.embedding = vec

        await db.commit()
        print(
            "✅ Backfill completed successfully! All entities (contacts, tickets, interactions, deals) now have 384-dimensional IBM Granite embeddings."
        )


if __name__ == "__main__":
    asyncio.run(backfill())
