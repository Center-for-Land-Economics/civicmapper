# Rochester, NY pilot: the MAftM test suite on one roll

*Internal research, State of Land Valuation project. Draft, December 2026.*

This pilot runs the tests from *Mass Appraisal for the Masses* (MAftM) on a single
jurisdiction, from start to finish. The jurisdiction is the City of Rochester's 2026 assessment roll.

The aims are to see which tests can be run from public data, to see what they find,
and to settle the method before it is applied to other rolls. Nothing here touches
the map or the CivicMapper buckets.

## Data

- **Source.** The city's own open-data parcel layer and property-information services
  on `maps.cityofrochester.gov`, pulled 2026-12-12 by `scripts/fetch.py`. They contain:
  - 64,707 parcels, with 2026 land and total assessed value (AV), class, zoning,
    frontage and depth, and the last recorded sale (date, price, deed type, multi-parcel flag);
  - 52,555 residential structure records (style, grade, condition, year built,
    living area);
  - 8,340 commercial structure records.
- **Excluded.** Right-of-way and draft parcels, leaving 64,527 parcels with
  value.
- **Values.** All values are the city's AVs. A ratio is AV / price, so the median ratio
  is the roll's level of assessment. No equalization rate is applied. (The 0.80 rate
  now in `ny_rps.py` was derived from these same sales, so applying it here would be circular.)
- **Limits of the sales file.**
  - There is only one sale per parcel: the most recent.
  - There is no validity code (the `VALID` field is blank).
  - The building data are as of today, not as of the sale.

**Sales used** (`tables/sales_funnel.csv`):

| step | sales |
|---|---:|
| Sold in the 24 months to 2026-11-10 | 8,152 |
| Warranty deed | 5,100 |
| Single-parcel sale | 4,581 |
| Improved, price at least $30,000 | 4,156 |
| Building not newer than the sale | 4,152 |

Vacant-land sales (price at least $1,000) are kept apart: there are 20.

The ratio study is run three ways:
- the last 12 months, unadjusted;
- the same 12 months, untrimmed;
- 24 months time-adjusted to mid-2025, using a median-regression trend of ln(ratio)
  (prices rose about 0.31% a month).

Trimming uses the IAAO 1.5×IQR fence (IAAO *Standard on Ratio Studies*, Appendix B).

## Findings

### 1. The roll still carries 2023 prices: level about 0.80

![ratio trend](figures/ratio_trend.png)

Rochester last reassessed for the 2024 roll; the previous citywide reassessment was in 2020
([WXXI, Feb 2024](https://www.wxxinews.org/local-news/2024-02-08/some-rochester-homes-more-than-double-in-value-with-reassessment)).
The median ratio was about 1.00 for sales in mid-2023 and has fallen ever since. The 2025
and 2026 rolls carried those values forward.

| 24 months, time-adjusted, trimmed | n | median | COD | PRD | PRB (95% CI) |
|---|---:|---:|---:|---:|---|
| All improved | 3,891 | 0.796 | 23.9 | 1.058 | -0.026 (-0.037 to -0.014) |
| 1-family | 2,594 | 0.791 | 22.6 | 1.025 | -0.007 (-0.022 to 0.007) |
| 2-family | 880 | 0.842 | 24.6 | 1.038 | -0.019 (-0.047 to 0.008) |
| Apartments (411) | 160 | 0.675 | 25.5 | 1.018 | 0.051 (-0.006 to 0.107) |
| Commercial (4xx) | 128 | 0.600 | 35.4 | 1.263 | -0.039 (-0.100 to 0.023) |

Against IAAO targets (level 0.90–1.10; COD ≤15 for older single-family stock; PRD 0.98–1.03;
PRB ±0.05):

- **Level fails.** New York does not require 100% assessment, so the level matters
  through the equalization rate, not as a breach. The state's rate for Rochester (96–100)
  is well above what these sales show.
- **COD fails** in every group.
- **PRD passes** for residential and fails for commercial.
- **PRB passes** once the data are trimmed.

Untrimmed, the 12-month PRB is -0.137 for 1-family homes: clearly regressive. The trim
removes the high-ratio, low-price sales that carry the regressivity. See §3.

Commercial and apartment property sits at 0.60–0.68 against 0.79–0.84 for 1–3 family
homes. Homeowners therefore carry a larger share of the levy than a uniform roll would give
them. The commercial sample is small (128) and unvalidated.

### 2. Sales chasing in the 2024 reassessment

![sales chasing](figures/sales_chasing.png)

The most striking finding in the pilot. For sales between July 2021 and November 2023,
**35% of all recorded sales (38% of warranty deeds) have a 2026 AV within $100 of their
price × a time factor.** The factor is 1.20 for July 2021 and falls exactly 1/120 a month
(0.025 a quarter) to 1.00 in July 2023. Some 2023 sales match the price itself.

- **Base rate.** Before the window the match rate is 3.5%, and after it 1.1%. That is roughly
  the rate expected by chance with AV rounded to $100, plus a small excess at face value in
  early 2021.
- **Who is affected.** The pattern covers 1-family homes (40%), 2–3 family homes and apartments (33–34%);
  commercial (8%) and vacant land (2%) are largely untouched.
- **How many values.** At least **2,148 parcels** (3.9% of 1–3 family parcels) still
  carry a value that is their own trended sale price. This is a lower bound: any of them
  resold since 2023 no longer shows the old sale.
- **Not a blanket override.** In the window 28% of sales sit more than 1% below the
  trended price, so the rule was applied to some sales but not all.

What it does:

- **It flatters the reassessment's own ratio study.** Trend-adjusted, sales in the window
  have a COD of 15.2. Sales since 2024 run at 24–36 in every quarter. A reassessment checked
  against its own calibration sales looks better than it is (MAftM, "Horizontal Harmony").
- **It breaks horizontal equity between buyers and long-time owners**
  (`tables/sales_chasing_horizontal.csv`). Each chased home was compared with unsold
  homes in the same cluster (H3 r8 × class × grade × condition × size × age):

  | group | n | median AV/sqft vs unsold look-alikes | 10th–90th percentile |
  |---|---:|---:|---|
  | unsold | 29,353 | 0% | -17% to +18% |
  | sold in window, value not chased | 1,727 | 0% | -20% to +24% |
  | sold in window, value = trended price | 1,036 | **+4.4%** | -18% to **+30%** |

  Recent buyers whose value was set from their price are assessed about 4% higher than
  unsold look-alikes at the median, and the spread is much wider at the top. This is the
  "welcome stranger" pattern.

Before this goes outside the Center, ask the city or ORPTS how sale prices entered the 2024
values. Rochester's assessment pages are not reachable from this environment.

### 3. Vertical equity

VEI follows the IAAO *Standard on Ratio Studies* exposure draft of September 2025 (ED1,
§8.2.1 and Appendix F):
- **Value proxy:** 0.5 × price + 0.5 × AV ÷ median ratio.
- **Strata:** 2, 4 or 10 percentile groups, depending on the number of sales.
- **Confidence intervals:** 90%, from the rank formula.
- **VEI:** 100 × (last-group median − first-group median) ÷ sample median.
- **Rule:** |VEI| ≤ 10 is compliant. Beyond that, inequity is established only if the
  end groups' confidence intervals do not overlap and the inner gap between them exceeds
  10%.

The implementation is `suite/ors.py` (shared by all pilots, in `research/land-valuation/suite/`). `suite/test_ors.py` checks it against the
draft's own worked example and reproduces its Table 4 exactly: group sizes, medians and
90% CIs. VEI comes out at 50.18% against the draft's 50.12%, because the draft rounds
the medians first.

IAAO's 2026 second draft (ED2) moves the procedure to Appendix E and changes the
percentile-rank method. ED2 is not public on IAAO's site, so ED1 is the reference here.

`ors.py` also ports openratiostudy.com's `worker.js` line for line (method `"site"`),
including its neighbourhood price-level study, which IAAO does not define. Both methods'
results are in `tables/vei_summary.csv`; see the end of this section for where they
differ.

**Sample.** 1–3 family homes, 24 months of sales time-adjusted to mid-2025. The site
does not trim outliers, so every test is reported both untrimmed and IAAO-trimmed.

![VEI and neighbourhood strata](figures/vertical_equity_neighbourhood.png)

**Stratum study by neighbourhood price level** (the handbook's neighbourhood test; the
right panel; openratiostudy.com's grouping, with ED1's significance rule). Neighbourhoods
are H3 res-8 hexes: 116 hexes, each with at least one sale.
A neighbourhood's price level is the median proxy of its sales. Sales are sorted by
their neighbourhood's level into ten equal groups, and no neighbourhood is split
between groups.

A sale's stratum is set by its neighbours, not by its own price. So its own sale-price
error cannot push it into a low or high stratum, which removes the false regressivity
that comes from sorting by the sale's own price.

| | VEI | conclusion |
|---|---:|---|
| untrimmed, H3 res 8 | +6.7 | compliant |
| IAAO-trimmed, H3 res 8 | +15.2 | inconclusive (CI gap 8.8%) |
| trimmed, H3 res 7 / res 9 | +14.9 / +9.5 | inconclusive / compliant |
| trimmed, 1-family only | +13.1 | inconclusive |

The direction is consistent: the richest neighbourhood decile sits at 0.90, and the
others at 0.73–0.85. My earlier hex-decile version (ranking hexes with at least 15 sales
by median price) found the same, from 0.74–0.79 up to 0.90
(`tables/vertical_equity_neighbourhood_strata.csv`). It also showed COD falling from
27–31 in the cheapest neighbourhoods to 15–17 in the richest.

By the IAAO rule, though, this is **not** a formal finding of progressivity. The
richest neighbourhoods are assessed closest to market, and poorer neighbourhoods are
assessed lower and much less uniformly, but the gap does not clear the significance
bar.

The pattern fits §1 and §4: the roll is frozen at 2023 prices, and cheaper
neighbourhoods have appreciated more since. The timing check (MAftM false-positive
scenario 3) passes: a neighbourhood's price level is unrelated to how long ago its homes
sold (Spearman -0.01, p = 0.90).

**VEI by each sale's own proxy** (the left panel; IAAO ED1; `tables/vei_summary.csv`).

| model group | untrimmed VEI | conclusion | trimmed VEI | conclusion |
|---|---:|---|---:|---|
| 1–3 family | -27.1 | **regressivity** | -5.7 | compliant |
| 1-family | -27.0 | **regressivity** | -8.3 | compliant |
| 2-family | -24.3 | inconclusive (inner CI gap 6.0%) | -2.2 | compliant |
| 3-family (n≈100) | -5.6 | compliant | +17.4 | inconclusive |
| Apartments (n=166) | +20.8 | inconclusive | | |
| Commercial (n=136) | -35.9 | inconclusive | | |

Untrimmed, the bottom stratum's median ratio is 1.09, against 0.76–0.87 for everyone
else, and the 1–3 family roll fails VEI as regressive. The IAAO trim removes the
high-ratio cheap sales and the roll passes. The older sale-price and AV-decile charts
show the same pattern, with PRB -0.137 untrimmed:

![vertical equity](figures/vertical_equity.png)

**Reading the two together.** The over-assessment at the bottom is a house-level effect,
not a neighbourhood one: cheap neighbourhoods are, if anything, assessed low. So it is
either:
- genuine over-assessment of the cheapest houses on each street, or
- unvalidated sales: distressed or non-market transfers, or the misclassified vacant and
  multi-parcel sales of MAftM's false-positive scenarios.

With no validity codes, this pilot cannot tell which. Whether Rochester passes VEI
therefore depends entirely on sales validation. That is a strong argument for publishing
validity codes, and for MAftM to say how trimming should interact with VEI.

**Per-parcel sales ratios on a map** (MAftM: "paint sales ratios on a map").

![sales ratio map](figures/sales_ratio_map.png)

The map is mostly salt-and-pepper: very high and very low ratios sit next to each other
almost everywhere. That is what COD 23–30 looks like on the ground. The neighbourhood-
level differences in §4 are real, but they are small next to house-to-house dispersion.

**Where openratiostudy.com departs from the IAAO draft.** Two differences, both
confirmed against ED1's text and worked example:

1. **Significance when VEI is negative.** ED1 defines VEI significance as the lower CI
   limit of the end group with the *higher* median minus the upper CI limit of the end
   group with the *lower* median: "the closest of these two confidence intervals". (The
   printed formula says "Highest Median" twice, a typo; the worked example settles it.)
   The site always computes top-group CI low − bottom-group CI high. That is the same
   thing when VEI > 0, but the *outer* gap when VEI < 0, which overstates significance
   for regressivity. On Rochester it changes one result: untrimmed 2-family homes are
   **Regressivity** on the site (-46.7%) but **Inconclusive** under ED1 (an inner gap of
   6.0%).
2. **Group sizes.** ED1 Appendix F puts boundaries at ceil(N × k ÷ G), so with 54 sales
   the quartiles are 14/13/14/13. The site gives the remainder to the first groups
   (14/14/13/13), and it also extends group boundaries across tied proxies. The end groups,
   and so VEI, matched in every Rochester test. Middle groups can differ, as they do in
   ED1's example.

For the site: use the inner gap for both signs, and use ED1's Appendix F boundaries
(or ED2's percentile-rank method, once it is published) for the VEI test. The tie
extension is still needed for the neighbourhood study, so that a region is never split.

### 4. Level varies by place

![level by place](figures/level_by_place.png)

- **Spread.** Across the same 82 hexes, median ratios run 0.71–0.89 (10th–90th
  percentile).
- **Direction.** Hex level rises with hex median price (Spearman ρ = 0.44, p < 0.001).
  The map shows where the neighbourhood strata in §3 lie.
- **Why.** A roll left unrevised for three years drifts apart by place in this way; the
  remedy is annual reassessment.

### 5. Horizontal uniformity: land is uniform; improvements carry the location

![CHD summary](figures/chd_summary.png)

The horizontal uniformity study (HUS) follows MAftM: CHD is the cluster COD of $/unit
values, in clusters of at least 15 parcels.

- **Land** ($/sqft, H3 r9 × zoning × lot-size tier) is very uniform: median CHD 4.9,
  covering 71% of parcels. Land values here look like a schedule applied evenly.
- **Total value** ($/sqft, H3 r8 × class × grade × condition × size × age) has a median
  CHD of 10.6, inside MAftM's ≤15 rule of thumb. Coverage is only 54% of eligible homes,
  though.
- **Improvements, physical clusters only** (as MAftM prescribes), have a median CHD of
  **30.6**. Adding location (H3 r8) brings it down to 10.6.

![improvement location](figures/improvement_location.png)

Two homes in the same physical cell (same class, style, grade, condition, size band and age
band) get very different improvement values depending on where they are. Across hexes, the
10th–90th percentile range is 0.70× to 1.64× the cell average. Location accounts for 61% of
the within-cell variation in improvement $/sqft.

Under MAftM, location value belongs in land. On this roll it is mostly carried in the
building.

Caveat: grade is "Average" for 95% of homes, so the physical controls are coarse. Some of
the hex effect may be real quality differences that the roll does not record. A spread of
2.3× from one hex to another is hard to explain that way.

### 6. Land is under-valued relative to buildings

Four separate land tests point the same way.

| test | result |
|---|---|
| Roll land share | Land is 8.3% of total AV citywide, and 6.7% at the median 1-family home (10th–90th percentile 4.0–11.1%). |
| Land-share stratum study (`land_share_strata.png`) | Within the same hex, homes in the top land-share quintile sell for 1.10× AV relative to the hex median; the bottom quintile sells for 0.95× (hexes with ≥15 sales). Median regression of price/AV on land share: b_L / b_I = 3.1 (slope CI excludes 0). |
| No-intercept land regression, MAftM / *Fundamentals of Mass Appraisal* (`land_share_roll_vs_sales.png`) | Citywide, price = 4.72 × land AV + 0.99 × improvement AV. That implies land is about **23%** of value, against 6% on the roll. Each of the 16 H3 r7 areas lies between 17% and 39%. |
| Land independence (`tables/land_independence.csv`) | Within land clusters, land $/sqft barely moves with building size, age, grade or condition (within-R² 0.008). Land is not contaminated by building traits. The problem is its level, not its form. |

![land share](figures/land_share_roll_vs_sales.png)

The regression's coefficients absorb anything that travels with land AV, so 23% is not a
point estimate of the true land share. The stratum study controls for place and points the
same way, though, and the improvement-location result explains the mechanism.

Taken together: location value is assigned to buildings, so land is under-valued and
improvements over-valued. A land-value or split-rate tax built on this roll would start
from a land base perhaps a third of its market size.

Other land observations:
- **Land unit.** Within a hex, land AV scales with frontage^0.64 × depth^0.69 (within-R²
  0.57). With area alone, the elasticity is 0.60 (R² 0.46).
- **Lot size.** Residential land runs about $1.97/sqft AV on small lots and $1.14/sqft on
  lots of 12–25k sqft.
- **Vacant-land ratio study.** There are 20 sales, with median 0.57 and COD 68. Under
  MAftM's own rule this sample is too small to count either way. Rochester's vacant-lot
  market is thin and much of it is city disposition.

## MAftM tests not run here, and what they need

| test | why not | what would enable it |
|---|---|---|
| Land absorption study | needs a land / improvement time series | the city's prior rolls (2020, 2024 reassessments) from ORPTS or a FOIL request; a construction cost index |
| Paired market area study | the roll exposes no market areas or neighbourhood codes | the city's assessment neighbourhoods; otherwise H3 can stand in, as here |
| Land schedule residual | needs depreciated replacement cost | the city's cost tables, or Marshall & Swift via a partner |
| Sales chasing in the 2026 roll proper | only one roll vintage | 2025 and 2027 tentative rolls (comparing changes for sold and unsold parcels) |

## Lessons for the national sweep

1. **Test for chasing before trusting any ratio study.** Look for an exact price × factor
   match on the jurisdiction's own sales. It costs one script and found the biggest story
   here. Add it to the roll-only sweep wherever sales are on the parcel layer.
2. **Run VEI (IAAO ED1 method) and the neighbourhood price-level study together,
   untrimmed and trimmed.** Between them they separate house-level from
   neighbourhood-level inequity, which no single statistic does. In Rochester the IAAO
   trim flips VEI from regressive to compliant, so report both.
3. **Run the improvement HUS with and without location.** The gap between the two is a
   direct, sales-free measure of location leaking into buildings. It runs on any roll that
   has building attributes, even in non-disclosure states.
4. **Every land test needed only the parcel layer, building attributes and last sale.**
   Wake County (NC, a disclosure state) is the second pilot: `../wake/`. Both run the
   shared suite in `../../suite/`.

## Reproduce

```bash
python -I scripts/fetch.py <raw_dir>
python -I scripts/prep.py <raw_dir> <frame.parquet>
python -I scripts/analyze.py <frame.parquet> research/land-valuation/pilots/rochester
python -I scripts/figures.py research/land-valuation/pilots/rochester
(cd research/land-valuation/suite && python test_ors.py)   # VEI against IAAO's worked example
```

The scripts need `pandas`, `pyarrow`, `requests`, `h3`, `statsmodels`, `scipy` and
`matplotlib`. Every figure's numbers are in `tables/`, and every number quoted above is in
`results.json`.
