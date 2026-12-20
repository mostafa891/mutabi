"""
NexusCRM — Centralized Jinja2 Templates Configuration.
Configures the Jinja2 environment with i18n translation helpers, RTL/LTR direction helpers, and filters.
"""

import time
from pathlib import Path
from typing import Any

from fastapi.templating import Jinja2Templates
from jinja2 import pass_context

from nexuscrm.core.config import settings
from nexuscrm.core.i18n import detect_locale, get_translation
from nexuscrm.core.security import render_copilot_markdown, sanitize_copilot_html

STATIC_VERSION = str(int(time.time()))

BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = BASE_DIR / "templates"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


@pass_context
def jinja_translate(context: dict[str, Any], key: str, **kwargs: Any) -> str:
    """Translate `key` using the locale stored on the template request context."""
    request = context.get("request")
    loc = "ar"
    if request:
        loc = getattr(request.state, "locale", None) or detect_locale(request)
    return get_translation(key, locale=loc, **kwargs)


@pass_context
def jinja_get_locale(context: dict[str, Any]) -> str:
    """Return the active request locale (`'ar'` or `'en'`) from the template context."""
    request = context.get("request")
    if request:
        return getattr(request.state, "locale", None) or detect_locale(request)
    return "ar"


@pass_context
def jinja_get_dir(context: dict[str, Any]) -> str:
    """Return the active page text direction (`'rtl'` or `'ltr'`) from the template context."""
    loc = jinja_get_locale(context)
    return "rtl" if loc == "ar" else "ltr"


def jinja_days_since(dt: Any) -> int:
    """Compute whole days elapsed since `dt` for deal-rotting indicators."""
    if not dt:
        return 0
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    if isinstance(dt, datetime):
        val = dt
    else:
        try:
            val = datetime.fromisoformat(str(dt))
        except Exception:
            return 0
    if val.tzinfo is None:
        val = val.replace(tzinfo=UTC)
    return max(0, int((now - val).total_seconds() // 86400))


templates.env.globals["_"] = jinja_translate
templates.env.globals["t"] = jinja_translate
templates.env.globals["get_locale"] = jinja_get_locale
templates.env.globals["get_dir"] = jinja_get_dir
templates.env.globals["hasattr"] = hasattr
templates.env.globals["getattr"] = getattr
templates.env.globals["static_version"] = STATIC_VERSION


def url_with_page(request: Any, page_num: int) -> str:
    """Build a pagination URL preserving existing request query parameters."""
    if request is None or not hasattr(request, "query_params"):
        return f"?page={page_num}"
    from urllib.parse import urlencode

    params = dict(request.query_params)
    params["page"] = str(page_num)
    path = getattr(request.url, "path", "") if hasattr(request, "url") else ""
    query_str = urlencode(params)
    return f"{path}?{query_str}" if query_str else f"{path}?page={page_num}"


templates.env.globals["url_with_page"] = url_with_page
templates.env.globals["demo_hide_advanced_nav"] = lambda: bool(settings.DEMO_HIDE_ADVANCED_NAV)
templates.env.filters["days_since"] = jinja_days_since
templates.env.filters["sanitize_html"] = sanitize_copilot_html
templates.env.filters["copilot_md"] = render_copilot_markdown
