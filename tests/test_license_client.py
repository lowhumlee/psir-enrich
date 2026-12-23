"""Tests for the license tier: license_client parsing/merging, enrich_one_license,
OMEGA licence-block survey/inject in core, email resolution.  No network."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from lxml import etree

from psir_enrich.core import (
    NS_URI,
    ArticleState,
    survey_article,
    inject_expanded_metadata,
)
from psir_enrich.enrich import enrich_one_license, run_enrichment
from psir_enrich.license_client import (
    DEFAULT_CONTACT_EMAIL,
    LicenseClient,
    is_valid_contact_email,
    normalize_unpaywall_license,
    parse_cc_license_url,
)


# --------------------------------------------------------------------------
# URL / slug parsing
# --------------------------------------------------------------------------

class TestParseCCLicenseUrl:
    def test_cc_by_4(self):
        assert parse_cc_license_url(
            "https://creativecommons.org/licenses/by/4.0/"
        ) == "cc-by"

    def test_cc_by_nc_sa_3_http(self):
        assert parse_cc_license_url(
            "http://creativecommons.org/licenses/by-nc-sa/3.0/"
        ) == "cc-by-nc-sa"

    def test_cc_by_nc_nd_deed(self):
        assert parse_cc_license_url(
            "https://creativecommons.org/licenses/by-nc-nd/4.0/deed.en"
        ) == "cc-by-nc-nd"

    def test_cc0(self):
        assert parse_cc_license_url(
            "https://creativecommons.org/publicdomain/zero/1.0/"
        ) == "cc0"

    def test_non_cc_urls(self):
        assert parse_cc_license_url("https://www.elsevier.com/tdm/userlicense/1.0/") is None
        assert parse_cc_license_url("http://www.springer.com/tdm") is None
        assert parse_cc_license_url(None) is None
        assert parse_cc_license_url("") is None


class TestNormalizeUnpaywallLicense:
    def test_plain_slugs(self):
        assert normalize_unpaywall_license("cc-by") == "cc-by"
        assert normalize_unpaywall_license("CC-BY-NC") == "cc-by-nc"
        assert normalize_unpaywall_license("cc0") == "cc0"

    def test_version_suffix_tolerated(self):
        assert normalize_unpaywall_license("cc-by-4.0") == "cc-by"

    def test_non_cc_values(self):
        assert normalize_unpaywall_license("other-oa") is None
        assert normalize_unpaywall_license("implied-oa") is None
        assert normalize_unpaywall_license(None) is None
        assert normalize_unpaywall_license("") is None


class TestEmailValidation:
    def test_valid(self):
        assert is_valid_contact_email("researcher@mu-varna.bg")
        assert is_valid_contact_email("a.b@sub.uni.edu")
        assert is_valid_contact_email(DEFAULT_CONTACT_EMAIL)

    def test_invalid(self):
        assert not is_valid_contact_email("")
        assert not is_valid_contact_email(None)
        assert not is_valid_contact_email("not-an-email")
        assert not is_valid_contact_email("test@example.com")
        assert not is_valid_contact_email("dev@example.org")

    def test_client_rejects_placeholder(self):
        with pytest.raises(ValueError):
            LicenseClient(email="test@example.com")
        with pytest.raises(ValueError):
            LicenseClient(email="not-an-email")


class TestEmailResolution:
    def test_default_email(self, monkeypatch):
        monkeypatch.delenv("OPENALEX_EMAIL", raising=False)
        monkeypatch.delenv("NCBI_EMAIL", raising=False)
        client = LicenseClient(min_interval=0)
        assert client.email == "sglinkov@gmail.com"

    def test_ncbi_env_fallback(self, monkeypatch):
        monkeypatch.delenv("OPENALEX_EMAIL", raising=False)
        monkeypatch.setenv("NCBI_EMAIL", "ncbi@mu-varna.bg")
        assert LicenseClient(min_interval=0).email == "ncbi@mu-varna.bg"

    def test_openalex_env_priority(self, monkeypatch):
        monkeypatch.setenv("OPENALEX_EMAIL", "oa@mu-varna.bg")
        monkeypatch.setenv("NCBI_EMAIL", "ncbi@mu-varna.bg")
        assert LicenseClient(min_interval=0).email == "oa@mu-varna.bg"

    def test_explicit_wins(self, monkeypatch):
        monkeypatch.setenv("OPENALEX_EMAIL", "oa@mu-varna.bg")
        assert LicenseClient(email="me@mu-varna.bg", min_interval=0).email == "me@mu-varna.bg"


# --------------------------------------------------------------------------
# Lookup merging (offline fakes)
# --------------------------------------------------------------------------

def _crossref_payload(license_entries):
    return {"message": {"license": license_entries}}


def _unpaywall_payload(locations, top_license=None, is_oa=False):
    return {"license": top_license, "oa_locations": locations, "is_oa": is_oa}


class FakeLicenseClient(LicenseClient):
    """LicenseClient with canned HTTP payloads — no network."""

    def __init__(self, crossref_payload, unpaywall_payload):
        super().__init__(email="researcher@mu-varna.bg", min_interval=0)
        self._cr = crossref_payload
        self._up = unpaywall_payload

    def _get_json(self, url, params=None):
        payload = self._cr if "crossref" in url else self._up
        self.daily_count += 1
        if payload is None:
            return {"_error": "404 Not found"}
        return payload


CC_BY_VOR = [{
    "URL": "https://creativecommons.org/licenses/by/4.0/",
    "content-version": "vor",
}]


class TestLookupByDoi:
    def test_both_agree(self):
        client = FakeLicenseClient(
            _crossref_payload(CC_BY_VOR),
            _unpaywall_payload([
                {"host_type": "publisher", "license": "cc-by",
                 "url": "https://doi.org/10.1371/journal.pone.0145800"},
            ], is_oa=True),
        )
        result = client.lookup_by_doi("10.1371/journal.pone.0145800")
        assert result["license_slug"] == "cc-by"
        assert result["source"] == "crossref+unpaywall"
        assert result["license_url"].endswith("/by/4.0/")
        assert result["_calls"] == 2

    def test_crossref_tdm_only_unpaywall_wins(self):
        client = FakeLicenseClient(
            _crossref_payload([
                {"URL": "https://www.elsevier.com/tdm/userlicense/1.0/",
                 "content-version": "tdm"},
            ]),
            _unpaywall_payload([
                {"host_type": "publisher", "license": "cc-by-nc-sa",
                 "url": "https://example.org/article"},
            ], is_oa=True),
        )
        result = client.lookup_by_doi("10.1016/j.test.2024.001")
        assert result["license_slug"] == "cc-by-nc-sa"
        assert result["source"] == "unpaywall"
        assert result["license_url"] is None

    def test_conflict_is_error(self):
        client = FakeLicenseClient(
            _crossref_payload(CC_BY_VOR),
            _unpaywall_payload([
                {"host_type": "publisher", "license": "cc-by-nc",
                 "url": "https://example.org/article"},
            ], is_oa=True),
        )
        result = client.lookup_by_doi("10.1371/journal.pone.0145800")
        assert "_error" in result
        assert "conflict" in result["_error"]

    def test_open_other_from_unpaywall_other_oa(self):
        client = FakeLicenseClient(
            _crossref_payload([]),
            _unpaywall_payload([
                {"host_type": "repository", "license": "other-oa",
                 "url": "https://example.org/repo"},
            ], is_oa=True),
        )
        result = client.lookup_by_doi("10.1016/s1569-9056(13)62181-8")
        assert result["license_slug"] == "open-other"
        assert result["source"] == "unpaywall"

    def test_open_other_from_unpaywall_oa_no_cc(self):
        client = FakeLicenseClient(
            _crossref_payload([]),
            _unpaywall_payload([
                {"host_type": "repository", "license": None,
                 "url": "https://example.org/repo"},
            ], is_oa=True),
        )
        result = client.lookup_by_doi("10.1016/j.test.2024.001")
        assert result["license_slug"] == "open-other"

    def test_open_other_from_crossref_noncc_vor(self):
        client = FakeLicenseClient(
            _crossref_payload([
                {"URL": "https://publisher.org/open-access-license",
                 "content-version": "vor"},
            ]),
            _unpaywall_payload([], is_oa=False),
        )
        result = client.lookup_by_doi("10.1000/xyz123")
        assert result["license_slug"] == "open-other"
        assert result["source"] == "crossref"
        assert result["license_url"] == "https://publisher.org/open-access-license"

    def test_cc_beats_open_other(self):
        client = FakeLicenseClient(
            _crossref_payload(CC_BY_VOR),
            _unpaywall_payload([
                {"host_type": "repository", "license": "other-oa",
                 "url": "https://example.org/repo"},
            ], is_oa=True),
        )
        result = client.lookup_by_doi("10.1371/journal.pone.0145800")
        assert result["license_slug"] == "cc-by"
        assert result["source"] == "crossref"

    def test_no_license_anywhere(self):
        client = FakeLicenseClient(
            _crossref_payload([
                {"URL": "https://www.elsevier.com/tdm/userlicense/1.0/",
                 "content-version": "tdm"},
            ]),
            _unpaywall_payload([], is_oa=False),
        )
        result = client.lookup_by_doi("10.1016/j.jss.2024.01.001")
        assert "_error" in result
        assert "no license" in result["_error"]

    def test_crossref_conflicting_entries(self):
        client = FakeLicenseClient(
            _crossref_payload([
                {"URL": "https://creativecommons.org/licenses/by/4.0/",
                 "content-version": "vor"},
                {"URL": "https://creativecommons.org/licenses/by-nc/4.0/",
                 "content-version": "vor"},
            ]),
            None,
        )
        result = client.lookup_by_doi("10.1371/journal.pone.0145800")
        assert "_error" in result
        assert "Crossref" in result["_error"]

    def test_invalid_doi(self):
        client = FakeLicenseClient(_crossref_payload(CC_BY_VOR), _unpaywall_payload([]))
        result = client.lookup_by_doi("not-a-doi")
        assert result["_error"] == "invalid DOI"
        assert result["_calls"] == 0

    def test_both_404(self):
        client = FakeLicenseClient(None, None)
        result = client.lookup_by_doi("10.9999/doesnotexist")
        assert "_error" in result
        assert "404" in result["_error"]


# --------------------------------------------------------------------------
# enrich_one_license
# --------------------------------------------------------------------------

class TestEnrichOneLicense:
    def _state(self, **kwargs):
        s = ArticleState()
        s.psir_id = "UMV001"
        s.doi = "10.1371/journal.pone.0145800"
        for k, v in kwargs.items():
            setattr(s, k, v)
        return s

    def _mock(self, slug="cc-by", source="crossref"):
        mock = MagicMock()
        mock.lookup_by_doi.return_value = {
            "license_slug": slug,
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
            "source": source,
            "_calls": 2,
        }
        return mock

    def test_fills_missing_license(self):
        s = self._state()
        enrich_one_license(s, self._mock())
        assert s.new_license == "CC_BY"
        assert s.new_license_url.endswith("/by/4.0/")
        assert s.license_source == "crossref"
        assert "license_crossref" in s.actions
        assert s.was_enriched() is True

    def test_matching_existing_skips(self):
        s = self._state(existing_license="CC_BY")
        enrich_one_license(s, self._mock())
        assert s.new_license is None
        assert "license_already_correct" in s.actions
        assert s.was_enriched() is False

    def test_different_existing_overwritten(self):
        s = self._state(existing_license="CC_BY_NC")
        enrich_one_license(s, self._mock())
        assert s.new_license == "CC_BY"
        assert any(a.endswith(":changed") for a in s.actions)
        assert s.was_enriched() is True

    def test_generic_open_licence_needs_review(self):
        s = self._state()
        enrich_one_license(s, self._mock(slug="open-other", source="unpaywall"))
        assert s.new_license is None
        assert s.license_effective is None
        assert s.license_reconciliation["effective_license_slug"] is None
        assert s.license_reconciliation["effective_license_selected"] is None
        assert s.license_status == "needs_review"
        assert s.article_license["license_slug"] == "open-other"

    def test_unknown_slug_skipped(self):
        # cc0 has no OMEGA licence term (no such publications in PSIR).
        s = self._state()
        enrich_one_license(s, self._mock(slug="cc0"))
        assert s.new_license is None
        assert any("no OMEGA licence term" in n for n in s.notes)

    def test_cc_by_sa_maps_to_term(self):
        s = self._state()
        enrich_one_license(s, self._mock(slug="cc-by-sa"))
        assert s.new_license == "CC_BY_SA"

    def test_no_doi(self):
        s = self._state(doi=None)
        mock = MagicMock()
        enrich_one_license(s, mock)
        mock.lookup_by_doi.assert_not_called()
        assert any("no DOI" in n for n in s.notes)

    def test_error_note(self):
        s = self._state()
        mock = MagicMock()
        mock.lookup_by_doi.return_value = {
            "_error": "license conflict: Crossref=cc-by vs Unpaywall=cc-by-nc",
            "_calls": 2,
        }
        enrich_one_license(s, mock)
        assert s.new_license is None
        assert any("conflict" in n for n in s.notes)

    def test_no_client(self):
        s = self._state()
        enrich_one_license(s, None)
        assert any("no client" in n for n in s.notes)


# --------------------------------------------------------------------------
# Core survey / inject — OMEGA licence blocks
# --------------------------------------------------------------------------

ARTICLE_WITH_LICENCE = b"""<?xml version="1.0"?>
<collection xmlns:ns2="http://ii.pw.edu.pl/lib">
    <ns2:article>
        <id>UMV001</id>
        <owner>owner@mu-varna.bg</owner>
        <affiliationowner>UMV</affiliationowner>
        <title>Licensed article</title>
        <doi>10.1371/journal.pone.0145800</doi>
        <ns2:licence type="licence">
            <id>UMVlic1</id>
            <owner>owner@mu-varna.bg</owner>
            <affiliationowner>UMV</affiliationowner>
            <accessMode>OPEN_JOURNAL</accessMode>
            <documentVersion>FINAL_PUBLISHED</documentVersion>
            <type type="term">
                <id>b10aa19e712b47a39463f17f3401e58a</id>
                <owner>system</owner>
                <affiliationowner>UMV</affiliationowner>
                <ns2:termtype type="termtype">
                    <id>WUT1fe9ec7afa604cc0ab0c7a99ff19b766</id>
                    <owner>system</owner>
                    <affiliationowner>UMV</affiliationowner>
                    <code>licence_type</code>
                    <name>Typ licencji</name>
                    <nonRepeatableByDefault>false</nonRepeatableByDefault>
                </ns2:termtype>
                <systemName>CC_BY</systemName>
                <namePL>Priznanie</namePL>
                <nameEN>Attribution</nameEN>
                <accronymPL>CC BY</accronymPL>
                <accronymEN>CC BY</accronymEN>
                <notActive>false</notActive>
            </type>
            <releaseTime>AT_PUBLICATION</releaseTime>
        </ns2:licence>
    </ns2:article>
</collection>"""

ARTICLE_PLAIN = b"""<?xml version="1.0"?>
<collection xmlns:ns2="http://ii.pw.edu.pl/lib">
    <ns2:article>
        <id>UMV002</id>
        <owner>owner@mu-varna.bg</owner>
        <affiliationowner>UMV</affiliationowner>
        <title>Plain article</title>
        <doi>10.1371/journal.pone.0145800</doi>
        <classified/>
        <fees/>
    </ns2:article>
</collection>"""


def _article(xml_bytes):
    return etree.fromstring(xml_bytes).find(f"{{{NS_URI}}}article")


def _licence_system_name(article):
    lic = article.find(f"{{{NS_URI}}}licence")
    if lic is None:
        return None
    t = lic.find("type")
    return t.findtext("systemName") if t is not None else None


class TestCoreLicence:
    def test_survey_reads_licence_block(self):
        s = survey_article(_article(ARTICLE_WITH_LICENCE))
        assert s.existing_license == "CC_BY"
        assert s.already_enriched is False

    def test_survey_userfield_fallback(self):
        xml = ARTICLE_PLAIN.replace(
            b"<classified/>",
            b'<userfield type="field"><key>license</key><value>cc-by-nc</value></userfield><classified/>',
        )
        s = survey_article(_article(xml))
        assert s.existing_license == "CC_BY_NC"

    def test_inject_creates_licence_block(self):
        art = _article(ARTICLE_PLAIN)
        s = survey_article(art)
        s.new_license = "CC_BY_NC"
        inject_expanded_metadata(art, s)
        assert _licence_system_name(art) == "CC_BY_NC"
        lic = art.find(f"{{{NS_URI}}}licence")
        t = lic.find("type")
        assert t.findtext("id") == "ee6549ffc7dd4be0bd1ee75316dafe55"
        # Inserted right after <classified>, before <fees>
        tags = [c.tag.rsplit("}", 1)[-1] for c in art]
        assert tags.index("licence") == tags.index("classified") + 1
        # Parent chain CC -> CreativeCommons -> OpenAccess
        cc_term = t.find(f"{{{NS_URI}}}term")
        assert cc_term.findtext("systemName") == "CreativeCommons"
        oa_term = cc_term.find(f"{{{NS_URI}}}term")
        assert oa_term.findtext("systemName") == "OpenAccess"

    def test_inject_open_other_has_no_acronym(self):
        art = _article(ARTICLE_PLAIN)
        s = survey_article(art)
        s.new_license = "otherOpenLicence"
        inject_expanded_metadata(art, s)
        lic = art.find(f"{{{NS_URI}}}licence")
        t = lic.find("type")
        assert t.findtext("systemName") == "otherOpenLicence"
        assert t.find("accronymEN") is None
        oa_term = t.find(f"{{{NS_URI}}}term")
        assert oa_term.findtext("systemName") == "OpenAccess"

    def test_inject_replaces_type_keeps_licence_id(self):
        art = _article(ARTICLE_WITH_LICENCE)
        s = survey_article(art)
        s.new_license = "otherOpenLicence"
        inject_expanded_metadata(art, s)
        assert _licence_system_name(art) == "otherOpenLicence"
        lic = art.find(f"{{{NS_URI}}}licence")
        assert lic.findtext("id") == "UMVlic1"

    def test_inject_noop_without_new_license(self):
        art = _article(ARTICLE_PLAIN)
        s = survey_article(art)
        inject_expanded_metadata(art, s)
        assert art.find(f"{{{NS_URI}}}licence") is None


# --------------------------------------------------------------------------
# run_enrichment integration (mocked LicenseClient)
# --------------------------------------------------------------------------

class TestRunEnrichmentLicense:
    def test_license_tier_writes_licence_block(self):
        xml = b"""<?xml version="1.0"?>
        <collection xmlns:ns2="http://ii.pw.edu.pl/lib">
            <ns2:article>
                <id>UMV001</id>
                <title>Open access paper</title>
                <doi>10.1371/journal.pone.0145800</doi>
            </ns2:article>
        </collection>"""

        class FakeLicense:
            def __init__(self, email=None, min_interval=0.1):
                self.daily_count = 0
                self.errors = 0

            def lookup_by_doi(self, doi):
                self.daily_count += 2
                return {
                    "license_slug": "cc-by",
                    "license_url": "https://creativecommons.org/licenses/by/4.0/",
                    "source": "crossref+unpaywall",
                    "_calls": 2,
                }

        with patch("psir_enrich.enrich.LicenseClient", FakeLicense):
            result = run_enrichment(
                xml, license_email="researcher@mu-varna.bg"
            )

        assert result.n_license_calls == 2
        assert result.n_enriched == 1
        assert b"licence" in result.output_xml_bytes
        assert b"<systemName>CC_BY</systemName>" in result.output_xml_bytes
        row = result.audit_df.iloc[0]
        assert row["new_license"] == "CC_BY"
        assert row["license_source"] == "crossref+unpaywall"

    def test_no_license_email_no_calls(self):
        xml = b"""<?xml version="1.0"?>
        <collection xmlns:ns2="http://ii.pw.edu.pl/lib">
            <ns2:article>
                <id>UMV001</id>
                <title>No email</title>
                <doi>10.1371/journal.pone.0145800</doi>
            </ns2:article>
        </collection>"""
        with (
            patch("psir_enrich.enrich.WosStarterClient") as starter_cls,
            patch("psir_enrich.enrich.WosExpandedClient") as expanded_cls,
            patch("psir_enrich.enrich.ScopusClient") as scopus_cls,
            patch("psir_enrich.enrich.LicenseClient") as license_cls,
            patch("psir_enrich.enrich.PubMedClient") as pubmed_cls,
        ):
            result = run_enrichment(xml)
        assert result.n_license_calls == 0
        assert result.n_enriched == 0
        assert not starter_cls.called
        assert not expanded_cls.called
        assert not scopus_cls.called
        assert not license_cls.called
        assert not pubmed_cls.called
