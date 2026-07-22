"""Text extraction primitives run against scraped/extracted page content: emails
(including common obfuscation patterns), phone numbers, decision-maker name/title
matching against the ranked title list, and assorted page signals used by scoring.

These operate on plain text. Tavily's Extract endpoint already returns cleaned content,
but strip_html() is applied defensively in case a fallback path hands over raw HTML.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone

import phonenumbers
import tldextract
from email_validator import EmailNotValidError, validate_email

from ati.config.constants import ROLE_INBOX_PRIORITY, TITLE_RANK, TITLE_SYNONYMS

_EMAIL_RE = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")
_OBFUSCATED_AT_RE = re.compile(r"\s*[\[\(]?\s*(?:at|AT)\s*[\]\)]?\s*")
_OBFUSCATED_DOT_RE = re.compile(r"\s*[\[\(]?\s*(?:dot|DOT)\s*[\]\)]?\s*")
_HTML_TAG_RE = re.compile(r"<[^>]+>")

# WhatsApp click-to-chat links carry the number directly and unambiguously - the highest-
# confidence WhatsApp signal on a page. Covers wa.me/<num>, api.whatsapp.com/send?phone=,
# and the whatsapp:// deep link.
_WA_LINK_RE = re.compile(
    r"(?:wa\.me/|api\.whatsapp\.com/send\?phone=|whatsapp://send\?phone=)(\+?\d[\d\s\-]{6,}\d)",
    re.IGNORECASE,
)
# A number written next to the word "WhatsApp" (e.g. "WhatsApp: +49 151 ...") - lower
# confidence than a click-to-chat link but still a deliberate WhatsApp contact.
_WA_LABEL_RE = re.compile(
    r"whatsapp[^0-9+]{0,15}(\+?\d[\d\s\-()./]{6,}\d)", re.IGNORECASE
)
_COPYRIGHT_YEAR_RE = re.compile(r"(?:©|copyright)\s*\d{0,4}\s*-?\s*(\d{4})", re.IGNORECASE)
_EMPLOYEE_COUNT_RE = re.compile(r"(\d{1,5})\+?\s+employees", re.IGNORECASE)

# The email regex's domain part (`[a-zA-Z0-9-.]+`) happily matches URL/filename fragments
# like "i-rice.html" or "e-confectionery.html" that show up glued to an "@" in scraped
# link text - these aren't email TLDs, so anything ending in a common web/document file
# extension is rejected outright, on top of the syntax validation below.
_NON_EMAIL_FILE_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp",
    ".html", ".htm", ".php", ".asp", ".aspx", ".jsp",
    ".css", ".js", ".json", ".xml", ".pdf", ".doc", ".docx",
)

_TITLE_WORDS = (
    r"(?:Procurement|Purchasing|Buying|Sourcing|Supply Chain|Import|Export|Category)"
    r"[A-Za-z /]*(?:Manager|Director|Officer|Buyer|Head|Lead)|CEO|Founder|Owner|"
    r"Managing Director|President"
)
_NAME_TITLE_RE = re.compile(
    # [ \t]+ (not \s+) between name words deliberately excludes newlines: strip_html()
    # replaces tags with a single space but leaves the source's real line breaks intact,
    # and a name shouldn't be allowed to span across what was a block-element boundary
    # (e.g. a heading followed by an unrelated paragraph).
    #
    # No "." in the word character class (unlike the title part below): allowing it let
    # a preceding sentence/abbreviation like "...Foods AB." get silently absorbed into the
    # name ("Foods AB. Anna Berg" instead of just "Anna Berg") since "AB." reads as just
    # another capitalized word. Real name lists on company pages essentially never use
    # middle-initial periods, so periods are simply not part of a name word here.
    r"\b([A-Z][a-zA-Z'\-]+(?:[ \t]+[A-Z][a-zA-Z'\-]+){1,3})[ \t]*[,\-–—:][ \t]*"
    r"((?:Senior |Chief |Global |Head of |Vice President of |VP of |Director of )?" + _TITLE_WORDS + r")\b"
)


def strip_html(text: str) -> str:
    """Defensive HTML-tag removal for content that wasn't already cleaned upstream."""
    return _HTML_TAG_RE.sub(" ", text)


def deobfuscate_text(text: str) -> str:
    """Normalize 'name [at] example [dot] com' style obfuscation before regex extraction."""
    normalized = _OBFUSCATED_AT_RE.sub("@", text)
    normalized = _OBFUSCATED_DOT_RE.sub(".", normalized)
    return normalized


class EmailExtractor:
    @staticmethod
    def extract(text: str) -> list[str]:
        cleaned = deobfuscate_text(strip_html(text))
        found = {m.group(0).strip(".,;:") for m in _EMAIL_RE.finditer(cleaned)}
        found = {e for e in found if not e.lower().endswith(_NON_EMAIL_FILE_EXTENSIONS)}
        return sorted(e for e in found if EmailExtractor._looks_valid(e))

    @staticmethod
    def _looks_valid(email: str) -> bool:
        try:
            validate_email(email, check_deliverability=False)
        except EmailNotValidError:
            return False

        local_part, _, domain = email.rpartition("@")

        # Real email local-parts never start with "www." (a URL prefix, not an email
        # convention) or with punctuation like a stray hyphen - both patterns show up
        # when scraped text gets spliced across a line-wrap/hyphenation boundary right
        # next to an unrelated "@" elsewhere on the page.
        if local_part.lower().startswith("www.") or not local_part[0].isalnum():
            return False

        # Reject if the domain's suffix isn't a real, recognized public suffix (uses the
        # same up-to-date suffix list ati.core.dedup already relies on for domain
        # canonicalization) - catches fragments like "s-2.5kg" or "ic.wixst" that are
        # syntactically email-shaped but aren't backed by a real TLD.
        if not tldextract.extract(domain).suffix:
            return False

        return True


def _normalize_e164(raw: str, region: str | None) -> str | None:
    """Parse one raw number string to E.164 (+CC...), using `region` as the country hint
    for locally-formatted numbers. Returns None if it isn't a valid dialable number."""
    try:
        parsed = phonenumbers.parse(raw, region)
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_valid_number(parsed):
        return None
    return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)


class PhoneExtractor:
    """Extracts dialable phone numbers, normalized to E.164 so they're ready to call or
    message. `region` (an ISO-3166 alpha-2 code derived from the search's target country)
    lets locally-formatted numbers on that country's pages parse correctly; without it,
    only numbers already in international (+CC) format are recognized."""

    @staticmethod
    def extract(text: str, region: str | None = None) -> list[str]:
        cleaned = strip_html(text)
        found: set[str] = set()
        # PhoneNumberMatcher understands real number grammar per region, which avoids the
        # false positives a bare \d{7,} regex produced (order numbers, dates, IDs...).
        try:
            for match in phonenumbers.PhoneNumberMatcher(cleaned, region or "ZZ"):
                if phonenumbers.is_valid_number(match.number):
                    found.add(
                        phonenumbers.format_number(
                            match.number, phonenumbers.PhoneNumberFormat.E164
                        )
                    )
        except Exception:  # pragma: no cover - matcher is defensive, never fatal
            pass
        return sorted(found)


class WhatsAppExtractor:
    """Detects WhatsApp numbers a company has published - click-to-chat links (wa.me/...,
    api.whatsapp.com/send) and numbers written next to the word 'WhatsApp'. Returns E.164
    numbers, since WhatsApp itself is addressed by international number."""

    @staticmethod
    def extract(text: str, region: str | None = None) -> list[str]:
        found: set[str] = set()
        for regex in (_WA_LINK_RE, _WA_LABEL_RE):
            for match in regex.finditer(text):
                raw = match.group(1).strip()
                # wa.me numbers are always international but often lack the leading '+';
                # add it so parse() treats them as E.164 rather than a local number.
                candidate = raw if raw.startswith("+") else f"+{re.sub(r'[^0-9]', '', raw)}"
                normalized = _normalize_e164(candidate, None) or _normalize_e164(raw, region)
                if normalized:
                    found.add(normalized)
        return sorted(found)


def role_inbox_priority(email: str) -> int | None:
    """If `email` is a role/functional inbox (info@, sales@, purchasing@, ...), return its
    priority index from ROLE_INBOX_PRIORITY (lower = more relevant to a food exporter),
    else None. Used to rank and label anonymous inboxes when no named contact is found."""
    local = email.split("@", 1)[0].split("+", 1)[0].strip().lower()
    for index, keyword in enumerate(ROLE_INBOX_PRIORITY):
        if local == keyword or local.startswith(keyword) or keyword in local.split("."):
            return index
    return None


def role_inbox_label(email: str) -> str:
    """A short human label for a role inbox, shown as the contact's 'title' in the UI so a
    generic mailbox reads as an intentional, usable channel rather than a nameless row."""
    local = email.split("@", 1)[0].split("+", 1)[0].strip().lower()
    mapping = {
        "procurement": "Procurement inbox", "purchasing": "Purchasing inbox",
        "buying": "Purchasing inbox", "import": "Import inbox", "imports": "Import inbox",
        "sourcing": "Sourcing inbox", "export": "Export inbox", "exports": "Export inbox",
        "trade": "Trade inbox", "sales": "Sales inbox", "b2b": "B2B inbox",
        "wholesale": "Wholesale inbox", "orders": "Orders inbox",
    }
    for keyword, label in mapping.items():
        if local == keyword or local.startswith(keyword):
            return label
    return "General inbox"


class AddressHeuristic:
    """Best-effort country mention detection - only a fallback signal. The search
    request's own country/state/city fields remain the authoritative geo data."""

    @staticmethod
    def guess_country_mention(text: str, known_countries: list[str]) -> str | None:
        lowered = text.lower()
        for country in known_countries:
            if country.lower() in lowered:
                return country
        return None


class DecisionMakerMatcher:
    """Matches free-text job titles against the ranked TITLE_RANK list (+ known synonyms),
    and finds "Name, Title" style patterns in page text."""

    _canonical_lower = [t.lower() for t in TITLE_RANK]

    @classmethod
    def match(cls, title: str | None) -> tuple[str | None, int | None]:
        """Return (canonical_title, rank_index), or (None, None) if nothing matches.

        Checked in order: exact synonym match, exact TITLE_RANK match, then substring
        matches. Exact matches must be checked before substring ones, or a shorter exact
        title like "Sourcing Manager" gets swallowed by an earlier, longer TITLE_RANK
        entry it happens to be a substring of (e.g. "Strategic Sourcing Manager") purely
        because that entry comes first in rank order - which would silently misrank it.
        """
        if not title:
            return None, None
        lowered = title.strip().lower()

        if lowered in TITLE_SYNONYMS:
            canonical = TITLE_SYNONYMS[lowered]
            return canonical, TITLE_RANK.index(canonical)

        if lowered in cls._canonical_lower:
            idx = cls._canonical_lower.index(lowered)
            return TITLE_RANK[idx], idx

        for idx, canonical_lower in enumerate(cls._canonical_lower):
            if canonical_lower in lowered or lowered in canonical_lower:
                return TITLE_RANK[idx], idx

        for phrase, canonical in TITLE_SYNONYMS.items():
            if phrase in lowered:
                return canonical, TITLE_RANK.index(canonical)

        return None, None

    @staticmethod
    def find_named_contacts(text: str) -> list[tuple[str, str]]:
        """Best-effort scan for "Jane Doe, Procurement Manager" style mentions in page text.
        Returns deduplicated (name, raw_title) pairs; not exhaustive by design - only
        publicly self-described roles are ever picked up, never guessed."""
        cleaned = strip_html(text)
        seen: set[tuple[str, str]] = set()
        results: list[tuple[str, str]] = []
        for match in _NAME_TITLE_RE.finditer(cleaned):
            name, title = match.group(1).strip(), match.group(2).strip()
            key = (name.lower(), title.lower())
            if key in seen:
                continue
            seen.add(key)
            results.append((name, title))
        return results


@dataclass
class PageSignals:
    """Structural/quality signals pulled from one page, feeding ati.core.scoring.ScoringContext."""

    https: bool
    copyright_year: int | None
    employee_count_hint: int | None


class HtmlSignalExtractor:
    @staticmethod
    def extract(url: str, text: str) -> PageSignals:
        https = url.lower().startswith("https://")
        year_match = _COPYRIGHT_YEAR_RE.search(text)
        current_year = datetime.now(timezone.utc).year
        copyright_year = None
        if year_match:
            candidate = int(year_match.group(1))
            if 1990 <= candidate <= current_year:
                copyright_year = candidate
        emp_match = _EMPLOYEE_COUNT_RE.search(text)
        employee_count_hint = int(emp_match.group(1)) if emp_match else None
        return PageSignals(
            https=https, copyright_year=copyright_year, employee_count_hint=employee_count_hint
        )
