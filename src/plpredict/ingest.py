"""Ingestion: download raw files with retries and a local cache.

Raw files are kept untouched in data/raw/ (the 'bronze' layer) so every later
step can be re-run without hitting the network again.
"""

from __future__ import annotations

import io
import json
import logging
import time
from pathlib import Path

import pandas as pd
import requests

from . import config

log = logging.getLogger(__name__)

USER_AGENT = "plpredict/0.1 (portfolio project; contact via GitHub)"


def fetch_bytes(url: str, retries: int = 3, backoff: float = 2.0, timeout: int = 30) -> bytes:
    """GET with exponential backoff. Raises after the final failed attempt."""
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
            resp.raise_for_status()
            return resp.content
        except requests.RequestException as exc:
            last_exc = exc
            log.warning("fetch failed (%s/%s) %s: %s", attempt, retries, url, exc)
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status is not None and 400 <= status < 500 and status != 429:
                break  # client error: retrying will not help
            if attempt < retries:
                time.sleep(backoff**attempt)
    raise RuntimeError(f"giving up on {url}") from last_exc


def cached_download(url: str, dest: Path, refresh: bool = False) -> Path:
    """Download url to dest unless a cached copy exists and refresh is False."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and not refresh:
        log.info("cache hit: %s", dest.name)
        return dest
    dest.write_bytes(fetch_bytes(url))
    log.info("downloaded %s (%d bytes)", dest.name, dest.stat().st_size)
    return dest


def load_footballdata_season(start_year: int, refresh: bool = False) -> pd.DataFrame:
    """Raw football-data.co.uk Premier League CSV for one season."""
    code = config.season_code(start_year)
    path = cached_download(
        config.FOOTBALL_DATA_URL.format(code=code),
        config.RAW_DIR / f"footballdata_E0_{code}.csv",
        refresh=refresh,
    )
    # Older files contain stray bytes; latin-1 never fails to decode.
    return pd.read_csv(io.StringIO(path.read_bytes().decode("latin-1")))


def load_spi_archive(refresh: bool = False) -> pd.DataFrame:
    """Raw archived FiveThirtyEight SPI matches, trying each mirror in order."""
    dest = config.RAW_DIR / "spi_matches.csv"
    if dest.exists() and not refresh:
        return pd.read_csv(dest)
    errors = []
    for url in config.SPI_ARCHIVE_URLS:
        try:
            cached_download(url, dest, refresh=True)
            return pd.read_csv(dest)
        except Exception as exc:  # noqa: BLE001 - try the next mirror
            errors.append(f"{url}: {exc}")
    raise RuntimeError("all SPI mirrors failed:\n" + "\n".join(errors))


def load_fpl_bootstrap(refresh: bool = False) -> dict:
    """Raw Fantasy Premier League bootstrap-static JSON (contains club IDs and names)."""
    path = cached_download(
        config.FPL_BOOTSTRAP_URL,
        config.RAW_DIR / "fpl_bootstrap.json",
        refresh=refresh,
    )
    return json.loads(path.read_text(encoding="utf-8"))


def load_fpl_fixtures(refresh: bool = False) -> list[dict]:
    """Raw Fantasy Premier League fixtures JSON (contains kickoff times and gameweeks)."""
    path = cached_download(
        config.FPL_FIXTURES_URL,
        config.RAW_DIR / "fpl_fixtures.json",
        refresh=refresh,
    )
    return json.loads(path.read_text(encoding="utf-8"))
