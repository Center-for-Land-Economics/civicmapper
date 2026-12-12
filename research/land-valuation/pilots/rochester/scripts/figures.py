"""Draw the Rochester pilot figures from analyze.py's tables.

Usage: python figures.py <pilot_dir>
Static PNGs for the README; every figure's numbers are in tables/*.csv.
"""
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
BLUE, ORANGE = "#257de0", "#f47230"
DIV = LinearSegmentedColormap.from_list(
    "div", ["#0f4a96", "#2370cd", "#84b9f3", "#efefef", "#f6a3a3", "#ec4647", "#a8292a"])
plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 10, "text.color": INK, "axes.labelcolor": INK2,
    "axes.edgecolor": AXIS, "xtick.color": INK2, "ytick.color": INK2, "axes.grid": True,
    "grid.color": GRID, "grid.linewidth": 0.6, "axes.spines.top": False,
    "axes.spines.right": False, "figure.facecolor": SURF, "axes.facecolor": SURF,
    "axes.titlesize": 11, "axes.titleweight": "bold", "axes.titlelocation": "left",
    "savefig.dpi": 200, "savefig.bbox": "tight"})


def note(fig, text, y=-0.02):
    fig.text(0.01, y, text, fontsize=8, color=INK2, ha="left", va="top", wrap=True)


# 1. level over time ---------------------------------------------------------
tq = pd.read_csv(TAB / "ratio_by_quarter.csv")
tq["t"] = pd.PeriodIndex(tq.q, freq="Q").to_timestamp() + pd.Timedelta(days=45)
fig, ax = plt.subplots(figsize=(8, 4))
ax.axhspan(0.90, 1.10, color="#f3f3f3", zorder=0, lw=0)
ax.text(pd.Timestamp("2018-02-01"), 1.085, "IAAO level range 0.90-1.10", fontsize=8, color=INK2)
for g, c in [("1-family", BLUE), ("2-family", ORANGE)]:
    x = tq[(tq.grp == g) & (tq["size"] >= 20)]
    ax.plot(x.t, x["median"], color=c, lw=2, label=g)
    ax.text(x.t.iloc[-1] + pd.Timedelta(days=40), x["median"].iloc[-1], g, color=INK,
            fontsize=9, va="center")
ax.axvline(pd.Timestamp("2023-07-01"), color=AXIS, lw=1)
ax.text(pd.Timestamp("2023-08-01"), 1.75, "2024 reassessment\nprice level (~2023-07)", fontsize=8,
        color=INK2, ha="left", va="top")
ax.set_ylim(0.6, 1.8); ax.set_ylabel("median assessed value / sale price")
ax.set_title("Rochester's 2026 roll still carries 2023 prices")
ax.legend(frameon=False, loc="lower left")
ax.set_xlim(pd.Timestamp("2018-01-01"), pd.Timestamp("2027-09-01"))
note(fig, "Quarterly median of 2026 assessed value / sale price, warranty-deed single-parcel sales >= $30k, "
          "quarters with >= 20 sales. The roll is fixed, so the line falls as prices rise.")
fig.savefig(FIG / "ratio_trend.png"); plt.close(fig)

# 2. vertical equity deciles (two panels, one per sorting basis) ---------------
ve = pd.read_csv(TAB / "vertical_equity_deciles.csv")
fig, axs = plt.subplots(1, 2, figsize=(9, 3.8), sharey=True)
med = [r for r in R["ratio_study"] if r["label"].startswith("24") and r["group"] == "All"][0]["median"]
for ax, (basis, title) in zip(axs, [("sale price", "By sale-price decile"),
                                     ("assessed value", "By assessed-value decile")]):
    x = ve[ve.basis == basis]
    ax.axhline(med, color=AXIS, lw=1)
    ax.vlines(x.decile, x.ci_lo, x.ci_hi, color=BLUE, lw=2)
    ax.plot(x.decile, x.median_ratio, "o", color=BLUE, ms=6, mec=SURF, mew=1.5)
    ax.set_xticks(range(1, 11)); ax.set_xlabel(f"{basis} decile (1 = lowest)")
    ax.set_title(title)
axs[0].set_ylabel("median ratio (95% CI)")
axs[1].text(0.6, med + 0.006, f"all sales {med:.2f}", fontsize=8, color=INK2, ha="left", va="bottom")
fig.suptitle("Vertical equity, 1-3 family homes", x=0.01, ha="left", fontweight="bold", y=1.03)
note(fig, "24 months of sales time-adjusted to mid-2025, IAAO-trimmed (n=3,574). Sorting by price biases toward "
          "regressivity and sorting by assessed value biases toward progressivity; the truth lies between.")
fig.savefig(FIG / "vertical_equity.png"); plt.close(fig)


# 2b. VEI and neighbourhood price-level strata (openratiostudy.com method) ------
vs = pd.read_csv(TAB / "vei_strata.csv"); vs = vs[vs.method == "iaao_ed1"]
vm = pd.read_csv(TAB / "vei_summary.csv"); vm = vm[vm.method == "iaao_ed1"]
GRAY = "#8c8c8c"


def strata_panel(ax, test, model, label_y):
    for trim, c, dx in [("untrimmed", GRAY, -0.12), ("IAAO-trimmed", BLUE, 0.12)]:
        x = vs[(vs.test == test) & (vs.model_group == model) & (vs["sample"] == trim)]
        ax.vlines(x.stratum + dx, x.ci_low, x.ci_high, color=c, lw=2)
        ax.plot(x.stratum + dx, x["median"], "o", color=c, ms=6, mec=SURF, mew=1.5, label=trim)
    lines = []
    for trim in ["untrimmed", "IAAO-trimmed"]:
        v = vm[(vm.test == test) & (vm.model_group == model) & (vm["sample"] == trim)].iloc[0]
        lines.append(f"{trim}: VEI {v.VEI:+.1f}, {v.conclusion.lower()}")
    ax.text(0.98, 0.98, "\n".join(lines), transform=ax.transAxes, fontsize=8, color=INK,
            ha="right", va="top")
    ax.set_xticks(range(1, 11)); ax.set_xlim(0.5, 10.5)


fig, axs = plt.subplots(1, 2, figsize=(10, 4), sharey=True)
strata_panel(axs[0], "VEI (sale proxy)", "1-3 family", 0)
axs[0].set_title("VEI: sales sorted by their own market proxy")
axs[0].set_xlabel("proxy decile (1 = lowest)")
strata_panel(axs[1], "Neighbourhood price level (H3 h8)", "1-3 family", 0)
axs[1].set_title("Sales sorted by their neighbourhood's price level")
axs[1].set_xlabel("neighbourhood price-level decile (1 = cheapest)")
axs[0].set_ylabel("median ratio (90% CI)")
axs[1].legend(frameon=False, loc="lower right", fontsize=8)
fig.suptitle("Same sales, two sortings: the cheapest houses but the richest neighbourhoods are assessed highest",
             x=0.01, ha="left", fontweight="bold", y=1.03)
note(fig, "1-3 family sales, 24 months, time-adjusted to mid-2025. VEI per the IAAO Standard on Ratio Studies "
          "exposure draft (Sept 2025): proxy = 0.5 x price + 0.5 x AV / median ratio, ten groups, 90% CIs; |VEI| <= 10 "
          "compliant. Neighbourhood panel: openratiostudy.com's price-level method (a neighbourhood's level is the "
          "median proxy of its sales; H3 res 8, 116 hexes; no hex split across groups) with the draft's significance rule.")
fig.savefig(FIG / "vertical_equity_neighbourhood.png"); plt.close(fig)

# 2c. per-parcel sales ratios on a map (MAftM: paint sales ratios on a map) ------
pts = pd.read_csv(TAB / "sales_ratio_points.csv")
fig, ax = plt.subplots(figsize=(6.8, 6.8))
norm = TwoSlopeNorm(vcenter=med, vmin=0.4, vmax=1.4)
o = pts.reindex(pts.ratio.sub(med).abs().sort_values().index)  # extremes drawn on top
ax.scatter(o.lon, o.lat, c=o.ratio.clip(0.4, 1.4), cmap=DIV, norm=norm, s=9, lw=0.3, edgecolors=SURF)
ax.set_aspect(1 / np.cos(np.radians(43.16)))
ax.set_xticks([]); ax.set_yticks([]); ax.grid(False)
for sp in ax.spines.values(): sp.set_visible(False)
cb = fig.colorbar(plt.cm.ScalarMappable(norm=norm, cmap=DIV), ax=ax, shrink=0.6, pad=0.02)
cb.set_label(f"assessed value / sale price (city median {med:.2f} at gray)", color=INK2)
cb.outline.set_visible(False)
ax.set_title("Every sale's ratio, 1-3 family homes")
note(fig, f"{len(pts):,} sales, 24 months, time-adjusted, untrimmed; ratios clipped to 0.4-1.4 for colour. "
          "Red: assessed at a higher share of price than the city median; blue: lower. Under a uniform roll "
          "the colours would be mixed at random; clusters of one colour are neighbourhood-level errors.")
fig.savefig(FIG / "sales_ratio_map.png"); plt.close(fig)


# hex map helper ------------------------------------------------------------
def hexmap(ax, cells, vals, cmap, norm):
    lat0 = 43.16
    for c, v in zip(cells, vals):
        b = h3.cell_to_boundary(c)
        ax.add_patch(Polygon([(lo, la) for la, lo in b], closed=True, fc=cmap(norm(v)),
                             ec=SURF, lw=0.6))
    ax.autoscale_view(); ax.set_aspect(1 / np.cos(np.radians(lat0)))
    ax.set_xticks([]); ax.set_yticks([]); ax.grid(False)
    for s in ax.spines.values(): s.set_visible(False)


# 3. level by place ------------------------------------------------------------
hx = pd.read_csv(TAB / "ratio_by_h3r8.csv")
fig, ax = plt.subplots(figsize=(6.5, 6.5))
norm = TwoSlopeNorm(vcenter=med, vmin=0.62, vmax=0.98)
hexmap(ax, hx.h, hx.median_ratio, DIV, norm)
cb = fig.colorbar(plt.cm.ScalarMappable(norm=norm, cmap=DIV), ax=ax, shrink=0.6, pad=0.02)
cb.set_label("median ratio (city median at gray)", color=INK2); cb.outline.set_visible(False)
ax.set_title("Level of assessment by place (H3 res 8)")
note(fig, f"1-3 family sales, 24 months, time-adjusted. Hexes with >= 15 sales ({len(hx)}). "
          f"Hex medians run {R['hex_level']['p10']:.2f}-{R['hex_level']['p90']:.2f} (10th-90th pct). "
          f"Spearman correlation with hex median price: {R['hex_level']['spearman_price_vs_ratio']:.2f}.")
fig.savefig(FIG / "level_by_place.png"); plt.close(fig)

# 4. location inside improvement values -----------------------------------------
im = pd.read_csv(TAB / "improvement_location_effect_h3r8.csv")
fig, ax = plt.subplots(figsize=(6.5, 6.5))
norm = TwoSlopeNorm(vcenter=1.0, vmin=0.5, vmax=2.0)
hexmap(ax, im.h8, np.exp(im.dev), DIV, norm)
cb = fig.colorbar(plt.cm.ScalarMappable(norm=norm, cmap=DIV), ax=ax, shrink=0.6, pad=0.02)
cb.set_label("improvement $/sqft vs identical buildings citywide", color=INK2)
cb.outline.set_visible(False)
ax.set_title("Same building, different place, different improvement value")
note(fig, "1-3 family homes grouped by class, style, grade, condition, size and age band (cells of >= 30). "
          "Each hex shows the geometric-mean ratio of its homes' improvement $/sqft to their cell's mean. "
          f"Place explains {100 * R['imp_location']['share_of_within_cell_variance_explained_by_h8']:.0f}% "
          "of the within-cell variation. Under MAftM, location belongs in land value.")
fig.savefig(FIG / "improvement_location.png"); plt.close(fig)

# 5. land-share strata --------------------------------------------------------
ls = pd.read_csv(TAB / "land_share_strata.csv")
fig, ax = plt.subplots(figsize=(7, 3.6))
ax.axhline(1.0, color=AXIS, lw=1)
ax.plot(ls.q, ls.price_to_av_within_place, "o-", color=BLUE, lw=2, ms=7, mec=SURF, mew=1.5)
for _, r in ls.iterrows():
    ax.text(r.q, r.price_to_av_within_place + 0.012, f"{r.price_to_av_within_place:.2f}",
            ha="center", fontsize=8, color=INK)
ax.set_xticks(ls.q, [f"{a:.0%}-{b:.0%}" for a, b in zip(ls.lo_share, ls.hi_share)])
ax.set_xlabel("roll land share (land / total), quintiles"); ax.set_ylim(0.93, 1.12)
ax.set_ylabel("sale price / AV, vs hex median")
ax.set_title("Homes with more land on the roll sell for more than their AV says")
note(fig, "1-3 family sales, 24 months, time-adjusted; each ratio is divided by its H3 r8 hex median to remove place. "
          "A flat line means land and buildings are valued at the same level; a rising line means land is under-valued "
          "relative to buildings.")
fig.savefig(FIG / "land_share_strata.png"); plt.close(fig)

# 6. roll vs implied land share by area ---------------------------------------
lr = pd.read_csv(TAB / "land_regression_by_h3r7.csv")
a = lr[lr.area != "citywide"].sort_values("implied_land_share").reset_index(drop=True)
fig, ax = plt.subplots(figsize=(7, 4.6))
y = np.arange(len(a))
ax.hlines(y, a.roll_land_share, a.implied_land_share, color=AXIS, lw=1.5)
ax.plot(a.roll_land_share, y, "o", color=BLUE, ms=7, mec=SURF, mew=1.5, label="on the roll")
ax.plot(a.implied_land_share, y, "o", color=ORANGE, ms=7, mec=SURF, mew=1.5,
        label="implied by sales (no-intercept regression)")
ax.set_yticks(y, [f"area {i + 1} (n={n})" for i, n in enumerate(a.n)], fontsize=8)
ax.xaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0, decimals=0))
ax.set_xlabel("land share of total value, 1-3 family homes")
ax.legend(frameon=False, loc="lower right", fontsize=8)
c = lr[lr.area == "citywide"].iloc[0]
ax.set_title(f"Land: {c.roll_land_share:.0%} of value on the roll, about {c.implied_land_share:.0%} in the sales")
note(fig, "Per H3 res 7 area with >= 60 sales: time-adjusted price = b_L x land AV + b_I x improvement AV, no intercept. "
          "Implied share = b_L x land / (b_L x land + b_I x improvements). Regression coefficients absorb anything "
          "that travels with land AV, so read this alongside the land-share strata, not alone.")
fig.savefig(FIG / "land_share_roll_vs_sales.png"); plt.close(fig)

# 7. CHD summary ---------------------------------------------------------------
hu = pd.read_csv(TAB / "hus_summary.csv")
hu = hu.iloc[::-1].reset_index(drop=True)
fig, ax = plt.subplots(figsize=(8, 3.6))
y = np.arange(len(hu))
ax.axvline(15, color=AXIS, lw=1)
ax.text(15.3, -0.75, "MAftM rule of thumb: median CHD <= 15", fontsize=8, color=INK2, va="center")
ax.hlines(y, hu.p25, hu.p75, color=BLUE, lw=3, alpha=0.45)
ax.plot(hu["median"], y, "o", color=BLUE, ms=7, mec=SURF, mew=1.5)
for i, r in hu.iterrows():
    ax.text(r.p75 + 0.8, i, f"{r['median']:.1f}  ({r.coverage:.0%} of parcels)", va="center",
            fontsize=8, color=INK)
ax.set_yticks(y, hu.study, fontsize=8)
ax.set_xlabel("CHD (cluster COD of $/unit values): median dot, 25th-75th percentile bar")
ax.set_xlim(0, 52); ax.set_ylim(-1.1, len(hu) - 0.5)
ax.set_title("Horizontal uniformity: land is uniform, buildings are not")
note(fig, y=-0.06, text="Clusters of >= 15 parcels. Coverage is the share of eligible parcels that land in a qualifying cluster.")
fig.savefig(FIG / "chd_summary.png"); plt.close(fig)
# 8. sales chasing ------------------------------------------------------------
cm = pd.read_csv(TAB / "sales_chasing_by_month.csv")
cm["t"] = pd.PeriodIndex(cm.m, freq="M").to_timestamp() + pd.Timedelta(days=15)
cm = cm[cm.t < pd.Timestamp("2026-11-01")]
fig, ax = plt.subplots(figsize=(8, 3.8))
ax.axvspan(pd.Timestamp("2021-07-01"), pd.Timestamp("2023-12-01"), color="#f3f3f3", lw=0, zorder=0)
ax.plot(cm.t, cm.share_either, color=BLUE, lw=2)
ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0, decimals=0))
ax.set_ylim(0, 0.65); ax.set_xlim(pd.Timestamp("2019-01-01"), pd.Timestamp("2026-11-01"))
ax.set_ylabel("share of the month's sales")
ax.text(pd.Timestamp("2021-08-01"), 0.63, "factor 1.20 (Jul 2021) falling 0.025 a quarter to 1.00 (Jul 2023)",
        fontsize=8, color=INK2, va="top")
ax.set_title("A third of 2021-23 buyers got an assessment equal to their price, trended")
note(fig, f"Share of each month's recorded sales (price >= \\$1,000, all classes) whose 2026 AV is within \\$100 of the "
          "sale price x the time factor, or of the price itself. Shaded: 2021-07 to 2023-11. "
          f"{R['chasing']['window_hits']:,} parcels still carry such a value.")
fig.savefig(FIG / "sales_chasing.png"); plt.close(fig)
print("figures written to", FIG)
