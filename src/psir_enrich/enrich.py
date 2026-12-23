"""Reusable enrichment pipeline — Starter, Scopus, Expanded, licence and type tiers.

Both the CLI and the Streamlit app call run_enrichment().  The output XML
is a <collection> containing only articles with at least one new enrichment
value.  It is intended for selective import into PSIR using the supplied XSL
stylesheet; omitted records remain in the audit CSV.

Enrichment ladder
    Tier 0   csl-WoS promotion        free, no API call
    Tier S1  Starter DOI lookup       fills WoSId + PubMedID
    Tier S2  Starter UID lookup       fills PubMedID if UT known
    Tier SC  Scopus lookup            fills ScopusId, PubMedID, articleNo,
                                      abstract, keywords (only when missing)
    Tier X   Expanded full record     fills abstract, keywords, pages/collation,
                                      articleNo, vol, issue, categories, research
                                      areas, KeyWords Plus, funding, …
    Tier L   License lookup           resolves the effective OMEGA licence
                                      from article-level Crossref/Unpaywall
                                      and journal-level allowlist/Jisc policy.
                                      Conflicts retain both facts and are
                                      audited; existing licences are overwritten
                                      and earlier runs backfilled.
    Tier P   Publication type         applies the WoS Meeting Abstract override,
                                      preserves an abstract confirmed by WoS,
                                      then uses PubMed, consolidated WoS/Scopus,
                                      specific OpenAlex types, an existing valid
                                      OMEGA type, and finally text cues.  WoS/
                                      Scopus metadata already fetched above is
                                      reused; no paid type-only lookup is added.
                                      Free PubMed/OpenAlex lookups are optional
                                      and require a contact email.  Runs for all
                                      records with type sources configured,
                                      including earlier runs' output.

Idempotency
    Records that already carry nonempty ``wos_*`` free fields written by a
    prior run are flagged ``already_enriched`` by survey_article() and paid
    identifier and metadata tiers are skipped.  The local/free licence and
    publication-type tiers still run so their OMEGA blocks can be backfilled;
    an already-enriched record enters the output XML only when a new value is
    actually applied to it.

Scopus title-search safety
    Title-only fallback lookups require at least one author surname and
    every candidate is validated (title similarity + author overlap +
    publication year) inside ScopusClient before acceptance.  A missing
    Scopus ID is always preferable to another publication's metadata.

Article number vs collation
    OMEGA-PSIR stores these as two separate fields:
        <collation>  — page range, e.g. "4-13"
        <articleNo>  — electronic article number, e.g. "1947" or "e70932"
    Both can be present simultaneously. Article numbers are sourced
    ONLY from the APIs — never derived from the DOI.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import wraps
from io import BytesIO
import json
import sqlite3
from typing import Callable, Optional

import pandas as pd
from lxml import etree

from psir_enrich.core import (
    NS_URI,
    ArticleState,
    LICENCE_TERMS,
    build_full_output_xml,
    is_meeting_abstract,
    survey_article,
    _STARTER_API_UID_UNSUPPORTED,
    norm_pmid,
)
from psir_enrich.wos_client import WosStarterClient
from psir_enrich.license_client import LicenseClient
from psir_enrich.license_cache import LicenseCache
from psir_enrich.license_policy import (
    JournalPolicyResolver,
    make_article_level,
    reconcile_licenses,
)
from psir_enrich.pubtype import (
    consolidate_wos_scopus,
    map_pubmed_types,
    publication_type_decided_by_wos,
    resolve_publication_type,
)
from psir_enrich.pubmed_client import PubMedClient
from psir_enrich.openalex_client import OpenAlexClient

# The expanded client is optional — only imported if an expanded_api_key
# is supplied, so the Starter-only path has no extra dependencies.
try:
    from psir_enrich.wos_expanded_client import WosExpandedClient
    _HAS_EXPANDED = True
except ImportError:
    _HAS_EXPANDED = False

# The Scopus client is optional in the same way.
try:
    from psir_enrich.scopus_client import ScopusClient
    _HAS_SCOPUS = True
except ImportError:
    _HAS_SCOPUS = False


ProgressCallback = Callable[[int, int, ArticleState], None]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _needs_article_no(state: ArticleState) -> bool:
    """True when the record has no article number.

    Deliberately NOT gated on collation — some records legitimately carry
    both a page range and an article number, so the article number is still
    fetched when missing even if collation is present.
    """
    return (
        not state.existing_articleNo
        and not state.new_articleNo
    )


_SOURCE_TYPE_SENTINELS = {"pubmed/medline", "pubmed", "medline"}


def _capture_doc_types(state: ArticleState, attr: str, result: dict) -> None:
    """Merge fetched document types into an audit field on ``state``.

    Clients return the full list under ``doc_types``.  Older Starter responses
    only expose the first value as ``doc_type``; both shapes are accepted.
    The synthetic ``PubMed/MEDLINE`` Starter placeholder is not a real WoS
    document type and is dropped here (it remains on ``state.api_doc_type``).
    """
    if not isinstance(result, dict):
        return
    raw = result.get("doc_types")
    if raw is None and result.get("doc_type"):
        raw = [result.get("doc_type")]
    if raw is None:
        return
    if isinstance(raw, str):
        raw = [raw]

    merged = list(getattr(state, attr) or [])
    seen = {str(item).strip().lower() for item in merged}
    for item in raw:
        if item is None:
            continue
        text = str(item).strip()
        if not text or text.lower() in _SOURCE_TYPE_SENTINELS:
            continue
        key = text.lower()
        if key not in seen:
            merged.append(text)
            seen.add(key)
    setattr(state, attr, merged)


def _fetch_pubmed_publication_types(
    state: ArticleState,
    client: Optional[PubMedClient],
) -> None:
    """Fetch PubMed ``PublicationType`` values once per record.

    PubMed is the authoritative source for publication type.  The lookup is
    made with the existing PMID when available, otherwise by DOI.  Failures
    are recorded as notes and simply let resolution fall through to the other
    sources; they never block the output XML.
    """
    if client is None or state.pubmed_types is not None:
        return

    pmid = state.existing_pmid or state.new_pmid
    if pmid:
        result = client.lookup_by_pmid(pmid)
    elif state.doi:
        result = client.lookup_by_doi(state.doi)
    else:
        return

    if "_error" in result:
        state.notes.append(f"PubMed publication type: {result['_error']}")
        return
    state.pubmed_types = list(result.get("pub_types") or [])


def _fetch_openalex_publication_types(
    state: ArticleState,
    client: Optional[OpenAlexClient],
) -> None:
    """Fetch the top-level OpenAlex work type once per record.

    Only an existing work-level ``OpenAlexId`` or the article DOI is used;
    title searches are deliberately not performed.  Generic ``article`` is
    kept for the audit trail and ignored by the resolver.
    """
    if client is None or state.openalex_types is not None:
        return

    if state.existing_openalex:
        result = client.lookup_by_openalex_id(state.existing_openalex)
    elif state.doi:
        result = client.lookup_by_doi(state.doi)
    else:
        return

    if "_error" in result:
        state.notes.append(f"OpenAlex publication type: {result['_error']}")
        return
    state.openalex_types = list(result.get("types") or [])


def _has_pre_openalex_type(state: ArticleState) -> bool:
    """Return True when PubMed or consolidated WoS/Scopus already decides.

    OpenAlex is a supplemental fallback.  Skipping it once a higher-precedence
    source has supplied a recognized type avoids spending the free daily
    OpenAlex budget on records that cannot change.  Existing PSIR types are
    deliberately not considered here: old auto-defaults may mask a review.
    """
    if map_pubmed_types(state.pubmed_types):
        return True
    target, _source = consolidate_wos_scopus(state.wos_types, state.scopus_types)
    return bool(target)


# ---------------------------------------------------------------------------
# Starter-tier enrichment (Tier 0 / S1 / S2)
# ---------------------------------------------------------------------------
def enrich_one(
    state: ArticleState,
    client: Optional[WosStarterClient],
    skip_meeting_abstracts: bool = True,
) -> None:
    """Run the Starter enrichment ladder on one ArticleState in place.

    Tier 0:  csl-WoS promotion (free, no API).
    Tier S1: Clarivate /documents?q=DO=<doi> (DOI lookup).
    Tier S2: Clarivate /documents/{uid} (UID lookup, PMID fallback).
    """
    # Tier 0 — csl-WoS
    if state.needs_wos() and state.csl_wos:
        state.new_wos = state.csl_wos
        state.actions.append("csl_wos_id")

    if client is None:
        if state.needs_wos() or state.needs_pmid():
            state.notes.append("api skipped (no client)")
        return

    if not state.needs_wos() and not state.needs_pmid():
        return

    # Tier S1 — DOI lookup
    if state.doi and (state.needs_wos() or state.needs_pmid()):
        result = client.lookup_by_doi(state.doi)
        state.api_calls += 1
        if "_error" in result:
            state.notes.append(f"DOI lookup: {result['_error']}")
        else:
            _capture_doc_types(state, "wos_types", result)
            dt = result.get("doc_type")
            if dt:
                state.api_doc_type = dt
                if skip_meeting_abstracts and is_meeting_abstract(dt):
                    state.skip_pmid_lookup = True
                    state.actions.append(f"skipped_pmid:{dt}")
            if state.needs_wos() and result.get("uid"):
                state.new_wos = result["uid"]
                state.actions.append("api_doi_lookup_wos")
            if state.needs_pmid() and result.get("pmid"):
                state.new_pmid = norm_pmid(result["pmid"])
                state.actions.append("api_doi_lookup_pmid")

    # Tier S2 — UID lookup
    known_uid = state.has_known_wos()
    if known_uid and state.needs_pmid():
        prefix = known_uid.split(":")[0].upper() if ":" in known_uid else "WOS"
        if prefix in _STARTER_API_UID_UNSUPPORTED:
            state.notes.append(
                f"UID lookup skipped for {prefix}: prefix not supported by Starter API"
            )
        else:
            result = client.lookup_by_uid(known_uid)
            state.api_calls += 1
            if "_error" in result:
                state.notes.append(f"UID lookup: {result['_error']}")
            else:
                _capture_doc_types(state, "wos_types", result)
                dt = result.get("doc_type")
                if dt and not state.api_doc_type:
                    state.api_doc_type = dt
                    if skip_meeting_abstracts and is_meeting_abstract(dt):
                        state.skip_pmid_lookup = True
                        state.actions.append(f"skipped_pmid:{dt}")
                        return
                if state.needs_pmid() and result.get("pmid"):
                    state.new_pmid = norm_pmid(result["pmid"])
                    state.actions.append("api_uid_lookup_pmid")


# ---------------------------------------------------------------------------
# Scopus-tier enrichment (Tier SC)
# ---------------------------------------------------------------------------
def enrich_one_scopus(
    state: ArticleState,
    client: Optional[ScopusClient],
) -> None:
    """Run the Scopus enrichment ladder on one ArticleState in place.

    Tier 0:  csl-Scopus promotion (free, no API).
    Tier SC1: Scopus Search API by DOI -> ScopusId, PubMedID, articleNo.
    Tier SC2: Scopus Search API by title (fallback when no DOI) — requires
              author surnames and validates every candidate.
    Tier SC3: Scopus Abstract Retrieval API -> abstract / keywords /
              PubMedID / articleNo, only for fields still missing.

    Article numbers are taken ONLY from the Scopus API response
    (prism:startingPage / prism:endingPage / prism:articleNumber or the
    FULL-view pagerange).  They are never derived from the DOI.
    """
    # Tier 0 — csl-Scopus promotion
    if state.needs_scopus() and state.csl_scopus:
        state.new_scopus = state.csl_scopus
        state.actions.append("csl_scopus_id")

    if client is None:
        if state.needs_scopus():
            state.notes.append("scopus api skipped (no client)")
        return

    needs_scopus_id = state.needs_scopus()
    needs_pmid = state.needs_pmid()
    needs_abstract = not state.existing_abstractEN and not state.new_abstractEN
    needs_keywords = not state.existing_keywordsEN and not state.new_keywordsEN
    needs_articleNo = _needs_article_no(state)

    # Nothing at all to do — skip any API call.
    if not (needs_scopus_id or needs_pmid or needs_abstract
            or needs_keywords or needs_articleNo):
        return

    scopus_id = state.existing_scopus or state.new_scopus

    # A Search API call is only useful if it can still return something new
    # (id, PMID or article number).  When only abstract/keywords are missing
    # and the Scopus id is already known, jump straight to the Abstract
    # Retrieval API and save search quota.
    needs_search = needs_scopus_id or needs_pmid or needs_articleNo

    # Tier SC1 — Search API by DOI (returns id + pmid + articleNo in one call)
    if state.doi and needs_search:
        result = client.lookup_by_doi(state.doi)
        state.api_calls += 1
        if "_error" in result:
            state.notes.append(f"Scopus DOI lookup: {result['_error']}")
        else:
            _capture_doc_types(state, "scopus_types", result)
            if needs_scopus_id and result.get("scopus_id"):
                state.new_scopus = result["scopus_id"]
                scopus_id = result["scopus_id"]
                state.actions.append("api_scopus_doi")
            if needs_pmid and result.get("pmid"):
                state.new_pmid = norm_pmid(result["pmid"])
                state.actions.append("api_scopus_doi_pmid")
            if needs_articleNo and result.get("articleNo"):
                state.new_articleNo = result["articleNo"]
                state.actions.append("api_scopus_doi_articleNo")
    elif state.title and needs_scopus_id:
        # Tier SC2 — fallback title search (only when we still need the id).
        # A bare TITLE() query on a generic title (e.g. "Burning mouth
        # syndrome") matches unrelated documents, so at least one author
        # surname is REQUIRED; candidates are additionally validated inside
        # the client (title similarity + author overlap + publication year)
        # before any of them is accepted.
        if not state.author_surnames:
            state.notes.append("Scopus title lookup skipped: no author to disambiguate")
        else:
            result = client.lookup_by_title(
                state.title,
                psir_authors=state.author_surnames,
                psir_year=state.pub_year,
            )
            state.api_calls += result.get("_calls", 1)
            if "_error" in result:
                state.notes.append(f"Scopus title lookup: {result['_error']}")
            elif result.get("scopus_id"):
                _capture_doc_types(state, "scopus_types", result)
                state.new_scopus = result["scopus_id"]
                scopus_id = result["scopus_id"]
                state.actions.append("api_scopus_title")
                if needs_pmid and result.get("pmid"):
                    state.new_pmid = norm_pmid(result["pmid"])
                    state.actions.append("api_scopus_title_pmid")
                if needs_articleNo and result.get("articleNo"):
                    state.new_articleNo = result["articleNo"]
                    state.actions.append("api_scopus_title_articleNo")
            else:
                state.notes.append("Scopus title lookup: no results")

    if not scopus_id:
        return

    # Tier SC3 — Abstract Retrieval for anything still missing
    needs_metadata = (
        (needs_abstract and not state.new_abstractEN)
        or (needs_keywords and not state.new_keywordsEN)
        or (needs_pmid and not state.new_pmid)
        or (needs_articleNo and not state.new_articleNo)
    )
    if not needs_metadata:
        return

    result = client.lookup_abstract(scopus_id)
    state.api_calls += 1
    if "_error" in result:
        state.notes.append(f"Scopus abstract lookup: {result['_error']}")
        return
    state.actions.append("api_scopus_abstract")
    _capture_doc_types(state, "scopus_types", result)

    if needs_abstract and not state.new_abstractEN and result.get("abstract"):
        state.new_abstractEN = result["abstract"]
        state.actions.append("api_scopus_abstract_fill")
    if needs_keywords and not state.new_keywordsEN and result.get("keywords"):
        state.new_keywordsEN = result["keywords"]
        state.actions.append("api_scopus_keywords_fill")
    if needs_pmid and not state.new_pmid and result.get("pmid"):
        state.new_pmid = norm_pmid(result["pmid"])
        state.actions.append("api_scopus_abstract_pmid")
    if needs_articleNo and not state.new_articleNo and result.get("articleNo"):
        state.new_articleNo = result["articleNo"]
        state.actions.append("api_scopus_abstract_articleNo")


# ---------------------------------------------------------------------------
# Expanded-tier enrichment (Tier X)
# ---------------------------------------------------------------------------
def enrich_one_expanded(
    state: ArticleState,
    expanded_client,        # WosExpandedClient | None
) -> None:
    """Fill obligatory metadata and category fields via Expanded API.

    Only called when expanded_client is not None and the article has a
    WoS UT that the Expanded API supports.

    Fields enriched (only if currently missing / empty):
      • abstractEN        — from WoS full record abstract
      • keywordsEN        — from WoS author keywords
      • PubMedID          — from WoS cluster_related identifiers
      • collation         — from pub_info page range (begin-end)
      • articleNo         — from pub_info article number
      • vol               — from pub_info.vol  (journalissue level)
      • issue             — from pub_info.issue (journalissue level)

    Fields replaced when WoS supplies a nonempty value:
      • wos_categories    — ascatype=traditional subjects
      • wos_research_areas— ascatype=extended subjects
      • wos_keywords_plus — KeyWords Plus
      • wos_grant_agencies, wos_grant_ids, wos_fund_text (funding)

    Empty WoS values do not clear existing fields.  The generic PSIR
    ``Funding`` userfield is left untouched.  WoS editions and early-access
    dates are extracted by the client but are not written by this pipeline.
    """
    if expanded_client is None:
        return
    if not state.eligible_for_expanded():
        state.notes.append("expanded skipped: UT not eligible")
        return

    uid = state.has_known_wos()
    rec = expanded_client.lookup_full_record(uid)
    state.api_calls += 1
    if "_error" in rec:
        state.notes.append(f"Expanded lookup: {rec['_error']}")
        return
    state.actions.append("expanded_full_record")
    _capture_doc_types(
        state,
        "wos_types",
        {"doc_types": expanded_client.extract_doctypes(rec)},
    )

    # ---- PubMedID from cluster_related identifiers (only if missing) ----
    if state.needs_pmid():
        ids = expanded_client.extract_identifiers(rec)
        pmid = ids.get("pmid")
        if pmid:
            state.new_pmid = norm_pmid(pmid)
            state.actions.append("expanded_pmid")

    # ---- Abstract (only fill if missing) --------------------------------
    if not state.existing_abstractEN and not state.new_abstractEN:
        ab = expanded_client.extract_abstract(rec)
        if ab:
            state.new_abstractEN = ab
            state.actions.append("expanded_abstract")

    # ---- Author keywords (only fill if missing) -------------------------
    if not state.existing_keywordsEN and not state.new_keywordsEN:
        kws = expanded_client.extract_keywords_author(rec)
        if kws:
            state.new_keywordsEN = "; ".join(kws)
            state.actions.append("expanded_keywords")

    # ---- Pages / collation / article number / vol / issue ---------------
    pi = expanded_client.extract_pub_info(rec)

    # Collation (page range).
    if not state.existing_collation and pi.get("collation"):
        state.new_collation = pi["collation"]
        state.actions.append("expanded_pages")

    # Article number — write whenever available (if not already in existing)
    if not state.existing_articleNo and not state.new_articleNo and pi.get("article_no"):
        state.new_articleNo = pi["article_no"]
        state.actions.append("expanded_articleNo")

    if not state.existing_vol and pi.get("vol"):
        state.new_vol = pi["vol"]
        state.actions.append("expanded_vol")
    if not state.existing_issue and pi.get("issue"):
        state.new_issue = pi["issue"]
        state.actions.append("expanded_issue")

    # ---- WoS categories / research areas (replace when nonempty) --------
    cat = expanded_client.extract_category_info(rec)
    if cat["wos_categories"]:
        state.new_wos_categories = cat["wos_categories"]
        state.actions.append("expanded_wos_categories")
    if cat["research_areas"]:
        state.new_research_areas = cat["research_areas"]
    # Subheadings go into wos_research_areas if no extended subjects
    if not cat["research_areas"] and cat["subheadings"]:
        state.new_research_areas = cat["subheadings"]

    # ---- KeyWords Plus (replace when nonempty) --------------------------
    kp = expanded_client.extract_keywords_plus(rec)
    if kp:
        state.new_keywords_plus = kp
        state.actions.append("expanded_kw_plus")

    # ---- Funding (structured) -------------------------------------------
    fund = expanded_client.extract_funding(rec)
    if fund["agencies"]:
        state.new_fund_agencies = fund["agencies"]
        state.actions.append("expanded_funding")
    if fund["grant_ids"]:
        state.new_fund_grant_ids = fund["grant_ids"]
    if fund["fund_text"]:
        state.new_fund_text = fund["fund_text"]


# ---------------------------------------------------------------------------
# License-tier enrichment (Tier L) — article lookup + journal policy
# ---------------------------------------------------------------------------
def enrich_one_license(
    state: ArticleState,
    client: Optional[LicenseClient],
    policy_resolver: Optional[JournalPolicyResolver] = None,
) -> None:
    """Establish the effective licence with article-over-journal precedence.

    Article-level Crossref/Unpaywall facts and the journal-level policy stay
    separate.  A specific article licence wins; the journal policy is used
    only when the article has no explicit licence.  A mismatch is recorded
    (both values) without silently discarding the article fact.

    Existing PSIR licences are still replaced when the effective licence
    differs.  Slugs without an OMEGA term (e.g. ``cc0``) are audited but not
    written.
    """
    if client is None and policy_resolver is None:
        state.notes.append("license api skipped (no client)")
        return

    article = {
        "license": None,
        "license_slug": None,
        "license_url": None,
        "source": None,
        "raw": None,
        "explicit": False,
        "lookup_status": "not_attempted",
    }

    if client is not None:
        if not state.doi:
            state.notes.append("license skipped: no DOI")
            article["lookup_status"] = "skipped_no_doi"
        else:
            result = client.lookup_by_doi(state.doi)
            state.api_calls += (
                int(result.get("_calls", 1)) if isinstance(result, dict) else 1
            )
            if not isinstance(result, dict):
                result = {"_error": "license lookup returned no data"}
            if "_error" in result:
                state.notes.append(f"License lookup: {result['_error']}")
                article["lookup_status"] = "error"
                article["lookup_error"] = result["_error"]
            elif not result.get("license_slug"):
                state.notes.append("License lookup: no license returned")
                article["lookup_status"] = "no_license"
                article["source"] = result.get("source")
            else:
                article = make_article_level(
                    license_slug_value=result.get("license_slug"),
                    license_url=result.get("license_url"),
                    source=result.get("source"),
                    raw_license=result.get("license"),
                    lookup_status="found",
                )

    policy = None
    if policy_resolver is not None and (
        state.journal_sherpa_id or state.journal_issn or state.journal_eissn
    ):
        policy = policy_resolver.resolve(
            sherpa_id=state.journal_sherpa_id,
            issn=state.journal_issn,
            eissn=state.journal_eissn,
        )

    reconciliation = reconcile_licenses(article, policy)
    state.license_reconciliation = reconciliation
    state.article_license = reconciliation["article_level"]
    state.journal_license_policy = reconciliation["journal_policy"]
    state.license_effective = reconciliation["effective_license"]
    state.license_status = reconciliation["status"]
    state.license_policy_conflict = reconciliation["policy_conflict"]
    state.license_conflict_details = reconciliation["conflict_details"]

    # Avoid noisy "no effective licence" notes on records that had no lookup
    # input at all; the structured audit fields still carry the status.
    if policy or article.get("lookup_status") in ("found", "error", "no_license"):
        state.notes.extend(
            f"License reconciliation: {note}" for note in reconciliation["notes"]
        )

    slug = reconciliation["effective_license_slug"]
    if not slug:
        return

    term = LICENCE_TERMS.get(slug)
    if term is None:
        state.notes.append(
            f"license skipped: no OMEGA licence term for slug {slug!r}"
        )
        return

    system_name = term["system_name"]
    if state.existing_license == system_name:
        state.actions.append("license_already_correct")
        return

    changed = bool(state.existing_license)
    state.new_license = system_name
    state.new_license_url = reconciliation["effective_license_url"]
    state.license_source = reconciliation["effective_license_source"]
    suffix = ":changed" if changed else ""
    state.actions.append(f"license_{state.license_source or 'unknown'}{suffix}")


# ---------------------------------------------------------------------------
# EnrichmentResult
# ---------------------------------------------------------------------------
@dataclass
class EnrichmentResult:
    states: list
    output_xml_bytes: bytes
    audit_df: pd.DataFrame
    n_articles: int
    n_enriched: int
    n_api_calls: int          # Starter API calls
    n_api_errors: int         # Starter API errors
    n_expanded_calls: int     # Expanded API calls
    n_expanded_errors: int    # Expanded API errors
    n_scopus_calls: int       # Scopus API calls
    n_scopus_errors: int      # Scopus API errors
    n_license_calls: int = 0  # Crossref/Unpaywall HTTP calls
    n_license_errors: int = 0 # Crossref/Unpaywall errors
    n_pubmed_calls: int = 0   # NCBI PubMed ESearch/EFetch HTTP calls
    n_pubmed_errors: int = 0  # NCBI PubMed errors
    n_openalex_calls: int = 0 # OpenAlex HTTP calls
    n_openalex_errors: int = 0 # OpenAlex errors
    n_policy_calls: int = 0   # Open Policy Finder HTTP calls
    n_policy_errors: int = 0  # Open Policy Finder errors
    cache_warning: Optional[str] = None  # set when a requested cache cannot open


# ---------------------------------------------------------------------------
# Master pipeline
# ---------------------------------------------------------------------------
def _close_owned_cache(func):
    """Give the pipeline a context-managed cache when only a path is supplied.

    Caching is an optimisation, not a prerequisite for enrichment.  If the
    selected cache cannot be created or opened (for example because the
    process may not write to the user profile), continue without a cache and
    return a warning to the caller.
    """
    @wraps(func)
    def wrapper(xml_input, **kwargs):
        if kwargs.get("license_cache") is None and kwargs.get("license_cache_path"):
            path = kwargs["license_cache_path"]
            try:
                cache = LicenseCache(path)
            except (OSError, sqlite3.Error) as exc:
                result = func(xml_input, **kwargs)
                result.cache_warning = (
                    f"Licence cache disabled: could not open {path!r} "
                    f"({type(exc).__name__}: {exc}). "
                    "Enrichment continued without caching."
                )
                return result
            with cache:
                kwargs["license_cache"] = cache
                return func(xml_input, **kwargs)
        return func(xml_input, **kwargs)
    return wrapper


@_close_owned_cache
def run_enrichment(
    xml_input,
    *,
    api_key: Optional[str] = None,
    api_base: Optional[str] = None,
    expanded_api_key: Optional[str] = None,
    expanded_api_base: Optional[str] = None,
    scopus_api_key: Optional[str] = None,
    license_email: Optional[str] = None,
    pubmed_email: Optional[str] = None,
    pubmed_rate_limit: float = 0.34,
    openalex_rate_limit: float = 0.1,
    pmid_idtype_uuid: Optional[str] = None,   # kept for API compat; auto-detected
    skip_meeting_abstracts: bool = True,
    rate_limit: float = 0.25,
    expanded_rate_limit: float = 0.5,
    scopus_rate_limit: float = 0.35,
    license_rate_limit: float = 0.1,
    license_cache_path: Optional[str] = None,
    license_cache: Optional[LicenseCache] = None,
    license_policy_resolver: Optional[JournalPolicyResolver] = None,
    jisc_api_key: Optional[str] = None,
    license_policy_network: bool = False,
    owner: str = "system",
    input_label: str = "input.xml",
    progress_cb: Optional[ProgressCallback] = None,
) -> EnrichmentResult:
    """Run the full enrichment pipeline on PSIR XML.

    Parameters
    ----------
    xml_input :
        Path, bytes blob, or Streamlit UploadedFile with the PSIR XML.
    api_key :
        Clarivate WoS Starter API key. If None, the Starter tier is skipped;
        free CSL promotion and configured licence/publication-type work still
        run.
    expanded_api_key :
        Clarivate WoS Expanded API key. If None, Expanded tier is skipped.
    scopus_api_key :
        Elsevier Scopus API key. If None, Scopus tier is skipped.
    license_email :
        Real contact email for the free Crossref/Unpaywall article-licence
        lookups (Crossref polite pool + Unpaywall ``email`` parameter), also
        used as the NCBI PubMed contact email unless ``pubmed_email`` is given.
        If None, article-level Crossref/Unpaywall lookup is skipped, but the
        local allowlist and any configured Jisc policy lookup still run.
        Placeholder addresses are rejected: article lookups are disabled with
        a per-record note while the local/Jisc policy path remains available.
    pubmed_email :
        Contact email for NCBI PubMed E-utilities.  When supplied, PubMed
        publication types are fetched and used as the authoritative source
        for the OMEGA publication-type term unless WoS settles it first
        (Meeting Abstract, or an existing Abstract confirmed by WoS
        Abstract).  No PubMed client is created without it, so callers that
        pass no email make no PubMed requests.
        The WoS Starter client still derives its PubMed contact from
        ``license_email`` for backwards compatibility.
    pubmed_rate_limit :
        Min seconds between PubMed E-utility calls (default 0.34 s, the
        unauthenticated NCBI limit of 3 req/s).
    openalex_rate_limit :
        Min seconds between OpenAlex calls (default 0.1 s).  OpenAlex uses
        the same ``pubmed_email`` contact and is never queried without it.
    skip_meeting_abstracts :
        Skip PubMed lookup for meeting abstracts (default True).
    rate_limit :
        Min seconds between Starter API calls.
    expanded_rate_limit :
        Min seconds between Expanded API calls (default 0.5 s = 2 req/s).
    scopus_rate_limit :
        Min seconds between Scopus API calls (default 0.35 s ≈ 3 req/s).
    license_rate_limit :
        Min seconds between Crossref/Unpaywall and Open Policy Finder calls
        (default 0.1 s; journal-policy calls use at least 1 second).
    license_cache_path :
        Path to the SQLite licence cache. The pipeline opens and closes this
        cache itself. If neither a path nor ``license_cache`` is supplied,
        lookups are not cached.
    license_cache :
        Caller-owned :class:`LicenseCache`. It is left open for reuse.
    license_policy_resolver :
        Optional preconfigured :class:`JournalPolicyResolver`; disables the
        default allowlist-only resolver when supplied.
    jisc_api_key :
        Optional Jisc Open Policy Finder API key. Supplying it enables the
        API path (lookup by SHERPA ID, e-ISSN or ISSN).
    license_policy_network :
        Allow keyless parsing of Open Policy Finder public pages by SHERPA ID.
        With ``jisc_api_key`` set, network lookup is enabled automatically.
        Without either, only the built-in allowlist is used.
    """
    # --- Parse input ---
    parser = etree.XMLParser(remove_blank_text=False)
    if hasattr(xml_input, "read"):
        input_tree = etree.parse(xml_input, parser)
    elif isinstance(xml_input, (bytes, bytearray)):
        input_tree = etree.parse(BytesIO(xml_input), parser)
    else:
        input_tree = etree.parse(str(xml_input), parser)

    root = input_tree.getroot()
    articles = root.findall(f"{{{NS_URI}}}article")
    states = [survey_article(a) for a in articles]

    # --- Build Starter client ---
    starter_client: Optional[WosStarterClient] = None
    if api_key:
        starter_client = WosStarterClient(
            api_key=api_key,
            base_url=api_base,
            min_interval=rate_limit,
            pubmed_email=pubmed_email or license_email or None,
        )

    # --- Build Expanded client ---
    expanded_client = None
    if expanded_api_key and _HAS_EXPANDED:
        expanded_client = WosExpandedClient(
            api_key=expanded_api_key,
            base_url=expanded_api_base,
            min_interval=expanded_rate_limit,
        )

    # --- Build Scopus client ---
    scopus_client = None
    if scopus_api_key and _HAS_SCOPUS:
        scopus_client = ScopusClient(
            api_key=scopus_api_key,
            min_interval=scopus_rate_limit,
        )

    # --- Build License client (free Crossref/Unpaywall tier) ---
    # A pipeline-owned SQLite cache is opened only when configured; the
    # default run does not create files in the user's home directory.
    cache = license_cache

    license_client = None
    license_email_invalid = False
    if license_email:
        try:
            if cache is None:
                license_client = LicenseClient(
                    email=license_email,
                    min_interval=license_rate_limit,
                )
            else:
                license_client = LicenseClient(
                    email=license_email,
                    min_interval=license_rate_limit,
                    cache=cache,
                )
        except ValueError:
            license_email_invalid = True

    # Journal policy resolution is offline by default: the allowlist and any
    # explicitly supplied cache still work, but no SHERPA/Jisc page is fetched
    # unless network access was requested (or an API key implies it).
    policy_resolver = license_policy_resolver
    if policy_resolver is None:
        policy_resolver = JournalPolicyResolver(
            cache=cache,
            allow_network=bool(license_policy_network or jisc_api_key),
            api_key=jisc_api_key,
            min_interval=max(1.0, license_rate_limit),
        )

    # --- Build PubMed client (free E-utilities, authoritative types) ---
    # Only an explicitly supplied publication-type contact email enables this
    # tier.  licence-only callers (and licence-only tests) stay network-free.
    pubmed_client = None
    if pubmed_email:
        pubmed_client = PubMedClient(
            email=pubmed_email,
            min_interval=pubmed_rate_limit,
        )

    # --- Build OpenAlex client (free work types, used only as a supplement) ---
    openalex_client = None
    openalex_email_invalid = False
    if pubmed_email:
        try:
            openalex_client = OpenAlexClient(
                email=pubmed_email,
                min_interval=openalex_rate_limit,
            )
        except ValueError:
            openalex_email_invalid = True

    has_publication_type_sources = any(
        client is not None
        for client in (
            pubmed_client,
            openalex_client,
            starter_client,
            scopus_client,
            expanded_client,
        )
    )

    # --- Enrich each article ---
    total = len(states)
    for i, s in enumerate(states):
        if s.already_enriched:
            # Record already carries nonempty wos_* free fields from a prior
            # run — skip paid identifier/metadata tiers so no quota is spent;
            # the licence and publication-type tiers below can still backfill.
            s.notes.append("already enriched - paid tiers skipped")
        else:
            # Tier 0 / S1 / S2 — Starter
            enrich_one(s, starter_client, skip_meeting_abstracts=skip_meeting_abstracts)
            # Tier SC — Scopus
            enrich_one_scopus(s, scopus_client)
            # Tier X — Expanded
            enrich_one_expanded(s, expanded_client)

        # Tier L — License (free APIs; runs even for already-enriched
        # records so licenses can be backfilled on earlier runs' output).
        # The journal allowlist/cache can resolve a licence even when no
        # Crossref/Unpaywall client (or DOI) is available.
        if license_email_invalid and s.doi and license_client is None:
            s.notes.append(
                "license skipped: invalid contact email "
                "(Unpaywall/Crossref need a real email, not example.*)"
            )
        enrich_one_license(s, license_client, policy_resolver)

        # Tier P — Publication type (free PubMed/OpenAlex lookups run for
        # every record, including earlier runs' output; WoS/Scopus values are
        # those already fetched by the paid tiers above, never type-only
        # calls).  A WoS Meeting Abstract, or an existing Abstract already
        # confirmed by WoS, settles the type without extra PubMed lookups.
        # OpenAlex uses an existing work ID first, otherwise DOI.
        if has_publication_type_sources:
            if pubmed_client is not None and not publication_type_decided_by_wos(s):
                _fetch_pubmed_publication_types(s, pubmed_client)
            if openalex_client is not None:
                if not _has_pre_openalex_type(s):
                    _fetch_openalex_publication_types(s, openalex_client)
            elif openalex_email_invalid and (s.existing_openalex or s.doi):
                s.notes.append(
                    "OpenAlex publication type skipped: invalid contact email"
                )
            resolve_publication_type(s)

        if progress_cb is not None:
            progress_cb(i + 1, total, s)

    # --- Build output XML ---
    out_tree, n_enriched = build_full_output_xml(input_tree, states, input_label)
    buf = BytesIO()
    out_tree.write(
        buf,
        pretty_print=True,
        xml_declaration=True,
        encoding="UTF-8",
        standalone=True,
    )
    output_bytes = buf.getvalue()

    # --- Build audit dataframe ---
    rows = []
    for s in states:
        rows.append({
            "psir_id":              s.psir_id,
            "title":                s.title[:120],
            "doi":                  s.doi or "",
            # Record context
            "is_book":              s.is_book,
            "pub_year":             s.pub_year or "",
            "psir_authors":         " | ".join(s.author_surnames),
            # Starter tier
            "existing_wos":         s.existing_wos or "",
            "existing_pmid":        s.existing_pmid or "",
            "csl_wos":              s.csl_wos or "",
            "new_wos":              s.new_wos or "",
            "new_pmid":             s.new_pmid or "",
            "api_doc_type":         s.api_doc_type or "",
            "skipped_pmid":         s.skip_pmid_lookup,
            # Scopus tier
            "existing_scopus":      s.existing_scopus or "",
            "csl_scopus":           s.csl_scopus or "",
            "new_scopus":           s.new_scopus or "",
            # Obligatory metadata — gaps filled
            "had_abstract":         bool(s.existing_abstractEN),
            "new_abstract":         bool(s.new_abstractEN),
            "had_keywords":         bool(s.existing_keywordsEN),
            "new_keywords":         bool(s.new_keywordsEN),
            "had_collation":        bool(s.existing_collation),
            "new_collation":        s.new_collation or "",
            "had_articleNo":        bool(s.existing_articleNo),
            "new_articleNo":        s.new_articleNo or "",
            "had_vol":              bool(s.existing_vol),
            "new_vol":              s.new_vol or "",
            "had_issue":            bool(s.existing_issue),
            "new_issue":            s.new_issue or "",
            # Expanded tier — categories
            "wos_categories":       " | ".join(s.new_wos_categories or []),
            "research_areas":       " | ".join(s.new_research_areas or []),
            "kw_plus_count":        len(s.new_keywords_plus or []),
            # Funding
            "grant_agencies":       " | ".join(s.new_fund_agencies or []),
            "grant_ids":            " | ".join(s.new_fund_grant_ids or []),
            # License tier — legacy flat result plus separate article and
            # journal-policy facts (dictionaries serialised for the audit CSV).
            "existing_license":     s.existing_license or "",
            "new_license":          s.new_license or "",
            "license_url":          s.new_license_url or "",
            "license_source":       s.license_source or "",
            "journal_title":        s.journal_title or "",
            "journal_issn":         s.journal_issn or "",
            "journal_eissn":        s.journal_eissn or "",
            "journal_sherpa_id":    s.journal_sherpa_id or "",
            "article_license":      json.dumps(s.article_license, ensure_ascii=False)
                                    if s.article_license else "",
            "journal_license_policy": json.dumps(s.journal_license_policy, ensure_ascii=False)
                                      if s.journal_license_policy else "",
            "license_effective":    s.license_effective or "",
            "license_status":       s.license_status or "",
            "license_policy_conflict": s.license_policy_conflict,
            "license_conflict_details": json.dumps(s.license_conflict_details, ensure_ascii=False)
                                        if s.license_conflict_details else "",
            # Publication type (Tier P)
            "existing_publication_type": s.existing_publication_type or "",
            "existing_publication_type_name_en": s.existing_publication_type_name_en or "",
            "existing_openalex":    s.existing_openalex or "",
            "pubmed_types":         " | ".join(s.pubmed_types or []),
            "wos_types":            " | ".join(s.wos_types or []),
            "scopus_types":         " | ".join(s.scopus_types or []),
            "openalex_types":       " | ".join(s.openalex_types or []),
            "new_publication_type": s.new_publication_type or "",
            "publication_type_source": s.publication_type_source or "",
            # Bookkeeping
            "already_enriched":     s.already_enriched,
            "actions":              " | ".join(s.actions),
            "api_calls":            s.api_calls,
            "notes":                " | ".join(s.notes),
            "enriched":             s.was_enriched(),
        })
    audit_df = pd.DataFrame(rows)
    policy_client = getattr(policy_resolver, "client", None)

    return EnrichmentResult(
        states=states,
        output_xml_bytes=output_bytes,
        audit_df=audit_df,
        n_articles=len(states),
        n_enriched=n_enriched,
        n_api_calls=starter_client.daily_count if starter_client else 0,
        n_api_errors=starter_client.errors    if starter_client else 0,
        n_expanded_calls=expanded_client.daily_count if expanded_client else 0,
        n_expanded_errors=expanded_client.errors     if expanded_client else 0,
        n_scopus_calls=scopus_client.daily_count if scopus_client else 0,
        n_scopus_errors=scopus_client.errors     if scopus_client else 0,
        n_license_calls=license_client.daily_count if license_client else 0,
        n_license_errors=license_client.errors    if license_client else 0,
        n_pubmed_calls=pubmed_client.daily_count if pubmed_client else 0,
        n_pubmed_errors=pubmed_client.errors    if pubmed_client else 0,
        n_openalex_calls=openalex_client.daily_count if openalex_client else 0,
        n_openalex_errors=openalex_client.errors    if openalex_client else 0,
        n_policy_calls=(
            getattr(policy_client, "api_calls", 0)
            + getattr(policy_client, "page_calls", 0)
        ),
        n_policy_errors=len(getattr(policy_client, "errors", ()) or ()),
    )