"""Command-line entrypoint."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

from .battery import simulate_battery, simulate_battery_whole_home
from .compare import compare, compare_whole_home
from .config import Config
from .coverage import compute_coverage
from .ha_data import available_energy_statistics, read_hourly_consumption
from .prices import get_spot_prices
from .report import (
    battery_summary,
    battery_whole_home_summary,
    monthly_table,
    summary_text,
    whole_home_summary,
    write_outputs,
)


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

    wide = read_hourly_consumption(cfg.db_path, cfg.entities, tz=cfg.time_range.timezone)
    full = wide["total"].dropna()

    if full.empty:
        print("No consumption data found for the configured entities.", file=sys.stderr)
        return 1

    spot = get_spot_prices(
        full.index.min(), full.index.max(), market=cfg.market, cache_path=cfg.cache_path
    )
    tz = cfg.time_range.timezone

    direct_kwh_full = None
    if cfg.battery.enabled and cfg.battery.direct_device_entity:
        direct_entity = cfg.battery.direct_device_entity
        if direct_entity not in wide.columns:
            print(
                f"\nWarning: battery.direct_device_entity {direct_entity!r} not in "
                "consumption.entities; ignoring direct-plug modelling.",
                file=sys.stderr,
            )
        else:
            direct_kwh_full = wide[direct_entity]

    # --- Whole-home estimate (headline, when a meter is configured) ---------
    if cfg.whole_home.meter_entity:
        cov = compute_coverage(
            cfg.db_path,
            cfg.whole_home.meter_entity,
            full,
            max_kwh_per_day=cfg.whole_home.max_plausible_kwh_per_day,
        )
        wh = compare_whole_home(full, spot, cov, cfg.dynamic, cfg.fixed, cfg.whole_home)
        print(whole_home_summary(wh, tz))
        print("\nMeter reading intervals (manual readings are noisy — >100% or")
        print("very low coverage flags an unreliable reading):\n")
        print(cov.intervals.to_string(index=False))
        print()

        if cfg.battery.enabled:
            wh_bat = simulate_battery_whole_home(
                spot, full, direct_kwh_full, cov, cfg.dynamic, cfg.whole_home, cfg.battery, tz
            )
            print(battery_whole_home_summary(wh_bat, cfg.battery, cov, tz))
            print()

    # --- Measured-load detail (respects the configured time range) ----------
    start_ts, end_ts = _resolve_range(cfg, args.start, args.end)
    consumption = full
    if start_ts is not None:
        consumption = consumption[consumption.index >= start_ts]
    if end_ts is not None:
        consumption = consumption[consumption.index < end_ts]
    if consumption.empty:
        print("No consumption data in the selected range.", file=sys.stderr)
        return 1

    result = compare(consumption, spot, cfg.dynamic, cfg.fixed)

    print("Measured-load detail (plugs only, not whole-home):")
    print(summary_text(result, cfg.dynamic, tz))
    print("\nMonthly breakdown (incl. base fee):\n")
    print(monthly_table(result))

    bat = None
    if cfg.battery.enabled:
        bat = simulate_battery(
            result.hourly["dyn_price"], result.hourly["kwh"], direct_kwh_full, cfg.battery, tz
        )
        print()
        print(battery_summary(bat, cfg.battery))

    if not args.no_charts:
        written = write_outputs(result, args.output, cfg.time_range.timezone, battery=bat)
        print("\nWrote:")
        for p in written:
            print(f"  {p}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
