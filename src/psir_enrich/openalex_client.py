"""OpenAlex client for supplemental publication-type lookup.

OpenAlex is used only as a classification source, never as a title search:
the client looks up an existing article-level ``OpenAlexId`` first, otherwise
a DOI.  Only the work's top-level ``type`` is returned.  Generic values such
as ``article`` are deliberately preserved for the resolver to ignore rather
than being interpreted as an original article.

The API is free, but requests share a small unauthenticated daily network
budget, so all HTTP calls are paced and counted.  Public entry points return
dictionaries and never raise for network/HTTP failures:

    lookup_by_openalex_id("W4391698951")
        -> {openalex_id, doi, types} | {_error}
    lookup_by_doi("10.14748/...")
        -> {openalex_id, doi, types} | {_error}
"""

from __future__ import annotations

import json
import os
import time
from typing import Optional

import requests

from .core import norm_doi, norm_openalex_id
from .license_client import (
    DEFAULT_CONTACT_EMAIL,
    is_valid_contact_email,
)

DEFAULT_BASE_URL = "https://api.openalex.org/works"


class OpenAlexClient:
    """Small paced client for the free OpenAlex works API."""

    def __init__(
        self,
        email: Optional[str] = None,
        min_interval: float = 0.1,
        timeout: int = 30,
        base_url: Optional[str] = None,
    ):
        resolved = (
            (email or "").strip()
            or os.environ.get("OPENALEX_EMAIL", "").strip()
            or os.environ.get("NCBI_EMAIL", "").strip()
            or DEFAULT_CONTACT_EMAIL
        )
        if not is_valid_contact_email(resolved):
            raise ValueError(
                "OpenAlexClient needs a real contact email (not example.*): "
                "pass email=... or set OPENALEX_EMAIL."
            )
        self.email = resolved
        self.min_interval = max(0.0, float(min_interval))
        self.timeout = timeout
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json",
            "User-Agent": f"psir-enrich/0.5.0 (mailto:{self.email})",
        })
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

    def _get_json(self, url: str) -> dict:
        self._pace()
        try:
            response = self.session.get(
                url,
                params={"mailto": self.email},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            self.errors += 1
            return {"_error": f"OpenAlex network: {exc}"}
        self._last_request = time.monotonic()
        self.daily_count += 1

        if response.status_code == 200:
            try:
                payload = response.json()
            except (ValueError, json.JSONDecodeError):
                self.errors += 1
                return {"_error": "OpenAlex invalid JSON in response"}
            return payload if isinstance(payload, dict) else {
                "_error": "OpenAlex unexpected response shape"
            }
        if response.status_code == 404:
            return {"_error": "OpenAlex: 404 Not found"}
        if response.status_code == 429:
            self.errors += 1
            return {"_error": "OpenAlex: 429 Rate limited — slow down"}
        self.errors += 1
        return {
            "_error": f"OpenAlex HTTP {response.status_code}: "
                      f"{response.text[:200]}"
        }

    @staticmethod
    def _parse_work(payload: dict, fallback_id: Optional[str] = None) -> dict:
        if "_error" in payload:
            return payload
        raw_type = payload.get("type")
        types = []
        if raw_type is not None and str(raw_type).strip():
            types.append(str(raw_type).strip())
        return {
            "openalex_id": norm_openalex_id(payload.get("id")) or fallback_id,
            "doi": norm_doi(payload.get("doi")),
            "types": types,
        }

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def lookup_by_openalex_id(self, openalex_id: str) -> dict:
        clean = norm_openalex_id(openalex_id)
        if not clean:
            return {"_error": "OpenAlex: invalid work ID"}
        payload = self._get_json(f"{self.base_url}/{clean}")
        return self._parse_work(payload, fallback_id=clean)

    def lookup_by_doi(self, doi: str) -> dict:
        clean = norm_doi(doi)
        if not clean:
            return {"_error": "OpenAlex: invalid DOI"}
        payload = self._get_json(f"{self.base_url}/doi:{clean}")
        return self._parse_work(payload)
