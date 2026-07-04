"""Join consumption with spot prices and compute the cost comparison."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .config import DynamicTariff, FixedTariff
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
