from collections.abc import Sequence
from typing import Any, Generic, TypeVar

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import Base

ModelType = TypeVar("ModelType", bound=Base)


class BaseRepository(Generic[ModelType]):
    """
    Generic base repository providing common async CRUD operations for any ORM model,
    decoupling SQLAlchemy queries from the service layer.
    """

    def __init__(self, model: type[ModelType]):
        self.model = model

    async def get_by_id(self, db: AsyncSession, entity_id: Any) -> ModelType | None:
        """Fetch a single record by primary key."""
        return await db.get(self.model, entity_id)

    async def list_all(
        self,
        db: AsyncSession,
        skip: int = 0,
        limit: int = 100,
    ) -> Sequence[ModelType]:
        """Return a paginated list of records."""
        result = await db.execute(select(self.model).offset(skip).limit(limit))
        return result.scalars().all()

    async def create(self, db: AsyncSession, instance: ModelType) -> ModelType:
        """Persist a new model instance and refresh it from the database."""
        db.add(instance)
        await db.commit()
        await db.refresh(instance)
        return instance

    async def update(self, db: AsyncSession, instance: ModelType) -> ModelType:
        """Commit pending changes on an instance and refresh it."""
        await db.commit()
        await db.refresh(instance)
        return instance

    async def delete(self, db: AsyncSession, instance: ModelType) -> None:
        """Delete a model instance from the database and commit."""
        await db.delete(instance)
        await db.commit()
