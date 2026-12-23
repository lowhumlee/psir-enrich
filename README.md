# psir-enrich

**Enrich OMEGA-PSIR publication XML records with Web of Science identifiers, PubMed IDs, Scopus IDs, selected WoS Expanded metadata, publication type, and Creative Commons license information (Crossref, Unpaywall and Jisc Open Policy Finder).**

`psir-enrich` provides a Streamlit GUI for routine use and a CLI for batch work. It was built for the OMEGA-PSIR 4.6.4 installation at the Medical University of Varna, with MU-Varna dictionary UUIDs; the selective import workflow has also been tested on OMEGA-PSIR 5.2.12.

> **Version status.** The package metadata still reports **0.5.0**. The licence tier (Tier L), publication-type tier (Tier P), and the optional free PubMed/OpenAlex lookups described below are present on `main` after that release but are **not part of a tagged release yet**. See [CHANGELOG.md](CHANGELOG.md) for the unreleased changes.

---

## Current capabilities

For each `<ns2:article>` in a PSIR XML export, the tool builds an audit trail and writes an output `<collection>` containing only records that received at least one new enrichment value. Unchanged, unresolved, and skipped records are still listed in the audit CSV; their absence from the XML does not mean the input was complete.

No paid API key is required. Without WoS or Scopus keys, the tool still promotes WoS/Scopus identifiers already present in CSL metadata and applies the local journal-licence allowlist. In a normal run the CLI and GUI also use the configured (or built-in default) contact address for the free Crossref/Unpaywall, PubMed, and OpenAlex lookups. `--no-api` disables all external API requests, journal-policy page lookups, and the disk cache, while still running those local steps. In the GUI, clearing the contact-email field disables the free article and publication-type lookups but not the local allowlist or Jisc policy lookups.

### Identifier enrichment

1. Reads direct article-level `<extid>` blocks for `WoSId`, `ScopusId`, and `PubMedID`.
2. Promotes publication WoS IDs already present in CSL JSON:
   - `id`: `WOS:...`, `CABI:...`, `MEDLINE:...`, etc.
   - `note` / `annote`: text such as `Web of Science ID: WOS:...` or `Web of Science ID: CABI:...`.
3. Promotes Scopus IDs already present in CSL JSON:
   - `URL`: scopus.com record links (`2-s2.0-...` or `/publications/...`)
   - `id` / `note` / `annote`: explicitly labelled Scopus IDs
4. Searches DOI through Clarivate Starter API:
   - first `db=WOS`
   - then `db=MEDLINE`, when available through the plan/API response.
5. Searches DOI through Scopus Search API:
   - Returns Scopus document ID, PubMed ID, and article number in one call.
   - Falls back to title-based search when DOI is absent.
6. As part of the Starter lookup, falls back to NCBI PubMed ESearch when Clarivate does not resolve the DOI but PubMed does. In that case it stores:
   - `PubMedID = <PMID>`
   - `WoSId = MEDLINE:<PMID>`
7. For records with a known supported WoS UT but missing PMID, tries Starter UID lookup.
8. Skips PubMed lookup for meeting abstracts by default, but still stores available WoS identifiers.

### Expanded metadata enrichment

When a WoS Expanded API key is provided, records with an eligible UT are fetched through Expanded `/id/{uid}?optionView=FR`.

The tool fills these fields only when missing in PSIR (or when the Expanded API provides a value and the field is absent):

- `abstractEN`
- `keywordsEN`
- `collation` (page range derived from WoS `page.begin` / `page.end`)
- `articleNo` (written when the WoS Expanded record provides an article number and the source does not already have one)
- journal issue `vol`
- journal issue `no`

For page locations, WoS `page.begin` / `page.end` are mapped to PSIR `<collation>`. WoS article numbers returned by Expanded are written into the output whenever the Expanded API supplies one (subject to not overwriting an existing `articleNo` in the source XML). **`articleNo` and `collation` can coexist in the output.**

For issue number, WoS `issue` is preferred. If there is no regular issue, supplement/special issue values are mapped to PSIR `<no>`, for example:

- `supplement = 1` → `Suppl 1`
- `supplement = 1`, `special_issue = SI` → `Suppl 1, SI`

The tool writes or updates these WoS-derived userfields:

- `wos_categories`
- `wos_research_areas`
- `wos_keywords_plus`
- `wos_grant_agencies`
- `wos_grant_ids`
- `wos_fund_text`

`wos_fund_text` is always written or overwritten from WoS funding text when available. The generic PSIR `Funding` userfield is left untouched.

### Scopus metadata enrichment

When a Scopus API key is provided:

- Fills missing `ScopusId` (numeric format) via the Scopus Search API.
- If `abstractEN` or `keywordsEN` are missing, fetches them via the Scopus Abstract Retrieval API (`view=FULL`).
- Extracts `articleNo` from `prism:startingPage` / `prism:endingPage` / `prism:articleNumber` or the bibrecord `pagerange`.
- Extracts `PubMedID` when available in the Scopus record.

### License enrichment (unreleased Tier L: Crossref, Unpaywall and Jisc Open Policy Finder)

When a contact email is provided (CLI: `--license-email`, then `OPENALEX_EMAIL`, then `NCBI_EMAIL`, then the built-in default contact address; GUI: `st.secrets["OPENALEX_EMAIL"]`, then `OPENALEX_EMAIL`, then `NCBI_EMAIL`, then the built-in default), records with a DOI are checked in the free [Crossref](https://api.crossref.org/works/{doi}) and [Unpaywall](https://api.unpaywall.org/v2/works/{doi}) APIs. Article-level findings and the journal-level open-access policy are kept separately in the audit (`article_license`, `journal_license_policy`, and the effective result in `license_effective`/`license_status`); one never silently hides the other. Conflicts are recorded in `license_policy_conflict` and `license_conflict_details`.

The effective licence follows this precedence:

1. An explicit, unambiguous article-level licence from Crossref, Unpaywall, or both.
2. A local allowlist match by normalized ISSN/e-ISSN. The seeded entries are **Varna Medical Forum** (`1314-8338`, `2367-5519`) and **Scripta Scientifica Medica** (`0582-3250`, `1314-6408`), both `CC BY`, and **Journal of IMAB** (`1312-773X`), `CC BY-SA`; all use high confidence. No unverified *Varna Medical Journal* mapping is included.
3. A journal policy from [Jisc Open Policy Finder](https://openpolicyfinder.jisc.ac.uk), looked up by SHERPA ID first and then by ISSN/e-ISSN. The first published licence is used. A Jisc API key enables lookups by SHERPA ID or ISSN/e-ISSN; without a key, the optional public-page fallback works only by SHERPA ID. Request an API key from `help@jisc.ac.uk` with the subject "Open policy finder API request".
4. Otherwise the effective licence is empty and the record is marked `needs_review`.

A specific article-level licence wins. If it differs from the journal policy, rewriting still uses the article-level licence, but `license_policy_conflict` is true, `license_conflict_details` retains both values, and `license_status` is `needs_review`. A disagreement between Crossref and Unpaywall leaves no article-level winner; the error is recorded and the journal policy may still supply the effective licence. A generic-open article finding does not fall back to the journal policy. `closed`, `CC0` and unmapped terms are audited but not written as resolved licences.

- Writes/replaces the `<ns2:licence>` term block with a writable effective licence. Slugs with no OMEGA term (e.g. `cc0`) are skipped with an audit note; non-CC open values map to `otherOpenLicence`.
- If PSIR already carries the same licence term, the record is skipped; if it carries a different one, it is overwritten. Records enriched by earlier tool versions are included.
- Only version-of-record terms count on the Crossref side; TDM-only entries are ignored. On the Unpaywall side, `other-oa` / `implied-oa` map to generic open access.
- Both article APIs identify callers by email, so a real address (not `example.*`) is required.

Licence lookups are optionally cached in SQLite (article lookups by DOI, journal policy lookups by SHERPA ID and normalized ISSN; default TTL 30 days). The default path is `PSIR_LICENSE_CACHE` if set, otherwise `~/.psir-enrich/license_cache.sqlite3`. Use `--license-cache PATH`, `--no-license-cache`, or the GUI's Advanced panel to select a different file or disable the cache. If the cache cannot be opened or created (for example, the home directory is not writable by the running process), enrichment **continues without caching**. The CLI prints a warning to stderr and the GUI shows it with the results; set `PSIR_LICENSE_CACHE` or choose a writable path to keep caching enabled. Set the Jisc API key with `--jisc-api-key` or `JISC_API_KEY`; enable keyless SHERPA-ID public-page lookups with `--license-policy-network`. Without either option, Jisc is not queried and the local allowlist applies; an enabled cache can still reuse a Jisc policy from an earlier lookup.

### Publication-type enrichment (unreleased Tier P)

When a source lookup is available, the tool also resolves the article's OMEGA `publication_type` term:

- **WoS `Meeting Abstract` overrides everything.** A record whose Web of Science document type includes `Meeting Abstract` is classified as `Abstract`, even when PubMed, Scopus, an existing type, or text cues suggest another type. No PubMed or OpenAlex lookup is needed once WoS supplies this type.
- **An existing `Abstract` confirmed by WoS `Abstract` is a no-op.** If the record already carries the canonical `abstractExtended` / `Abstract` type and WoS also says `Abstract`, the existing type is preserved without further PubMed, OpenAlex, or text checks. A generic WoS `Abstract` does not override a different existing type on its own.
- **PubMed is authoritative otherwise.** When a PMID or DOI can be resolved in PubMed, its publication-type classifications determine the OMEGA type. Specific classifications win over the generic `Journal Article`, so a record carrying both `Journal Article` and `Review` is written as `Review`.
- **Otherwise WoS and Scopus are consolidated.** Recognized WoS/Scopus document types are combined, generic types are dropped in favor of specific ones, and the highest-priority supported type is chosen. PubMed remains authoritative over both.
- **OpenAlex is then checked** when the record has an existing `OpenAlexId` or a DOI, without title searches, and only when PubMed/WoS/Scopus did not already supply a recognized type. Specific OpenAlex work types are mapped to OMEGA (for example `review` → `Review`, `editorial` → `Editorial`, `erratum` → `Erratum`, `letter` → `Letter`, `conference-paper` → `Proceedings Paper`); OpenAlex's generic `article` type is ignored. This check runs after PubMed/WoS/Scopus and before the existing-type and text fallbacks. The free OpenAlex API shares a limited daily budget, so contact-email configuration is required and every call is paced and logged.
- **An existing PSIR type is preserved before text heuristics.** Once PubMed/WoS/Scopus/OpenAlex have not supplied a recognized type, a classified type already present in PSIR is kept and the audit records `publication_type_source = existing`. An unsupported existing type is left untouched. Text heuristics never overwrite an existing classification; this protects manually curated types and existing `Abstract` records whose WoS document type was not fetched (for example because paid tiers were skipped for an already-enriched record).
- **Text is the final fallback for an absent type.** If no source supplies a recognized type and the record has no existing publication type, the article's abstract (preferring newly fetched text), title, and keywords are checked for publication-type cues, such as `case report`, `letter to the editor`, or `proceedings`. The classifier combines study signals across those three fields: review labels and review methods, clinical case wording, and original-study designs/methods. Cues that describe a protocol about a study (for example adherence to a trial protocol) are not mistaken for protocol-only publications, and completed or reported results still count as original research.
- **Unresolved records are left blank.** There is no default `Original article` fallback. When neither a source nor the title/abstract/keywords supply a recognized type, an absent publication type stays absent and the audit records `publication_type_source = unresolved`. An unsupported existing type is left untouched rather than guessed. `Editorial note` has no OMEGA term in the supplied dictionary and is skipped.
- **The complete OMEGA term is written.** The tool keeps the canonical `systemName`, writes the canonical English `nameEN`, and completes the term structure and ownership. Correct terms are left unchanged; incorrect terms are replaced; absent terms are inserted.
- **PubMed and OpenAlex lookups are free and also backfill earlier records.** Publication-type resolution runs for already-enriched records when a source lookup is configured. WoS/Scopus types are captured only from lookups already being made for identifier or metadata enrichment; the tool does not spend paid WoS/Scopus quota solely on publication-type backfill. OpenAlex lookups are separate optional free calls, controlled by the same contact email.
- **Only supported types are written:** `Abstract`, `Clinical case`, `Editorial`, `Erratum`, `Letter`, `Original article`, `Proceedings Paper`, and `Review`.

Publication-type lookups use the same contact email as the license tier (`--license-email`, then `OPENALEX_EMAIL`, then `NCBI_EMAIL`, then the built-in default contact address), via NCBI PubMed E-utilities and the OpenAlex API. A real email address (not `example.*`) is required for OpenAlex; invalid addresses are noted in the audit and skip OpenAlex. PubMed only checks that the address is non-empty. Programmatic callers can omit the email to disable these lookups.

### Output files

Each run produces:

- an enriched XML patch `<collection>` containing only records that received at least one new enrichment value
- an audit CSV containing every input record and its action/skip reason

A skipped record in the audit is not an error. If a run cannot resolve every source, review `needs_review`/unresolved rows before importing the XML. Save the XML and audit from the results panel before starting a new run.

---

## Quick GUI use

1. Open the Streamlit app and enter any API keys or contact email you want to use in the sidebar. All are optional.
2. Optionally add a Jisc Open Policy Finder API key and tick **Look up journal policies on Jisc public pages** for keyless SHERPA-ID page lookups.
3. Upload a PSIR XML export.
4. Choose a Starter plan tier and, if desired, whether to skip PubMed lookups for meeting abstracts.
5. Under **Advanced**, adjust rate limits and the SQLite licence/journal-policy cache path, or disable the cache.
6. Click **Run enrichment**.
7. Review any warning shown with the results, then download the enriched XML and audit CSV.

---

## Importing enriched XML into OMEGA-PSIR

For the selective XSL import tested by the user in **OMEGA-PSIR 5.2.12**, use:

- Start at **Admin Functions → Import → Import**.
- **Update record action:** `overwrite`
- **Default field update action:** **Overwrite if not empty**
- **Field update options:** no rules; the green plus is not required for the tested workflow
- **Force record status:** `Do not change`

The tested setup leaves **Update external identifiers** and **Update indicators** unchecked. Select the **XML** tab before configuring the import, because changing the source resets settings. Upload the corrected [XSL stylesheet](samples/selective-import/psir-enrich-fields.xsl) through **+ XSL transform file**, then the enriched XML through **+ Upload XML file**. The UI appeared busy after XSL upload in the user's test and resumed when the XML was supplied. Check the completion result before treating the import as finished.

The stylesheet selects the enrichment fields while retaining required journal context. **Keep `journalissue/issueDate`, `evaluationYear`, and the complete nested `journalseries` subtree.** Omitting the issue date reset the year to `0`; omitting Journal series erased its link during testing. The year fix was confirmed by the user. The corrected Journal series preservation has been checked locally and awaits a reported PSIR retest. Retained context can also be processed by the global overwrite action.

Use a saved enriched export containing the correct year and Journal series to restore values already lost. Import one test record and compare a fresh export, including unrelated identifiers/custom fields, since repeated-list merging is not fully established by this sample. **Add new values** has not been validated as a substitute for replacing non-empty values.

See the [complete sample instructions and field list](samples/selective-import/README.md), including the [stripped enrichment input](samples/selective-import/test_richy_stripped.xml). The stripped input preserves issue year and Journal series; importing it with non-empty overwrite does not reliably clear existing database values.

## Run locally

```bash
git clone https://github.com/lowhumlee/psir-enrich.git
cd psir-enrich
python -m pip install -e ".[gui]"
streamlit run app.py
```

Python 3.10 or newer is required. The CLI entry point is `psir-enrich`; see [DEPLOY.md](DEPLOY.md) for deployment, API-key configuration, and CLI examples.

## Tests

```bash
python -m pip install -e ".[dev]"
python -m pytest tests/ -q
```

The test suite uses mocked API responses and real tracked fixtures; no API keys are required. CI runs the full suite on Python 3.10–3.13 across Linux, Windows, and macOS.