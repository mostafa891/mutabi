from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.modules.contacts.csv_schemas import CSVImportRequest, DuplicatePolicy
from nexuscrm.modules.contacts.csv_service import csv_import_service
from nexuscrm.modules.contacts.models import Contact, ContactStage


def test_match_column_name_standard_and_custom():
    """التحقق من المطابقة الذكية للأسماء العربية والإنجليزية واكتشاف الحقول المخصصة."""
    # مطابقة الحقول الأساسية
    assert csv_import_service.match_column_name("اسم العميل") == "name"
    assert csv_import_service.match_column_name("Client Full Name") == "name"
    assert csv_import_service.match_column_name("رقم الجوال") == "phone"
    assert csv_import_service.match_column_name("Mobile Number") == "phone"
    assert csv_import_service.match_column_name("البريد الإلكتروني") == "email"
    assert csv_import_service.match_column_name("الشركة") == "company"
    assert csv_import_service.match_column_name("المسمى الوظيفي") == "job_title"

    # الحقول غير القياسية تتحول تلقائياً إلى custom_fields
    assert csv_import_service.match_column_name("الميزانية") == "custom_fields:الميزانية"
    assert csv_import_service.match_column_name("نوع العقار") == "custom_fields:نوع العقار"
    assert csv_import_service.match_column_name("المدينة") == "custom_fields:المدينة"


async def test_generate_preview_csv():
    """التحقق من توليد معاينة سريعة لملف CSV واكتشاف الأعمدة وعينة البيانات."""
    csv_content = """اسم العميل,رقم الجوال,البريد,الميزانية,المدينة
خالد العتيبي,+966501112233,khalid@test.com,500,000 ريال,الرياض
سارة أحمد,+966502223344,sara@test.com,750,000 ريال,جدة
""".encode("utf-8-sig")

    preview = await csv_import_service.generate_preview(csv_content, "clients.csv")

    assert preview.filename == "clients.csv"
    assert preview.total_preview_rows == 2
    assert "اسم العميل" in preview.headers
    assert "الميزانية" in preview.headers
    assert preview.suggested_mapping["اسم العميل"] == "name"
    assert preview.suggested_mapping["رقم الجوال"] == "phone"
    assert preview.suggested_mapping["البريد"] == "email"
    assert preview.suggested_mapping["الميزانية"] == "custom_fields:الميزانية"
    assert preview.suggested_mapping["المدينة"] == "custom_fields:المدينة"


async def test_process_import_with_custom_fields_and_skip_duplicates(db_session: AsyncSession):
    """التحقق من تنفيذ الاستيراد الفعلي مع تخزين الحقول المخصصة وتخطي المكرر."""
    import time

    ts = int(time.time() * 1000)
    email1 = f"m_abdullah_{ts}@test.com"
    email2 = f"fatima_{ts}@test.com"
    phone1 = f"+96655{ts % 10000000:07d}"
    phone2 = f"+96656{ts % 10000000:07d}"

    csv_content = f"""الاسم الكامل,الهاتف,البريد الإلكتروني,نوع العقار,الميزانية
محمد عبد الله,{phone1},{email1},فيلا,1200000
فاطمة إبراهيم,{phone2},{email2},شقة دورين,850000
""".encode()

    preview = await csv_import_service.generate_preview(csv_content, "import_test.csv")

    import_request = CSVImportRequest(
        temp_file_id=preview.temp_file_id,
        column_mapping={
            "الاسم الكامل": "name",
            "الهاتف": "phone",
            "البريد الإلكتروني": "email",
            "نوع العقار": "custom_fields:نوع العقار",
            "الميزانية": "custom_fields:الميزانية",
        },
        duplicate_policy=DuplicatePolicy.SKIP,
        default_stage=ContactStage.LEAD,
    )

    result = await csv_import_service.process_import(db_session, import_request)

    assert result.total_rows == 2
    assert result.imported_count == 2
    assert result.skipped_count == 0

    # التحقق من وجود السجلات في قاعدة البيانات مع الـ custom_fields
    stmt = select(Contact).where(Contact.email == email1)
    contact = (await db_session.execute(stmt)).scalar_one()
    assert contact.name == "محمد عبد الله"
    assert contact.phone == phone1
    assert contact.custom_fields["نوع العقار"] == "فيلا"
    assert contact.custom_fields["الميزانية"] == "1200000"


async def test_process_import_update_policy(db_session: AsyncSession):
    """التحقق من سياسة التحديث (Update Policy) عند استيراد بيانات عميل موجود مسبقاً."""
    # 1. إضافة عميل مسبقاً
    existing_contact = Contact(
        name="عميل سابق",
        phone="+966599999999",
        email="existing@test.com",
        stage=ContactStage.LEAD,
        custom_fields={"المدينة": "الدمام"},
    )
    db_session.add(existing_contact)
    await db_session.commit()

    # 2. ملف استيراد يحتوي على نفس البريد مع بيانات وحقول جديدة
    csv_content = """الاسم,الهاتف,البريد,الوظيفة,الميزانية
عميل سابق محدث,+966599999999,existing@test.com,مدير مبيعات,300000
""".encode()

    preview = await csv_import_service.generate_preview(csv_content, "update_test.csv")

    import_request = CSVImportRequest(
        temp_file_id=preview.temp_file_id,
        column_mapping={
            "الاسم": "name",
            "الهاتف": "phone",
            "البريد": "email",
            "الوظيفة": "job_title",
            "الميزانية": "custom_fields:الميزانية",
        },
        duplicate_policy=DuplicatePolicy.UPDATE,
    )

    result = await csv_import_service.process_import(db_session, import_request)

    assert result.imported_count == 0
    assert result.updated_count == 1

    # فحص دمج الحقول المخصصة والبيانات
    await db_session.refresh(existing_contact)
    assert existing_contact.name == "عميل سابق محدث"
    assert existing_contact.job_title == "مدير مبيعات"
    # الحقل القديم ما زال موجوداً مع الحقل الجديد!
    assert existing_contact.custom_fields["المدينة"] == "الدمام"
    assert existing_contact.custom_fields["الميزانية"] == "300000"


async def test_process_import_with_extra_columns_and_corrupted_data(db_session: AsyncSession):
    """
    اختبار متقدم: معالجة ملف يحتوي على أعمدة زائدة وبيانات مشوهة:
    - أعمدة غير قياسية زائدة تُحول تلقائياً إلى custom_fields.
    - أعمدة مهملة تم تحديد تجاهلها (ignore).
    - أسطر معطوبة بدون هاتف أو بريد صالح (تسجل كأخطاء في error_count).
    - أسطر بدون اسم يتم توليد اسم استرشادي لها تلقائياً من البريد أو الهاتف.
    - هواتف مشوهة بتنسيقات مختلفة يتم تنظيفها بنجاح.
    - أسطر مكررة داخل نفس الملف يتم تخطيها لمنع تكرار الإدخال.
    - أسطر فارغة تماماً يتم تجاهلها بسلاسة دون أخطاء.
    """
    csv_raw = (
        "الاسم الكامل,الهاتف,البريد,معرف تتبع المبيعات,عمود مهمل,تقييم العميل\n"
        # 1. عميل سليم مع هاتف بصيغة أقواس وبريد بحروف كبيرة وأعمدة إضافية
        "ياسر القحطاني, (050) 111-2233 , YASSER@TEST.COM , TRK-9901 , بيانات غير مهمة , VIP\n"
        # 2. سطر مشوه: لا يوجد هاتف صالح (نص) ولا بريد صالح (بدون نطاق) -> يجب أن يُرفض كخطأ
        "عميل فاسد, invalid-phone , bad-email-format , TRK-9902 , خردة , عادي\n"
        # 3. سطر بدون اسم ولكن به هاتف صالح -> يتم توليد اسم استرشادي له تلقائياً
        ", +966504445566 , , TRK-9903 , قيمة , محتمل\n"
        # 4. سطر مكرر لنفس الهاتف السابق في نفس الملف -> يجب أن يتخطاه المحرك (Same batch duplicate)
        "اسم مكرر, +966504445566 , duplicate@test.com , TRK-9904 , قيمة , محتمل\n"
        # 5. سطر بهاتف معطوب (أقل من 7 أرقام) ولكن بريد صالح وبدون اسم -> اسم من البريد وتجاهل الهاتف
        ", 123 , sole.valid.email@test.com , TRK-9905 , قيمة , برونزي\n"
        # 6. سطر فارغ تماماً -> يتم تجاهله
        " , , , , , \n"
    ).encode()

    # توليد المعاينة
    preview = await csv_import_service.generate_preview(csv_raw, "corrupted_test.csv")

    assert "معرف تتبع المبيعات" in preview.headers
    assert "عمود مهمل" in preview.headers
    assert "تقييم العميل" in preview.headers

    # إعداد خريطة الأعمدة مع تجاهل العمود المهمل
    mapping = {
        "الاسم الكامل": "name",
        "الهاتف": "phone",
        "البريد": "email",
        "معرف تتبع المبيعات": "custom_fields:tracking_id",
        "عمود مهمل": "ignore",  # تم استبعاده عمداً
        "تقييم العميل": "custom_fields:client_tier",
    }

    import_request = CSVImportRequest(
        temp_file_id=preview.temp_file_id,
        column_mapping=mapping,
        duplicate_policy=DuplicatePolicy.SKIP,
        default_stage=ContactStage.LEAD,
    )

    result = await csv_import_service.process_import(db_session, import_request)

    # التحقق من دقة النتائج:
    # إجمالي الأسطر غير الفارغة = 5
    assert result.total_rows == 5
    # تم إدخال 3 عملاء صالحين (ياسر، والعميل بالهاتف فقط، والعميل بالبريد فقط)
    assert result.imported_count == 3
    # سطر واحد مكرر في نفس الدفعة
    assert result.skipped_count == 1
    # سطر واحد مشوه بالكامل تم رفضه
    assert result.error_count == 1
    assert len(result.errors) >= 1
    assert "لا يمتلك هاتفاً أو بريداً" in result.errors[0] or "تم تخطيه" in result.errors[0]

    # التحقق من صحة تنظيف البيانات في قاعدة البيانات:
    # 1. فحص ياسر: تنظيف الهاتف والحروف الكبيرة وتخزين الحقول المخصصة وتجاهل العمود المهمل
    stmt_yasser = select(Contact).where(Contact.email == "yasser@test.com")
    yasser = (await db_session.execute(stmt_yasser)).scalar_one()
    assert yasser.name == "ياسر القحطاني"
    assert yasser.phone == "+966501112233"  # تم تنظيف الأقواس والمسافات والشرطات وتوحيدها E.164
    assert yasser.custom_fields["tracking_id"] == "TRK-9901"
    assert yasser.custom_fields["client_tier"] == "VIP"
    assert "عمود مهمل" not in yasser.custom_fields

    # 2. فحص العميل الذي لم يكن له اسم: تم توليد اسم تلقائي له
    stmt_phone_only = select(Contact).where(Contact.phone == "+966504445566")
    phone_only_client = (await db_session.execute(stmt_phone_only)).scalar_one()
    assert phone_only_client.name == "عميل (+966504445566)"
    assert phone_only_client.custom_fields["tracking_id"] == "TRK-9903"

    # 3. فحص العميل الذي كان هاتفه فاسداً وبريده صالحاً
    stmt_email_only = select(Contact).where(Contact.email == "sole.valid.email@test.com")
    email_only_client = (await db_session.execute(stmt_email_only)).scalar_one()
    assert email_only_client.name == "Sole.valid.email"
    assert email_only_client.phone is None  # تم رفض '123' لأنه أقل من 7 أرقام
    assert email_only_client.custom_fields["client_tier"] == "برونزي"


async def test_preflight_validation_and_rejected_csv_generation(db_session: AsyncSession):
    """التحقق من الفحص المسبق لجودة البيانات وتوليد ملف CSV بالسطور المرفوضة للإصلاح."""
    import uuid

    from nexuscrm.modules.contacts.csv_schemas import ErrorHandlingStrategy

    uid = uuid.uuid4().hex[:6]
    email1 = f"valid1_{uid}@test.com"
    email2 = f"valid2_{uid}@test.com"
    phone1 = f"+96651{uid[:5]}"
    phone2 = f"+96659{uid[:5]}"

    csv_raw = (
        "الاسم الكامل,الهاتف,البريد\n"
        f"عميل سليم 1,{phone1},{email1}\n"
        "عميل بدون وسيلة تواصل,,\n"
        f"عميل سليم 2,{phone2},{email2}\n"
    ).encode()

    preview = await csv_import_service.generate_preview(csv_raw, "preflight_test.csv")
    assert preview.total_file_rows == 3
    assert preview.valid_rows_count == 2
    assert preview.invalid_rows_count == 1
    assert len(preview.sample_invalid_reasons) == 1
    assert "السطر 3" in preview.sample_invalid_reasons[0]

    # استيراد مع استراتيجية توليد ملف الأخطاء
    import_req = CSVImportRequest(
        temp_file_id=preview.temp_file_id,
        column_mapping={"الاسم الكامل": "name", "الهاتف": "phone", "البريد": "email"},
        error_handling_strategy=ErrorHandlingStrategy.IMPORT_AND_DOWNLOAD_ERRORS,
    )
    result = await csv_import_service.process_import(db_session, import_req)
    assert result.imported_count == 2
    assert result.error_count == 1
    assert result.rejected_file_id is not None
    assert result.rejected_file_id.startswith("rejected_")

    # فحص مسار ومحتوى ملف الأخطاء
    rejected_path = csv_import_service.get_rejected_file_path(result.rejected_file_id)
    assert rejected_path is not None
    assert rejected_path.exists()
    content = rejected_path.read_text(encoding="utf-8-sig")
    assert "عميل بدون وسيلة تواصل" in content
    assert "سبب الرفض" in content


async def test_preflight_abort_strategy(db_session: AsyncSession):
    """التحقق من إلغاء الاستيراد في حال اختيار العميل التراجع لمراجعة الملف الأصلي."""
    from nexuscrm.modules.contacts.csv_schemas import ErrorHandlingStrategy

    csv_raw = "الاسم,الهاتف\nعميل إلغاء,+966500000000\n".encode()
    preview = await csv_import_service.generate_preview(csv_raw, "abort_test.csv")

    import_req = CSVImportRequest(
        temp_file_id=preview.temp_file_id,
        column_mapping={"الاسم": "name", "الهاتف": "phone"},
        error_handling_strategy=ErrorHandlingStrategy.ABORT,
    )
    result = await csv_import_service.process_import(db_session, import_req)
    assert result.total_rows == 0
    assert result.imported_count == 0
    assert "إلغاء عملية الاستيراد" in result.errors[0]
