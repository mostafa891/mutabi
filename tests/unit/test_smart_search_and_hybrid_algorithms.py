"""
=============================================================================
Unit & Algorithmic Tests: Smart Search & Hybrid SQL Expressions
Tests Arabic normalization, pg_trgm expressions, Deal.is_rotting hybrid property,
and Customer Health Score SQL query generators.
=============================================================================
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import literal, select

from nexuscrm.core.database import import_all_models
from nexuscrm.core.query_helpers import (
    apply_smart_table_search,
    normalize_arabic_py,
    normalize_arabic_sql,
)
from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.modules.contacts.repository import (
    _build_contact_health_score_expr,
    _build_health_category_filter,
)
from nexuscrm.modules.pipeline.models import Deal

import_all_models()


def test_arabic_normalization_variations():
    """التحقق من تطبيع كافة أشكال الهمزات، التاء المربوطة، والتنوين في بايثون."""
    # تطبيع الألف والهمزات
    assert normalize_arabic_py("أحمد") == "احمد"
    assert normalize_arabic_py("إبراهيم") == "ابراهيم"
    assert normalize_arabic_py("آمنة") == "امنه"
    assert normalize_arabic_py("ٱستقبال") == "استقبال"

    # تطبيع التاء المربوطة والياء
    assert normalize_arabic_py("شركة التقنية") == "شركه التقنيه"
    assert normalize_arabic_py("مؤسسة فؤاد") == "مءسسه فءاد"
    assert normalize_arabic_py("مصطفى") == "مصطفي"

    # إزالة التشكيل والتنوين والكشيدة
    assert normalize_arabic_py("مُحَمَّدٌ") == "محمد"
    assert normalize_arabic_py("شـــركـة") == "شركه"
    assert normalize_arabic_py("") == ""
    assert normalize_arabic_py("   ") == ""


def test_arabic_sql_column_normalization_compilation():
    """التحقق من توليد دالة translate داخل تعبير SQL في PostgreSQL."""
    expr = normalize_arabic_sql(Contact.name)
    compiled = str(expr)
    assert "translate" in compiled.lower()
    assert "coalesce" in compiled.lower()


def test_apply_smart_table_search_expression():
    """التحقق من دمج تطبيع العربية مع ILIKE و Trigram Similarity في استعلامات الجداول."""
    # بحث قصير (< 3 أحرف): ILIKE فقط بدون similarity
    short_expr = apply_smart_table_search("عل", Contact.name)
    compiled_short = str(short_expr)
    assert "like" in compiled_short.lower()
    assert "similarity" not in compiled_short.lower()

    # بحث أطول (>= 3 أحرف): يدمج ILIKE و similarity
    full_expr = apply_smart_table_search("أحمد الشمري", Contact.name, Contact.email)
    compiled_full = str(full_expr.compile(compile_kwargs={"literal_binds": True}))
    assert "like" in compiled_full.lower()
    assert "similarity" in compiled_full.lower()
    # تأكد من تطبيع نص البحث في التعبير
    assert "احمد الشمري" in compiled_full


def test_deal_is_rotting_hybrid_property_instance():
    """التحقق من عمل Deal.is_rotting على مستوى كائن بايثون (Instance Level)."""
    now = datetime.now(UTC)
    deal = Deal(title="صفقة جديدة", stage=ContactStage.LEAD)

    # صفقة حديثة النشأة (يومان) -> غير راكدة
    deal.updated_at = now - timedelta(days=2)
    assert deal.is_rotting is False

    # صفقة تجاوزت حد مرحلة LEAD (10 أيام > 7 أيام) -> راكدة
    deal.updated_at = now - timedelta(days=10)
    assert deal.is_rotting is True

    # تجاوز موعد المتابعة المحدد -> راكدة فوراً
    deal.updated_at = now
    deal.next_action_at = now - timedelta(hours=2)
    assert deal.is_rotting is True

    # الصفقات الرابحة والخاسرة لا تركد إطلاقاً
    deal.stage = ContactStage.WON
    assert deal.is_rotting is False
    deal.stage = ContactStage.LOST
    assert deal.is_rotting is False


def test_deal_is_rotting_hybrid_property_sql_expression():
    """التحقق من توليد تعبير SQL قابل للفلترة والترتيب لـ Deal.is_rotting."""
    stmt = select(Deal).where(Deal.is_rotting.is_(True)).order_by(Deal.is_rotting.desc())
    compiled = str(stmt).lower()
    assert "where" in compiled
    assert "deals.is_deleted is false" in compiled
    assert "lower(deals.stage) not in" in compiled
    assert "extract(epoch from now() -" in compiled
    assert "deals.next_action_at < now()" in compiled
    assert "order by" in compiled


def test_contact_health_score_sql_expression():
    """التحقق من بناء تعبير SQL متكامل لحساب وترتيب صحة العميل (Health Score)."""
    deals_sum_sub = Decimal("60000.00")
    health_expr = _build_contact_health_score_expr(deals_sum_sub)
    stmt = select(Contact).order_by(health_expr.desc())
    compiled = str(stmt).lower()
    assert "case" in compiled
    assert "contacts.name is not null" in compiled
    assert "order by" in compiled


def test_health_category_sql_filter():
    """التحقق من شروط الفلترة الفئوية لصحة العميل (Golden, At Risk, Draining)."""
    deals_sum_sub = Deal.value
    deals_cnt_sub = literal(1)

    # فئة Golden: LTV >= 50,000
    golden_cond = _build_health_category_filter("golden", deals_sum_sub, deals_cnt_sub)
    assert golden_cond is not None
    assert "deals.value >= :value_1" in str(golden_cond).lower()

    # فئة At Risk: صفقات نشطة أو تذاكر مخترقة
    at_risk_cond = _build_health_category_filter("at_risk", deals_sum_sub, deals_cnt_sub)
    compiled_at_risk = str(at_risk_cond).lower()
    assert "tickets" in compiled_at_risk
    assert "is_sla_breached" in compiled_at_risk

    # فئة Draining: LTV < 5,000
    draining_cond = _build_health_category_filter("draining", deals_sum_sub, deals_cnt_sub)
    assert draining_cond is not None
    assert "deals.value < :value_1" in str(draining_cond).lower()
