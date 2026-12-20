"""
Sales pipeline and deal stage configuration constants.
Separates stage metadata, colors, and default win probabilities from routers and services.
"""

from typing import Any

from nexuscrm.core.config import settings
from nexuscrm.modules.contacts.models import ContactStage

# العملة الافتراضية للنظام (تُقرأ ديناميكياً من إعدادات النظام / .env)
DEFAULT_CURRENCY = settings.DEFAULT_CURRENCY

# قائمة عملات شائعة للاقتراح السريع في الواجهة (دون حصر أو تقييد للمستخدم)
POPULAR_CURRENCIES = [
    "USD",
    "EUR",
    "GBP",
    "SAR",
    "AED",
    "EGP",
    "KWD",
    "QAR",
    "BHD",
    "OMR",
    "CAD",
    "AUD",
    "TRY",
]

# نسب الاحتمالية الافتراضية المحسوبة تلقائياً لكل مرحلة (Stage-Driven Probability)
STAGE_DEFAULT_PROBABILITIES: dict[ContactStage, int] = {
    ContactStage.LEAD: 15,  # عميل محتمل جديد: 15%
    ContactStage.QUALIFIED: 40,  # تم تأكيد الاحتياج والميزانية: 40%
    ContactStage.PROPOSAL: 65,  # تم إرسال العرض المالي: 65%
    ContactStage.NEGOTIATION: 85,  # مناقشة الشروط والخصومات: 85%
    ContactStage.WON: 100,  # تم التعاقد والبيع بنجاح: 100%
    ContactStage.LOST: 0,  # إلغاء أو خسارة الصفقة: 0%
}


class LocalizedStageDict(dict):
    """Dictionary for a pipeline stage that dynamically translates its title and description per request locale."""

    def __init__(
        self,
        key: str,
        desc_key: str,
        color: str,
        accent: str,
        badge: str,
        default_title: str,
        default_desc: str,
    ):
        super().__init__(
            {
                "title": default_title,
                "title_key": key,
                "description": default_desc,
                "description_key": desc_key,
                "color": color,
                "accent": accent,
                "badge": badge,
            }
        )
        self._key = key
        self._desc_key = desc_key
        self._default_title = default_title
        self._default_desc = default_desc

    @property
    def title(self) -> str:
        from nexuscrm.core.i18n import get_current_locale, get_translation

        return get_translation(self._key, locale=get_current_locale())

    @property
    def description(self) -> str:
        from nexuscrm.core.i18n import get_current_locale, get_translation

        return get_translation(self._desc_key, locale=get_current_locale())

    def __getitem__(self, item: str) -> Any:
        if item == "title":
            return self.title
        if item == "description":
            return self.description
        return super().__getitem__(item)

    def get(self, item: str, default: Any = None) -> Any:
        if item == "title":
            return self.title
        if item == "description":
            return self.description
        return super().get(item, default)


# خريطة خصائص المراحل الست تدعم التبديل اللغوي التلقائي مع حفظ التوافقية العكسية
STAGE_METADATA: dict[ContactStage, dict[str, Any]] = {
    ContactStage.LEAD: LocalizedStageDict(
        key="stage_lead",
        desc_key="stage_lead_desc",
        color="info",
        accent="border-info/30 bg-info/5 text-info",
        badge="badge-info",
        default_title="عميل محتمل",
        default_desc="فرص جديدة واردة",
    ),
    ContactStage.QUALIFIED: LocalizedStageDict(
        key="stage_qualified",
        desc_key="stage_qualified_desc",
        color="primary",
        accent="border-primary/30 bg-primary/5 text-primary",
        badge="badge-primary",
        default_title="مؤهل",
        default_desc="تم تأكيد الجدية والميزانية",
    ),
    ContactStage.PROPOSAL: LocalizedStageDict(
        key="stage_proposal",
        desc_key="stage_proposal_desc",
        color="secondary",
        accent="border-secondary/30 bg-secondary/5 text-secondary",
        badge="badge-secondary",
        default_title="تقديم عرض",
        default_desc="تم إرسال العرض المالي والفني",
    ),
    ContactStage.NEGOTIATION: LocalizedStageDict(
        key="stage_negotiation",
        desc_key="stage_negotiation_desc",
        color="warning",
        accent="border-warning/30 bg-warning/5 text-warning",
        badge="badge-warning",
        default_title="قيد التفاوض",
        default_desc="مناقشة الشروط والخصومات",
    ),
    ContactStage.WON: LocalizedStageDict(
        key="stage_won",
        desc_key="stage_won_desc",
        color="success",
        accent="border-success/30 bg-success/5 text-success",
        badge="badge-success",
        default_title="صفقة ناجحة",
        default_desc="تم توقيع العقد وإتمام البيع",
    ),
    ContactStage.LOST: LocalizedStageDict(
        key="stage_lost",
        desc_key="stage_lost_desc",
        color="error",
        accent="border-error/30 bg-error/5 text-error",
        badge="badge-error",
        default_title="صفقة خاسرة",
        default_desc="تم الإلغاء أو اختيار منافس",
    ),
}
