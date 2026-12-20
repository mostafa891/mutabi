from collections.abc import Sequence
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.repository import BaseRepository
from nexuscrm.modules.audit.models import AuditLog


def _truncate_str(value: str | None, max_len: int) -> str | None:
    """Ensure string values do not exceed audit_logs column limits even on direct calls."""
    if isinstance(value, str) and len(value) > max_len:
        return value[:max_len]
    return value


class AuditLogRepository(BaseRepository[AuditLog]):
    """Repository for forensic audit log entries."""

    def __init__(self):
        super().__init__(AuditLog)

    async def list_recent(
        self,
        db: AsyncSession,
        entity_type: str | None = None,
        entity_id: int | None = None,
        user_id: int | None = None,
        action: str | None = None,
        skip: int = 0,
        limit: int = 50,
    ) -> Sequence[AuditLog]:
        """Fetch recent audit logs with filtering and pagination."""
        stmt = select(AuditLog).order_by(desc(AuditLog.created_at))

        if entity_type:
            stmt = stmt.where(AuditLog.entity_type == entity_type)
        if entity_id is not None:
            stmt = stmt.where(AuditLog.entity_id == entity_id)
        if user_id is not None:
            stmt = stmt.where(AuditLog.user_id == user_id)
        if action:
            stmt = stmt.where(AuditLog.action == action)

        safe_skip = max(0, skip)
        safe_limit = max(1, min(limit, 500))
        stmt = stmt.offset(safe_skip).limit(safe_limit)
        result = await db.execute(stmt)
        return result.scalars().all()

    async def count_filtered(
        self,
        db: AsyncSession,
        entity_type: str | None = None,
        entity_id: int | None = None,
        user_id: int | None = None,
        action: str | None = None,
    ) -> int:
        """Count total audit log records matching the given filters."""
        stmt = select(func.count(AuditLog.id))
        if entity_type:
            stmt = stmt.where(AuditLog.entity_type == entity_type)
        if entity_id is not None:
            stmt = stmt.where(AuditLog.entity_id == entity_id)
        if user_id is not None:
            stmt = stmt.where(AuditLog.user_id == user_id)
        if action:
            stmt = stmt.where(AuditLog.action == action)

        result = await db.execute(stmt)
        return result.scalar() or 0

    async def record_entry(
        self,
        db: AsyncSession,
        action: str,
        entity_type: str,
        entity_id: int | None = None,
        user_id: int | None = None,
        user_email: str | None = None,
        user_role: str | None = None,
        summary: str | None = None,
        changes: dict[str, Any] | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> AuditLog:
        """Insert an audit log entry into the current session without breaking the primary transaction."""
        entry = AuditLog(
            action=_truncate_str(action, 50) or "",
            entity_type=_truncate_str(entity_type, 50) or "",
            entity_id=entity_id,
            user_id=user_id,
            user_email=_truncate_str(user_email, 255),
            user_role=_truncate_str(user_role, 50),
            summary=_truncate_str(summary, 500),
            changes=changes,
            ip_address=_truncate_str(ip_address, 45),
            user_agent=_truncate_str(user_agent, 255),
        )
        db.add(entry)
        await db.flush()
        return entry

    async def update(self, db: AsyncSession, instance: AuditLog) -> AuditLog:
        """Forbid updating forensic audit logs to preserve immutability."""
        raise PermissionError("سجلات التدقيق الجنائي غير قابلة للتعديل (Immutable Audit Trail).")

    async def delete(self, db: AsyncSession, instance: AuditLog) -> None:
        """Forbid deleting forensic audit logs to preserve immutability."""
        raise PermissionError("سجلات التدقيق الجنائي غير قابلة للحذف (Immutable Audit Trail).")


audit_repository = AuditLogRepository()
