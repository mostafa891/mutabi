from fastapi import APIRouter

from mutabi.modules.auth.service import auth_service
from mutabi.modules.contacts.api_router import router as api_router
from mutabi.modules.contacts.crud_router import create_contact_submit
from mutabi.modules.contacts.crud_router import router as crud_router
from mutabi.modules.contacts.csv_router import router as csv_router
from mutabi.modules.contacts.merge_router import router as merge_router
from mutabi.modules.contacts.service import contact_service
from mutabi.modules.contacts.views_router import export_contacts, list_contacts_page
from mutabi.modules.contacts.views_router import router as views_router
from mutabi.workers.queue import get_arq_pool, get_import_job_status

router = APIRouter(prefix="/contacts", tags=["Contacts"])

router.add_api_route("", list_contacts_page, methods=["GET"])
router.add_api_route("", create_contact_submit, methods=["POST"])
router.include_router(csv_router)
router.include_router(api_router)
router.include_router(merge_router)
router.include_router(views_router)
router.include_router(crud_router)

__all__ = [
    "auth_service",
    "contact_service",
    "export_contacts",
    "get_arq_pool",
    "get_import_job_status",
    "router",
]
