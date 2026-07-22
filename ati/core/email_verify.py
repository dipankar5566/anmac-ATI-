"""Email verification: syntax check + MX record lookup only.

Per the app's data policy, verification never performs an SMTP handshake (that risks the
user's IP getting flagged as abusive, and adds no real certainty anyway) and the app never
sends any email. MX results are cached per-domain in the mx_cache table so repeat searches
don't re-query DNS for the same domain.
"""

from __future__ import annotations

import logging

import dns.resolver
from email_validator import EmailNotValidError, validate_email

from ati.core.db import DatabaseManager
from ati.core.models import utc_now_iso

logger = logging.getLogger(__name__)


class SyntaxValidator:
    @staticmethod
    def is_valid(email: str) -> bool:
        try:
            validate_email(email, check_deliverability=False)
            return True
        except EmailNotValidError:
            return False


class MxChecker:
    """Domain-level MX lookup, cached in the mx_cache table."""

    def __init__(self, db: DatabaseManager, resolver: dns.resolver.Resolver | None = None) -> None:
        self._db = db
        self._resolver = resolver or dns.resolver.Resolver()
        self._resolver.lifetime = 5.0

    def has_mx(self, domain: str) -> bool:
        cached = self._db.query_one("SELECT has_mx FROM mx_cache WHERE domain = ?", (domain,))
        if cached is not None:
            return bool(cached["has_mx"])
        result = self._lookup(domain)
        self._db.execute(
            "INSERT INTO mx_cache (domain, has_mx, checked_at) VALUES (?,?,?) "
            "ON CONFLICT(domain) DO UPDATE SET has_mx = excluded.has_mx, checked_at = excluded.checked_at",
            (domain, int(result), utc_now_iso()),
        )
        return result

    def _lookup(self, domain: str) -> bool:
        try:
            answers = self._resolver.resolve(domain, "MX")
            return len(answers) > 0
        except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
            return False
        except Exception as exc:  # pragma: no cover - network/DNS edge cases
            logger.warning("MX lookup failed for %s: %s", domain, exc)
            return False


class EmailVerifier:
    """Combines syntax validation and the MX check into a single contacts.email_verification_status."""

    def __init__(self, mx_checker: MxChecker) -> None:
        self._mx_checker = mx_checker

    def verify(self, email: str) -> tuple[str, bool]:
        """Returns (status, verified_bool). status is one of: invalid, mx_fail, valid."""
        if not SyntaxValidator.is_valid(email):
            return "invalid", False
        domain = email.rsplit("@", 1)[-1]
        if self._mx_checker.has_mx(domain):
            return "valid", True
        return "mx_fail", False
