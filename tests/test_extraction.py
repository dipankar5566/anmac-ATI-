"""Unit tests for extraction primitives against fixture pages, including obfuscated
emails and decision-maker title matching.
"""

from __future__ import annotations

from pathlib import Path

from ati.core.extraction import (
    DecisionMakerMatcher,
    EmailExtractor,
    HtmlSignalExtractor,
    PhoneExtractor,
    WhatsAppExtractor,
    role_inbox_label,
    role_inbox_priority,
)

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def load_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def test_email_extractor_finds_plain_emails():
    text = load_fixture("company_page_basic.html")
    emails = EmailExtractor.extract(text)
    assert "info@nordicorganicfoods.se" in emails


def test_email_extractor_deobfuscates_at_and_dot_patterns():
    text = load_fixture("company_page_obfuscated.html")
    emails = EmailExtractor.extract(text)
    assert "contact@balticimports.com" in emails
    assert "info@balticimports.com" in emails


def test_email_extractor_ignores_image_filenames():
    text = load_fixture("company_page_obfuscated.html")
    emails = EmailExtractor.extract(text)
    assert not any(e.lower().endswith((".png", ".jpg")) for e in emails)


def test_email_extractor_ignores_url_fragments_that_look_like_emails():
    # Regression test: directory/listing pages produce link text like ".../1121-basm@i-rice.html"
    # where the loose email regex's domain part matches a URL slug ending in a web file
    # extension - these aren't real emails and must be filtered, not just image filenames.
    text = (
        "See 1121-basm@i-rice.html and chocol@e-confectionery.html for details. "
        "Also malformed: Par@h. Real contact: sales@example.com"
    )
    emails = EmailExtractor.extract(text)
    assert emails == ["sales@example.com"]


def test_email_extractor_rejects_text_splice_artifacts_from_real_scraped_pages():
    # Regression test from a real live search: word-wrap/hyphenation splices in scraped
    # text can leave a stray "@" adjacent to unrelated fragments, producing strings that
    # pass basic syntax validation but aren't real emails - caught by requiring the local
    # part not start with "www."/punctuation and the domain suffix be a real, recognized TLD.
    text = (
        "-gro@s-2.5kg organic-rolled-o@s-2.5kg www.k@tus.de -forschung@uni-hohenheim.de "
        "www.sinewavecre@ives.com st@ic.wixst "
        "Real contact: info@nutsinbulk.eu"
    )
    emails = EmailExtractor.extract(text)
    assert emails == ["info@nutsinbulk.eu"]


def test_phone_extractor_finds_number():
    text = load_fixture("company_page_basic.html")
    phones = PhoneExtractor.extract(text)
    assert len(phones) >= 1


def test_phone_extractor_normalizes_local_number_with_region_hint():
    # A German number written in local format only parses with the country region hint;
    # the result is E.164 so it's ready to dial/message.
    phones = PhoneExtractor.extract("Tel: 040 123456 78", region="DE")
    assert phones == ["+494012345678"]


def test_phone_extractor_rejects_non_phone_digit_runs():
    # Order numbers / dates aren't valid phone numbers - the grammar-aware matcher drops them
    # where the old bare-digits regex would have returned false positives.
    assert PhoneExtractor.extract("Order #12345678 placed on 2024-01-02", region="DE") == []


def test_whatsapp_extractor_reads_click_to_chat_link():
    assert WhatsAppExtractor.extract("Message us on https://wa.me/4915112345678") == ["+4915112345678"]


def test_whatsapp_extractor_reads_labeled_number():
    assert WhatsAppExtractor.extract("WhatsApp: +49 151 12345678", region="DE") == ["+4915112345678"]


def test_role_inbox_priority_ranks_purchasing_above_generic_info():
    # A food exporter should treat purchasing@/import@ as warmer than a generic info@.
    assert role_inbox_priority("purchasing@buyer.de") < role_inbox_priority("info@buyer.de")
    assert role_inbox_priority("import@buyer.de") < role_inbox_priority("sales@buyer.de")


def test_role_inbox_priority_is_none_for_personal_address():
    assert role_inbox_priority("anna.berg@buyer.de") is None


def test_role_inbox_label_describes_the_channel():
    assert role_inbox_label("purchasing@buyer.de") == "Purchasing inbox"
    assert role_inbox_label("info@buyer.de") == "General inbox"


def test_decision_maker_matcher_exact_title():
    canonical, rank = DecisionMakerMatcher.match("Procurement Manager")
    assert canonical == "Procurement Manager"
    assert rank == 0


def test_decision_maker_matcher_synonym_title():
    canonical, rank = DecisionMakerMatcher.match("Head of Procurement")
    assert canonical == "Procurement Manager"
    assert rank == 0


def test_decision_maker_matcher_ceo_synonym():
    canonical, rank = DecisionMakerMatcher.match("Chief Executive Officer")
    assert canonical == "CEO"


def test_decision_maker_matcher_no_match_returns_none():
    canonical, rank = DecisionMakerMatcher.match("Marketing Intern")
    assert canonical is None
    assert rank is None


def test_decision_maker_matcher_no_match_for_empty_title():
    assert DecisionMakerMatcher.match(None) == (None, None)
    assert DecisionMakerMatcher.match("") == (None, None)


def test_decision_maker_matcher_finds_named_contacts_in_page_text():
    text = load_fixture("company_page_multi_contact.html")
    contacts = DecisionMakerMatcher.find_named_contacts(text)
    found = {(name, title) for name, title in contacts}
    assert ("Jane Smith", "Procurement Manager") in found
    assert ("John Doe", "CEO") in found


def test_html_signal_extractor_detects_https_copyright_and_employee_count():
    text = load_fixture("company_page_basic.html")
    signals = HtmlSignalExtractor.extract("https://www.nordicorganicfoods.se", text)
    assert signals.https is True
    assert signals.copyright_year == 2023
    assert signals.employee_count_hint == 45


def test_html_signal_extractor_detects_plain_http():
    signals = HtmlSignalExtractor.extract("http://example.com", "no useful signals here")
    assert signals.https is False
    assert signals.copyright_year is None
    assert signals.employee_count_hint is None
