"""Streamlit GUI for psir-enrich.

Run with:
    streamlit run app.py
"""
from __future__ import annotations

import os
from datetime import datetime
import streamlit as st

from psir_enrich import __version__
from psir_enrich.enrich import run_enrichment
from psir_enrich.license_cache import default_cache_path
from psir_enrich.wos_client import WosStarterClient

# --------------------------------------------------------------------------
# Page config — must be the very first Streamlit call
# --------------------------------------------------------------------------
st.set_page_config(
    page_title="OMEGA-PSIR enrichment",
    page_icon="📚",
    layout="wide",
    initial_sidebar_state="expanded",
)

PLAN_INTERVALS = {"free": 2.0, "subscriber": 0.25, "advanced": 0.1}

# --------------------------------------------------------------------------
# Session state
# --------------------------------------------------------------------------
for _k in ("result", "run_filename", "timestamp"):
    if _k not in st.session_state:
        st.session_state[_k] = None

# --------------------------------------------------------------------------
# Sidebar
# --------------------------------------------------------------------------
with st.sidebar:
    st.header("⚙️ Settings")

    # ── Starter API key ────────────────────────────────────────────────────
    secrets_key = ""
    try:
        secrets_key = st.secrets.get("WOS_API_KEY", "")
    except Exception:
        pass
    env_key = os.environ.get("WOS_API_KEY", "")
    default_key = secrets_key or env_key

    api_key = st.text_input(
        "Clarivate Starter API key",
        value=default_key,
        type="password",
        help=(
            "Your WoS Starter API key from the Clarivate Developer Portal. "
            "Used for WoS UT and PubMed ID lookup. Leave blank to disable "
            "the Starter tier; other configured tiers, including local "
            "allowlist licence resolution, still run."
        ),
    )
    if secrets_key:
        st.caption("✓ Starter key loaded from `st.secrets`")
    elif env_key:
        st.caption("✓ Starter key loaded from `WOS_API_KEY` env var")

    # ── Expanded API key ───────────────────────────────────────────────────
    expanded_secrets_key = ""
    try:
        expanded_secrets_key = st.secrets.get("WOS_EXPANDED_API_KEY", "")
    except Exception:
        pass
    expanded_env_key = os.environ.get("WOS_EXPANDED_API_KEY", "")
    expanded_default = expanded_secrets_key or expanded_env_key

    expanded_api_key = st.text_input(
        "WoS Expanded API key (optional)",
        value=expanded_default,
        type="password",
        help=(
            "Institutional WoS Expanded API key. Enables metadata fill: "
            "abstract, keywords, pages/collation, article number, volume, issue, "
            "WoS categories, research areas, "
            "KeyWords Plus and structured funding. "
            "This is a separate subscription from the Starter key above — "
            "leave blank if you only have the Starter key."
        ),
    )
    if expanded_secrets_key:
        st.caption("✓ Expanded key loaded from `st.secrets`")
    elif expanded_env_key:
        st.caption("✓ Expanded key loaded from `WOS_EXPANDED_API_KEY` env var")

    # ── Scopus API key ───────────────────────────────────────────────────
    scopus_secrets_key = ""
    try:
        scopus_secrets_key = st.secrets.get("SCOPUS_API_KEY", "")
    except Exception:
        pass
    scopus_env_key = os.environ.get("SCOPUS_API_KEY", "")
    scopus_default = scopus_secrets_key or scopus_env_key

    scopus_api_key = st.text_input(
        "Elsevier Scopus API key (optional)",
        value=scopus_default,
        type="password",
        help=(
            "Elsevier Scopus API key. Fills a missing Scopus ID (numeric format). "
            "When needed, the Search API also returns PubMed IDs and article numbers. "
            "If abstract, keywords, PubMed ID or article number are still missing "
            "and a Scopus ID is known, the Abstract Retrieval API is used. "
            "Leave blank if you don't have a Scopus API key."
        ),
    )
    if scopus_secrets_key:
        st.caption("✓ Scopus key loaded from `st.secrets`")
    elif scopus_env_key:
        st.caption("✓ Scopus key loaded from `SCOPUS_API_KEY` env var")

    # ── License tier contact email ───────────────────────────────────────
    license_secrets_email = ""
    try:
        license_secrets_email = st.secrets.get("OPENALEX_EMAIL", "")
    except Exception:
        pass
    license_env_email = os.environ.get("OPENALEX_EMAIL", "")
    license_default_email = (
        license_secrets_email
        or license_env_email
        or os.environ.get("NCBI_EMAIL", "")
        or "sglinkov@gmail.com"
    )

    license_email = st.text_input(
        "Contact email for Crossref/Unpaywall + NCBI/OpenAlex (optional)",
        value=license_default_email,
        help=(
            "Your real email address (not example.*). Crossref's polite pool "
            "and the Unpaywall API identify callers by email; the same address "
            "is used for NCBI PubMed and OpenAlex lookups. Enables the article-level "
            "CC license lookups (cc-by, cc-by-nc, cc-by-sa, …) from Crossref "
            "and Unpaywall, plus the free PubMed and OpenAlex publication-type "
            "lookups. Clear the field to disable Crossref, Unpaywall, PubMed and "
            "OpenAlex; local allowlist licence resolution and any enabled Jisc "
            "policy lookups can still run."
        ),
    )
    if license_secrets_email:
        st.caption("✓ Contact email loaded from `st.secrets`")
    elif license_env_email:
        st.caption("✓ Contact email loaded from `OPENALEX_EMAIL` env var")

    # ── Journal policy lookup (Jisc Open Policy Finder) ───────────────────
    jisc_secrets_key = ""
    try:
        jisc_secrets_key = st.secrets.get("JISC_API_KEY", "")
    except Exception:
        pass
    jisc_env_key = os.environ.get("JISC_API_KEY", "")
    jisc_api_key = st.text_input(
        "Jisc Open Policy Finder API key (optional)",
        value=jisc_secrets_key or jisc_env_key,
        type="password",
        help=(
            "Optional key for the Open Policy Finder API. It enables journal "
            "policy lookup by SHERPA ID, ISSN or e-ISSN. Without a key, the "
            "tool can still parse public policy pages by SHERPA ID."
        ),
    )
    license_policy_network = st.checkbox(
        "Look up journal policies on Jisc public pages",
        value=False,
        help=(
            "Fetch the public Open Policy Finder page for each journal with a "
            "numeric SHERPA ID. Pages are parsed and cached; requests are "
            "rate-limited. An API key is needed for ISSN-only lookups."
        ),
    )
    if jisc_secrets_key:
        st.caption("✓ Jisc API key loaded from `st.secrets`")
    elif jisc_env_key:
        st.caption("✓ Jisc API key loaded from `JISC_API_KEY` env var")

    # ── Plan / rate limit ─────────────────────────────────────────────────
    plan = st.selectbox(
        "Plan tier (Starter API)",
        options=list(PLAN_INTERVALS.keys()),
        index=1,
        help="Sets the default rate limit for Starter API calls. "
             "Free=2s, subscriber=0.25s, advanced=0.1s.",
    )
    skip_meetings = st.checkbox(
        "Skip PubMed lookup for meeting abstracts",
        value=True,
        help=(
            "Meeting abstracts are rarely in PubMed. When the API identifies "
            "a record as 'Meeting Abstract', the WoS UT is captured but no "
            "PubMed call is made, saving quota."
        ),
    )

    with st.expander("Advanced"):
        api_base = st.text_input(
            "Starter API base URL",
            value=WosStarterClient.DEFAULT_BASE_URL,
            help="Override only if Clarivate has given you a different endpoint.",
        )
        rate_limit = st.number_input(
            "Starter rate limit (seconds between calls)",
            value=PLAN_INTERVALS[plan],
            min_value=0.0,
            max_value=10.0,
            step=0.05,
            format="%.2f",
        )
        expanded_rate_limit = st.number_input(
            "Expanded rate limit (seconds between calls)",
            value=0.5,
            min_value=0.1,
            max_value=10.0,
            step=0.1,
            format="%.1f",
            help="Expanded API allows ~2 requests/second. Default 0.5 s is safe.",
        )
        scopus_rate_limit = st.number_input(
            "Scopus rate limit (seconds between calls)",
            value=0.35,
            min_value=0.1,
            max_value=10.0,
            step=0.1,
            format="%.2f",
            help="Scopus API allows ~3 requests/second. Default 0.35 s is safe.",
        )
        license_rate_limit = st.number_input(
            "License API rate limit (seconds between calls)",
            value=0.1,
            min_value=0.0,
            max_value=10.0,
            step=0.05,
            format="%.2f",
            help="Crossref (polite pool, with mailto) and Unpaywall are free. "
                 "Default 0.1 s between requests is safe.",
        )
        use_license_cache = st.checkbox(
            "Cache licence and journal-policy lookups",
            value=True,
            help="Store successful lookups in a local SQLite database for 30 days.",
        )
        license_cache_path = st.text_input(
            "Licence cache file",
            value=str(default_cache_path()),
            disabled=not use_license_cache,
        )

    st.markdown("---")

    # "New run" button
    if st.session_state.result is not None:
        if st.button("🔄 New run", use_container_width=True):
            st.session_state.result = None
            st.session_state.run_filename = None
            st.session_state.timestamp = None
            st.rerun()

    st.caption(f"psir-enrich v{__version__}")

# --------------------------------------------------------------------------
# Main panel
# --------------------------------------------------------------------------
st.title("📚 OMEGA-PSIR enrichment")
st.markdown(
    "Upload a PSIR XML export, enrich records with identifiers and metadata "
    "from Clarivate WoS, Elsevier Scopus, Crossref, Unpaywall, Jisc Open Policy "
    "Finder, NCBI PubMed and OpenAlex, then download an XML containing the "
    "records with at least one new enrichment value plus an audit CSV."
)

with st.expander("ℹ️ What this tool does — enrichment tiers"):
    st.markdown(
        """
        **Already-enriched records.** Any record with a non-empty existing
        `wos_*` free field — regardless of which tool wrote it — has the paid
        Starter, Scopus and Expanded tiers skipped. Licence resolution and free
        publication-type backfill still run.

        **Tier 0 — free CSL promotion**

        Before paid lookups, the tool promotes an existing WoS or Scopus
        identifier from the record's `csl` JSON metadata when that identifier is
        still missing. This runs without a paid API key.

        ---
        **Tier 1 — Identifier enrichment (Starter API key)**
        
        For each record not skipped as already enriched, the tool:
         1. **Surveys** existing fields — if WoSId and PubMedID are both present,
            Starter makes no further calls. Other enabled tiers still run.
         2. **Looks up by DOI** — calls Clarivate `/documents?q=DO=<doi>` while
            a WoS ID or PubMed ID is still missing.
         3. **Falls back to UID lookup** — for records with a WoS UT but no
            PMID, calls `/documents/{uid}`. Unsupported UT prefixes are skipped.
         4. **Skips PubMed PMID extraction** for WoS meeting abstracts
            (configurable); other enabled tiers can still enrich those records.
         
        ---
        **Tier 2 — Scopus enrichment (Scopus API key)**
        
        When a Scopus key is provided, for each record not skipped as already
        enriched:
         - Uses the Scopus Search API when the **Scopus ID**, **PubMed ID** or
           **article number** is missing. A DOI search is used when a DOI exists.
           Title search is a fallback only when no DOI exists and the Scopus ID
           is still missing; it also requires at least one author surname.
         - Uses the Abstract Retrieval API for any still-missing abstract,
           keywords, PubMed ID or article number when a Scopus ID is known. It is
           used directly when only those fields are missing.
         
        ---
        **Tier 3 — Metadata enrichment (Expanded API key)**
        
        For eligible WoS UTs and records not skipped as already enriched, fetches
        the full WoS record and:
         - Fills **abstract**, **author keywords**, **PubMed ID**,
           **pages/collation**, **article number**, **volume** and **issue** only
           when missing.
         - Writes **WoS subject categories**, **research areas**, **KeyWords
           Plus** and **structured funding** when Expanded returns non-empty
           values; those userfields may replace existing values.
         - Leaves the existing free-text **Funding** field untouched.
         - The Expanded response also carries **WoS editions** and an
           **early-access date**, but this version does not write them.
         
        ---
        **Tier 4 — License enrichment (Crossref, Unpaywall and Jisc Open Policy Finder)**

        Resolves one effective licence for each article while keeping the
        article-level Crossref/Unpaywall finding and the journal-level policy
        separate in the audit. An explicit article licence wins; otherwise the
        local allowlist (including **Varna Medical Forum**, **Scripta
        Scientifica Medica** and **Journal of IMAB**) or the Jisc Open Policy
        Finder policy is used by SHERPA ID, then ISSN. Conflicts retain both
        values and are marked for review. A resolved writable licence replaces
        an existing licence; **closed**, **CC0** and unmapped licences are
        audited but not written. Licence resolution still runs for
        already-enriched records. Crossref/Unpaywall article checks require the
        contact email; the local allowlist does not, and Jisc uses its own API
        key or public-page option.

        ---
        **Tier 5 - Publication type (WoS pre-check -> PubMed -> WoS/Scopus -> OpenAlex -> existing -> title/abstract/keywords)**

        Runs when at least one publication-type source is configured (Starter,
        Scopus, Expanded, PubMed or OpenAlex); otherwise it is skipped. A WoS
        `Meeting Abstract` overrides every other source, and an existing
        `Abstract` confirmed by WoS `Abstract` is kept without further checks.
        Otherwise **PubMed** classification is authoritative when available
        (specific types such as `Review` or `Case Reports` take precedence
        over `Journal Article`); then WoS and Scopus document types are
        consolidated. If those sources are still ambiguous, a **specific**
        OpenAlex work type is used; OpenAlex requires an existing OpenAlex work
        ID or a DOI and is not searched by title. A publication type already
        present in PSIR is preserved before text heuristics, and an unsupported
        existing type is left untouched. Only when the type is still absent are
        the abstract, title, and keywords checked for cues. Generic OpenAlex
        `article` and unsupported types are ignored. When no source is
        convincing, the publication type is left **blank** instead of
        defaulting to `Original article`. Backfill also works for already-enriched
        records without spending paid WoS/Scopus quota: PubMed and OpenAlex are
        free, and WoS/Scopus document types are reused only when those APIs were
        already queried for the record.

        **Output**: an XML containing only records with at least one newly
        written enrichment value (records with no changes or no resolved
        enrichment are omitted), plus an audit CSV covering every input article.
        """
    )

st.markdown("---")

# --------------------------------------------------------------------------
# Upload + run
# --------------------------------------------------------------------------
if st.session_state.result is None:
    uploaded = st.file_uploader(
        "📄 Upload PSIR XML export",
        type=["xml"],
        help="The XML export file from OMEGA-PSIR.",
    )

    if uploaded is not None:
        st.success(f"Loaded **{uploaded.name}** ({uploaded.size:,} bytes)")

    run_clicked = st.button(
        "▶ Run enrichment",
        type="primary",
        disabled=(uploaded is None),
    )

    if run_clicked and uploaded is not None:
        uploaded.seek(0)
        xml_bytes = uploaded.read()
        fname = uploaded.name

        progress_bar = st.progress(0.0, text="Initialising...")
        status_box = st.empty()

        def _progress(i, total, state):
            frac = i / total
            progress_bar.progress(
                frac,
                text=f"Article {i}/{total} · {state.psir_id[:24] or '(no id)'}"
            )
            if state.actions:
                status_box.write(
                    f"`[{i}]` `{state.psir_id[:32]}` → **{' | '.join(state.actions)}**"
                )
            elif state.notes:
                status_box.write(
                    f"`[{i}]` `{state.psir_id[:32]}` ⚠ {state.notes[0]}"
                )

        try:
            result = run_enrichment(
                xml_input=xml_bytes,
                api_key=api_key.strip() or None,
                expanded_api_key=expanded_api_key.strip() or None,
                scopus_api_key=scopus_api_key.strip() or None,
                license_email=license_email.strip() or None,
                pubmed_email=license_email.strip() or None,
                api_base=api_base.strip() or None,
                skip_meeting_abstracts=skip_meetings,
                rate_limit=rate_limit,
                expanded_rate_limit=expanded_rate_limit,
                scopus_rate_limit=scopus_rate_limit,
                license_rate_limit=license_rate_limit,
                license_cache_path=(
                    license_cache_path.strip() or None if use_license_cache else None
                ),
                jisc_api_key=jisc_api_key.strip() or None,
                license_policy_network=license_policy_network,
                input_label=fname,
                progress_cb=_progress,
            )
            progress_bar.progress(1.0, text="Done ✓")
            status_box.empty()
        except Exception as exc:
            progress_bar.empty()
            st.error(f"Enrichment failed: {exc}")
            st.exception(exc)
            st.stop()

        st.session_state.result = result
        st.session_state.run_filename = fname
        st.session_state.timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        st.rerun()

    elif uploaded is None:
        st.info("⬆ Upload a PSIR XML to get started.")

# --------------------------------------------------------------------------
# Results panel
# --------------------------------------------------------------------------
else:
    result = st.session_state.result
    base_name = st.session_state.run_filename.rsplit(".", 1)[0]
    timestamp = st.session_state.timestamp

    st.markdown("## ✅ Done")
    if result.cache_warning:
        st.warning(result.cache_warning)

    c1, c2, c3 = st.columns(3)
    c1.metric("Articles in input", result.n_articles)
    c2.metric("Records enriched", result.n_enriched)
    total_errors = (
        result.n_api_errors + result.n_expanded_errors
        + result.n_scopus_errors + result.n_license_errors
        + result.n_pubmed_errors + result.n_openalex_errors
        + result.n_policy_errors
    )
    c3.metric(
        "API errors",
        total_errors,
        delta=None if total_errors == 0 else "check audit",
        delta_color="inverse",
    )

    c4, c5, c6, c7, c8, c9, c10 = st.columns(7)
    c4.metric("Starter API calls", result.n_api_calls)
    c5.metric("Expanded API calls", result.n_expanded_calls)
    c6.metric("Scopus API calls", result.n_scopus_calls)
    c7.metric("License API calls", result.n_license_calls)
    c8.metric("PubMed API calls", result.n_pubmed_calls)
    c9.metric("OpenAlex API calls", result.n_openalex_calls)
    c10.metric("Policy API calls", result.n_policy_calls)

    if total_errors > 0:
        st.warning(
            f"There were {total_errors} API error(s). "
            "See the `notes` column in the audit table below."
        )

    if result.n_enriched == 0:
        st.info(
            "No records had a newly written enrichment value in this run. "
            "Records with no changes, unresolved lookups or skipped tiers are "
            "not in the XML; check the audit CSV before concluding they are "
            "already complete. There is nothing to import."
        )

    with st.expander("📋 How to import into PSIR", expanded=(result.n_enriched > 0)):
        st.markdown(
            """
            1. Go to **Admin Functions → Import → Import** (tested in PSIR
               5.2.12)
            2. Select the **XML** tab. Select it before configuring anything else,
               because changing the source resets the import settings.
            3. Set:
               - **Update record action**: `overwrite`
               - **Update external identifiers**: **UNCHECKED**
               - **Default field update action**: **Overwrite if not empty**
            4. Upload the corrected `psir-enrich-fields.xsl` stylesheet through
               **+ XSL transform file**, then upload the downloaded XML through
               **+ Upload XML file**.
            5. Check the import result before treating it as finished.

            This is the selective-import workflow described in `DEPLOY.md` and
            `samples/selective-import/README.md`. It preserves fields that the
            XSL does not select. Do not import this XML without the XSL.
            """
        )

    st.markdown("### 📥 Downloads")
    dc1, dc2 = st.columns(2)

    with dc1:
        xml_label = (
            f"⬇ Enrichment XML  ({result.n_enriched} record(s))"
            if result.n_enriched > 0
            else "⬇ Enrichment XML  (nothing to download)"
        )
        st.download_button(
            label=xml_label,
            data=result.output_xml_bytes,
            file_name=f"{base_name}_enriched_{timestamp}.xml",
            mime="application/xml",
            use_container_width=True,
            disabled=(result.n_enriched == 0),
        )
        st.caption(
            f"Contains only the {result.n_enriched} record(s) with at least "
            f"one new enrichment value (not all {result.n_articles} input "
            "articles). Import using the selective XSL workflow above."
        )

    with dc2:
        st.download_button(
            label=f"⬇ Audit CSV  ({len(result.audit_df)} row(s))",
            data=result.audit_df.to_csv(index=False).encode("utf-8-sig"),
            file_name=f"{base_name}_audit_{timestamp}.csv",
            mime="text/csv",
            use_container_width=True,
        )
        st.caption(
            "All input records with match type, new IDs, metadata gaps filled, "
            "WoS classification, licence and publication-type decisions, policy "
            "lookups, and any error notes."
        )

    st.markdown("### 📋 Audit table")
    st.dataframe(
        result.audit_df,
        use_container_width=True,
        hide_index=True,
        column_config={
            "enriched": st.column_config.CheckboxColumn(
                "→ XML",
                help="True if this record is in the enrichment XML",
            ),
            "skipped_pmid": st.column_config.CheckboxColumn(
                "Skip PMID",
                help="True = meeting abstract; PubMed lookup skipped",
            ),
            "had_abstract": st.column_config.CheckboxColumn(
                "Had abstract",
                help="Abstract was already in PSIR before this run",
            ),
            "new_abstract": st.column_config.CheckboxColumn(
                "Abstract added",
                help="Abstract was filled from WoS Expanded or Scopus API",
            ),
            "had_keywords": st.column_config.CheckboxColumn(
                "Had keywords",
            ),
            "new_keywords": st.column_config.CheckboxColumn(
                "Keywords added",
            ),
            "had_collation": st.column_config.CheckboxColumn(
                "Had pages",
            ),
            "had_vol": st.column_config.CheckboxColumn(
                "Had vol",
            ),
            "had_issue": st.column_config.CheckboxColumn(
                "Had issue",
            ),
            "existing_scopus": st.column_config.TextColumn("Existing Scopus", width="small"),
            "new_scopus": st.column_config.TextColumn("New Scopus", width="small"),
            "existing_license": st.column_config.TextColumn("Existing license", width="small"),
            "new_license": st.column_config.TextColumn("New license", width="small"),
            "license_url": st.column_config.TextColumn("License URL", width="medium"),
            "license_source": st.column_config.TextColumn("License source", width="small"),
            "existing_publication_type": st.column_config.TextColumn(
                "Existing publication type", width="small",
            ),
            "new_publication_type": st.column_config.TextColumn(
                "New publication type", width="small",
            ),
            "publication_type_source": st.column_config.TextColumn(
                "Publication type source", width="small",
            ),
            "existing_openalex": st.column_config.TextColumn(
                "Existing OpenAlex work", width="small",
            ),
            "openalex_types": st.column_config.TextColumn(
                "OpenAlex types", width="small",
            ),
            "title": st.column_config.TextColumn("Title", width="medium"),
            "wos_categories": st.column_config.TextColumn(
                "WoS categories", width="medium",
            ),
            "research_areas": st.column_config.TextColumn(
                "Research areas", width="medium",
            ),
            "actions": st.column_config.TextColumn("Actions", width="medium"),
            "notes": st.column_config.TextColumn("Notes", width="medium"),
        },
    )

st.markdown("---")
st.caption(
    "Built for OMEGA-PSIR 4.6.4 (MU-Varna IDs); selective-import workflow "
    "tested on 5.2.12 · "
    "Clarivate WoS Starter API · "
    "Clarivate WoS Expanded API · "
    "Elsevier Scopus API · "
    "Crossref · Unpaywall · "
    "Jisc Open Policy Finder · "
    "NCBI PubMed · OpenAlex"
)
