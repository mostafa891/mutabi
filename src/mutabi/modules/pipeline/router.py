"""Sales pipeline router aggregator."""

from fastapi import APIRouter

from mutabi.modules.pipeline.bulk_router import export_deals_csv
from mutabi.modules.pipeline.bulk_router import router as bulk_router
from mutabi.modules.pipeline.deals_router import (
    _assert_deal_access,
    delete_deal_submit,
)
from mutabi.modules.pipeline.deals_router import router as deals_router
from mutabi.modules.pipeline.kanban_router import (
    kanban_pipeline_page,
)
from mutabi.modules.pipeline.kanban_router import router as kanban_router
from mutabi.modules.pipeline.service import deal_service
from mutabi.modules.pipeline.workqueue_router import router as workqueue_router

router = APIRouter(prefix="/pipeline", tags=["Pipeline & Deals Kanban"])

router.add_api_route("", kanban_pipeline_page, methods=["GET"])
router.include_router(workqueue_router)
router.include_router(bulk_router)
router.include_router(kanban_router)
router.include_router(deals_router)

__all__ = [
    "router",
    "export_deals_csv",
    "delete_deal_submit",
    "_assert_deal_access",
    "deal_service",
]
