from collections.abc import AsyncGenerator
from typing import Any

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from nexuscrm.core.config import settings

# إنشاء محرك الاتصال بـ PostgreSQL مع قراءة إعدادات الـ Pool ديناميكياً
engine = create_async_engine(
    settings.DATABASE_URL,
    echo=settings.DEBUG,
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_MAX_OVERFLOW,
    pool_pre_ping=settings.DB_POOL_PRE_PING,
)

# مصنع الجلسات غير المتزامن
async_session_factory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


class Base(DeclarativeBase):
    """Declarative base class for all SQLAlchemy ORM models."""

    pass


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding an async database session and handling commit/rollback."""
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


def is_in_nested_transaction(db: Any) -> bool:
    """Return True only when `db` is a real SQLAlchemy AsyncSession inside a SAVEPOINT."""
    return isinstance(db, AsyncSession) and bool(db.in_nested_transaction())


def import_all_models() -> None:
    """Import all ORM models to register them on `Base.metadata` without circular imports."""
    import nexuscrm.modules.audit.models  # noqa: F401
    import nexuscrm.modules.auth.models  # noqa: F401
    import nexuscrm.modules.contacts.models  # noqa: F401
    import nexuscrm.modules.interactions.models  # noqa: F401
    import nexuscrm.modules.pipeline.models  # noqa: F401
    import nexuscrm.modules.tickets.models  # noqa: F401
    import nexuscrm.modules.workflows.models  # noqa: F401
