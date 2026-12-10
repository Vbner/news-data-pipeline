"""Ingestion: new articles -> verified batch in storage -> catalog -> dataset manifest.

Order matters for recovery:
  1. upload the batch and verify its checksum
  2. only then record it in the catalog
  3. upload the catalog, then write a manifest (a versioned dataset)
If the job is interrupted at any step, rerunning it is safe: nothing is
duplicated, and the manifest only ever lists batches that were verified.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from .catalog import Catalog
from .storage import Storage, put_verified, sha256_hex

log = logging.getLogger(__name__)

CATALOG_KEY = "catalog/catalog.sqlite"


def _jsonl(articles: list[dict]) -> bytes:
    rows = sorted(articles, key=lambda a: a["id"])
    return ("\n".join(json.dumps(a, sort_keys=True) for a in rows) + "\n").encode()


def build_manifest(catalog: Catalog) -> dict:
    batches = catalog.batches()
    fingerprint = "\n".join(f"{k}:{s}" for k, s in batches).encode()
    counts = catalog.counts_by_category()
    return {
        "dataset_version": sha256_hex(fingerprint)[:16],
        "n_articles": sum(counts.values()),
        "counts": dict(sorted(counts.items())),
        "batches": [{"key": k, "sha256": s} for k, s in batches],
    }


def ingest(storage: Storage, articles: list[dict], workdir: str | Path, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    db_path = workdir / "catalog.sqlite"
    db_path.unlink(missing_ok=True)

    if storage.remote_sha256(CATALOG_KEY):
        db_path.write_bytes(storage.get_bytes(CATALOG_KEY))
    catalog = Catalog(db_path)

    try:
        known = catalog.known_ids([a["id"] for a in articles])
        new = [a for a in articles if a["id"] not in known]
        log.info("%d fetched, %d new, %d already in catalog", len(articles), len(new), len(known))

        if new:
            data = _jsonl(new)
            digest = sha256_hex(data)
            key = f"raw/date={now:%Y-%m-%d}/{digest[:16]}.jsonl"
            put_verified(storage, key, data)  # 1. verified upload
            catalog.record_batch(key, digest, new, now.isoformat(timespec="seconds"))  # 2. then record

        manifest = build_manifest(catalog)
    finally:
        catalog.close()

    put_verified(storage, CATALOG_KEY, db_path.read_bytes())  # 3. catalog
    body = json.dumps(manifest, indent=2, sort_keys=True).encode()
    put_verified(storage, f"manifests/{manifest['dataset_version']}.json", body)
    put_verified(storage, "manifests/latest.json", body)
    manifest["new_articles"] = len(new)
    return manifest
