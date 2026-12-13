# Notes for *Mass Appraisal for the Masses*: what the pilots taught us

*Internal notes for the handbook's author, December 2026.* These come from running the
handbook's tests on real rolls: Rochester, NY (`pilots/rochester/`) and Wake County, NC
(`pilots/wake/`). The test code is shared in `suite/`. Each note gives what we saw, then a
suggested change to the text. Page references are to the Google Docs PDF draft.

## 1. Sales chasing: give readers a test, not just a warning

**What the handbook says.** It explains why chasing is bad (pp. 3–5). It says that
"unnaturally low COD's are often a sign of sales chasing", and that both tests at once (ratio
study plus HUS) are hard to cheat. It gives no way to *detect* chasing from a roll.

**What we found.** In Rochester the 2024 reassessment set many recently sold homes to
their sale price, trended by a fixed factor. The factor falls 2.5% a quarter (1/120 a month)
back from July 2023. Several things make this visible:

- 35% of sales from July 2021 to November 2023 have an AV within $100 of
  `round(price × factor, -2)`. Outside that window the share is near zero.
- The roll's COD on those sales is 15.2, which looks acceptable.
- The chased homes sit 4.4% above unsold look-alikes in the same HUS cluster.

No ratio study that uses those sales could have caught it, because those sales *are* the
values.

**Suggested text.** Add a short "How to test for chasing" box with three checks, cheapest
first:

1. **Exact copies.** What share of sales have AV equal to the price, or to the price times a
   simple time factor, after rounding? Plot that share by sale month. A plateau inside the
   reassessment's sales window is the signature.
2. **Spike at 1.00.** Plot a histogram of ratios divided by their median. Chasing leaves a
   spike; honest models leave a smooth hump. Compare it with sales *after* the valuation date,
   which nobody could have copied.
3. **Sold vs unsold (IAAO).** Compare the change in value across the reappraisal for parcels
   that sold before it against unsold look-alikes in the same cluster. **Compare the spread,
   not just the median.**
   - In Rochester, with the state-filed 2023 and 2024 rolls, chased parcels rose only 0.8%
     more than look-alikes at the median.
   - But their interquartile range of change was 24 points against 15.
   - Copying a market price leaves the level roughly right and makes the values noisier. A
     median-only check would have cleared a roll where a third of window sales were copied.

Wake County is the contrast case. Its in-sample COD is low: 5.1 trimmed, against 7.1 on
later sales. But exact copies are 0.3%, and sold parcels moved only +0.5% more than unsold
look-alikes. That is ordinary model fit, not chasing. So a low COD alone is a prompt to run
these checks, not a verdict, and the text should say so.

## 2. Vertical equity: pair the neighbourhood stratum study with VEI

**What the handbook says.** It recommends the stratum ratio study by sale-price decile
(p. 26) and mentions IAAO's proposed VEI. The neighbourhood version is the stratum study by
neighbourhood median price.

**What we found.**

- **The two sortings answer different questions.** Sorting by the sale's own price mixes
  real regressivity with the regressivity bias from price noise. Sorting by the
  *neighbourhood's* median price is nearly free of that bias, because a sale's stratum is set
  by its neighbours.
  - In Rochester the cheapest houses are assessed highest: VEI −27, Regressivity, untrimmed.
  - But the *richest neighbourhoods* are also assessed highest: neighbourhood VEI +6.7, and
    0.90 against 0.74–0.79 in our hex strata.
  - That is two different problems, and neither statistic alone shows both.
- **Wake shows the time dimension the handbook describes under "infrequent valuations".**
  - On the sales the 2024 values were built from, every vertical test is flat: VEI −0.6,
    neighbourhood VEI +1.0, Compliant.
  - On sales from two years later, the richest neighbourhood decile is at 0.91 and the
    cheapest at 1.00. Neighbourhood regressivity has appeared because the market moved.
  - The handbook's causal story is right. It would be stronger with a worked example like
    this one: same roll, same method, compliant at the valuation date, regressive two years on.

**Suggested text.** Recommend running three studies together:

- the price-decile stratum study;
- the neighbourhood-median-price stratum study;
- VEI (IAAO 2025 exposure draft, which now has a worked example we reproduce exactly).

Show them side by side, and explain that they separate house-level from neighbourhood-level
inequity.

## 3. Trimming can flip the verdict: report both, always

The handbook already recommends doing both trimmed and untrimmed studies (p. 13). The pilots
show why it matters so much for vertical equity:

- **Rochester 1–3 family VEI:** −27.1 untrimmed (Regressivity) against −5.7 after the IAAO
  1.5×IQR trim (Compliant).
- **Wake neighbourhood VEI:** −10.7 untrimmed (Regressivity) against −8.9 trimmed
  (Compliant).

The trim removes exactly the low-price, high-ratio sales that drive regressivity findings.
Consider promoting the recommendation from "my personal recommendation" to a rule for
vertical-equity reporting.

## 4. VEI details worth stating precisely

If the handbook describes VEI, these details matter, and openratiostudy.com currently differs
on two of them (the Center has been told).

- **Groups:** 2, 4 or 10 groups for N ≤ 50, ≤ 500 or > 500 sales.
- **Proxy:** 0.5 × sale price + 0.5 × AV / median ratio.
- **Group boundaries:** `ceil(N·k/G)`, as in ED1 Appendix F.
- **Confidence intervals:** 90% median CIs by the rank formula.
- **VEI:** 100 × (last − first) / median.
- **Significance uses the *inner* gap between the end groups' CIs.** That is the lower CI
  of the group with the higher median minus the upper CI of the group with the lower median.
  The result is significant only if that gap is above 10 and the CIs don't overlap. Using the
  outer gap when VEI is negative flips Rochester's untrimmed 2-family result from
  Inconclusive to Regressivity.

## 5. Horizontal uniformity: run the improvement HUS twice

Run the improvement HUS with physical traits only, as the handbook specifies, and again with
location added. The gap between the two is a sales-free measure of location leaking into
building values. That matters because the handbook's own principle is that building value
should not vary by place.

| | physical only | with location | location explains |
|---|---|---|---|
| Rochester (median improvement CHD) | 30.6 | 10.6 | 61% of within-cell variance |
| Wake | 4.5 | 2.3 | 12% |

This works in non-disclosure states too. It needs only the roll and building attributes.

**Neutral grids.** The handbook's footnote on neutral grids (p. 22) works well in practice
with H3 hexagons at resolutions 7, 8 and 9. We used them for land clusters, place-level
ratio maps and neighbourhood strata.

## 6. Land tests: what worked, and what needs roll vintages

- **Land-share stratum study.** Compare price/AV by land-share quintile within place, and
  fit the slope b_L/b_I. It is cheap and telling. Rochester's land is under-valued relative
  to buildings (b_L/b_I = 3.1 within place; roll land share 8% against about 23% implied by
  sales).
  - **Practical note for the text:** normalise within place only where a place has 15 or
    more sales. With one or two sales, the ratio to the place median is 1.0 by
    construction, which silently flattens the study. We hit this in Wake and fixed it in
    the suite.
- **No-intercept regression price ~ L + I by area.** This reproduces the land-share story
  area by area. Use HC1 errors and at least 60 sales per area.
- **Vacant-land ratio study.** Watch new construction. In Wake, "vacant" parcels that sold
  as finished houses (the building wasn't on the roll yet) pulled the vacant-land median down
  to 0.46. Excluding them gives 0.76 (0.74 trimmed), still well below improved property at
  0.97.
- **Land absorption study (p. 52).** This needs roll vintages, so most jurisdictions can't
  run it from one roll.
  - Wake publishes final rolls from before each reappraisal, so it can be run there; see the
    Wake pilot.
  - The procedure needs a local construction cost index (LCI) that most researchers won't
    have. Suggest a fallback: use the assessor's own county-wide change in improvement value
    per square foot on unchanged houses as the LCI, on the handbook's principle that
    construction costs barely vary within a county.
  - Then compare RACI with RMCI area by area.
  - **Caution from Rochester:** the fallback is circular wherever location has leaked into
    building values, which is the very fault the test is meant to catch. In Rochester the
    assessor's own building change (+73%, 2019→2023) gives "buildings over-credited" in 36% of
    areas. National producer price indexes for construction inputs (BLS via FRED: goods +35%,
    services +27%) give 83–88%. Suggest the handbook prefer any external cost series, even a
    national one, and use the assessor's own figure only as a sensitivity check.
  - Pick unsold parcels for the assessor side. Where sales were chased, sold parcels' values
    are their prices, and they would pull ACI and ATI toward the market by construction.
  - **The study needs a rising market.** RACI = (ACI−1)/(ATI−1) and RMCI = (LCI−1)/(LPI−1)
    blow up when ATI or LPI is near 1. In King County, Jan 2022 → Jan 2026, the market was
    flat (LPI 0.97) and the ratios are meaningless. Suggest the text say so and fall back to
    the year-on-year test below.
- **A test the handbook could add: land and building value change year by year.**
  - Where a value history exists, follow the same unchanged, unsold houses across valuation
    dates. Compare the median change in land, building and total value with a construction
    cost index.
  - On MAftM's principle, buildings track cost less depreciation, and land takes the market's
    swings.
  - King County, Jan 2015 → Jan 2026:
    - Building values were the most volatile part (s.d. of yearly log change 0.117, against
      0.073 for land and 0.05 for costs).
    - Buildings were cut 17.7% in one year while costs rose 5%.
    - Over the period, buildings rose 89% against 55–57% for costs, on houses eleven years
      older.
  - At each date the split still passed the land-share stratum test (b_L/b_I = 1.000). So the
    cross-section tests cannot catch a building that is set as total minus land. The handbook
    should pair them with this dynamic test.
  - The cross-area version is in the absorption tables. In King, the building change varies
    across areas almost three times as much as the total change (s.d. of log 0.27 against
    0.095). In Rochester the two are equal, and in Wake they are 0.07 against 0.04.
- **Time adjustment: prefer a SPAR index to price per square foot.** In King, a monthly
  price-per-sqft index swings 13% between December and April, because better houses sell in
  spring. The ratios themselves swing about 5%. A monthly median of price ÷ a fixed roll's
  value, on houses unchanged over the period, holds quality fixed.

## 7. Earlier fixes, carried over from the brief

- **Outlier trimming.** Cite the IAAO 1.5×IQR rule (Standard on Ratio Studies) where the
  handbook describes interquartile trimming.
- **Land-to-assessment ratio (LAR).** Present it as a diagnostic of the land/building
  split, not a target.
- **Land-share stratum study.** Add it to the land-test catalogue. It is the cheapest land
  test that uses sales.
- **Income approach.** State value = NOI ÷ cap rate explicitly where the income approach is
  introduced.

## 8. Practical lessons for anyone running the suite

- **Time-adjust before testing vertical equity.** Neighbourhoods whose sales cluster early or
  late can fake a slope. Check that the timing of sales doesn't vary with neighbourhood price
  (Spearman of median days-since-sale against neighbourhood price: −0.01 in Rochester).
- **Restrict to sales whose roll record still describes what sold.** Wake's qualified-sales
  file records the AV at sale and the current AV. 19% of sales fail that check because the
  building was finished, added to, or not yet listed.
- **Prefer the county's qualified-sales file to the parcel layer's "last sale" field.** It
  covers every qualified sale, not only each parcel's latest, and it flags package against
  land sales.
