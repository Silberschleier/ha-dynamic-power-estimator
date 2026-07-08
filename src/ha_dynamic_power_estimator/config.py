"""Load and validate the YAML configuration."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class TimeRange:
    start: str | None = None
    end: str | None = None
    timezone: str = "Europe/Berlin"


@dataclass
class DynamicTariff:
    supplier_markup_ct: float = 1.5
    grid_fees_ct: float = 8.0
    electricity_tax_ct: float = 2.05
    levies_ct: float = 1.5
    vat_rate: float = 0.19
    monthly_base_fee_eur: float = 12.0

    @property
    def fixed_components_ct(self) -> float:
        """Net ct/kWh that apply on top of spot regardless of the hour."""
        return (
            self.supplier_markup_ct
            + self.grid_fees_ct
            + self.electricity_tax_ct
            + self.levies_ct
        )


@dataclass
class FixedTariff:
    working_price_ct: float = 35.0
    monthly_base_fee_eur: float = 12.0


@dataclass
class WholeHome:
    meter_entity: str | None = None
    max_plausible_kwh_per_day: float = 50.0
    price_quantile: float = 0.25
    average_profile: str = "flat"  # "flat" | "measured"


@dataclass
class Battery:
    enabled: bool = False
    capacity_kwh: float = 2.5
    round_trip_efficiency: float = 0.9
    max_charge_w: float = 800.0
    max_discharge_to_grid_w: float = 800.0
    # Power limit when feeding a device plugged directly into the battery's own
    # AC output, bypassing the balcony-inverter grid-feed limit above.
    max_discharge_direct_w: float = 800.0
    # One of consumption.entities, whose load is served directly by the battery
    # rather than through the grid-feed limit. None = no direct-plugged device.
    direct_device_entity: str | None = None
    # Upfront cost (EUR), used only to compute a payback period.
    purchase_cost_eur: float | None = None


@dataclass
class Config:
    db_path: Path
    entities: list[str]
    time_range: TimeRange
    market: str
    cache_path: Path
    dynamic: DynamicTariff
    fixed: FixedTariff
    whole_home: WholeHome
    battery: Battery
    _base_dir: Path = field(default=Path("."))

    @classmethod
    def load(cls, path: str | Path) -> "Config":
        path = Path(path)
        with path.open() as fh:
            raw = yaml.safe_load(fh) or {}

        base_dir = path.resolve().parent

        def resolve(p: str) -> Path:
            p = Path(p)
            return p if p.is_absolute() else base_dir / p

        entities = raw.get("consumption", {}).get("entities") or []
        if not entities:
            raise ValueError("config: consumption.entities must list at least one entity")

        return cls(
            db_path=resolve(raw["database"]["path"]),
            entities=list(entities),
            time_range=TimeRange(**(raw.get("time_range") or {})),
            market=(raw.get("prices", {}).get("market") or "DE").upper(),
            cache_path=resolve(
                raw.get("prices", {}).get("cache_path", "data/spot_prices.parquet")
            ),
            dynamic=DynamicTariff(**(raw.get("dynamic_tariff") or {})),
            fixed=FixedTariff(**(raw.get("fixed_tariff") or {})),
            whole_home=WholeHome(**(raw.get("whole_home") or {})),
            battery=Battery(**(raw.get("battery") or {})),
            _base_dir=base_dir,
        )
