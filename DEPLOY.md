# Deployment guide

This guide covers local installation, the Streamlit GUI, CLI usage, credentials,
caching, and selective import into OMEGA-PSIR.

The package version is `0.5.0`. The `main` branch also contains untagged work
on publication types (Tier P), article/journal licence reconciliation (Tier L),
and free PubMed/OpenAlex lookups. See [README.md](README.md) and
[CHANGELOG.md](CHANGELOG.md) for the current feature state. The selective-import
sample documents tested PSIR 5.2.12 settings and the 4.6.4 MU-Varna UUID
mapping.

## 1. Prerequisites

- Python 3.10 or newer
- Git (for installing from a checkout)
- Network access for the services you use (`--no-api` disables all external requests)

No paid API key is required for a useful run. A paid Clarivate Starter,
Clarivate Expanded, or Elsevier Scopus key is optional. Crossref/Unpaywall
article-licence lookups, PubMed and OpenAlex publication-type lookups, Jisc
Open Policy Finder lookups, and the built-in local licence allowlist need no
paid key. Crossref/Unpaywall, PubMed and OpenAlex use a contact email; Jisc
uses an API key or its public pages.

Without either paid identifier key, existing CSL WoS and Scopus identifiers are
still promoted locally. The three paid APIs are independent:

- **Starter** finds WoS UT and PubMed IDs.
- **Scopus** fills Scopus IDs and can fill missing abstracts, keywords, PubMed
  IDs, and article numbers.
- **Expanded** fills WoS metadata such as abstracts, keywords, pages, volume,
  issue, subject categories, research areas, KeyWords Plus, and structured
  funding.

## 2. Local installation

The project uses a `src` layout. Install it in editable mode so the CLI and
tests use your working tree.

Windows PowerShell:

```powershell
git clone <repository-url> psir-enrich
Set-Location psir-enrich
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev,gui]"
```

macOS or Linux:

```bash
git clone <repository-url> psir-enrich
cd psir-enrich
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev,gui]"
```

If PowerShell refuses to run the activation script, either use
`.\.venv\Scripts\python.exe` directly or run:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
```

`requirements.txt` contains `-e .` plus Streamlit for GUI deployments. The
`[gui]` extra installs Streamlit; `[dev]` installs pytest, coverage, and the
HTTP test helpers.

## 3. Run the tests

```powershell
python -m pytest tests/ -v
```

The suite covers the three paid tiers, licence reconciliation, publication
types, cache fallback, and CLI behavior. CI runs the full suite on Ubuntu,
Windows, and macOS with Python 3.10-3.13, then runs an offline CLI smoke check
and imports `app.py` to catch GUI startup errors. Run the full suite without
ignoring any test module.

An offline CLI smoke check is:

```powershell
psir-enrich -i tests\fixtures\mini.xml -o p.xml --no-api
```

## 4. Run the Streamlit GUI

```powershell
streamlit run app.py
```

Open the local URL shown by Streamlit. The GUI lets you:

- Provide optional Starter, Expanded, Scopus, and Jisc API keys.
- Set the contact email used for free Crossref/Unpaywall, PubMed, and OpenAlex
  lookups.
- Choose the Starter plan tier, skip or include PubMed lookups for WoS meeting
  abstracts, and adjust the Starter, Expanded, Scopus, and licence API intervals
  under **Advanced**.
- Enable or disable the SQLite licence/journal-policy cache and choose its file
  under **Advanced**.
- Upload a PSIR XML export, run enrichment, then download the XML and audit CSV.

The **Look up journal policies on Jisc public pages** checkbox is in the sidebar.
Jisc API-key lookups can use SHERPA ID, ISSN, or e-ISSN; keyless public-page
lookups work only when a numeric SHERPA ID is available. The public-page path is
rate-limited to at least one second between requests.

The GUI has no `--no-api` switch. For a guaranteed no-external-network GUI run,
clear the Starter, Expanded, Scopus, and Jisc keys and the contact email, and
leave the Jisc public-page checkbox off. The local allowlist and cached policy
results can still be used. To also avoid disk access, untick the cache option.

Streamlit Community Cloud is not an official hosted deployment. If you host it
yourself there, deploy the branch containing the code and keep
`requirements.txt` with its `-e .` line. Put credentials in the app's secret
settings, for example:

```toml
WOS_API_KEY = ""
WOS_EXPANDED_API_KEY = ""
SCOPUS_API_KEY = ""
JISC_API_KEY = ""
OPENALEX_EMAIL = "you@your-institution.org"
```

Streamlit secrets are the initial sidebar values. Changes made in the sidebar
apply to the current session; they do not rewrite secrets. Reboot the app after
changing secrets or dependencies. No Dockerfile or container image is included
in this repository; build one from these installation steps if your
infrastructure requires it.

## 5. Credentials and environment variables

CLI flags take precedence over environment variables. The GUI reads
`st.secrets` first, then environment variables, then built-in defaults, and
displays those values in the sidebar where they can be changed for the session.

| Variable | Purpose |
|---|---|
| `WOS_API_KEY` | Clarivate Starter API key |
| `WOS_EXPANDED_API_KEY` | Clarivate Expanded API key (separate subscription) |
| `SCOPUS_API_KEY` | Elsevier Scopus API key |
| `JISC_API_KEY` | Jisc Open Policy Finder API key (optional) |
| `OPENALEX_EMAIL` | Contact email for Crossref, Unpaywall, PubMed, and OpenAlex |
| `NCBI_EMAIL` | Fallback contact email used when `OPENALEX_EMAIL` is unset |

CLI contact-email order:

1. `--license-email`
2. `OPENALEX_EMAIL`
3. `NCBI_EMAIL`
4. The built-in project contact address

GUI contact-email order:

1. `st.secrets["OPENALEX_EMAIL"]`
2. `OPENALEX_EMAIL`
3. `NCBI_EMAIL`
4. The built-in project contact address

Use a real institutional or personal address. Syntactically invalid addresses
and placeholder domains such as `example.com`, `example.org`, and `example.net`
are rejected by the Crossref/Unpaywall and OpenAlex clients. An invalid address
causes those lookups to be skipped; the local allowlist and enabled Jisc
lookups can still run. PubMed only checks that the address is non-empty.
Clearing the GUI email field disables Crossref, Unpaywall, PubMed, and OpenAlex
lookups.

Jisc is optional:

- With `JISC_API_KEY`, the Open Policy Finder API can look up journal policies
  by SHERPA ID, ISSN, or e-ISSN.
- Without a key, public policy pages can be parsed by SHERPA ID when
  `--license-policy-network` is passed or the GUI checkbox is enabled.
- Without a key or the network option, Jisc is not queried. The local allowlist
  still works, and an enabled cache can reuse a policy cached by an earlier
  lookup.

`--no-api` disables paid APIs, free external lookups, Jisc network requests,
and cache access. Local allowlist resolution and promotion of existing CSL
WoS/Scopus identifiers still run, so `--no-api` output can contain newly
written enrichment values for records whose identifiers were already present.

## 6. CLI usage

Activate the virtual environment first, or call `.\.venv\Scripts\psir-enrich.exe`
directly.

A free-services run with a contact email:

```powershell
psir-enrich -i export.xml -o enriched.xml `
  --license-email "you@your-institution.org"
```

With paid keys, either set environment variables or pass flags:

```powershell
psir-enrich -i export.xml -o enriched.xml `
  --api-key "starter-key" `
  --expanded-api-key "expanded-key" `
  --scopus-api-key "scopus-key" `
  --jisc-api-key "jisc-key" `
  --license-email "you@your-institution.org"
```

Useful switches:

- `--plan free|subscriber|advanced` selects the Starter default interval:
  2.0 s, 0.25 s, or 0.1 s. The default is `subscriber`.
- `--rate-limit` overrides the Starter interval only. Expanded and Scopus
  intervals are adjustable in the GUI and are otherwise fixed.
- `--license-rate-limit` sets the interval for free article-licence APIs.
  Public Jisc page requests use at least 1.0 s regardless.
- `--license-policy-network` enables keyless Jisc public-page lookups.
- `--license-cache PATH` selects a cache file; `--no-license-cache` disables
  caching. See section 7.
- `--include-meeting-abstracts-pmid` forces PubMed lookups for WoS meeting
  abstracts. By default they are skipped because they rarely have PubMed
  records.

The report defaults to a sibling `.audit.csv` file; use `-r` or `--report` to
choose another path. `psir-enrich --help` lists every current option. The tool
does not automatically retry HTTP 429 responses; if one occurs, reduce the
request rate or rerun later.

Each run writes:

- An XML file containing only articles with at least one newly written
  enrichment value. Articles that were unchanged, unresolved, or skipped are
  omitted.
- A UTF-8 with BOM audit CSV containing every input article, including its
  identifiers, licence facts, publication type, actions, API-call counts, notes,
  and an `enriched` flag. API errors are recorded in the per-record notes.

## 7. Licence cache and common cache failure

Licence and journal-policy lookups use an optional SQLite cache with a 30-day
TTL. API errors and negative lookup results are not cached. The CLI enables it
by default unless `--no-api` is used, and the GUI enables it by default.

The default file is:

```text
~/.psir-enrich/license_cache.sqlite3
```

On Windows this is normally
`C:\Users\<user>\.psir-enrich\license_cache.sqlite3`. `PSIR_LICENSE_CACHE` can
set the default. It accepts either a file path or a directory path; a
suffix-less value or a value ending in a separator is treated as a directory
and gets `license_cache.sqlite3` inside it.

The cache is an optimisation, not a prerequisite. If the directory or database
cannot be created or opened, enrichment continues without caching and reports a
warning such as:

```text
Licence cache disabled: could not open 'C:\Users\...\.psir-enrich\license_cache.sqlite3' (PermissionError: ...). Enrichment continued without caching.
```

That warning is printed by the CLI on standard error and displayed by the GUI.
Continue the run, then use one of these fixes if you want caching:

- CLI: pass a writable path with `--license-cache .\.cache\license_cache.sqlite3`;
  disable caching with `--no-license-cache`.
- GUI: set **Licence cache file** under **Advanced** to a writable location, or
  untick **Cache licence and journal-policy lookups**.
- Either: set `PSIR_LICENSE_CACHE` to a writable directory or file before
  starting the process.

The Windows `WinError 5` / `PermissionError` symptom means the cache location
was not writable by the process. It does not mean the XML, API keys, or the
enrichment logic failed.

## 8. Import the result into PSIR

Always keep a before-export and test on a small set of records first.

1. Open **Admin Functions -> Import -> Import** (tested in PSIR 5.2.12).
2. Select the **XML** tab before changing any other setting; changing the import
   source can reset the other controls.
3. Set:
   - Update record action: `overwrite`
   - Default field update action: **Overwrite if not empty**
   - Update external identifiers: **unchecked**
   - Field update options: no rules; do not add green-plus rows
4. Upload the corrected `psir-enrich-fields.xsl` through **+ XSL transform
   file**, then upload the enriched XML through **+ Upload XML file**.
5. Wait for the import result and export the record again to verify identifiers,
   abstract, keywords, volume, issue, issue year, and Journal series.

The XSL is provided as a sample under
[samples/selective-import/psir-enrich-fields.xsl](samples/selective-import/psir-enrich-fields.xsl).
It is not installed as package data by `pip`, so keep that directory with the
deployment. Do not upload the unenriched source XML when you intend to import
only supported enrichment fields.

The sample README documents tested settings, field selection, the issue-year
fix, Journal series preservation, and limits. Import defaults reset when the
source tab changes. **Add new values** was not validated as an equivalent to
**Overwrite if not empty**.

## 9. Updating an installation

Local:

```powershell
git pull
python -m pip install -e ".[dev,gui]"
python -m pytest tests/ -v
streamlit run app.py
```

Streamlit Cloud or another managed host: redeploy or reboot with the new
dependencies, then inspect the logs for import errors. Existing environment
variables and secrets do not carry over automatically if you create a new app
or move branches.

## 10. Rate limits and quotas

| Service | Default interval | Notes |
|---|---:|---|
| Clarivate Starter | 0.25 s | Plan tiers: free 2.0 s, subscriber 0.25 s, advanced 0.1 s |
| Clarivate Expanded | 0.50 s | Configurable in the GUI; consumes institutional quota |
| Elsevier Scopus | 0.35 s | Configurable in the GUI |
| Crossref / Unpaywall | 0.10 s | Free; requires a valid contact email |
| Jisc public pages | at least 1.0 s | Keyless SHERPA-ID lookup path |

PubMed and OpenAlex use fixed internal intervals. API clients return a 429
error to the caller instead of silently retrying; reduce the relevant interval
where one is configurable, or retry the run. The CLI exposes Starter and
licence API rate flags, while the GUI exposes the Starter, Expanded, Scopus,
and licence API intervals. Jisc requests use at least the 1.0 s interval
listed above.

A record with a non-empty existing `wos_*` free field is treated as already
enriched: the paid Starter, Scopus, and Expanded tiers are skipped for it, but
licence resolution and free publication-type backfill can still run. This is
why a rerun can legitimately make no paid calls while still updating licences
or publication types.

## 11. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `ModuleNotFoundError: psir_enrich` | Install from the repository root with `pip install -e .`; keep `-e .` in `requirements.txt` |
| `PermissionError` or `WinError 5` for `.psir-enrich` or its cache file | The run continues without caching and shows a warning; use a writable cache path, set `PSIR_LICENSE_CACHE`, or disable caching as in section 7 |
| `401 Unauthorized` | Wrong or missing key for that service; check the relevant sidebar field, secret, or environment variable |
| `429 Too Many Requests` | No automatic retry is performed; reduce that API's call rate or retry later |
| No Scopus ID added | Missing `SCOPUS_API_KEY`, or the record is not indexed in Scopus |
| No WoS or PubMed ID | Starter is not configured, or the record has no matching identifier; existing CSL WoS/Scopus identifiers are still promoted for free |
| No licence changed | The article may have no resolvable licence, a closed/CC0/unmapped licence that is audited but not written, or an existing correct value |
| `needs_review` licence status | Article-level and journal-level findings conflict; inspect the audit fields and notes |
| Meeting abstract gets no PMID | Expected by default. Untick the GUI option or pass `--include-meeting-abstracts-pmid` to force PubMed |
| Jisc lookup returns nothing | No API key and no numeric SHERPA ID, or public-page lookup is not enabled; ISSN-only lookup needs the API key |
| Free licence or OpenAlex lookups skipped for the contact email | Crossref/Unpaywall and OpenAlex reject invalid addresses and placeholder domains; use a real address. PubMed only requires a non-empty address |
| XSL file not found after a pip install | The stylesheet is under `samples/selective-import`, not installed as package data; keep the samples directory with the deployment |
| GUI shows old behaviour after a push | Reboot/redeploy the app and inspect its logs |
| PowerShell refuses to activate the venv | Run `Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser` |

## 12. Verification checklist

Before a production import:

- [ ] `python -m pytest tests/ -v` passes.
- [ ] A small test XML produces the expected identifiers and fields.
- [ ] The audit CSV contains every input article and shows no unexpected errors.
- [ ] Licence audit columns and, where applicable, `needs_review` conflicts are
      reviewed.
- [ ] Publication types are checked against the source and the PSIR vocabulary.
- [ ] Records with a non-empty existing `wos_*` field are expected to skip paid
      tiers.
- [ ] The cache warning is absent, or caching was intentionally disabled.
- [ ] Selective import uses the corrected XSL, **Overwrite if not empty**, and
      unchecked **Update external identifiers**.
- [ ] A before-export is retained.
- [ ] API keys, contact details, and caches are not committed to the repository.
