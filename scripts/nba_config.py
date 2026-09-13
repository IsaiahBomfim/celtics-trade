"""
nba_config.py — shared configuration and the hardened request layer.

Everything that talks to stats.nba.com goes through fetch() in this module so
that throttling, retries, and on-disk caching are applied uniformly.

Verified against nba_api 1.11.4 (released 2026-02-20).
"""

from __future__ import annotations

import json
import logging
import random
import sys
import time
from pathlib import Path
from typing import Any

import pandas as pd

try:
    from nba_api.stats.endpoints._base import Endpoint
except ImportError:  # pragma: no cover
    sys.exit(
        "nba_api is not installed. Run:  pip install 'nba_api>=1.11.4' pandas\n"
        "(Python 3.10+ required.)"
    )

# --------------------------------------------------------------------------
# Project layout
# --------------------------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
CACHE_DIR = DATA_DIR / "raw_cache"
CSV_DIR = DATA_DIR / "csv"

for _d in (CACHE_DIR, CSV_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# --------------------------------------------------------------------------
# Analysis window
# --------------------------------------------------------------------------
SEASONS: list[str] = ["2022-23", "2023-24", "2024-25", "2025-26"]

# Resolved at runtime from nba_api.stats.static.players; these are the values
# that lookup returned on 2026-09-11 and are asserted against as a tripwire in
# case the static index ever shifts.
EXPECTED_PLAYER_IDS = {"Jaylen Brown": 1627759, "Paul George": 202331}
EXPECTED_TEAM_IDS = {"Boston Celtics": 1610612738, "Philadelphia 76ers": 1610612755}

# --------------------------------------------------------------------------
# Request pacing
#
# stats.nba.com has no published rate limit and no documented 429. What it does
# instead is silently hang the connection once you push too hard, which surfaces
# as a read timeout rather than an HTTP error. Roughly 1 request/second is the
# community-accepted safe ceiling. TIMEOUT is deliberately well above the
# nba_api default of 30s because slow-but-successful responses are common.
# --------------------------------------------------------------------------
MIN_INTERVAL = 1.1      # seconds between requests (floor)
JITTER = 0.5            # random extra delay, 0..JITTER, to avoid a fixed cadence
TIMEOUT = 75            # per-request read timeout in seconds
MAX_RETRIES = 4
BACKOFF_BASE = 3.0      # seconds; doubles each retry

LOG_FORMAT = "%(asctime)s  %(levelname)-7s %(message)s"
logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, datefmt="%H:%M:%S")
log = logging.getLogger("nba_pull")

# Collected non-fatal problems, written into the run manifest.
WARNINGS: list[str] = []


def warn(msg: str) -> None:
    """Record a non-fatal data problem without stopping the pull."""
    log.warning(msg)
    WARNINGS.append(msg)


class _Throttle:
    """Enforce a minimum wall-clock gap between successive API requests."""

    def __init__(self, min_interval: float, jitter: float) -> None:
        self.min_interval = min_interval
        self.jitter = jitter
        self._last = 0.0
        self.calls = 0

    def wait(self) -> None:
        target = self.min_interval + random.uniform(0, self.jitter)
        elapsed = time.monotonic() - self._last
        if elapsed < target:
            time.sleep(target - elapsed)
        self._last = time.monotonic()
        self.calls += 1


THROTTLE = _Throttle(MIN_INTERVAL, JITTER)


def flatten_columns(df: pd.DataFrame) -> pd.DataFrame:
    """
    Collapse a MultiIndex column header into flat UPPER_SNAKE_CASE names.

    LeagueDashTeamShotLocations and LeagueDashPlayerShotLocations return a
    two-tier header: a SHOT_CATEGORY row where each zone name spans three
    columns, sitting above a row of FGM/FGA/FG_PCT. nba_api faithfully turns
    that into a pandas MultiIndex, which means a naive df["FGA"] raises or —
    worse — silently grabs the wrong zone. Flattening first makes every column
    unambiguous:  ("Restricted Area", "FGA") -> "RESTRICTED_AREA_FGA".

    Columns the first tier skips (TEAM_ID, TEAM_NAME) have an empty string at
    that level and keep their bare name.
    """
    if not isinstance(df.columns, pd.MultiIndex):
        return df

    flat: list[str] = []
    for tup in df.columns:
        parts = [str(p).strip() for p in tup if str(p).strip()]
        name = "_".join(parts)
        for ch in (" ", "-", "."):
            name = name.replace(ch, "_")
        for ch in ("(", ")", "'"):
            name = name.replace(ch, "")
        while "__" in name:
            name = name.replace("__", "_")
        flat.append(name.upper())

    out = df.copy()
    out.columns = flat
    return out


def fetch(
    endpoint_cls: Any,
    cache_key: str,
    *,
    refresh: bool = False,
    **kwargs: Any,
) -> dict[str, pd.DataFrame]:
    """
    Call an nba_api endpoint and return {result_set_name: DataFrame}.

    Results are keyed by result-set NAME rather than by the positional order of
    get_data_frames(), because that order follows the order stats.nba.com
    happens to emit the sets in, not the alphabetical order of expected_data.

    The raw payload is cached to data/raw_cache/<cache_key>.json. Re-running the
    pull is then free and offline, which matters a lot while you are iterating
    on the transform logic — every re-run otherwise costs you another few
    minutes of throttled requests and another chance to get soft-banned.
    """
    cache_file = CACHE_DIR / f"{cache_key}.json"

    if cache_file.exists() and not refresh:
        log.info("cache hit   %s", cache_key)
        raw = json.loads(cache_file.read_text())
        return {
            name: flatten_columns(Endpoint.DataSet(data=payload).get_data_frame())
            for name, payload in raw.items()
        }

    last_err: Exception | None = None
    for attempt in range(1, MAX_RETRIES + 1):
        THROTTLE.wait()
        try:
            log.info("fetching    %s  (attempt %d/%d)", cache_key, attempt, MAX_RETRIES)
            endpoint = endpoint_cls(timeout=TIMEOUT, **kwargs)
            raw = endpoint.nba_response.get_data_sets()

            if not raw:
                raise RuntimeError("response contained no result sets")

            cache_file.write_text(json.dumps(raw))
            return {
                name: flatten_columns(Endpoint.DataSet(data=payload).get_data_frame())
                for name, payload in raw.items()
            }

        except Exception as exc:  # noqa: BLE001 - we retry on anything transient
            last_err = exc
            if attempt == MAX_RETRIES:
                break
            backoff = BACKOFF_BASE * (2 ** (attempt - 1)) + random.uniform(0, 1.5)
            log.warning(
                "  %s failed (%s: %s) - backing off %.1fs",
                cache_key,
                type(exc).__name__,
                exc,
                backoff,
            )
            time.sleep(backoff)

    raise RuntimeError(
        f"{cache_key}: giving up after {MAX_RETRIES} attempts. Last error: "
        f"{type(last_err).__name__}: {last_err}"
    )


def require_columns(
    df: pd.DataFrame, wanted: list[str], context: str
) -> list[str]:
    """
    Return the subset of `wanted` actually present, warning about the rest.

    stats.nba.com changes the column set it returns depending on MeasureType,
    and occasionally adds or renames fields between seasons. Failing loudly on
    a missing column would abort a 40-call pull over one cosmetic change, so we
    degrade instead and surface it in the manifest.
    """
    present = [c for c in wanted if c in df.columns]
    missing = [c for c in wanted if c not in df.columns]
    if missing:
        warn(f"{context}: missing expected columns {missing}")
    return present


def write_csv(df: pd.DataFrame, name: str) -> Path:
    """Write a DataFrame to data/csv/<name>.csv and log the shape."""
    path = CSV_DIR / f"{name}.csv"
    df.to_csv(path, index=False)
    log.info("wrote       %-28s %5d rows x %3d cols", path.name, len(df), df.shape[1])
    return path
