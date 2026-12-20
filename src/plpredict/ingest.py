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
HTTP_TOO_MANY_REQUESTS = 429


def _http_status(error: requests.RequestException) -> int | None:
    """Status code of the server's answer, or None if there was no answer (timeout, no network)."""
    response = getattr(error, "response", None)
    return getattr(response, "status_code", None)


def _retrying_cannot_help(error: requests.RequestException) -> bool:
    """True for 4xx answers: our request is wrong, so asking again gets the same reply.

    429 (rate limited) is the exception: it usually clears up if we wait.
    """
    status = _http_status(error)
    if status is None:
        return False
    is_client_error = 400 <= status < 500
    is_rate_limited = status == HTTP_TOO_MANY_REQUESTS
    return is_client_error and not is_rate_limited


def fetch_bytes(url: str, retries: int = 3, backoff: float = 2.0, timeout: int = 30) -> bytes:
    """GET with exponential backoff. Raises after the final failed attempt."""
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
            response.raise_for_status()
            return response.content
        except requests.RequestException as error:
            last_error = error
            log.warning("fetch failed (%s/%s) %s: %s", attempt, retries, url, error)
            if _retrying_cannot_help(error):
                break
            is_last_attempt = attempt == retries
            if not is_last_attempt:
                time.sleep(backoff**attempt)
    raise RuntimeError(f"giving up on {url}") from last_error


def cached_download(url: str, dest: Path, refresh: bool = False) -> Path:
    """Download url to dest unless a cached copy exists and refresh is False."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    cached_copy_is_usable = dest.exists() and not refresh
    if cached_copy_is_usable:
        log.info("cache hit: %s", dest.name)
        return dest

    dest.write_bytes(fetch_bytes(url))
    log.info("downloaded %s (%d bytes)", dest.name, dest.stat().st_size)
    return dest


def load_footballdata_season(start_year: int, refresh: bool = False) -> pd.DataFrame:
    """Raw football-data.co.uk Premier League CSV for one season."""
    season_folder = config.season_code(start_year)
    csv_path = cached_download(
        config.FOOTBALL_DATA_URL.format(code=season_folder),
        config.RAW_DIR / f"footballdata_E0_{season_folder}.csv",
        refresh=refresh,
    )
    # Older files contain stray bytes; latin-1 never fails to decode.
    return pd.read_csv(io.StringIO(csv_path.read_bytes().decode("latin-1")))


def load_spi_archive(refresh: bool = False) -> pd.DataFrame:
    """Raw archived FiveThirtyEight SPI matches, trying each mirror in order."""
    spi_path = config.RAW_DIR / "spi_matches.csv"
    cached_copy_is_usable = spi_path.exists() and not refresh
    if cached_copy_is_usable:
        return pd.read_csv(spi_path)

    mirror_failures = []
    for mirror_url in config.SPI_ARCHIVE_URLS:
        try:
            cached_download(mirror_url, spi_path, refresh=True)
            return pd.read_csv(spi_path)
        except Exception as error:  # noqa: BLE001 - any failure just means: try the next mirror
            mirror_failures.append(f"{mirror_url}: {error}")
    raise RuntimeError("all SPI mirrors failed:\n" + "\n".join(mirror_failures))


def _load_cached_json(url: str, filename: str, refresh: bool):
    json_path = cached_download(url, config.RAW_DIR / filename, refresh=refresh)
    return json.loads(json_path.read_text(encoding="utf-8"))


def load_fpl_bootstrap(refresh: bool = False) -> dict:
    """Raw Fantasy Premier League bootstrap-static JSON (contains club IDs and names)."""
    return _load_cached_json(config.FPL_BOOTSTRAP_URL, "fpl_bootstrap.json", refresh)


def load_fpl_fixtures(refresh: bool = False) -> list[dict]:
    """Raw Fantasy Premier League fixtures JSON (contains kickoff times and gameweeks)."""
    return _load_cached_json(config.FPL_FIXTURES_URL, "fpl_fixtures.json", refresh)
