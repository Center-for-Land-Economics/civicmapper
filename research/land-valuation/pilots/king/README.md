# King County, WA pilot: the MAftM test suite on an annual revaluation

*Internal research, State of Land Valuation project. Draft, December 2026.*

The third pilot of the shared suite (`../../suite/`), after Rochester and Wake. It was chosen as
a county the roll-only sweep scores as **land carries location** (land elasticity 1.14,
`../../sweep/README.md`). King differs from the other two pilots in useful ways:

- **Annual revaluation.** King revalues every parcel every year, and Washington law requires a
  physical inspection at least every six years.
- **Separate land and building values.** The assessor must value land and structures
  separately (RCW 84.40.030; see `../../law-matrix/`).
- **A full value history.** The assessor publishes every value change since the 1990s, so each
  year's values can be tested on the sales before and after them.

## Data

All files are public. `scripts/fetch.py` fetched them on 2026-12-12 from the King County
Assessor's data download page (`aqua.kingcounty.gov/extranet/assessor/`).

**Fields left out.** Buyer and seller names are never read; `prep.py` reads named columns
only. The account file is not used and is not downloaded, because it carries mailing
addresses.

**Location.** Each parcel's location is a point on the surface of its polygon in CivicMapper's
`pugetsound-wa` parquet, read-only (`scripts/locations.py`). 94.6% of parcels are located.

| file | what | used for |
|---|---|---|
| `EXTR_ValueHistory_V` | every value change, 1990s–2026 (3.4 GB); reduced to the last value per parcel and tax year (`prep_history.py`) | current values (tax year 2027, as of 2026-01-01); each year's values since tax year 2014 |
| `EXTR_Parcel` | 629k parcels: present use, area/sub-area, zoning, lot size, views, waterfront | use groups, lots, the assessor's areas |
| `EXTR_ResBldg` | residential buildings: grade, condition, stories, living area, year built and renovated | building descriptors |
| `EXTR_RPSale` | 2.45M recorded transfers (excise tax affidavits): price, instrument, sale reason, the assessor's sale warning codes | sales |
| `EXTR_LookUp` | code tables | |

**Timing.** Values for tax year *Y* are as of January 1 of *Y*−1. They are posted in
July–September of *Y*−1 (the median revalue date for tax year 2027 was 2026-07-28).

**Use groups** (`scripts/prep.py`, from present use, property type and the number of
buildings):

| group | parcels |
|---|---|
| 1-family | 473,639 |
| Townhouse (townhouse plats) | 34,162 |
| 2-4 family | 9,724 |
| Several houses | 6,876 |
| Manufactured | 6,406 |
| Apartments | 7,104 |
| Commercial | 25,004 |
| Vacant residential | 23,003 |
| Vacant other | 4,039 |
| Exempt | 32,235 |

Condominium units are valued at the complex and are left out. The residential tests use
1-family and townhouse.

**Valid sales.** The extract has no qualified flag, so a sale is valid if it meets all of
these:

- price > 0;
- a warranty deed (statutory, special, corporate or plain);
- sale reason "None";
- no sale warning code other than 26 ("improvement characteristics changed since sale").

Code 26 and new construction set `new_bldg`, which takes the sale out of the ratio studies.

**Sales funnel** (the suite's 24-month study):

| step | sales |
|---|---|
| valid sales since 2014 | 288,745 |
| in the 24 months to 2026-12-02 | 30,933 |
| one parcel per excise affidavit | 30,916 |
| improved, price ≥ $30,000 | 30,572 |
| roll still describes what sold | 27,599 |

**Time adjustment.** Prices are moved to each valuation date with a county-wide monthly
SPAR index: the median of price ÷ current value for houses unchanged since 2014
(`tables/price_index_monthly.csv`). A price-per-sqft index was tried first and rejected.
It swings 13% between December and April only because larger, better houses sell in spring.

## Findings

### 1. Level and uniformity: consistent, a little under 0.95, and nearly as good out of sample

**Every year, tested two ways** (`tables/ratio_by_tax_year_in_vs_out.csv`; 1-family and
townhouse, IAAO-trimmed):

- *In-sample:* the 12 months of sales before the valuation date.
- *Out-of-sample:* the 12 months of sales after the values were posted, which the values
  could not have used.

| values as of | in-sample median | in-sample COD | out-of-sample median | out-of-sample COD |
|---|---|---|---|---|
| 2016-01-01 | 0.914 | 7.7 | 0.897 | 10.0 |
| 2018-01-01 | 0.912 | 8.3 | 0.909 | 9.0 |
| 2020-01-01 | 0.884 | 7.1 | 0.884 | 10.2 |
| 2021-01-01 | 0.902 | 7.1 | 0.892 | 10.9 |
| 2022-01-01 | 0.913 | 8.5 | 0.901 | 9.1 |
| 2023-01-01 | 0.882 | 9.1 | 0.865 | 9.4 |
| 2024-01-01 | 0.934 | 7.4 | 0.923 | 9.0 |
| 2025-01-01 | 0.940 | 7.1 | 0.929 | 8.9 |
| 2026-01-01 | 0.934 | 7.0 | 0.945 (Sep–Dec 2026 only) | 10.1 |

Each year has 12,000–24,000 sales; the last out-of-sample window has 2,077.

**What this shows**

- **Level.** Values sit at 88–94% of price every year, and the level holds out of sample. It
  is inside the IAAO range of 0.90–1.10 in most years, but at its lower edge. In-sample, the
  2020 and 2023 values fell just below 0.90. Out of sample, so did the 2016 and 2021 values.
- **Below market on purpose?** Being consistently about 7–10% under market looks deliberate,
  or like a cost-of-sale deduction. Ask the assessor.
- **Uniformity.** COD is 7–9 in-sample and 9–11 out-of-sample. The gap of 1–3 points is what
  a model fitted to its own sales should show. Rochester's equivalent gap was 4.3 against 18.0.
- **Vertical equity.** PRD is 1.00–1.03 and PRB lies within ±0.05 every year.

**The current values** (suite, 24 months to Dec 2026, time-adjusted to 2026-01-01, trimmed):

- 26,703 sales: median 0.923, COD 7.6, PRD 1.009, PRB −0.010 (`tables/ratio_study.csv`).
- Townhouses alone: COD 6.6.
- Across H3 r8 hexes, the median ratio runs from 0.89 to 0.96 (p10–p90), with a weak tilt
  against expensive hexes (Spearman −0.11).

### 2. No copying of prices; sold houses get a value change of their own

![sales chasing](figures/sales_chasing_sold_vs_unsold.png)

**Exact copies.** Values equal to the sale price, rounded to $100, are 0.1–0.8% of in-sample
sales, against 0.0–0.35% out of sample (`tables/sales_chasing_signatures.csv`). This is
nothing like Rochester, where 43% of sales in the window were trended copies of the price.

**A spike at the median.** The share of in-sample ratios within ±1% of the median is 7–9.5%,
against 6–7% out of sample. That is a small excess.

**IAAO sold vs unsold** (`tables/sales_chasing_sold_vs_unsold.csv`). Each year we compare the
change in total value for houses sold in the year before the valuation date with the change
for unsold look-alikes. A look-alike is in the same H3 r8 hex, group, grade, size band and
age band, and did not transfer in two years.

- **The median sold house** moves exactly with its look-alikes; the median difference is 0.0%
  in every year.
- **The mean** is +0.7% to +1.3%.
- **The tail.** 10–16% of sold houses have a change more than 5% away from their look-alikes,
  against 5.5–7% of unsold houses.
- **Direction.** Of those sold houses, 80–88% move towards their sale price, and close a
  median 46–62% of the gap (`tables/sales_chasing_towards_price.csv`).

**Reading.** About one sold house in fifteen gets a value change that an unsold look-alike
would not get, and it moves towards the price. There are two possible causes, and the data
cannot tell them apart:

- **A review prompted by the sale.** The sale leads to a check that finds unrecorded work or
  corrects characteristics. This is legitimate, and King's sales-identification group reviews
  sales.
- **Partial chasing.** The value is moved part of the way to the price.

So this is an upper bound on chasing, and it is small. It accounts for at most the 1–3 point
gap between in-sample and out-of-sample COD. Before anything is said outside the Center,
check which characteristics changed on those parcels (the building file's change dates are
not in the extract) and ask the assessor.

### 3. Vertical equity: compliant now; one regressive year after the 2022 price turn

**IAAO exposure-draft VEI** on the current values: −1.8 with the sale-price proxy, compliant
(`tables/vei_summary.csv`).

**Neighbourhood price-level VEI** is also compliant:

- H3 r7/r8/r9 hexes: −0.2 to 1.3;
- the assessor's 89 areas: 1.4 (trimmed);
- the assessor's 298 sub-areas: 1.2 (`tables/vei_assessor_areas.csv`).

**The exception is the 2023-01-01 values.** Tested on 2022 sales, they are borderline
(`tables/vei_in_vs_out.csv`):

- VEI −9.9, just inside ±10;
- strata medians fall from 0.92 in the cheapest tenth to 0.83 in the dearest.

Expensive houses fell further after the spring 2022 peak, and the values were set after the
fall. That is a timing effect, not a fixed bias: by the 2026 values the gradient is gone
(0.94 to 0.93).

### 4. Horizontal uniformity: location shows up inside building values

(`tables/hus_summary.csv`, `tables/improvement_location_effect_h3r8.csv`)

**Physical clusters.** Improvement $/sqft within clusters of group × grade × stories ×
condition × size × age has a median CHD of 24.6. That compares with 4.5 in Wake, whose building
values come from cost tables, and 30.6 in Rochester. Total value per sqft within H3 r8 ×
group × grade × condition × size × age clusters has a median CHD of 5.1, against 3.2 in Wake.

**Location in buildings.** Adding the H3 r8 hex explains 24% of the within-cell variation in
improvement value per sqft. Hex effects run from 0.65 to 1.63 (p10–p90).

| pilot | share of within-cell building variation explained by hex |
|---|---|
| Rochester | 61% |
| Wake | 12% |
| King | 24% |

So King sits between the other two. MAftM says a building's value should not depend on where
it stands. The roll-only sweep finds the same: King's hex-level elasticity is 1.14 for land and
0.81 for buildings.

### 5. Land: the split is right at each date, but the market's swings land in the buildings

![land vs building](figures/land_vs_building_by_year.png)

**At a point in time the split agrees with the market** (`tables/land_share_strata.csv`,
`tables/land_regression_by_h3r7.csv`):

- **Stratum study.** Within a hex, price/AV is flat across land-share quintiles (b_L/b_I
  1.000, CI ±0.007).
- **No-intercept regression.** County-wide, price on L and I gives b_L 1.091 and b_I 1.083
  (ratio 1.008). The roll's land share of 0.501 matches the market-implied 0.503.
- **Land per unit.** The lot-size elasticity of land value is 0.29.

This is as good as Wake on the static tests.

**Over time it is not** (`tables/land_vs_building_by_year.csv`). We followed the same houses
from year to year: 1-family, built before 2014, not renovated and not transferred since. Their
building values move with the housing market, not with construction costs.

- **Volatility.** The s.d. of yearly log change is:
  - building 0.117;
  - total 0.091;
  - land 0.073;
  - BLS construction-input PPIs 0.045–0.058.

  Building value correlates 0.99 with total value year to year.
- **The 2023-01-01 values.** Building values were cut 17.7% (95.7% of houses cut) while the
  goods PPI rose 5.3%. Land fell 5.5%.
- **The 2026-01-01 values.** Buildings −5.5% (81% cut), land 0.0%; costs rose 2–5%.
- **Over the decade** (Jan 2015 → Jan 2026), building values rose 89% and construction costs
  55–57%. These are the same structures, eleven years older.

MAftM expects the reverse: buildings track replacement cost less depreciation, and land
absorbs the market's moves. Read with the cross-section in §4, it looks as if King values
land with a land model and sets the building as total minus land. If so, the market cycle and
the local market both end up in the building.

**MAftM land absorption** (`tables/land_absorption_h8_*.csv`, `results.json` → land_absorption).
Same design as Rochester:

- **Areas.** H3 r8 hexes with ≥25 sales in each 24-month period and ≥25 unchanged, unsold
  houses.
- **Market side (LPI).** Time-adjusted price per sqft.
- **Cost side (LCI).** BLS PPI.

| | Jan 2019 → Jan 2023 | Jan 2022 → Jan 2026 |
|---|---|---|
| areas / unsold houses | 492 / 141,568 | 282 / 100,531 |
| market LPI (median) | 1.37 | 0.97 |
| assessed total ATI / building ACI | 1.30 / 1.14 | 1.02 / 0.81 |
| RACI (buildings' share of the assessed change) | 0.45 | not meaningful (ATI ≈ 1) |
| RMCI (cost-justified share), goods / services PPI | 1.03 / 0.72 | negative (market fell, costs rose) |
| areas with RACI > RMCI, goods / services | 26% / 40% | – |
| s.d. of log change across areas: ATI / ACI | 0.095 / 0.268 | 0.040 / 0.321 |
| slope of log ACI on log LPI across areas | 1.57 | −0.51 |

**What the absorption study shows**

- **2019–2023 on average.** King gave buildings less of the increase than costs justify, so
  land absorbed more than enough. This is the opposite of Rochester, where 83–88% of areas had
  RACI > RMCI.
- **Across areas.** The building change varies almost three times as much as the total change
  (s.d. 0.27 against 0.095), and it rises with the local market (slope 1.57).

  For comparison, the building and total changes vary about equally in Rochester (0.13 and
  0.13) and in Wake (0.07 and 0.04).
- **2022–2026.** With a flat market, the shares are undefined. Assessed building values fell
  19% while costs rose 6–11% and land values rose.
- **Verdict.** On MAftM's land-absorption test, King's buildings are where the market's noise
  goes. That holds both between places and between years.

**Vacant residential land** (333 sales): median 1.02 untrimmed and 0.97 trimmed, with COD 31
trimmed (`tables/vacant_land_ratio_study.csv`). The level is right; uniformity is poor, as
usual for land sales.

## What this means for the scorecard

**Where King is best practice**

- Annual values with a level that holds out of sample.
- COD under 10 in- and out-of-sample.
- No price copying.
- A land/building split that is right at each date.
- Publication of the full value history and the sale warning codes that make all of this
  testable.

**Where King falls short of MAftM.** Building values behave as a residual:

- they carry location (24% of within-cell variation);
- they carry the market cycle (more volatile than land and total value);
- they rose faster than construction costs over a decade.

Over the cycle, land is under-credited when prices rise and over-credited when they fall.

Under the scorecard's roll-only signal King is "land carries location", and that holds in the
cross-section. The pilot shows the signal cannot see dynamics.

**Caveat (also in `../../scorecard/README.md`).** These are findings for the Center to check
with the assessor before naming King either way outside it.

## Tests not run

| test | why |
|---|---|
| Frontage and depth | no frontage in the extracts |
| Condominiums | condo unit values are in a separate extract and have no land |
| Commercial and apartments | few valid sales; the income approach is out of scope |
| Characteristic changes behind the sold-house value changes (§2) | the building file has no change history |
| Local construction cost index | none public for King; the national BLS PPI is used, so the LCI is the same in every area |

## Reproduce

The commands below run from `research/land-valuation/`, with `$S` a scratch directory and
`$FRED` holding `WPUIP2311001.csv` and `WPUIP2311102.csv` from FRED.

```bash
python pilots/king/scripts/fetch.py $S/raw
```

```bash
python pilots/king/scripts/prep_history.py $S/raw $S/frames
```

```bash
python pilots/king/scripts/locations.py $S/frames
```

```bash
python pilots/king/scripts/prep.py $S/raw $S/frames
```

```bash
python pilots/king/scripts/analyze.py $S/frames $FRED pilots/king
```

```bash
python pilots/king/scripts/figures.py pilots/king
```

Run times:

- `prep_history.py` streams the 3.4 GB value history in about 4 minutes.
- `analyze.py` takes about 8 minutes and caches the suite's frames in `$S/frames/suite_ctx.pkl`.
