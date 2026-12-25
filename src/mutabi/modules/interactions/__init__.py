from mutabi.modules.interactions.models import (
    Interaction,
    InteractionChannel,
    InteractionEmbedding,
)
from mutabi.modules.interactions.repository import (
    InteractionRepository,
    interaction_repo,
    interaction_repository,
)
from mutabi.modules.interactions.schemas import (
    InteractionCreate,
    InteractionResponse,
)
from mutabi.modules.interactions.service import (
    CHANNEL_METADATA,
    InteractionService,
    interaction_service,
)

__all__ = [
    "Interaction",
    "InteractionChannel",
    "InteractionEmbedding",
    "InteractionRepository",
    "interaction_repo",
    "interaction_repository",
    "InteractionService",
    "interaction_service",
    "CHANNEL_METADATA",
    "router",
    "InteractionCreate",
    "InteractionResponse",
]


def __getattr__(name: str):
    if name == "router":
        from mutabi.modules.interactions.router import router

        return router
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
