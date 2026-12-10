"""Train and evaluate a headline-topic classifier on a versioned dataset.

Every run is pinned to (dataset_version, code_version, params). The run
record stores the metrics plus a fingerprint of the held-out predictions,
so anyone can rerun it and check they got exactly the same result.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from collections import Counter

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, confusion_matrix, f1_score
from sklearn.pipeline import make_pipeline

from .storage import Storage, put_verified, sha256_hex

log = logging.getLogger(__name__)

DEFAULT_PARAMS = {"C": 4.0, "ngram_max": 2, "min_df": 1, "holdout_mod": 5}


class DataIntegrityError(RuntimeError):
    pass


def code_version() -> str:
    if os.environ.get("GITHUB_SHA"):
        return os.environ["GITHUB_SHA"][:12]
    try:
        return subprocess.check_output(["git", "rev-parse", "--short=12", "HEAD"], text=True).strip()
    except Exception:
        return "unknown"


def load_manifest(storage: Storage, version: str = "latest") -> dict:
    return json.loads(storage.get_bytes(f"manifests/{version}.json"))


def load_dataset(storage: Storage, manifest: dict) -> list[dict]:
    """Read every batch in the manifest and verify it has not changed."""
    articles: dict[str, dict] = {}
    for batch in manifest["batches"]:
        data = storage.get_bytes(batch["key"])
        if sha256_hex(data) != batch["sha256"]:
            raise DataIntegrityError(f"{batch['key']} does not match its recorded checksum")
        for line in data.decode().splitlines():
            if line.strip():
                a = json.loads(line)
                articles.setdefault(a["id"], a)
    return [articles[k] for k in sorted(articles)]


def is_holdout(article_id: str, mod: int) -> bool:
    # Split by ID hash, not at random: an article stays in the same split
    # forever, even as new days of data are added.
    return int(article_id[:8], 16) % mod == 0


def text_of(a: dict) -> str:
    return f"{a['title']}. {a.get('description', '')}"


def train_and_evaluate(articles: list[dict], params: dict) -> dict:
    train = [a for a in articles if not is_holdout(a["id"], params["holdout_mod"])]
    test = [a for a in articles if is_holdout(a["id"], params["holdout_mod"])]
    if len({a["category"] for a in train}) < 2 or not test:
        raise ValueError("not enough data yet: need 2+ categories in train and a non-empty test set")

    model = make_pipeline(
        TfidfVectorizer(ngram_range=(1, params["ngram_max"]), min_df=params["min_df"], sublinear_tf=True),
        LogisticRegression(C=params["C"], max_iter=2000),
    )
    model.fit([text_of(a) for a in train], [a["category"] for a in train])

    y_true = [a["category"] for a in test]
    y_pred = list(model.predict([text_of(a) for a in test]))
    labels = sorted(set(y_true) | set(y_pred))
    majority = Counter(a["category"] for a in train).most_common(1)[0][0]

    return {
        "n_train": len(train),
        "n_test": len(test),
        "accuracy": round(accuracy_score(y_true, y_pred), 4),
        "macro_f1": round(f1_score(y_true, y_pred, average="macro", zero_division=0), 4),
        "baseline_accuracy": round(sum(y == majority for y in y_true) / len(y_true), 4),
        "labels": labels,
        "confusion_matrix": confusion_matrix(y_true, y_pred, labels=labels).tolist(),
        "predictions_sha256": sha256_hex(
            json.dumps([[a["id"], p] for a, p in zip(test, y_pred)]).encode()
        ),
    }


def run(storage: Storage, dataset_version: str = "latest", params: dict | None = None) -> dict:
    params = {**DEFAULT_PARAMS, **(params or {})}
    manifest = load_manifest(storage, dataset_version)
    articles = load_dataset(storage, manifest)
    metrics = train_and_evaluate(articles, params)
    pinned = {
        "dataset_version": manifest["dataset_version"],
        "code_version": code_version(),
        "params": params,
    }
    record = {
        "run_id": sha256_hex(json.dumps(pinned, sort_keys=True).encode())[:12],
        **pinned,
        "metrics": metrics,
    }
    put_verified(storage, f"runs/{record['run_id']}/run.json", json.dumps(record, indent=2, sort_keys=True).encode())
    return record


def reproduce(storage: Storage, run_id: str) -> tuple[bool, dict, dict]:
    """Rerun a recorded run from its pinned data and params; compare results."""
    original = json.loads(storage.get_bytes(f"runs/{run_id}/run.json"))
    manifest = load_manifest(storage, original["dataset_version"])
    metrics = train_and_evaluate(load_dataset(storage, manifest), original["params"])
    if code_version() != original["code_version"]:
        log.warning("code version differs: %s now vs %s recorded", code_version(), original["code_version"])
    return metrics == original["metrics"], original, metrics
