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

### 3. Vertical equity: progressive between neighbourhoods, unclear within them

**Stratum study by neighbourhood median price (MAftM).** This is the main test.

![neighbourhood stratum study](figures/vertical_equity_neighbourhood.png)

- **Method.** Neighbourhoods are H3 res-8 hexes with at least 15 sales: 82 hexes and
  3,358 of 3,574 sales. They are ranked by median time-adjusted sale price ($78k–$476k)
  and cut into ten strata of about 8 hexes each. Each sale's ratio is pooled into its
  neighbourhood's stratum.
- **Why it matters.** A sale's stratum is set by its neighbours' prices, not its own. Its
  own price error therefore does not sort it, which removes most of the false
  regressivity that comes from sorting sales by their own price.

What it shows (`tables/vertical_equity_neighbourhood_strata.csv`):

- **Level rises with neighbourhood price.**
  - Strata 1–4 sit at 0.74–0.79; stratum 3 is lowest at 0.737 (CI 0.71–0.77).
  - Strata 5–9 sit at 0.78–0.82.
  - The richest stratum is at 0.902 (CI 0.87–0.93).

  This is the opposite of the classic regressive pattern: owners in cheaper neighbourhoods
  are assessed at a smaller share of market value than owners in the richest ones. It fits
  §1 and §4. Values are frozen at 2023 prices, and cheaper neighbourhoods have appreciated
  more since.
- **Uniformity falls with neighbourhood price.** COD runs 27–31 in the four cheapest
  strata and 15–17 in the three richest. On the handbook's fairness axis that is a problem
  in its own right: valuations in poorer neighbourhoods are about twice as erratic.
- **Robust to the choices made:**
  - 1-family homes alone: 0.74–0.80 in the cheap strata, 0.889 in the richest.
  - Quintiles: 0.78, 0.76, 0.81, 0.80, 0.86.
  - Larger H3 res-7 areas: 0.78, 0.78, 0.78, 0.84, 0.84.
- **Timing check (MAftM false-positive scenario 3).** Neighbourhood price level is
  unrelated to how long ago its homes sold (Spearman -0.01, p = 0.90). Prices are also
  time-adjusted, so the pattern is not a timing artefact.

The cheapest stratum (0.79) is a little above strata 2–3. Its confidence interval is wide
(0.75–0.85), and it is where MAftM's false positives (mis-coded vacant and multi-parcel
sales) would concentrate, so it is not read as a tippy tail.

**Individual-sale strata, PRD and PRB.**

![vertical equity](figures/vertical_equity.png)

The two sortings disagree in the way their known biases predict:

- **Sorted by price,** the curve is U-shaped. The cheapest decile ($30–76k) sits at
  1.10 and the middle at 0.73.
- **Sorted by AV,** ratios rise steadily from 0.68 to 0.92.

The trimmed PRB is close to zero for 1-family homes; untrimmed, it is -0.137.

Read with the neighbourhood study, the high ratios on the cheapest individual sales are
not a neighbourhood effect. Cheap neighbourhoods are, if anything, under-assessed. The
high ratios come from individual cheap sales within neighbourhoods. That is either
genuine over-assessment of the worst houses on each street, or unvalidated sales (distressed,
non-market, mis-coded vacant). With no validity codes, this pilot cannot tell which.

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
| Land-share stratum study (`land_share_strata.png`) | Within the same hex, homes in the top land-share quintile sell for 1.09× AV relative to the hex median; the bottom quintile sells for 0.95×. Median regression of price/AV on land share: b_L / b_I = 2.8 (slope CI excludes 0). |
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
2. **Lead vertical equity with the neighbourhood stratum study.** It is cheap, avoids the
   sorting bias of individual-price strata, and on its own separated two stories that PRB
   blurs: progressive between neighbourhoods, and high ratios on cheap sales within them.
   Also report untrimmed as well as trimmed PRB; in Rochester the IAAO trim turns a clearly
   regressive PRB into a neutral one.
3. **Run the improvement HUS with and without location.** The gap between the two is a
   direct, sales-free measure of location leaking into buildings. It runs on any roll that
   has building attributes, even in non-disclosure states.
4. **Every land test needed only the parcel layer, building attributes and last sale.**
   Wake County (NC, a disclosure state, now on `develop`) is the obvious second pilot.

## Reproduce

```bash
python -I scripts/fetch.py <raw_dir>
python -I scripts/prep.py <raw_dir> <frame.parquet>
python -I scripts/analyze.py <frame.parquet> research/land-valuation/pilots/rochester
python -I scripts/figures.py research/land-valuation/pilots/rochester
```

The scripts need `pandas`, `pyarrow`, `requests`, `h3`, `statsmodels`, `scipy` and
`matplotlib`. Every figure's numbers are in `tables/`, and every number quoted above is in
`results.json`.
