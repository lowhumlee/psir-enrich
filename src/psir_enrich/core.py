"""Core PSIR XML logic — parsing, state, normalisation, XML emission.

This module is API-free: it knows about the PSIR XML format and per-article
state, but does not call Clarivate, Elsevier or any other external service.

Output strategy
    The output XML is a `<collection>` containing only articles that received
    at least one newly written enrichment value.  Each included article is a deep copy
    of the original with new fields, extids, and free-key fields added or
    updated in-place.  Unchanged, unresolved, and skipped records are omitted
    from the XML but remain in the audit CSV.  Import into PSIR selectively:
        Tab: XML (select it first)
        Update record action: overwrite
        Update external identifiers: UNCHECKED
        Default field update action: Overwrite if not empty
        Upload samples/selective-import/psir-enrich-fields.xsl, then the enriched XML

Enrichment ladder
    Tier 0   CSL promotion           free (WoS UT, Scopus ID from CSL JSON)
    Tier S1  Starter DOI lookup      WoSId + PubMedID          (Starter key)
    Tier S2  Starter UID lookup      PubMedID for a known UT   (Starter key)
    Tier SC  Scopus lookup           ScopusId + PubMedID + articleNo + metadata
    Tier X   Expanded full record    metadata, abstract, keywords, categories,
                                     funding, pages, ...       (Expanded key)
    Tier L   License lookup          effective licence + audit  (Crossref/Unpaywall, allowlist, Jisc)
    Tier P   Publication type        OMEGA publication_type (WoS/Scopus/PubMed/
                                     OpenAlex and text cues; no paid extra quota)

    Records detected as already enriched still run Tiers L and P when their
    sources are configured, but skip the paid identifier and metadata tiers.
"""
from __future__ import annotations

import json
import re
import uuid as uuidlib
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Optional

from lxml import etree


# ---------------------------------------------------------------------------
# MU-Varna PSIR 4.6.4 constants
# ---------------------------------------------------------------------------
NS_URI = "http://ii.pw.edu.pl/lib"
NS = {"ns2": NS_URI}

AFFILIATION_OWNER = "UMV"
LOCAL_ID_PREFIX = "UMV"
EXTERNAL_ID_TERMTYPE_UUID = "WUT6deee7292297435fb414dcd87dd84f0d"

EXTID_DEFINITIONS = {
    "WoSId": {
        "idtype_uuid": "WUT8451786af88c4580b1198f347a0048f5",
        "name_en": "WoS Identifier",
        "name_pl": "Идентификатор WoS",
        "priority": "EI110",
    },
    "ScopusId": {
        "idtype_uuid": "WUTfe712e9e17404de29f343752164c96a7",
        "name_en": "Scopus Identifier",
        "name_pl": "Идентификатор Scopus",
        "priority": "EI120",
    },
    "PubMedID": {
        "idtype_uuid": "WUT0bfbfdfcb0974f4db3731f2527055a27",
        "name_en": "PubMed ID",
        "name_pl": "Идентификатор PubMed",
        "priority": "EI130",
    },
}

# citationsWoS indicator — confirmed from testXMLexpanded1.xml
CITATIONS_WOS_NAME_UUID = "WUTe0f43d022c60406e898cc3ac4720359d"
CITATIONS_WOS_TERMTYPE_UUID = "WUTde3a681a169d462f8f2ff0aecda362c1"

# OMEGA ``licence_type`` terms — confirmed from PSIR exports carrying each
# variant (cc-by.xml, cc-by-nd.xml, cc-by-nc.xml, cc-by-nc-nd.xml,
# cc-by-nc-sa.xml, cc-by-sa.xml, open-other.xml).  Keyed by the internal
# slug returned by LicenseClient.  Only these variants may be written into
# PSIR; slugs with no OMEGA term here (e.g. cc0 — no such publications in
# PSIR) are skipped with an audit note.
LICENCE_TERMTYPE_UUID = "WUT1fe9ec7afa604cc0ab0c7a99ff19b766"

_LICENCE_PARENT_OA = {
    "id": "8756a1e43eeb4241b59341b58597da93",
    "system_name": "OpenAccess",
    "name_pl": "Отворен достъп",
    "name_en": "Open Access",
}
_LICENCE_PARENT_CC = {
    "id": "c180cc43be074c3c847432f9dd4227ab",
    "system_name": "CreativeCommons",
    "name_pl": "Creative Commons",
    "name_en": "Creative Commons",
}

LICENCE_TERMS = {
    "cc-by": {
        "id": "b10aa19e712b47a39463f17f3401e58a",
        "system_name": "CC_BY",
        "name_pl": "Признание",
        "name_en": "Attribution",
        "acronym": "CC BY",
        "parent": "cc",
    },
    "cc-by-sa": {
        "id": "ca2a18e81f674e01a71e1adb8f31a7e8",
        "system_name": "CC_BY_SA",
        "name_pl": "Признание - Споделяне на споделеното",
        "name_en": "Attribution-ShareAlike",
        "acronym": "CC BY-SA",
        "parent": "cc",
    },
    "cc-by-nd": {
        "id": "ab7c5fd99dd24ec1a4d30a66152ba38d",
        "system_name": "CC_BY_ND",
        "name_pl": "Признание - Без производни",
        "name_en": "Attribution-NoDerivs",
        "acronym": "CC BY-ND",
        "parent": "cc",
    },
    "cc-by-nc": {
        "id": "ee6549ffc7dd4be0bd1ee75316dafe55",
        "system_name": "CC_BY_NC",
        "name_pl": "Признание - Некомерсиално",
        "name_en": "Attribution-NonCommercial",
        "acronym": "CC BY-NC",
        "parent": "cc",
    },
    "cc-by-nc-nd": {
        "id": "f7a4c77971aa488eb41cbbcda1293654",
        "system_name": "CC_BY_NC_ND",
        "name_pl": "Признание-Некомерсиално-Без производни",
        "name_en": "Attribution-NonCommercial-NoDerivs",
        "acronym": "CC BY-NC-ND",
        "parent": "cc",
    },
    "cc-by-nc-sa": {
        "id": "b3ad635ac9fd444da8ac831fb8ec5d3b",
        "system_name": "CC_BY_NC_SA",
        "name_pl": "Признание-Некомерсиално-Споделяне на споделеното",
        "name_en": "Attribution-NonCommercial-ShareAlike",
        "acronym": "CC BY-NC-SA",
        "parent": "cc",
    },
    "open-other": {
        "id": "e0488b082c7e4ee08686ecb581a73882",
        "system_name": "otherOpenLicence",
        "name_pl": "Отворен лиценз, различен от CC",
        "name_en": "Open licence other than CC",
        "acronym": None,
        "parent": "oa",
    },
}

LICENCE_SLUG_BY_SYSTEM_NAME = {
    cfg["system_name"]: slug for slug, cfg in LICENCE_TERMS.items()
}

# ---------------------------------------------------------------------------
# OMEGA publication-type vocabulary
# ---------------------------------------------------------------------------
# ``<publicationType type="term">`` is itself the term block (there is no
# nested ``<type>`` child like in ``<licence>``).  The termtype is the one
# shared by every publication type; the term-level owner/affiliationowner and
# the optional ``additionalCategory`` differ per term and are copied from
# native OMEGA exports.  ``nameEN`` is deliberately the trimmed canonical
# name (native PSIR exports contain trailing spaces on a couple of terms).
PUBLICATION_TYPE_TERMTYPE = {
    "id": "WUT2155b417b6154397b2f294488bd1e6eb",
    "owner": "wstruk",
    "affiliationowner": "BOI",
    "code": "publication_type",
    "name": "Rodzaj publikacji",
    "nonRepeatableByDefault": "false",
}

PUBLICATION_TYPES = {
    "abstractExtended": {
        "id": "WUTaa1fde86ba064aee95c0d3a279749968",
        "owner": "wstruk",
        "affiliationowner": "PW",
        "name_pl": "Резюме",
        "name_en": "Abstract",
        "additional_category": "not4Evaluation",
    },
    "clinical": {
        "id": "UMV01ea93a65bfc4162ba27b79dfdd2a423",
        "owner": "sglinkov@mu-varna.bg",
        "affiliationowner": "UMV",
        "name_pl": "Клиничен случай",
        "name_en": "Clinical case",
        "additional_category": "not4Evaluation",
    },
    "editorial": {
        "id": "WUT4361dc50ac6d4fa1891a6b3c1f84380e",
        "owner": "wstruk",
        "affiliationowner": "PW",
        "name_pl": "Редакционна статия",
        "name_en": "Editorial",
        "additional_category": "not4Evaluation",
    },
    "errata": {
        "id": "WUT838a8ab796ec471081f4bbc60e3d8c4b",
        "owner": "wstruk",
        "affiliationowner": "PW",
        "name_pl": "Поправка",
        "name_en": "Erratum",
        "additional_category": "not4Evaluation",
    },
    "letter": {
        "id": "WUT805fa11b14ff49a98ebbb1359155aa50",
        "owner": "wstruk",
        "affiliationowner": "PW",
        "name_pl": "Писмо до редакцията",
        "name_en": "Letter",
        "additional_category": "not4Evaluation",
    },
    "original": {
        "id": "WUTe12f692b135347ba929b8d575601a7cd",
        "owner": "wstruk",
        "affiliationowner": "BOI",
        "name_pl": "Оригинална статия",
        "name_en": "Original article",
        "additional_category": "not4Evaluation",
    },
    "paper": {
        "id": "UMVb98bb036035d47d7922afd9e64af06f4",
        "owner": "sglinkov@mu-varna.bg",
        "affiliationowner": "UMV",
        "name_pl": "Доклад от конференция",
        "name_en": "Proceedings Paper",
        "additional_category": "not4Evaluation",
    },
    "review_publication": {
        "id": "WUT8e2c108724ca4fcfa52c09aca35249ed",
        "owner": "wstruk",
        "affiliationowner": "PW",
        "name_pl": "Обзор",
        "name_en": "Review",
        "additional_category": None,
    },
}

PUBLICATION_TYPE_BY_NAME_EN = {
    cfg["name_en"]: system_name
    for system_name, cfg in PUBLICATION_TYPES.items()
}

# WoS collection UT prefixes
_WOS_UT_PREFIXES = frozenset({
    "WOS", "ISI", "MEDLINE", "BCI", "BIOABS", "BIOSIS",
    "CCC", "DIIDW", "DRCI", "ZOOREC", "PPRN", "CABI", "WOK",
})

# Prefixes that cannot use Expanded /id/{uid} — only DOI lookup
_EXPANDED_UID_UNSUPPORTED = frozenset({"CABI", "WOK"})

# Prefixes that cannot use Starter /documents/{uid}
_STARTER_API_UID_UNSUPPORTED = frozenset({"MEDLINE", "CABI", "ZOOREC", "PPRN", "WOK"})

EXCLUDED_DOC_TYPES_FOR_PMID = (
    "meeting abstract",
    "meeting abstract; book chapter",
    "abstract of published item",
)

# Canonical order for the main article-level text fields.  Newly created
# elements are inserted after the closest preceding field that already
# exists, keeping the patch XML close to the native PSIR export layout.
_ARTICLE_FIELD_ORDER = ["doi", "articleNo", "collation", "abstractEN", "keywordsEN"]


# ---------------------------------------------------------------------------
# UUID helpers
# ---------------------------------------------------------------------------
def gen_local_uuid() -> str:
    return LOCAL_ID_PREFIX + uuidlib.uuid4().hex


def _article_owner(article) -> str:
    owner = article.find("owner")
    if owner is not None and owner.text:
        return owner.text.strip()
    return AFFILIATION_OWNER.lower() + "@mu-varna.bg"


def _article_affiliation_owner(article) -> str:
    aff = article.find("affiliationowner")
    if aff is not None and aff.text:
        return aff.text.strip()
    return AFFILIATION_OWNER


# ---------------------------------------------------------------------------
# ID normalisation
# ---------------------------------------------------------------------------
def norm_wos_ut(value) -> Optional[str]:
    """Normalise a WoS UT to its canonical stored form."""
    if not value:
        return None
    s = str(value).strip()
    if not s:
        return None
    if ":" in s:
        prefix, _, accession = s.partition(":")
        prefix_upper = prefix.strip().upper()
        accession = accession.strip()
        if prefix_upper not in _WOS_UT_PREFIXES or not accession:
            return None
        if prefix_upper == "ISI":
            prefix_upper = "WOS"
        return f"{prefix_upper}:{accession}"
    if re.match(r"^\d{8,}$", s):
        return f"WOS:{s}"
    return None


def norm_doi(value) -> Optional[str]:
    if not value:
        return None
    s = str(value).strip().lower()
    s = re.sub(r"^https?://(dx\.)?doi\.org/", "", s)
    return s if s.startswith("10.") else None


def norm_openalex_id(value) -> Optional[str]:
    """Normalise an OpenAlex work ID to canonical ``W...`` form.

    Accepts bare IDs, ``openalex:W...`` and OpenAlex work URLs.  Author IDs
    (``A...``) and other entity IDs are rejected.
    """
    if value is None:
        return None
    s = str(value).strip()
    if not s or s.lower() in ("none", "nan"):
        return None
    s = re.sub(r"^openalex:", "", s, flags=re.IGNORECASE)
    s = re.sub(
        r"^https?://(?:www\.)?openalex\.org/(?:works/)?",
        "",
        s,
        flags=re.IGNORECASE,
    )
    s = s.strip("/")
    return s.upper() if re.fullmatch(r"[Ww]\d{4,}", s) else None


def norm_issn(value) -> Optional[str]:
    """Normalise an ISSN/e-ISSN to ``NNNN-NNNX`` (shape check only)."""
    if value is None:
        return None
    raw = re.sub(r"[\s\-]", "", str(value)).upper()
    return f"{raw[:4]}-{raw[4:]}" if re.fullmatch(r"\d{7}[\dX]", raw) else None


def norm_sherpa_id(value) -> Optional[str]:
    """Return a positive numeric SHERPA ID; ignore other extid schemes."""
    if value is None:
        return None
    raw = str(value).strip()
    return raw if re.fullmatch(r"\d{1,12}", raw) and int(raw) > 0 else None


def norm_pmid(value) -> Optional[str]:
    """Normalise a PubMed ID to bare digits (strips MEDLINE: etc.)."""
    if value is None:
        return None
    s = str(value).strip()
    if not s or s.lower() in ("none", "nan"):
        return None
    digits = re.sub(r"\D", "", s)
    return digits or None


def norm_scopus_id(value) -> Optional[str]:
    """Normalise a Scopus document id to its pure numeric form.

    Accepts 2-s2.0-85028623301, SCOPUS_ID:105028165798 and bare
    numeric strings; returns the numeric part (8+ digits) or None.
    """
    if not value:
        return None
    s = str(value).strip()
    if not s or s.lower() in ("none", "nan"):
        return None
    match = re.search(r"(\d{8,})", s)
    return match.group(1) if match else None


def is_meeting_abstract(doc_type: Optional[str]) -> bool:
    if not doc_type:
        return False
    dt = str(doc_type).strip().lower()
    return any(excl in dt for excl in EXCLUDED_DOC_TYPES_FOR_PMID)


def publication_type_is_canonical(pt_el, system_name: Optional[str]) -> bool:
    """True when ``pt_el`` is the exact canonical OMEGA term block."""
    if pt_el is None or not system_name or system_name not in PUBLICATION_TYPES:
        return False
    cfg = PUBLICATION_TYPES[system_name]

    def text_of(parent, tag):
        # Exact comparison: trailing spaces in legacy PSIR names (for example
        # "Original article ") are not canonical and trigger a rewrite.
        el = parent.find(tag)
        return el.text if el is not None and el.text is not None else None

    if (pt_el.get("type") or "") != "term":
        return False
    if text_of(pt_el, "systemName") != system_name:
        return False
    if text_of(pt_el, "id") != cfg["id"]:
        return False
    if text_of(pt_el, "owner") != cfg["owner"]:
        return False
    if text_of(pt_el, "affiliationowner") != cfg["affiliationowner"]:
        return False
    if text_of(pt_el, "namePL") != cfg["name_pl"]:
        return False
    if text_of(pt_el, "nameEN") != cfg["name_en"]:
        return False
    if text_of(pt_el, "additionalCategory") != cfg.get("additional_category"):
        return False
    if text_of(pt_el, "notActive") not in ("false", None):
        return False

    tt = pt_el.find(f"{{{NS_URI}}}termtype")
    if tt is None or (tt.get("type") or "") != "termtype":
        return False
    tt_cfg = PUBLICATION_TYPE_TERMTYPE
    tt_expected = {
        "id": tt_cfg["id"],
        "owner": tt_cfg["owner"],
        "affiliationowner": tt_cfg["affiliationowner"],
        "code": tt_cfg["code"],
        "name": tt_cfg["name"],
        "nonRepeatableByDefault": tt_cfg["nonRepeatableByDefault"],
    }
    for tag, expected in tt_expected.items():
        if text_of(tt, tag) != expected:
            return False
    return True


# ---------------------------------------------------------------------------
# Per-article state
# ---------------------------------------------------------------------------
@dataclass
class ArticleState:
    # --- identity ---
    psir_id: str = ""
    title: str = ""
    doi: Optional[str] = None

    # --- Authors / publication context (Scopus title-match validation) ---
    author_surnames: list = field(default_factory=list)   # Latin transliteration preferred
    pub_year: Optional[str] = None                        # issueDate of journalissue/book
    is_book: bool = False                                 # True when article is a book chapter

    # --- Starter-tier identifiers (existing + newly found) ---
    existing_wos: Optional[str] = None
    existing_pmid: Optional[str] = None
    csl_wos: Optional[str] = None
    new_wos: Optional[str] = None
    new_pmid: Optional[str] = None

    # --- Scopus-tier identifiers ---
    existing_scopus: Optional[str] = None
    csl_scopus: Optional[str] = None
    new_scopus: Optional[str] = None

    # --- Starter lookup state ---
    api_doc_type: Optional[str] = None
    skip_pmid_lookup: bool = False

    # --- Metadata (Expanded / Scopus tiers) ---
    # Abstract: None = not checked; "" = confirmed absent; str = value
    existing_abstractEN: Optional[str] = None
    new_abstractEN: Optional[str] = None
    # Keywords: same sentinel convention
    existing_keywordsEN: Optional[str] = None
    new_keywordsEN: Optional[str] = None        # semicolon-separated string
    # Pages / collation / article number
    existing_collation: Optional[str] = None    # "begin-end" or None
    existing_articleNo: Optional[str] = None
    new_collation: Optional[str] = None         # "begin-end" page range
    new_articleNo: Optional[str] = None         # electronic article number
    # Vol / issue (journalissue level — only filled if missing)
    existing_vol: Optional[str] = None
    existing_issue: Optional[str] = None
    new_vol: Optional[str] = None
    new_issue: Optional[str] = None
    # WoS categories (free fields)
    new_wos_categories: Optional[list] = None       # traditional ascatype
    new_research_areas: Optional[list] = None       # extended ascatype
    new_keywords_plus: Optional[list] = None
    # Funding (structured)
    new_fund_agencies: Optional[list] = None
    new_fund_grant_ids: Optional[list] = None
    new_fund_text: Optional[str] = None

    # License (free Crossref/Unpaywall tier) — OMEGA ``licence_type`` terms.
    # existing_license / new_license hold OMEGA systemNames (CC_BY, CC_BY_NC,
    # otherOpenLicence, ...); new_license is only set when it differs from
    # what PSIR already carries (match = skip, mismatch = overwrite).
    existing_license: Optional[str] = None
    existing_license_url: Optional[str] = None   # legacy userfield only
    new_license: Optional[str] = None
    new_license_url: Optional[str] = None        # audit trail only
    license_source: Optional[str] = None    # crossref | unpaywall | crossref+unpaywall
    # Journal identity extracted from <journalissue><journalseries>.
    journal_title: Optional[str] = None
    journal_issn: Optional[str] = None
    journal_eissn: Optional[str] = None
    journal_sherpa_id: Optional[str] = None
    journal_sherpa_id_raw: Optional[str] = None
    # Licence audit: article facts and journal policy stay separate.
    article_license: Optional[dict] = None
    journal_license_policy: Optional[dict] = None
    license_effective: Optional[str] = None
    license_status: Optional[str] = None
    license_policy_conflict: bool = False
    license_conflict_details: Optional[dict] = None
    license_reconciliation: Optional[dict] = None

    # Publication type (OMEGA ``publication_type`` terms).
    # existing_publication_type / new_publication_type hold OMEGA
    # systemNames.  new_publication_type is only set when the existing block
    # has to be inserted or rewritten, so canonical records stay untouched.
    existing_publication_type: Optional[str] = None
    existing_publication_type_name_en: Optional[str] = None
    existing_publication_type_present: bool = False
    existing_publication_type_correct: bool = False
    new_publication_type: Optional[str] = None
    publication_type_source: Optional[str] = None
    # Raw classifications fetched from the metadata sources (audit only).
    existing_openalex: Optional[str] = None
    pubmed_types: Optional[list] = None
    wos_types: Optional[list] = None
    scopus_types: Optional[list] = None
    openalex_types: Optional[list] = None

    # Bookkeeping
    already_enriched: bool = False                # prior-run detection flag
    actions: list = field(default_factory=list)
    api_calls: int = 0
    notes: list = field(default_factory=list)

    # --- Computed helpers ---
    def needs_wos(self) -> bool:
        return not self.existing_wos and not self.new_wos

    def needs_pmid(self) -> bool:
        if self.skip_pmid_lookup:
            return False
        return not self.existing_pmid and not self.new_pmid

    def needs_scopus(self) -> bool:
        return not self.existing_scopus and not self.new_scopus

    def has_known_wos(self) -> Optional[str]:
        return self.existing_wos or self.new_wos

    def was_enriched(self) -> bool:
        return bool(
            self.new_wos
            or self.new_pmid
            or self.new_scopus
            or self.new_abstractEN
            or self.new_keywordsEN
            or self.new_collation
            or self.new_articleNo
            or self.new_vol
            or self.new_issue
            or self.new_wos_categories
            or self.new_research_areas
            or self.new_keywords_plus
            or self.new_fund_agencies
            or self.new_license
            or self.new_publication_type
        )

    def eligible_for_expanded(self) -> bool:
        """True if the article has a WoS UT that the Expanded API can handle."""
        uid = self.has_known_wos()
        if not uid:
            return False
        prefix = uid.split(":")[0].upper() if ":" in uid else "WOS"
        return prefix not in _EXPANDED_UID_UNSUPPORTED


# ---------------------------------------------------------------------------
# XML reading
# ---------------------------------------------------------------------------
def parse_existing_extids(article) -> dict:
    """Return {systemName: value} for all <extid> direct children."""
    found = {}
    for ex in article.findall("extid"):
        sn = ex.find(".//systemName")
        v = ex.find("value")
        if sn is not None and sn.text and v is not None and v.text:
            found[sn.text.strip()] = v.text.strip()
    return found


def _iter_free_fields(article):
    """Yield (key, value) for every free-key field on the article.

    PSIR persists the tool's custom ``wos_*`` fields inconsistently: some
    records carry them as bare ``<userfield>`` elements, others as
    namespaced ``<ns2:field>`` elements (and some carry both).  All three
    spellings are scanned so prior enrichment is detected regardless of how
    the record was last stored.
    """
    candidates = (
        list(article.findall("userfield"))
        + list(article.findall(f"{{{NS_URI}}}field"))
        + list(article.findall("field"))
    )
    for f in candidates:
        k = f.find("key")
        if k is None or not k.text:
            continue
        v = f.find("value")
        key = k.text.strip()
        val = (v.text or "").strip() if v is not None else ""
        yield key, val


def _extract_wos_ut_from_text(text: str) -> Optional[str]:
    """Extract a WoS-style UT from free text."""
    if not isinstance(text, str):
        return None
    direct = norm_wos_ut(text)
    if direct:
        return direct
    m = re.search(
        r"\b(?:Web\s+of\s+Science\s+ID|WoS\s+ID|UT)\s*:\s*([A-Za-z]+:[A-Za-z0-9_.-]+)",
        text,
        flags=re.IGNORECASE,
    )
    if not m:
        return None
    return norm_wos_ut(m.group(1))


def _extract_scopus_id_from_text(text: str) -> Optional[str]:
    """Extract a Scopus document id from free text.

    Only unambiguous patterns are accepted:
        * a full EID:         2-s2.0-85028623301
        * an explicit label:  "Scopus ID: 21100775663", "SCOPUS_ID:105028165798"

    Bare digit strings are deliberately NOT accepted — they are routinely
    confused with WoS accession numbers and PubMed IDs.
    """
    if not isinstance(text, str) or not text:
        return None
    m = re.search(r"2-s2\.0-(\d+)", text)
    if m:
        return m.group(1)
    m = re.search(
        r"\bScopus[\s_-]*ID\s*:\s*(?:2-s2\.0-)?(\d{8,})",
        text,
        flags=re.IGNORECASE,
    )
    if m:
        return m.group(1)
    return None


def parse_csl_wos(article) -> Optional[str]:
    """Extract publication WoS ID from CSL JSON."""
    for f in article.findall(f"{{{NS_URI}}}field", NS):
        k = f.find("key")
        v = f.find("value")
        if k is None or k.text != "csl" or v is None or not v.text:
            continue
        try:
            d = json.loads(v.text)
        except json.JSONDecodeError:
            continue
        for key in ("id", "note", "annote"):
            found = _extract_wos_ut_from_text(d.get(key, ""))
            if found:
                return found
    return None


def parse_csl_pmid(article) -> Optional[str]:
    """Extract PubMed ID from csl JSON if present."""
    for f in article.findall(f"{{{NS_URI}}}field"):
        k = f.find("key")
        v = f.find("value")
        if k is None or k.text != "csl" or v is None or not v.text:
            continue
        try:
            d = json.loads(v.text)
        except json.JSONDecodeError:
            continue
        pmid = d.get("PMID") or d.get("pmid")
        if pmid:
            return norm_pmid(pmid)
    return None


def parse_csl_scopus(article) -> Optional[str]:
    """Extract a Scopus document id from the CSL JSON blob, if present.

    Checks the ``URL`` field for a scopus.com record/publications link and
    ``id`` / ``note`` / ``annote`` for explicitly labelled Scopus IDs.
    Bare numbers are deliberately ignored so that WoS accession numbers
    (e.g. ``id: "WOS:001855667600001"``) are never mistaken for Scopus IDs.
    """
    for f in article.findall(f"{{{NS_URI}}}field"):
        k = f.find("key")
        v = f.find("value")
        if k is None or k.text != "csl" or v is None or not v.text:
            continue
        try:
            d = json.loads(v.text)
        except json.JSONDecodeError:
            continue
        # 1. Scopus URL, e.g.
        #    https://www.scopus.com/record/display.uri?eid=2-s2.0-850...
        #    https://www.scopus.com/pages/publications/21100775663
        url = d.get("URL", "")
        if isinstance(url, str) and "scopus.com" in url.lower():
            m_eid = re.search(r"2-s2\.0-(\d+)", url)
            if m_eid:
                return m_eid.group(1)
            m_num = re.search(r"/publications/(\d{8,})", url)
            if m_num:
                return m_num.group(1)
        # 2. Explicitly labelled ids in id / note / annote
        for key in ("id", "note", "annote"):
            found = _extract_scopus_id_from_text(d.get(key, ""))
            if found:
                return found
    return None


def survey_article(article) -> ArticleState:
    """Build an ArticleState from a parsed ``<ns2:article>`` element."""
    s = ArticleState()

    pid = article.find("id")
    s.psir_id = pid.text.strip() if pid is not None and pid.text else ""
    t = article.find("title")
    s.title = (t.text or "").strip() if t is not None else ""
    d = article.find("doi")
    s.doi = norm_doi(d.text) if d is not None and d.text else None

    # Extids on the article (tolerate legacy uppercase-D "ScopusID" spelling)
    extids = parse_existing_extids(article)
    s.existing_wos = norm_wos_ut(extids.get("WoSId"))
    s.existing_pmid = norm_pmid(extids.get("PubMedID"))
    s.existing_scopus = norm_scopus_id(
        extids.get("ScopusId") or extids.get("ScopusID")
    )
    s.existing_openalex = norm_openalex_id(
        extids.get("OpenAlexId") or extids.get("OpenAlexID")
    )

    # csl
    s.csl_wos = parse_csl_wos(article)
    if not s.existing_pmid:
        s.existing_pmid = parse_csl_pmid(article)
    if not s.existing_scopus:
        s.csl_scopus = parse_csl_scopus(article)

    # Obligatory metadata presence checks
    ab = article.find("abstractEN")
    s.existing_abstractEN = (ab.text or "").strip() if ab is not None else None
    kw = article.find("keywordsEN")
    s.existing_keywordsEN = (kw.text or "").strip() if kw is not None else None
    col = article.find("collation")
    s.existing_collation = (col.text or "").strip() if col is not None else None
    ano = article.find("articleNo")
    s.existing_articleNo = (ano.text or "").strip() if ano is not None else None

    # Vol / issue live on the <journalissue> child
    ji = article.find(f"{{{NS_URI}}}journalissue")
    if ji is not None:
        vol_el = ji.find("vol")
        no_el = ji.find("no")
        s.existing_vol = vol_el.text.strip() if vol_el is not None and vol_el.text else None
        s.existing_issue = no_el.text.strip() if no_el is not None and no_el.text else None
        idate = ji.find("issueDate")
        if idate is not None and (idate.text or "").strip():
            s.pub_year = idate.text.strip()

        # Journal identity lives on the nested <journalseries> record.
        js = ji.find("journalseries")
        if js is None:
            js = ji.find(f"{{{NS_URI}}}journalseries")
        if js is not None:
            for tag in ("fullNameEN", "fullName", "shortName"):
                title_el = js.find(tag)
                if title_el is not None and (title_el.text or "").strip():
                    s.journal_title = title_el.text.strip()
                    break
            issn_el = js.find("issn")
            eissn_el = js.find("eissn")
            s.journal_issn = norm_issn(issn_el.text if issn_el is not None else None)
            s.journal_eissn = norm_issn(
                eissn_el.text if eissn_el is not None else None
            )
            nested_extids = parse_existing_extids(js)
            sherpa_raw = nested_extids.get("SHERPA_ID")
            s.journal_sherpa_id_raw = sherpa_raw
            s.journal_sherpa_id = norm_sherpa_id(sherpa_raw)

    # Book chapter? (the article carries a nested <ns2:book> parent record)
    book = article.find(f"{{{NS_URI}}}book")
    s.is_book = book is not None
    if not s.pub_year and book is not None:
        idate = book.find("issueDate")
        if idate is not None and (idate.text or "").strip():
            s.pub_year = idate.text.strip()

    # Author surnames — article-level authors only (direct children), so
    # the parent book's contributors are not picked up.  The Latin
    # transliteration is preferred because that is what Scopus indexes.
    author_els = (
        article.findall(f"{{{NS_URI}}}author")
        + article.findall("author")
        + article.findall(f"{{{NS_URI}}}otherAuthor")
        + article.findall("otherAuthor")
    )
    for a in author_els:
        sn_text = ""
        for tag in ("surnameTransliteration", "surname"):
            el = a.find(tag)
            if el is None:
                el = a.find(f"{{{NS_URI}}}{tag}")
            if el is not None and (el.text or "").strip():
                sn_text = el.text.strip()
                break
        if sn_text and sn_text not in s.author_surnames:
            s.author_surnames.append(sn_text)

    # --- Prior-enrichment detection ------------------------------------
    # The Expanded tier writes a family of "wos_*" free fields.  If any of
    # them is already present (in any of the three element spellings) the
    # record has been through this pipeline before, so it is flagged and
    # excluded from re-enrichment.  Matching on the "wos_" prefix covers all
    # naming variants (wos_fund_text / wos_funding_text, wos_editions, ...).
    for key, val in _iter_free_fields(article):
        if val and key.startswith("wos_"):
            s.already_enriched = True
            break

    # Existing OMEGA licence term (<ns2:licence><type><systemName>), if any.
    lic_el = article.find(f"{{{NS_URI}}}licence")
    if lic_el is not None:
        type_el = lic_el.find("type")
        sn_el = type_el.find("systemName") if type_el is not None else None
        if sn_el is not None and sn_el.text and sn_el.text.strip():
            s.existing_license = sn_el.text.strip()

    # Legacy fallback: a ``license`` userfield written by an earlier tool
    # version — normalised to an OMEGA systemName where recognisable.
    if not s.existing_license:
        for key, val in _iter_free_fields(article):
            if key == "license" and val:
                if val in LICENCE_SLUG_BY_SYSTEM_NAME:
                    s.existing_license = val
                elif val in LICENCE_TERMS:
                    s.existing_license = LICENCE_TERMS[val]["system_name"]
                else:
                    s.existing_license = val
                break
    if not s.existing_license_url:
        for key, val in _iter_free_fields(article):
            if key == "license_url" and val:
                s.existing_license_url = val
                break

    # Existing OMEGA publication type: the ``<publicationType>`` element is
    # itself the term block (there is no nested ``<type>``).
    pt_el = article.find("publicationType")
    if pt_el is not None:
        s.existing_publication_type_present = True
        sn_el = pt_el.find("systemName")
        if sn_el is not None and sn_el.text and sn_el.text.strip():
            s.existing_publication_type = sn_el.text.strip()
        name_en_el = pt_el.find("nameEN")
        if name_en_el is not None and name_en_el.text is not None:
            s.existing_publication_type_name_en = name_en_el.text.strip()
        s.existing_publication_type_correct = publication_type_is_canonical(
            pt_el, s.existing_publication_type
        )

    return s


# ---------------------------------------------------------------------------
# XML writing — extids (Starter & Scopus tiers)
# ---------------------------------------------------------------------------
def _build_extid_element(system_name: str, value: str) -> etree._Element:
    """Build a new ``<extid type="termfield">`` element matching PSIR structure."""
    cfg = EXTID_DEFINITIONS[system_name]
    extid = etree.Element("extid", type="termfield")
    etree.SubElement(extid, "id").text = gen_local_uuid()
    etree.SubElement(extid, "owner").text = AFFILIATION_OWNER.lower() + "@mu-varna.bg"
    etree.SubElement(extid, "affiliationowner").text = AFFILIATION_OWNER

    idtype = etree.SubElement(extid, "idtype", type="term")
    etree.SubElement(idtype, "id").text = cfg["idtype_uuid"]
    etree.SubElement(idtype, "owner").text = "system"
    etree.SubElement(idtype, "affiliationowner").text = AFFILIATION_OWNER

    termtype = etree.SubElement(idtype, f"{{{NS_URI}}}termtype", type="termtype")
    etree.SubElement(termtype, "id").text = EXTERNAL_ID_TERMTYPE_UUID
    etree.SubElement(termtype, "owner").text = "system"
    etree.SubElement(termtype, "affiliationowner").text = AFFILIATION_OWNER
    etree.SubElement(termtype, "code").text = "external_id"
    etree.SubElement(termtype, "name").text = "External id"
    etree.SubElement(termtype, "nonRepeatableByDefault").text = "false"

    etree.SubElement(idtype, "systemName").text = system_name
    etree.SubElement(idtype, "namePL").text = cfg["name_pl"]
    etree.SubElement(idtype, "nameEN").text = cfg["name_en"]
    etree.SubElement(idtype, "priority").text = cfg["priority"]
    etree.SubElement(idtype, "notActive").text = "false"

    etree.SubElement(extid, "value").text = value
    return extid


def _update_extids_on_article(article, state: ArticleState) -> None:
    """Add new_wos / new_scopus / new_pmid extid elements to article in-place."""
    if not state.new_wos and not state.new_pmid and not state.new_scopus:
        return

    existing_extid_els = {}
    last_extid_idx = -1
    children = list(article)
    for i, child in enumerate(children):
        if child.tag == "extid":
            last_extid_idx = i
            sn = child.find(".//systemName")
            if sn is not None and sn.text:
                existing_extid_els[sn.text] = child

    if last_extid_idx >= 0:
        insert_after = last_extid_idx
    else:
        # Last tag found wins — ordered weakest→strongest so the new extid
        # lands right after the owner block, like in native PSIR exports.
        anchor_tags = ["id", "owner", "affiliationowner", "verifier"]
        insert_after = 0
        for tag in anchor_tags:
            for i, child in enumerate(children):
                if child.tag == tag:
                    insert_after = i
                    break

    to_insert = []
    if state.new_wos:
        if "WoSId" in existing_extid_els:
            v = existing_extid_els["WoSId"].find("value")
            if v is not None:
                v.text = state.new_wos
        else:
            to_insert.append(_build_extid_element("WoSId", state.new_wos))

    if state.new_scopus:
        # Accept legacy uppercase-D spelling if present, and normalise it.
        target_el = existing_extid_els.get("ScopusId") or existing_extid_els.get("ScopusID")
        if target_el is not None:
            v = target_el.find("value")
            if v is not None:
                v.text = state.new_scopus
            sn = target_el.find(".//systemName")
            if sn is not None and sn.text == "ScopusID":
                sn.text = "ScopusId"
                name_en = target_el.find(".//nameEN")
                if name_en is not None:
                    name_en.text = EXTID_DEFINITIONS["ScopusId"]["name_en"]
        else:
            to_insert.append(_build_extid_element("ScopusId", state.new_scopus))

    if state.new_pmid:
        if "PubMedID" in existing_extid_els:
            v = existing_extid_els["PubMedID"].find("value")
            if v is not None:
                v.text = state.new_pmid
        else:
            to_insert.append(_build_extid_element("PubMedID", state.new_pmid))

    for offset, el in enumerate(to_insert):
        article.insert(insert_after + 1 + offset, el)


# ---------------------------------------------------------------------------
# XML writing — obligatory metadata (Expanded / Scopus tiers)
# ---------------------------------------------------------------------------
def _set_or_create_text_element(article, tag: str, value: str) -> None:
    """Set text on an existing element, or create it as a direct child.

    New elements are inserted following the canonical PSIR field order
    (doi → articleNo → collation → abstractEN → keywordsEN) so the patch
    XML matches the layout of a native PSIR export.
    """
    el = article.find(tag)
    if el is not None:
        el.text = value
        return
    new_el = etree.Element(tag)
    new_el.text = value
    if tag in _ARTICLE_FIELD_ORDER:
        idx = _ARTICLE_FIELD_ORDER.index(tag)
        anchor = None
        for prev_tag in _ARTICLE_FIELD_ORDER[:idx]:
            prev_el = article.find(prev_tag)
            if prev_el is not None:
                anchor = prev_el
        if anchor is not None:
            anchor.addnext(new_el)
            return
    article.append(new_el)


def _update_journalissue_field(article, tag: str, value: str) -> None:
    """Update vol/no inside ``<ns2:journalissue>``."""
    ji = article.find(f"{{{NS_URI}}}journalissue")
    if ji is None:
        return
    el = ji.find(tag)
    if el is not None:
        el.text = value
    else:
        etree.SubElement(ji, tag).text = value


def _build_userfield(article, key: str, value: str) -> etree._Element:
    """Build a ``<userfield type="field">`` element."""
    f = etree.Element("userfield", type="field")
    etree.SubElement(f, "id").text = gen_local_uuid()
    etree.SubElement(f, "owner").text = _article_owner(article)
    etree.SubElement(f, "affiliationowner").text = _article_affiliation_owner(article)
    etree.SubElement(f, "key").text = key
    etree.SubElement(f, "value").text = value
    return f


def _upsert_userfield(article, key: str, value: str) -> None:
    """Update existing userfield or append a new one."""
    for f in article.findall("userfield"):
        k = f.find("key")
        if k is not None and k.text == key:
            v = f.find("value")
            if v is not None:
                v.text = value
            return
    article.append(_build_userfield(article, key, value))


# ---------------------------------------------------------------------------
# XML writing — OMEGA licence block (Crossref/Unpaywall tier)
# ---------------------------------------------------------------------------
def _build_licence_termtype() -> etree._Element:
    """Build the shared ``licence_type`` termtype block."""
    tt = etree.Element(f"{{{NS_URI}}}termtype", type="termtype")
    etree.SubElement(tt, "id").text = LICENCE_TERMTYPE_UUID
    etree.SubElement(tt, "owner").text = "system"
    etree.SubElement(tt, "affiliationowner").text = AFFILIATION_OWNER
    etree.SubElement(tt, "code").text = "licence_type"
    etree.SubElement(tt, "name").text = "Typ licencji"
    etree.SubElement(tt, "nonRepeatableByDefault").text = "false"
    return tt


def _build_licence_parent_term(cfg: dict, parent_cfg: Optional[dict] = None) -> etree._Element:
    """Build one ``<ns2:term>`` node of the licence parent chain."""
    term = etree.Element(f"{{{NS_URI}}}term", type="term")
    etree.SubElement(term, "id").text = cfg["id"]
    etree.SubElement(term, "owner").text = "system"
    etree.SubElement(term, "affiliationowner").text = AFFILIATION_OWNER
    term.append(_build_licence_termtype())
    etree.SubElement(term, "systemName").text = cfg["system_name"]
    etree.SubElement(term, "namePL").text = cfg["name_pl"]
    etree.SubElement(term, "nameEN").text = cfg["name_en"]
    if parent_cfg is not None:
        term.append(_build_licence_parent_term(parent_cfg))
    etree.SubElement(term, "notActive").text = "false"
    return term


def _build_licence_type(slug: str) -> etree._Element:
    """Build the ``<type type="term">`` subtree for a licence slug."""
    cfg = LICENCE_TERMS[slug]
    t = etree.Element("type", type="term")
    etree.SubElement(t, "id").text = cfg["id"]
    etree.SubElement(t, "owner").text = "system"
    etree.SubElement(t, "affiliationowner").text = AFFILIATION_OWNER
    t.append(_build_licence_termtype())
    etree.SubElement(t, "systemName").text = cfg["system_name"]
    etree.SubElement(t, "namePL").text = cfg["name_pl"]
    etree.SubElement(t, "nameEN").text = cfg["name_en"]
    if cfg.get("acronym"):
        etree.SubElement(t, "accronymPL").text = cfg["acronym"]
        etree.SubElement(t, "accronymEN").text = cfg["acronym"]
    if cfg["parent"] == "cc":
        t.append(_build_licence_parent_term(_LICENCE_PARENT_CC, _LICENCE_PARENT_OA))
    else:
        t.append(_build_licence_parent_term(_LICENCE_PARENT_OA))
    etree.SubElement(t, "notActive").text = "false"
    return t


def _build_licence_element(article, slug: str) -> etree._Element:
    """Build a full ``<ns2:licence>`` block matching native PSIR exports."""
    lic = etree.Element(f"{{{NS_URI}}}licence", type="licence")
    etree.SubElement(lic, "id").text = gen_local_uuid()
    etree.SubElement(lic, "owner").text = _article_owner(article)
    etree.SubElement(lic, "affiliationowner").text = _article_affiliation_owner(article)
    etree.SubElement(lic, "accessMode").text = "OPEN_JOURNAL"
    etree.SubElement(lic, "documentVersion").text = "FINAL_PUBLISHED"
    lic.append(_build_licence_type(slug))
    etree.SubElement(lic, "releaseTime").text = "AT_PUBLICATION"
    maf = etree.SubElement(lic, "monthsAfterPublication")
    maf.set("{http://www.w3.org/2001/XMLSchema-instance}nil", "true")
    return lic


def _apply_licence(article, state: ArticleState) -> None:
    """Write ``state.new_license`` (OMEGA systemName) into the article.

    Creates a new ``<ns2:licence>`` block (after ``<classified>``, before
    ``<fees>``, like native exports) or replaces the ``<type>`` term of the
    existing block, preserving its id/owner/access fields.
    """
    if not state.new_license:
        return
    slug = LICENCE_SLUG_BY_SYSTEM_NAME.get(state.new_license)
    if slug is None or slug not in LICENCE_TERMS:
        return

    lic = article.find(f"{{{NS_URI}}}licence")
    if lic is not None:
        old_type = lic.find("type")
        new_type = _build_licence_type(slug)
        if old_type is not None:
            idx = list(lic).index(old_type)
            lic.remove(old_type)
            lic.insert(idx, new_type)
        else:
            lic.append(new_type)
        return

    new_lic = _build_licence_element(article, slug)
    classified = article.find("classified")
    if classified is not None:
        classified.addnext(new_lic)
        return
    fees = article.find("fees")
    if fees is not None:
        fees.addprevious(new_lic)
        return
    article.append(new_lic)


def _build_publication_type_termtype() -> etree._Element:
    """Build the shared, namespaced ``<ns2:termtype>`` for publication types."""
    tt = etree.Element(f"{{{NS_URI}}}termtype", type="termtype")
    etree.SubElement(tt, "id").text = PUBLICATION_TYPE_TERMTYPE["id"]
    etree.SubElement(tt, "owner").text = PUBLICATION_TYPE_TERMTYPE["owner"]
    etree.SubElement(tt, "affiliationowner").text = PUBLICATION_TYPE_TERMTYPE["affiliationowner"]
    etree.SubElement(tt, "code").text = PUBLICATION_TYPE_TERMTYPE["code"]
    etree.SubElement(tt, "name").text = PUBLICATION_TYPE_TERMTYPE["name"]
    etree.SubElement(tt, "nonRepeatableByDefault").text = (
        PUBLICATION_TYPE_TERMTYPE["nonRepeatableByDefault"]
    )
    return tt


def _build_publication_type(system_name: str) -> etree._Element:
    """Build one complete ``<publicationType type="term">`` term block."""
    cfg = PUBLICATION_TYPES[system_name]
    pt = etree.Element("publicationType", type="term")
    etree.SubElement(pt, "id").text = cfg["id"]
    etree.SubElement(pt, "owner").text = cfg["owner"]
    etree.SubElement(pt, "affiliationowner").text = cfg["affiliationowner"]
    pt.append(_build_publication_type_termtype())
    etree.SubElement(pt, "systemName").text = system_name
    etree.SubElement(pt, "namePL").text = cfg["name_pl"]
    etree.SubElement(pt, "nameEN").text = cfg["name_en"]
    if cfg.get("additional_category"):
        etree.SubElement(pt, "additionalCategory").text = cfg["additional_category"]
    etree.SubElement(pt, "notActive").text = "false"
    return pt


def _apply_publication_type(article, state: ArticleState) -> None:
    """Insert or rewrite the article's publication-type term block.

    Native PSIR order places ``<publicationType>`` after ``<extid>`` entries
    and before ``<inPress>``.  Existing blocks are replaced in place; their
    surrounding whitespace is preserved so the export stays readable.
    """
    if not state.new_publication_type:
        return
    system_name = state.new_publication_type
    if system_name not in PUBLICATION_TYPES:
        return

    new_pt = _build_publication_type(system_name)
    old_pt = article.find("publicationType")
    if old_pt is not None:
        new_pt.tail = old_pt.tail
        article.replace(old_pt, new_pt)
        return

    anchor = None
    for tag in (
        "inPress",
        "noEvaluation",
        "meetsPlanSRequirements",
        "score",
        "rulesetName",
        "indicator",
    ):
        anchor = article.find(tag)
        if anchor is not None:
            break

    if anchor is not None:
        # Reuse the whitespace that currently separates the previous sibling
        # from the anchor for the gap between the new block and the anchor.
        prev = anchor.getprevious()
        new_pt.tail = prev.tail if prev is not None else anchor.tail
        anchor.addprevious(new_pt)
        return

    # No known anchor: append after the extids, using a newline so the new
    # block does not jam against the preceding element.
    new_pt.tail = "\n    "
    article.append(new_pt)


def inject_expanded_metadata(article, state: ArticleState) -> None:
    """Apply the state's new metadata, licence and publication-type blocks."""
    # --- Abstract ---
    if state.new_abstractEN:
        _set_or_create_text_element(article, "abstractEN", state.new_abstractEN)

    # --- Author keywords ---
    if state.new_keywordsEN:
        _set_or_create_text_element(article, "keywordsEN", state.new_keywordsEN)

    # --- Collation (pages) ---
    if state.new_collation:
        _set_or_create_text_element(article, "collation", state.new_collation)

    # --- Article number (write whenever available) ---
    # Some records include both a page-like collation and an article number;
    # write articleNo whenever the API supplies one so target imports include it.
    if state.new_articleNo:
        _set_or_create_text_element(article, "articleNo", state.new_articleNo)

    # --- Vol / issue on journalissue ---
    if state.new_vol:
        _update_journalissue_field(article, "vol", state.new_vol)
    if state.new_issue:
        _update_journalissue_field(article, "no", state.new_issue)

    # --- WoS subject categories (traditional) ---
    if state.new_wos_categories:
        _upsert_userfield(
            article,
            "wos_categories",
            " | ".join(state.new_wos_categories),
        )

    # --- Research areas (extended ascatype) ---
    if state.new_research_areas:
        _upsert_userfield(
            article,
            "wos_research_areas",
            " | ".join(state.new_research_areas),
        )

    # --- KeyWords Plus ---
    if state.new_keywords_plus:
        _upsert_userfield(
            article,
            "wos_keywords_plus",
            " | ".join(state.new_keywords_plus),
        )

    # --- Funding (structured) ---
    if state.new_fund_agencies:
        _upsert_userfield(
            article,
            "wos_grant_agencies",
            " | ".join(state.new_fund_agencies),
        )
    if state.new_fund_grant_ids:
        _upsert_userfield(
            article,
            "wos_grant_ids",
            " | ".join(state.new_fund_grant_ids),
        )
    if state.new_fund_text:
        _upsert_userfield(article, "wos_fund_text", state.new_fund_text)

    # --- License (Crossref/Unpaywall tier) — OMEGA licence term block ---
    _apply_licence(article, state)

    # --- Publication type (OMEGA publication_type term block) ---
    _apply_publication_type(article, state)


# ---------------------------------------------------------------------------
# XML output — full collection
# ---------------------------------------------------------------------------
def build_full_output_xml(
    input_tree: etree._ElementTree,
    states: list,
    input_label: str = "input.xml",
) -> tuple[etree._ElementTree, int]:
    """Return a new <collection> containing only articles with new enrichment values.

    Each included article is a deep copy of the original with new extid
    blocks and metadata fields inserted in-place.  Omitted articles may be
    unchanged, unresolved, or skipped; omission does not prove completeness.
    The audit CSV still contains every input article.

    Membership is based on newly applied values recorded by
    :meth:`ArticleState.was_enriched`, not merely on an attempted action.

    Returns (tree, n_enriched).
    """
    from io import BytesIO

    # Deep-copy the whole input tree so we can mutate freely
    buf = BytesIO()
    input_tree.write(buf, xml_declaration=True, encoding="UTF-8")
    buf.seek(0)
    parser = etree.XMLParser(remove_blank_text=False)
    full_tree = etree.parse(buf, parser)
    full_root = full_tree.getroot()

    all_articles = full_root.findall(f"{{{NS_URI}}}article")
    if len(all_articles) != len(states):
        raise ValueError(
            f"Article count mismatch: tree has {len(all_articles)}, "
            f"states has {len(states)}"
        )

    n_enriched = 0
    for article, state in zip(all_articles, states):
        if state.was_enriched():
            _update_extids_on_article(article, state)
            inject_expanded_metadata(article, state)
            n_enriched += 1

    out_root = etree.Element("collection", nsmap=full_root.nsmap)
    for article, state in zip(all_articles, states):
        if state.was_enriched():
            out_root.append(deepcopy(article))

    return etree.ElementTree(out_root), n_enriched