from nexuscrm.modules.search.repository import SearchRepository, search_repository
from nexuscrm.modules.search.schemas import (
    SearchResponse,
    SearchResultItem,
    SearchTargetType,
)
from nexuscrm.modules.search.service import SearchService, search_service

__all__ = [
    "SearchRepository",
    "search_repository",
    "SearchService",
    "search_service",
    "SearchResponse",
    "SearchResultItem",
    "SearchTargetType",
    "router",
]


def __getattr__(name: str):
    if name == "router":
        from nexuscrm.modules.search.router import router

        return router
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
