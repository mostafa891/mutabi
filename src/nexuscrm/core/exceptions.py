from fastapi import HTTPException


class NexusCRMException(Exception):
    """Base exception class for all NexusCRM application errors."""

    def __init__(self, message: str = "حدث خطأ غير متوقع في النظام"):
        self.message = message
        super().__init__(self.message)


class AuthenticationError(NexusCRMException):
    """Base exception for authentication and login failures."""

    pass


class InvalidCredentialsError(AuthenticationError):
    """Raised when the supplied email or password is invalid."""

    def __init__(self, message: str = "البريد الإلكتروني أو كلمة المرور غير صحيحة"):
        super().__init__(message)


class InactiveUserError(AuthenticationError):
    """Raised when attempting to authenticate with an inactive or disabled account."""

    def __init__(self, message: str = "هذا الحساب معطل، يرجى مراجعة مسؤول النظام"):
        super().__init__(message)


class NotFoundError(NexusCRMException):
    """Raised when a requested domain resource cannot be found."""

    def __init__(self, entity_name: str = "العنصر", entity_id: str | int = ""):
        message = (
            f"لم يتم العثور على {entity_name} ({entity_id})"
            if entity_id
            else f"لم يتم العثور على {entity_name}"
        )
        super().__init__(message)


class ContactNotFoundError(NotFoundError):
    """Raised when a requested contact record does not exist."""

    def __init__(self, contact_id: int):
        super().__init__(entity_name="جهة الاتصال", entity_id=contact_id)


class DealNotFoundError(NotFoundError):
    """Raised when a requested deal record does not exist."""

    def __init__(self, deal_id: int):
        super().__init__(entity_name="الصفقة", entity_id=deal_id)


class DuplicateContactError(NexusCRMException):
    """Raised when an active contact already uses the same email or phone."""

    def __init__(self, field: str, value: str):
        self.field = field
        self.value = value
        super().__init__(f"يوجد عميل مسجل بالفعل بنفس {field} ({value})")


class DealInvariantViolationError(HTTPException, NexusCRMException):
    """Raised when a deal operation violates domain state invariants."""

    def __init__(self, detail: str, status_code: int = 400):
        self.status_code = status_code
        self.detail = detail
        NexusCRMException.__init__(self, detail)
        HTTPException.__init__(self, status_code=status_code, detail=detail)
