from mutabi.modules.contacts.csv_schemas import (
    CSVImportRequest,
    CSVImportResult,
    CSVPreviewResponse,
    DuplicatePolicy,
    ErrorHandlingStrategy,
)
from mutabi.modules.contacts.csv_service import CSVImportService, csv_import_service
from mutabi.modules.contacts.models import Contact, ContactSource, ContactStage
from mutabi.modules.contacts.repository import ContactRepository, contact_repository
from mutabi.modules.contacts.schemas import (
    ContactBase,
    ContactBulkDelete,
    ContactBulkStageUpdate,
    ContactCreate,
    ContactFilter,
    ContactResponse,
    ContactStageUpdate,
    ContactUpdate,
)
from mutabi.modules.contacts.service import ContactService, contact_service

__all__ = [
    "Contact",
    "ContactStage",
    "ContactSource",
    "ContactRepository",
    "contact_repository",
    "ContactService",
    "contact_service",
    "CSVImportService",
    "csv_import_service",
    "router",
    "csv_router",
    "ContactBase",
    "ContactCreate",
    "ContactUpdate",
    "ContactStageUpdate",
    "ContactBulkStageUpdate",
    "ContactBulkDelete",
    "ContactResponse",
    "ContactFilter",
    "DuplicatePolicy",
    "ErrorHandlingStrategy",
    "CSVPreviewResponse",
    "CSVImportRequest",
    "CSVImportResult",
]


def __getattr__(name: str):
    if name == "router":
        from mutabi.modules.contacts.router import router

        return router
    if name == "csv_router":
        from mutabi.modules.contacts.csv_router import router as csv_router

        return csv_router
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
