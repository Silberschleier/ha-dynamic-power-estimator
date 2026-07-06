"""Render the comparison as console text, CSV exports and charts."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from .compare import Result, WholeHomeResult
from .config import DynamicTariff


def _eur(x: float) -> str:
    return f"{x:,.2f} EUR"


def summary_text(result: Result, dynamic: DynamicTariff, tz: str) -> str:
    idx = result.hourly.index.tz_convert(tz)
    span = f"{idx.min():%Y-%m-%d} to {idx.max():%Y-%m-%d} ({result.months} month(s))"
    avg_dyn = result.dynamic_total / result.total_kwh * 100 if result.total_kwh else 0
    avg_fix = result.fixed_total / result.total_kwh * 100 if result.total_kwh else 0
    cheaper = "DYNAMIC" if result.savings > 0 else "FIXED"

    lines = [
        "=" * 60,
        " Dynamic vs. fixed electricity cost",
        "=" * 60,
        f" Period               : {span}",
        f" Total consumption    : {result.total_kwh:,.1f} kWh",
        "",
        f" Dynamic (spot) total : {_eur(result.dynamic_total)}"
        f"  (energy {_eur(result.dynamic_energy_cost)} + fees {_eur(result.dynamic_base_fees)})",
        f" Fixed tariff total   : {_eur(result.fixed_total)}"
        f"  (energy {_eur(result.fixed_energy_cost)} + fees {_eur(result.fixed_base_fees)})",
        "-" * 60,
        f" Difference           : {_eur(abs(result.savings))} in favour of {cheaper}"
        f"  ({result.savings / result.fixed_total * 100:+.1f}%)",
        "",
        f" Effective price      : dynamic {avg_dyn:.2f} ct/kWh vs fixed {avg_fix:.2f} ct/kWh",
        f" Assumed supplier markup : {dynamic.supplier_markup_ct:.2f} ct/kWh (net)",
        f" Break-even markup       : {result.break_even_markup_ct:.2f} ct/kWh (net)"
        "   <- above this, dynamic loses",
        "=" * 60,
    ]
    return "\n".join(lines)


def whole_home_summary(wh: WholeHomeResult, tz: str) -> str:
    cov = wh.coverage
    span = f"{cov.start.tz_convert(tz):%Y-%m-%d} to {cov.end.tz_convert(tz):%Y-%m-%d}"
    k = wh.whole_home_kwh

    def eff(total: float) -> str:
        return f"{total / k * 100:.1f} ct/kWh" if k else "n/a"

    lines = [
        "=" * 64,
        " Whole-home estimate (plugs + unmeasured remainder)",
        "=" * 64,
        f" Coverage span     : {span} ({wh.months:.1f} month(s))",
        f" Whole-home meter  : {k:,.1f} kWh",
        f" Measured by plugs : {cov.measured_kwh:,.1f} kWh  ({cov.ratio * 100:.0f}% coverage)",
        f" Unmeasured        : {cov.uncovered_kwh:,.1f} kWh  (timing unknown -> bracketed)",
        "",
        f" Fixed tariff total: {_eur(wh.fixed_total)}   ({eff(wh.fixed_total)})",
        "",
        " Dynamic (spot) whole-home = measured + unmeasured + base fee:",
        "",
        f"   {'scenario':<24}{'measured':>10}{'unmeasured':>12}{'base':>8}"
        f"{'TOTAL':>12}   {'vs fixed':>16}",
    ]
    measured_dyn = wh.measured_dynamic_cost
    base = wh.dyn_base_fees
    labels = {
        "best": "best  (cheapest hours)",
        "average": "avg   (flat profile)",
        "worst": "worst (peak hours)",
    }
    for name in ("best", "average", "worst"):
        total = wh.dynamic_totals[name]
        unmeasured = total - measured_dyn - base
        save = wh.savings(name)
        verdict = f"saves {abs(save):.2f}" if save > 0 else f"costs +{abs(save):.2f}"
        lines.append(
            f"   {labels[name]:<24}{measured_dyn:>10.2f}{unmeasured:>12.2f}{base:>8.2f}"
            f"{total:>11.2f}€   {verdict:>16}"
        )
    lines += [
        "-" * 64,
        f" Combined whole-home total (measured + unmeasured, incl. base):",
        f"   dynamic {_eur(wh.dynamic_totals['average'])} (neutral)"
        f"  vs fixed {_eur(wh.fixed_total)}"
        f"  ->  saves ~{_eur(wh.savings('average'))}",
        f"   full range: dynamic {_eur(wh.dynamic_totals['best'])} (best) .. "
        f"{_eur(wh.dynamic_totals['worst'])} (worst),"
        f" saving {_eur(wh.savings('worst'))}..{_eur(wh.savings('best'))} vs fixed.",
        "=" * 64,
    ]
    return "\n".join(lines)


def monthly_table(result: Result) -> str:
    m = result.monthly.copy()
    m.index = m.index.strftime("%Y-%m")
    m["delta"] = m["fixed_cost"] - m["dyn_cost"]
    m = m.rename(
        columns={
            "kwh": "kWh",
            "dyn_cost": "dynamic_EUR",
            "fixed_cost": "fixed_EUR",
            "delta": "savings_EUR",
        }
    )
    return m.round(2).to_string()


def write_outputs(result: Result, out_dir: str | Path, tz: str) -> list[Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    hourly_csv = out_dir / "hourly.csv"
    result.hourly.to_csv(hourly_csv)
    written.append(hourly_csv)

    monthly_csv = out_dir / "monthly.csv"
    result.monthly.to_csv(monthly_csv)
    written.append(monthly_csv)

    written.extend(_charts(result, out_dir, tz))
    return written


def _charts(result: Result, out_dir: Path, tz: str) -> list[Path]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    paths: list[Path] = []
    df = result.hourly.copy()
    df.index = df.index.tz_convert(tz)

    # 1) Cumulative cost, dynamic vs fixed.
    fig, ax = plt.subplots(figsize=(10, 5))
    df["dyn_cost"].cumsum().plot(ax=ax, label="dynamic (spot)")
    df["fixed_cost"].cumsum().plot(ax=ax, label="fixed")
    ax.set_ylabel("cumulative energy cost (EUR)")
    ax.set_xlabel("")
    ax.set_title("Cumulative electricity cost (excl. base fees)")
    ax.legend()
    fig.tight_layout()
    p = out_dir / "cumulative_cost.png"
    fig.savefig(p, dpi=110)
    plt.close(fig)
    paths.append(p)

    # 1b) Same, but including the monthly base fee — the actual all-in bill.
    #     The base fee is a monthly charge, so it's added at monthly
    #     resolution (result.monthly already has it folded in per calendar
    #     month) rather than smeared across hours.
    fig, ax = plt.subplots(figsize=(10, 5))
    monthly = result.monthly
    monthly["dyn_cost"].cumsum().plot(ax=ax, label="dynamic (spot)", marker="o")
    monthly["fixed_cost"].cumsum().plot(ax=ax, label="fixed", marker="o")
    ax.set_ylabel("cumulative total cost (EUR)")
    ax.set_xlabel("")
    ax.set_title("Cumulative electricity cost (incl. base fees)")
    ax.legend()
    fig.tight_layout()
    p = out_dir / "cumulative_cost_total.png"
    fig.savefig(p, dpi=110)
    plt.close(fig)
    paths.append(p)

    # 2) Hour-of-day: mean consumption vs mean all-in dynamic price, with the
    #    fixed tariff price as a reference line — shows which hours are cheaper
    #    or dearer under dynamic than the flat rate (same all-in, gross basis).
    #    Solid lines include the monthly base fee, amortized per kWh, matching
    #    the "effective price" in the text summary; dashed/dotted lines show
    #    the underlying working price alone (excl. base fee).
    hod = pd.DataFrame(
        {
            "kwh": df.groupby(df.index.hour)["kwh"].mean(),
            "dyn_ct_raw": df.groupby(df.index.hour)["dyn_price"].mean() * 100,
        }
    )
    dyn_base_ct = result.dynamic_base_fees / result.total_kwh * 100 if result.total_kwh else 0.0
    fixed_base_ct = result.fixed_base_fees / result.total_kwh * 100 if result.total_kwh else 0.0
    hod["dyn_ct"] = hod["dyn_ct_raw"] + dyn_base_ct
    fixed_ct_raw = float(df["fixed_price"].iloc[0]) * 100
    fixed_ct = fixed_ct_raw + fixed_base_ct
    fig, ax1 = plt.subplots(figsize=(10, 5))
    ax1.bar(hod.index, hod["kwh"], color="tab:blue", alpha=0.6, label="avg kWh")
    ax1.set_xlabel("hour of day")
    ax1.set_ylabel("avg consumption (kWh)", color="tab:blue")
    ax2 = ax1.twinx()
    ax2.plot(
        hod.index,
        hod["dyn_ct"],
        color="tab:red",
        marker="o",
        label="avg dynamic price (incl. base fee)",
    )
    ax2.plot(
        hod.index,
        hod["dyn_ct_raw"],
        color="tab:red",
        marker="o",
        linestyle=":",
        alpha=0.6,
        label="avg dynamic price (excl. base fee)",
    )
    ax2.axhline(
        fixed_ct,
        color="tab:green",
        linestyle="--",
        linewidth=1.5,
        label=f"fixed price (incl. base fee, {fixed_ct:.1f} ct/kWh)",
    )
    ax2.axhline(
        fixed_ct_raw,
        color="tab:green",
        linestyle=":",
        linewidth=1.5,
        alpha=0.6,
        label=f"fixed price (excl. base fee, {fixed_ct_raw:.1f} ct/kWh)",
    )
    # keep both fixed lines comfortably inside the view
    ax2.set_ylim(
        min(ax2.get_ylim()[0], fixed_ct_raw * 0.9), max(ax2.get_ylim()[1], fixed_ct * 1.1)
    )
    ax2.set_ylabel("price (ct/kWh, all-in)", color="tab:red")
    ax2.legend(loc="upper left", fontsize=8)
    ax1.set_title("Consumption vs. price by hour of day")
    fig.tight_layout()
    p = out_dir / "hour_of_day.png"
    fig.savefig(p, dpi=110)
    plt.close(fig)
    paths.append(p)

    return paths
