"""Fetch and normalize headlines from NewsAPI (https://newsapi.org)."""

from __future__ import annotations

import hashlib
import logging
import time
from datetime import datetime, timezone
from typing import Callable

import requests

log = logging.getLogger(__name__)

API_URL = "https://newsapi.org/v2/top-headlines"
CATEGORIES = ["business", "health", "science", "technology"]
RETRYABLE = {429, 500, 502, 503, 504}


def article_id(url: str) -> str:
    """Stable ID: the same story always gets the same ID, so reruns dedupe."""
    return hashlib.sha256(url.strip().encode()).hexdigest()


def normalize(raw: dict, category: str, fetched_at: str) -> dict | None:
    url = (raw.get("url") or "").strip()
    title = (raw.get("title") or "").strip()
    if not url or not title or title == "[Removed]":
        return None
    return {
        "id": article_id(url),
        "url": url,
        "title": title,
        "description": (raw.get("description") or "").strip(),
        "source": (raw.get("source") or {}).get("name") or "",
        "published_at": raw.get("publishedAt") or "",
        "image_url": raw.get("urlToImage") or "",
        "category": category,
        "fetched_at": fetched_at,
    }


def fetch_category(
    api_key: str,
    category: str,
    country: str = "us",
    attempts: int = 4,
    get: Callable = requests.get,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict]:
    params = {"category": category, "country": country, "pageSize": 100}
    headers = {"X-Api-Key": api_key}
    for attempt in range(1, attempts + 1):
        try:
            resp = get(API_URL, params=params, headers=headers, timeout=20)
            if resp.status_code in RETRYABLE:
                raise requests.HTTPError(f"HTTP {resp.status_code}")
            resp.raise_for_status()
            body = resp.json()
            if body.get("status") != "ok":
                raise RuntimeError(f"NewsAPI error: {body.get('message')}")
            return body.get("articles", [])
        except (requests.RequestException, ValueError) as e:
            if attempt == attempts:
                raise
            delay = 2 ** attempt
            log.warning("fetch %s failed (%s); retry in %ss", category, e, delay)
            sleep(delay)
    return []


def fetch_all(api_key: str, categories=CATEGORIES, **kw) -> list[dict]:
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    seen: dict[str, dict] = {}
    for cat in categories:
        for raw in fetch_category(api_key, cat, **kw):
            art = normalize(raw, cat, fetched_at)
            if art and art["id"] not in seen:  # same story in two categories: keep first
                seen[art["id"]] = art
        log.info("fetched %s", cat)
    return list(seen.values())
