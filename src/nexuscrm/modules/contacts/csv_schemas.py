from enum import Enum

from pydantic import BaseModel, Field

from nexuscrm.modules.contacts.models import ContactStage


class DuplicatePolicy(str, Enum):
    """Policy for handling duplicate records (matched by email or phone)."""

    SKIP = "skip"  # تخطي السجل المكرر وعدم استيراده
    UPDATE = "update"  # تحديث بيانات العميل الموجود بالفعل بالبيانات الجديدة


class ErrorHandlingStrategy(str, Enum):
    """Strategy for handling malformed rows detected in the uploaded CSV."""

    IMPORT_AND_DOWNLOAD_ERRORS = "import_and_download_errors"  # استيراد السليم وتوليد ملف بالأخطاء
    IMPORT_AND_IGNORE = "import_and_ignore"  # استيراد السليم وتجاهل الأخطاء نهائياً
    ABORT = "abort"  # إلغاء عملية الاستيراد لتعديل الملف الأصلي


class CSVPreviewResponse(BaseModel):
    """Preview payload returned after upload and pre-validation, prior to import."""

    temp_file_id: str = Field(..., description="معرف الملف المؤقت على الخادم")
    filename: str = Field(..., description="اسم الملف الأصلي المرفوع")
    total_preview_rows: int = Field(..., description="عدد صفوف العينة المعروضة للمعاينة")
    headers: list[str] = Field(..., description="أسماء الأعمدة المستخرجة من الملف")
    sample_rows: list[dict[str, str]] = Field(..., description="أول 3-5 صفوف كعينة للتحقق")
    suggested_mapping: dict[str, str] = Field(
        ..., description="الاقتراح التلقائي لربط كل عمود في الملف بحقل في النظام"
    )
    total_file_rows: int = Field(default=0, description="إجمالي عدد الصفوف المقروءة في الملف")
    valid_rows_count: int = Field(default=0, description="عدد الصفوف السليمة بنسبة 100%")
    invalid_rows_count: int = Field(default=0, description="عدد الصفوف غير المكتملة")
    sample_invalid_reasons: list[str] = Field(
        default_factory=list, description="عينة من أسباب رفض السطور"
    )


class CSVImportRequest(BaseModel):
    """Import confirmation payload submitted after column mapping review."""

    temp_file_id: str = Field(..., description="معرف الملف المؤقت")
    column_mapping: dict[str, str] = Field(
        ...,
        description="خريطة ربط الأعمدة: اسم العمود في الملف -> الحقل المقابل",
    )
    duplicate_policy: DuplicatePolicy = Field(
        default=DuplicatePolicy.SKIP,
        description="سياسة السجلات المكررة: تخطي (skip) أو تحديث (update)",
    )
    default_stage: ContactStage = Field(
        default=ContactStage.LEAD,
        description="المرحلة الافتراضية للعملاء المستوردين في حال عدم تحديد عمود للمرحلة",
    )
    error_handling_strategy: ErrorHandlingStrategy = Field(
        default=ErrorHandlingStrategy.IMPORT_AND_DOWNLOAD_ERRORS,
        description="استراتيجية التعامل مع السطور المعطوبة: توليد ملف أخطاء أو تجاهلها أو إلغاء",
    )


class CSVImportResult(BaseModel):
    """Summary statistics and outcomes produced upon import completion."""

    total_rows: int = Field(default=0, description="إجمالي عدد الصفوف المقروءة من الملف")
    imported_count: int = Field(default=0, description="عدد السجلات الجديدة التي تمت إضافتها")
    updated_count: int = Field(default=0, description="عدد السجلات المحدثة (في حال اختيار update)")
    skipped_count: int = Field(
        default=0, description="عدد السجلات التي تم تخطيها لتكرارها أو خطئها"
    )
    error_count: int = Field(default=0, description="عدد الصفوف غير الصالحة")
    errors: list[str] = Field(default_factory=list, description="قائمة بأبرز الأخطاء إن وجدت")
    rejected_file_id: str | None = Field(
        default=None, description="معرف ملف السطور المرفوضة للتحميل إن وجد"
    )
