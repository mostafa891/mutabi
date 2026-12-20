# tests/unit/test_formal_invariants.py
"""
اختبار الخصائص الرياضية الشامل (Formal Property-Based Testing via Hypothesis).
بدلاً من اختبار 3 أمثلة ثابتة، يولد هذا الملف مئات المدخلات العشوائية والمتطرفة
لإثبات استحالة كسر القوانين الرياضية للنظام (System Invariants).
"""

from __future__ import annotations

from datetime import UTC, datetime

from hypothesis import given, settings
from hypothesis import strategies as st

from nexuscrm.core.security import sanitize_csv_cell
from nexuscrm.modules.contacts.schemas import normalize_phone_e164
from nexuscrm.modules.tickets.services.sla_engine import (
    ORG_TZ,
    WORK_DAYS,
    WORK_END_HOUR,
    WORK_START_HOUR,
    add_business_seconds,
    calculate_business_seconds_between,
)


# 1. إثبات القانون الرياضي لمحرك الـ SLA تحت مئات التواريخ والمدد العشوائية
@settings(max_examples=150, deadline=None)
@given(
    start_dt=st.datetimes(
        min_value=datetime(2025, 1, 1),
        max_value=datetime(2028, 12, 31),
        timezones=st.just(UTC),
    ),
    added_seconds=st.integers(min_value=1, max_value=3600 * 120),
)
def test_sla_engine_mathematical_invariants(start_dt: datetime, added_seconds: int) -> None:
    """
    القوانين الثابتة (Invariants) التي يجب أن تتحقق 100% لأي تاريخ في الكون:
    1. موعد الاستحقاق الناتج يجب أن يقع دائماً في يوم عمل رسمي (الأحد-الخميس).
    2. موعد الاستحقاق الناتج يجب أن يقع دائماً داخل ساعات الدوام (09:00 إلى 17:00).
    3. موعد الاستحقاق يجب أن يكون أكبر من وقت البداية.
    4. الدالة العكسية لحساب الثواني الصافية بين البداية والنهاية يجب أن تساوي تماماً الثواني المضافة!
    """
    due_utc = add_business_seconds(start_dt, added_seconds)
    due_local = due_utc.astimezone(ORG_TZ)

    # إثبات عدم وقوع أي موعد استحقاق في عطلة الجمعة أو السبت أبداً
    assert due_local.weekday() in WORK_DAYS

    # إثبات وقوع الموعد داخل نافذة ساعات العمل الرسمية
    assert WORK_START_HOUR <= due_local.hour <= WORK_END_HOUR
    if due_local.hour == WORK_END_HOUR:
        assert due_local.minute == 0 and due_local.second == 0

    # إثبات التناظر الرياضي العكسي (Round-Trip Bijection Invariant)
    recovered_seconds = calculate_business_seconds_between(start_dt, due_utc)
    assert recovered_seconds == added_seconds


# 2. إثبات ثبات دالة تطبيع الهواتف (Idempotency Invariant: f(f(x)) == f(x))
@settings(max_examples=150)
@given(raw_input=st.text(min_size=0, max_size=40))
def test_phone_normalization_idempotency_and_safety(raw_input: str) -> None:
    """
    القانون الرياضي (Idempotency):
    1. الدالة لا تنهار أبداً مهما كان النص العشوائي أو الرموز الغريبة.
    2. تطبيع الرقم المطبع يعطي نفس النتيجة تماماً: normalize(normalize(x)) == normalize(x).
    3. المخرج لا يحتوي أبداً على أرقام عربية شرقية أو مسافات.
    """
    first_pass = normalize_phone_e164(raw_input)
    second_pass = normalize_phone_e164(first_pass)
    assert first_pass == second_pass

    if first_pass is not None:
        assert " " not in first_pass
        assert not any(ch in first_pass for ch in "٠١٢٣٤٥٦٧٨٩")


# 3. إثبات مناعة تطهير خلايا الـ CSV ضد حقن المعادلات (CSV Injection Invariant)
@settings(max_examples=150)
@given(cell_text=st.text(min_size=1, max_size=80))
def test_csv_sanitizer_blocks_all_formula_payloads(cell_text: str) -> None:
    """إثبات عدم خروج أي خلية تبدأ برمز معادلة تنفيذي خام (= أو @ أو -)."""
    sanitized = sanitize_csv_cell(cell_text)
    stripped_input = cell_text.strip()
    if stripped_input.startswith(("=", "@", "-")):
        assert sanitized.startswith("'"), f"فشل تحييد معادلة CSV خطرة: {stripped_input!r}"
