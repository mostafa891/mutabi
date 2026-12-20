import csv
import io
import logging
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.security import sanitize_csv_cell
from nexuscrm.modules.contacts.csv_schemas import (
    CSVImportRequest,
    CSVImportResult,
    CSVPreviewResponse,
    DuplicatePolicy,
    ErrorHandlingStrategy,
)
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.contacts.schemas import normalize_phone_e164

logger = logging.getLogger(__name__)

# المجلد المخصص لحفظ الملفات المرفوعة مؤقتاً أثناء مرحلة المعاينة
TEMP_UPLOAD_DIR = Path(tempfile.gettempdir()) / "nexuscrm_csv_uploads"
TEMP_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

# قاموس المرادفات والمصطلحات الشائعة (عربي وإنجليزي) للمطابقة التلقائية الذكية
STANDARD_FIELD_ALIASES: dict[str, list[str]] = {
    "name": [
        "اسم",
        "الاسم",
        "اسم العميل",
        "العميل",
        "الاسم الكامل",
        "اسم الشخص",
        "name",
        "full name",
        "fullname",
        "client",
        "client name",
        "customer",
        "contact",
        "contact name",
        "person",
        "lead name",
    ],
    "phone": [
        "هاتف",
        "الهاتف",
        "جوال",
        "الجوال",
        "موبايل",
        "الموبايل",
        "رقم الهاتف",
        "رقم الجوال",
        "تليفون",
        "التليفون",
        "واتساب",
        "رقم التواصل",
        "phone",
        "mobile",
        "tel",
        "telephone",
        "cell",
        "cellphone",
        "whatsapp",
        "phone number",
        "mobile number",
        "contact number",
    ],
    "email": [
        "بريد",
        "البريد",
        "ايميل",
        "الإيميل",
        "البريد الالكتروني",
        "البريد الإلكتروني",
        "الايميل",
        "البريد الالكتروني للعميل",
        "email",
        "mail",
        "e-mail",
        "email address",
        "mail address",
        "e-mail address",
    ],
    "company": [
        "شركة",
        "الشركة",
        "المؤسسة",
        "مؤسسة",
        "جهة العمل",
        "منشأة",
        "المنشأة",
        "اسم الشركة",
        "company",
        "company name",
        "organization",
        "org",
        "business",
        "employer",
    ],
    "job_title": [
        "المسمى",
        "المسمى الوظيفي",
        "الوظيفة",
        "المنصب",
        "اللقب المهني",
        "job",
        "title",
        "job title",
        "job_title",
        "position",
        "role",
        "designation",
    ],
    "notes": [
        "ملاحظات",
        "الملاحظات",
        "تفاصيل",
        "التفاصيل",
        "وصف",
        "الوصف",
        "نبذة",
        "ملاحظة",
        "notes",
        "note",
        "comments",
        "comment",
        "description",
        "details",
        "remarks",
    ],
    "stage": [
        "المرحلة",
        "مرحلة",
        "الحالة",
        "حالة العميل",
        "مرحلة البيع",
        "stage",
        "status",
        "lead stage",
        "lead status",
    ],
    "priority": ["الأولوية", "أولوية", "درجة الأهمية", "priority", "importance", "urgency"],
}


class CSVImportService:
    """
    Smart CSV and Excel contact import service:
    - Fast streaming row parsing using the standard C-backed `csv` module.
    - Automatic delimiter and encoding detection (`utf-8-sig`, `utf-8`, `cp1256`, `iso-8859-1`).
    - Bilingual Arabic/English column header matching.
    - Maps unrecognized columns into `custom_fields` (JSONB).
    - High-throughput PostgreSQL bulk insert.
    """

    TEMP_UPLOAD_DIR = TEMP_UPLOAD_DIR
    SAFE_TEMP_FILE_RE = re.compile(r"^[a-fA-F0-9]{32}\.csv$")
    SAFE_REJECTED_FILE_RE = re.compile(r"^rejected_[A-Za-z0-9_-]+\.csv$")

    @staticmethod
    def resolve_safe_temp_path(temp_file_id: str) -> Path:
        """Strictly validate a temporary file ID and prevent path traversal."""
        clean_id = str(temp_file_id).strip() if temp_file_id is not None else ""
        if (
            not clean_id
            or os.path.basename(clean_id) != clean_id
            or not CSVImportService.SAFE_TEMP_FILE_RE.fullmatch(clean_id)
        ):
            raise ValueError("معرف الملف المؤقت غير صالح.")

        base_dir = TEMP_UPLOAD_DIR.resolve()
        candidate = (base_dir / clean_id).resolve()
        if candidate.parent != base_dir:
            raise ValueError("معرف الملف المؤقت غير صالح.")
        return candidate

    @staticmethod
    def _read_file_text_with_fallback(file_bytes: bytes) -> str:
        """Decode uploaded bytes with encoding fallbacks to handle special characters safely."""
        encodings = ["utf-8-sig", "utf-8", "cp1256", "iso-8859-1"]
        for enc in encodings:
            try:
                return file_bytes.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
        # كحل أخير: فك الترميز مع تجاهل البايتات غير الصالحة
        return file_bytes.decode("utf-8", errors="ignore")

    @staticmethod
    def _detect_delimiter(sample_text: str) -> str:
        """Detect the CSV column delimiter (comma, semicolon, tab, or pipe)."""
        first_line = sample_text.splitlines()[0] if sample_text.splitlines() else ""
        if not first_line:
            return ","

        try:
            sniffer = csv.Sniffer()
            dialect = sniffer.sniff(sample_text[:4096])
            if dialect.delimiter in [",", ";", "\t", "|"]:
                return dialect.delimiter
        except Exception:
            pass

        # تحليل تكرار الرموز الشائعة في أول سطر كخيار بديل
        counts = {
            ",": first_line.count(","),
            ";": first_line.count(";"),
            "\t": first_line.count("\t"),
        }
        best_delimiter = max(counts, key=counts.get)
        return best_delimiter if counts[best_delimiter] > 0 else ","

    @classmethod
    def match_column_name(cls, header: str) -> str:
        """
        Match a CSV column header against standard contact fields:
        - Checks exact matches with Arabic and English aliases.
        - Falls back to keyword matching for compound headers (e.g., "Client Full Name").
        - Defaults unmatched headers to `custom_fields:<header>`.
        """
        clean_header = header.strip()
        normalized = re.sub(r"[\s_\-\(\)\[\]]+", " ", clean_header).strip().lower()
        no_spaces = normalized.replace(" ", "")

        # 1. فحص التطابق التام مع قائمة المرادفات
        for field, aliases in STANDARD_FIELD_ALIASES.items():
            for alias in aliases:
                alias_norm = alias.strip().lower()
                if normalized == alias_norm or no_spaces == alias_norm.replace(" ", ""):
                    return field

        # 2. فحص ذكي للكلمات المفتاحية المركبة (Smart Keyword Detection)
        if any(
            w in normalized
            for w in ["phone", "mobile", "جوال", "هاتف", "تليفون", "موبايل", "whatsapp", "واتساب"]
        ):
            return "phone"
        if any(w in normalized for w in ["email", "mail", "بريد", "ايميل"]):
            return "email"
        if any(w in normalized for w in ["company", "شركة", "مؤسسة"]):
            return "company"
        if any(w in normalized for w in ["name", "اسم"]) and not any(
            w in normalized for w in ["company", "شركة", "job", "وظيفة"]
        ):
            return "name"

        # إذا لم يطابق حقلاً قياسياً، يقترح حفظه في custom_fields
        return f"custom_fields:{clean_header}"

    async def generate_preview(
        self,
        file_bytes: bytes,
        original_filename: str,
    ) -> CSVPreviewResponse:
        """
        Generate a preview of the first 5 rows and suggest column mappings without persisting to the DB:
        - Stores the uploaded file temporarily under a UUID filename.
        - Reads headers, sample rows, and pre-flight row validation counts.
        """
        text_content = self._read_file_text_with_fallback(file_bytes)
        delimiter = self._detect_delimiter(text_content)

        # حفظ الملف في المجلد المؤقت ليتم تنفيذه لاحقاً عند التأكيد
        temp_file_id = f"{uuid.uuid4().hex}.csv"
        temp_file_path = TEMP_UPLOAD_DIR / temp_file_id
        temp_file_path.write_text(text_content, encoding="utf-8")

        reader = csv.reader(io.StringIO(text_content), delimiter=delimiter)
        rows_iter = iter(reader)

        try:
            raw_headers = next(rows_iter)
        except StopIteration:
            raise ValueError("الملف المرفوع فارغ ولا يحتوي على أي بيانات.")

        # تنظيف العناوين
        headers = [h.strip() for h in raw_headers if h.strip()]
        if not headers:
            raise ValueError("لم يتم العثور على عناوين أعمدة صالحة في الصف الأول.")

        # استخراج أول 5 صفوف كعينة للمعاينة
        sample_rows: list[dict[str, str]] = []

        # حساب الاقتراحات الذكية لكل عمود
        suggested_mapping = {h: self.match_column_name(h) for h in headers}

        # تحديد الأعمدة المقترحة للاسم والهاتف والبريد لإجراء الفحص المسبق السريع
        name_cols = [h for h, field in suggested_mapping.items() if field == "name"]
        phone_cols = [h for h, field in suggested_mapping.items() if field == "phone"]
        email_cols = [h for h, field in suggested_mapping.items() if field == "email"]

        # فحص مسبق سريع لجميع أسطر الملف (Pre-flight Validation Scan)
        total_file_rows = 0
        valid_rows_count = 0
        invalid_rows_count = 0
        sample_invalid_reasons: list[str] = []

        # مسح كامل أسطر الملف لحساب جودة البيانات مسبقاً
        scan_reader = csv.reader(io.StringIO(text_content), delimiter=delimiter)
        _ = next(scan_reader, None)  # تجاوز سطر العناوين

        for row_idx, row_vals in enumerate(scan_reader, start=2):
            if not any(v and v.strip() for v in row_vals):
                continue

            total_file_rows += 1
            if len(sample_rows) < 5:
                row_dict = {}
                for idx, h in enumerate(headers):
                    val = row_vals[idx].strip() if idx < len(row_vals) else ""
                    row_dict[h] = val
                sample_rows.append(row_dict)

            # التحقق السريع من اكتمال السطر
            row_name = ""
            for nc in name_cols:
                col_idx = headers.index(nc) if nc in headers else -1
                if col_idx != -1 and col_idx < len(row_vals) and row_vals[col_idx].strip():
                    row_name = row_vals[col_idx].strip()
                    break

            row_phone = ""
            for pc in phone_cols:
                col_idx = headers.index(pc) if pc in headers else -1
                if col_idx != -1 and col_idx < len(row_vals):
                    cleaned = self._clean_phone(row_vals[col_idx])
                    if cleaned:
                        row_phone = cleaned
                        break

            row_email = ""
            for ec in email_cols:
                col_idx = headers.index(ec) if ec in headers else -1
                if col_idx != -1 and col_idx < len(row_vals):
                    cleaned = self._clean_email(row_vals[col_idx])
                    if cleaned:
                        row_email = cleaned
                        break

            effective_name = row_name or (
                row_email.split("@")[0]
                if row_email
                else (f"عميل ({row_phone})" if row_phone else "")
            )

            is_valid = bool(effective_name and (row_phone or row_email))
            if is_valid:
                valid_rows_count += 1
            else:
                invalid_rows_count += 1
                if len(sample_invalid_reasons) < 5:
                    if not row_phone and not row_email:
                        sample_invalid_reasons.append(
                            f"السطر {row_idx}: لا يحتوي على رقم هاتف أو بريد إلكتروني صالح"
                        )
                    else:
                        sample_invalid_reasons.append(
                            f"السطر {row_idx}: يفتقر لاسم صالح أو وسيلة استدلال"
                        )

        return CSVPreviewResponse(
            temp_file_id=temp_file_id,
            filename=original_filename,
            total_preview_rows=len(sample_rows),
            headers=headers,
            sample_rows=sample_rows,
            suggested_mapping=suggested_mapping,
            total_file_rows=total_file_rows,
            valid_rows_count=valid_rows_count,
            invalid_rows_count=invalid_rows_count,
            sample_invalid_reasons=sample_invalid_reasons,
        )

    @staticmethod
    def _clean_phone(raw_phone: str | None) -> str | None:
        """Normalize a phone number to E.164 format to prevent duplicate contacts."""
        if not raw_phone:
            return None
        return normalize_phone_e164(raw_phone)

    @staticmethod
    def _clean_email(raw_email: str | None) -> str | None:
        """Lowercase, trim, and validate an email address."""
        if not raw_email:
            return None
        cleaned = raw_email.strip().lower()
        # فحص وجود اسم مستخدم ونطاق وامتداد صالح
        if re.match(r"^[^@\s]+@[^@\s]+\.[a-zA-Z0-9_-]{2,}$", cleaned):
            return cleaned
        return None

    async def process_import(
        self,
        db: AsyncSession,
        request_data: CSVImportRequest,
        progress_callback: Any = None,
    ) -> CSVImportResult:
        """
        Execute the full CSV import job:
        - Streams rows from the temporary CSV file.
        - Applies column mappings and collects dynamic `custom_fields`.
        - Resolves duplicates according to `duplicate_policy` (`skip` or `update`).
        - Performs bulk inserts into PostgreSQL and reports progress via `progress_callback`.
        """
        temp_file_path = self.resolve_safe_temp_path(request_data.temp_file_id)
        if not temp_file_path.exists():
            raise FileNotFoundError("انتهت صلاحية جلسة الملف المرفوع، يرجى رفع الملف مجدداً.")

        # إذا كانت الاستراتيجية هي الإلغاء (ABORT)، نحذف الملف فوراً وننهي العملية
        if request_data.error_handling_strategy == ErrorHandlingStrategy.ABORT:
            try:
                os.remove(temp_file_path)
            except Exception:
                pass
            return CSVImportResult(
                total_rows=0,
                imported_count=0,
                updated_count=0,
                skipped_count=0,
                error_count=0,
                errors=["تم إلغاء عملية الاستيراد بناءً على اختيارك لمراجعة وتعديل الملف الأصلي."],
            )

        try:
            text_content = temp_file_path.read_text(encoding="utf-8")
        except Exception:
            text_content = self._read_file_text_with_fallback(temp_file_path.read_bytes())

        delimiter = self._detect_delimiter(text_content)
        reader = csv.DictReader(io.StringIO(text_content), delimiter=delimiter)

        mapping = request_data.column_mapping
        total_rows = 0
        skipped_count = 0
        updated_count = 0
        error_count = 0
        errors: list[str] = []
        rejected_rows_records: list[dict[str, Any]] = []

        valid_rows: list[dict[str, Any]] = []
        collected_phones: set[str] = set()
        collected_emails: set[str] = set()

        # المرحلة 1: معالجة وتنظيف الأسطر في الذاكرة
        for row_idx, raw_row in enumerate(reader, start=2):
            # تخطي الأسطر الفارغة تماماً
            if not any(v and v.strip() for v in raw_row.values() if v is not None):
                continue

            total_rows += 1
            if progress_callback and (total_rows % 25 == 0 or total_rows == 1):
                try:
                    await progress_callback(total_rows)
                except Exception:
                    pass

            contact_data: dict[str, Any] = {
                "name": None,
                "phone": None,
                "email": None,
                "company": None,
                "job_title": None,
                "notes": None,
                "priority": "medium",
                "custom_fields": {},
                "stage": request_data.default_stage,
                "source": ContactSource.MANUAL,
            }

            # تطبيق خريطة الأعمدة
            for file_header, target_field in mapping.items():
                if target_field == "ignore" or file_header not in raw_row:
                    continue

                raw_val = (raw_row[file_header] or "").strip()
                if not raw_val:
                    continue

                if target_field.startswith("custom_fields:"):
                    # حقل مخصص ديناميكي
                    custom_key = target_field.split("custom_fields:", 1)[1].strip()
                    if custom_key:
                        contact_data["custom_fields"][custom_key] = raw_val
                elif target_field == "phone":
                    cleaned_phone = self._clean_phone(raw_val)
                    if cleaned_phone:
                        contact_data["phone"] = cleaned_phone
                elif target_field == "email":
                    cleaned_email = self._clean_email(raw_val)
                    if cleaned_email:
                        contact_data["email"] = cleaned_email
                elif target_field == "stage":
                    try:
                        contact_data["stage"] = ContactStage(raw_val.lower())
                    except ValueError:
                        contact_data["stage"] = request_data.default_stage
                elif target_field in ["name", "company", "job_title", "notes", "priority"]:
                    contact_data[target_field] = raw_val

            # التحقق الإلزامي: يجب أن يحتوي السجل على اسم، وعلى الأقل وسيلة تواصل (هاتف أو بريد)
            name = contact_data.get("name")
            phone = contact_data.get("phone")
            email = contact_data.get("email")

            if not name:
                # إذا لم يُحدد عمود للاسم ولكن وجد بريد أو هاتف، نضع اسماً استرشادياً
                if email:
                    contact_data["name"] = email.split("@")[0].capitalize()
                elif phone:
                    contact_data["name"] = f"عميل ({phone})"
                else:
                    error_count += 1
                    err_msg = f"السطر {row_idx}: تم تخطيه لعدم وجود اسم أو وسيلة تواصل."
                    if len(errors) < 10:
                        errors.append(err_msg)
                    rejected_rec = dict(raw_row)
                    rejected_rec["سبب الرفض"] = "لا يوجد اسم ولا وسيلة تواصل صالحة"
                    rejected_rows_records.append(rejected_rec)
                    continue

            if not phone and not email:
                error_count += 1
                err_msg = (
                    f"السطر {row_idx}: العميل '{contact_data.get('name')}' لا يمتلك هاتفاً أو بريداً."
                )
                if len(errors) < 10:
                    errors.append(err_msg)
                rejected_rec = dict(raw_row)
                rejected_rec["سبب الرفض"] = "يفتقر لرقم هاتف أو بريد إلكتروني صالح"
                rejected_rows_records.append(rejected_rec)
                continue

            valid_rows.append(contact_data)
            if phone:
                collected_phones.add(phone)
            if email:
                collected_emails.add(email)

        # المرحلة 2: استعلام تجميعي سريع لكشف السجلات الموجودة في قاعدة البيانات (Duplicate Detection)
        existing_contacts_map: dict[str, Contact] = {}
        if collected_phones or collected_emails:
            conditions = []
            if collected_phones:
                conditions.append(Contact.phone.in_(list(collected_phones)))
            if collected_emails:
                conditions.append(Contact.email.in_(list(collected_emails)))

            stmt = select(Contact).where(or_(*conditions), Contact.is_deleted == False)
            existing_result = await db.execute(stmt)
            for c in existing_result.scalars().all():
                if c.phone:
                    existing_contacts_map[c.phone] = c
                if c.email:
                    existing_contacts_map[c.email] = c

        # المرحلة 3: التوزيع بين الإضافة والتحديث أو التخطي
        new_contacts_to_insert: list[dict[str, Any]] = []
        seen_phones_in_batch: set[str] = set()
        seen_emails_in_batch: set[str] = set()

        for contact_dict in valid_rows:
            phone = contact_dict.get("phone")
            email = contact_dict.get("email")

            # فحص التكرار مع قاعدة البيانات
            existing = (
                existing_contacts_map.get(phone)
                if phone and phone in existing_contacts_map
                else (
                    existing_contacts_map.get(email)
                    if email and email in existing_contacts_map
                    else None
                )
            )

            # فحص التكرار الداخلي داخل نفس الملف (Same Batch Duplicates)
            is_internal_duplicate = (phone and phone in seen_phones_in_batch) or (
                email and email in seen_emails_in_batch
            )

            if existing:
                if request_data.duplicate_policy == DuplicatePolicy.SKIP:
                    skipped_count += 1
                    continue
                elif request_data.duplicate_policy == DuplicatePolicy.UPDATE:
                    # تحديث السجل الموجود ودمج الحقول المخصصة الجديدة
                    for k in ["name", "company", "job_title", "notes"]:
                        if contact_dict.get(k):
                            setattr(existing, k, contact_dict[k])
                    if contact_dict.get("custom_fields"):
                        current_cf = dict(existing.custom_fields or {})
                        current_cf.update(contact_dict["custom_fields"])
                        existing.custom_fields = current_cf
                    updated_count += 1
                    continue

            if is_internal_duplicate:
                skipped_count += 1
                continue

            # تسجيل الهاتف والبريد لمنع التكرار الداخلي
            if phone:
                seen_phones_in_batch.add(phone)
            if email:
                seen_emails_in_batch.add(email)

            new_contacts_to_insert.append(contact_dict)

        # المرحلة 4: الإدخال الدفعي في PostgreSQL (Bulk Insert) مع حماية التعارض المتزامن
        imported_count = 0
        if new_contacts_to_insert:
            stmt = pg_insert(Contact).values(new_contacts_to_insert).on_conflict_do_nothing()
            res = await db.execute(stmt)
            inserted_rows = (
                res.rowcount
                if isinstance(getattr(res, "rowcount", None), int) and res.rowcount >= 0
                else len(new_contacts_to_insert)
            )
            imported_count = inserted_rows
            skipped_count += max(0, len(new_contacts_to_insert) - inserted_rows)

        await db.commit()

        # توليد ملف السطور المرفوضة بصيغة CSV مهيأة لـ Excel في حال وجود أخطاء واستراتيجية التوليد
        rejected_file_id = None
        if (
            rejected_rows_records
            and request_data.error_handling_strategy
            == ErrorHandlingStrategy.IMPORT_AND_DOWNLOAD_ERRORS
        ):
            rejected_file_id = f"rejected_{temp_file_path.name}"
            base_dir = TEMP_UPLOAD_DIR.resolve()
            rejected_file_path = (base_dir / rejected_file_id).resolve()
            if rejected_file_path.parent != base_dir:
                raise ValueError("مسار ملف السطور المرفوضة غير صالح.")
            try:
                fieldnames = list(reader.fieldnames or [])
                if "سبب الرفض" not in fieldnames:
                    fieldnames.append("سبب الرفض")
                with open(rejected_file_path, "w", encoding="utf-8-sig", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
                    writer.writeheader()
                    for rec in rejected_rows_records:
                        sanitized_rec = {k: sanitize_csv_cell(v) for k, v in rec.items()}
                        writer.writerow(sanitized_rec)
            except Exception as e:
                logger.error(f"تعذر إنشاء ملف السطور المرفوضة: {e}")
                rejected_file_id = None

        # تنظيف الملف المؤقت الأصلي
        try:
            if temp_file_path.exists():
                os.remove(temp_file_path)
        except Exception as e:
            logger.warning(f"تعذر حذف الملف المؤقت {temp_file_path}: {e}")

        logger.info(
            f"اكتمل استيراد CSV: الإجمالي={total_rows}, الجديد={imported_count}, المحدث={updated_count}, المتخطى={skipped_count}, الأخطاء={error_count}"
        )

        return CSVImportResult(
            total_rows=total_rows,
            imported_count=imported_count,
            updated_count=updated_count,
            skipped_count=skipped_count,
            error_count=error_count,
            errors=errors,
            rejected_file_id=rejected_file_id,
        )

    @staticmethod
    def get_rejected_file_path(file_id: str) -> Path | None:
        """Return the validated path to a rejected-rows CSV file if it exists."""
        if not file_id or os.path.basename(file_id) != file_id:
            return None
        if not CSVImportService.SAFE_REJECTED_FILE_RE.fullmatch(file_id):
            return None
        base_dir = TEMP_UPLOAD_DIR.resolve()
        file_path = (base_dir / file_id).resolve()
        if file_path.parent != base_dir:
            return None
        return file_path if file_path.exists() else None


csv_import_service = CSVImportService()
