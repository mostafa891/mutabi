"""اختبارات الوحدة لنماذج وخدمة الذكاء الاصطناعي (AI Schemas & Service Unit Tests)."""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from nexuscrm.modules.ai.schemas import ExtractedCRMDataSchema
from nexuscrm.modules.ai.service import NexusAIService


def test_extracted_crm_data_schema():
    """التحقق من صحة مخطط البيانات المستخرجة."""
    data = ExtractedCRMDataSchema(
        contact_name="خالد السعيد",
        contact_phone="0501234567",
        contact_email="khaled@example.com",
        company_name="شركة التقنية",
        deal_title="تطبيق الجوال",
        deal_value=Decimal("15000.00"),
        deal_currency="SAR",
        suggested_stage="proposal",
        customer_sentiment="positive",
        key_objections=["موعد التسليم"],
        interaction_summary="تواصل العميل لطلب عرض سعر لتطبيق الجوال.",
    )

    assert data.contact_name == "خالد السعيد"
    assert data.deal_value == Decimal("15000.00")
    assert data.customer_sentiment == "positive"
    assert data.deal_currency == "SAR"


def test_heuristic_fallback_extractor():
    """فحص قدرة المحلل الاستدلالي على استخراج البيانات بدون اتصال خارجي."""
    text = (
        "تواصل معي الأستاذ فهد القحطاني من شركة الأفق هاتف 0559876543 وبريد fahad@alofooq.sa "
        "مهتم جداً وممتاز وموافق على المنظومة، وطلب عرض سعر بقيمة 35000 ريال."
    )

    extracted = NexusAIService._fallback_heuristic_extractor(text)

    assert "فهد" in extracted.contact_name
    assert extracted.contact_phone == "0559876543"
    assert extracted.contact_email == "fahad@alofooq.sa"
    assert extracted.deal_value == Decimal("35000")
    assert extracted.deal_currency == "SAR"
    assert extracted.customer_sentiment == "positive"
    assert extracted.raw_text == text


@pytest.mark.asyncio
async def test_extract_crm_data_with_mocked_litellm():
    """فحص استخراج البيانات عند توفر استجابة LiteLLM API."""
    mock_response = MagicMock()
    mock_response.choices = [
        MagicMock(
            message=MagicMock(
                content="""{
                    "contact_name": "سارة المحمد",
                    "contact_phone": "0541122334",
                    "contact_email": "sara@company.com",
                    "company_name": "حلول الأعمال",
                    "job_title": "مديرة المشتريات",
                    "deal_title": "اشتراك المؤسسات السنوي",
                    "deal_value": "45000.00",
                    "deal_currency": "SAR",
                    "suggested_stage": "negotiation",
                    "customer_sentiment": "hesitant",
                    "key_objections": ["تكلفة التدريب"],
                    "interaction_summary": "مكالمة مفاوضات على سعر الاشتراك السنوي."
                }"""
            )
        )
    ]

    with patch("nexuscrm.core.config.settings.LLM_API_KEY", "test-key"):
        with patch("litellm.acompletion", new_callable=AsyncMock, return_value=mock_response):
            result = await NexusAIService.extract_crm_data_multimodal(
                text_content="مكالمة مع سارة المحمد"
            )

            assert result.contact_name == "سارة المحمد"
            assert result.company_name == "حلول الأعمال"
            assert result.deal_value == Decimal("45000.00")
            assert result.customer_sentiment == "hesitant"


def test_normalize_and_validate_json_markdown_blocks():
    """التحقق من قدرة المنظف العام على استخراج الـ JSON من كتل Markdown البرمجية للنماذج المختلفة."""
    raw_response = """
    إليك بيانات العميل المستخرجة:
    ```json
    {
        "contact_name": "عبدالله الراجحي",
        "contact_phone": "0559988776",
        "contact_email": "abdullah@rajhi.sa",
        "company_name": "مجموعة الراجحي الاستثمارية",
        "job_title": "الرئيس التنفيذي",
        "deal_title": "منظومة إدارة العلاقات المؤسسية",
        "deal_value": "120000.00",
        "deal_currency": "SAR",
        "suggested_stage": "proposal",
        "customer_sentiment": "positive",
        "key_objections": [],
        "interaction_summary": "مكالمة ممتازة لطلب عرض سعر شامل للمنظومة."
    }
    ```
    نتمنى لكم التوفيق!
    """

    res = NexusAIService._normalize_and_validate_json(raw_response, "مكالمة مع عبدالله الراجحي")
    assert res.contact_name == "عبدالله الراجحي"
    assert res.deal_value == Decimal("120000.00")
    assert res.company_name == "مجموعة الراجحي الاستثمارية"
    assert res.customer_sentiment == "positive"


@pytest.mark.asyncio
async def test_extract_crm_data_dynamic_model_and_provider_override():
    """التحقق من إمكانية تجاوز النموذج والمفتاح ديناميكياً لأي مزود (OpenAI, Anthropic, Ollama)."""
    mock_response = MagicMock()
    mock_response.choices = [
        MagicMock(
            message=MagicMock(
                content='{"contact_name": "ماجد الحربي", "deal_value": "5000.00", "deal_currency": "SAR", "customer_sentiment": "neutral", "suggested_stage": "lead", "key_objections": [], "interaction_summary": "تواصل أولي"}'
            )
        )
    ]

    mock_acompletion = AsyncMock(return_value=mock_response)
    with patch("litellm.acompletion", mock_acompletion):
        res = await NexusAIService.extract_crm_data_multimodal(
            text_content="مكالمة ماجد",
            model="anthropic/claude-3-5-sonnet-20241022",
            api_key="sk-ant-test-key",
            api_base="https://custom.ai.endpoint",
        )

        assert res.contact_name == "ماجد الحربي"
        assert res.deal_value == Decimal("5000.00")
        # التأكد من تمرير النموذج والمفتاح الديناميكي لـ LiteLLM
        mock_acompletion.assert_called()
        call_kwargs = mock_acompletion.call_args.kwargs
        assert call_kwargs["model"] == "anthropic/claude-3-5-sonnet-20241022"
        assert call_kwargs["api_key"] == "sk-ant-test-key"
        assert call_kwargs["api_base"] == "https://custom.ai.endpoint"


def test_audio_quota_exhausted_fallback_warning():
    """التحقق من توليد رسالة تنبيهية عند رفع ملف صوتي وتعذر المعالجة اللغوية."""
    res = NexusAIService._fallback_heuristic_extractor("", had_audio=True)
    assert res.extraction_source == "quota_exhausted_audio"
    assert res.audio_fallback_warning is not None
    assert "تفريغ التسجيل الصوتي" in res.audio_fallback_warning
    assert res.contact_name == "عميل جديد"
    assert "مكالمة مسجلة" in res.interaction_summary
