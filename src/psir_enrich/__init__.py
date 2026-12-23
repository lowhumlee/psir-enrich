"""psir_enrich — Enrich OMEGA-PSIR records with identifiers, metadata, licences and publication types."""

__version__ = "0.5.0"

from psir_enrich.core import (
    ArticleState,
    LICENCE_TERMS,
    LICENCE_SLUG_BY_SYSTEM_NAME,
    PUBLICATION_TYPES,
    PUBLICATION_TYPE_BY_NAME_EN,
    PUBLICATION_TYPE_TERMTYPE,
    publication_type_is_canonical,
    survey_article,
    parse_csl_wos,
    parse_existing_extids,
    norm_doi,
    norm_wos_ut,
    norm_pmid,
    norm_openalex_id,
    is_meeting_abstract,
    build_full_output_xml,
    EXTID_DEFINITIONS,
    NS_URI,
    NS,
)
from psir_enrich.wos_expanded_client import WosExpandedClient
from psir_enrich.enrich import (
    enrich_one,
    enrich_one_expanded,
    enrich_one_license,
    run_enrichment,
    EnrichmentResult,
)
from psir_enrich.wos_client import WosStarterClient
from psir_enrich.license_client import LicenseClient
from psir_enrich.license_cache import LicenseCache
from psir_enrich.license_policy import (
    JournalPolicyResolver,
    OpenPolicyFinderClient,
    reconcile_licenses,
)
from psir_enrich.pubmed_client import PubMedClient
from psir_enrich.openalex_client import OpenAlexClient
from psir_enrich.pubtype import (
    map_pubmed_types,
    map_wos_types,
    map_scopus_types,
    map_openalex_types,
    consolidate_wos_scopus,
    is_wos_meeting_abstract,
    publication_type_decided_by_wos,
    guess_from_text,
    resolve_publication_type,
)

__all__ = [
    "__version__",
    "ArticleState",
    "WosStarterClient",
    "WosExpandedClient",
    "LicenseClient",
    "LicenseCache",
    "JournalPolicyResolver",
    "OpenPolicyFinderClient",
    "reconcile_licenses",
    "PubMedClient",
    "OpenAlexClient",
    "enrich_one_expanded",
    "enrich_one_license",
    "EnrichmentResult",
    "survey_article",
    "parse_csl_wos",
    "parse_existing_extids",
    "norm_doi",
    "norm_wos_ut",
    "norm_pmid",
    "norm_openalex_id",
    "is_meeting_abstract",
    "build_full_output_xml",
    "LICENCE_TERMS",
    "LICENCE_SLUG_BY_SYSTEM_NAME",
    "PUBLICATION_TYPES",
    "PUBLICATION_TYPE_BY_NAME_EN",
    "PUBLICATION_TYPE_TERMTYPE",
    "publication_type_is_canonical",
    "map_pubmed_types",
    "map_wos_types",
    "map_scopus_types",
    "map_openalex_types",
    "consolidate_wos_scopus",
    "is_wos_meeting_abstract",
    "publication_type_decided_by_wos",
    "guess_from_text",
    "resolve_publication_type",
    "enrich_one",
    "run_enrichment",
    "EXTID_DEFINITIONS",
    "NS_URI",
    "NS",
]
