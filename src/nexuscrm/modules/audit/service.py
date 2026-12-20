import logging
from collections.abc import Sequence
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.limiter import get_real_client_ip
from nexuscrm.modules.audit.models import AuditLog
from nexuscrm.modules.audit.repository import audit_repository
from nexuscrm.modules.auth.models import User

logger = logging.getLogger(__name__)


def _truncate_str(value: str | None, max_len: int) -> str | None:
    """Truncate string values before storage to avoid PostgreSQL column length errors."""
    if isinstance(value, str) and len(value) > max_len:
        return value[:max_len]
    return value


class AuditService:
    """
    Forensic audit trail and enterprise governance service.
    Records sensitive actions and object value changes atomically and safely.
    """

    @staticmethod
    def extract_client_info(request: Request | None) -> tuple[str | None, str | None]:
        """Safely extract the client's real IP address and user-agent without trusting spoofed headers."""
        if not request:
            return None, None

        ip = _truncate_str(get_real_client_ip(request), 45)
        user_agent = _truncate_str(request.headers.get("User-Agent"), 250)

        return ip, user_agent

    async def log_event(
        self,
        db: AsyncSession,
        action: str,
        entity_type: str,
        entity_id: int | None = None,
        actor: User | None = None,
        summary: str | None = None,
        changes: dict[str, Any] | None = None,
        request: Request | None = None,
    ) -> AuditLog:
        """
        Record an official audit entry in audit_logs.
        Joins the active session so it persists automatically when the primary transaction commits.
        """
        ip, ua = self.extract_client_info(request)

        user_id = actor.id if actor else None
        user_email = actor.email if actor else "system"
        user_role = (
            actor.role.value
            if (actor and hasattr(actor.role, "value"))
            else str(actor.role)
            if actor
            else "system"
        )

        try:
            entry = await audit_repository.record_entry(
                db=db,
                action=_truncate_str(action.upper(), 50) or "",
                entity_type=_truncate_str(entity_type.lower(), 50) or "",
                entity_id=entity_id,
                user_id=user_id,
                user_email=_truncate_str(user_email, 255),
                user_role=_truncate_str(user_role, 50),
                summary=_truncate_str(summary, 500),
                changes=changes,
                ip_address=_truncate_str(ip, 45),
                user_agent=_truncate_str(ua, 255),
            )
            logger.info(
                "AuditLog recorded: [%s] %s on %s:%s by %s",
                action,
                summary or "",
                entity_type,
                entity_id,
                user_email,
            )
            return entry
        except Exception as exc:
            logger.error("Failed to record audit log: %s", exc, exc_info=True)
            raise

    async def get_entity_timeline(
        self,
        db: AsyncSession,
        entity_type: str,
        entity_id: int,
        limit: int = 30,
    ) -> Sequence[AuditLog]:
        """Fetch the audit timeline for a specific entity (deal, contact, or ticket)."""
        return await audit_repository.list_recent(
            db=db,
            entity_type=entity_type.lower(),
            entity_id=entity_id,
            limit=limit,
        )

    async def list_recent_logs(
        self,
        db: AsyncSession,
        entity_type: str | None = None,
        action: str | None = None,
        user_id: int | None = None,
        skip: int = 0,
        limit: int = 50,
    ) -> tuple[Sequence[AuditLog], int]:
        """Fetch recent global audit logs along with the total count for pagination."""
        logs = await audit_repository.list_recent(
            db=db,
            entity_type=entity_type,
            action=action,
            user_id=user_id,
            skip=skip,
            limit=limit,
        )
        total = await audit_repository.count_filtered(
            db=db,
            entity_type=entity_type,
            action=action,
            user_id=user_id,
        )
        return logs, total


audit_service = AuditService()
