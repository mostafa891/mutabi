"""
NexusCRM — Pipeline Service Re-export Facade.
Provides full backward compatibility for legacy imports by re-exporting from services/.
"""

from nexuscrm.modules.pipeline.services import (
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
