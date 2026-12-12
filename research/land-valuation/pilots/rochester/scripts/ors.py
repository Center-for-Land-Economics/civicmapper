"""VEI and the neighbourhood price-level study, ported line for line from
openratiostudy.com's worker.js (fetched 2026-12-12), so pilot results match the
Center's public tool on the same rows.

- median CI: IAAO rank formula, z = 1.64 for 90%
- groups: 2 / 4 / 10 equal groups for N <= 50 / <= 500 / > 500, boundaries
  extended across ties
- proxy = 0.5 * sale + 0.5 * (value / sample median ratio)
- VEI = 100 * (top-stratum median - bottom-stratum median) / sample median
- VEI significance = 100 * (top CI low - bottom CI high) / sample median
- conclusion: |VEI| <= 10 Compliant; else Progressivity/Regressivity if the end
  CIs do not overlap and |significance| > 10, otherwise Inconclusive
- region study: same, but each row is sorted by its region's median proxy

Additions that are not in the site and do not change its outputs: a COD per
stratum and VEI_significance_inner_gap (see _conclude).

method="iaao_ed1" follows the IAAO Standard on Ratio Studies exposure draft of
September 2025 (ED1) instead, where it differs from the site:
- groups: boundaries at ceil(N * k / G) (ED1 Appendix F), so leftover sales
  fall in alternating groups, and ties are not extended. This reproduces ED1
  Table 4 exactly (test_ors.py).
- significance: lower CI limit of the end group with the higher median minus the
  upper CI limit of the end group with the lower median (ED1 8.2.1 step 6 and
  its worked example), i.e. always the inner gap; inequity is significant if it
  exceeds 10 and the intervals do not overlap.
ED2 (2026) moves this to Appendix E and changes the percentile-rank method; ED2
was not available, so ED1 is the reference.
"""
import math
import numpy as np


def median_ci(r, confidence=0.90):
    r = np.sort(np.asarray([x for x in r if np.isfinite(x) and x > 0]))
    n = len(r)
    if n == 0:
        return np.nan, np.nan
    z = 1.64 if confidence == 0.90 else 1.96
    rb = z * math.sqrt(n) / 2
    if n % 2 == 0:
        rb += 0.5
    k = math.ceil(rb)
    if n % 2 == 1:
        m = (n + 1) / 2; lo, hi = m - k, m + k
    else:
        lo, hi = n / 2 + 1 - k, n / 2 + k
    lo = int(max(1, min(n, lo))) - 1; hi = int(max(1, min(n, hi))) - 1
    return r[lo], r[hi]


def n_groups(n):
    return 2 if n <= 50 else (4 if n <= 500 else 10)


def group_by_sort_key(key, G):
    key = np.asarray(key); N = len(key)
    idx = sorted(range(N), key=lambda i: (key[i], i))
    base, rem = divmod(N, G)
    groups, start = [], 0
    for _ in range(G):
        size = base + (1 if rem > 0 else 0)
        rem -= 1 if rem > 0 else 0
        end = start + size
        while end < N and key[idx[end - 1]] == key[idx[end]]:
            end += 1
        groups.append(idx[start:end]); start = end
        if start >= N:
            break
    if groups and not groups[-1]:
        groups.pop()
    return groups


def _strata(groups, ratios, level):
    out = []
    for g in groups:
        r = ratios[g]
        lo, hi = median_ci(r) if len(r) >= 2 else (np.nan, np.nan)
        m = float(np.median(r))
        out.append({"n": len(r), "median": m, "ci_low": lo, "ci_high": hi,
                    "cod": float(100 * np.mean(np.abs(r - m)) / m),  # extra; not in the site
                    "level_median": float(np.median(level[g])),
                    "level_min": float(level[g].min()), "level_max": float(level[g].max())})
    return out


def group_iaao_ed1(key, G):
    key = np.asarray(key); N = len(key)
    idx = sorted(range(N), key=lambda i: (key[i], i))
    b = [0] + [math.ceil(N * k / G) for k in range(1, G + 1)]
    return [idx[b[k]:b[k + 1]] for k in range(G) if b[k + 1] > b[k]]


def _conclude_ed1(strata, med):
    first, last = strata[0], strata[-1]
    vei = (last["median"] - first["median"]) / med * 100
    hi_g, lo_g = (last, first) if last["median"] >= first["median"] else (first, last)
    sig = (hi_g["ci_low"] - lo_g["ci_high"]) / med * 100
    if abs(vei) <= 10:
        c = "Compliant"
    elif sig > 10:
        c = "Progressivity" if vei > 0 else "Regressivity"
    else:
        c = "Inconclusive"
    return {"VEI": vei, "VEI_significance": sig, "VEI_significance_inner_gap": sig, "conclusion": c}


def _conclude(strata, med):
    first, last = strata[0], strata[-1]
    vei = (last["median"] - first["median"]) / med * 100
    sig = (last["ci_low"] - first["ci_high"]) / med * 100
    overlap = not (first["ci_high"] < last["ci_low"] or last["ci_high"] < first["ci_low"])
    if abs(vei) <= 10:
        c = "Compliant"
    elif not overlap and abs(sig) > 10:
        c = "Progressivity" if vei > 0 else "Regressivity"
    else:
        c = "Inconclusive"
    # Not in the site: the inner gap between the end strata's CIs, which is the
    # conservative bound in both directions (the site's formula is the inner gap
    # only when VEI > 0; when VEI < 0 it is the outer gap).
    inner = ((last["ci_low"] - first["ci_high"]) if vei >= 0 else (last["ci_high"] - first["ci_low"])) / med * 100
    return {"VEI": vei, "VEI_significance": sig, "VEI_significance_inner_gap": inner, "conclusion": c}


def vei(sale, val, method="site"):
    sale, val = np.asarray(sale, float), np.asarray(val, float)
    ratios = val / sale; N = len(ratios)
    if N < 20:
        return {"VEI": np.nan, "conclusion": "Insufficient Data", "strata": []}
    med = float(np.median(ratios))
    proxy = 0.5 * sale + 0.5 * (val / med)
    if method == "iaao_ed1":
        st = _strata(group_iaao_ed1(proxy, n_groups(N)), ratios, proxy)
        return {**_conclude_ed1(st, med), "n": N, "median": med, "strata": st}
    st = _strata(group_by_sort_key(proxy, n_groups(N)), ratios, proxy)
    return {**_conclude(st, med), "n": N, "median": med, "strata": st}


def region_vei(sale, val, regions, method="site"):
    """Neighbourhood price-level study. IAAO has no such test; method="iaao_ed1"
    keeps the site's grouping (which keeps each region in one group) and applies
    ED1's significance rule."""
    sale, val = np.asarray(sale, float), np.asarray(val, float)
    regions = np.asarray(regions).astype(str)
    ratios = val / sale; N = len(ratios)
    med = float(np.median(ratios))
    proxy = 0.5 * sale + 0.5 * (val / med)
    lvl = {}
    for rg in np.unique(regions):
        lvl[rg] = float(np.median(proxy[regions == rg]))
    key = np.array([lvl[rg] for rg in regions])
    st = _strata(group_by_sort_key(key, n_groups(N)), ratios, key)
    for s, g in zip(st, group_by_sort_key(key, n_groups(N))):
        s["regions"] = int(len(np.unique(regions[g])))
    concl = _conclude_ed1 if method == "iaao_ed1" else _conclude
    return {**concl(st, med), "n": N, "median": med, "regions": len(lvl), "strata": st}
