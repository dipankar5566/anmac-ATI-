"""Unit tests for email syntax validation and MX-lookup caching (DNS resolver mocked -
no real network calls, and the MX cache is verified to prevent repeat lookups).
"""

from __future__ import annotations

from unittest.mock import MagicMock

import dns.resolver

from ati.core.db import DatabaseManager
from ati.core.email_verify import EmailVerifier, MxChecker, SyntaxValidator


def test_syntax_validator_accepts_valid_email():
    assert SyntaxValidator.is_valid("someone@example.com") is True


def test_syntax_validator_rejects_missing_at_sign():
    assert SyntaxValidator.is_valid("not-an-email") is False


def test_syntax_validator_rejects_empty_string():
    assert SyntaxValidator.is_valid("") is False


def test_mx_checker_caches_result(db: DatabaseManager):
    resolver = MagicMock()
    resolver.resolve.return_value = [MagicMock()]
    checker = MxChecker(db, resolver=resolver)

    assert checker.has_mx("example.com") is True
    assert checker.has_mx("example.com") is True  # second call must hit the cache
    assert resolver.resolve.call_count == 1


def test_mx_checker_handles_nxdomain(db: DatabaseManager):
    resolver = MagicMock()
    resolver.resolve.side_effect = dns.resolver.NXDOMAIN()
    checker = MxChecker(db, resolver=resolver)
    assert checker.has_mx("doesnotexist.invalid") is False


def test_mx_checker_handles_no_answer(db: DatabaseManager):
    resolver = MagicMock()
    resolver.resolve.side_effect = dns.resolver.NoAnswer()
    checker = MxChecker(db, resolver=resolver)
    assert checker.has_mx("example.com") is False


def test_email_verifier_invalid_syntax_short_circuits_before_dns(db: DatabaseManager):
    resolver = MagicMock()
    verifier = EmailVerifier(MxChecker(db, resolver=resolver))
    status, verified = verifier.verify("not-an-email")
    assert status == "invalid"
    assert verified is False
    resolver.resolve.assert_not_called()


def test_email_verifier_valid_syntax_and_mx(db: DatabaseManager):
    resolver = MagicMock()
    resolver.resolve.return_value = [MagicMock()]
    verifier = EmailVerifier(MxChecker(db, resolver=resolver))
    status, verified = verifier.verify("someone@example.com")
    assert status == "valid"
    assert verified is True


def test_email_verifier_mx_fail_when_domain_has_no_mail_server(db: DatabaseManager):
    resolver = MagicMock()
    resolver.resolve.side_effect = dns.resolver.NoAnswer()
    verifier = EmailVerifier(MxChecker(db, resolver=resolver))
    status, verified = verifier.verify("someone@example.com")
    assert status == "mx_fail"
    assert verified is False
