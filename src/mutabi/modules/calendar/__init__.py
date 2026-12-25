"""
Mutabi Calendar Module
"""

from mutabi.modules.calendar.router import router as calendar_router
from mutabi.modules.calendar.service import calendar_service

__all__ = ["calendar_router", "calendar_service"]
