import hashlib
import hmac
import io
import logging
import secrets
from typing import Any

import pyotp
import segno

logger = logging.getLogger(__name__)


class TwoFactorService:
    """Two-factor authentication (2FA / TOTP) and backup recovery codes service."""

    @staticmethod
    def generate_setup_data(user_email: str) -> dict[str, str]:
        """
        Generate a cryptographically random Base32 secret and clean SVG QR code
        compatible with Google Authenticator, Authy, and 1Password.
        """
        secret = pyotp.random_base32()
        totp = pyotp.TOTP(secret)
        provisioning_uri = totp.provisioning_uri(
            name=user_email.strip().lower(),
            issuer_name="Mutabi",
        )

        qr = segno.make(provisioning_uri, micro=False)
        buffer = io.BytesIO()
        qr.save(buffer, kind="svg", scale=4, dark="#09090b", light="#ffffff", xmldecl=False)
        svg_str = buffer.getvalue().decode("utf-8")

        return {
            "secret": secret,
            "qr_svg": svg_str,
            "uri": provisioning_uri,
        }

    @staticmethod
    def verify_code(secret: str | None, user_code: str | None) -> bool:
        """
        Verify a 6-digit TOTP code.
        Uses valid_window=1 (+/-30s) to tolerate minor clock drift on the user's device.
        """
        if not secret or not user_code:
            return False
        code = str(user_code).strip()
        if not code.isdigit() or len(code) != 6:
            return False

        totp = pyotp.TOTP(secret)
        return bool(totp.verify(code, valid_window=1))

    @classmethod
    async def verify_code_and_consume(
        cls,
        secret: str | None,
        user_code: str | None,
        user_id: int | str,
    ) -> bool:
        """
        Verify a TOTP code with RFC 6238 replay attack protection.
        Validates the code mathematically, then atomically records it in Redis
        to prevent reuse within the 120-second validity window.
        """
        if not cls.verify_code(secret, user_code):
            return False

        code = str(user_code).strip()
        try:
            from nexuscrm.core.token_store import get_redis_client

            client = get_redis_client()
            key = f"totp_used:{user_id}:{code}"
            was_set = await client.set(key, "1", nx=True, ex=120)
            if not was_set:
                # الكود تم استهلاكه بالفعل ضمن نافذة الصلاحية!
                return False
        except Exception as err:
            logger.error(
                "تعذر التحقق من عدم تكرار كود TOTP في Redis (Fail-Closed): %s", type(err).__name__
            )
            return False

        return True

    @staticmethod
    def generate_backup_codes(count: int = 8) -> list[str]:
        """Generate unique one-time backup codes for account recovery."""
        return [f"{secrets.token_hex(4).upper()}" for _ in range(count)]

    @staticmethod
    def hash_backup_code(code: str) -> str:
        """Hash a backup code with SHA-256 for secure storage."""
        digest = hashlib.sha256(code.strip().upper().encode("utf-8")).hexdigest()
        return f"sha256:{digest}"

    @staticmethod
    def verify_and_consume_backup_code(
        backup_codes: list[Any] | None,
        code: str,
    ) -> tuple[bool, list[str]]:
        """
        Verify and consume a single-use backup code using constant-time comparison.
        Returns (True, remaining_codes) when matched.
        """
        if not backup_codes or not code:
            return False, list(backup_codes or [])

        cleaned_code = code.strip().upper()
        hashed_candidate = TwoFactorService.hash_backup_code(cleaned_code)
        orig_codes = [str(c) for c in backup_codes]
        matched_idx: int | None = None

        for idx, entry in enumerate(orig_codes):
            norm_entry = entry.strip()
            if norm_entry.startswith("sha256:"):
                is_match = hmac.compare_digest(norm_entry, hashed_candidate)
            else:
                is_match = hmac.compare_digest(norm_entry.upper(), cleaned_code)
            if is_match and matched_idx is None:
                matched_idx = idx

        if matched_idx is not None:
            remaining = [c for i, c in enumerate(orig_codes) if i != matched_idx]
            return True, remaining

        return False, orig_codes


two_factor_service = TwoFactorService()
