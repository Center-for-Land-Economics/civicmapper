"""The State of Land Valuation test suite (MAftM + IAAO), shared by every pilot.

A pilot's adapter builds two standard frames and a config, then calls run():

parcels  one row per parcel (the roll)
  pid                str   parcel key
  grp                str   use group; residential groups are named in cfg["res_groups"],
                           vacant land starts with "Vacant"
  L, I, T            float assessed land, improvement, total (I = T - L)
  lot_sqft           float lot area
  zone               str   zoning (or the roll's land-use class) for land clusters
  lat, lon, h7, h8, h9     centroid and its H3 cells
  sqft, yr_built     float living area and year built (residential groups)
  cfg["phys"] cols         building descriptors for improvement clusters (style, grade ...)
  front, depth       float optional; frontage tests are skipped without them
cfg["land_groups"]         residential groups used in the land tests (default: res_groups;
                           leave out groups valued without land, such as condos)

sales    one row per sale, already limited to the sales the adapter trusts
  pid, sale_date, price    (values are taken from the parcel frame by pid unless the
                           sales frame brings its own L / I / T)
  new_bldg           bool  building finished after the sale (dropped from the study)
  cfg["sale_filters"]      [(label, bool column)] applied, in order, after the window

run() writes <out>/tables/*.csv and returns (R, ctx): R is the results dict quoted in
the pilot README; ctx holds the intermediate frames a pilot's own extra tests use.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import statsmodels.api as sm
from scipy import stats

from . import ors

DEFAULTS = {
    "res_label": "Residential",
    "other_vei_groups": ["Apartments", "Commercial"],
    "min_price": 30000, "min_price_vacant": 1000,
    "window_months": 24, "recent_months": 12,
    "sale_filters": [],
    "lot_tiers": [0, 3000, 4500, 6000, 8000, 12000, 25000, 1e9],
    "size_bins": [0, 1000, 1300, 1600, 2000, 2500, 1e9],
    "age_bins": [0, 1900, 1920, 1940, 1960, 1990, 3000],
    "indep_cats": {},          # {column: baseline level} dummies in the land-independence test
    "ors_check_path": None,
}


# ---------------------------------------------------------------- statistics
def cod(x):
    m = np.median(x)
    return 100 * np.mean(np.abs(x - m)) / m


def prb(ratio, av, price):
    """IAAO 2013 PRB: % change in ratio per doubling of the value proxy."""
    med = np.median(ratio)
    proxy = 0.5 * av / med + 0.5 * price
    y = (ratio - med) / med
    X = sm.add_constant(np.log2(proxy))
    f = sm.OLS(y, X).fit()
    lo, hi = f.conf_int()[1]
    return f.params[1], lo, hi


def median_ci(x, conf=0.95):
    """Distribution-free CI on the median from binomial order statistics."""
    x = np.sort(x); n = len(x)
    if n < 6: return np.nan, np.nan
    k = stats.binom.ppf((1 - conf) / 2, n, 0.5)
    lo = int(max(k - 1, 0)); hi = int(min(n - k, n - 1))
    return x[lo], x[hi]


def iqr_trim(r, k=1.5):
    q1, q3 = np.percentile(r, [25, 75])
    return (r >= q1 - k * (q3 - q1)) & (r <= q3 + k * (q3 - q1))


def ratio_stats(s, num="T", price="price_adj"):
    r = (s[num] / s[price]).to_numpy()
    out = {"n": len(r)}
    if len(r) < 5: return out
    lo, hi = median_ci(r)
    p, plo, phi = prb(r, s[num].to_numpy(), s[price].to_numpy())
    out.update(median=np.median(r), median_lo=lo, median_hi=hi,
               wmean=s[num].sum() / s[price].sum(), mean=r.mean(), cod=cod(r),
               prd=r.mean() / (s[num].sum() / s[price].sum()), prb=p, prb_lo=plo, prb_hi=phi)
    return out


def study(s, label, num="T", price="price_adj", trim=True):
    rows = []
    for g, x in [("All", s)] + list(s.groupby("grp")):
        if trim:
            x = x[iqr_trim((x[num] / x[price]).to_numpy())]
        rows.append({"label": label, "group": g, **ratio_stats(x, num, price)})
    return rows


def chd_table(x, keys, metric, min_n=15):
    g = x.groupby(keys)[metric]
    t = g.agg(n="size", median="median").reset_index()
    t["chd"] = g.apply(lambda v: cod(v.to_numpy())).to_numpy()
    return t[t.n >= min_n]


def chd_summary(t, total, label):
    return {"study": label, "clusters": len(t), "parcels_covered": int(t.n.sum()),
            "coverage": t.n.sum() / total, "min": t.chd.min(), "p25": t.chd.quantile(.25),
            "median": t.chd.median(), "p75": t.chd.quantile(.75), "max": t.chd.max()}


def tier(v, edges):
    return pd.cut(v, edges, labels=False, include_lowest=True)


def within(df, y, xs, fe):
    z = df[[y] + xs + [fe]].dropna().copy()
    for c in [y] + xs:
        z[c] = z[c] - z.groupby(fe)[c].transform("mean")
    f = sm.OLS(z[y], z[xs]).fit(cov_type="cluster", cov_kwds={"groups": pd.factorize(z[fe])[0]})
    return f


def keyjoin(df, cols):
    return df[cols].apply(lambda c: c.map(str)).agg("|".join, axis=1)


def clean(o):
    if isinstance(o, dict): return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)): return [clean(v) for v in o]
    if isinstance(o, (np.floating, float)): return None if not np.isfinite(o) else round(float(o), 5)
    if isinstance(o, np.integer): return int(o)
    if isinstance(o, np.bool_): return bool(o)
    return o


def write_results(R, out):
    (Path(out) / "results.json").write_text(json.dumps(clean(R), indent=1))


# ---------------------------------------------------------------- the suite
def run(parcels, sales, cfg, out):
    cfg = {**DEFAULTS, **cfg}
    TAB = Path(out) / "tables"; TAB.mkdir(parents=True, exist_ok=True)
    R = {}
    RES = cfg["res_groups"]
    d = parcels[parcels["T"] > 0].copy()
    d["land_share"] = d.L / d["T"]
    pcols = [c for c in d.columns if c not in sales.columns or c == "pid"]
    sales = sales.merge(d[pcols], on="pid", how="inner")
    if "land_share" not in pcols:
        sales["land_share"] = sales.L / sales["T"]
    LAST = sales.sale_date.max()
    VAL_DATE = pd.Timestamp(cfg["val_date"])
    R["last_sale"] = str(LAST.date())

    # ------------------------------------------------------------ sales
    s = sales.copy()
    funnel = [(cfg.get("funnel_start", "Sales"), len(s))]
    s = s[s.sale_date > LAST - pd.DateOffset(months=cfg["window_months"])]
    funnel.append((f"...sold in the {cfg['window_months']} months to " + R["last_sale"], len(s)))
    for lab, col in cfg["sale_filters"]:
        s = s[s[col]]; funnel.append(("..." + lab, len(s)))
    vac = s[s.grp.str.startswith("Vacant") & (s.price >= cfg["min_price_vacant"])
            & ~s.new_bldg.fillna(False).astype(bool)].copy()
    s = s[~s.grp.str.startswith("Vacant") & (s.price >= cfg["min_price"])]
    funnel.append((f"...improved, price >= ${cfg['min_price']:,}", len(s)))
    s = s[~s.new_bldg.fillna(False).astype(bool)]
    funnel.append(("...building not newer than the sale", len(s)))
    pd.DataFrame(funnel, columns=["step", "n"]).to_csv(TAB / "sales_funnel.csv", index=False)
    R["funnel"] = funnel
    R["vacant_sales_n"] = len(vac)

    # time trend: quarterly median ratio over all trusted improved residential sales
    allq = sales.copy()
    for _, col in cfg["sale_filters"]:
        allq = allq[allq[col]]
    allq = allq[(allq.price >= cfg["min_price"]) & allq.grp.isin(RES)
                & (allq.sale_date >= cfg.get("trend_start", "2016-01-01"))].copy()
    allq["q"] = allq.sale_date.dt.to_period("Q")
    allq["r"] = allq["T"] / allq.price
    tq = allq.groupby(["q", "grp"]).r.agg(["median", "size"]).reset_index()
    tq["q"] = tq.q.astype(str)
    tq.to_csv(TAB / "ratio_by_quarter.csv", index=False)

    # time adjustment: ln(ratio) linear in months over the window (median regression);
    # prices are moved to VAL_DATE
    s["mo"] = (s.sale_date - VAL_DATE).dt.days / 30.4375
    fit = sm.QuantReg(np.log(s["T"] / s.price), sm.add_constant(s.mo)).fit(q=0.5)
    slope = fit.params["mo"]
    R["monthly_price_trend_pct"] = -100 * slope
    s["price_adj"] = s.price * np.exp(slope * s.mo)
    vac["price_adj"] = vac.price
    recent = s[s.sale_date > LAST - pd.DateOffset(months=cfg["recent_months"])].copy()
    recent["price_adj"] = recent.price
    rm = cfg["recent_months"]; wm = cfg["window_months"]
    rows = (study(recent, f"{rm} months, unadjusted, IAAO-trimmed")
            + study(recent, f"{rm} months, unadjusted, untrimmed", trim=False)
            + study(s, f"{wm} months, time-adjusted to {VAL_DATE.date()}, IAAO-trimmed"))
    rs = pd.DataFrame(rows)
    rs.to_csv(TAB / "ratio_study.csv", index=False)
    R["ratio_study"] = rs.round(4).to_dict("records")

    vr = pd.DataFrame(study(vac, f"vacant land, {wm} months, untrimmed", num="L", trim=False)
                      + study(vac, f"vacant land, {wm} months, IAAO-trimmed", num="L"))
    vr.to_csv(TAB / "vacant_land_ratio_study.csv", index=False)
    R["vacant_land"] = vr.round(4).to_dict("records")
    R["vacant_price_median"] = float(vac.price.median()) if len(vac) else None

    # ------------------------------------------------------------ vertical equity
    res = s[s.grp.isin(RES)].copy()
    res = res[iqr_trim((res["T"] / res.price_adj).to_numpy())]
    res["r"] = res["T"] / res.price_adj
    ve = []
    for basis, col in [("sale price", "price_adj"), ("assessed value", "T")]:
        res["dec"] = pd.qcut(res[col], 10, labels=False) + 1
        for k, x in res.groupby("dec"):
            lo, hi = median_ci(x.r.to_numpy())
            ve.append({"basis": basis, "decile": k, "n": len(x), "lo_value": x[col].min(),
                       "hi_value": x[col].max(), "median_ratio": x.r.median(),
                       "ci_lo": lo, "ci_hi": hi, "cod": cod(x.r.to_numpy())})
    pd.DataFrame(ve).to_csv(TAB / "vertical_equity_deciles.csv", index=False)
    R["vertical"] = pd.DataFrame(ve).round(4).to_dict("records")

    # ratio level by place (H3 r8) -- horizontal equity of level
    res["h"] = res.h8
    hx = res.groupby("h").agg(n=("r", "size"), median_ratio=("r", "median")).reset_index()
    hx = hx[hx.n >= 15]
    hx.to_csv(TAB / "ratio_by_h3r8.csv", index=False)
    R["hex_level"] = {"hexes": len(hx), "p10": hx.median_ratio.quantile(.1),
                      "p50": hx.median_ratio.median(), "p90": hx.median_ratio.quantile(.9),
                      "min": hx.median_ratio.min(), "max": hx.median_ratio.max()}
    hp = res.groupby("h").agg(n=("r", "size"), mr=("r", "median"), mp=("price_adj", "median"))
    hp = hp[hp.n >= 15]
    rho, pv = stats.spearmanr(hp.mp, hp.mr)
    R["hex_level"]["spearman_price_vs_ratio"] = rho
    R["hex_level"]["spearman_p"] = pv

    # neighbourhood stratum study (MAftM "stratum study by neighbourhood median price"):
    # strata are H3 hexes ranked by their median sale price (>= 15 sales a hex)
    g1 = RES[0]
    res["days"] = (LAST - res.sale_date).dt.days
    nb_rows, nb_meta = [], {}
    for res_h, ntiers in [("h8", 10), ("h8", 5), ("h7", 5)]:
        for model, x0 in [(cfg["res_label"], res), (g1, res[res.grp == g1])]:
            if model == g1 and (res_h, ntiers) != ("h8", 10):
                continue
            hp2 = x0.groupby(res_h).agg(n=("r", "size"), mp=("price_adj", "median"),
                                        days=("days", "median"))
            hp2 = hp2[hp2.n >= 15].copy()
            if len(hp2) < 2 * ntiers:
                continue
            hp2["tier"] = pd.qcut(hp2.mp, ntiers, labels=False) + 1
            x = x0.merge(hp2[["tier", "mp"]], left_on=res_h, right_index=True)
            key = f"{model}, {res_h}, {ntiers} strata"
            rt = stats.spearmanr(hp2.mp, hp2.days)
            nb_meta[key] = {"hexes": len(hp2), "sales_used": len(x), "sales_eligible": len(x0),
                            "timing_spearman_price_vs_days_since_sale": rt[0], "timing_p": rt[1]}
            for t, g in x.groupby("tier"):
                r = g.r.to_numpy(); lo, hi = median_ci(r)
                nb_rows.append({"study": key, "stratum": t, "hexes": int((hp2.tier == t).sum()),
                                "sales": len(g), "nbhd_median_price_lo": hp2.mp[hp2.tier == t].min(),
                                "nbhd_median_price_hi": hp2.mp[hp2.tier == t].max(),
                                "median_ratio": np.median(r), "ci_lo": lo, "ci_hi": hi,
                                "cod": cod(r), "median_days_since_sale": g.days.median()})
    nb = pd.DataFrame(nb_rows)
    nb.to_csv(TAB / "vertical_equity_neighbourhood_strata.csv", index=False)
    R["nbhd_strata"] = {"meta": nb_meta, "rows": nb.round(4).to_dict("records")}

    # VEI and the neighbourhood price-level study (ors.py), IAAO ED1 and openratiostudy.com
    sres = s[s.grp.isin(RES)].copy()
    samples = {"untrimmed": sres,
               "IAAO-trimmed": sres[iqr_trim((sres["T"] / sres.price_adj).to_numpy())]}
    vsum, vstr = [], []

    def add(test, model, trim, o, method):
        vsum.append({"method": method, "test": test, "model_group": model, "sample": trim,
                     "n": o.get("n"), "median": o.get("median"), "regions": o.get("regions"),
                     "VEI": o["VEI"], "VEI_significance": o.get("VEI_significance"),
                     "VEI_significance_inner_gap": o.get("VEI_significance_inner_gap"),
                     "conclusion": o["conclusion"]})
        for k, st in enumerate(o["strata"], 1):
            vstr.append({"method": method, "test": test, "model_group": model, "sample": trim,
                         "stratum": k, **{c: st[c] for c in st}})

    for method in ["iaao_ed1", "site"]:
        for trim, x in samples.items():
            for model, xx in [(cfg["res_label"], x)] + [(g, x[x.grp == g]) for g in RES]:
                add("VEI (sale proxy)", model, trim, ors.vei(xx.price_adj, xx["T"], method), method)
            for reg in ["h7", "h8", "h9"]:
                add(f"Neighbourhood price level (H3 {reg})", cfg["res_label"], trim,
                    ors.region_vei(x.price_adj, x["T"], x[reg], method), method)
            f1 = x[x.grp == g1]
            add("Neighbourhood price level (H3 h8)", g1, trim,
                ors.region_vei(f1.price_adj, f1["T"], f1.h8, method), method)
        for g in cfg["other_vei_groups"]:
            xx = s[s.grp == g]
            add("VEI (sale proxy)", g, "untrimmed", ors.vei(xx.price_adj, xx["T"], method), method)
    vsum = pd.DataFrame(vsum); vstr = pd.DataFrame(vstr)
    vsum.to_csv(TAB / "vei_summary.csv", index=False)
    vstr.to_csv(TAB / "vei_strata.csv", index=False)
    R["vei"] = vsum.round(4).to_dict("records")
    if cfg["ors_check_path"]:
        sres[["price_adj", "T", "h8"]].to_csv(cfg["ors_check_path"], index=False)

    # per-parcel sales ratios for the map
    pts = sres.assign(ratio=sres["T"] / sres.price_adj)[["lat", "lon", "grp", "ratio", "price_adj"]]
    pts.round({"lat": 5, "lon": 5, "ratio": 4, "price_adj": -2}).to_csv(
        TAB / "sales_ratio_points.csv", index=False)

    # ------------------------------------------------------------ HUS / CHD
    hus = []
    ld = d[(d.L > 0) & (d.lot_sqft > 500)].copy()
    ld["land_psf"] = ld.L / ld.lot_sqft
    ld["lot_tier"] = tier(ld.lot_sqft, cfg["lot_tiers"])
    for lab, keys in [("Land $/sqft, H3 r9 x zoning x lot tier", ["h9", "zone", "lot_tier"]),
                      ("Land $/sqft, H3 r8 x zoning x lot tier", ["h8", "zone", "lot_tier"])]:
        t = chd_table(ld, keys, "land_psf")
        hus.append(chd_summary(t, len(ld), lab))
        if "r9" in lab:
            t.to_csv(TAB / "hus_land_clusters.csv", index=False)
    has_front = "front" in d.columns and d.front.notna().any()
    if has_front:
        ld2 = ld[ld.front > 10].copy(); ld2["land_pff"] = ld2.L / ld2.front
        t = chd_table(ld2, ["h9", "zone", "lot_tier"], "land_pff")
        hus.append(chd_summary(t, len(ld2), "Land $/front ft, H3 r9 x zoning x lot tier"))

    rb = d[d.grp.isin(RES) & (d.sqft > 400) & (d.I > 0)].copy()
    rb["imp_psf"] = rb.I / rb.sqft
    rb["tot_psf"] = rb["T"] / rb.sqft
    rb["sz"] = tier(rb.sqft, cfg["size_bins"])
    rb["age"] = tier(rb.yr_built, cfg["age_bins"])
    phys = ["grp"] + cfg["phys"] + ["sz", "age"]
    tot = ["h8", "grp"] + cfg["total_phys"] + ["sz", "age"]
    t_imp = chd_table(rb, phys, "imp_psf")
    hus.append(chd_summary(t_imp, len(rb), "Improvement $/sqft, physical only (MAftM)"))
    t_imp.to_csv(TAB / "hus_improvement_clusters.csv", index=False)
    t = chd_table(rb, phys + ["h8"], "imp_psf")
    hus.append(chd_summary(t, len(rb), "Improvement $/sqft, physical x H3 r8"))
    t_tot = chd_table(rb, tot, "tot_psf")
    hus.append(chd_summary(t_tot, len(rb), cfg.get("total_label", "Total $/sqft, H3 r8 x " + " x ".join(tot[1:]))))
    t_tot.to_csv(TAB / "hus_total_clusters.csv", index=False)
    t = chd_table(rb[rb.grp == g1], [c for c in tot if c != "grp"], "tot_psf")
    hus.append(chd_summary(t, (rb.grp == g1).sum(), f"Total $/sqft, {g1} only"))
    hu = pd.DataFrame(hus)
    hu.to_csv(TAB / "hus_summary.csv", index=False)
    R["hus"] = hu.round(3).to_dict("records")

    # location inside improvement values (MAftM: improvement value should not vary by place)
    rb["cell"] = keyjoin(rb, phys)
    big = rb.groupby("cell").filter(lambda x: len(x) >= 30).copy()
    big["ly"] = np.log(big.imp_psf)
    big["dev"] = big.ly - big.groupby("cell").ly.transform("mean")
    hm = big.groupby("h8").agg(n=("dev", "size"), dev=("dev", "mean"))
    hm = hm[hm.n >= 15]
    hm.reset_index().to_csv(TAB / "improvement_location_effect_h3r8.csv", index=False)
    between = (big.groupby("h8").dev.transform("mean") ** 2).sum() / (big.dev ** 2).sum()
    R["imp_location"] = {"share_of_within_cell_variance_explained_by_h8": between,
                         "hex_effect_p10": float(np.exp(hm.dev.quantile(.1))),
                         "hex_effect_p90": float(np.exp(hm.dev.quantile(.9)))}

    # ------------------------------------------------------------ land tests
    LG = cfg.get("land_groups", RES)          # groups whose land is valued separately
    lr = d[d.grp.isin(LG) & (d.L > 0) & (d.lot_sqft > 500)].copy()
    if has_front:
        lr = lr[(lr.front > 10) & (lr.depth > 20)]
        # 1. which land unit? elasticity to frontage, depth and area within H3 r9
        lr["lL"], lr["lF"], lr["lD"], lr["lA"] = (np.log(lr.L), np.log(lr.front),
                                                  np.log(lr.depth), np.log(lr.lot_sqft))
        f1 = within(lr, "lL", ["lF", "lD"], "h9")
        f2 = within(lr, "lL", ["lA"], "h9")
        R["land_unit"] = {"n": int(f1.nobs), "frontage_elasticity": f1.params["lF"],
                          "depth_elasticity": f1.params["lD"], "r2_front_depth": f1.rsquared,
                          "area_elasticity": f2.params["lA"], "r2_area": f2.rsquared}
    else:
        lr["lL"], lr["lA"] = np.log(lr.L), np.log(lr.lot_sqft)
        f2 = within(lr, "lL", ["lA"], "h9")
        R["land_unit"] = {"n": int(f2.nobs), "area_elasticity": f2.params["lA"],
                          "r2_area": f2.rsquared}

    # 2. land independence: within land clusters, does land $/sqft move with the building?
    li = lr[(lr.sqft > 400) & lr.yr_built.notna()].copy() if not has_front else lr[lr.sqft > 400].copy()
    li["lpsf"] = np.log(li.L / li.lot_sqft)
    li["cl"] = li.h9 + "|" + li.zone.map(str) + "|" + tier(li.lot_sqft, cfg["lot_tiers"]).map(str)
    li["lsq"] = np.log(li.sqft)
    li["yb"] = (li.yr_built - 1920) / 10
    cats = cfg["indep_cats"]
    dummies = pd.get_dummies(li[list(cats)], drop_first=False, dtype=float)
    dummies = dummies.drop(columns=[f"{c}_{b}" for c, b in cats.items()], errors="ignore")
    li = pd.concat([li, dummies], axis=1)
    xs = ["lsq", "yb"] + list(dummies.columns)
    f3 = within(li, "lpsf", xs, "cl")
    R["land_independence"] = {"n": int(f3.nobs), "r2_within": f3.rsquared,
                              "coef": f3.params.round(4).to_dict(),
                              "p": f3.pvalues.round(4).to_dict()}
    pd.DataFrame({"coef": f3.params, "se": f3.bse, "p": f3.pvalues}).to_csv(TAB / "land_independence.csv")

    # 3. land-share stratum study: price/AV by land-share quintile, raw and within place
    ls = res[res.grp.isin(LG)].copy()
    ls["inv"] = ls.price_adj / ls["T"]
    # within place: price/AV relative to the hex median, hexes with >= 15 sales only
    # (in a hex with one or two sales the ratio to its own median is 1.0 by construction)
    ls = ls[ls.groupby("h8").inv.transform("size") >= 15].copy()
    ls["inv_loc"] = ls.inv / ls.groupby("h8").inv.transform("median")
    ls["q"] = pd.qcut(ls.land_share, 5, labels=False) + 1
    lsq = ls.groupby("q").agg(n=("inv", "size"), lo_share=("land_share", "min"),
                              hi_share=("land_share", "max"), price_to_av=("inv", "median"),
                              price_to_av_within_place=("inv_loc", "median")).reset_index()
    lsq.to_csv(TAB / "land_share_strata.csv", index=False)
    R["land_share_strata"] = lsq.round(4).to_dict("records")
    f4 = sm.QuantReg(ls.inv_loc, sm.add_constant(ls.land_share)).fit(q=0.5)
    bI = f4.params["const"]; bL = bI + f4.params["land_share"]
    R["land_share_regression"] = {"b_I": bI, "b_L": bL, "bL_over_bI": bL / bI,
                                  "ci": f4.conf_int().loc["land_share"].tolist()}

    # 4. no-intercept land regression price ~ L + I, county-wide and by H3 r7
    lrr = []
    rl_ = res[res.grp.isin(LG)]
    for h, x in [(cfg.get("area_label", "citywide"), rl_)] + list(rl_.groupby("h7")):
        if len(x) < 60: continue
        f = sm.OLS(x.price_adj, x[["L", "I"]]).fit(cov_type="HC1")
        lrr.append({"area": h, "n": len(x), "b_L": f.params["L"], "b_L_se": f.bse["L"],
                    "b_I": f.params["I"], "b_I_se": f.bse["I"],
                    "ratio_bL_bI": f.params["L"] / f.params["I"],
                    "median_land_share": x.land_share.median(),
                    "roll_land_share": x.L.sum() / x["T"].sum(),
                    "implied_land_share": f.params["L"] * x.L.sum()
                    / (f.params["L"] * x.L.sum() + f.params["I"] * x.I.sum())})
    lrr = pd.DataFrame(lrr)
    lrr.to_csv(TAB / "land_regression_by_h3r7.csv", index=False)
    R["land_regression"] = lrr.round(4).to_dict("records")

    R["land_share"] = {g: {"median": x.land_share.median(), "p10": x.land_share.quantile(.1),
                           "p90": x.land_share.quantile(.9), "n": len(x)}
                       for g, x in d.groupby("grp")}
    R["land_total_share"] = d.L.sum() / d["T"].sum()
    ld.groupby("h9").agg(n=("land_psf", "size"), land_psf=("land_psf", "median")).reset_index() \
      .to_csv(TAB / "land_psf_by_h3r9.csv", index=False)
    rl = ld[ld.grp.isin(LG)]
    R["land_psf_by_lot_tier"] = rl.groupby("lot_tier").agg(
        n=("land_psf", "size"), lot_lo=("lot_sqft", "min"), lot_hi=("lot_sqft", "max"),
        median_psf=("land_psf", "median")).round(3).to_dict("records")

    ctx = {"d": d, "s": s, "res": res, "allq": allq, "rb": rb, "ld": ld, "TAB": TAB,
           "tables": {"ratio_study": rs, "hus": hu, "vacant": vr, "land_share": lsq,
                      "land_reg": lrr, "nbhd": nb, "vei": vsum}}
    return R, ctx


def price_match(av, price, factor=1.0, tol=100):
    """AV within tol of price x factor rounded to $100 (sales-chasing signature)."""
    return (av - (price * factor / 100).round() * 100).abs() <= tol


def summary_print(R, ctx):
    t = ctx["tables"]
    print(json.dumps(clean({k: R.get(k) for k in ["funnel", "monthly_price_trend_pct", "hex_level",
                                                  "imp_location", "land_unit",
                                                  "land_share_regression", "land_total_share"]}),
                     indent=1))
    for k in ["ratio_study", "hus", "vacant", "land_share", "land_reg", "nbhd", "vei"]:
        print(t[k].round(3).to_string())
    print(pd.Series(R["land_independence"]["coef"]).to_string())
