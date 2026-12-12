"""Draw the Wake pilot figures from analyze.py's tables.

Usage: python figures.py <pilot_dir>
Static PNGs for the README; every figure's numbers are in tables/*.csv.
"""
import ast
import json
import sys
from pathlib import Path

import h3
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap, TwoSlopeNorm
from matplotlib.patches import Polygon
import numpy as np
import pandas as pd

PILOT = Path(sys.argv[1])
TAB, FIG = PILOT / "tables", PILOT / "figures"
FIG.mkdir(exist_ok=True)
R = json.loads((PILOT / "results.json").read_text())

INK, INK2, GRID, AXIS, SURF = "#191919", "#666666", "#e7e7e7", "#c2c2c2", "#ffffff"
BLUE, ORANGE, GRAY = "#257de0", "#f47230", "#8c8c8c"
DIV = LinearSegmentedColormap.from_list(
    "div", ["#0f4a96", "#2370cd", "#84b9f3", "#efefef", "#f6a3a3", "#ec4647", "#a8292a"])
plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 10, "text.color": INK, "axes.labelcolor": INK2,
    "axes.edgecolor": AXIS, "xtick.color": INK2, "ytick.color": INK2, "axes.grid": True,
    "grid.color": GRID, "grid.linewidth": 0.6, "axes.spines.top": False,
    "axes.spines.right": False, "figure.facecolor": SURF, "axes.facecolor": SURF,
    "axes.titlesize": 11, "axes.titleweight": "bold", "axes.titlelocation": "left",
    "savefig.dpi": 200, "savefig.bbox": "tight"})
LAT0 = 35.79


def note(fig, text, y=-0.02):
    fig.text(0.01, y, text, fontsize=8, color=INK2, ha="left", va="top", wrap=True)


# 1. neighbourhood price-level strata: at the valuation date vs two years on ---------
vin = pd.read_csv(TAB / "vei_in_sample.csv")
vcs = pd.read_csv(TAB / "vei_county_neighbourhoods.csv")
a = vin[(vin.study.str.startswith("2024")) & (vin["sample"] == "untrimmed")
        & (vin.test == "Neighbourhood price level (county VCS)")].iloc[0]
b = vcs[(vcs.method == "iaao_ed1") & (vcs["sample"] == "untrimmed")
        & (vcs.model_group == "1-family, townhouse, condo")].iloc[0]
fig, ax = plt.subplots(figsize=(7.2, 4.2))
for row, col, lab in [(a, GRAY, "2022-23 sales (what the 2024 values were built from)"),
                      (b, BLUE, "Dec 2024 - Dec 2026 sales (two years on)")]:
    m = ast.literal_eval(row.strata_medians) if isinstance(row.strata_medians, str) else row.strata_medians
    x = np.arange(1, len(m) + 1)
    ax.plot(x, m, color=col, lw=2, marker="o", ms=6, mec=SURF, mew=1.5)
    ax.text(len(m) + 0.25, m[-1], f"{lab}\nVEI {row.VEI:+.1f}, {row.conclusion}", color=INK,
            fontsize=8.5, va="center")
ax.set_xlim(0.6, 10.4); ax.set_xticks(range(1, 11))
ax.set_xlabel("county valuation neighbourhoods (VCS), grouped by median sale price: cheapest → richest")
ax.set_ylabel("median assessed value / sale price")
ax.set_title("Wake's 2024 roll was flat across neighbourhoods when made; two years on, rich areas are under-assessed")
note(fig, "IAAO 2025 exposure-draft method (neighbourhood price-level VEI, 10 groups), 1-family, townhouse and condo "
          "sales, time-adjusted, untrimmed. Each sale is grouped by its neighbourhood's median price, not its own price.")
fig.savefig(FIG / "neighbourhood_strata_in_vs_out.png"); plt.close(fig)

# 2. ratio histograms: no spike at the median, unlike a chased roll ------------------
hs = pd.read_csv(TAB / "ratio_histograms.csv")
fig, ax = plt.subplots(figsize=(7.2, 3.8))
for st, col, lab in [("2024 values vs 2022-23 sales (in-sample)", BLUE, "2022-23 sales vs 2024 values (in-sample)"),
                     ("out-of-sample", GRAY, "Dec 2024 - Dec 2026 sales (out-of-sample)")]:
    x = hs[hs.study == st]
    ax.plot(x.bin_lo + 0.005, 100 * x.share, color=col, lw=2, label=lab)
ax.set_xlim(0.6, 1.4)
ax.set_xlabel("sales ratio ÷ its median (bins of 0.01)"); ax.set_ylabel("% of sales")
ax.legend(frameon=False, loc="upper left", fontsize=8.5)
sig = pd.DataFrame(R["chasing_signatures"]).set_index("study")
e = sig.exact_price_match_share
svt = pd.DataFrame(R["chasing_sold_vs_unsold"])
sv_gap = svt[(svt.reappraisal == "2020 -> 2024 reappraisal") & svt.sold_before].median_vs_unsold_lookalikes.iloc[0]
ax.set_title("Tighter in-sample, as a model's own training sales should be, but no pile of copied prices")
note(fig, f"Values equal to the rounded sale price: {100 * e.iloc[0]:.1f}% of in-sample sales "
          f"(Rochester's 2024 reassessment: 35% matched the price or a trended price). Sold parcels' values rose "
          f"{100 * sv_gap:.1f}% more than unsold look-alikes' across the reappraisal.")
fig.savefig(FIG / "ratio_histograms.png"); plt.close(fig)

# 3. land vs building value growth by area --------------------------------------------
fig, axes = plt.subplots(1, 2, figsize=(9, 4), sharey=True)
for ax, (y0, y1) in zip(axes, [(2016, 2020), (2020, 2024)]):
    g = pd.read_csv(TAB / f"value_growth_by_h3r7_{y0}_{y1}.csv")
    ax.scatter(100 * (np.exp(g.gI) - 1), 100 * (np.exp(g.gL) - 1), s=10 + g.n / 40, color=BLUE,
               alpha=0.7, lw=0.4, edgecolors=SURF)
    ax.set_title(f"{y0} → {y1} values", fontsize=10)
    ax.set_xlabel("median building value change, same house (%)")
axes[0].set_ylabel("median land value change, same parcel (%)")
for ax in axes:
    lo, hi = -15, 200
    ax.plot([lo, hi], [lo, hi], color=AXIS, lw=1, ls="--")
    ax.set_xlim(-15, 100); ax.set_ylim(-15, 200)
axes[1].text(70, 62, "equal change", color=INK2, fontsize=8, rotation=0)
fig.suptitle("Building values moved alike everywhere; land carried the location (and in 2020 often did not move)", x=0.01, ha="left",
             fontweight="bold", fontsize=11)
note(fig, "Each dot is an H3 resolution-7 area (~5 km²) with ≥50 unchanged 1-family and townhouse parcels; "
          "dot size scales with parcels. Unchanged: same heated area, year built and use on both rolls.")
fig.savefig(FIG / "land_vs_building_growth.png"); plt.close(fig)

# 4. per-parcel sales ratios on a map ----------------------------------------------------
pts = pd.read_csv(TAB / "sales_ratio_points.csv")
med = pts.ratio.median()
fig, ax = plt.subplots(figsize=(7, 7))
norm = TwoSlopeNorm(vcenter=med, vmin=0.6, vmax=1.3)
o = pts.reindex(pts.ratio.sub(med).abs().sort_values().index)
ax.scatter(o.lon, o.lat, c=o.ratio.clip(0.6, 1.3), cmap=DIV, norm=norm, s=3, lw=0)
ax.set_aspect(1 / np.cos(np.radians(LAT0)))
ax.set_xticks([]); ax.set_yticks([]); ax.grid(False)
for sp in ax.spines.values(): sp.set_visible(False)
cb = fig.colorbar(plt.cm.ScalarMappable(norm=norm, cmap=DIV), ax=ax, shrink=0.6, pad=0.02)
cb.set_label(f"assessed value / sale price (county median {med:.2f} at gray)", color=INK2)
cb.outline.set_visible(False)
ax.set_title("Every sale's ratio, Dec 2024 - Dec 2026, against the 2024 values")
note(fig, f"{len(pts):,} 1-family, townhouse and condo sales, time-adjusted, untrimmed; clipped to 0.6-1.3. "
          "Red: assessed at a higher share of price than the county median; blue: lower.")
fig.savefig(FIG / "sales_ratio_map.png"); plt.close(fig)

# 5. level by place (H3 r8) -----------------------------------------------------------
hx = pd.read_csv(TAB / "ratio_by_h3r8.csv")
fig, ax = plt.subplots(figsize=(7, 5.8))
norm = TwoSlopeNorm(vcenter=hx.median_ratio.median(), vmin=0.8, vmax=1.1)
for c, v in zip(hx.h, hx.median_ratio):
    ax.add_patch(Polygon([(lo, la) for la, lo in h3.cell_to_boundary(c)], closed=True,
                         fc=DIV(norm(v)), ec=SURF, lw=0.5))
ax.autoscale_view(); ax.set_aspect(1 / np.cos(np.radians(LAT0)))
ax.set_xticks([]); ax.set_yticks([]); ax.grid(False)
for sp in ax.spines.values(): sp.set_visible(False)
cb = fig.colorbar(plt.cm.ScalarMappable(norm=norm, cmap=DIV), ax=ax, shrink=0.6, pad=0.02)
cb.set_label("median ratio in the hex (gray = county median)", color=INK2); cb.outline.set_visible(False)
hl = R["hex_level"]
ax.set_title("Level by place: the 2024 roll now trails prices most in the richest areas")
note(fig, f"{hl['hexes']} H3 resolution-8 hexes (~0.7 km²) with ≥15 trimmed sales, Dec 2024 - Dec 2026. "
          f"Hex median ratios run from {hl['p10']:.2f} (10th percentile) to {hl['p90']:.2f} (90th); "
          f"Spearman correlation with hex median price {hl['spearman_price_vs_ratio']:+.2f}.")
fig.savefig(FIG / "level_by_place.png"); plt.close(fig)
print("figures written to", FIG)
