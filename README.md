# ha-dynamic-power-estimator

Estimate what your electricity would have cost under a German **dynamic
(spot-priced) tariff** versus your current fixed tariff, using your own
Home Assistant history.

It reads hourly consumption from HA's long-term statistics, joins it with
historical EPEX day-ahead spot prices (via the free [awattar] API), layers the
German price stack (grid fees, electricity tax, levies, VAT) on top, and reports
the difference.

## How it works

1. **Consumption** — hourly kWh per configured energy sensor from the
   `statistics` table (diff of the cumulative `sum`), summed across sensors.
   Long-term statistics are kept indefinitely at hourly resolution, which is
   exactly what day-ahead pricing needs.
2. **Prices** — hourly EPEX DE-LU spot price (EUR/kWh), cached to Parquet and
   fetched incrementally.
3. **Price model** — dynamic gross €/kWh =
   `(spot + supplier_markup + grid_fees + electricity_tax + levies) × (1 + VAT)`,
   plus a monthly base fee. The fixed tariff is your all-in gross working price
   plus its base fee.
4. **Whole-home reconciliation** — the plug meters only capture part of the
   house. An optional whole-home meter (here a **manual** cumulative reading)
   gives the true total between readings. The tool measures the *coverage*
   (~53% in this setup), then brackets the cost of the unmeasured remainder,
   whose hourly timing is unknown:
   - **best** — priced in the cheapest hours (flexible/night load),
   - **average** — a flat (or measured-shaped) profile,
   - **worst** — priced in the peak hours.
5. **Compare** — whole-home cost band (dynamic best/avg/worst vs fixed), plus a
   measured-load detail view with monthly breakdown and the **break-even markup**
   (the supplier fee at which dynamic stops paying off).
6. **Battery (optional)** — simulates charging a battery (e.g. an Anker Solix
   balcony-storage system) in the cheapest hours of each day and discharging it
   in the priciest hours, bounded by its capacity and power limits, and reports
   the resulting savings, annualized savings, and payback period. A device
   plugged directly into the battery's own AC output (bypassing its grid-feed
   power limit) can be modelled separately via `battery.direct_device_entity`.
   When a whole-home meter is also configured, a second estimate runs the same
   simulation against measured + unmeasured load: since the unmeasured
   remainder's hourly timing is unknown, it's bracketed the same way as the
   whole-home cost estimate (best/average/worst), giving a battery savings
   range rather than a single number that ignores half the house.

## Setup

Requires Python ≥ 3.11 and [uv] (or plain pip).

```bash
uv venv --python 3.12
uv pip install -e ".[dev]"
```

Put a copy of your HA recorder DB at `data/home-assistant_v2.db` (gitignored),
then create your config:

```bash
cp config.example.yaml config.yaml   # then edit tariff numbers + entities
```

## Usage

```bash
# See which kWh statistics exist and their date coverage
python -m ha_dynamic_power_estimator.cli --list-entities

# Run the full comparison (uses config.yaml)
python -m ha_dynamic_power_estimator.cli

# Restrict the window; skip file output
python -m ha_dynamic_power_estimator.cli --start 2025-06-01 --end 2025-08-31 --no-charts
```

Outputs to `output/`: `hourly.csv`, `monthly.csv`, `cumulative_cost.png`,
`cumulative_cost_total.png`, `hour_of_day.png`, and — if `battery.enabled` —
`battery_hourly.csv` and `battery.png`.

## Configuration

Everything lives in `config.yaml` (see `config.example.yaml`):

- `consumption.entities` — the statistic_ids to **sum**. Only combine
  non-overlapping meters or you will double-count. This project uses the
  individual smart-plug meters (whole-home grid meter had only monthly updates).
- `time_range` — `start`/`end` (dates, or `null` for full history) and timezone.
- `dynamic_tariff` — net ct/kWh components + VAT + monthly base fee.
- `fixed_tariff` — your current gross working price + base fee.
- `whole_home` — optional cumulative meter covering all consumption
  (`meter_entity: null` skips it). `max_plausible_kwh_per_day` filters a
  spurious initial-sync reading; `price_quantile` sets how many hours count as
  cheap/expensive for the best/worst bounds; `average_profile` is `flat` or
  `measured`.
- `battery` — optional battery arbitrage estimate (`enabled: false` skips it).
  `capacity_kwh`, `max_charge_w` and `max_discharge_to_grid_w` describe the
  battery and its balcony-inverter feed-in limit; `direct_device_entity` names
  one of `consumption.entities` that's plugged straight into the battery's own
  AC output (`max_discharge_direct_w`), bypassing that feed-in limit;
  `purchase_cost_eur` turns on a payback-period estimate.

## Caveats

- The plug meters cover only ~half of the house; the whole-home block estimates
  the rest via the meter and a best/avg/worst band. Because the unmeasured
  timing is unknown, that band is the honest uncertainty — narrow it only with
  higher-resolution whole-home data.
- The whole-home meter here is a **manual** reading: individual reading
  intervals are noisy (a `>100%` coverage row flags a misread), so coverage is
  measured over the whole trustworthy span, not per interval.
- Spot prices are the raw EPEX day-ahead market price; adjust the fee/levy
  parameters to match a specific provider (Tibber, aWATTar, Ostrom, …).

## Tests

```bash
python -m pytest
```

[awattar]: https://www.awattar.de/
[uv]: https://docs.astral.sh/uv/
