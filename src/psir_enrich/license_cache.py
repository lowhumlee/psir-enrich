"""Small SQLite cache for licence lookups.

Article-level Crossref/Unpaywall results are cached by DOI and journal-level
Open Policy Finder results by ``sherpa:<id>`` or ``issn:<normalised>``.
The cache is deliberately a plain file DB: it survives CLI runs, can be
inspected with any SQLite browser, and is trivial to point at a temporary
file in tests.

Errors are never cached.  A negative result ("no licence") is also not
cached, so a later source update can be picked up on the next run.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable, Optional

DEFAULT_TTL_DAYS = 30


def default_cache_path() -> Path:
    """Return the configured cache path.

    ``PSIR_LICENSE_CACHE`` may name a file or a directory.  The default lives
    outside the repository so a cache never gets committed accidentally.
    """
    raw = os.environ.get("PSIR_LICENSE_CACHE")
    if raw:
        # A trailing separator or a suffix-less value names a directory.  This
        # also avoids creating a *file* called like a directory when the
        # directory does not exist yet.
        p = Path(raw).expanduser()
        looks_like_dir = raw.endswith(("/", "\\")) or p.suffix == ""
        if (p.exists() and p.is_dir()) or looks_like_dir:
            return p / "license_cache.sqlite3"
        return p
    return Path.home() / ".psir-enrich" / "license_cache.sqlite3"


class LicenseCache:
    """SQLite-backed cache with wall-clock TTLs."""

    def __init__(self, path: Optional[os.PathLike | str] = None,
                 ttl_days: float = DEFAULT_TTL_DAYS):
        self.path = Path(path) if path else default_cache_path()
        self.ttl_seconds = max(0.0, float(ttl_days)) * 86400
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cache_entries (
                kind TEXT NOT NULL,
                key TEXT NOT NULL,
                payload TEXT NOT NULL,
                fetched_at REAL NOT NULL,
                PRIMARY KEY (kind, key)
            )
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "LicenseCache":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- generic ---------------------------------------------------------
    def _get(self, kind: str, key: str) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT payload, fetched_at FROM cache_entries "
            "WHERE kind = ? AND key = ?",
            (kind, key),
        ).fetchone()
        if row is None:
            return None
        if self.ttl_seconds and time.time() - row["fetched_at"] > self.ttl_seconds:
            self._conn.execute(
                "DELETE FROM cache_entries WHERE kind = ? AND key = ?",
                (kind, key),
            )
            self._conn.commit()
            return None
        try:
            return json.loads(row["payload"])
        except (TypeError, ValueError):
            return None

    def _put(self, kind: str, key: str, payload: dict[str, Any]) -> None:
        self._conn.execute(
            "INSERT INTO cache_entries (kind, key, payload, fetched_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(kind, key) DO UPDATE SET "
            "payload = excluded.payload, fetched_at = excluded.fetched_at",
            (kind, key, json.dumps(payload, ensure_ascii=False), time.time()),
        )
        self._conn.commit()

    # -- article-level (DOI) --------------------------------------------
    def get_article(self, doi: str) -> Optional[dict[str, Any]]:
        return self._get("article", doi.lower().strip())

    def set_article(self, doi: str, payload: dict[str, Any]) -> None:
        if "_error" in payload:
            return
        self._put("article", doi.lower().strip(), payload)

    # -- journal-level (SHERPA ID / ISSN) -------------------------------
    def get_journal(self, key: str) -> Optional[dict[str, Any]]:
        return self._get("journal", key)

    def set_journal(self, key: str, payload: dict[str, Any],
                    aliases: Iterable[str] = ()) -> None:
        """Store a policy under its primary key and any identifier aliases."""
        if "_error" in payload:
            return
        keys = [key] + [a for a in aliases if a and a != key]
        for k in keys:
            self._put("journal", k, payload)
