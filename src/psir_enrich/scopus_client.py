"""Scopus API client for psir-enrich.

Search safety
    Title-based lookups are intrinsically ambiguous — a generic title such
    as "Burning mouth syndrome" matches dozens of Scopus documents.  Every
    title-search hit is therefore validated against the PSIR record before
    acceptance:

      * normalised title similarity must reach TITLE_SIM_THRESHOLD
      * at least one PSIR author surname must match a candidate author
        (transliteration-tolerant fuzzy comparison)
      * publication years must agree within YEAR_TOLERANCE

    A candidate that fails any available check is rejected.  A missing
    Scopus ID is always preferable to importing another publication's
    metadata.
"""
from __future__ import annotations

import difflib
import re
import time
import unicodedata
from typing import Optional

import requests

SEARCH_BASE_URL = "https://api.elsevier.com/content/search/scopus"
ABSTRACT_BASE_URL = "https://api.elsevier.com/content/abstract"

# Minimum normalised title similarity for a title-search hit to be accepted.
TITLE_SIM_THRESHOLD = 0.85
# Maximum allowed |PSIR year - Scopus year| difference.
YEAR_TOLERANCE = 1
# Fuzzy surname match threshold — absorbs transliteration drift such as
# "Gramatikoff" vs "Gramatikov".
NAME_FUZZY_THRESHOLD = 0.82
# Minimum lengths for prefix / fuzzy surname comparison.
NAME_MIN_LEN_PREFIX = 6
NAME_MIN_LEN_FUZZY = 5


# ---------------------------------------------------------------------------
# Normalisation / comparison helpers
# ---------------------------------------------------------------------------
def _normalize_text(s) -> str:
    """Lowercase, strip diacritics, drop punctuation, collapse whitespace."""
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", str(s))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^\w\s-]", " ", s, flags=re.UNICODE)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def _title_tokens(s) -> set:
    return {t for t in _normalize_text(s).split(" ") if len(t) > 1}


def _title_similarity(a, b) -> float:
    """Best of token-Jaccard and sequence ratio on normalised titles."""
    ta, tb = _title_tokens(a), _title_tokens(b)
    if not ta or not tb:
        return 0.0
    jaccard = len(ta & tb) / len(ta | tb)
    seq = difflib.SequenceMatcher(
        None, " ".join(sorted(ta)), " ".join(sorted(tb))
    ).ratio()
    return max(jaccard, seq)


def _norm_name(name) -> str:
    """Normalise a surname for comparison: lowercase ASCII letters only."""
    return re.sub(r"[^a-z]", "", _normalize_text(name))


def _names_match(a: str, b: str) -> bool:
    """Fuzzy surname comparison (inputs already normalised via _norm_name)."""
    if not a or not b:
        return False
    if a == b:
        return True
    # Truncated transliterations, e.g. "balcheva" vs "balchevaeneva".
    if (
        len(a) >= NAME_MIN_LEN_PREFIX
        and len(b) >= NAME_MIN_LEN_PREFIX
        and (a.startswith(b) or b.startswith(a))
    ):
        return True
    if len(a) >= NAME_MIN_LEN_FUZZY and len(b) >= NAME_MIN_LEN_FUZZY:
        return difflib.SequenceMatcher(None, a, b).ratio() >= NAME_FUZZY_THRESHOLD
    return False


class ScopusClient:
    def __init__(self, api_key: str, min_interval: float = 0.35):
        self.api_key = api_key
        self.min_interval = min_interval
        self.last_call = 0.0
        self.daily_count = 0
        self.errors = 0

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _wait(self) -> None:
        elapsed = time.time() - self.last_call
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self.last_call = time.time()

    def _headers(self) -> dict:
        return {"Accept": "application/json", "X-ELS-APIKey": self.api_key}

    @staticmethod
    def _extract_numeric_id(eid_or_str: str) -> Optional[str]:
        if not eid_or_str:
            return None
        match = re.search(r'2-s2\.0-(\d+)', eid_or_str)
        if match:
            return match.group(1)
        match = re.search(r'SCOPUS_ID:(\d+)', eid_or_str, re.IGNORECASE)
        if match:
            return match.group(1)
        match = re.search(r'(\d{8,})', eid_or_str)
        return match.group(1) if match else None

    @staticmethod
    def _extract_article_no(starting_page, ending_page, explicit=None) -> Optional[str]:
        """Derive an article number from Scopus page fields.

        Returns an article number only for electronic (single-location)
        articles; returns None for genuine page ranges.
        """
        explicit = str(explicit or "").strip()
        if explicit:
            return explicit
        sp = str(starting_page or "").strip()
        ep = str(ending_page or "").strip()
        if not sp:
            return None
        # Letter-prefixed (e70932, S123) -> article number
        if re.match(r'^[a-zA-Z]', sp):
            return sp
        # begin == end -> article number (e.g. 1947)
        if ep and sp == ep:
            return sp
        # begin with no end -> article number
        if not ep:
            return sp
        return None

    @staticmethod
    def _clean_query_text(text: str, max_len: int = 100) -> str:
        """Strip characters that break Scopus query syntax (* : ( ) " etc.)."""
        cleaned = re.sub(r'[^\w\s\-]', ' ', text or "")
        cleaned = re.sub(r'\s+', ' ', cleaned).strip()
        return cleaned[:max_len].strip()

    @staticmethod
    def _entry_doc_types(entry: dict) -> list:
        """Extract human-readable Scopus document types from an entry."""
        out = []
        for key in ("subtypeDescription", "documentType", "docType"):
            v = entry.get(key)
            if isinstance(v, str) and v.strip():
                out.append(v.strip())
        # ``subtype`` is normally a numeric code; keep it only when it
        # carries a descriptive label.
        subtype = entry.get("subtype")
        if isinstance(subtype, str) and subtype.strip() and not subtype.strip().isdigit():
            out.append(subtype.strip())
        seen = set()
        return [t for t in out if not (t.lower() in seen or seen.add(t.lower()))]

    def _entry_to_candidate(self, entry: dict) -> dict:
        """Convert one Search API entry into a comparable candidate dict."""
        eid = entry.get("eid", "") or ""
        cover = entry.get("prism:coverDate") or ""
        m = re.search(r"(\d{4})", str(cover))

        authors = []
        for a in entry.get("author", []) or []:
            if not isinstance(a, dict):
                continue
            for key in ("surname", "authname", "ce:indexed-name", "indexed-name"):
                v = a.get(key)
                if v and str(v).strip():
                    # "Surname I.M." -> surname token
                    authors.append(str(v).strip().split()[0])
                    break

        return {
            "scopus_id": self._extract_numeric_id(eid),
            "eid": eid,
            "title": entry.get("dc:title") or "",
            "year": m.group(1) if m else None,
            "authors": authors,
            "pmid": entry.get("pubmed_id"),
            "articleNo": self._extract_article_no(
                entry.get("prism:startingPage"),
                entry.get("prism:endingPage"),
                entry.get("prism:articleNumber"),
            ),
            "doc_types": self._entry_doc_types(entry),
        }

    def _search(self, query: str, count: int = 15):
        """One Scopus Search API call (COMPLETE view).

        Returns ``(entries, error)`` — ``entries`` is the raw list of result
        entries (possibly empty), ``error`` is a message or None.
        """
        self._wait()
        self.daily_count += 1
        params = {"query": query, "view": "COMPLETE", "count": count}
        try:
            resp = requests.get(
                SEARCH_BASE_URL, params=params, headers=self._headers(), timeout=15
            )
        except requests.RequestException as e:
            self.errors += 1
            return [], f"network: {e}"
        if resp.status_code == 429:
            self.errors += 1
            return [], "Rate limit exceeded (429)"
        if resp.status_code != 200:
            self.errors += 1
            return [], f"HTTP {resp.status_code}: {resp.text[:100]}"
        try:
            data = resp.json()
        except ValueError:
            self.errors += 1
            return [], "invalid JSON in Scopus response"
        entries = data.get("search-results", {}).get("entry", []) or []
        return entries, None

    # ------------------------------------------------------------------
    # Match validation
    # ------------------------------------------------------------------
    @staticmethod
    def _authors_compatible(psir_authors, cand_authors) -> bool:
        """Surname overlap check.

        - No PSIR authors                          -> nothing to compare, pass.
        - PSIR authors present, candidate has none -> reject (unverifiable).
        - Otherwise require at least one (fuzzy) surname match.
        """
        if not psir_authors:
            return True
        ps = [p for p in (_norm_name(a) for a in psir_authors) if p]
        if not ps:
            return True
        cs = [c for c in (_norm_name(a) for a in (cand_authors or [])) if c]
        if not cs:
            return False
        return any(_names_match(p, c) for p in ps for c in cs)

    @staticmethod
    def _year_compatible(psir_year, cand_year) -> bool:
        if not psir_year or not cand_year:
            return True
        try:
            return abs(int(str(psir_year)[:4]) - int(str(cand_year)[:4])) <= YEAR_TOLERANCE
        except (ValueError, TypeError):
            return True

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def lookup_by_doi(self, doi: str) -> dict:
        """Exact DOI lookup — the first hit is trusted (DOI is unique)."""
        entries, err = self._search(f"DOI({doi})", count=5)
        if err:
            return {"_error": err}
        if not entries:
            return {"_error": "No Scopus results found for DOI"}
        return self._entry_to_candidate(entries[0])

    def lookup_by_title(
        self,
        title: str,
        psir_authors=None,
        psir_year=None,
    ) -> dict:
        """Title search with post-match validation.

        The query is narrowed with the first PSIR author's surname when
        available; every returned entry is then validated against the PSIR
        record (title similarity + author overlap + publication year) and
        only the best validated candidate is returned.  Without a validated
        candidate the lookup fails cleanly instead of guessing.
        """
        clean_title = self._clean_query_text(title, 100)
        if not clean_title:
            return {"_error": "empty title"}

        title_query = f'TITLE("{clean_title}")'
        query = title_query
        if psir_authors:
            first = self._clean_query_text(psir_authors[0], 50)
            if first:
                query += f" AND AUTHLASTNAME({{{first}}})"

        calls = 1
        entries, err = self._search(query)
        if err:
            return {"_error": err, "_calls": calls}
        if not entries and query != title_query:
            # Author-constrained search found nothing — retry on title alone;
            # the validation below still applies to every candidate.
            calls += 1
            entries, err = self._search(title_query)
            if err:
                return {"_error": err, "_calls": calls}
        if not entries:
            return {"_error": "No Scopus results found for Title/Author",
                    "_calls": calls}

        best, best_score = None, -1.0
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            cand = self._entry_to_candidate(entry)
            sim = _title_similarity(title, cand["title"])
            if sim < TITLE_SIM_THRESHOLD:
                continue
            if not self._authors_compatible(psir_authors, cand["authors"]):
                continue
            if not self._year_compatible(psir_year, cand["year"]):
                continue
            if sim > best_score:
                best, best_score = cand, sim

        if best is None:
            return {"_error": "title match rejected (no validated candidate)",
                    "_calls": calls}
        best["title_similarity"] = round(best_score, 3)
        best["_calls"] = calls
        return best

    def lookup_by_title_author(self, title: str, author: str) -> dict:
        """Backward-compatible alias for lookup_by_title()."""
        return self.lookup_by_title(
            title,
            psir_authors=[author] if author else None,
        )

    def lookup_abstract(self, scopus_id: str) -> dict:
        self._wait()
        self.daily_count += 1
        url = f"{ABSTRACT_BASE_URL}/scopus_id/{scopus_id}"
        try:
            resp = requests.get(
                url, params={"view": "FULL"}, headers=self._headers(), timeout=15
            )
        except requests.RequestException as e:
            self.errors += 1
            return {"_error": f"network: {e}"}
        if resp.status_code != 200:
            self.errors += 1
            return {"_error": f"HTTP {resp.status_code}: {resp.text[:100]}"}
        try:
            data = resp.json()
        except ValueError:
            self.errors += 1
            return {"_error": "invalid JSON in Scopus response"}

        response_data = data.get("abstracts-retrieval-response", {})
        coredata = response_data.get("coredata", {})

        abstract = coredata.get("dc:description")

        keywords_list = []
        authkeywords = response_data.get("authkeywords", {})
        if isinstance(authkeywords, dict):
            kws = authkeywords.get("author-keyword", [])
            if isinstance(kws, list):
                keywords_list = [kw.get("$", "") for kw in kws if kw.get("$")]
            elif isinstance(kws, dict):
                keywords_list = [kws.get("$", "")]

        pmid = coredata.get("pubmed_id") or coredata.get("prism:pubmed_id")

        # Article number — coredata prism fields first
        article_no = self._extract_article_no(
            coredata.get("prism:startingPage"),
            coredata.get("prism:endingPage"),
            coredata.get("prism:articleNumber"),
        )
        # Fallback: item.bibrecord.head.source.volisspag.pagerange
        if not article_no:
            try:
                pagerange = (
                    response_data.get("item", {})
                    .get("bibrecord", {})
                    .get("head", {})
                    .get("source", {})
                    .get("volisspag", {})
                    .get("pagerange", {})
                )
                if isinstance(pagerange, dict):
                    article_no = self._extract_article_no(
                        pagerange.get("first"),
                        pagerange.get("last"),
                    )
            except (TypeError, AttributeError):
                pass

        return {
            "abstract": abstract,
            "keywords": "; ".join(keywords_list) if keywords_list else None,
            "pmid": pmid,
            "articleNo": article_no,
            "doc_types": self._entry_doc_types(coredata),
        }