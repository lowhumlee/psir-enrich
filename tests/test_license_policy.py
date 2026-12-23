"""Tests for journal licence policy, precedence and reconciliation."""

from __future__ import annotations

from pathlib import Path

import pytest
import requests
from lxml import etree

from psir_enrich.core import ArticleState, survey_article
from psir_enrich.enrich import enrich_one_license
from psir_enrich.license_cache import LicenseCache
from psir_enrich.license_policy import (
    ALWAYS_OA_JOURNALS,
    JournalPolicyResolver,
    OpenPolicyFinderClient,
    local_allowlist_entry,
    parse_open_policy_finder_page,
    reconcile_licenses,
)

ROOT = Path(__file__).resolve().parents[1]
NS_URI = "http://ii.pw.edu.pl/lib"


def _page(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def _article_client(result: dict):
    class Stub:
        def __init__(self):
            self.calls = []

        def lookup_by_doi(self, doi):
            self.calls.append(doi)
            return result

    return Stub()


def _policy_resolver(session=None, **kwargs):
    return JournalPolicyResolver(
        allow_network=kwargs.pop("allow_network", True),
        min_interval=0,
        session=session,
        **kwargs,
    )


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text="", bad_json=False):
        self.status_code = status_code
        self.payload = payload
        self.text = text
        self.bad_json = bad_json

    def json(self):
        if self.bad_json:
            raise ValueError("invalid json")
        return self.payload


class FakeSession:
    def __init__(self, responses=()):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


# ---------------------------------------------------------------------------
# Open Policy Finder parsing
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("name", "published", "accepted", "license_value", "slug"),
    [
        ("jisc_page.html", ["CC BY 4.0"], ["CC BY 4.0"], "CC BY", "cc-by"),
        (
            "jisc_page_23803.html",
            ["CC BY", "CC BY-NC-ND"],
            ["CC BY-NC-ND"],
            "CC BY",
            "cc-by",
        ),
        (
            "jisc_page_43477.html",
            ["CC BY-NC-ND 4.0"],
            [],
            "CC BY-NC-ND",
            "cc-by-nc-nd",
        ),
    ],
)
def test_public_page_parser_keeps_stage_licences(name, published, accepted,
                                                license_value, slug):
    policy = parse_open_policy_finder_page(_page(name))

    assert policy["published_licenses"] == published
    assert policy["accepted_licenses"] == accepted
    assert policy["submitted_licenses"] == []
    assert policy["licenses"] == published
    assert policy["license_options"] == published
    # Multiple policy options must resolve to the first published licence.
    assert policy["license"] == license_value
    assert policy["license_slug"] == slug
    assert policy["license_stage"] == "published"


# ---------------------------------------------------------------------------
# Local allowlist and precedence
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("issns", "title"),
    [
        (("1314-8338", "2367-5519"), "Varna Medical Forum"),
        (("0582-3250", "1314-6408"), "Scripta Scientifica Medica"),
    ],
)
def test_mu_varna_allowlist_matches_both_identifiers(issns, title):
    for identifier in issns:
        entry = local_allowlist_entry(identifier)
        assert entry is not None
        assert entry["title"] == title
        assert entry["license"] == "CC BY"
        assert entry["license_slug"] == "cc-by"
        assert entry["source"] == "local_allowlist"
        assert entry["confidence"] == "high"
        assert entry["matched_issn"] == identifier


def test_unverified_varna_medical_journal_is_absent():
    # The verified MU-Varna title is "its Varna Medical Forum"; no VMJ row.
    assert "Varna Medical Journal" not in {
        entry["title"] for entry in ALWAYS_OA_JOURNALS.values()
    }
    assert local_allowlist_entry("1314-8338")["title"] == "Varna Medical Forum"


def test_allowlist_wins_offline_without_network():
    session = FakeSession([])
    resolver = _policy_resolver(session=session, allow_network=False)
    policy = resolver.resolve(eissn="2367-5519")

    assert policy["source"] == "local_allowlist"
    assert policy["license"] == "CC BY"
    assert policy["license_slug"] == "cc-by"
    assert resolver.client.api_calls == 0
    assert resolver.client.page_calls == 0
    assert session.calls == []


def test_allowlist_wins_before_sherpa_page():
    session = FakeSession([FakeResponse(200, text=_page("jisc_page.html"))])
    resolver = _policy_resolver(session=session)
    policy = resolver.resolve(sherpa_id="24786", issn="1314-8338")

    assert policy["source"] == "local_allowlist"
    assert policy["sherpa_id"] is None
    assert session.calls == []


# ---------------------------------------------------------------------------
# Precedence and reconciliation
# ---------------------------------------------------------------------------

def test_biomedicines_missing_article_data_uses_journal_policy():
    session = FakeSession([FakeResponse(200, text=_page("jisc_page.html"))])
    resolver = _policy_resolver(session=session)
    state = ArticleState(
        doi="10.3390/biomedicines11010001",
        journal_title="Biomedicines",
        journal_eissn="2227-9059",
        journal_sherpa_id="24786",
        journal_sherpa_id_raw="24786",
    )
    client = _article_client({"_error": "no license in Crossref or Unpaywall", "_calls": 2})

    enrich_one_license(state, client, resolver)

    assert state.article_license["lookup_status"] == "error"
    assert state.journal_license_policy["source"] == "open_policy_finder"
    assert state.journal_license_policy["license"] == "CC BY"
    assert state.license_effective == "CC BY"
    assert state.license_status == "resolved"
    assert state.license_policy_conflict is False
    assert state.new_license == "CC_BY"
    assert state.license_source == "open_policy_finder"
    assert any("no license" in note for note in state.notes)


def test_biomedicines_conflicting_article_wins_and_keeps_both_facts():
    session = FakeSession([FakeResponse(200, text=_page("jisc_page.html"))])
    resolver = _policy_resolver(session=session)
    state = ArticleState(
        doi="10.3390/biomedicines11010002",
        journal_eissn="2227-9059",
        journal_sherpa_id="24786",
    )
    client = _article_client({
        "license_slug": "cc-by-nc",
        "license_url": "https://creativecommons.org/licenses/by-nc/4.0/",
        "source": "crossref",
        "_calls": 2,
    })

    enrich_one_license(state, client, resolver)

    assert state.article_license["license"] == "CC BY-NC"
    assert state.article_license["source"] == "crossref"
    assert state.journal_license_policy["license"] == "CC BY"
    assert state.license_reconciliation["effective_license"] == "CC BY-NC"
    assert state.license_reconciliation["effective_license_selected"] == "article"
    assert state.license_policy_conflict is True
    assert state.license_status == "needs_review"
    assert state.license_conflict_details["article_license"] == "CC BY-NC"
    assert state.license_conflict_details["journal_policy_license"] == "CC BY"
    assert state.new_license == "CC_BY_NC"
    assert state.license_source == "crossref"


def test_crossref_unpaywall_disagreement_falls_back_but_audits_error():
    session = FakeSession([FakeResponse(200, text=_page("jisc_page.html"))])
    resolver = _policy_resolver(session=session)
    state = ArticleState(
        doi="10.3390/biomedicines11010003",
        journal_eissn="2227-9059",
        journal_sherpa_id="24786",
    )
    error = "license conflict: Crossref=cc-by vs Unpaywall=cc-by-nc"
    client = _article_client({"_error": error, "_calls": 2})

    enrich_one_license(state, client, resolver)

    assert state.article_license["lookup_status"] == "error"
    assert state.article_license["lookup_error"] == error
    assert any("Crossref=cc-by" in note and "Unpaywall=cc-by-nc" in note
               for note in state.notes)
    # No unambiguous article licence, so the independent journal policy applies.
    assert state.journal_license_policy["license"] == "CC BY"
    assert state.license_effective == "CC BY"
    assert state.license_status == "resolved"
    assert state.new_license == "CC_BY"


def test_article_licence_within_policy_options_is_not_a_conflict():
    policy = parse_open_policy_finder_page(_page("jisc_page_23803.html"))
    article = {
        "license": "CC BY-NC-ND",
        "license_slug": "cc-by-nc-nd",
        "source": "crossref",
        "explicit": True,
    }

    result = reconcile_licenses(article, policy)

    assert result["effective_license"] == "CC BY-NC-ND"
    assert result["effective_license_selected"] == "article"
    assert result["policy_conflict"] is False
    assert result["status"] == "resolved"


def test_mu_varna_allowlist_applies_when_crossref_has_no_licence():
    state = ArticleState(
        doi="10.1000/muvarna",
        journal_issn="1314-8338",
        journal_eissn="2367-5519",
    )
    resolver = _policy_resolver(allow_network=False)
    client = _article_client({"_error": "no license in Crossref or Unpaywall", "_calls": 2})

    enrich_one_license(state, client, resolver)

    assert state.journal_license_policy["source"] == "local_allowlist"
    assert state.journal_license_policy["title"] == "Varna Medical Forum"
    assert state.journal_license_policy["confidence"] == "high"
    assert state.license_effective == "CC BY"
    assert state.license_status == "resolved"
    assert state.new_license == "CC_BY"
    assert state.license_source == "local_allowlist"
    assert state.article_license["lookup_status"] == "error"


def test_journal_of_imab_allowlist_resolves_cc_by_sa_offline():
    session = FakeSession([])
    resolver = _policy_resolver(session=session, allow_network=False)
    policy = resolver.resolve(eissn="1312-773X")

    assert policy["source"] == "local_allowlist"
    assert policy["title"] == "Journal of IMAB"
    assert policy["confidence"] == "high"
    assert policy["license"] == "CC BY-SA"
    assert policy["license_slug"] == "cc-by-sa"
    assert policy["matched_issn"] == "1312-773X"
    assert resolver.client.api_calls == 0
    assert resolver.client.page_calls == 0
    assert session.calls == []


def test_journal_of_imab_allowlist_writes_cc_by_sa():
    state = ArticleState(
        doi="10.1000/journal-of-imab",
        journal_eissn="1312-773X",
    )
    resolver = _policy_resolver(allow_network=False)
    client = _article_client({"_error": "no license in Crossref or Unpaywall", "_calls": 2})

    enrich_one_license(state, client, resolver)

    assert state.journal_license_policy["source"] == "local_allowlist"
    assert state.journal_license_policy["title"] == "Journal of IMAB"
    assert state.license_effective == "CC BY-SA"
    assert state.license_status == "resolved"
    assert state.new_license == "CC_BY_SA"
    assert state.license_source == "local_allowlist"


def test_existing_licence_is_overwritten_by_precedence_result():
    state = ArticleState(
        doi="10.1000/overwrite",
        existing_license="CC_BY_NC",
        journal_eissn="2367-5519",
    )
    resolver = _policy_resolver(allow_network=False)
    client = _article_client({
        "license_slug": "cc-by",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "source": "crossref",
        "_calls": 2,
    })

    enrich_one_license(state, client, resolver)

    assert state.existing_license == "CC_BY_NC"
    assert state.new_license == "CC_BY"
    assert "license_crossref:changed" in state.actions


@pytest.mark.parametrize("source", [None, "google", "local_allowlist", "manual"])
def test_non_article_sources_do_not_win_or_create_conflicts(source):
    policy = parse_open_policy_finder_page(_page("jisc_page.html"))
    article = {
        "license": "CC BY-NC",
        "license_slug": "cc-by-nc",
        "source": source,
        "explicit": True,
    }

    result = reconcile_licenses(article, policy)

    assert result["article_level"]["license"] == "CC BY-NC"
    assert result["article_level"]["source"] == source
    assert result["effective_license"] == "CC BY"
    assert result["effective_license_selected"] == "journal"
    assert result["policy_conflict"] is False
    assert result["status"] == "resolved"


def test_unknown_article_licence_does_not_fall_back_silently():
    policy = parse_open_policy_finder_page(_page("jisc_page.html"))
    article = {
        "license": "Special permission",
        "license_slug": "special",
        "source": "crossref",
        "explicit": True,
    }

    result = reconcile_licenses(article, policy)

    assert result["effective_license"] == "Special permission"
    assert result["effective_license_selected"] == "article"
    assert result["policy_conflict"] is True
    assert result["status"] == "needs_review"


def test_missing_identifiers_and_invalid_sherpa_need_review():
    session = FakeSession([])
    resolver = _policy_resolver(session=session)
    state = ArticleState(
        doi="10.1000/no-identifier",
        journal_sherpa_id=None,
        journal_sherpa_id_raw="WEiTI-3f3cd91c-a82f-4f55-a133-c2a5b8060194",
    )
    client = _article_client({"_error": "no license in Crossref or Unpaywall", "_calls": 2})

    enrich_one_license(state, client, resolver)

    assert state.journal_license_policy is None
    assert state.license_effective is None
    assert state.license_status == "needs_review"
    assert state.new_license is None
    assert resolver.client.api_calls == 0
    assert resolver.client.page_calls == 0
    assert session.calls == []


def test_invalid_sherpa_id_is_not_sent_to_network():
    session = FakeSession([])
    client = OpenPolicyFinderClient(allow_network=True, min_interval=0, session=session)

    assert client.lookup(sherpa_id="WEiTI-3f3cd91c-a82f-4f55-a133-c2a5b8060194") is None
    assert client.lookup(sherpa_id="0") is None
    assert client.lookup(sherpa_id="not-a-number") is None
    assert session.calls == []


@pytest.mark.parametrize("slug", ["closed", "cc0"])
def test_non_writable_licences_need_review(slug):
    result = reconcile_licenses(
        {"license_slug": slug, "license": slug, "source": "crossref", "explicit": True},
        None,
    )

    assert result["effective_license_slug"] == slug
    assert result["status"] == "needs_review"


def test_generic_open_article_blocks_journal_fallback():
    policy = parse_open_policy_finder_page(_page("jisc_page.html"))
    article = {
        "license": "Some OA licence",
        "license_slug": "open-other",
        "source": "crossref+unpaywall",
        "explicit": True,
    }

    result = reconcile_licenses(article, policy)

    assert result["article_level"]["license_slug"] == "open-other"
    assert result["journal_policy"]["license"] == "CC BY"
    assert result["effective_license"] is None
    assert result["effective_license_selected"] is None
    assert result["policy_conflict"] is False
    assert result["status"] == "needs_review"


def test_no_effective_licence_needs_review():
    result = reconcile_licenses(None, None)

    assert result["effective_license"] is None
    assert result["status"] == "needs_review"


# ---------------------------------------------------------------------------
# Open Policy Finder client: auth, errors and cache aliases
# ---------------------------------------------------------------------------

def test_api_key_is_sent_in_x_api_key_header():
    payload = {
        "system_metadata": {"id": "24786"},
        "publisher_policy": [{"licenses": [{"license": "CC BY"}]}],
    }
    session = FakeSession([FakeResponse(200, payload=payload)])
    resolver = _policy_resolver(session=session, api_key="secret")
    policy = resolver.resolve(sherpa_id="24786", eissn="2227-9059")

    assert policy["source"] == "open_policy_finder"
    assert policy["license"] == "CC BY"
    call = session.calls[0]
    assert call["headers"]["x-api-key"] == "secret"
    assert call["params"] == {
        "item-type": "publication",
        "format": "Json",
        "identifier": "24786",
    }
    assert resolver.client.api_calls == 1
    assert resolver.client.page_calls == 0


def test_api_403_falls_back_to_public_page():
    session = FakeSession([
        FakeResponse(403, payload={"message": "Forbidden"}),
        FakeResponse(200, text=_page("jisc_page.html")),
    ])
    resolver = _policy_resolver(session=session, api_key="secret")
    policy = resolver.resolve(sherpa_id="24786", eissn="2227-9059")

    assert policy["license"] == "CC BY"
    assert policy["retrieved_via"] == "public_page"
    assert resolver.client.api_calls == 1
    assert resolver.client.page_calls == 1
    assert any("HTTP 403" in error for error in resolver.client.errors)
    assert "x-api-key" in session.calls[0]["headers"]


def test_api_errors_are_recorded_without_escaping():
    session = FakeSession([
        requests.ConnectionError("down"),
        FakeResponse(500),
        FakeResponse(200, bad_json=True),
    ])
    client = OpenPolicyFinderClient(allow_network=True, min_interval=0, session=session)

    assert client._get_api("24786") is None
    assert client._get_api("24787") is None
    assert client._get_api("24788") is None
    assert len(client.errors) == 3
    assert "down" in client.errors[0]
    assert "HTTP 500" in client.errors[1]
    assert "invalid JSON" in client.errors[2]
    assert client.api_calls == 3


def test_public_page_errors_are_recorded_without_escaping():
    session = FakeSession([
        requests.ConnectionError("down"),
        FakeResponse(404),
    ])
    client = OpenPolicyFinderClient(allow_network=True, min_interval=0, session=session)

    assert client._get_public_page("24786") is None
    assert client._get_public_page("24787") is None
    assert len(client.errors) == 2
    assert "down" in client.errors[0]
    assert "HTTP 404" in client.errors[1]
    assert client.page_calls == 2


def test_keyless_issn_lookup_makes_no_request():
    session = FakeSession([])
    client = OpenPolicyFinderClient(allow_network=True, min_interval=0, session=session)

    assert client.lookup(eissn="2227-9059") is None
    assert session.calls == []
    assert client.api_calls == 0
    assert client.page_calls == 0


def test_sherpa_page_is_cached_under_issn_aliases_for_offline_use():
    session = FakeSession([FakeResponse(200, text=_page("jisc_page.html"))])
    with LicenseCache(":memory:") as cache:
        online = JournalPolicyResolver(
            cache=cache, allow_network=True, min_interval=0, session=session
        )
        first = online.resolve(sherpa_id="24786", eissn="2227-9059")

        assert first["license"] == "CC BY"
        assert len(session.calls) == 1

        offline_session = FakeSession([])
        offline = JournalPolicyResolver(
            cache=cache, allow_network=False, min_interval=0, session=offline_session
        )
        by_sherpa = offline.resolve(sherpa_id="24786")
        by_eissn = offline.resolve(eissn="2227-9059")

        assert by_sherpa["license"] == "CC BY"
        assert by_sherpa["cache_hit"] is True
        assert by_eissn["license"] == "CC BY"
        assert by_eissn["cache_hit"] is True
        assert offline_session.calls == []
        assert offline.client.api_calls == 0
        assert offline.client.page_calls == 0


# ---------------------------------------------------------------------------
# Journal metadata extraction
# ---------------------------------------------------------------------------

def _load_article(name: str):
    path = ROOT / "tests" / name
    if not path.exists():
        path = ROOT / name
    root = etree.parse(str(path)).getroot()
    return root.findall(f"{{{NS_URI}}}article")[0]


def test_journal_metadata_extracted_from_article_xml():
    state = survey_article(_load_article("test_double_enrich.xml"))

    assert state.journal_title == "Children-Basel"
    assert state.journal_eissn == "2227-9067"
    assert state.journal_sherpa_id == "25580"
    assert state.journal_sherpa_id_raw == "25580"


def test_non_numeric_sherpa_id_is_preserved_but_not_usable():
    state = survey_article(_load_article("testXMLexpanded2.xml"))

    assert state.journal_eissn == "1476-5438"
    assert state.journal_sherpa_id is None
    assert state.journal_sherpa_id_raw
    assert not state.journal_sherpa_id_raw.isdigit()
