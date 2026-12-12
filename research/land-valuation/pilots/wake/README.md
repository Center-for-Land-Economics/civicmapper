# Wake County, NC pilot: the MAftM test suite, before and after a reappraisal

*Internal research, State of Land Valuation project. Draft, December 2026.*

The second pilot of the shared suite (`../../suite/`), after Rochester. Wake differs from
Rochester in useful ways:

- North Carolina is a full-disclosure state;
- the county publishes a validated ("qualified") sales file;
- it keeps the final roll from before each reappraisal.

So here we can test the roll on the sales it was built from *and* on the sales that came
after, and follow land and building values across three reappraisals (2016, 2020, 2024).

## Data

All files are public, fetched 2026-12-12 by `scripts/fetch.py` from Wake County Tax
Administration (`services.wake.gov/realdata_extracts/`) and Wake GIS
(`maps.wake.gov`, parcel polygons → centroids). Owner and mailing fields are not used.

| file | what | used for |
|---|---|---|
| `RealEstData12092026` | current roll, 458,512 parcels (REIDs); values as of the 2024-01-01 reappraisal | the suite's parcel frame |
| `Qualified_Sales_Past_24Months` | 56,441 county-qualified sales, Dec 2024 – Dec 2026; AV at sale and now, package vs land sale | out-of-sample ratio studies |
| `Real_Est_Data_Final_Dec2023` | last roll before the 2024 reappraisal (2020 values), with each parcel's last sale | in-sample study of the 2024 values; 2020 → 2024 changes |
| `Real_Est_Data_Final_Nov2019` | last roll before the 2020 reappraisal (2016 values) | in-sample study of the 2020 values; 2016 → 2020 changes |
| Wake GIS parcels | 440,083 polygons; centroids from simplified rings | location; condo units and leaseholds take their host PIN's centroid |

**Use groups.** These come from the roll's use code, design style and land class (`scripts/prep.py`).

- **1-family:** detached single-family. 296,736 parcels.
- **Townhouse:** 64,532.
- **Condo:** 13,345. Condo units are valued as building only (land $0), so they are left out
  of the land tests.
- **Others:** 2–4 family, Manufactured, Apartments, Commercial, Vacant residential and Vacant
  other.
- **Not tested:** exempt property, HOA common areas and utilities.

The residential tests use 1-family, townhouse and condo sales. Building descriptors are design
style, grade, story height and the county's accrued condition percentage (binned).

**Sales funnel (out-of-sample):**

| step | sales |
|---|---|
| qualified sales | 56,295 |
| in the 24 months to 2026-12-04 | 56,011 |
| single-parcel deed | 43,335 |
| improved, price ≥ $30,000 | 41,392 |
| roll record still describes what sold | 37,659 |

The last step drops sales where the building was finished or changed after the sale, or
where a finished house sold but the roll still lists a vacant lot.

**In-sample sales** are each parcel's last sale on the pre-reappraisal roll, in the two years
before the valuation date. Each sale is kept only if:

- the deed covers a single parcel;
- the building is unchanged between the old roll and the new values (same heated area,
  year built and use);
- the group is one of the residential groups.

That leaves 33,777 sales from 2022–23 and 37,978 from 2018–19. Prices are time-adjusted to
the valuation date by median regression of ln(ratio) on month.

## Findings

### 1. Level and uniformity: a well-made roll, and the honest accuracy is out-of-sample

| sales | values | median ratio | COD (trimmed / untrimmed) | PRD (trimmed) | PRB (trimmed) |
|---|---|---|---|---|---|
| 2018–19 (in-sample) | 2020 | 0.980 | 3.9 / 7.1 | 1.003 | −0.006 |
| 2022–23 (in-sample) | 2024 | 0.973 | 5.1 / 8.9 | 1.002 | 0.002 |
| Dec 2024 – Dec 2026, time-adjusted (out-of-sample) | 2024 | 0.966 | 7.1 / 11.0 | 1.020 | −0.050 |

(`tables/in_vs_out_of_sample.csv`, `tables/ratio_study.csv`)

**Level.** Wake values at about 97–98% of price at the valuation date, inside the IAAO range
of 0.90–1.10.

**Uniformity.** In-sample uniformity is very high: a trimmed COD of 3.9 for the 2020 values
is below the point where MAftM warns that a low COD can signal sales chasing, so we tested
for chasing (§2). On later sales the COD rises to 7.1 trimmed and PRB to −5%. That is still
good by IAAO standards (COD ≤ 15), but it is the honest measure of accuracy, because nobody
could have fitted the values to those sales.

**Prices since the valuation date.** They were roughly flat over Dec 2024 – Dec 2026: the
ratio trend is +0.16% a month, so prices eased slightly. The 12-month level is 0.976.

**Other groups**, out-of-sample, trimmed:

| group | median ratio | COD |
|---|---|---|
| Townhouses | 1.00 | 5.9 |
| Condos | 1.00 | 8.4 |
| 2–4 family | 0.91 | 13.6 |
| Manufactured | 0.88 | 17.7 |
| Commercial (663 sales) | 0.75 | 25.7 |

Commercial is the weak class: about 25% below price and far less uniform. That matches the
pattern in Rochester (0.60).

### 2. No sign of Rochester-style sales chasing

We ran the three checks from the MAftM notes (`../../maftm-notes.md`):

| check | 2022–23 sales vs 2024 values | 2018–19 sales vs 2020 values | out-of-sample |
|---|---|---|---|
| AV equals the rounded sale price | 0.3% | 0.6% | 0.2% |
| ratio within ±1% of the median | 15.0% | 16.7% | 9.0% |
| ratio within ±2% of the median | 27.8% | 32.1% | 18.2% |

Value change across the reappraisal, sold parcels against unsold look-alikes (same H3 r8 hex,
group, grade, size and age):

| reappraisal | median | 25th percentile | 75th percentile |
|---|---|---|---|
| 2020 → 2024 | +0.5% | −0.4% | +3.0% |
| 2016 → 2020 | 0.0% | −0.4% | +1.2% |

(`tables/sales_chasing_*.csv`, `figures/ratio_histograms.png`)

![Ratio histograms](figures/ratio_histograms.png)

**No copying.** In Rochester, 35% of sales in the reassessment window carried a value equal to
the price or a trended price. Wake has essentially none, and the ratio distribution has no
spike.

**What is visible.** The in-sample distribution is narrower. Part of that is ordinary model
fit to the training sales. There is also a small one-sided tilt in 2024: a quarter of sold
parcels rose 3% or more beyond their unsold look-alikes. That is small, but worth asking the
county about, for example whether sold parcels got extra field review.

**The county does not edit values after sales.** 15% of qualified sales show a different AV
now than at sale. But for houses whose building did not change, the new AV is not the price:
0% exact matches, and a median ratio of 0.99.

### 3. Vertical equity: flat at the valuation date, regressive by neighbourhood two years on

This is MAftM's "infrequent valuations" mechanism, measured on one roll with one method.

![Neighbourhood strata, in vs out of sample](figures/neighbourhood_strata_in_vs_out.png)

| sales | test (IAAO ED1, untrimmed) | VEI | conclusion |
|---|---|---|---|
| 2022–23 (in-sample) | VEI, sale-price proxy | −0.6 | Compliant |
| 2022–23 | neighbourhood price level, county VCS | +0.9 | Compliant |
| 2022–23 | neighbourhood price level, H3 r8 | +1.0 | Compliant |
| Dec 2024 – Dec 2026 | VEI, sale-price proxy | −14.2 | Regressivity |
| Dec 2024 – Dec 2026 | neighbourhood price level, county VCS | −10.7 | Regressivity |
| Dec 2024 – Dec 2026 | neighbourhood price level, H3 r8 | −9.8 | Compliant (inner CI gap 9.1) |
| Dec 2024 – Dec 2026, IAAO-trimmed | VEI / VCS neighbourhoods | −10.7 / −8.9 | Regressivity / Compliant |

(`tables/vei_in_sample.csv`, `tables/vei_county_neighbourhoods.csv`, `tables/vei_summary.csv`,
`tables/vertical_equity_neighbourhood_strata.csv`)

**At the valuation date.** On the sales it was built from, the 2024 roll shows no vertical
inequity by either sorting; the 2020 roll likewise (VEI −3.1 and −1.6).

**Two years later.** In the cheapest tenth of neighbourhoods by median price (H3 r8), homes
are assessed at 1.00 of price; in the richest tenth, at 0.91. The level map shows the same
thing: hex medians from 0.91 to 1.02, with a Spearman correlation of −0.59 against hex
median price.

**Why.** Prices in expensive neighbourhoods kept rising after January 2024, or fell less,
while the roll stood still. Owners in the cheapest neighbourhoods now pay about 10% more tax
per dollar of market value than owners in the richest (1.00 against 0.91). The sorting by neighbourhood shows this is a
neighbourhood-level drift, not price noise in individual sales: a sale's stratum is set by
its neighbours' prices.

![Level by place](figures/level_by_place.png)

**Policy relevance.** NC law requires reappraisal at least every 8 years. It must come sooner
in counties of 75,000 or more only if the state's sales ratio falls outside 0.85–1.15
(G.S. 105-286; see `../../law-matrix/`). A county-wide ratio near 0.97 never triggers that,
however large the neighbourhood drift.

### 4. Horizontal uniformity

| study (median CHD) | Wake | Rochester |
|---|---|---|
| land $/sqft, H3 r9 × zoning × lot tier | 7.7 | 4.9 |
| improvement $/sqft, physical only (MAftM) | 4.5 | 30.6 |
| improvement $/sqft, physical × H3 r8 | 2.3 | 10.6 |
| location's share of within-cell improvement variance | 12% | 61% |
| total $/sqft, H3 r8 × class × grade × condition × size × age | 3.2 | — |

(`tables/hus_summary.csv`)

**Buildings.** Wake's building values are almost entirely physical. Within a physical
cluster, hex location explains 12% of the variation in improvement $/sqft (Rochester 61%);
the hex effect runs only from 0.97 to 1.06 between the 10th and 90th percentiles. This is
what MAftM asks for.

**Land.** Land is slightly less uniform than Rochester's. Wake's land schedule prices by
acreage with strong economies of scale: within an H3 r9 hex, land value rises with lot area
at an elasticity of only 0.28.

### 5. Land: the land/building split agrees with the market

- **Land-share stratum study.** Within place, price/AV is flat across land-share quintiles
  (1.00 in each). The median-regression slope gives b_L/b_I = 1.005 (CI on the slope
  −0.001 to 0.012). In Rochester the same test gave 3.1.
- **No-intercept regression price ~ L + I, county-wide:** b_L = 1.12, b_I = 1.05, so
  b_L/b_I = 1.06. Implied land share 26.9% against 25.7% on the roll. Across 208 H3 r7 areas
  the median b_L/b_I is 1.02 (interquartile range 0.85–1.21).
- **Land independence.** Within land clusters, land $/sqft barely depends on the building:
  within R² is 0.007. Grade carries a few percent (AA +13%, E −14% against C), a small leak
  of the building into land.
- **Vacant land is under-assessed.** Vacant residential lots sell at a median ratio of 0.76
  untrimmed and 0.74 trimmed, against 0.97 for improved homes; COD is 32 and PRD 1.41.
  - Lots created after the 2020 roll come out at 0.70; older lots at 0.78.
  - Under-assessed vacant land is a direct subsidy to holding land idle, and the most
    land-relevant finding in this pilot.
  - Many "vacant" sales were finished new houses not yet on the roll; the funnel excludes
    them. Before that fix the ratio read 0.46.

![Land and building value change](figures/land_vs_building_growth.png)

### 6. Three rolls: where the land values moved

| values as of | land share, 1-family and townhouse (sum) | land share, all taxable |
|---|---|---|
| 2016 | 28.1% | 29.6% |
| 2020 | 26.3% | 28.1% |
| 2024 | 29.2% | 30.6% |

Median change on unchanged parcels, with the 10th–90th percentile range across H3 r7 areas:

| reappraisal | land | buildings |
|---|---|---|
| 2016 → 2020 | +13% (0% to +36%) | +27% (+15% to +33%) |
| 2020 → 2024 | +84% (+43% to +129%) | +44% (+35% to +53%) |

(`tables/land_share_by_vintage.csv`, `tables/value_growth_*.csv`)

- **Buildings moved alike everywhere.** Across areas, the spread in building-value change is
  a third of the spread in land-value change, as MAftM's principle says it should be:
  construction costs don't vary much within a county.
- **2020 left land behind.** A quarter of areas got no land value change at all from 2016 to
  2020 while their buildings rose 15–30%. The land share fell to 26%. The 2024 reappraisal
  caught up.

**MAftM land absorption study (2020 → 2024, by H3 r7 area).** No local construction cost
index was available. As the cost index we used the assessor's own median change in building
value per sqft on unchanged houses, which is 1.44.

| | median | correlation across areas |
|---|---|---|
| market price change per sqft (LPI) | +57% | |
| assessed total value change per sqft (ATI) | +54% | LPI vs ATI: 0.54 |
| share of the assessed change given to buildings (RACI) | 0.84 | |
| share the market implies (RMCI) | 0.78 | RACI vs RMCI: 0.08 |

255 areas qualified. (`tables/land_absorption_h3r7_2020_2024.csv`)

- **Totals tracked the market.** Assessed totals followed market change area by area
  reasonably well.
- **The split did not.** The split of that change between land and buildings is unrelated
  to the market's (correlation 0.08). Overall the assessor gave buildings slightly more of
  the change than costs justify, so land absorbed slightly too little. The building-value
  change varies more across areas than the total (s.d. of logs 0.069 against 0.044).
- **Caveat.** Part of that variation is age mix: depreciation tables changed between
  reappraisals, and areas differ in housing age. A version within age bands is the next
  step.

## What this pilot adds to the suite

1. **In-sample vs out-of-sample.** Any county that keeps pre-reappraisal rolls can be tested
   on the sales the values were built from and on later sales. The difference separates
   model fit, and potential chasing, from honest accuracy. In Wake it also shows vertical
   inequity developing after the valuation date.
2. **The three chasing checks.** They distinguish Rochester (copying) from Wake (tight fit,
   no copying).
3. **The county's own neighbourhoods (VCS)** work as regions for the neighbourhood
   price-level study and agree with H3.
4. **Roll vintages** make the MAftM land absorption study possible without the assessor's
   cost tables.

## Not done yet

| test | what it needs |
|---|---|
| Land absorption with a real construction cost index | an RCN series (the county's cost tables, or Marshall & Swift) |
| Land absorption within age bands | a rerun of `value_growth` by building age (data on hand) |
| Paired market area study | the county's market areas (VCS groupings) as published in its schedule of values |
| Land schedule residual | depreciated replacement cost per sale |
| Present-use (farm/forest) land | the deferred-value fields are on the roll; not analysed |

## Reproduce

```bash
python -I scripts/fetch.py <raw_dir>
python -I scripts/prep.py <raw_dir> <frames_dir>
python -I scripts/analyze.py <frames_dir> research/land-valuation/pilots/wake
python -I scripts/figures.py research/land-valuation/pilots/wake
```

The analysis takes about four minutes. The raw downloads are about 700 MB of xlsx and are
not committed; prep.py caches them as parquet.
