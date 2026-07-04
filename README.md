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
4. **Compare** — totals, effective ct/kWh, monthly breakdown, and the
   **break-even markup** (the supplier fee at which dynamic stops paying off).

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
`hour_of_day.png`.

## Configuration

Everything lives in `config.yaml` (see `config.example.yaml`):

- `consumption.entities` — the statistic_ids to **sum**. Only combine
  non-overlapping meters or you will double-count. This project uses the
  individual smart-plug meters (whole-home grid meter had only monthly updates).
- `time_range` — `start`/`end` (dates, or `null` for full history) and timezone.
- `dynamic_tariff` — net ct/kWh components + VAT + monthly base fee.
- `fixed_tariff` — your current gross working price + base fee.

## Caveats

- Option B sums individual device plugs, so it captures **only those devices**,
  not whole-home consumption. The absolute € figures are for that subset; the
  dynamic-vs-fixed **ratio** is the meaningful signal.
- Base fees are per-household but here apply to partial consumption, so the
  effective ct/kWh is inflated equally for both tariffs.
- Spot prices are the raw EPEX day-ahead market price; adjust the fee/levy
  parameters to match a specific provider (Tibber, aWATTar, Ostrom, …).

## Tests

```bash
python -m pytest
```

[awattar]: https://www.awattar.de/
[uv]: https://docs.astral.sh/uv/
