"""Fetch and cache historical EPEX day-ahead spot prices via the awattar API.

awattar's ``marketdata`` endpoint returns the hourly EPEX day-ahead market price
(EUR/MWh) for the DE-LU (or AT) bidding zone, going back years and free to use.
Results are cached to Parquet and fetched incrementally.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import requests

ENDPOINTS = {
    "DE": "https://api.awattar.de/v1/marketdata",
    "AT": "https://api.awattar.at/v1/marketdata",
}

_CHUNK = pd.Timedelta(days=30)


def _fetch_window(url: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.Series:
    frames = []
    cursor = start
    while cursor < end:
        stop = min(cursor + _CHUNK, end)
        resp = requests.get(
            url,
            params={
                "start": int(cursor.timestamp() * 1000),
                "end": int(stop.timestamp() * 1000),
            },
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json().get("data", [])
        if data:
            df = pd.DataFrame(data)
            ts = pd.to_datetime(df["start_timestamp"], unit="ms", utc=True)
            # EUR/MWh -> EUR/kWh
            frames.append(pd.Series((df["marketprice"] / 1000.0).values, index=ts))
        cursor = stop
    if not frames:
        return pd.Series(dtype="float64")
    series = pd.concat(frames)
    return series[~series.index.duplicated(keep="last")].sort_index()


def get_spot_prices(
    start: pd.Timestamp,
    end: pd.Timestamp,
    market: str = "DE",
    cache_path: str | Path | None = None,
) -> pd.Series:
    """Hourly spot price (EUR/kWh) indexed by UTC hour for [start, end].

    Serves cached hours from disk and fetches only the missing head/tail ranges.
    """
    url = ENDPOINTS[market.upper()]
    start = start.tz_convert("UTC").floor("h")
    end = end.tz_convert("UTC").ceil("h")

    cache_path = Path(cache_path) if cache_path else None
    cached = pd.Series(dtype="float64", index=pd.DatetimeIndex([], tz="UTC"))
    if cache_path and cache_path.exists():
        stored = pd.read_parquet(cache_path)
        cached = stored["price_eur_kwh"]
        cached.index = pd.to_datetime(cached.index, utc=True)

    have = cached.loc[(cached.index >= start) & (cached.index <= end)]
    expected = pd.date_range(start, end, freq="h", tz="UTC")
    missing = expected.difference(have.index)

    if len(missing):
        fetch_start, fetch_end = missing.min(), missing.max() + pd.Timedelta(hours=1)
        fetched = _fetch_window(url, fetch_start, fetch_end)
        cached = pd.concat([cached, fetched])
        cached = cached[~cached.index.duplicated(keep="last")].sort_index()
        if cache_path:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cached.rename("price_eur_kwh").to_frame().to_parquet(cache_path)

    result = cached.loc[(cached.index >= start) & (cached.index <= end)]
    result.name = "spot_eur_kwh"
    return result
