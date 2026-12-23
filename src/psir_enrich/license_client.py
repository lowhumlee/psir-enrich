"""Free public-API license client: Crossref + Unpaywall.

Queries a DOI against two free public APIs and extracts a license when —
and only when — it can be determined unambiguously:

  * Crossref ``GET /works/{doi}`` — publisher-deposited ``license`` array.
    Only entries whose URL is a Creative Commons deed URL count as CC
    licenses; TDM-only entries (``content-version: tdm``) are ignored.
    ``content-version: vor`` entries are preferred over ``am``/``tdm``.
    A version-of-record/accepted-manuscript entry with a non-CC,
    non-TDM license URL counts as a generic open license
    (``open-other`` → OMEGA ``otherOpenLicence``).
  * Unpaywall ``GET /v2/works/{doi}?email=...`` — OA locations carry a
    ``license`` field (e.g. ``cc-by``).  Publisher-hosted locations are
    preferred.  ``other-oa`` / ``implied-oa`` — and OA works with no CC
    slug anywhere — count as ``open-other``.

If both APIs report a CC slug and they agree, the license is accepted with
source ``crossref+unpaywall``.  If the CC slugs disagree, the lookup fails
with a conflict error and returns no article-level licence — a wrong license
is worse than a missing one.  The pipeline may still resolve an independent
journal policy.  If only one API reports a CC slug, that slug is used.
A CC slug always beats a generic open license; ``open-other`` is only
reported when no CC slug was found but the work is openly licensed.

Both APIs ask callers to identify themselves with a real contact email:
Crossref uses it for the "polite pool", Unpaywall requires ``?email=`` on
every call and rejects placeholder addresses.  The same address is also
used as the NCBI PubMed contact email by the pipeline.
"""
from __future__ import annotations

import os
import re
import time
from typing import Optional

import requests

from psir_enrich.core import norm_doi

# All Creative Commons slugs we are willing to write into PSIR.
CC_SLUGS = frozenset({
    "cc0",
    "cc-by",
    "cc-by-sa",
    "cc-by-nd",
    "cc-by-nc",
    "cc-by-nc-sa",
    "cc-by-nc-nd",
})

_CC_URL_RE = re.compile(
    r"creativecommons\.org/(?:licenses|publicdomain)/([a-z0-9-]+)", re.IGNORECASE
)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# Placeholder domains Unpaywall (rightly) rejects; also not useful for Crossref.
_PLACEHOLDER_DOMAINS = frozenset({"example.com", "example.org", "example.net"})

# Default contact email when neither an argument nor env vars are supplied.
# Override via the OPENALEX_EMAIL / NCBI_EMAIL environment variables or the
# GUI/CLI fields.
DEFAULT_CONTACT_EMAIL = "sglinkov@gmail.com"

# Internal slug for "openly licensed, but not under a known CC license".
OPEN_OTHER_SLUG = "open-other"


def parse_cc_license_url(url) -> Optional[str]:
    """Extract a CC slug from a license URL, or None if not a CC license.

    Examples:
        https://creativecommons.org/licenses/by/4.0/        -> "cc-by"
        http://creativecommons.org/licenses/by-nc-sa/3.0/   -> "cc-by-nc-sa"
        https://creativecommons.org/publicdomain/zero/1.0/  -> "cc0"
        https://www.elsevier.com/tdm/userlicense/1.0/       -> None
    """
    if not url:
        return None
    m = _CC_URL_RE.search(str(url).strip())
    if not m:
        return None
    part = m.group(1).lower()
    if part == "zero":
        return "cc0"
    slug = f"cc-{part}"
    return slug if slug in CC_SLUGS else None


def normalize_unpaywall_license(value) -> Optional[str]:
    """Normalise an Unpaywall ``license`` value to a CC slug, or None.

    Unpaywall uses plain slugs (``cc-by`` ...).  ``other-oa`` and
    ``implied-oa`` mean "some OA licence, unknown which" and deliberately
    map to None — they are not CC licenses we can assert.
    """
    if not value:
        return None
    v = str(value).strip().lower().replace(" ", "-")
    if v in CC_SLUGS:
        return v
    # Tolerate a version suffix, e.g. "cc-by-4.0".
    v_no_version = re.sub(r"-\d+(\.\d+)?$", "", v)
    if v_no_version in CC_SLUGS:
        return v_no_version
    return None


def is_valid_contact_email(email) -> bool:
    """True for a syntactically valid, non-placeholder contact email."""
    if not email:
        return False
    e = str(email).strip()
    if not _EMAIL_RE.match(e):
        return False
    domain = e.rsplit("@", 1)[-1].lower()
    if domain in _PLACEHOLDER_DOMAINS:
        return False
    return True


class LicenseClient:
    """Crossref + Unpaywall license lookup by DOI.

    Args:
        email: Real contact email, sent to Crossref (``mailto`` polite pool)
            and Unpaywall (``email`` parameter).  Resolution order: explicit
            argument → ``OPENALEX_EMAIL`` env → ``NCBI_EMAIL`` env →
            :data:`DEFAULT_CONTACT_EMAIL`.
        min_interval: Minimum seconds between HTTP requests.
    """

    CROSSREF_BASE_URL = "https://api.crossref.org/works"
    UNPAYWALL_BASE_URL = "https://api.unpaywall.org/v2/works"

    def __init__(self, email: Optional[str] = None, min_interval: float = 0.1,
                 cache=None):
        """Create a client.

        ``cache`` is an optional :class:`~psir_enrich.license_cache.LicenseCache`.
        Keeping it optional preserves the historical constructor signature used
        by tests and by callers that do not want on-disk state.
        """
        self.cache = cache
        resolved = (
            (email or "").strip()
            or os.environ.get("OPENALEX_EMAIL", "").strip()
            or os.environ.get("NCBI_EMAIL", "").strip()
            or DEFAULT_CONTACT_EMAIL
        )
        if not is_valid_contact_email(resolved):
            raise ValueError(
                "LicenseClient needs a real contact email (not example.*): "
                "Crossref/Unpaywall identify callers by email. "
                "Pass email=... or set OPENALEX_EMAIL."
            )
        self.email = resolved
        self.min_interval = min_interval
        self._last_call = 0.0
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json",
            "User-Agent": f"psir-enrich/0.5.0 (mailto:{self.email})",
        })
        self.daily_count = 0
        self.errors = 0

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _pace(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_call
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last_call = time.monotonic()

    def _get_json(self, url: str, params: Optional[dict] = None) -> dict:
        self._pace()
        try:
            r = self.session.get(url, params=params, timeout=30)
        except requests.RequestException as e:
            self.errors += 1
            return {"_error": f"network: {e}"}

        self.daily_count += 1

        if r.status_code == 200:
            try:
                return r.json()
            except ValueError:
                self.errors += 1
                return {"_error": "invalid JSON in response"}
        if r.status_code == 404:
            return {"_error": "404 Not found"}
        if r.status_code == 422:
            self.errors += 1
            return {"_error": f"422 Unprocessable: {r.text[:160]}"}
        if r.status_code == 429:
            self.errors += 1
            return {"_error": "429 Rate limited — slow down"}
        self.errors += 1
        return {"_error": f"HTTP {r.status_code}: {r.text[:200]}"}

    def _crossref_license(self, doi: str):
        """Return (cc_slug, cc_url, other_url, error) from Crossref."""
        payload = self._get_json(
            f"{self.CROSSREF_BASE_URL}/{doi}",
            params={"mailto": self.email},
        )
        if "_error" in payload:
            return None, None, None, f"Crossref: {payload['_error']}"

        message = payload.get("message") or {}
        entries = message.get("license") or []
        entries = [e for e in entries if isinstance(e, dict)]

        # Prefer the version of record; fall back to any deposited entry.
        vor = [
            e for e in entries
            if str(e.get("content-version") or "").lower() == "vor"
        ]
        usable = vor or entries

        slugs: dict = {}
        for e in usable:
            url = e.get("URL")
            slug = parse_cc_license_url(url)
            if slug:
                slugs.setdefault(slug, url)

        if len(slugs) == 1:
            slug, url = next(iter(slugs.items()))
            return slug, url, None, None
        if len(slugs) > 1:
            return None, None, None, (
                f"Crossref: conflicting CC licenses {sorted(slugs)}"
            )

        # No CC license deposited.  A VoR/AM entry with a non-CC, non-TDM
        # license URL still signals a generic open license.
        other_url = None
        for e in entries:
            url = e.get("URL")
            version = str(e.get("content-version") or "").lower()
            if version not in ("vor", "am") or not url:
                continue
            if parse_cc_license_url(url) is not None:
                continue
            if "tdm" in str(url).lower():
                continue
            other_url = url
            break

        return None, None, other_url, None

    def _unpaywall_license(self, doi: str):
        """Return (cc_slug, cc_url, is_open_other, error) from Unpaywall."""
        payload = self._get_json(
            f"{self.UNPAYWALL_BASE_URL}/{doi}",
            params={"email": self.email},
        )
        if "_error" in payload:
            return None, None, False, f"Unpaywall: {payload['_error']}"

        locations = payload.get("oa_locations") or []
        locations = [loc for loc in locations if isinstance(loc, dict)]

        # Publisher-hosted locations describe the VoR licence; repository
        # mirrors may carry different (or no) licence statements.  If any
        # publisher location has a CC slug, trust only those; otherwise
        # consider every location, plus the (usually null) top-level field.
        publisher = [
            loc for loc in locations
            if str(loc.get("host_type") or "").lower() == "publisher"
        ]
        scoped = publisher if any(
            normalize_unpaywall_license(loc.get("license")) for loc in publisher
        ) else locations

        slugs: dict = {}
        top_slug = normalize_unpaywall_license(payload.get("license"))
        if top_slug:
            slugs.setdefault(top_slug, None)
        for loc in scoped:
            slug = normalize_unpaywall_license(loc.get("license"))
            if slug:
                slugs.setdefault(slug, loc.get("url"))

        if len(slugs) == 1:
            slug, url = next(iter(slugs.items()))
            # Unpaywall gives no license URL — `url` here is the OA location.
            return slug, None, False, None
        if len(slugs) > 1:
            return None, None, False, (
                f"Unpaywall: conflicting CC licenses {sorted(slugs)}"
            )

        # No CC slug anywhere.  An OA work whose locations carry no CC
        # license (null, other-oa, implied-oa) still counts as openly
        # licensed under a non-CC license.
        is_open_other = payload.get("is_oa") is True
        return None, None, is_open_other, None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def lookup_by_doi(self, doi: str) -> dict:
        """Look up the license for a DOI via Crossref and Unpaywall.

        Returns on success::

            {"license_slug": "cc-by" | "open-other",
             "license_url": "https://creativecommons.org/licenses/by/4.0/",
             "source": "crossref+unpaywall" | "crossref" | "unpaywall",
             "_calls": 2}

        ``license_url`` is only populated from Crossref (Unpaywall does not
        return a license URL); for ``open-other`` it carries Crossref's
        non-CC license URL when available.  A CC slug beats ``open-other``.
        On failure returns ``{"_error": ..., "_calls": n}``.  A
        Crossref/Unpaywall CC disagreement is reported as an error, never
        silently resolved.
        """
        clean_doi = norm_doi(doi)
        if not clean_doi:
            return {"_error": "invalid DOI", "_calls": 0}
        if self.cache is not None:
            cached = self.cache.get_article(clean_doi)
            if cached:
                cached = dict(cached)
                cached["_calls"] = 0
                cached["cache_hit"] = True
                return cached

        def finish(result: dict) -> dict:
            if self.cache is not None and "_error" not in result:
                self.cache.set_article(clean_doi, result)
            return result

        cr_slug, cr_url, cr_other, cr_err = self._crossref_license(clean_doi)
        up_slug, _up_url, up_other, up_err = self._unpaywall_license(clean_doi)
        calls = 2

        if cr_slug and up_slug:
            if cr_slug == up_slug:
                return finish({
                    "license_slug": cr_slug,
                    "license_url": cr_url,
                    "source": "crossref+unpaywall",
                    "_calls": calls,
                })
            return {
                "_error": (
                    f"license conflict: Crossref={cr_slug} "
                    f"vs Unpaywall={up_slug}"
                ),
                "_calls": calls,
            }

        if cr_slug:
            return finish({
                "license_slug": cr_slug,
                "license_url": cr_url,
                "source": "crossref",
                "_calls": calls,
            })
        if up_slug:
            return finish({
                "license_slug": up_slug,
                "license_url": None,
                "source": "unpaywall",
                "_calls": calls,
            })

        # No CC slug from either API — fall back to a generic open license.
        if cr_other or up_other:
            if cr_other and up_other:
                source = "crossref+unpaywall"
            elif cr_other:
                source = "crossref"
            else:
                source = "unpaywall"
            return finish({
                "license_slug": OPEN_OTHER_SLUG,
                "license_url": cr_other,
                "source": source,
                "_calls": calls,
            })

        errors = [e for e in (cr_err, up_err) if e]
        if errors:
            return {"_error": " | ".join(errors), "_calls": calls}
        return {
            "_error": "no license in Crossref or Unpaywall",
            "_calls": calls,
        }
