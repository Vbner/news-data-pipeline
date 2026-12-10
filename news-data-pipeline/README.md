# News Data Pipeline

A small, production-style data pipeline on AWS: it ingests news headlines every day,
stores them as verified, versioned datasets in S3, and trains a topic classifier whose
results anyone can reproduce from the pinned data and code.

It grew out of a class project (an AI news agent that used NewsAPI and Google Gemini to
build a daily PDF briefing, run locally with Windows Task Scheduler). This version moves
that idea to the cloud and focuses on what the original lacked: reliable storage,
safe recovery from failures, infrastructure as code, CI/CD, and reproducible training.

## Architecture

```
GitHub Actions (daily cron, OIDC role - no stored AWS keys)
  │
  ├─ ingest ──► NewsAPI (business, health, science, technology)
  │               │  retries with backoff on 429/5xx
  │               ▼
  │            dedupe by stable article ID (SHA-256 of URL)
  │               ▼
  │            S3  raw/date=YYYY-MM-DD/<sha>.jsonl   (upload verified by SHA-256)
  │               ▼
  │            SQLite catalog (articles, batches)  → S3 catalog/
  │               ▼
  │            manifests/<dataset_version>.json     (versioned dataset)
  │
  ├─ train ───► TF-IDF + logistic regression, ID-hash train/test split
  │               ▼
  │            runs/<run_id>/run.json  (dataset version, code version, params, metrics)
  │
  └─ reproduce (fresh runner) ─► retrain from the pinned version, must match exactly
```

Infrastructure (`infra/`, Terraform): private, encrypted, versioned S3 bucket; GitHub OIDC
provider; an IAM role that only workflows on `main` of this repository can assume, limited
to `ListBucket`, `GetObject` and `PutObject` on this one bucket (it cannot delete data).

## Failure recovery

| Failure | What happens |
|---|---|
| NewsAPI timeout or 429/5xx | Retried with exponential backoff |
| Upload interrupted or corrupted | S3 validates the SHA-256 on upload and the pipeline confirms it afterward; a mismatch is retried, and after 5 attempts the run fails loudly |
| Job dies after a batch upload but before the catalog is saved | Rerun is safe: same content gives the same key, upload is skipped, nothing is duplicated |
| A stored batch is altered later | Training refuses to run: every batch is checked against the SHA-256 in the manifest |
| Two runs at once | Blocked by a workflow concurrency group |

Each case is covered by a test in `tests/test_pipeline.py`.

## Reproducibility

A training run is identified by `run_id = hash(dataset_version, code_version, params)`.
The run record stores the metrics and a SHA-256 of the held-out predictions. The daily
workflow re-trains on a separate, fresh runner and fails if anything differs.

```bash
python -m pipeline reproduce <run_id>   # MATCH or MISMATCH (exit code 1)
```

The train/test split is by article-ID hash, so an article never moves between splits as
the dataset grows. Results are compared with a majority-class baseline.

## Run it

```bash
pip install -r requirements.txt
pytest -q

# locally, no AWS needed
export NEWSAPI_KEY=...
python -m pipeline --storage local:./data ingest
python -m pipeline --storage local:./data train

# against S3
python -m pipeline --storage s3://<bucket> ingest
```

Workflows: `ci.yml` (tests, `terraform fmt`/`validate` on every push), `pipeline.yml`
(daily ingest → train → reproduce), `release.yml` (tag `v*` → tests → approval on the
`production` environment → GitHub release with a SHA-256 checksum).

## Limits and next steps

- The model is deliberately simple; the point is the pipeline around it.
- Terraform state is local; next step is an S3 backend with state locking.
- Next: add the Gemini summarization step from the original project as a separate stage,
  and alerts when a scheduled run fails.
