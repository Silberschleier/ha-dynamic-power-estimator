"""Command-line entrypoint."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

from .compare import compare
from .config import Config
from .ha_data import available_energy_statistics, read_hourly_consumption
from .prices import get_spot_prices
from .report import monthly_table, summary_text, write_outputs


def _resolve_range(cfg: Config, cli_start: str | None, cli_end: str | None):
    tz = cfg.time_range.timezone
    start = cli_start or cfg.time_range.start
    end = cli_end or cfg.time_range.end
    start_ts = pd.Timestamp(start, tz=tz) if start else None
    # end is inclusive of the whole day when given as a date.
    end_ts = pd.Timestamp(end, tz=tz) + pd.Timedelta(days=1) if end else None
    return start_ts, end_ts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ha-power-estimate",
        description="Estimate electricity cost under a German dynamic (spot) tariff.",
    )
    parser.add_argument("-c", "--config", default="config.yaml", help="path to config YAML")
    parser.add_argument("--start", help="override start date (YYYY-MM-DD)")
    parser.add_argument("--end", help="override end date (YYYY-MM-DD, inclusive)")
    parser.add_argument("-o", "--output", default="output", help="output directory")
    parser.add_argument(
        "--list-entities",
        action="store_true",
        help="list available kWh statistics in the DB and exit",
    )
    parser.add_argument("--no-charts", action="store_true", help="skip CSV/chart output")
    args = parser.parse_args(argv)

    cfg = Config.load(args.config)

    if args.list_entities:
        print(available_energy_statistics(cfg.db_path).to_string(index=False))
        return 0

    consumption = read_hourly_consumption(
        cfg.db_path, cfg.entities, tz=cfg.time_range.timezone
    )["total"]

    start_ts, end_ts = _resolve_range(cfg, args.start, args.end)
    if start_ts is not None:
        consumption = consumption[consumption.index >= start_ts]
    if end_ts is not None:
        consumption = consumption[consumption.index < end_ts]
    consumption = consumption.dropna()

    if consumption.empty:
        print("No consumption data in the selected range.", file=sys.stderr)
        return 1

    spot = get_spot_prices(
        consumption.index.min(),
        consumption.index.max(),
        market=cfg.market,
        cache_path=cfg.cache_path,
    )

    result = compare(consumption, spot, cfg.dynamic, cfg.fixed)

    print(summary_text(result, cfg.dynamic, cfg.time_range.timezone))
    print("\nMonthly breakdown (incl. base fee):\n")
    print(monthly_table(result))

    if not args.no_charts:
        written = write_outputs(result, args.output, cfg.time_range.timezone)
        print("\nWrote:")
        for p in written:
            print(f"  {p}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
