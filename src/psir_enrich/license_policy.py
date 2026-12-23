"""Journal-level OA policy lookup and licence reconciliation.

Two journal sources are supported:

* ``ALWAYS_OA_JOURNALS`` - a small, audited local allowlist keyed by ISSN/e-ISSN.
* Open Policy Finder (Jisc, formerly SHERPA), by numeric SHERPA ID first and
  ISSN/e-ISSN second.  When an API key is configured the official API is tried
  first; otherwise the public publication page is parsed and cached.

The module deliberately returns article-level and journal-level facts as two
separate objects.  Reconciliation copies both into the result and records any
disagreement instead of silently discarding one of them.
"""
from __future__ import annotations

import copy
import json
import os
import re
import time
from typing import Any, Iterable, Mapping, Optional

import requests

from .license_client import CC_SLUGS, OPEN_OTHER_SLUG, is_valid_contact_email

PUBLIC_URL = "https://openpolicyfinder.jisc.ac.uk/publication/{sherpa_id}"
API_URL = "https://api.openpolicyfinder.jisc.ac.uk/retrieve_by_id"
USER_AGENT = "psir-enrich/0.5.0 (licence reconciliation; contact: {email})"
CLOSED_SLUG = "closed"
ARTICLE_LEVEL_SOURCES = frozenset({"crossref", "unpaywall", "crossref+unpaywall"})

# Audited local mappings, keyed by normalised ISSN and e-ISSN.  The two
# Medical University of Varna journals publish under CC BY; Journal of IMAB
# publishes under CC BY-SA.  No entry is made for "Varna Medical Journal":
# that title could not be verified.
ALWAYS_OA_JOURNALS: dict[str, dict[str, Any]] = {
    "1314-8338": {
        "title": "Varna Medical Forum", "license_slug": "cc-by",
    },
    "2367-5519": {
        "title": "Varna Medical Forum", "license_slug": "cc-by",
    },
    "0582-3250": {
        "title": "Scripta Scientifica Medica", "license_slug": "cc-by",
    },
    "1314-6408": {
        "title": "Scripta Scientifica Medica", "license_slug": "cc-by",
    },
    "1312-773X": {
        "title": "Journal of IMAB", "license_slug": "cc-by-sa",
    },
}

LICENSE_LABELS = {
    "cc-by": "CC BY",
    "cc-by-sa": "CC BY-SA",
    "cc-by-nd": "CC BY-ND",
    "cc-by-nc": "CC BY-NC",
    "cc-by-nc-sa": "CC BY-NC-SA",
    "cc-by-nc-nd": "CC BY-NC-ND",
    "cc0": "CC0",
    OPEN_OTHER_SLUG: "Open licence (other)",
    CLOSED_SLUG: "closed",
}
KNOWN_LICENSE_SLUGS = frozenset(LICENSE_LABELS)

_CLOSED_ALIASES = frozenset({"closed", "not open access", "no open access"})
_OPEN_OTHER_ALIASES = frozenset({
    "open", "open access", "open licence", "open license",
    "other open licence", "other open license", "open-other",
})


def normalize_issn(value: Any) -> Optional[str]:
    """Return ``NNNN-NNNX`` or ``None`` when the value is not an ISSN.

    XML fixtures sometimes carry surrounding whitespace and mixed case.  A
    checksum is not enforced: it would reject typo'd source metadata that is
    still a useful (if imperfect) identity, while the strict shape keeps
    arbitrary identifiers such as ``WEiTI-...`` out.
    """
    if value is None:
        return None
    raw = re.sub(r"[\s\-]", "", str(value)).upper()
    if not re.fullmatch(r"\d{7}[\dX]", raw):
        return None
    return f"{raw[:4]}-{raw[4:]}"


def normalize_sherpa_id(value: Any) -> Optional[str]:
    """SHERPA IDs are positive integers; other extid schemes are ignored."""
    if value is None:
        return None
    raw = str(value).strip()
    return raw if re.fullmatch(r"\d{1,12}", raw) and int(raw) > 0 else None


def license_slug(value: Any) -> Optional[str]:
    """Map a licence label/URL-ish string to a deterministic slug."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    lowered = raw.lower()
    if lowered in _CLOSED_ALIASES:
        return CLOSED_SLUG
    if lowered in _OPEN_OTHER_ALIASES:
        return OPEN_OTHER_SLUG
    if lowered in KNOWN_LICENSE_SLUGS or lowered in CC_SLUGS:
        return lowered
    if "creativecommons.org/publicdomain/zero" in lowered:
        return "cc0"
    if "creativecommons.org/licenses/" in lowered:
        segment = lowered.split("creativecommons.org/licenses/", 1)[1].split("/", 1)[0]
        if segment in KNOWN_LICENSE_SLUGS or segment in CC_SLUGS:
            return segment

    s = lowered
    # URLs and "Creative Commons Attribution-NonCommercial-NoDerivatives".
    s = s.replace("creative commons", "cc")
    s = re.sub(r"attribution", "by", s)
    s = re.sub(r"non[\s_-]?commercial", "nc", s)
    s = re.sub(r"share[\s_-]?alike", "sa", s)
    s = re.sub(r"no[\s_-]?derivatives?", "nd", s)
    s = re.sub(r"\b(?:international|licen[cs]e)\b", " ", s)
    s = re.sub(r"\bversion\b", " ", s)
    s = re.sub(r"\b\d+(?:\.\d+)?\b", " ", s)
    tokens = [t for t in re.split(r"[^a-z0-9]+", s) if t]
    if not tokens:
        return None
    if tokens[0] == "creativecommons":
        tokens[0] = "cc"
    # "creativecommons.org/licenses/by/4.0" -> cc by.
    if "creativecommons" in tokens:
        idx = tokens.index("creativecommons")
        tokens = tokens[idx:]
        tokens[0] = "cc"
    candidate = "-".join(tokens)
    if candidate in KNOWN_LICENSE_SLUGS or candidate in CC_SLUGS:
        return candidate
    # URLs often contain a path segment "licenses".
    if "licenses" in tokens:
        idx = tokens.index("licenses")
        candidate = "-".join(tokens[idx + 1:])
        if candidate in KNOWN_LICENSE_SLUGS or candidate in CC_SLUGS:
            return candidate
    return None


def license_label(slug: Any) -> Optional[str]:
    if slug is None:
        return None
    slug = str(slug)
    if slug in LICENSE_LABELS:
        return LICENSE_LABELS[slug]
    if slug in CC_SLUGS:
        # Defensive: CC_SLUGS and LICENSE_LABELS should stay aligned.
        return slug.replace("-", " ").upper()
    return None


def normalize_license(value: Any) -> dict[str, Any]:
    raw = "" if value is None else str(value).strip()
    slug = license_slug(raw)
    return {
        "raw": raw,
        "slug": slug,
        "license": license_label(slug) or (raw or None),
    }


def local_allowlist_entry(identifier: str) -> Optional[dict[str, Any]]:
    """Build a journal policy from the local allowlist, or ``None``."""
    entry = ALWAYS_OA_JOURNALS.get(identifier)
    if entry is None:
        return None
    return {
        "source": "local_allowlist",
        "confidence": "high",
        "title": entry.get("title"),
        "license": license_label(entry.get("license_slug")),
        "license_slug": entry.get("license_slug"),
        "licenses": [license_label(entry.get("license_slug"))],
        "license_options": [license_label(entry.get("license_slug"))],
        "sherpa_id": None,
        "matched_issn": identifier,
        "retrieved_via": "allowlist",
    }


def _unescape_rsc(text: str) -> str:
    """Undo the JSON-in-JSON escaping used in Next.js server payloads.

    Avoid ``unicode_escape``: it interprets UTF-8 bytes as Latin-1 and corrupts
    publisher names and non-ASCII text.  These replacements are sufficient for
    the RSC quotes/control escapes we need to expose the policy arrays.
    """
    return (
        text.replace('\\"', '"')
        .replace("\\u0026", "&")
        .replace("\\u003c", "<")
        .replace("\\u003e", ">")
        .replace("\\n", "\n")
    )


def _json_array_after(text: str, key: str) -> list[Any]:
    """Return the first JSON array stored under ``"key":`` in an RSC payload."""
    candidates: list[list[Any]] = []
    pattern = re.compile(r'"%s"\s*:\s*\[' % re.escape(key))
    for match in pattern.finditer(text):
        start = text.find("[", match.start())
        if start < 0:
            continue
        decoder = json.JSONDecoder()
        try:
            value, _end = decoder.raw_decode(text[start:])
        except (ValueError, TypeError):
            continue
        if isinstance(value, list):
            candidates.append(value)
    if not candidates:
        return []
    # The first matching key can be an empty/false occurrence elsewhere in the
    # payload; prefer an array of policy-option objects with licence details.
    for candidate in candidates:
        if any(isinstance(item, dict) and "detail" in item for item in candidate):
            return candidate
    return candidates[0]


def _licence_data_from_detail(detail: Any) -> list[str]:
    values: list[str] = []
    if isinstance(detail, dict):
        label = str(detail.get("label") or detail.get("name") or detail.get("title") or "")
        data = detail.get("data")
        if label.strip().lower() in {"licence", "license"} and isinstance(data, list):
            values.extend(str(v).strip() for v in data if str(v).strip())
    elif isinstance(detail, list):
        for item in detail:
            values.extend(_licence_data_from_detail(item))
    return values


def _licences_from_policy_arrays(arrays: list[Any]) -> list[str]:
    result: list[str] = []
    for policy in arrays or []:
        if not isinstance(policy, dict):
            continue
        for field in ("detail", "details"):
            for item in policy.get(field, []) or []:
                result.extend(_licence_data_from_detail(item))
        # Some API-like shapes use a direct licence field.
        for key in ("licence", "license", "license_type", "licence_type"):
            value = policy.get(key)
            if isinstance(value, str) and value.strip():
                result.append(value.strip())
            elif isinstance(value, list):
                result.extend(str(v).strip() for v in value if str(v).strip())
    # Preserve order while removing duplicates, case-insensitively.
    seen: set[str] = set()
    unique: list[str] = []
    for value in result:
        marker = value.lower()
        if marker not in seen:
            seen.add(marker)
            unique.append(value)
    return unique


def parse_open_policy_finder_page(html: str) -> dict[str, Any]:
    """Parse licence options from a public ``/publication/{id}`` page.

    The page is a Next.js RSC stream.  Only the policy sections are read;
    footer links and the page's own CC BY-NC-ND licence are ignored.
    """
    text = _unescape_rsc(html or "")
    published = _json_array_after(text, "published")
    accepted = _json_array_after(text, "accepted")
    submitted = _json_array_after(text, "submitted")

    published_licences = _licences_from_policy_arrays(published)
    accepted_licences = _licences_from_policy_arrays(accepted)
    submitted_licences = _licences_from_policy_arrays(submitted)
    all_licences = _unique_ordered(
        published_licences + accepted_licences + submitted_licences
    )
    chosen_stage = "published"
    chosen = published_licences
    if not chosen:
        chosen_stage = "accepted"
        chosen = accepted_licences
    if not chosen:
        chosen_stage = "submitted"
        chosen = submitted_licences
    first_raw = chosen[0] if chosen else None
    first_normalised = normalize_license(first_raw) if first_raw else None
    return {
        "published_licenses": published_licences,
        "accepted_licenses": accepted_licences,
        "submitted_licenses": submitted_licences,
        "licenses": all_licences,
        "license_options": all_licences,
        "license": first_normalised["license"] if first_normalised else None,
        "license_slug": first_normalised["slug"] if first_normalised else None,
        "license_stage": chosen_stage,
    }


def _unique_ordered(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        marker = value.strip().lower()
        if value and marker not in seen:
            seen.add(marker)
            result.append(value)
    return result


def _publication_number_from_system_metadata(payload: Any) -> Optional[str]:
    if isinstance(payload, dict):
        metadata = payload.get("system_metadata")
        if isinstance(metadata, dict):
            return normalize_sherpa_id(metadata.get("id"))
        # Some API responses wrap the object in a one-item list.
        for value in payload.values():
            found = _publication_number_from_system_metadata(value)
            if found:
                return found
    elif isinstance(payload, list):
        for value in payload:
            found = _publication_number_from_system_metadata(value)
            if found:
                return found
    return None


def _walk_license_fields(node: Any) -> list[str]:
    """Generic licence extraction for API objects (schema is not stable)."""
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            normalized_key = str(key).lower()
            if normalized_key in {"licence", "license", "licence_type", "license_type"}:
                if isinstance(value, str):
                    found.append(value)
                elif isinstance(value, list):
                    found.extend(str(v) for v in value if str(v).strip())
            if normalized_key in {"licence_phrases", "license_phrases"} and isinstance(value, list):
                for item in value:
                    if isinstance(item, dict) and item.get("phrase"):
                        found.append(str(item["phrase"]))
            found.extend(_walk_license_fields(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_walk_license_fields(value))
    return found


def parse_open_policy_finder_api(payload: Any, fallback_id: Optional[str] = None) -> dict[str, Any]:
    licenses = _unique_ordered(_walk_license_fields(payload))
    first = normalize_license(licenses[0]) if licenses else None
    return {
        "published_licenses": licenses,
        "accepted_licenses": [],
        "submitted_licenses": [],
        "licenses": licenses,
        "license_options": licenses,
        "license": first["license"] if first else None,
        "license_slug": first["slug"] if first else None,
        "license_stage": "api",
        "sherpa_id": _publication_number_from_system_metadata(payload) or fallback_id,
    }


def _policy_keys(sherpa_id: Optional[str] = None, issn: Optional[str] = None,
                 eissn: Optional[str] = None) -> list[str]:
    keys: list[str] = []
    if sherpa_id:
        keys.append(f"sherpa:{sherpa_id}")
    if eissn:
        keys.append(f"issn:{eissn}")
    if issn and issn != eissn:
        keys.append(f"issn:{issn}")
    return keys


class OpenPolicyFinderClient:
    """Polite, cache-backed Open Policy Finder lookup.

    API keys are sent in the ``x-api-key`` header when configured.  Without a
    key, only public pages by numeric SHERPA ID can be resolved; an ISSN-only
    lookup then returns ``None`` unless an earlier SHERPA-ID lookup cached the
    ISSN as an alias.
    """

    def __init__(
        self,
        *,
        cache=None,
        api_key: Optional[str] = None,
        allow_network: bool = True,
        min_interval: float = 1.0,
        timeout: float = 25.0,
        email: str = "sglinkov@gmail.com",
        session=None,
    ):
        self.cache = cache
        self.api_key = api_key or os.environ.get("JISC_API_KEY") or None
        self.allow_network = allow_network
        self.min_interval = max(0.0, float(min_interval))
        self.timeout = timeout
        self.email = email if is_valid_contact_email(email) else "sglinkov@gmail.com"
        self.session = session or requests.Session()
        self._last_call = 0.0
        self.api_calls = 0
        self.page_calls = 0
        self.errors: list[str] = []

    def _pace(self) -> None:
        elapsed = time.monotonic() - self._last_call
        if self.min_interval and elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last_call = time.monotonic()

    def _headers(self) -> dict[str, str]:
        headers = {"User-Agent": USER_AGENT.format(email=self.email), "Accept": "application/json, text/html"}
        if self.api_key:
            headers["x-api-key"] = self.api_key
        return headers

    def _get_api(self, identifier: str) -> Optional[dict[str, Any]]:
        self._pace()
        self.api_calls += 1
        try:
            response = self.session.get(
                API_URL,
                params={"item-type": "publication", "format": "Json", "identifier": identifier},
                headers=self._headers(),
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            self.errors.append(f"Open Policy Finder API {identifier}: {exc}")
            return None
        if response.status_code != 200:
            self.errors.append(f"Open Policy Finder API {identifier}: HTTP {response.status_code}")
            return None
        try:
            data = response.json()
        except ValueError:
            self.errors.append(f"Open Policy Finder API {identifier}: invalid JSON")
            return None
        return data if isinstance(data, dict) else {"data": data}

    def _get_public_page(self, sherpa_id: str) -> Optional[str]:
        self._pace()
        self.page_calls += 1
        try:
            response = self.session.get(
                PUBLIC_URL.format(sherpa_id=sherpa_id),
                headers=self._headers(),
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            self.errors.append(f"Open Policy Finder page {sherpa_id}: {exc}")
            return None
        if response.status_code != 200:
            self.errors.append(
                f"Open Policy Finder page {sherpa_id}: HTTP {response.status_code}"
            )
            return None
        return response.text

    def _store(self, policy: dict[str, Any], sherpa_id: Optional[str],
               issn: Optional[str], eissn: Optional[str]) -> dict[str, Any]:
        primary = _policy_keys(sherpa_id, issn, eissn)[0]
        aliases = _policy_keys(sherpa_id, issn, eissn)[1:]
        policy = copy.deepcopy(policy)
        policy["sherpa_id"] = sherpa_id or policy.get("sherpa_id")
        policy.setdefault("source", "open_policy_finder")
        policy.setdefault("confidence", "medium")
        if self.cache is not None:
            self.cache.set_journal(primary, policy, aliases)
        return policy

    def lookup(self, *, sherpa_id: Optional[str] = None, issn: Optional[str] = None,
               eissn: Optional[str] = None) -> Optional[dict[str, Any]]:
        sherpa_id = normalize_sherpa_id(sherpa_id)
        issn = normalize_issn(issn)
        eissn = normalize_issn(eissn)
        if not (sherpa_id or issn or eissn):
            return None
        cache_keys = _policy_keys(sherpa_id, issn, eissn)
        if self.cache is not None:
            for key in cache_keys:
                cached = self.cache.get_journal(key)
                if cached:
                    cached = copy.deepcopy(cached)
                    cached["cache_hit"] = True
                    return cached
        if not self.allow_network:
            return None

        # Official API first when a key is available.  The endpoint accepts a
        # SHERPA ID, an ISSN or a title as its identifier.
        if self.api_key:
            identifier = sherpa_id or eissn or issn
            payload = self._get_api(identifier)
            if payload:
                policy = parse_open_policy_finder_api(payload, fallback_id=sherpa_id)
                if policy.get("licenses"):
                    return self._store(policy, sherpa_id, issn, eissn)

        # Keyless fallback: only the public page by numeric SHERPA ID contains
        # policy data.  ISSN-only pages are shells.
        if sherpa_id:
            html = self._get_public_page(sherpa_id)
            if html:
                parsed = parse_open_policy_finder_page(html)
                if parsed.get("licenses") or parsed.get("license"):
                    parsed.update({
                        "source": "open_policy_finder",
                        "confidence": "medium",
                        "sherpa_id": sherpa_id,
                        "retrieved_via": "public_page",
                    })
                    return self._store(parsed, sherpa_id, issn, eissn)
        return None


class JournalPolicyResolver:
    """Resolve a journal policy from the local allowlist, cache or Jisc."""

    def __init__(
        self,
        *,
        cache=None,
        allow_network: bool = True,
        api_key: Optional[str] = None,
        min_interval: float = 1.0,
        session=None,
    ):
        self.cache = cache
        self.client = OpenPolicyFinderClient(
            cache=cache,
            api_key=api_key,
            allow_network=allow_network,
            min_interval=min_interval,
            session=session,
        )

    def resolve(self, *, sherpa_id: Any = None, issn: Any = None,
                eissn: Any = None) -> Optional[dict[str, Any]]:
        sherpa_id = normalize_sherpa_id(sherpa_id)
        issn_n = normalize_issn(issn)
        eissn_n = normalize_issn(eissn)

        # Local allowlist is checked first, matching the precedence rule.
        for identifier in (eissn_n, issn_n):
            if identifier:
                local = local_allowlist_entry(identifier)
                if local:
                    return local

        return self.client.lookup(sherpa_id=sherpa_id, issn=issn_n, eissn=eissn_n)


def make_article_level(
    *,
    license_slug_value: Any = None,
    license_url: Optional[str] = None,
    source: Optional[str] = None,
    raw_license: Any = None,
    **extra: Any,
) -> dict[str, Any]:
    raw = raw_license if raw_license is not None else license_slug_value
    slug = license_slug_value if license_slug_value in KNOWN_LICENSE_SLUGS else license_slug(raw)
    normalized = normalize_license(slug or raw)
    label = normalized["license"] if slug else (str(raw).strip() if raw else None)
    result = {
        "license": label,
        "license_slug": slug or normalized["slug"],
        "license_url": license_url,
        "source": source,
        "raw": raw,
        "explicit": bool(label),
    }
    result.update(extra)
    return result


def _specific_slugs(policy: Mapping[str, Any]) -> set[str]:
    values: list[Any] = []
    for key in ("licenses", "license_options", "published_licenses",
                "accepted_licenses", "submitted_licenses"):
        value = policy.get(key)
        if isinstance(value, list):
            values.extend(value)
    if policy.get("license"):
        values.append(policy["license"])
    if policy.get("license_slug"):
        values.append(policy["license_slug"])
    slugs: set[str] = set()
    for value in values:
        slug = value if value in KNOWN_LICENSE_SLUGS else license_slug(value)
        if slug and slug not in {OPEN_OTHER_SLUG, CLOSED_SLUG}:
            slugs.add(slug)
    return slugs


def reconcile_licenses(
    article_level: Optional[Mapping[str, Any]] = None,
    journal_policy: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Combine facts using the agreed precedence and keep conflicts visible.

    Article-level facts win when they name a specific licence.  A generic
    ``open-other`` article fact blocks a more specific journal licence but is
    not itself writable, so it also produces ``needs_review``.  Journal facts
    are used only when no explicit article licence exists.
    """
    article = copy.deepcopy(dict(article_level)) if article_level else None
    policy = copy.deepcopy(dict(journal_policy)) if journal_policy else None

    article_slug = None
    article_label = None
    article_source = None
    article_explicit = False
    if article:
        article_slug = article.get("license_slug") or license_slug(article.get("license"))
        article_label = article.get("license") or license_label(article_slug)
        article_source = article.get("source")
        article_explicit = (
            article_source in ARTICLE_LEVEL_SOURCES
            and (bool(article.get("explicit")) or bool(article_label))
        )

    effective_label = None
    effective_slug = None
    effective_source = None
    effective_url = None
    selected = None

    article_generic_open = article_explicit and article_slug == OPEN_OTHER_SLUG
    if article_explicit and not article_generic_open:
        selected = "article"
        effective_label = article_label
        effective_slug = article_slug
        effective_source = article_source
        effective_url = article.get("license_url") if article else None
    elif policy and policy.get("license") and not article_generic_open:
        selected = "journal"
        effective_label = policy.get("license")
        effective_slug = policy.get("license_slug") or license_slug(effective_label)
        effective_source = policy.get("source")
        effective_url = policy.get("license_url")

    status = "resolved"
    notes: list[str] = []
    if article_generic_open:
        status = "needs_review"
        notes.append("article-level licence is generic OA; exact licence unknown")
    elif not effective_label:
        status = "needs_review"
        notes.append("no effective licence could be established")
    elif effective_slug in {OPEN_OTHER_SLUG, CLOSED_SLUG}:
        status = "needs_review"
        notes.append(f"licence is {effective_label!r}; an exact open licence is not available")
    elif effective_slug == "cc0":
        # CC0 is an explicit fact, but OMEGA has no licence term for it.
        status = "needs_review"
        notes.append("CC0 has no OMEGA licence term; not writable")
    elif effective_slug not in LICENSE_LABELS:
        status = "needs_review"
        notes.append(f"unrecognised licence {effective_label!r}")

    policy_conflict = False
    conflict_details = None
    policy_slugs = _specific_slugs(policy) if policy else set()
    article_specific = (
        article_explicit
        and bool(article_slug)
        and article_slug not in {OPEN_OTHER_SLUG, None}
    )
    if article_specific and policy_slugs and article_slug not in policy_slugs:
        policy_conflict = True
        status = "needs_review"
        measured = article_slug if article_slug in KNOWN_LICENSE_SLUGS else (article_label or article_slug)
        policy_measured = [
            license_label(slug) or slug for slug in sorted(policy_slugs)
        ]
        conflict_details = {
            "article_license": article_label,
            "article_license_slug": article_slug,
            "journal_policy_license": policy.get("license"),
            "journal_policy_licenses": sorted(policy_slugs),
            "journal_policy_license_labels": policy_measured,
        }
        notes.append(
            f"article licence {measured!r} conflicts with journal policy "
            f"{', '.join(policy_measured)}"
        )

    result = {
        "article_level": article,
        "journal_policy": policy,
        "effective_license": effective_label,
        "effective_license_slug": effective_slug,
        "effective_license_source": effective_source,
        "effective_license_url": effective_url,
        "effective_license_selected": selected,
        "policy_conflict": policy_conflict,
        "conflict_details": conflict_details,
        "status": status,
        "notes": notes,
    }
    return result
