"""Join consumption with spot prices and compute the cost comparison."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .config import DynamicTariff, FixedTariff, WholeHome
from .coverage import Coverage
from .tariff import (
    dynamic_gross_price_eur_kwh,
    fixed_gross_price_eur_kwh,
    months_spanned,
)


@dataclass
class Result:
    hourly: pd.DataFrame          # per-hour kwh, spot, prices and costs
    monthly: pd.DataFrame         # per-month kwh and both cost models (incl. base fees)
    total_kwh: float
    dynamic_energy_cost: float    # variable part only (EUR)
    fixed_energy_cost: float
    dynamic_base_fees: float
    fixed_base_fees: float
    months: int
    break_even_markup_ct: float   # net supplier markup that equalises the totals

    @property
    def dynamic_total(self) -> float:
        return self.dynamic_energy_cost + self.dynamic_base_fees

    @property
    def fixed_total(self) -> float:
        return self.fixed_energy_cost + self.fixed_base_fees

    @property
    def savings(self) -> float:
        """Positive = dynamic is cheaper."""
        return self.fixed_total - self.dynamic_total


@dataclass
class WholeHomeResult:
    coverage: Coverage
    whole_home_kwh: float
    measured_dynamic_cost: float          # real cost of the measured (plug) load
    measured_fixed_cost: float
    dyn_base_fees: float
    fixed_base_fees: float
    months: int
    fixed_total: float                    # scenario-independent (flat price)
    # uncovered-energy pricing per scenario (gross EUR/kWh) and resulting totals
    scenario_prices: dict[str, float]
    dynamic_totals: dict[str, float]

    def savings(self, scenario: str) -> float:
        return self.fixed_total - self.dynamic_totals[scenario]


def compare_whole_home(
    measured: pd.Series,
    spot: pd.Series,
    coverage: Coverage,
    dynamic: DynamicTariff,
    fixed: FixedTariff,
    whole_home: WholeHome,
) -> WholeHomeResult:
    """Cost of the *whole home* under dynamic vs fixed, over the coverage span.

    The measured (plug) load is priced hour-by-hour at its real spot cost. The
    unmeasured remainder has a known volume but unknown timing, so its cost is
    bracketed: ``best`` prices it in the cheapest hours, ``worst`` in the most
    expensive, and ``average`` assumes a flat (or measured-shaped) profile.
    """
    df = pd.DataFrame({"kwh": measured, "spot_eur_kwh": spot}).dropna()
    df = df[(df.index >= coverage.start) & (df.index < coverage.end)]
    if df.empty:
        raise ValueError("no overlapping hours within the coverage span")

    dyn_price = dynamic_gross_price_eur_kwh(df["spot_eur_kwh"], dynamic)
    fixed_price = fixed_gross_price_eur_kwh(fixed)

    measured_dyn = float((df["kwh"] * dyn_price).sum())
    measured_fixed = float((df["kwh"] * fixed_price).sum())

    # Scenario prices (gross EUR/kWh) for the uncovered energy.
    ordered = dyn_price.sort_values()
    k = max(1, int(len(ordered) * whole_home.price_quantile))
    measured_weight = df["kwh"].sum()
    avg_measured = (
        float((df["kwh"] * dyn_price).sum() / measured_weight)
        if measured_weight
        else float(dyn_price.mean())
    )
    scenario_prices = {
        "best": float(ordered.iloc[:k].mean()),
        "average": avg_measured
        if whole_home.average_profile == "measured"
        else float(dyn_price.mean()),
        "worst": float(ordered.iloc[-k:].mean()),
    }

    # Prorate the monthly base fee by the span's actual duration (the coverage
    # window rarely lines up with calendar months).
    span_days = (coverage.end - coverage.start).total_seconds() / 86400
    months = span_days / (365.25 / 12)
    dyn_base = months * dynamic.monthly_base_fee_eur
    fixed_base = months * fixed.monthly_base_fee_eur
    uncovered = coverage.uncovered_kwh

    dynamic_totals = {
        name: measured_dyn + uncovered * price + dyn_base
        for name, price in scenario_prices.items()
    }
    fixed_total = coverage.whole_home_kwh * fixed_price + fixed_base

    return WholeHomeResult(
        coverage=coverage,
        whole_home_kwh=coverage.whole_home_kwh,
        measured_dynamic_cost=measured_dyn,
        measured_fixed_cost=measured_fixed,
        dyn_base_fees=dyn_base,
        fixed_base_fees=fixed_base,
        months=months,
        fixed_total=fixed_total,
        scenario_prices=scenario_prices,
        dynamic_totals=dynamic_totals,
    )


def compare(
    consumption: pd.Series,
    spot: pd.Series,
    dynamic: DynamicTariff,
    fixed: FixedTariff,
) -> Result:
    df = pd.DataFrame({"kwh": consumption, "spot_eur_kwh": spot}).dropna()
    if df.empty:
        raise ValueError("no overlapping hours between consumption and price data")

    df["dyn_price"] = dynamic_gross_price_eur_kwh(df["spot_eur_kwh"], dynamic)
    df["fixed_price"] = fixed_gross_price_eur_kwh(fixed)
    df["dyn_cost"] = df["kwh"] * df["dyn_price"]
    df["fixed_cost"] = df["kwh"] * df["fixed_price"]

    months = months_spanned(df.index)
    dyn_base = months * dynamic.monthly_base_fee_eur
    fixed_base = months * fixed.monthly_base_fee_eur

    monthly = df.resample("MS").agg(
        kwh=("kwh", "sum"),
        dyn_cost=("dyn_cost", "sum"),
        fixed_cost=("fixed_cost", "sum"),
    )
    monthly["dyn_cost"] += dynamic.monthly_base_fee_eur
    monthly["fixed_cost"] += fixed.monthly_base_fee_eur

    total_kwh = float(df["kwh"].sum())
    # break-even net markup: value of supplier_markup_ct that makes totals equal.
    # dyn_total(m) = (1+vat)/100 * [C + m*K] + dyn_base, with C excluding markup.
    vat = dynamic.vat_rate
    without_markup = DynamicTariff(
        supplier_markup_ct=0.0,
        grid_fees_ct=dynamic.grid_fees_ct,
        electricity_tax_ct=dynamic.electricity_tax_ct,
        levies_ct=dynamic.levies_ct,
        vat_rate=vat,
    )
    c_component = float(
        (df["kwh"] * dynamic_gross_price_eur_kwh(df["spot_eur_kwh"], without_markup)).sum()
    ) * 100.0 / (1.0 + vat)  # back to net ct * kWh basis
    fixed_total = float(df["fixed_cost"].sum()) + fixed_base
    if total_kwh > 0:
        break_even = ((fixed_total - dyn_base) * 100.0 / (1.0 + vat) - c_component) / total_kwh
    else:
        break_even = float("nan")

    return Result(
        hourly=df,
        monthly=monthly,
        total_kwh=total_kwh,
        dynamic_energy_cost=float(df["dyn_cost"].sum()),
        fixed_energy_cost=float(df["fixed_cost"].sum()),
        dynamic_base_fees=dyn_base,
        fixed_base_fees=fixed_base,
        months=months,
        break_even_markup_ct=break_even,
    )
