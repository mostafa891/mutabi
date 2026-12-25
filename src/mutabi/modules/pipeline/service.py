"""
Mutabi — Pipeline Service Re-export Facade.
Provides full backward compatibility for legacy imports by re-exporting from services/.
"""

from mutabi.modules.pipeline.services import (
    DealLifecycleService,
    DealService,
    KanbanBoardService,
    deal_service,
)

__all__ = [
    "DealService",
    "deal_service",
    "KanbanBoardService",
    "DealLifecycleService",
]
