import sqlite3

import pandas as pd
import pytest

from ha_dynamic_power_estimator.compare import compare
from ha_dynamic_power_estimator.config import DynamicTariff, FixedTariff
from ha_dynamic_power_estimator.ha_data import read_hourly_consumption
from ha_dynamic_power_estimator.tariff import dynamic_gross_price_eur_kwh


def test_dynamic_gross_price_stacks_components_then_vat():
    tariff = DynamicTariff(
        supplier_markup_ct=1.0,
        grid_fees_ct=8.0,
        electricity_tax_ct=2.0,
        levies_ct=1.0,
        vat_rate=0.19,
    )
    spot = pd.Series([0.10])  # 10 ct/kWh net
    # (10 + 1 + 8 + 2 + 1) * 1.19 = 26.18 ct -> 0.2618 EUR
    price = dynamic_gross_price_eur_kwh(spot, tariff)
    assert price.iloc[0] == pytest.approx(0.2618, abs=1e-9)


def test_compare_totals_and_break_even():
    idx = pd.date_range("2026-01-01", periods=48, freq="h", tz="UTC")
    consumption = pd.Series(1.0, index=idx)  # 1 kWh/hour -> 48 kWh
    spot = pd.Series(0.10, index=idx)  # constant 10 ct/kWh net
    dynamic = DynamicTariff(
        supplier_markup_ct=1.0,
        grid_fees_ct=8.0,
        electricity_tax_ct=2.0,
        levies_ct=1.0,
        vat_rate=0.19,
        monthly_base_fee_eur=10.0,
    )
    fixed = FixedTariff(working_price_ct=30.0, monthly_base_fee_eur=10.0)

    r = compare(consumption, spot, dynamic, fixed)
    assert r.total_kwh == pytest.approx(48.0)
    # dynamic energy: 48 kWh * 0.2618 = 12.5664
    assert r.dynamic_energy_cost == pytest.approx(12.5664, abs=1e-4)
    # fixed energy: 48 * 0.30 = 14.40
    assert r.fixed_energy_cost == pytest.approx(14.40, abs=1e-9)
    assert r.savings == pytest.approx(r.fixed_total - r.dynamic_total)

    # At the break-even markup, dynamic total must equal fixed total.
    tuned = DynamicTariff(
        supplier_markup_ct=r.break_even_markup_ct,
        grid_fees_ct=8.0,
        electricity_tax_ct=2.0,
        levies_ct=1.0,
        vat_rate=0.19,
        monthly_base_fee_eur=10.0,
    )
    r2 = compare(consumption, spot, tuned, fixed)
    assert r2.dynamic_total == pytest.approx(r2.fixed_total, abs=1e-6)


def _make_stats_db(path, rows_by_entity):
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE statistics_meta (
            id INTEGER PRIMARY KEY, statistic_id TEXT, unit_of_measurement TEXT, has_sum INT
        );
        CREATE TABLE statistics (
            id INTEGER PRIMARY KEY, metadata_id INT, start_ts FLOAT, sum FLOAT
        );
        """
    )
    for meta_id, (sid, points) in enumerate(rows_by_entity.items(), start=1):
        con.execute(
            "INSERT INTO statistics_meta VALUES (?,?,?,?)", (meta_id, sid, "kWh", 1)
        )
        for ts, cumulative in points:
            con.execute(
                "INSERT INTO statistics (metadata_id, start_ts, sum) VALUES (?,?,?)",
                (meta_id, ts, cumulative),
            )
    con.commit()
    con.close()


def test_read_hourly_consumption_diffs_and_sums(tmp_path):
    db = tmp_path / "stats.db"
    base = int(pd.Timestamp("2026-01-01 00:00", tz="UTC").timestamp())
    hour = 3600
    # entity A: cumulative 0,1,3,6  -> hourly 1,2,3 (last hour NaN)
    # entity B: cumulative 10,10,12,12 -> hourly 0,2,0
    _make_stats_db(
        db,
        {
            "sensor.a": [(base + i * hour, v) for i, v in enumerate([0, 1, 3, 6])],
            "sensor.b": [(base + i * hour, v) for i, v in enumerate([10, 10, 12, 12])],
        },
    )
    wide = read_hourly_consumption(db, ["sensor.a", "sensor.b"])
    totals = wide["total"].dropna()
    assert list(totals.round(6)) == [1.0, 4.0, 3.0]


def test_missing_entity_raises(tmp_path):
    db = tmp_path / "stats.db"
    _make_stats_db(db, {"sensor.a": [(0, 0.0), (3600, 1.0)]})
    with pytest.raises(ValueError, match="not found"):
        read_hourly_consumption(db, ["sensor.a", "sensor.missing"])
