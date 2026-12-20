"""
=============================================================================
Module: Audit Trail & Compliance
=============================================================================
Primary Responsibility:
    Record all sensitive changes and data mutations in an immutable log
    to ensure compliance, administrative accountability, and security auditing.

Business Invariants:
    1. Audit logs are append-only; direct updates or deletions are forbidden.
    2. Every entity mutation must record the actor, IP address, and browser user-agent.

Allowed Dependencies:
    - core (database, security)
    - auth (User context)
=============================================================================
"""

from nexuscrm.modules.audit.models import AuditLog
from nexuscrm.modules.audit.repository import AuditLogRepository, audit_repository
from nexuscrm.modules.audit.service import AuditService, audit_service

__all__ = [
    "AuditLog",
    "AuditLogRepository",
    "audit_repository",
    "AuditService",
    "audit_service",
]
