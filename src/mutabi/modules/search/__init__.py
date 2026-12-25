from mutabi.modules.search.repository import SearchRepository, search_repository
from mutabi.modules.search.schemas import (
    SearchResponse,
    SearchResultItem,
    SearchTargetType,
)
from mutabi.modules.search.service import SearchService, search_service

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
        from mutabi.modules.search.router import router

        return router
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
