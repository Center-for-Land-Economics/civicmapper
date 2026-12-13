"""Draw the King County pilot figures from analyze.py's tables.

Usage: python figures.py <pilot_dir>
Static PNGs for the README; every figure's numbers are in tables/*.csv.
"""
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

PILOT = Path(sys.argv[1])
TAB, FIG = PILOT / "tables", PILOT / "figures"
FIG.mkdir(exist_ok=True)
INK, INK2, GRID, AXIS, SURF = "#191919", "#666666", "#e7e7e7", "#c2c2c2", "#ffffff"
BLUE, ORANGE, GRAY = "#257de0", "#f47230", "#8c8c8c"
plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 10, "text.color": INK, "axes.labelcolor": INK2,
    "axes.edgecolor": AXIS, "xtick.color": INK2, "ytick.color": INK2, "axes.grid": True,
    "grid.color": GRID, "grid.linewidth": 0.6, "axes.spines.top": False,
    "axes.spines.right": False, "figure.facecolor": SURF, "axes.facecolor": SURF,
    "axes.titlesize": 11, "axes.titleweight": "bold", "axes.titlelocation": "left",
    "savefig.dpi": 200, "savefig.bbox": "tight"})


def note(fig, text, y=-0.02):
    fig.text(0.01, y, text, fontsize=8, color=INK2, ha="left", va="top", wrap=True)


# 1. land and building value of the same houses vs construction costs, year by year
y = pd.read_csv(TAB / "land_vs_building_by_year.csv")
yrs = np.r_[y.values_from.iloc[0], y.values_to.to_numpy()]
series = [("Building value", "building", BLUE, "-"), ("Land value", "land", ORANGE, "-"),
          ("Construction goods (PPI)", "PPI WPUIP2311001", GRAY, "-"),
          ("Construction services (PPI)", "PPI WPUIP2311102", GRAY, "--")]
fig, ax = plt.subplots(figsize=(7.2, 4.2))
ends = []
for lab, col, c, ls in series:
    z = np.r_[1.0, np.cumprod(1 + y[col].to_numpy())]
    ax.plot(yrs, z, color=c, lw=2, ls=ls, label=lab)
    ax.plot(yrs[-1], z[-1], "o", color=c, ms=5, mec=SURF, mew=1.5)
    ends.append([z[-1], lab])
ends.sort()
for i in range(1, len(ends)):                     # keep end labels apart
    ends[i][0] = max(ends[i][0], ends[i - 1][0] + 0.07)
for z, lab in ends:
    ax.text(yrs[-1] + 0.25, z, lab, va="center", fontsize=8.5, color=INK)
ax.set_xlim(yrs[0] - 0.3, yrs[-1] + 3.6)
ax.set_xticks(yrs)
ax.set_xticklabels([str(v) for v in yrs], fontsize=8.5)
ax.set_ylabel("Index, Jan 2015 = 1")
ax.set_title("Building values follow the housing market, not construction costs")
ax.set_xlabel("Values as of Jan 1")
note(fig, "Median year-on-year change for 1-family houses built before 2014, not renovated and not "
          "transferred since 2014, chained. Valuation dates are Jan 1 of each year (tax year = year + 1). "
          "PPI: BLS net inputs to residential construction, goods (WPUIP2311001) and services to "
          "single-family construction (WPUIP2311102), Jan to Jan. Source: tables/land_vs_building_by_year.csv")
fig.savefig(FIG / "land_vs_building_by_year.png")
plt.close(fig)

# 2. sales chasing: share of houses whose value moved >5% away from look-alikes, sold vs unsold
sv = pd.read_csv(TAB / "sales_chasing_sold_vs_unsold.csv")
tw = pd.read_csv(TAB / "sales_chasing_towards_price.csv").set_index("tax_year")
fig, ax = plt.subplots(figsize=(7.2, 3.8))
for st, lab, c in [(True, "Sold in the year before the valuation date", BLUE),
                   (False, "Did not transfer in the two years before", GRAY)]:
    x = sv[sv.sold_in_year_before == st]
    ax.plot(x.tax_year - 1, 100 * x.share_changed_over_5pct_vs_lookalikes, color=c, lw=2, marker="o",
            ms=5, mec=SURF, mew=1.5, label=lab)
ax.set_ylim(0, 20)
ax.set_xticks(sv.tax_year.unique() - 1)
ax.set_ylabel("% of houses")
ax.set_xlabel("Values as of Jan 1")
ax.set_title("Sold houses are twice as likely to get a value change of their own")
ax.legend(loc="lower right", fontsize=8.5, frameon=False)
note(fig, "Share of 1-family houses and townhouses whose one-year change in total value differs by more than "
          "5% from the median change of unsold look-alikes (same H3 r8 hex, group, grade, size and age band). "
          f"Of the sold houses that differ, {100 * tw.of_those_towards_price.min():.0f}-"
          f"{100 * tw.of_those_towards_price.max():.0f}% move towards their sale price. "
          "Source: tables/sales_chasing_sold_vs_unsold.csv, sales_chasing_towards_price.csv", y=-0.04)
fig.savefig(FIG / "sales_chasing_sold_vs_unsold.png")
plt.close(fig)
print("figures written")
