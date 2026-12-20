"""
NexusCRM — Lightweight Internationalization (i18n) Engine.
Supports Arabic and English with dynamic bidirectional layout switching (RTL / LTR).
"""

import json
import logging
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import Response

from nexuscrm.core.config import settings

logger = logging.getLogger(__name__)

LOCALES_DIR = Path(__file__).resolve().parent.parent / "locales"

SUPPORTED_LOCALES = ("ar", "en")
DEFAULT_LOCALE = "ar"

# متغير السياق المحلي للطلب الحالي لدعم الترجمة الديناميكية في الميتاداتا والنماذج
_current_locale_var: ContextVar[str] = ContextVar("nexus_current_locale", default=DEFAULT_LOCALE)


def get_current_locale() -> str:
    """Return the active request locale from the `ContextVar`."""
    return _current_locale_var.get()


def set_current_locale(locale: str) -> None:
    """Set the active request locale in the `ContextVar`, defaulting to `'ar'` if unsupported."""
    if locale in SUPPORTED_LOCALES:
        _current_locale_var.set(locale)
    else:
        _current_locale_var.set(DEFAULT_LOCALE)


# تحميل القواميس إلى الذاكرة لسرعة استجابة فائقة (O(1) memory lookup)
_TRANSLATIONS: dict[str, dict[str, str]] = {}


def load_translations() -> None:
    """Load JSON translation dictionaries from the `locales` directory."""
    global _TRANSLATIONS
    for loc in SUPPORTED_LOCALES:
        loc_file = LOCALES_DIR / f"{loc}.json"
        if loc_file.exists():
            try:
                with open(loc_file, encoding="utf-8") as f:
                    _TRANSLATIONS[loc] = json.load(f)
            except Exception as e:
                logger.error(f"فشل قراءة ملف الترجمة {loc_file}: {e}")
                _TRANSLATIONS[loc] = {}
        else:
            logger.warning(f"ملف الترجمة غير موجود: {loc_file}")
            _TRANSLATIONS[loc] = {}


# تحميل القواميس عند استيراد الوحدة
load_translations()


def _has_translation(key: str, locale: str) -> bool:
    return key in _TRANSLATIONS.get(locale, {}) or key in _TRANSLATIONS.get(DEFAULT_LOCALE, {})


def get_translation(key: str, locale: str = DEFAULT_LOCALE, **kwargs: Any) -> str:
    """
    Look up a translated string for `key` and `locale`:
    - Checks the requested locale dictionary first.
    - Falls back to the default Arabic (`ar`) dictionary if missing.
    - Returns `key` unchanged if no translation exists.
    """
    locale_dict = _TRANSLATIONS.get(locale, {})
    text = locale_dict.get(key)

    if text is None:
        # Fallback إلى العربية
        text = _TRANSLATIONS.get(DEFAULT_LOCALE, {}).get(key, key)

    if kwargs and isinstance(text, str):
        try:
            return text.format(**kwargs)
        except Exception:
            return text

    return text or key


def detect_locale(request: Request) -> str:
    """
    Determine the user's preferred locale:
    1. Reads the explicit `'nexus_locale'` cookie set via the language switcher.
    2. Defaults to `'ar'` (Arabic RTL-first) when no valid cookie is present.
    """
    # 1. فحص الكوكي (الخيار الصريح للمستخدم)
    cookie_loc = request.cookies.get("nexus_locale")
    if cookie_loc and cookie_loc in SUPPORTED_LOCALES:
        return cookie_loc

    # 2. العربية هي اللغة الافتراضية للمنتج (RTL First)
    return DEFAULT_LOCALE


def get_request_translator(request: Request):
    """
    Resolve and bind the `_` translator function to the current request locale.
    Ensures flash/toast messages and responses follow the client's active UI language.
    """
    loc = detect_locale(request)
    set_current_locale(loc)

    def _(key: str, **kwargs: Any) -> str:
        return get_translation(key, locale=loc, **kwargs)

    return _


def set_locale_cookie(
    response: Response,
    locale: str,
    request: Request | None = None,
) -> None:
    """Persist the selected locale cookie on the response for one year."""
    if locale not in SUPPORTED_LOCALES:
        locale = DEFAULT_LOCALE

    is_secure = (
        settings.SECURE_COOKIES
        or settings.ENVIRONMENT == "production"
        or (request is not None and request.url.scheme == "https")
    )

    response.set_cookie(
        key="nexus_locale",
        value=locale,
        max_age=31536000,  # سنة كاملة
        path="/",
        samesite="lax",
        httponly=False,
        secure=is_secure,
    )


class LocalizedDict(dict):
    """Dictionary that resolves mapped fields dynamically using the active `ContextVar` locale."""

    def __init__(
        self,
        key_mappings: dict[str, str] | None = None,
        defaults: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        merged = dict(defaults or {})
        merged.update(kwargs)
        self._key_mappings: dict[str, str] = key_mappings or {}
        for field, tr_key in self._key_mappings.items():
            merged[f"{field}_key"] = tr_key
        super().__init__(merged)

    def _resolve_mapped(self, field: str) -> Any:
        tr_key = self._key_mappings[field]
        loc = get_current_locale()
        if _has_translation(tr_key, loc):
            return get_translation(tr_key, locale=loc)
        if super().__contains__(field):
            return super().__getitem__(field)
        return tr_key

    def __getattr__(self, name: str) -> Any:
        if name in self._key_mappings:
            return self._resolve_mapped(name)
        if name in self:
            return self[name]
        raise AttributeError(f"'LocalizedDict' object has no attribute '{name}'")

    def __getitem__(self, item: str) -> Any:
        if item in self._key_mappings:
            return self._resolve_mapped(item)
        return super().__getitem__(item)

    def get(self, item: str, default: Any = None) -> Any:
        if item in self._key_mappings:
            return self._resolve_mapped(item)
        return super().get(item, default)
