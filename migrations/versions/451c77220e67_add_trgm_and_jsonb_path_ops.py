"""add_trgm_and_jsonb_path_ops

Revision ID: 451c77220e67
Revises: 78477fb62236
Create Date: 2026-10-30 11:14:32.192221

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import pgvector


# revision identifiers, used by Alembic.
revision: str = '451c77220e67'
down_revision: Union[str, Sequence[str], None] = '78477fb62236'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 1. تفعيل إضافة pg_trgm للبحث النصي الثلاثي (Trigram)
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm;")

    # 2. إنشاء فهارس GIN trgm لحقول البحث النصي
    op.create_index(
        "idx_contacts_name_trgm",
        "contacts",
        ["name"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"name": "gin_trgm_ops"},
    )
    op.create_index(
        "idx_contacts_notes_trgm",
        "contacts",
        ["notes"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"notes": "gin_trgm_ops"},
    )
    op.create_index(
        "idx_interactions_raw_text_trgm",
        "interactions",
        ["raw_text"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"raw_text": "gin_trgm_ops"},
    )
    op.create_index(
        "idx_tickets_subject_trgm",
        "tickets",
        ["subject"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"subject": "gin_trgm_ops"},
    )

    # 3. ترقية فهارس الحقول المخصصة JSONB إلى jsonb_path_ops
    op.drop_index("ix_contacts_custom_fields", table_name="contacts", postgresql_using="gin")
    op.create_index(
        "ix_contacts_custom_fields",
        "contacts",
        ["custom_fields"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"custom_fields": "jsonb_path_ops"},
    )

    op.drop_index("ix_deals_custom_fields", table_name="deals", postgresql_using="gin")
    op.create_index(
        "ix_deals_custom_fields",
        "deals",
        ["custom_fields"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"custom_fields": "jsonb_path_ops"},
    )


def downgrade() -> None:
    """Downgrade schema."""
    # إعادة فهارس JSONB السابقة
    op.drop_index("ix_deals_custom_fields", table_name="deals", postgresql_using="gin")
    op.create_index(
        "ix_deals_custom_fields",
        "deals",
        ["custom_fields"],
        unique=False,
        postgresql_using="gin",
    )

    op.drop_index("ix_contacts_custom_fields", table_name="contacts", postgresql_using="gin")
    op.create_index(
        "ix_contacts_custom_fields",
        "contacts",
        ["custom_fields"],
        unique=False,
        postgresql_using="gin",
    )

    # إزالة فهارس GIN trgm
    op.drop_index("idx_tickets_subject_trgm", table_name="tickets", postgresql_using="gin")
    op.drop_index("idx_interactions_raw_text_trgm", table_name="interactions", postgresql_using="gin")
    op.drop_index("idx_contacts_notes_trgm", table_name="contacts", postgresql_using="gin")
    op.drop_index("idx_contacts_name_trgm", table_name="contacts", postgresql_using="gin")
