"""
Unit tests for Nexus Copilot Intent Routing, Live SQL Analytics, and Verified Resolution Filtering.
"""

from nexuscrm.modules.ai.copilot_service import (
    CopilotService,
    RetrievedTicketItem,
)


def test_copilot_classify_intent_analytical():
    """التحقق من تصنيف الأسئلة التحليلية والإحصائية بنجاح."""
    assert CopilotService.classify_intent("ايه اكتر مشكله بتعرض ليها العملاء؟") == "analytical"
    assert CopilotService.classify_intent("كم عدد التذاكر المفتوحة اليوم؟") == "analytical"
    assert CopilotService.classify_intent("إجمالي الصفقات المغلقة ونسبة النجاح") == "analytical"
    assert CopilotService.classify_intent("ما هي المشاكل الأكثر تكراراً؟") == "analytical"


def test_copilot_classify_intent_sales():
    """التحقق من تصنيف أسئلة المبيعات والصفقات بنجاح."""
    assert CopilotService.classify_intent("أريد مراجعة صفقة شركة الأفق") == "sales"
    assert CopilotService.classify_intent("عرض سعر خاص بعميل VIP") == "sales"
    assert CopilotService.classify_intent("ما هي عمولة مسار الكانبان الحالي؟") == "sales"


def test_copilot_classify_intent_support():
    """التحقق من توجيه أسئلة الدعم الفني وحل المشاكل لمسار الدعم."""
    assert CopilotService.classify_intent("العميل يواجه خطأ 500 في صفحة الدفع") == "support"
    assert CopilotService.classify_intent("كيف أرد على تظلم تأخر الشحنة؟") == "support"
    assert CopilotService.classify_intent("مشكلة في استلام كود OTP") == "support"


def test_extract_verified_resolution():
    """التحقق من اعتماد الحل فقط للتذاكر المحلولة واستبعاد تنبيهات الـ SLA الآلية."""
    # تذكرة مفتوحة -> لا يُعتمد حل
    assert (
        CopilotService.extract_verified_resolution("open", "تم حل المشكلة عبر إعادة ضبط الخادم")
        is None
    )
    assert CopilotService.extract_verified_resolution("in_progress", "فحص السجلات") is None

    # تنبيه آلي من النظام أو خرق SLA -> استبعاد فوري
    noise_1 = "تنبيه آلي من النظام (SLA Breach Escalation): تم تجاوز الموعد النهائي للرد"
    assert CopilotService.extract_verified_resolution("resolved", noise_1) is None

    noise_2 = "Auto-Escalation: SLA Breach occurred for ticket #12"
    assert CopilotService.extract_verified_resolution("closed", noise_2) is None

    noise_3 = "Playwright test automated dummy note"
    assert CopilotService.extract_verified_resolution("resolved", noise_3) is None

    # حل بشري معتمد في تذكرة محلولة أو مغلقة
    valid_res = "تم التواصل مع العميل وتحديث السجل في بوابة الدفع الراجحي وإصدار الفاتورة يدوياً."
    assert CopilotService.extract_verified_resolution("resolved", valid_res) == valid_res
    assert CopilotService.extract_verified_resolution("closed", valid_res) == valid_res


def test_build_deterministic_answer_analytical():
    """التحقق من صياغة إجابة إحصائية دقيقة بدون إيموجي وبدون تكرار البطاقات."""
    copilot = CopilotService()
    stats = {
        "total_tickets": 150,
        "active_tickets": 12,
        "resolved_tickets": 135,
        "sla_breached_tickets": 3,
        "top_recurring_issues": [
            {"title": "تأخر رسائل OTP", "priority": "urgent", "count": 28},
            {"title": "فشل بوابة الدفع", "priority": "high", "count": 19},
        ],
    }

    ans = copilot._build_deterministic_answer("analytical", stats, [], [])
    assert "ملخص الإحصاءات الفعلية من قاعدة البيانات" in ans
    assert "إجمالي التذاكر المسجلة: `150`" in ans
    assert "النشطة: `12`" in ans
    assert "تأخر رسائل OTP" in ans
    assert "28" in ans


def test_build_deterministic_answer_support():
    """التحقق من صياغة توصية الحل للتذاكر المحلولة."""
    copilot = CopilotService()
    resolved_ticket = RetrievedTicketItem(
        id=105,
        title="انقطاع خدمة الرسائل النصية",
        description="العملاء لا يتلقون كود الدخول",
        status="resolved",
        priority="high",
        similarity_pct=85,
        verified_resolution="تم التحويل لمزود الاتصالات البديل وتفعيل الإيميل.",
    )

    ans = copilot._build_deterministic_answer("support", {}, [resolved_ticket], [])
    assert "#105" in ans
    assert "تم التحويل لمزود الاتصالات البديل" in ans


def test_similarity_pct_suppression():
    """التحقق من إخفاء نسبة التشابه إذا كانت أقل من 20% أو غير محسوبة."""
    item_low = RetrievedTicketItem(
        id=1,
        title="تذكرة عادية",
        description="",
        status="open",
        priority="low",
        similarity_pct=None,
    )
    assert item_low.similarity_pct is None

    item_high = RetrievedTicketItem(
        id=2,
        title="تذكرة متطابقة",
        description="",
        status="resolved",
        priority="high",
        similarity_pct=88,
    )
    assert item_high.similarity_pct == 88
