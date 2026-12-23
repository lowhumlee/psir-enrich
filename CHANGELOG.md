# Changelog

All notable changes to this project are documented here.

The format broadly follows Keep a Changelog, and the project uses semantic versioning when formal releases are tagged. The package version is currently `0.5.0`; the top section describes changes already present on `main` after that release.

---

## [Unreleased] — current `main`

### Added

- **Publication-type enrichment (Tier P)** — resolves and writes the OMEGA `publication_type` term for supported types: `Abstract`, `Clinical case`, `Editorial`, `Erratum`, `Letter`, `Original article`, `Proceedings Paper`, and `Review`.
  - A WoS `Meeting Abstract` document type overrides every other source, including PubMed, Scopus, existing types, and text cues. An existing `Abstract` confirmed by WoS `Abstract` is preserved without further checks; generic WoS `Abstract` alone does not override a different existing type.
  - Otherwise PubMed classifications are authoritative when a PMID/DOI resolves; specific types such as `Review` take precedence over generic `Journal Article`.
  - Otherwise WoS and Scopus document types are consolidated. OpenAlex work types are then checked via an existing `OpenAlexId` or DOI (no title search), only when higher-precedence sources did not produce a recognized type; specific OpenAlex types map to OMEGA, while generic `article` is ignored. An existing PSIR type is preserved ahead of heuristics; title, abstract, and keyword heuristics fill only an absent type.
  - The text classifier combines review, clinical-case, and original-study signals across title, abstract, and keywords, with guards for protocol references/completed protocols, review-of-case-reports, and unsupported `Editorial note` wording.
  - Unresolved records are now left blank instead of defaulting to `Original article`; the audit uses `publication_type_source = unresolved` and no publication-type element is inserted. Review title cues such as a leading `A review` or `Review of ...` are recognized.
  - Preserves the canonical `systemName`, writes the canonical English `nameEN`, completes the OMEGA term structure, rewrites incorrect terms, and inserts missing ones.
  - PubMed publication types are fetched through free NCBI E-utilities and OpenAlex work types through the free OpenAlex API, both using the configured contact email and including already-enriched records. WoS/Scopus document types are captured from lookups already being made and never trigger extra paid quota solely for type backfill.
  - `Editorial note` has no supplied OMEGA term and is skipped.
- **License tier (Tier L)** — combines article-level Crossref + Unpaywall lookup by DOI with journal-level open-access policy, keeping `article_level` and `journal_policy` separate in the audit and retaining both values on conflict.
  - Precedence: unambiguous article-level licence (`crossref`/`unpaywall`), then the local ISSN/e-ISSN allowlist, then Jisc Open Policy Finder by SHERPA ID or ISSN/e-ISSN, otherwise `needs_review`. The allowlist seeds **Varna Medical Forum** (`1314-8338`, `2367-5519`) and **Scripta Scientifica Medica** (`0582-3250`, `1314-6408`) as `CC BY`, and **Journal of IMAB** (`1312-773X`) as `CC BY-SA`; unverified *Varna Medical Journal* is not mapped.
  - Jisc API lookups require a key (`--jisc-api-key` / `JISC_API_KEY`); the optional keyless fallback reads public pages by SHERPA ID (`--license-policy-network`). Lookup results are cached in SQLite by DOI, SHERPA ID, and normalized ISSN with a 30-day default TTL.
  - A specific article-level licence wins; if it differs from the journal policy, `license_policy_conflict` is set and both facts are preserved. Crossref/Unpaywall disagreements leave no article-level winner and can fall back to journal policy. A disagreement is recorded, never guessed.
  - Writes the matching OMEGA `licence_type` term (`CC_BY`, `CC_BY_SA`, `CC_BY_ND`, `CC_BY_NC`, `CC_BY_NC_ND`, `CC_BY_NC_SA`, `otherOpenLicence`) into `<ns2:licence>`. Existing matching terms are skipped and differing terms overwritten; `closed`, `CC0`, generic-open article findings and terms without an OMEGA mapping are audited without being written as resolved licences. Records enriched by earlier runs are included.
- NCBI PubMed DOI fallback after Clarivate Starter DOI lookup fails. PubMed-only DOI records can now receive:
  - `PubMedID = <PMID>`
  - `WoSId = MEDLINE:<PMID>`
- Starter DOI lookup now tries `db=WOS` first and then `db=MEDLINE` before falling back to NCBI PubMed.
- CSL WoS extraction now reads publication WoS IDs from CSL `note` / `annote`, not only CSL `id`. This supports values such as:
  - `Web of Science ID: WOS:000308718600143`
  - `Web of Science ID: CABI:20183028270`
- Expanded publication issue fallback now maps supplement and special issue metadata into PSIR `<no>` when a regular issue is absent:
  - `supplement = 1` → `Suppl 1`
  - `supplement = 1`, `special_issue = SI` → `Suppl 1, SI`
- Added tests for:
  - CSL note WoS extraction
  - PubMed fallback producing `MEDLINE:<PMID>`
  - robust funding extraction
  - supplement/special issue handling
  - `wos_fund_text` overwrite behavior

### Changed

- The CLI now falls back through `--license-email`, `OPENALEX_EMAIL`, `NCBI_EMAIL`, and its built-in contact address, so free Crossref/Unpaywall, PubMed, and OpenAlex lookups run in a normal CLI invocation without a paid key. `--no-api` remains the explicit offline switch and also disables the cache and policy-page lookups.
- Raw WoS funding text is now always written or overwritten in `wos_fund_text` when available. The generic PSIR `Funding` userfield is preserved and no longer suppresses `wos_fund_text`.
- Documentation now distinguishes:
  - generic PSIR `Funding`
  - WoS raw funding text: `wos_fund_text`
  - structured WoS agencies: `wos_grant_agencies`
  - structured WoS grant IDs: `wos_grant_ids`
- README and deployment guidance now describe the actual secrets:
  - `WOS_API_KEY`
  - `WOS_EXPANDED_API_KEY`
  - `NCBI_EMAIL`
  - `OPENALEX_EMAIL` (license tier contact email)
  - `JISC_API_KEY` (optional Open Policy Finder API key; the GUI can use public SHERPA-ID pages instead)

### Fixed

- Publication-type resolution no longer assigns `Original article` when evidence is missing or only OpenAlex's generic `article` type is available; ambiguous records stay blank. Review detection now recognizes leading-title forms such as a paper titled `A review of ...`.
- Publication-type resolution now preserves an existing PSIR type ahead of text heuristics. This fixes already-enriched records whose existing canonical `Abstract` record was incorrectly replaced by `Original article` when the WoS document type could not be retrieved because paid tiers were skipped. Heuristics now apply only when the type is absent.
- Renamed `tests/test_enrich,py` → `tests/test_enrich.py` (the comma made pytest silently skip the whole file) and fixed the two stale tests it exposed.
- Aligned package version: `__init__.py` and client `User-Agent` now report `0.5.0`, matching `pyproject.toml`.
- Expanded funding extraction no longer crashes when `fund_ack` is `None` or malformed.
- Clarified that `CABI` IDs may be stored as WoS IDs but are not eligible for Expanded `/id` lookup.
- The licence cache is now optional at runtime. If its parent directory cannot be created or the SQLite database cannot be opened (for example with Windows `[WinError 5] Access is denied` under `%USERPROFILE%\.psir-enrich`), enrichment continues without disk caching for that run and the CLI prints a stderr warning or the GUI displays one in the results panel. Other enrichment errors are still reported normally. Caller-supplied cache objects keep their existing lifecycle semantics.
- Corrected the documented test command to run the active full suite instead of silently skipping a file:
  - `python -m pytest tests/ -v`
- CI now runs the full test suite on Python 3.10–3.13 across Linux, Windows, and macOS, followed by a CLI smoke test and an `app.py` import check.
- Corrected operator documentation for optional credentials, CLI defaults, no-key and `--no-api` behavior, GUI password/secrets handling, licence-cache fallback and workarounds, selective-import settings, and current test/CI commands. Removed deployment claims for files and images that do not exist.

---

## [0.4.0] — 2026-05-12

### Added

- **WoS Expanded API client** (`wos_expanded_client.py`) for full-record enrichment through `GET /id/{uid}?optionView=FR`.
- Optional `WOS_EXPANDED_API_KEY` support.
- Metadata fill from Expanded records:
  - `abstractEN`
  - `keywordsEN`
  - `collation`
  - journal issue `vol`
  - journal issue `no`
- WoS subject classification fields:
  - `wos_categories`
  - `wos_research_areas`
- KeyWords Plus field:
  - `wos_keywords_plus`
- Structured funding fields:
  - `wos_grant_agencies`
  - `wos_grant_ids`
- `EnrichmentResult` counters for Starter and Expanded calls/errors.

### Fixed

- MEDLINE / BCI / BIOABS / BIOSIS / CCC / DIIDW / DRCI / ZOOREC / PPRN prefixes are eligible for Expanded `/id` lookup where supported. `CABI` and `WOK` remain unsupported by Expanded `/id`.

---

## [0.3.5] — 2026-05-08

### Fixed

- **Duplicate indicators in output XML**: citation counts and other indicator elements could appear twice in enriched output. Fixed by deep-copying enriched articles before appending them to the output collection.

---

## [0.3.4] — 2026-05-08

### Fixed

- **HTTP 400 on unsupported Starter UID lookup**: records with prefixes unsupported by Starter `/documents/{uid}` now skip UID lookup and log a clear audit note. DOI lookup remains available.

---

## [0.3.3] — 2026-05-08

### Fixed

- `norm_wos_ut()` accepts known WoS collection prefixes such as `MEDLINE`, `CABI`, `BCI`, `BIOABS`, `BIOSIS`, `CCC`, `DIIDW`, `DRCI`, `ZOOREC`, `PPRN`, and `WOK`.
- Legacy `ISI:` is normalized to `WOS:`.
- Non-WoS identifiers such as Zotero keys and Scopus IDs are rejected.

---

## [0.3.2] — 2026-05-08

### Fixed

- Zotero/CSL keys are no longer treated as WoS IDs. Values such as `milkov2026posturographic` are rejected and fall through to API lookup.

---

## [0.3.1] — 2026-05-08

### Fixed

- Output XML now contains only enriched records, not the entire original collection.
- Streamlit results persist after download button clicks using `st.session_state`.

---

## [0.3.0] — 2026-05-07

### Fixed

- Replaced the older custom patch format with a PSIR-compatible `<collection>` XML output.

### Changed

- PubMedID dictionary UUID is auto-detected from input XML.
- Output filename changed from patch-style naming to enriched XML naming.
- GUI added import instructions.
- `EnrichmentResult.patch_xml_bytes` renamed to `output_xml_bytes`.

---

## [0.2.1] — 2026-05-07

### Fixed

- UID lookup URL construction now preserves and URL-encodes the full `<DB>:<id>` identifier.
- Replaced deprecated Streamlit `use_container_width=True` usage where applicable.

### Added

- Regression tests for Starter client URL construction.

---

## [0.2.0] — 2026-05-07

### Added

- Streamlit web GUI.
- Streamlit Community Cloud deployment support.
- `.streamlit/config.toml` and secrets template.
- Deployment guide.

### Changed

- Shared enrichment pipeline extracted into `enrich.py`.

---

## [0.1.0] — 2026-05-07

### Added

- Initial public release.
- Reads OMEGA-PSIR XML exports.
- CSL WoS promotion.
- Clarivate WoS Starter API client.
- Enriched XML output.
- Audit CSV.
- Meeting abstract PMID exclusion.
- Unit/integration tests.
