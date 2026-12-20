import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from nexuscrm.core.config import settings

# تهيئة مشفر Argon2id (المعيار الرسمي الموصى به من OWASP)
_password_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against a stored Argon2id hash."""
    try:
        return _password_hasher.verify(hashed_password, plain_password)
    except (VerifyMismatchError, Exception):
        return False


TELEGRAM_CHAT_ID_REGEX = re.compile(r"^-?\d{5,15}$")
SAFE_HTML_TAG_PATTERN = re.compile(
    r"<(?!/?(?:p|ul|ol|li|strong|em|b|i|code|pre|br|blockquote)\b)[^>]*>",
    re.IGNORECASE,
)


ALLOWED_HTML_TAG_STRIP_ATTRS_RE = re.compile(
    r"<(/?)(p|ul|ol|li|strong|em|b|i|code|pre|br|blockquote)(?:[\s/][^>]*)?>",
    re.IGNORECASE,
)


def sanitize_copilot_html(raw_html: str) -> str:
    """Strip unsafe HTML tags (such as `<script>`) and attributes from copilot output to prevent XSS."""
    if not raw_html:
        return ""
    # إزالة وسوم script/style/iframe/object/embed/svg/math ومحتواها بالكامل
    cleaned = re.sub(
        r"<(script|style|iframe|object|embed|svg|math)[^>]*>.*?</\1>",
        "",
        raw_html,
        flags=re.I | re.S,
    )
    # الإبقاء فقط على وسوم النصوص المسموحة وحذف ما عداها
    cleaned = SAFE_HTML_TAG_PATTERN.sub("", cleaned)
    # تجريد كافة السمات التنفيذية أو المزخرفة من الوسوم المسموحة (بما فيها فاصل /)
    return ALLOWED_HTML_TAG_STRIP_ATTRS_RE.sub(r"<\1\2>", cleaned)


def _format_copilot_inline(seg: str) -> str:
    """Format inline markdown (`**bold**`, `*italic*`, `` `code` ``) after HTML escaping while preserving safe tags."""
    import html as _html

    escaped = _html.escape(seg, quote=False)
    for tag in ("strong", "em", "b", "i", "code", "br"):
        escaped = escaped.replace(f"&lt;{tag}&gt;", f"<{tag}>").replace(
            f"&lt;/{tag}&gt;", f"</{tag}>"
        )
    escaped = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*([^\*\n]+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^\*\n]+?)\*(?!\*)", r"<em>\1</em>", escaped)
    return escaped


def _consume_list_block(lines: list[str], start: int, pattern: str, tag: str) -> tuple[str, int]:
    """Group consecutive bulleted or numbered list lines into a single HTML list block."""
    items: list[str] = []
    idx = start
    while idx < len(lines) and re.match(pattern, lines[idx].strip()):
        item_txt = re.sub(pattern, "", lines[idx].strip())
        items.append(f"<li>{_format_copilot_inline(item_txt)}</li>")
        idx += 1
    return f"<{tag}>{''.join(items)}</{tag}>", idx


def _consume_quote_block(lines: list[str], start: int) -> tuple[str, int]:
    """Group consecutive quote lines (`> [!WARNING] ...`) into a `<blockquote>` block."""
    quote_lines: list[str] = []
    idx = start
    while idx < len(lines) and lines[idx].strip().startswith(">"):
        q_line = re.sub(r"^>\s?", "", lines[idx].strip())
        q_line = re.sub(r"^\[!(WARNING|NOTE|IMPORTANT|TIP|CAUTION)\]\s*", "", q_line, flags=re.I)
        if q_line:
            quote_lines.append(_format_copilot_inline(q_line))
        idx += 1
    block = f"<blockquote>{'<br>'.join(quote_lines)}</blockquote>" if quote_lines else ""
    return block, idx


def _consume_paragraph_block(lines: list[str], start: int) -> tuple[str, int]:
    """Group consecutive plain text lines into a `<p>` block up to the next blank line or special block."""
    para_lines: list[str] = []
    idx = start
    while idx < len(lines):
        cur = lines[idx].strip()
        if not cur or cur.startswith(">") or re.match(r"^([-*•]|\d+[.)]|#{1,6})\s+", cur):
            break
        para_lines.append(_format_copilot_inline(cur))
        idx += 1
    block = f"<p>{'<br>'.join(para_lines)}</p>" if para_lines else ""
    return block, idx


def render_copilot_markdown(raw_text: str) -> str:
    """
    Convert AI copilot markdown output into sanitized HTML:
    - Strips dangerous HTML tags and attributes first.
    - Renders bulleted/numbered lists, blockquotes, headings, bold/italic, and inline code.
    - Runs `sanitize_copilot_html` and `sanitize_trusted_urls` on the rendered output for defense in depth.
    """
    if not raw_text:
        return ""

    safe_source = sanitize_copilot_html(raw_text)
    lines = safe_source.replace("\r\n", "\n").split("\n")
    out_blocks: list[str] = []
    idx = 0

    while idx < len(lines):
        stripped = lines[idx].strip()
        if not stripped:
            idx += 1
            continue
        if stripped.startswith(">"):
            block, idx = _consume_quote_block(lines, idx)
        elif re.match(r"^[-*•]\s+", stripped):
            block, idx = _consume_list_block(lines, idx, r"^[-*•]\s+", "ul")
        elif re.match(r"^\d+[.)]\s+", stripped):
            block, idx = _consume_list_block(lines, idx, r"^\d+[.)]\s+", "ol")
        elif re.match(r"^#{1,6}\s+", stripped):
            heading_txt = re.sub(r"^#{1,6}\s+", "", stripped)
            block = f"<p><strong>{_format_copilot_inline(heading_txt)}</strong></p>"
            idx += 1
        else:
            block, idx = _consume_paragraph_block(lines, idx)
        if block:
            out_blocks.append(block)

    rendered = "".join(out_blocks)
    return sanitize_trusted_urls(sanitize_copilot_html(rendered))


TRUSTED_DOMAINS = (
    "mutabi.app",
    "mutabi.io",
    "help.mutabi.app",
    "docs.mutabi.app",
    "nexuscrm.com",
    "localhost",
    "127.0.0.1",
    "help.nexuscrm.com",
    "docs.nexuscrm.com",
)


def sanitize_trusted_urls(text: str, trusted_domains: tuple[str, ...] = TRUSTED_DOMAINS) -> str:
    """
    Validate external URLs in AI output against an allowlist of trusted domains,
    replacing untrusted links with a non-clickable placeholder.
    """
    if not text:
        return ""

    import urllib.parse

    url_pattern = re.compile(r'https?://[^\s\'"<>]+', re.IGNORECASE)

    def replace_url(match: re.Match) -> str:
        full_url = match.group(0)
        try:
            parsed = urllib.parse.urlparse(full_url)
        except Exception:
            return "[رابط خارجي غير مدرج في القائمة البيضاء: invalid]"

        hostname = (parsed.hostname or "").lower()
        if not hostname or parsed.username or parsed.password:
            return f"[رابط خارجي غير مدرج في القائمة البيضاء: {hostname or 'unknown'}]"

        if any(hostname == d or hostname.endswith("." + d) for d in trusted_domains):
            return full_url
        return f"[رابط خارجي غير مدرج في القائمة البيضاء: {hostname}]"

    return url_pattern.sub(replace_url, text)


def create_access_token(
    subject: str | int,
    expires_delta: timedelta | None = None,
    token_version: int | None = None,
    additional_claims: dict[str, Any] | None = None,
) -> str:
    """Create a signed JWT access token containing subject, expiration, and optional token version."""
    now = datetime.now(UTC)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)

    payload: dict[str, Any] = {
        "sub": str(subject),
        "exp": expire,
        "iat": now,
        "type": "access",
    }
    if token_version is not None:
        payload["ver"] = token_version
    if additional_claims:
        payload.update(additional_claims)
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def create_refresh_token(
    subject: str | int, expires_delta: timedelta | None = None
) -> tuple[str, str]:
    """
    Create a long-lived JWT refresh token with a unique `jti` claim to prevent replay.
    Returns `(token, jti)`.
    """
    import uuid

    now = datetime.now(UTC)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

    jti = str(uuid.uuid4())
    payload: dict[str, Any] = {
        "sub": str(subject),
        "exp": expire,
        "iat": now,
        "jti": jti,
        "type": "refresh",
    }
    token = jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return token, jti


def decode_access_token(token: str) -> dict[str, Any] | None:
    """Decode and validate a JWT access token's signature, expiration, and token type."""
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
        )
        token_type = payload.get("type")
        if token_type and token_type != "access":
            return None
        return payload
    except jwt.PyJWTError:
        return None


def decode_refresh_token(token: str) -> dict[str, Any] | None:
    """Decode and validate a JWT refresh token's signature, type (`'refresh'`), and `jti` claim."""
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
        )
        if payload.get("type") != "refresh" or not payload.get("jti"):
            return None
        return payload
    except jwt.PyJWTError:
        return None


def create_2fa_pre_auth_token(subject: str | int, expires_minutes: int = 3) -> str:
    """Create a short-lived pre-authentication token (default 3 minutes) pending 2FA verification."""
    now = datetime.now(UTC)
    expire = now + timedelta(minutes=expires_minutes)
    payload: dict[str, Any] = {
        "sub": str(subject),
        "exp": expire,
        "iat": now,
        "type": "2fa_pre_auth",
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_2fa_pre_auth_token(token: str) -> dict[str, Any] | None:
    """Decode and validate a 2FA pre-authentication token (`type == '2fa_pre_auth'`)."""
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
        )
        if payload.get("type") != "2fa_pre_auth":
            return None
        return payload
    except jwt.PyJWTError:
        return None


def sanitize_csv_cell(val: Any) -> str:
    """
    Sanitize CSV cell values to prevent spreadsheet formula injection (CWE-1236).
    Prefixes values starting with `=`, `+`, `-`, `@`, `\\t`, or `\\r` with a single quote (`'`)
    so spreadsheet applications treat them as literal text.
    """
    if val is None:
        return ""
    s = str(val).strip()
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{s}"
    return s


def is_safe_webhook_url(url: str) -> tuple[bool, str]:
    """
    Validate an outbound webhook URL against SSRF risks (CWE-918):
    - Restricts scheme to `http` or `https`.
    - Blocks localhost, internal container/service hostnames, and metadata endpoints.
    - Resolves DNS and rejects private, loopback, link-local, reserved, multicast, and unspecified IPs.
    """
    import ipaddress
    import socket
    import urllib.parse

    if not url or not isinstance(url, str):
        return False, "رابط الـ Webhook فارغ أو غير صالح."

    try:
        parsed = urllib.parse.urlparse(url.strip())
    except Exception as exc:
        return False, f"فشل تحليل رابط الـ Webhook: {exc}"

    if parsed.scheme not in ("http", "https"):
        return False, f"بروتوكول غير مسموح: '{parsed.scheme}'. يُسمح بـ HTTP أو HTTPS فقط."

    hostname = parsed.hostname
    if not hostname:
        return False, "اسم النطاق (Host) مفقود في الرابط."

    # حظر الكلمات المفتاحية المحلية وأسماء خدمات الحاويات الداخلية الصريحة
    lower_host = hostname.lower()
    if lower_host in (
        "localhost",
        "local",
        "127.0.0.1",
        "0.0.0.0",
        "::1",
        "metadata.google.internal",
        "redis",
        "db",
        "postgres",
        "postgresql",
        "caddy",
        "app",
        "web",
        "backend",
        "minio",
        "nexus_db",
        "nexus_redis",
        "mailpit",
        "nexus_api",
        "nexus_worker",
        "nexus_embeddings",
        "embeddings_service",
    ):
        return (
            False,
            f"استهداف النطاقات المحلية أو الخدمات الداخلية ({hostname}) محظور أمنياً لمنع ثغرات SSRF.",
        )

    try:
        addr_infos = socket.getaddrinfo(
            hostname, parsed.port or (443 if parsed.scheme == "https" else 80)
        )
    except socket.gaierror:
        return False, f"تعذر حل اسم النطاق ({hostname}) عبر خوادم DNS."
    except Exception as exc:
        return False, f"خطأ أثناء التحقق من النطاق ({hostname}): {exc}"

    def _is_blocked_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
        return bool(
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_reserved
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_unspecified
        )

    for addr in addr_infos:
        ip_str = addr[4][0]
        try:
            ip = ipaddress.ip_address(ip_str)
            mapped = getattr(ip, "ipv4_mapped", None)
            if _is_blocked_ip(ip) or (mapped is not None and _is_blocked_ip(mapped)):
                return False, f"النطاق يشير إلى عنوان شبكة محلية أو محجوزة ({ip_str}) محظور أمنياً."
        except ValueError:
            return False, f"عنوان IP غير صالح تم حله من النطاق: {ip_str}"

    return True, ""


async def is_safe_webhook_url_async(url: str) -> tuple[bool, str]:
    """Async wrapper for `is_safe_webhook_url` running DNS resolution in a worker thread."""
    return await asyncio.to_thread(is_safe_webhook_url, url)
