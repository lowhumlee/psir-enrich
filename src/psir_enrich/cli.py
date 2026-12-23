"""Command-line entry point for psir-enrich.

After installation the `psir-enrich` command is on PATH. Run
`psir-enrich --help` for usage.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Optional

from psir_enrich import __version__
from psir_enrich.enrich import run_enrichment
from psir_enrich.license_cache import default_cache_path
from psir_enrich.license_client import DEFAULT_CONTACT_EMAIL
from psir_enrich.wos_client import WosStarterClient

DEFAULT_INTERVALS = {"free": 2.0, "subscriber": 0.25, "advanced": 0.1}

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="psir-enrich",
        description=(
            "Enrich an OMEGA-PSIR XML export with WoS identifiers, PubMed IDs, "
            "Scopus IDs, abstract/metadata, effective licences and publication "
            "types via Clarivate WoS, Elsevier Scopus, Crossref, Unpaywall, "
            "Jisc Open Policy Finder, NCBI PubMed and OpenAlex. Produces an XML "
            "collection of records with at least one new enrichment value for "
            "selective import using the XSL supplied in samples/selective-import, "
            "plus an audit CSV."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  Offline run, no external API calls:\n"
            "    psir-enrich -i in.xml -o enriched.xml --no-api\n\n"
            "  Real run with keys from env:\n"
            "    export WOS_API_KEY=abc123\n"
            "    export SCOPUS_API_KEY=def456\n"
            "    export OPENALEX_EMAIL=you@your-institution.org\n"
            "    psir-enrich -i in.xml -o enriched.xml --plan subscriber\n\n"
            "Or run the web GUI:\n"
            "    streamlit run app.py\n"
        ),
    )
    p.add_argument("--version", action="version", version=f"psir-enrich {__version__}")
    p.add_argument("--input", "-i", required=True, type=Path,
                   help="Input PSIR XML")
    p.add_argument("--output", "-o", required=True, type=Path,
                   help="Output XML collection of records with at least one new enrichment value")
    p.add_argument("--report", "-r", type=Path, default=None,
                   help="Audit CSV (default: <output stem>.audit.csv)")
    p.add_argument("--no-api", action="store_true",
                   help="Skip external API calls, network journal-policy lookups "
                        "and caching; CSL identifier promotion and the built-in "
                        "licence allowlist still run")
    
    # Starter API
    p.add_argument("--api-base", default=None,
                   help=f"Override Clarivate Starter base URL")
    p.add_argument("--api-key", default=None,
                   help="Starter API key (default: env WOS_API_KEY)")
    
    # Expanded API
    p.add_argument("--expanded-api-key", default=None,
                   help="Expanded API key (default: env WOS_EXPANDED_API_KEY)")
                   
    # Scopus API
    p.add_argument("--scopus-api-key", default=None,
                   help="Scopus API key (default: env SCOPUS_API_KEY)")
                   
    # License tier (free Crossref/Unpaywall APIs — needs a real contact email)
    p.add_argument("--license-email", default=None,
                   help="Contact email for Crossref/Unpaywall licence lookups, "
                        "PubMed publication-type lookups (authoritative unless "
                        "WoS settles the type), and supplemental OpenAlex "
                        "work-type lookups (default: env OPENALEX_EMAIL, then "
                        "NCBI_EMAIL, then the built-in contact address)")
    p.add_argument("--license-rate-limit", type=float, default=0.1,
                   help="Min seconds between Crossref/Unpaywall calls (default 0.1)")
    p.add_argument("--license-cache", type=Path, default=None,
                   help="SQLite cache for article and journal licence lookups "
                        "(default: env PSIR_LICENSE_CACHE, then "
                        "~/.psir-enrich/license_cache.sqlite3)")
    p.add_argument("--no-license-cache", action="store_true",
                   help="Disable the SQLite licence cache")
    p.add_argument("--license-policy-network", action="store_true",
                   help="Allow keyless journal-policy lookups on Jisc Open "
                        "Policy Finder public pages (by SHERPA ID only)")
    p.add_argument("--jisc-api-key", default=None,
                   help="Jisc Open Policy Finder API key (default: env "
                        "JISC_API_KEY); enables API lookup by SHERPA ID or ISSN")

    p.add_argument("--plan", choices=tuple(DEFAULT_INTERVALS),
                   default="subscriber",
                   help="Plan tier; sets default rate limit for Starter")
    p.add_argument("--rate-limit", type=float, default=None,
                   help="Override min seconds between Starter API calls")
    p.add_argument("--include-meeting-abstracts-pmid", action="store_true",
                   help="Include WoS meeting abstracts in PubMed PMID lookup "
                        "(default: skipped)")
    return p

def _print_progress(i: int, total: int, state) -> None:
    if state.actions or state.notes:
        tag = " | ".join(state.actions) or "no_change"
        note = f"  {state.notes[0]}" if state.notes else ""
        print(f"  [{i:2d}/{total}] {state.psir_id[:36]}  {tag}{note}")

def main(argv: Optional[list] = None) -> int:
    args = _build_parser().parse_args(argv)

    if args.report is None:
        args.report = args.output.with_suffix(".audit.csv")

    if not args.input.exists():
        print(f"ERROR: input not found: {args.input}", file=sys.stderr)
        return 2

    api_key = None
    expanded_api_key = None
    scopus_api_key = None
    license_email = None
    jisc_api_key = None
    license_policy_network = False
    license_cache_path = None

    if not args.no_api:
        api_key = args.api_key or os.environ.get("WOS_API_KEY")
        expanded_api_key = args.expanded_api_key or os.environ.get("WOS_EXPANDED_API_KEY")
        scopus_api_key = args.scopus_api_key or os.environ.get("SCOPUS_API_KEY")
        jisc_api_key = args.jisc_api_key or os.environ.get("JISC_API_KEY")
        license_policy_network = bool(args.license_policy_network)
        license_email = (
            args.license_email
            or os.environ.get("OPENALEX_EMAIL")
            or os.environ.get("NCBI_EMAIL")
            or DEFAULT_CONTACT_EMAIL
        )
        if not args.no_license_cache:
            license_cache_path = args.license_cache or default_cache_path()

        if not any([api_key, expanded_api_key, scopus_api_key]):
            print("WARNING: no WoS/Scopus API keys supplied. Paid tiers are "
                  "disabled; free licence and publication-type lookups and "
                  "the built-in licence allowlist still run.")

    rate = args.rate_limit if args.rate_limit is not None \
        else DEFAULT_INTERVALS[args.plan]

    print(f"Loading {args.input.name}...")
    result = run_enrichment(
        xml_input=args.input,
        api_key=api_key,
        api_base=args.api_base,
        expanded_api_key=expanded_api_key,
        scopus_api_key=scopus_api_key,
        license_email=license_email,
        pubmed_email=license_email,
        license_rate_limit=args.license_rate_limit,
        license_cache_path=license_cache_path,
        jisc_api_key=jisc_api_key,
        license_policy_network=license_policy_network,
        skip_meeting_abstracts=not args.include_meeting_abstracts_pmid,
        rate_limit=rate,
        input_label=args.input.name,
        progress_cb=_print_progress,
    )
    print(f"\nLoaded {result.n_articles} articles")
    if result.cache_warning:
        print(f"WARNING: {result.cache_warning}", file=sys.stderr)
    
    if api_key:
        print(f"Starter API calls: {result.n_api_calls}, errors: {result.n_api_errors}")
    if expanded_api_key:
        print(f"Expanded API calls: {result.n_expanded_calls}, errors: {result.n_expanded_errors}")
    if scopus_api_key:
        print(f"Scopus API calls: {result.n_scopus_calls}, errors: {result.n_scopus_errors}")
    if license_email:
        print(f"License API calls: {result.n_license_calls}, errors: {result.n_license_errors}")
    if license_policy_network or jisc_api_key:
        print(f"Open Policy Finder calls: {result.n_policy_calls}, "
              f"errors: {result.n_policy_errors}")
    if license_email and result.n_pubmed_calls:
        print(f"PubMed API calls: {result.n_pubmed_calls}, errors: {result.n_pubmed_errors}")
    if license_email and result.n_openalex_calls:
        print(f"OpenAlex API calls: {result.n_openalex_calls}, errors: {result.n_openalex_errors}")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(result.output_xml_bytes)
    print(f"\nOutput XML : {args.output}  "
          f"({result.n_enriched} article(s) with at least one new "
          "enrichment value)")

    result.audit_df.to_csv(args.report, index=False, encoding="utf-8-sig")
    print(f"Audit CSV  : {args.report}")
    omitted = result.n_articles - result.n_enriched
    print(f"\nSummary: {result.n_enriched} with at least one new enrichment "
          f"value, {omitted} unchanged/unresolved/skipped and omitted from XML "
          "(see audit CSV)")

    print("\nPSIR selective import settings:")
    print("  Tab: XML (select it before configuring other settings)")
    print("  Update record action: overwrite")
    print("  Update external identifiers: UNCHECKED")
    print("  Default field update action: Overwrite if not empty")
    print("  Upload psir-enrich-fields.xsl via + XSL transform file, then "
          "this XML via + Upload XML file")
    print("  See DEPLOY.md and samples/selective-import/README.md")

    return 0

if __name__ == "__main__":
    sys.exit(main())
