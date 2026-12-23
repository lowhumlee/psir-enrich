"""NCBI PubMed client for authoritative publication-type retrieval.

The free E-utilities API is used to turn a DOI or PMID into the PubMed
``PublicationType`` list.  No paid quota is involved.  NCBI asks for a
contact e-mail and at most three requests per second without an API key, so
requests are paced and every ESearch/EFetch request is counted.

Public entry points return dictionaries rather than raising on network
errors, matching the other API clients in this package:

    lookup_by_doi(doi) -> {pmid, doi, pub_types, source_db} | {_error}
    lookup_by_pmid(pmid) -> {pmid, doi, pub_types, source_db} | {_error}
"""

from __future__ import annotations

import json
import time
from typing import Optional

import requests
from lxml import etree

from .core import norm_doi, norm_pmid

DEFAULT_ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
DEFAULT_EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
DEFAULT_TOOL = "psir-enrich"


class PubMedClient:
    """Small paced client for NCBI ESearch/EFetch."""

    def __init__(
        self,
        email: Optional[str] = None,
        min_interval: float = 0.34,
        timeout: int = 30,
        esearch_url: Optional[str] = None,
        efetch_url: Optional[str] = None,
        tool: str = DEFAULT_TOOL,
    ):
        self.email = (email or "").strip() or None
        self.min_interval = max(0.0, float(min_interval))
        self.timeout = timeout
        self.esearch_url = esearch_url or DEFAULT_ESEARCH_URL
        self.efetch_url = efetch_url or DEFAULT_EFETCH_URL
        self.tool = tool
        self.daily_count = 0
        self.errors = 0
        self._last_request = 0.0

    # ------------------------------------------------------------------
    # Low-level request helpers
    # ------------------------------------------------------------------
    def _pace(self) -> None:
        if self.min_interval <= 0:
            return
        elapsed = time.monotonic() - self._last_request
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)

    def _base_params(self) -> dict:
        params = {"db": "pubmed", "tool": self.tool}
        if self.email:
            params["email"] = self.email
        return params

    def _esearch_by_doi(self, doi: str) -> dict:
        params = self._base_params()
        params.update(
            {
                "retmode": "json",
                "retmax": 2,
                "term": f"{doi}[AID]",
            }
        )
        self._pace()
        try:
            r = requests.get(self.esearch_url, params=params, timeout=self.timeout)
        except requests.RequestException as e:
            self.errors += 1
            return {"_error": f"PubMed network: {e}"}
        self._last_request = time.monotonic()
        self.daily_count += 1

        if r.status_code != 200:
            self.errors += 1
            return {"_error": f"PubMed HTTP {r.status_code}: {r.text[:200]}"}
        try:
            payload = r.json()
        except json.JSONDecodeError:
            self.errors += 1
            return {"_error": "PubMed invalid JSON in ESearch response"}

        ids = (payload.get("esearchresult") or {}).get("idlist") or []
        ids = [p for p in (norm_pmid(x) for x in ids) if p]
        if not ids:
            return {"_error": "PubMed: no hits for DOI"}
        if len(ids) > 1:
            return {"_error": f"PubMed: ambiguous DOI match ({', '.join(ids)})"}
        return {"pmid": ids[0]}

    @staticmethod
    def _doi_from_article(article) -> Optional[str]:
        for aid in article.findall("./PubmedData/ArticleIdList/ArticleId"):
            if (aid.get("IdType") or "").lower() == "doi" and aid.text:
                value = norm_doi(aid.text)
                if value:
                    return value
        for eloc in article.findall("./MedlineCitation/Article/ELocationID"):
            if (eloc.get("EIdType") or "").lower() == "doi" and eloc.text:
                value = norm_doi(eloc.text)
                if value:
                    return value
        return None

    @staticmethod
    def _publication_types(parent) -> list:
        return [
            el.text.strip()
            for el in parent.findall("./PublicationTypeList/PublicationType")
            if el.text and el.text.strip()
        ]

    def _parse_fetch_xml(self, content: bytes) -> list:
        """Return parsed records from an EFetch XML payload."""
        if not content or not content.strip():
            return []
        try:
            root = etree.fromstring(content)
        except etree.XMLSyntaxError:
            return []

        records = []
        for article in root.findall(".//PubmedArticle"):
            pmid = norm_pmid(
                article.findtext("./MedlineCitation/PMID") or ""
            )
            if not pmid:
                continue
            article_el = article.find("./MedlineCitation/Article")
            pub_types = (
                self._publication_types(article_el)
                if article_el is not None
                else []
            )
            records.append(
                {
                    "pmid": pmid,
                    "doi": self._doi_from_article(article),
                    "pub_types": pub_types,
                }
            )

        # Older book records use PubmedBookArticle/BookDocument instead.
        for article in root.findall(".//PubmedBookArticle"):
            book = article.find("BookDocument")
            if book is None:
                continue
            pmid = norm_pmid(book.findtext("PMID") or "")
            if not pmid:
                continue
            records.append(
                {
                    "pmid": pmid,
                    "doi": self._doi_from_article(article),
                    "pub_types": self._publication_types(book),
                }
            )
        return records

    def _efetch(self, pmid: str) -> dict:
        params = self._base_params()
        params.update({"id": pmid, "retmode": "xml"})
        self._pace()
        try:
            r = requests.get(self.efetch_url, params=params, timeout=self.timeout)
        except requests.RequestException as e:
            self.errors += 1
            return {"_error": f"PubMed network: {e}"}
        self._last_request = time.monotonic()
        self.daily_count += 1

        if r.status_code != 200:
            self.errors += 1
            return {"_error": f"PubMed HTTP {r.status_code}: {r.text[:200]}"}

        records = self._parse_fetch_xml(r.content)
        if not records:
            self.errors += 1
            return {"_error": "PubMed: no article in EFetch response"}

        # The request asked for one PMID; prefer the matching record if the
        # response contains several (e.g. a defensive server response).
        chosen = next((rec for rec in records if rec["pmid"] == pmid), records[0])
        out = {
            "pmid": chosen["pmid"],
            "doi": chosen.get("doi"),
            "pub_types": chosen.get("pub_types") or [],
            "source_db": "NCBI_PUBMED",
        }
        return out

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def lookup_by_pmid(self, pmid: str) -> dict:
        clean = norm_pmid(pmid)
        if not clean:
            return {"_error": "PubMed: invalid PMID"}
        return self._efetch(clean)

    def lookup_by_doi(self, doi: str) -> dict:
        clean = norm_doi(doi)
        if not clean:
            return {"_error": "PubMed: invalid DOI"}

        search = self._esearch_by_doi(clean)
        if "_error" in search:
            return search
        result = self._efetch(search["pmid"])
        if "_error" in result:
            return result
        if not result.get("doi"):
            result["doi"] = clean
        return result
