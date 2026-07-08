"""Reconcile plug consumption against a whole-home meter.

The whole-home meter here is a *manual* cumulative reading: it is entered
occasionally, so it carries no hourly shape — only accurate totals between two
readings. We use it to estimate what fraction of consumption the plugs miss.

Two data-quality issues are handled:

* A **spurious leading reading** (a stale value before the meter "settled")
  produces an impossibly large first jump; we drop leading readings whose
  implied rate exceeds ``max_kwh_per_day``.
* Individual reading intervals are **noisy** (readings are entered on irregular
  dates), so the headline coverage is measured over the whole trustworthy span
  rather than per interval; per-interval figures are reported for transparency
  only.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

import pandas as pd


@dataclass
class Coverage:
    start: pd.Timestamp          # first trustworthy reading (UTC)
    end: pd.Timestamp            # last reading (UTC)
    whole_home_kwh: float        # true total over [start, end] from the meter
    measured_kwh: float          # plug sum over the same span
    uncovered_kwh: float
    ratio: float                 # measured / whole_home
    intervals: pd.DataFrame      # per-reading-interval breakdown (noisy)


def read_meter_readings(db_path: str | Path, entity: str) -> pd.Series:
    """Distinct cumulative readings indexed by the UTC hour they first appear."""
    uri = f"file:{Path(db_path)}?mode=ro&immutable=1"
    con = sqlite3.connect(uri, uri=True)
    try:
        df = pd.read_sql(
            """
            SELECT s.start_ts, s.state
            FROM statistics s JOIN statistics_meta m ON m.id = s.metadata_id
            WHERE m.statistic_id = ? AND s.state IS NOT NULL
            ORDER BY s.start_ts
            """,
            con,
            params=[entity],
        )
    finally:
        con.close()
    if df.empty:
        raise ValueError(f"no statistics for meter entity {entity!r}")

    df["ts"] = pd.to_datetime(df["start_ts"], unit="s", utc=True)
    changed = df["state"].ne(df["state"].shift())
    readings = df.loc[changed].set_index("ts")["state"]
    return readings


def _drop_spurious_leading(readings: pd.Series, max_kwh_per_day: float) -> pd.Series:
    """Drop leading readings whose jump to the next implies an impossible rate."""
    while len(readings) >= 2:
        delta = readings.iloc[1] - readings.iloc[0]
        days = (readings.index[1] - readings.index[0]).total_seconds() / 86400
        if days > 0 and delta / days > max_kwh_per_day:
            readings = readings.iloc[1:]
        else:
            break
    return readings


def compute_coverage(
    db_path: str | Path,
    meter_entity: str,
    measured_hourly: pd.Series,
    max_kwh_per_day: float = 50.0,
) -> Coverage:
    readings = read_meter_readings(db_path, meter_entity)
    readings = _drop_spurious_leading(readings, max_kwh_per_day)
    if len(readings) < 2:
        raise ValueError(
            "need at least two trustworthy meter readings to measure coverage"
        )

    start, end = readings.index[0], readings.index[-1]
    whole_home = float(readings.iloc[-1] - readings.iloc[0])
    span = measured_hourly[(measured_hourly.index >= start) & (measured_hourly.index < end)]
    measured = float(span.sum())

    rows = []
    for (t0, v0), (t1, v1) in zip(readings.items(), readings.iloc[1:].items()):
        days = (t1 - t0).total_seconds() / 86400
        meter_delta = float(v1 - v0)
        plug = float(measured_hourly[(measured_hourly.index >= t0) & (measured_hourly.index < t1)].sum())
        rows.append(
            {
                "from": t0,
                "to": t1,
                "days": round(days, 1),
                "whole_home_kwh": round(meter_delta, 1),
                "measured_kwh": round(plug, 1),
                "coverage_pct": round(plug / meter_delta * 100, 1) if meter_delta else float("nan"),
            }
        )

    return Coverage(
        start=start,
        end=end,
        whole_home_kwh=whole_home,
        measured_kwh=measured,
        uncovered_kwh=whole_home - measured,
        ratio=measured / whole_home if whole_home else float("nan"),
        intervals=pd.DataFrame(rows),
    )


def synthetic_unmeasured_hourly(
    price: pd.Series,
    measured: pd.Series,
    uncovered_kwh: float,
    profile: str,
    price_quantile: float = 0.25,
) -> pd.Series:
    """Plausible hourly kWh for the unmeasured remainder, over ``price``'s index.

    Only the total (``uncovered_kwh``) is known — the actual timing isn't — so
    this fills in an assumed shape, matching the bracketing already used for
    the whole-home cost estimate: ``flat`` spreads it evenly, ``measured``
    scales the plug load's own shape, and ``best``/``worst`` concentrate it
    into the cheapest/priciest ``price_quantile`` share of hours.
    """
    idx = price.index
    if len(idx) == 0 or uncovered_kwh <= 0:
        return pd.Series(0.0, index=idx)

    if profile == "measured":
        m = measured.reindex(idx).fillna(0.0)
        total = float(m.sum())
        if total <= 0:
            return pd.Series(uncovered_kwh / len(idx), index=idx)
        return m / total * uncovered_kwh

    if profile in ("best", "worst"):
        k = max(1, int(len(idx) * price_quantile))
        ordered = price.sort_values(ascending=(profile == "best"))
        chosen = ordered.iloc[:k].index
        s = pd.Series(0.0, index=idx)
        s.loc[chosen] = uncovered_kwh / k
        return s

    # flat
    return pd.Series(uncovered_kwh / len(idx), index=idx)
