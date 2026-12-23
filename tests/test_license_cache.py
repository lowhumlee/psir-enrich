import sqlite3
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from psir_enrich.enrich import run_enrichment
from psir_enrich.license_cache import (
    DEFAULT_TTL_DAYS,
    LicenseCache,
    default_cache_path,
)


def _age(cache, kind, seconds):
    cache.close()
    connection = sqlite3.connect(str(cache.path))
    connection.execute(
        "UPDATE cache_entries SET fetched_at = ? WHERE kind = ?",
        (time.time() - seconds, kind),
    )
    connection.commit()
    connection.close()
    return LicenseCache(cache.path, ttl_days=cache.ttl_seconds / 86400)


def test_default_ttl_is_30_days():
    assert DEFAULT_TTL_DAYS == 30


def test_memory_cache_and_context_manager():
    with LicenseCache(":memory:") as cache:
        assert cache.path == Path(":memory:")
        cache.set_article("10.1/A", {"license": "CC BY"})
        assert cache.get_article("10.1/a") == {"license": "CC BY"}
    with pytest.raises(sqlite3.ProgrammingError):
        cache.get_article("10.1/a")


def test_article_roundtrip_is_case_and_whitespace_insensitive(tmp_path):
    cache = LicenseCache(tmp_path / "cache.sqlite3")
    cache.set_article(" 10.1000/ABC ", {"license": "CC BY", "unicode": "≤"})
    assert cache.get_article("10.1000/abc") == {"license": "CC BY", "unicode": "≤"}
    cache.close()


def test_article_ttl_expires_and_deletes_row(tmp_path):
    path = tmp_path / "cache.sqlite3"
    cache = LicenseCache(path, ttl_days=1)
    cache.set_article("10.1/expired", {"license": "CC BY"})
    cache = _age(cache, "article", 2 * 86400)
    assert cache.get_article("10.1/expired") is None
    rows = cache._conn.execute(
        "SELECT COUNT(*) FROM cache_entries WHERE kind = 'article'"
    ).fetchone()[0]
    assert rows == 0
    cache.close()


def test_zero_ttl_disables_expiry(tmp_path):
    cache = LicenseCache(tmp_path / "cache.sqlite3", ttl_days=0)
    cache.set_article("10.1/old", {"license": "CC BY"})
    cache = _age(cache, "article", 365 * 86400)
    assert cache.get_article("10.1/old") == {"license": "CC BY"}
    cache.close()


def test_error_payloads_are_never_cached_for_articles(tmp_path):
    cache = LicenseCache(tmp_path / "cache.sqlite3")
    cache.set_article("10.1/error", {"_error": "HTTP 404", "_calls": 1})
    assert cache.get_article("10.1/error") is None
    cache.close()


def test_error_payloads_are_never_cached_for_journals(tmp_path):
    cache = LicenseCache(tmp_path / "cache.sqlite3")
    cache.set_journal("sherpa:24786", {"_error": "HTTP 403"}, ["issn:2227-9059"])
    assert cache.get_journal("sherpa:24786") is None
    assert cache.get_journal("issn:2227-9059") is None
    cache.close()


def test_error_payload_does_not_clobber_a_good_article_entry(tmp_path):
    cache = LicenseCache(tmp_path / "cache.sqlite3")
    cache.set_article("10.1/good", {"license": "CC BY"})
    cache.set_article("10.1/good", {"_error": "temporary failure"})
    assert cache.get_article("10.1/good") == {"license": "CC BY"}
    cache.close()


def test_error_payload_does_not_clobber_a_good_journal_entry(tmp_path):
    cache = LicenseCache(tmp_path / "cache.sqlite3")
    cache.set_journal("sherpa:24786", {"license": "CC BY"})
    cache.set_journal("sherpa:24786", {"_error": "temporary failure"})
    assert cache.get_journal("sherpa:24786") == {"license": "CC BY"}
    cache.close()


def test_journal_primary_key_and_aliases(tmp_path):
    cache = LicenseCache(tmp_path / "cache.sqlite3")
    policy = {"license": "CC BY", "sherpa_id": "24786"}
    cache.set_journal(
        "sherpa:24786",
        policy,
        ["issn:2227-9059", "issn:2227-9059", "", None],
    )
    assert cache.get_journal("sherpa:24786") == policy
    assert cache.get_journal("issn:2227-9059") == policy
    cache.close()


def test_journal_ttl_expires_all_aliases(tmp_path):
    path = tmp_path / "cache.sqlite3"
    cache = LicenseCache(path, ttl_days=1)
    cache.set_journal("sherpa:24786", {"license": "CC BY"}, ["issn:2227-9059"])
    cache = _age(cache, "journal", 2 * 86400)
    assert cache.get_journal("sherpa:24786") is None
    # Aliases are independent rows; the first miss only removes its own row.
    rows = cache._conn.execute(
        "SELECT COUNT(*) FROM cache_entries WHERE kind = 'journal'"
    ).fetchone()[0]
    assert rows == 1
    assert cache.get_journal("issn:2227-9059") is None
    cache.close()


def test_malformed_cached_json_is_ignored(tmp_path):
    cache = LicenseCache(tmp_path / "cache.sqlite3")
    cache._conn.execute(
        "INSERT INTO cache_entries (kind, key, payload, fetched_at) "
        "VALUES ('article', '10.1/bad', '{not json', ?)",
        (time.time(),),
    )
    cache._conn.commit()
    assert cache.get_article("10.1/bad") is None
    cache.close()


def test_default_cache_path_prefers_environment_file(tmp_path, monkeypatch):
    target = tmp_path / "custom.sqlite3"
    monkeypatch.setenv("PSIR_LICENSE_CACHE", str(target))
    assert default_cache_path() == target


def test_default_cache_path_treats_suffixless_environment_value_as_directory(
    tmp_path, monkeypatch
):
    directory = tmp_path / "cache-dir"
    monkeypatch.setenv("PSIR_LICENSE_CACHE", str(directory))
    assert default_cache_path() == directory / "license_cache.sqlite3"


def test_default_cache_path_treats_existing_dotted_directory_as_directory(
    tmp_path, monkeypatch
):
    directory = tmp_path / "cache.v2"
    directory.mkdir()
    monkeypatch.setenv("PSIR_LICENSE_CACHE", str(directory))
    assert default_cache_path() == directory / "license_cache.sqlite3"


def test_default_cache_path_honours_trailing_separator(tmp_path, monkeypatch):
    directory = tmp_path / "cache.v2"
    monkeypatch.setenv("PSIR_LICENSE_CACHE", str(directory) + "\\")
    assert default_cache_path() == directory / "license_cache.sqlite3"


def test_default_cache_path_falls_back_to_home(tmp_path, monkeypatch):
    monkeypatch.delenv("PSIR_LICENSE_CACHE", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert (
        default_cache_path()
        == tmp_path / ".psir-enrich" / "license_cache.sqlite3"
    )


MINIMAL_XML = b"""<?xml version="1.0"?>
<collection xmlns:ns2="http://ii.pw.edu.pl/lib">
    <ns2:article>
        <id>UMV001</id>
        <title>Cache ownership</title>
        <doi>10.1371/journal.pone.0145800</doi>
    </ns2:article>
</collection>"""


class _RecordingCache:
    opened = []

    def __init__(self, path):
        self.path = path
        self.closed = False
        self.opened.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.closed = True


class _FakeLicenseClient:
    seen_cache = []

    def __init__(self, email=None, min_interval=0.1, cache=None):
        self.daily_count = 0
        self.errors = 0
        self.seen_cache.append(cache)

    def lookup_by_doi(self, doi):
        return {
            "license_slug": "cc-by",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
            "source": "crossref",
            "_calls": 1,
        }


class _FailingLicenseClient:
    def __init__(self, email=None, min_interval=0.1, cache=None):
        raise RuntimeError("boom")


class _PolicyClient:
    api_calls = 2
    page_calls = 3
    errors = ["one", "two"]


class _PolicyResolver:
    client = _PolicyClient()

    def resolve(self, **kwargs):
        return None


class _MinimalResolver:
    def resolve(self, **kwargs):
        return None


def test_path_cache_is_closed_after_success(tmp_path):
    _RecordingCache.opened.clear()
    _FakeLicenseClient.seen_cache.clear()
    with (
        patch("psir_enrich.enrich.LicenseCache", _RecordingCache),
        patch("psir_enrich.enrich.LicenseClient", _FakeLicenseClient),
    ):
        run_enrichment(
            MINIMAL_XML,
            license_email="researcher@mu-varna.bg",
            license_cache_path=tmp_path / "cache.sqlite3",
        )
    assert len(_RecordingCache.opened) == 1
    assert _RecordingCache.opened[0].closed is True
    assert _FakeLicenseClient.seen_cache == [_RecordingCache.opened[0]]


def test_path_cache_is_closed_after_exception(tmp_path):
    _RecordingCache.opened.clear()
    with (
        patch("psir_enrich.enrich.LicenseCache", _RecordingCache),
        patch("psir_enrich.enrich.LicenseClient", _FailingLicenseClient),
    ):
        with pytest.raises(RuntimeError, match="boom"):
            run_enrichment(
                MINIMAL_XML,
                license_email="researcher@mu-varna.bg",
                license_cache_path=tmp_path / "cache.sqlite3",
            )
    assert len(_RecordingCache.opened) == 1
    assert _RecordingCache.opened[0].closed is True


def test_unwritable_path_cache_is_skipped_with_warning(tmp_path):
    _FakeLicenseClient.seen_cache.clear()
    with (
        patch(
            "psir_enrich.enrich.LicenseCache",
            side_effect=PermissionError(5, "Access is denied"),
        ),
        patch("psir_enrich.enrich.LicenseClient", _FakeLicenseClient),
    ):
        result = run_enrichment(
            MINIMAL_XML,
            license_email="researcher@mu-varna.bg",
            license_cache_path=tmp_path / "unavailable" / "cache.sqlite3",
        )
    assert _FakeLicenseClient.seen_cache == [None]
    assert result.n_articles == 1
    assert "Licence cache disabled" in result.cache_warning
    assert "Access is denied" in result.cache_warning


def test_injected_cache_is_left_open():
    cache = _RecordingCache("injected")
    _FakeLicenseClient.seen_cache.clear()
    with patch("psir_enrich.enrich.LicenseClient", _FakeLicenseClient):
        run_enrichment(
            MINIMAL_XML,
            license_email="researcher@mu-varna.bg",
            license_cache=cache,
        )
    assert _FakeLicenseClient.seen_cache == [cache]
    assert cache.closed is False


def test_policy_counters_are_reported():
    result = run_enrichment(
        MINIMAL_XML,
        license_policy_resolver=_PolicyResolver(),
    )
    assert result.n_policy_calls == 5
    assert result.n_policy_errors == 2


def test_injected_resolver_without_client_reports_zero_counters():
    result = run_enrichment(
        MINIMAL_XML,
        license_policy_resolver=_MinimalResolver(),
    )
    assert result.n_policy_calls == 0
    assert result.n_policy_errors == 0
