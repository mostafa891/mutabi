from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.auth.repository import UserRepository, user_repository
from nexuscrm.modules.auth.schemas import (
    RefreshTokenRequest,
    TokenResponse,
    UserBase,
    UserCreate,
    UserLogin,
    UserResponse,
)
from nexuscrm.modules.auth.service import AuthService, auth_service

__all__ = [
    "User",
    "UserRole",
    "UserRepository",
    "user_repository",
    "AuthService",
    "auth_service",
    "router",
    "UserBase",
    "UserCreate",
    "UserLogin",
    "UserResponse",
    "TokenResponse",
    "RefreshTokenRequest",
]


def __getattr__(name: str):
    if name == "router":
        from nexuscrm.modules.auth.router import router

        return router
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
