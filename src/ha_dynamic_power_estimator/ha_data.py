"""Read hourly energy consumption from the Home Assistant long-term statistics.

Home Assistant keeps hourly long-term statistics indefinitely (raw states are
purged after a few days). For a ``total_increasing`` energy sensor each row in
``statistics`` carries the cumulative ``sum`` in kWh. Hourly consumption is the
difference of ``sum`` between consecutive hours; multiple entities are summed to
form the total household draw.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    # immutable=1 lets us read a live DB file safely without locking.
    uri = f"file:{db_path}?mode=ro&immutable=1"
    return sqlite3.connect(uri, uri=True)


def available_energy_statistics(db_path: str | Path) -> pd.DataFrame:
    """List kWh statistics with their coverage — handy for choosing entities."""
    con = _connect_readonly(Path(db_path))
    try:
        return pd.read_sql(
            """
            SELECT m.statistic_id,
                   datetime(MIN(s.start_ts), 'unixepoch') AS first_hour_utc,
                   datetime(MAX(s.start_ts), 'unixepoch') AS last_hour_utc,
                   COUNT(*)                                AS hours,
                   ROUND(MAX(s.sum) - MIN(s.sum), 1)       AS kwh_span
            FROM statistics s
            JOIN statistics_meta m ON m.id = s.metadata_id
            WHERE m.unit_of_measurement = 'kWh' AND m.has_sum = 1
            GROUP BY m.statistic_id
            ORDER BY kwh_span DESC
            """,
            con,
        )
    finally:
        con.close()


def read_hourly_consumption(
    db_path: str | Path,
    entities: list[str],
    tz: str = "Europe/Berlin",
) -> pd.DataFrame:
    """Return a DataFrame indexed by UTC hour with one column per entity (kWh
    consumed during that hour) plus a ``total`` column.

    Gaps are handled by reindexing each entity onto a continuous hourly grid and
    forward-filling the cumulative meter; meter resets (negative diffs) are
    clipped to zero.
    """
    db_path = Path(db_path)
    con = _connect_readonly(db_path)
    try:
        placeholders = ",".join("?" * len(entities))
        meta = pd.read_sql(
            f"SELECT id, statistic_id FROM statistics_meta "
            f"WHERE statistic_id IN ({placeholders})",
            con,
            params=entities,
        )
        missing = set(entities) - set(meta["statistic_id"])
        if missing:
            raise ValueError(f"entities not found in statistics_meta: {sorted(missing)}")

        id_to_name = dict(zip(meta["id"], meta["statistic_id"]))
        ids = ",".join("?" * len(id_to_name))
        raw = pd.read_sql(
            f"SELECT metadata_id, start_ts, sum FROM statistics "
            f"WHERE metadata_id IN ({ids}) AND sum IS NOT NULL "
            f"ORDER BY start_ts",
            con,
            params=list(id_to_name),
        )
    finally:
        con.close()

    raw["ts"] = pd.to_datetime(raw["start_ts"], unit="s", utc=True)

    columns: dict[str, pd.Series] = {}
    for meta_id, group in raw.groupby("metadata_id"):
        cumulative = group.set_index("ts")["sum"].sort_index()
        cumulative = cumulative[~cumulative.index.duplicated(keep="last")]
        grid = pd.date_range(
            cumulative.index.min(), cumulative.index.max(), freq="h", tz="UTC"
        )
        cumulative = cumulative.reindex(grid).ffill()
        # consumption during hour [H, H+1) = sum(H+1) - sum(H)
        consumption = (cumulative.shift(-1) - cumulative).clip(lower=0)
        columns[id_to_name[meta_id]] = consumption

    wide = pd.DataFrame(columns).sort_index()
    wide["total"] = wide.sum(axis=1, min_count=1)
    wide.index.name = "hour_utc"
    return wide
