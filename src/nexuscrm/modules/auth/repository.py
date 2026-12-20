from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.repository import BaseRepository
from nexuscrm.modules.auth.models import User


class UserRepository(BaseRepository[User]):
    """
    Repository for user persistence.
    Handles SQL queries against the users table only, without business logic or hashing.
    """

    def __init__(self):
        super().__init__(User)

    async def get_by_email(self, db: AsyncSession, email: str) -> User | None:
        """Fetch a user by email address."""
        email_clean = email.strip().lower()
        result = await db.execute(select(User).where(User.email == email_clean))
        return result.scalar_one_or_none()

    async def exists_by_email(self, db: AsyncSession, email: str) -> bool:
        """Check whether an email address is already registered via a PostgreSQL EXISTS query."""
        stmt = select(User.id).where(User.email == email.strip().lower())
        result = await db.execute(select(stmt.exists()))
        return bool(result.scalar())

    async def get_by_id_for_update(
        self,
        db: AsyncSession,
        user_id: int,
        skip_locked: bool = True,
    ) -> User | None:
        """Fetch a user with an atomic row lock (SELECT ... FOR UPDATE), using skip_locked by default to prevent deadlocks."""
        stmt = select(User).where(User.id == user_id).with_for_update(skip_locked=skip_locked)
        result = await db.execute(stmt)
        return result.scalar_one_or_none()


user_repository = UserRepository()
