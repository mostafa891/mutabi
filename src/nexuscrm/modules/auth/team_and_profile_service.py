"""
NexusCRM — Team & Profile Cross-Service Bridge
Unified re-exports for team management, profile services, schemas, and content sanitization helpers.
"""

from __future__ import annotations

from nexuscrm.core.security import sanitize_copilot_html
from nexuscrm.modules.auth.profile_router import ProfileSelfUpdateSchema
from nexuscrm.modules.team.service import atomic_suspend_and_handover_user

__all__ = [
    "ProfileSelfUpdateSchema",
    "atomic_suspend_and_handover_user",
    "sanitize_copilot_html",
]
