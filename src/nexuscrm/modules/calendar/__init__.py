"""
NexusCRM Calendar Module
"""

from nexuscrm.modules.calendar.router import router as calendar_router
from nexuscrm.modules.calendar.service import calendar_service

__all__ = ["calendar_router", "calendar_service"]
