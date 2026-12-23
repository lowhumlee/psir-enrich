# psir-enrich

**Enrich OMEGA-PSIR publication XML records with Web of Science identifiers, PubMed IDs, Scopus IDs, selected WoS Expanded metadata, publication type, and Creative Commons license information (Crossref, Unpaywall and Jisc Open Policy Finder).**

`psir-enrich` provides a Streamlit GUI for routine use and a CLI for batch work. It was built for the OMEGA-PSIR 4.6.4 installation at the Medical University of Varna, with MU-Varna dictionary UUIDs.

---

## Current capabilities

For each `<ns2:article>` in a PSIR XML export, the tool builds an audit trail and, when needed, writes an output `<collection>` containing only the enriched records.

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
6. Falls back to NCBI PubMed ESearch when Clarivate does not resolve the DOI but PubMed does. In that case it stores:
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

For page locations, WoS `page.begin` / `page.end` are mapped to PSIR `<collation>`. If the record has no pages, the tool will use the WoS article number (when present) as `<articleNo>`. Note: article numbers returned by Expanded are now written into the output whenever the Expanded API supplies one (subject to not overwriting an existing `articleNo` in the source XML). **`articleNo` and `collation` can coexist in the output.**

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

### License enrichment (Crossref, Unpaywall and Jisc Open Policy Finder)

When a contact email is provided (`--license-email` / `OPENALEX_EMAIL` or `NCBI_EMAIL` env var / GUI field, default `sglinkov@gmail.com` — the same address is used for NCBI PubMed lookups), records with a DOI are checked in the free [Crossref](https://api.crossref.org/works/{doi}) and [Unpaywall](https://api.unpaywall.org/v2/works/{doi}) APIs. Article-level findings and the journal-level open-access policy are kept separately in the audit (`article_license`, `journal_license_policy` and `license_reconciliation`); one never silently hides the other.

The effective licence follows this precedence:

1. An explicit, unambiguous article-level licence from Crossref, Unpaywall, or both.
2. A local allowlist match by normalized ISSN/e-ISSN. The seeded entries are **Varna Medical Forum** (`1314-8338`, `2367-5519`) and **Scripta Scientifica Medica** (`0582-3250`, `1314-6408`), both `CC BY`, and **Journal of IMAB** (`1312-773X`), `CC BY-SA`; all use high confidence. No unverified *Varna Medical Journal* mapping is included.
3. A journal policy from [Jisc Open Policy Finder](https://openpolicyfinder.jisc.ac.uk), looked up by SHERPA ID first and then by ISSN/e-ISSN. The first published licence is used; an API key is required for this lookup. Without a key, the optional public-page fallback works only by SHERPA ID. Request an API key from `help@jisc.ac.uk` with the subject "Open policy finder API request".
4. Otherwise the effective licence is empty and the record is marked `needs_review`.

A specific article-level licence wins. If it differs from the journal policy, rewriting still uses the article-level licence, but `policy_conflict` is set, both values are retained, and the record is marked `needs_review`. A disagreement between Crossref and Unpaywall leaves no article-level winner; the error is recorded and the journal policy may still supply the effective licence. A generic-open article finding does not fall back to the journal policy. `closed`, `CC0` and unmapped terms are audited but not written as resolved licences.

- Writes/replaces the `<ns2:licence>` term block with a writable effective licence. Slugs with no OMEGA term (e.g. `cc0`) are skipped with an audit note; non-CC open values map to `otherOpenLicence`.
- If PSIR already carries the same licence term, the record is skipped; if it carries a different one, it is overwritten. Records enriched by earlier tool versions are included.
- Only version-of-record terms count on the Crossref side; TDM-only entries are ignored. On the Unpaywall side, `other-oa` / `implied-oa` map to generic open access.
- Both article APIs identify callers by email, so a real address (not `example.*`) is required.

Journal-policy lookups are cached in SQLite (article lookups by DOI, journal lookups by SHERPA ID and normalized ISSN; default TTL 30 days). The default path is `PSIR_LICENSE_CACHE` if set, otherwise `~/.psir-enrich/license_cache.sqlite3`. Use `--license-cache PATH` / `--no-license-cache` or the GUI's Advanced panel to select or disable it. Set the Jisc API key with `--jisc-api-key` or `JISC_API_KEY`; enable keyless SHERPA-ID public-page lookups with `--license-policy-network`. Without either option, only the local allowlist is used for journal policy.

### Publication-type enrichment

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

Publication-type lookups use the same contact email as the license tier (`--license-email`, then `OPENALEX_EMAIL`, then `NCBI_EMAIL`, then the built-in default contact address), via NCBI PubMed E-utilities and the OpenAlex API. A real email address (not `example.*`) is required for OpenAlex; invalid addresses are noted in the audit and skip OpenAlex. Programmatic callers can omit the email to disable these lookups.

### Output files

Each run produces:

- enriched XML containing only changed records
- audit CSV containing all input records and the action/skip reason for each one

---

## Quick GUI use

1. Upload a PSIR XML export.
2. Paste a Clarivate Starter API key, or leave it blank for CSL-only enrichment.
3. Optionally paste a WoS Expanded API key for metadata enrichment.
4. Optionally paste an Elsevier Scopus API key for Scopus enrichment.
5. Optionally enter a contact email to enable the free license tier (Crossref/Unpaywall) and PubMed/OpenAlex publication-type lookups.
6. Optionally add a Jisc Open Policy Finder API key, or allow keyless SHERPA-ID public-page lookups for journal policies.
7. Set or disable the SQLite license cache under **Advanced** if needed.
8. Click **Run enrichment**.
9. Download the enriched XML and audit CSV.

---

## Importing enriched XML into OMEGA-PSIR

For the selective XSL import tested by the user in **OMEGA-PSIR 5.2.12**, use:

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
