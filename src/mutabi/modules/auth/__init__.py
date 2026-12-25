from mutabi.modules.auth.models import User, UserRole
from mutabi.modules.auth.repository import UserRepository, user_repository
from mutabi.modules.auth.schemas import (
    RefreshTokenRequest,
    TokenResponse,
    UserBase,
    UserCreate,
    UserLogin,
    UserResponse,
)
from mutabi.modules.auth.service import AuthService, auth_service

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
        from mutabi.modules.auth.router import router

        return router
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
