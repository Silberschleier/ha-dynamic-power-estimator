"""Turn an hourly spot price into a gross consumer price under each tariff."""

from __future__ import annotations

import pandas as pd

from .config import DynamicTariff, FixedTariff


def dynamic_gross_price_eur_kwh(
    spot_eur_kwh: pd.Series, tariff: DynamicTariff
) -> pd.Series:
    """Gross (VAT-incl.) EUR/kWh for each hour under the dynamic tariff.

    Net components (supplier margin, grid fees, electricity tax, levies) are
    added to the spot price, then VAT is applied — mirroring how a German
    dynamic supplier bills the working price.
    """
    net_ct = spot_eur_kwh * 100.0 + tariff.fixed_components_ct
    gross_ct = net_ct * (1.0 + tariff.vat_rate)
    return gross_ct / 100.0


def fixed_gross_price_eur_kwh(tariff: FixedTariff) -> float:
    """Gross EUR/kWh under the current fixed tariff (already all-in)."""
    return tariff.working_price_ct / 100.0


def months_spanned(index: pd.DatetimeIndex) -> int:
    """Distinct calendar months present — used to prorate the monthly base fee."""
    # drop tz (index is UTC) to avoid a period-conversion warning; month count is
    # unaffected at this granularity.
    periods = index.tz_localize(None).to_period("M")
    return int(periods.nunique())
