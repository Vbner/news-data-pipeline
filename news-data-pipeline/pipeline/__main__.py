"""Command line:

    python -m pipeline ingest              # fetch news -> verified, versioned dataset
    python -m pipeline train               # train + evaluate on the latest dataset version
    python -m pipeline reproduce RUN_ID    # rerun a recorded training run and compare

Storage comes from --storage or PIPELINE_STORAGE ('s3://bucket' or 'local:./data').
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from . import fetch, ingest, train
from .storage import storage_from_uri


def summary(text: str) -> None:
    """Print, and also add to the GitHub Actions job summary when running there."""
    print(text)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write(text + "\n")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="pipeline")
    p.add_argument("--storage", default=os.environ.get("PIPELINE_STORAGE", "local:./data"))
    sub = p.add_subparsers(dest="cmd", required=True)
    pi = sub.add_parser("ingest")
    pi.add_argument("--from-file", help="JSON list of NewsAPI-style articles per category (offline testing)")
    pt = sub.add_parser("train")
    pt.add_argument("--dataset-version", default="latest")
    pr = sub.add_parser("reproduce")
    pr.add_argument("run_id")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    storage = storage_from_uri(args.storage)
    Path("artifacts").mkdir(exist_ok=True)

    if args.cmd == "ingest":
        if args.from_file:
            raw = json.loads(Path(args.from_file).read_text())
            articles = [a for cat, items in raw.items() for r in items
                        if (a := fetch.normalize(r, cat, "offline"))]
        else:
            key = os.environ.get("NEWSAPI_KEY")
            if not key:
                print("NEWSAPI_KEY is not set", file=sys.stderr)
                return 2
            articles = fetch.fetch_all(key)
        m = ingest.ingest(storage, articles, workdir="artifacts")
        Path("artifacts/manifest.json").write_text(json.dumps(m, indent=2))
        summary(f"### Ingest\nDataset version `{m['dataset_version']}`: "
                f"{m['n_articles']} articles ({m['new_articles']} new) {m['counts']}")

    elif args.cmd == "train":
        rec = train.run(storage, args.dataset_version)
        Path("artifacts/run.json").write_text(json.dumps(rec, indent=2))
        m = rec["metrics"]
        summary(f"### Training run `{rec['run_id']}`\n"
                f"dataset `{rec['dataset_version']}`, code `{rec['code_version']}`\n\n"
                f"accuracy {m['accuracy']} (baseline {m['baseline_accuracy']}), "
                f"macro F1 {m['macro_f1']}, train/test {m['n_train']}/{m['n_test']}")

    elif args.cmd == "reproduce":
        same, original, metrics = train.reproduce(storage, args.run_id)
        summary(f"### Reproduce `{args.run_id}`: {'MATCH' if same else 'MISMATCH'}")
        if not same:
            print(json.dumps({"recorded": original["metrics"], "now": metrics}, indent=2))
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
