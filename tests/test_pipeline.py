import json
import random

import pytest

from pipeline import fetch, ingest, train
from pipeline.storage import LocalStorage, UploadError, put_verified, sha256_hex

WORDS = {
    "business": "market stocks earnings bank revenue shares investors economy",
    "health": "hospital vaccine patients doctors disease study medicine cancer",
    "science": "nasa planet researchers species fossil telescope physics climate",
    "technology": "apple software ai chip startup app google smartphone",
}


def fake_articles(n_per_cat=40, seed=0, day="d1"):
    rng = random.Random(seed)
    out = []
    for cat, words in WORDS.items():
        vocab = words.split()
        for i in range(n_per_cat):
            title = " ".join(rng.choice(vocab) for _ in range(6))
            raw = {"url": f"https://example.com/{day}/{cat}/{i}", "title": title,
                   "description": " ".join(rng.choice(vocab) for _ in range(10)),
                   "source": {"name": "Example"}, "publishedAt": "2026-12-10T00:00:00Z"}
            out.append(fetch.normalize(raw, cat, "test"))
    return out


class FlakyStorage(LocalStorage):
    """Fails the first `failures` uploads, like a dropped connection."""

    def __init__(self, root, failures):
        super().__init__(root)
        self.failures = failures

    def put_bytes(self, key, data, sha256):
        if self.failures > 0:
            self.failures -= 1
            raise ConnectionError("simulated network drop")
        super().put_bytes(key, data, sha256)


class CorruptingStorage(LocalStorage):
    def put_bytes(self, key, data, sha256):
        super().put_bytes(key, data[:-1], sha256)  # truncated upload


def test_normalize_drops_removed_and_ids_are_stable():
    assert fetch.normalize({"url": "u", "title": "[Removed]"}, "health", "t") is None
    a = fetch.normalize({"url": "https://x/1", "title": "T"}, "health", "t")
    b = fetch.normalize({"url": "https://x/1 ", "title": "T2"}, "science", "t")
    assert a["id"] == b["id"]


def test_upload_retries_after_network_drop(tmp_path):
    s = FlakyStorage(tmp_path, failures=2)
    digest = put_verified(s, "k", b"hello", sleep=lambda _: None)
    assert digest == sha256_hex(b"hello") and s.get_bytes("k") == b"hello"


def test_upload_detects_corruption_and_gives_up(tmp_path):
    with pytest.raises(UploadError):
        put_verified(CorruptingStorage(tmp_path), "k", b"hello", attempts=3, sleep=lambda _: None)


def test_rerun_after_interruption_creates_no_duplicates(tmp_path):
    s = LocalStorage(tmp_path / "bucket")
    arts = fake_articles()
    m1 = ingest.ingest(s, arts, tmp_path / "w1")
    m2 = ingest.ingest(s, arts, tmp_path / "w2")  # same news again
    assert m1["n_articles"] == m2["n_articles"] == len(arts)
    assert m2["new_articles"] == 0 and m1["dataset_version"] == m2["dataset_version"]


def test_crash_before_catalog_upload_is_recoverable(tmp_path, monkeypatch):
    s = LocalStorage(tmp_path / "bucket")
    arts = fake_articles()
    real = ingest.put_verified

    def crash_on_catalog(storage, key, data, **kw):
        if key == ingest.CATALOG_KEY:
            raise UploadError("simulated crash")
        return real(storage, key, data, **kw)

    monkeypatch.setattr(ingest, "put_verified", crash_on_catalog)
    with pytest.raises(UploadError):
        ingest.ingest(s, arts, tmp_path / "w1")
    monkeypatch.setattr(ingest, "put_verified", real)
    m = ingest.ingest(s, arts, tmp_path / "w2")  # rerun recovers
    assert m["n_articles"] == len(arts)
    assert len(m["batches"]) == 1  # same content -> same batch key, no duplicate


def test_new_day_creates_new_dataset_version(tmp_path):
    s = LocalStorage(tmp_path / "bucket")
    v1 = ingest.ingest(s, fake_articles(day="d1"), tmp_path / "w1")["dataset_version"]
    v2 = ingest.ingest(s, fake_articles(day="d2", seed=1), tmp_path / "w2")["dataset_version"]
    assert v1 != v2
    assert json.loads(s.get_bytes(f"manifests/{v1}.json"))["dataset_version"] == v1  # old version kept


def test_training_is_reproducible_and_beats_baseline(tmp_path):
    s = LocalStorage(tmp_path / "bucket")
    ingest.ingest(s, fake_articles(), tmp_path / "w")
    rec = train.run(s)
    assert rec["metrics"]["accuracy"] > rec["metrics"]["baseline_accuracy"]
    same, _, _ = train.reproduce(s, rec["run_id"])
    assert same


def test_training_refuses_tampered_data(tmp_path):
    s = LocalStorage(tmp_path / "bucket")
    m = ingest.ingest(s, fake_articles(), tmp_path / "w")
    key = m["batches"][0]["key"]
    (tmp_path / "bucket" / key).write_bytes(b'{"tampered": true}\n')
    with pytest.raises(train.DataIntegrityError):
        train.run(s)
