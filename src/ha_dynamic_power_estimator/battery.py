"""Simulate a battery used for price arbitrage: charge cheap, discharge expensive.

The battery is modelled per calendar day (in the local timezone), independent of
neighbouring days: charge into the cheapest hours first, then discharge into the
priciest hours first, each bounded by the configured power limits and remaining
state of charge. A daily reset (rather than a rolling/carry-over state) mirrors
how these tariffs actually behave — the cheap/expensive hours are a daily
pattern, and it keeps the simulation a simple greedy pass rather than a full
optimizer, which is precise enough for an estimate.

A "direct" device (plugged straight into the battery's own AC output, e.g. a
portable AC unit) is served from a separate, uncapped-by-grid-limit power
budget, since it never actually passes through the balcony-inverter feed limit.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .config import Battery, DynamicTariff, WholeHome
from .coverage import Coverage, synthetic_unmeasured_hourly
from .tariff import dynamic_gross_price_eur_kwh


@dataclass
class BatteryResult:
    hourly: pd.DataFrame  # per-hour price, demand, charge/discharge, state of charge
    days: float
    total_charge_kwh: float
    total_discharge_kwh: float
    cost_baseline: float  # cost of the same demand with no battery
    cost_with_battery: float
    savings: float
    annualized_savings: float
    payback_years: float | None


def _simulate_day(
    price: pd.Series,
    grid_kwh: pd.Series,
    direct_kwh: pd.Series,
    battery: Battery,
) -> pd.DataFrame:
    charge = pd.Series(0.0, index=price.index)
    discharge_grid = pd.Series(0.0, index=price.index)
    discharge_direct = pd.Series(0.0, index=price.index)

    capacity = battery.capacity_kwh
    max_charge = battery.max_charge_w / 1000.0
    max_discharge_grid = battery.max_discharge_to_grid_w / 1000.0
    max_discharge_direct = battery.max_discharge_direct_w / 1000.0
    eff = battery.round_trip_efficiency

    # Don't charge more than this day can plausibly discharge again: a real
    # owner (or a basic day-ahead scheduler) wouldn't fill the battery past
    # what today's known demand can use. Without this cap, a battery larger
    # than daily consumption gets topped up every day regardless, and the
    # unused remainder is simply discarded at the day boundary below — paid
    # for but never recovered.
    target_soc = min(capacity, float(grid_kwh.sum()) + float(direct_kwh.sum()))

    soc = 0.0
    for t in price.sort_values(ascending=True).index:
        headroom = target_soc - soc
        if headroom <= 1e-9:
            break
        grid_draw = min(max_charge, headroom / eff)
        if grid_draw <= 1e-9:
            continue
        charge[t] = grid_draw
        soc += grid_draw * eff

    charged_hours = set(charge[charge > 0].index)
    for t in price.sort_values(ascending=False).index:
        if soc <= 1e-9:
            break
        if t in charged_hours:
            continue
        d = min(max_discharge_direct, float(direct_kwh.get(t, 0.0)), soc)
        if d > 1e-9:
            discharge_direct[t] = d
            soc -= d
        if soc <= 1e-9:
            continue
        g = min(max_discharge_grid, float(grid_kwh.get(t, 0.0)), soc)
        if g > 1e-9:
            discharge_grid[t] = g
            soc -= g

    return pd.DataFrame(
        {
            "charge_kwh": charge,
            "discharge_grid_kwh": discharge_grid,
            "discharge_direct_kwh": discharge_direct,
        }
    )


def simulate_battery(
    price: pd.Series,
    total_kwh: pd.Series,
    direct_kwh: pd.Series | None,
    battery: Battery,
    tz: str,
) -> BatteryResult:
    """Run the daily greedy battery simulation over the full period.

    ``price`` is the gross dynamic EUR/kWh per hour, ``total_kwh`` the whole
    (measured) hourly demand, and ``direct_kwh`` (a subset of ``total_kwh``)
    the demand of the device plugged directly into the battery, if any.
    """
    df = pd.DataFrame({"price": price, "total_kwh": total_kwh}).dropna()
    df.index = df.index.tz_convert(tz)
    if direct_kwh is not None:
        df["direct_kwh"] = direct_kwh.reindex(df.index).fillna(0.0)
    else:
        df["direct_kwh"] = 0.0
    df["grid_kwh"] = (df["total_kwh"] - df["direct_kwh"]).clip(lower=0.0)

    parts = []
    for _, day_df in df.groupby(df.index.date):
        parts.append(
            _simulate_day(day_df["price"], day_df["grid_kwh"], day_df["direct_kwh"], battery)
        )
    flows = pd.concat(parts).sort_index()
    df = df.join(flows)

    # Uncovered direct-device demand is assumed to fall back to the wall socket
    # (same grid price) rather than going unpowered.
    df["net_grid_kwh"] = df["grid_kwh"] - df["discharge_grid_kwh"] + df["charge_kwh"]
    df["net_direct_kwh"] = df["direct_kwh"] - df["discharge_direct_kwh"]
    df["cost_baseline"] = df["price"] * df["total_kwh"]
    df["cost_with_battery"] = df["price"] * (df["net_grid_kwh"] + df["net_direct_kwh"])

    days = (df.index.max() - df.index.min()).total_seconds() / 86400.0 + 1.0 / 24.0
    cost_baseline = float(df["cost_baseline"].sum())
    cost_with_battery = float(df["cost_with_battery"].sum())
    savings = cost_baseline - cost_with_battery
    annualized_savings = savings / days * 365.25 if days > 0 else 0.0
    payback_years = (
        battery.purchase_cost_eur / annualized_savings
        if battery.purchase_cost_eur and annualized_savings > 0
        else None
    )

    return BatteryResult(
        hourly=df,
        days=days,
        total_charge_kwh=float(df["charge_kwh"].sum()),
        total_discharge_kwh=float(df["discharge_grid_kwh"].sum() + df["discharge_direct_kwh"].sum()),
        cost_baseline=cost_baseline,
        cost_with_battery=cost_with_battery,
        savings=savings,
        annualized_savings=annualized_savings,
        payback_years=payback_years,
    )


def simulate_battery_whole_home(
    spot: pd.Series,
    measured_kwh: pd.Series,
    direct_kwh: pd.Series | None,
    coverage: Coverage,
    dynamic: DynamicTariff,
    whole_home: WholeHome,
    battery: Battery,
    tz: str,
) -> dict[str, BatteryResult]:
    """Battery savings against measured + unmeasured load, bracketed like
    ``compare_whole_home``: the unmeasured remainder's total is known but its
    hourly timing isn't, so each scenario assumes a different timing profile
    for it (see ``synthetic_unmeasured_hourly``) before running the same
    day-ahead arbitrage simulation used for the measured-only estimate.
    """
    df = pd.DataFrame({"kwh": measured_kwh, "spot": spot}).dropna()
    df = df[(df.index >= coverage.start) & (df.index < coverage.end)]
    if df.empty:
        raise ValueError("no overlapping hours within the coverage span")

    price = dynamic_gross_price_eur_kwh(df["spot"], dynamic)
    measured = df["kwh"]

    profiles = {"best": "best", "average": whole_home.average_profile, "worst": "worst"}
    results = {}
    for scenario, profile in profiles.items():
        unmeasured = synthetic_unmeasured_hourly(
            price, measured, coverage.uncovered_kwh, profile, whole_home.price_quantile
        )
        combined = measured + unmeasured
        results[scenario] = simulate_battery(price, combined, direct_kwh, battery, tz)
    return results
