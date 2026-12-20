from nexuscrm.modules.interactions.models import (
    Interaction,
    InteractionChannel,
    InteractionEmbedding,
)
from nexuscrm.modules.interactions.repository import (
    InteractionRepository,
    interaction_repo,
    interaction_repository,
)
from nexuscrm.modules.interactions.schemas import (
    InteractionCreate,
    InteractionResponse,
)
from nexuscrm.modules.interactions.service import (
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
        from nexuscrm.modules.interactions.router import router

        return router
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
