import json
import logging
import time
from collections.abc import Callable
from typing import Any

import httpx

from nexuscrm.core.config import settings
from nexuscrm.core.mailer import mailer_service
from nexuscrm.core.security import is_safe_webhook_url

logger = logging.getLogger(__name__)

_workflow_http_client: httpx.AsyncClient | None = None


def get_workflow_http_client() -> httpx.AsyncClient:
    """Return a shared HTTP client with connection pooling and disabled auto-redirects for SSRF protection."""
    global _workflow_http_client
    if _workflow_http_client is None or _workflow_http_client.is_closed:
        _workflow_http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=5.0),
            limits=httpx.Limits(max_keepalive_connections=20, max_connections=50),
            follow_redirects=False,
        )
    return _workflow_http_client


async def close_workflow_http_client():
    """Close the shared HTTP client connection pool on server shutdown."""
    global _workflow_http_client
    if _workflow_http_client is not None and not _workflow_http_client.is_closed:
        await _workflow_http_client.aclose()
        _workflow_http_client = None


class WorkflowExternalActions:
    """Production executor for email, WhatsApp, and outbound webhook nodes in automated workflows."""

    @staticmethod
    async def execute_send_email(
        node_data: dict[str, Any],
        context: dict[str, Any],
        interpolate_fn: Callable[[str, dict[str, Any]], str],
    ) -> dict[str, Any]:
        """Send an email via the built-in SMTP mailer service with variable interpolation."""
        raw_to = (
            node_data.get("to_email")
            or node_data.get("recipient")
            or node_data.get("to")
            or "{{contact.email}}"
        )
        raw_subject = node_data.get("subject") or "إشعار من النظام"
        raw_body = node_data.get("body") or node_data.get("message") or ""

        to_email = interpolate_fn(str(raw_to), context).strip()
        subject = interpolate_fn(str(raw_subject), context).strip()
        body = interpolate_fn(str(raw_body), context).strip()

        # إذا لم يتم تحديد بريد وجهة صريح، نستخرجه من سياق العميل
        if not to_email or "@" not in to_email:
            contact_email = context.get("email") or (
                context.get("contact", {}).get("email")
                if isinstance(context.get("contact"), dict)
                else None
            )
            if contact_email and "@" in str(contact_email):
                to_email = str(contact_email).strip()

        # في حال غياب البريد بالكامل: نتخطى العقدة بأمان دون إسقاط المسار
        if not to_email or "@" not in to_email:
            logger.info("تم تخطي إرسال البريد لعدم توفر بريد إلكتروني صالح: '%s'", to_email)
            return {
                "action": "send_email",
                "sent": False,
                "status": "skipped",
                "reason": "missing_or_invalid_email",
                "recipient": to_email or "None",
                "subject": subject,
            }

        # في وضع الاختبار التجريبي، نحاكي الإرسال بأمان تام دون استدعاء خدمة SMTP
        if context.get("test_mode"):
            logger.info(
                "محاكاة آمنة لإرسال البريد الإلكتروني في وضع الاختبار التجريبي: '%s'", to_email
            )
            return {
                "action": "send_email",
                "sent": True,
                "mode": "dry_run",
                "recipient": to_email,
                "subject": subject,
                "preview_body": (body or subject)[:80],
                "status": "simulated",
            }

        result = await mailer_service.send_email(
            to_email=to_email,
            subject=subject,
            plain_body=body or f"إشعار آلي بخصوص: {subject}",
        )

        logger.info(
            "Workflow email dispatched: to=%s, sent=%s, subject=%s",
            to_email,
            result.get("sent"),
            subject[:80],
        )

        return {"action": "send_email", **result}

    @staticmethod
    async def execute_send_whatsapp(
        node_data: dict[str, Any],
        context: dict[str, Any],
        interpolate_fn: Callable[[str, dict[str, Any]], str],
    ) -> dict[str, Any]:
        """Send a WhatsApp message via Meta Cloud API / WAHA, or simulate safely in dry-run mode."""
        raw_phone = node_data.get("phone") or "{{contact.phone}}"
        raw_message = (
            node_data.get("message")
            or node_data.get("body")
            or node_data.get("template")
            or "إشعار تجريبي من مسار العمل"
        )

        phone = interpolate_fn(str(raw_phone), context).strip().lstrip("+")
        message = interpolate_fn(str(raw_message), context).strip()

        # في حال عدم وجود رقم هاتف في الإعدادات، نبحث في سياق العميل
        if not phone or phone == "{{contact.phone}}":
            c_phone = context.get("phone") or (
                context.get("contact", {}).get("phone")
                if isinstance(context.get("contact"), dict)
                else None
            )
            phone = str(c_phone).strip().lstrip("+") if c_phone else ""

        # في وضع الاختبار التجريبي، نحاكي الإرسال بأمان دون استدعاء بوابات WhatsApp
        if context.get("test_mode"):
            logger.info("محاكاة آمنة لإرسال WhatsApp في وضع الاختبار التجريبي: '%s'", phone)
            return {
                "action": "send_whatsapp",
                "sent": True,
                "mode": "dry_run",
                "phone": phone or "unknown",
                "preview": message[:80],
                "status": "simulated",
            }

        if not settings.WHATSAPP_ENABLED:
            logger.info("WhatsApp disabled; dry-run message to %s: %s", phone, message[:60])
            return {
                "action": "send_whatsapp",
                "sent": True,
                "mode": "dry_run",
                "phone": phone or "unknown",
                "preview": message[:80],
                "status": "dispatched",
            }

        if not phone:
            return {
                "action": "send_whatsapp",
                "sent": False,
                "error": "رقم هاتف العميل غير متوفر لإرسال رسالة WhatsApp",
                "status": "missing_phone",
            }

        headers = {"Content-Type": "application/json"}
        if settings.WHATSAPP_API_TOKEN:
            headers["Authorization"] = f"Bearer {settings.WHATSAPP_API_TOKEN}"
            headers["X-Api-Key"] = settings.WHATSAPP_API_TOKEN

        payload = {
            "session": settings.WHATSAPP_SESSION,
            "chatId": f"{phone}@c.us" if "@" not in phone else phone,
            "phone": phone,
            "text": message,
        }

        try:
            client = get_workflow_http_client()
            resp = await client.post(settings.WHATSAPP_API_URL, json=payload, headers=headers)
            resp.raise_for_status()
            return {
                "action": "send_whatsapp",
                "sent": True,
                "mode": "live_api",
                "status_code": resp.status_code,
                "phone": phone,
                "status": "delivered",
            }
        except Exception as exc:
            logger.error("فشل إرسال رسالة WhatsApp عبر البوابة: %s", exc)
            return {
                "action": "send_whatsapp",
                "sent": False,
                "error": str(exc),
                "status": "gateway_error",
            }

    @staticmethod
    async def execute_outbound_webhook(
        node_data: dict[str, Any],
        context: dict[str, Any],
        interpolate_fn: Callable[[str, dict[str, Any]], str],
    ) -> dict[str, Any]:
        """Send an outbound webhook request signed with HMAC-SHA256 for payload authentication."""
        target_url = interpolate_fn(str(node_data.get("url", "")), context).strip()
        method = str(node_data.get("method") or "POST").upper()

        if not target_url.startswith(("http://", "https://")):
            return {
                "action": "webhook_outbound",
                "error": f"رابط Webhook غير صالح: '{target_url}'",
                "status": "invalid_url",
            }

        # الفحص الأمني الصارم ضد هجمات تزوير طلبات الخادم (SSRF Mitigation)
        is_safe, sec_reason = is_safe_webhook_url(target_url)
        if not is_safe:
            logger.warning("تم حظر طلب Webhook صادر غير آمن إلى %s: %s", target_url, sec_reason)
            return {
                "action": "webhook_outbound",
                "url": target_url,
                "error": f"تم حظر الرابط أمنياً لمنع SSRF: {sec_reason}",
                "status": "blocked_by_security",
            }

        # في وضع الاختبار التجريبي، نحاكي إرسال الويب هوك بأمان
        if context.get("test_mode"):
            logger.info("محاكاة آمنة لإرسال Webhook في وضع الاختبار التجريبي: '%s'", target_url)
            return {
                "action": "webhook_outbound",
                "url": target_url,
                "status": "simulated",
                "mode": "dry_run",
            }

        from nexuscrm.core.market_parity_services import build_signed_webhook_headers

        safe_data = {k: v for k, v in context.items() if not str(k).startswith("_")}
        body_payload = {
            "event": context.get("trigger_type", "workflow.action"),
            "timestamp": int(time.time()),
            "data": safe_data,
        }
        serialized = json.dumps(
            body_payload, separators=(",", ":"), ensure_ascii=False, default=str
        )
        signed_headers = build_signed_webhook_headers(body_payload, settings.WEBHOOK_SIGNING_SECRET)

        headers = {
            "Content-Type": "application/json",
            "User-Agent": "Mutabi-Webhook/1.0",
            "X-Nexus-Signature-256": signed_headers["X-NexusCRM-Signature-256"],
            "X-NexusCRM-Signature-256": signed_headers["X-NexusCRM-Signature-256"],
            "X-NexusCRM-Timestamp": signed_headers["X-NexusCRM-Timestamp"],
        }

        try:
            client = get_workflow_http_client()
            resp = await client.request(
                method=method,
                url=target_url,
                content=serialized if method in ("POST", "PUT", "PATCH") else None,
                headers=headers,
            )
            parsed_body = None
            try:
                parsed_body = resp.json()
            except Exception:
                parsed_body = resp.text[:1000] if resp.text else None

            return {
                "action": "webhook_outbound",
                "status_code": resp.status_code,
                "url": target_url,
                "status": "delivered" if resp.is_success else "http_error",
                "body": parsed_body,
                "data": parsed_body,
            }
        except Exception as exc:
            logger.error("فشل تسليم Webhook الصادر إلى %s: %s", target_url, exc)
            return {
                "action": "webhook_outbound",
                "url": target_url,
                "error": str(exc),
                "status": "network_failed",
            }

    @staticmethod
    async def execute_send_telegram(
        node_data: dict[str, Any],
        context: dict[str, Any],
        interpolate_fn: Callable[[str, dict[str, Any]], str],
    ) -> dict[str, Any]:
        """Send an instant notification via Telegram Bot API to a channel, admin, or group."""
        raw_chat_id = node_data.get("chat_id") or settings.TELEGRAM_DEFAULT_CHAT_ID or ""
        raw_message = (
            node_data.get("message")
            or node_data.get("text")
            or node_data.get("body")
            or "إشعار آلي من مسارات مُتابِع"
        )
        bot_token = node_data.get("bot_token") or settings.TELEGRAM_BOT_TOKEN

        chat_id = interpolate_fn(str(raw_chat_id), context).strip()
        message = interpolate_fn(str(raw_message), context).strip()

        # في وضع الاختبار التجريبي، نحاكي الإرسال بأمان
        if context.get("test_mode"):
            logger.info("محاكاة آمنة لإرسال تليجرام في وضع الاختبار التجريبي: '%s'", chat_id)
            return {
                "action": "send_telegram",
                "sent": True,
                "mode": "dry_run",
                "chat_id": chat_id or "default",
                "preview": message[:80],
                "status": "simulated",
            }

        if not settings.TELEGRAM_ENABLED and not node_data.get("bot_token"):
            logger.info(
                "Telegram disabled or unconfigured; dry-run message to %s: %s",
                chat_id,
                message[:60],
            )
            return {
                "action": "send_telegram",
                "sent": True,
                "mode": "dry_run",
                "chat_id": chat_id or "default",
                "preview": message[:80],
                "status": "dispatched",
            }

        if not bot_token or not chat_id:
            return {
                "action": "send_telegram",
                "sent": False,
                "error": "رمز بوت تليجرام (bot_token) أو معرف المحادثة (chat_id) غير متوفر",
                "status": "missing_config",
            }

        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        payload = {
            "chat_id": chat_id,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }

        try:
            client = get_workflow_http_client()
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            return {
                "action": "send_telegram",
                "sent": True,
                "mode": "live_api",
                "chat_id": chat_id,
                "status": "delivered",
            }
        except Exception as exc:
            safe_err = str(exc).replace(bot_token, "***") if bot_token else str(exc)
            logger.error("فشل إرسال إشعار تليجرام: %s", safe_err)
            return {
                "action": "send_telegram",
                "sent": False,
                "error": safe_err,
                "status": "gateway_error",
            }
