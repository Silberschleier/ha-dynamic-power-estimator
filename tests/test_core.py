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


def _make_meter_db(path, entity, points):
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE statistics_meta (
            id INTEGER PRIMARY KEY, statistic_id TEXT, unit_of_measurement TEXT, has_sum INT
        );
        CREATE TABLE statistics (
            id INTEGER PRIMARY KEY, metadata_id INT, start_ts FLOAT, state FLOAT
        );
        """
    )
    con.execute("INSERT INTO statistics_meta VALUES (1,?,?,1)", (entity, "kWh"))
    for iso, state in points:
        ts = pd.Timestamp(iso, tz="UTC").timestamp()
        con.execute(
            "INSERT INTO statistics (metadata_id, start_ts, state) VALUES (1,?,?)",
            (ts, state),
        )
    con.commit()
    con.close()


def test_drop_spurious_leading_reading():
    from ha_dynamic_power_estimator.coverage import _drop_spurious_leading

    idx = pd.to_datetime(["2026-03-15", "2026-04-01", "2026-05-01"], utc=True)
    readings = pd.Series([45000.0, 47700.0, 47900.0], index=idx)  # 158 kWh/day jump
    cleaned = _drop_spurious_leading(readings, max_kwh_per_day=50)
    assert list(cleaned) == [47700.0, 47900.0]


def test_compute_coverage(tmp_path):
    from ha_dynamic_power_estimator.coverage import compute_coverage

    db = tmp_path / "m.db"
    _make_meter_db(
        db,
        "sensor.meter",
        [("2026-03-15", 45000.0), ("2026-04-01", 47700.0), ("2026-05-01", 47900.0)],
    )
    idx = pd.date_range("2026-04-01", "2026-05-01", freq="h", tz="UTC")
    measured = pd.Series(0.25, index=idx)  # 720 h in [start, end) -> 180 kWh
    cov = compute_coverage(db, "sensor.meter", measured, max_kwh_per_day=50)
    assert cov.start == pd.Timestamp("2026-04-01", tz="UTC")
    assert cov.whole_home_kwh == pytest.approx(200.0)  # spurious start dropped
    assert cov.measured_kwh == pytest.approx(180.0)
    assert cov.ratio == pytest.approx(0.90)
    assert cov.uncovered_kwh == pytest.approx(20.0)


def test_whole_home_scenarios_bracket():
    from ha_dynamic_power_estimator.compare import compare_whole_home
    from ha_dynamic_power_estimator.config import WholeHome
    from ha_dynamic_power_estimator.coverage import Coverage

    idx = pd.date_range("2026-04-01", periods=48, freq="h", tz="UTC")
    spot = pd.Series([0.05 + 0.10 * (h % 24) / 23 for h in range(48)], index=idx)
    measured = pd.Series(0.3, index=idx)
    cov = Coverage(
        start=idx[0],
        end=idx[-1] + pd.Timedelta(hours=1),
        whole_home_kwh=100.0,
        measured_kwh=float(measured.sum()),
        uncovered_kwh=100.0 - float(measured.sum()),
        ratio=float(measured.sum()) / 100.0,
        intervals=pd.DataFrame(),
    )
    dyn = DynamicTariff(monthly_base_fee_eur=10.0)
    fixed = FixedTariff(working_price_ct=35.0, monthly_base_fee_eur=10.0)
    r = compare_whole_home(measured, spot, cov, dyn, fixed, WholeHome(price_quantile=0.25))

    assert r.scenario_prices["best"] < r.scenario_prices["worst"]
    assert (
        r.dynamic_totals["best"]
        <= r.dynamic_totals["average"]
        <= r.dynamic_totals["worst"]
    )
    # fixed is flat: whole_home_kwh * price + duration-prorated base fee
    span_days = (cov.end - cov.start).total_seconds() / 86400
    expected_base = span_days / (365.25 / 12) * 10.0
    assert r.fixed_total == pytest.approx(100.0 * 0.35 + expected_base)


def test_battery_charges_cheap_discharges_expensive():
    from ha_dynamic_power_estimator.battery import simulate_battery
    from ha_dynamic_power_estimator.config import Battery

    idx = pd.date_range("2026-01-01", periods=24, freq="h", tz="UTC")
    # Cheap at night (hours 0-5), expensive in the evening (hours 18-20).
    price = pd.Series(0.30, index=idx)
    price.iloc[0:6] = 0.10
    price.iloc[18:21] = 0.50
    demand = pd.Series(0.5, index=idx)  # flat 0.5 kWh/hour demand

    battery = Battery(
        capacity_kwh=1.5,  # exactly matches the 3 expensive hours' demand (0.5 kWh each)
        round_trip_efficiency=1.0,
        max_charge_w=1000,
        max_discharge_to_grid_w=1000,
    )
    bat = simulate_battery(price, demand, None, battery, tz="UTC")

    # Charging only happened in cheap hours, discharging only in expensive ones.
    charged_hours = set(bat.hourly.index[bat.hourly["charge_kwh"] > 0].hour)
    discharged_hours = set(bat.hourly.index[bat.hourly["discharge_grid_kwh"] > 0].hour)
    assert charged_hours <= {0, 1, 2, 3, 4, 5}
    assert discharged_hours == {18, 19, 20}
    assert bat.total_charge_kwh == pytest.approx(1.5)
    assert bat.savings > 0


def test_battery_direct_device_bypasses_grid_limit():
    from ha_dynamic_power_estimator.battery import simulate_battery
    from ha_dynamic_power_estimator.config import Battery

    idx = pd.date_range("2026-01-01", periods=24, freq="h", tz="UTC")
    price = pd.Series(0.30, index=idx)
    price.iloc[0:6] = 0.10
    price.iloc[20] = 0.60
    demand = pd.Series(0.1, index=idx)
    direct = pd.Series(0.0, index=idx)
    direct.iloc[20] = 1.5  # a big load at the direct-plugged device, one expensive hour

    battery = Battery(
        capacity_kwh=2.0,
        round_trip_efficiency=1.0,
        max_charge_w=1000,
        max_discharge_to_grid_w=500,   # would not cover 1.5 kWh in one hour
        max_discharge_direct_w=2000,   # but the direct output can
    )
    bat = simulate_battery(price, demand + direct, direct, battery, tz="UTC")
    assert bat.hourly.loc[idx[20], "discharge_direct_kwh"] == pytest.approx(1.5)


def test_synthetic_unmeasured_hourly_profiles():
    from ha_dynamic_power_estimator.coverage import synthetic_unmeasured_hourly

    idx = pd.date_range("2026-01-01", periods=24, freq="h", tz="UTC")
    price = pd.Series(0.30, index=idx)
    price.iloc[0:6] = 0.10  # cheapest quarter
    price.iloc[18:24] = 0.50  # priciest quarter
    measured = pd.Series(1.0, index=idx)
    measured.iloc[12] = 5.0  # a distinct peak in the measured shape

    flat = synthetic_unmeasured_hourly(price, measured, 24.0, "flat")
    assert flat.sum() == pytest.approx(24.0)
    assert flat.nunique() == 1

    shaped = synthetic_unmeasured_hourly(price, measured, 24.0, "measured")
    assert shaped.sum() == pytest.approx(24.0)
    assert shaped.idxmax() == idx[12]  # follows the measured load's own peak

    best = synthetic_unmeasured_hourly(price, measured, 24.0, "best", price_quantile=0.25)
    assert best.sum() == pytest.approx(24.0)
    assert set(best[best > 0].index) == set(idx[0:6])  # only the cheapest hours

    worst = synthetic_unmeasured_hourly(price, measured, 24.0, "worst", price_quantile=0.25)
    assert set(worst[worst > 0].index) == set(idx[18:24])  # only the priciest hours


def test_simulate_battery_whole_home_brackets_savings():
    from ha_dynamic_power_estimator.battery import simulate_battery_whole_home
    from ha_dynamic_power_estimator.config import Battery, DynamicTariff, WholeHome
    from ha_dynamic_power_estimator.coverage import Coverage

    idx = pd.date_range("2026-01-01", periods=48, freq="h", tz="UTC")
    spot = pd.Series(0.10, index=idx)
    spot.iloc[[h for h in range(48) if h % 24 in range(18, 21)]] = 0.50  # evening peak
    measured = pd.Series(0.2, index=idx)  # small measured load, plenty of headroom

    coverage = Coverage(
        start=idx[0],
        end=idx[-1] + pd.Timedelta(hours=1),
        whole_home_kwh=100.0,
        measured_kwh=float(measured.sum()),
        uncovered_kwh=100.0 - float(measured.sum()),
        ratio=float(measured.sum()) / 100.0,
        intervals=pd.DataFrame(),
    )
    dynamic = DynamicTariff(monthly_base_fee_eur=0.0)
    whole_home = WholeHome(price_quantile=0.25, average_profile="flat")
    battery = Battery(
        capacity_kwh=5.0,
        round_trip_efficiency=1.0,
        max_charge_w=5000,
        max_discharge_to_grid_w=5000,
        purchase_cost_eur=100.0,
    )

    results = simulate_battery_whole_home(
        spot, measured, None, coverage, dynamic, whole_home, battery, tz="UTC"
    )
    assert set(results) == {"best", "average", "worst"}
    # Unmeasured load concentrated in already-cheap hours ("best") leaves less
    # room for arbitrage than concentrating it in the priciest ("worst") hours.
    assert results["best"].savings <= results["average"].savings <= results["worst"].savings
    for r in results.values():
        assert r.savings >= 0
