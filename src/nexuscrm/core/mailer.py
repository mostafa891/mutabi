import html
import logging
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import aiosmtplib
from jinja2 import Environment, FileSystemLoader, select_autoescape

from nexuscrm.core.config import settings

logger = logging.getLogger(__name__)

templates_dir = Path(__file__).resolve().parent.parent / "templates"
jinja_mail_env = Environment(
    loader=FileSystemLoader(str(templates_dir)),
    autoescape=select_autoescape(["html", "xml"]),
)


class MailerService:
    """Asynchronous SMTP email delivery service backed by Jinja2 HTML templates."""

    @staticmethod
    def render_email_template(template_name: str, context: dict[str, Any]) -> str:
        """Render an email template under `templates/emails/` with autoescaped HTML."""
        template = jinja_mail_env.get_template(f"emails/{template_name}")
        return template.render(**context)

    @classmethod
    async def send_email(
        cls,
        to_email: str,
        subject: str,
        plain_body: str,
        template_name: str = "base_notification.html",
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Send an email via SMTP, or log a dry-run result when `SMTP_ENABLED` is `False`.
        """
        if not to_email or "@" not in to_email:
            return {"sent": False, "reason": "invalid_recipient_email"}

        render_ctx = {
            "subject": subject,
            "body_text": plain_body,
            "company_name": settings.SMTP_FROM_NAME,
            **(context or {}),
        }

        try:
            html_content = cls.render_email_template(template_name, render_ctx)
        except Exception as exc:
            logger.warning("فشل تصيير قالب البريد %s: %s، استخدام النص العادي", template_name, exc)
            html_content = f"<p>{html.escape(plain_body)}</p>"

        if not settings.SMTP_ENABLED:
            logger.info("SMTP disabled; dry-run email to %s | Subject: %s", to_email, subject)
            return {"sent": True, "mode": "dry_run", "to": to_email, "subject": subject}

        msg = EmailMessage()
        msg["From"] = f"{settings.SMTP_FROM_NAME} <{settings.SMTP_FROM_EMAIL}>"
        msg["To"] = to_email
        msg["Subject"] = subject
        msg.set_content(plain_body)
        msg.add_alternative(html_content, subtype="html")

        try:
            await aiosmtplib.send(
                msg,
                hostname=settings.SMTP_HOST,
                port=settings.SMTP_PORT,
                username=settings.SMTP_USERNAME or None,
                password=settings.SMTP_PASSWORD or None,
                start_tls=settings.SMTP_USE_TLS,
                timeout=12.0,
            )
            logger.info("تم تسليم البريد الإلكتروني بنجاح إلى %s", to_email)
            return {"sent": True, "mode": "smtp_live", "to": to_email}
        except Exception as exc:
            logger.error("فشل تسليم البريد الإلكتروني عبر SMTP إلى %s: %s", to_email, exc)
            return {
                "sent": False,
                "mode": "smtp_live",
                "to": to_email,
                "error": str(exc),
                "reason": "smtp_gateway_error",
            }


mailer_service = MailerService()
