"""SQLite catalog: which articles we have, and which verified batch holds them.

The catalog is only updated AFTER a batch upload is verified. If the job dies
mid-upload, the catalog never points at a missing or partial file, and the
next run simply re-ingests those articles.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    key        TEXT PRIMARY KEY,
    sha256     TEXT NOT NULL,
    n_articles INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS articles (
    id           TEXT PRIMARY KEY,
    url          TEXT NOT NULL,
    title        TEXT NOT NULL,
    category     TEXT NOT NULL,
    published_at TEXT,
    batch_key    TEXT NOT NULL REFERENCES batches(key)
);
"""


class Catalog:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.db = sqlite3.connect(self.path)
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def known_ids(self, ids: list[str]) -> set[str]:
        if not ids:
            return set()
        q = f"SELECT id FROM articles WHERE id IN ({','.join('?' * len(ids))})"
        return {r[0] for r in self.db.execute(q, ids)}

    def record_batch(self, key: str, sha256: str, articles: list[dict], created_at: str) -> None:
        with self.db:  # one transaction: all or nothing
            self.db.execute(
                "INSERT OR IGNORE INTO batches VALUES (?,?,?,?)",
                (key, sha256, len(articles), created_at),
            )
            self.db.executemany(
                "INSERT OR IGNORE INTO articles VALUES (?,?,?,?,?,?)",
                [(a["id"], a["url"], a["title"], a["category"], a["published_at"], key) for a in articles],
            )

    def batches(self) -> list[tuple[str, str]]:
        return list(self.db.execute("SELECT key, sha256 FROM batches ORDER BY key"))

    def counts_by_category(self) -> dict[str, int]:
        return dict(self.db.execute("SELECT category, COUNT(*) FROM articles GROUP BY category"))
