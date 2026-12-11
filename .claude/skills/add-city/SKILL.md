---
name: add-city
description: >-
  Use when adding a new city/jurisdiction to CivicMapper (the geovizwiz-sb repo), AND when
  revisiting an existing one (new tax year, data fix, re-running its ETL, adding an
  overlapping county/district) — parcel ETL, county bakes, PMTiles bake, surface parking,
  and frontend registration. Section 0 decides whether the work goes through the county
  model (docs/county-primitive.md). This captures
  the hard-won gotchas that are NOT in docs/add-city-playbook.md (the step-by-step
  procedure). Read both. Especially relevant for US county/appraisal-district parcel
  data, Texas SPTB cities, and anything involving dollar-value joins, H3 hex tiles,
  or the parquets-dev blob.
---

# Adding a City to CivicMapper — Lessons & Gotchas

`docs/add-city-playbook.md` is the canonical procedure. This file is the field notes:
the non-obvious things that cost real time. Pair them. Recent worked examples to copy:
`data/jurisidictions/run_dallas.py`, `run_sanantonio.py`, `run_bcs.py`.

## 0. County first: new places, and legacy cities when you revisit them

CivicMapper's data primitive is the **county** (or county-equivalent), not the city
(`docs/county-primitive.md`). Cities, counties and districts are cheap **views** over a
**county bake**. Most of the ~70 existing cities are still *legacy* single-city builds. They
keep working indefinitely, and **we migrate them one at a time, only when someone touches
them**. Never migrate cities you were not asked to work on.

**Is this work a migration trigger?**

| Trigger: migrate this city now | Not a trigger: leave it legacy |
|---|---|
| Re-running the city's ETL for new data (new tax year or roll) | Bulk re-bakes for tooling changes (`rebake_pmtiles_cities.py`, version bumps) |
| Fixing its parcel data or changing its sources | Frontend-only edits, dictionary or label tweaks, `cities/<key>.json` config changes |
| Adding a county, district or city that overlaps it | |
| It spans counties and needs any data fix | Places listed as "stay legacy" in docs/county-primitive.md's overlap register |

**A new place is always county-first:** add its county or counties to
`data/jurisidictions/county_registry.py`, not a new `run_<city>.py`.

**Outside the US the "county" is the municipality** (docs/county-primitive.md, "Outside the
US"; pilot: Oslo, `no-0301` / bake `oslometro` / view `v-oslo`). Id `<iso3166-1>-<unit code>`,
boundaries from a `regions_intl.PROVIDERS` entry (add one for a new country: Kartverket-style
national municipality file), `region_fields=("county",)` plus local layers, and the bake's
`country` / `combined_value_only` drive currency, metric units and value wording. Write the
bake's dictionary by hand (the generated one has US labels). A country with no provider yet
(Estonia, Denmark) needs the provider before its city can migrate.

**Migrating a legacy city: the steps.** One city per PR; the legacy flip goes in a later PR.
1. **Which counties:** the city's TIGER place polygon ∩ counties
   (`region_tagging.region_polygons`). Note any sliver counties you'll leave out; the app shows
   them as "partly loaded".
2. **Which bake:**
   - Use the metro bake the counties belong to: `county_registry.BAKES`, where
     `bake_for_county()` enforces one bake per county.
   - Otherwise create a metro bake. Never put a city's counties in two bakes.
3. **Sources:** add `County(...)` entries.
   - Reuse the city's existing row module where possible: most take any boundary, so pass the
     county polygon. Watch for city-only assumptions, e.g. city taxable value or city codes.
   - Manual downloads go to the private `civicmapper-raw-sources` container under
     `<iso3166-1>/<iso3166-2>/<fips>-<name>/<year>/`, with the files named as the assessor
     published them (`Source.raw_files`).
4. **Build:** `python build_county.py <fips…>`, then
   `python bake_cluster.py <bake> --mark-parking-lots --parking --tiles --version <v> --parking-version <v>`,
   after running `parking_lot_extraction.py --overture-only --file <county parquet>` per county.
5. **View:** `viz/src/cities/v-<key>.json` with `bake`, `focus`, `kind` and `stage: "dev"`.
6. **Parity:** `compare_view_to_legacy.py <bake> jurisdiction=<Name> <legacy parquet>`.
   - Targets: headline metrics within 1% and every category within 3%.
   - A larger gap must be explained to the parcel, e.g. a left-out edge county. Investigate it,
     don't round it away: parity caught three real regressions in the DFW bake.
7. **Upload and PR:** upload the bake files to `parquets-dev` (new files; replacing one needs
   a version bump), then a PR into `develop` with the parity table.
8. **Flip (later, separate PR):** the deprecation plan in docs/county-primitive.md.

Record the migration in the overlap register (docs/county-primitive.md) when a city moves.

## 1. Data sourcing

- **Appraisal-district / county GIS hosts are frequently firewalled from this
  environment** (seen: `maps.bexar.org`, `maps.bcad.org`, `gis.lojic.org` — DNS resolves
  but TCP times out, from both Python `requests` AND WebFetch). Don't fight it. **Find a
  hosted ArcGIS Online mirror** on `services*.arcgis.com` via the AGOL search API:
  `https://www.arcgis.com/sharing/rest/search?q=<county> parcels&f=json`. One publisher
  org often hosts many counties (e.g. `82iS1Pc7dgs3LFZv` hosts both Bexar and Brazos
  "<county> parcels" layers with the same schema).
- **Always probe endpoints live before writing the ETL.** Web-search/WebFetch summaries of
  layer fields are routinely wrong or incomplete — the WebFetch summary of DallasTaxParcels
  missed `SPTBCODE`, `TOTEXEMPT`, `Website`, etc. A 10-line `requests` probe (layer `?f=json`
  for fields, `returnCountOnly`, a 3-row sample, distinct values of the class field) saves
  an entire wrong ETL.
- **Geometry and dollar values are usually in different places.** Three patterns seen:
  - *One-stop* (best): hosted layer has geometry + `LAND_VALUE/IMP_VALUE/MKT_VALUE` + state
    class + area (San Antonio `Bexar_parcels_all`, Bryan/CS `Brazos_County_Parcels`). Fully
    automated, no download.
  - *Geometry + separate appraisal export*: GIS layer has class/owner/area but no values;
    values come from a manually-downloaded appraisal roll joined on account id (Dallas DCAD
    zip, Austin TCAD `PROP.TXT`). Mirror the manual-download header comment in run_austin.py.
  - *Values not in open data at all*: Kentucky PVAs (Louisville) — the public parcel layer
    has zero value fields and values need a PVA records request. **Surface this to the user
    as a blocker; don't scrape.** (See memory: louisville-blocked-on-pva-values.)
- **A county layer with an EMPTY land field is not a dead end — check the STATE's parcel
  layer.** Lincoln NE's TaxParcels has `LNDVALUE` NULL on all 122k rows, but Nebraska's OCIO
  publishes a statewide parcel layer built from every county's CAMA export
  (`giscat.ne.gov/enterprise/rest/services/StatewideParcelsExternal/FeatureServer/0`, keyed by
  `County_ID` FIPS) with Land/Improvements/Ag-land values. Other states have the same thing
  (MassGIS L3, UGRC LIR — but see Provo for LIR's gaps; Salt Lake County's LIR sheet is complete, see `saltlake_county.py`). Verify its roll YEAR against one
  assessor value-history page; Nebraska's was a year behind the county's own total. And a state
  "Ownership_Type = Exempt" can mean ANY exemption, incl. the partial homestead exemption —
  never use it as a full-exemption flag without checking (see `run_lincoln.py`).
- **Owner fields: request freely, never publish.** Owner names/mailing addresses are public
  record, so it's fine to pull them (e.g. for an owner-keyword exemption heuristic). What
  must never happen is shipping them: `publish_guard.strip_pii` drops owner/taxpayer/mailing/
  grantee columns in `bake_cluster.py` and `parquet_to_pmtiles.py`, and every legacy
  `run_<city>.py` calls it before writing its canonical parquet. Keep that call in any new
  script. (Older scripts' "owner fields are never requested" comments are a stricter past
  rule, not a requirement.)
- **Pull geometry with `f=geojson`** (clean CRS + multipolygon/holes) paginated at 2000/page,
  retry per page, and **cache to `<city>-<state>-geometry.parquet`** so re-runs skip the
  multi-minute download.

## 2. The dedup N× value-inflation bug (the expensive one)

A single appraisal account is often split into **many GIS polygons** (corridors, multi-part
parcels — the UP railroad in Dallas was 52). A left join broadcasts the account's single
value onto every polygon. If dedup then **sums** the value across an account's rows, you get
**polygon-count × the real value** (Dallas railroad showed $4.30B = 52 × $82.7M). It hit 249
Dallas accounts. Symptom: a few parcels with absurd values/$-per-sqft.

**Rule for the group-by-account dedup:**
- value columns (`tot_appr_val`, `land_val`, `bld_val`) → **`first`** (account-level, broadcast
  identically — never sum).
- per-polygon GIS area → **`sum`**; reported account-level area → **`first`**.
- geometry → `unary_union`.

### 2a. The fragment twin: `drop_duplicates` on GEOMETRY (Chicago, 2026-10, issue #22)

The mirror image of §2, and just as visible. The geometry layer stores one PIN as several
rows, here pieces of one parcel split by a rail line or road. The script collapses them with
`drop_duplicates(pin)`, or keeps the largest piece, so **the PIN's whole value lands on one
fragment** and the rest of the footprint isn't drawn. Chicago PIN 25-13-400-008: a 64-acre
piece plus a 1.3-acre triangle. The $8M went on the triangle, giving **$145/sqft against $4
next door** (reported by a Cook County Assessor's Office GIS analyst). Citywide, 4,092 PINs
were affected, 3,810 acres were missing, and 245 parcels' $/sqft fell more than 10× after
the fix. A sort before `drop_duplicates` doesn't help, because the pieces often tie on the
sort key (here both had `pinu=0`), so the piece that survives is arbitrary.

**Rule:** the geometry footprint must exist at the **same grain as the value it is divided
by**. If values are aggregated to a key, `unary_union` every geometry row with that key
before computing area. **Never use `drop_duplicates`, `keep="first"` or keep-largest on
geometry rows.** Keep-largest is less wrong but still loses area. (Unioning overlapping
duplicates is harmless: they add no area.)

**Sum vs. first: decide by what is duplicated, not by habit.**
- Several *value records* with distinct values for one footprint (condo units, Chicago's
  per-unit 14-digit PINs rolling up to the 10-digit PIN) → **sum** the values.
- One account's value broadcast to several *polygons* (multi-part parcels) → **first**, as in §2.
- Check before choosing: `df.groupby(key)[value].nunique().gt(1).sum()`. 0 means it's a
  broadcast, so take first; summing would multiply the value.

**Preflight on the RAW geometry (log it on every run):**
```python
d = raw[raw[key].duplicated(keep=False)]
print("keys with >1 geometry row:", d[key].nunique())   # nonzero -> you must union
```
**Post-flight on the FINAL output:** `final[key].duplicated().sum() == 0`, and the land total
per unique account must equal the roll's land total for the same accounts. A gap in either
direction means fragment or broadcast.

The 2026-10 repo audit also found this bug class in **Baltimore**. Fixed 2026-10-02: 993
BLOCKLOTs were broadcast across 2–6 rows each. The shipped file put the full value on every
piece (~$132M land double-counted), and the script would have summed it instead. Removing the
duplicates also cleared Baltimore's only two `likely_remnant` slivers. Both were stray pieces of
multi-polygon lots, meaning **the remnant filter was masking this bug**. `run_baltimore.py`
asserts that values are identical across a key's rows before taking `first`, which is the
pattern to copy. **Austin** was fixed the same day. `run_austin.py` left-joined the one PROP.TXT row
onto every taxmaps piece and then SUMMED it: 177 accounts, $389M land / $1.02B market
overstated (PROP_ID 197006 showed $2,400/sqft). The TCAD export is a manual Cloudflare-gated
download and wasn't on disk, so the shipped parquet was corrected in place by dividing by N.
N = the account's pieces inside the city. Every value divided by N exactly, and value/N matched
the taxmaps layer's own `market_value` (median ratio 1.00, vs 2.00/3.00 before). **Trick worth
reusing:** values summed N× from whole-dollar rolls are exactly divisible by N, and the
taxmaps/ArcGIS layer often carries its own value fields to check against. Still open:
**Charlottesville** (`run_charlottesville.py:270` keeps one piece; 5 IDs).

## 3. Sliver remnants → meaningless $/sqft spikes

Tiny fragment polygons (<500 sqft) carry a real account value → astronomical $/sqft. Flag
them in the ETL: `likely_remnant = (land_area_sqft < 500)`. Two-layer fix:
- **Detail layer**: frontend `hideRemnants: true` in `cities.ts` filters `likely_remnant != 1`
  (centralized in `setParcelLayerFilter`, no re-bake needed).
- **Hex layer**: bake with `--drop-remnants` so the H3 aggregate drops them too. **This needs
  a re-bake.** The detail-layer filter alone does NOT clean the hexes.
- **Check the roll's own acreage against the polygon** (learned on Hartford region and
  Albuquerque, 2026-12). Where the roll states an area (CT `Land_Acres`, Bernalillo
  `LEGALDESC` "CONT 72.4647 AC"), a record at >= 20x its polygon is sitting on the wrong
  shape. First look for its real lot: CT ships some lots as bare polygons (no attributes)
  with the record on a building footprint inside — move it there when the Parcel_ID matches
  or the acreage fits within 0.8-1.25x (`run_hartfordmetro.py` `_home_on_lots`). If no lot
  exists, flag `likely_remnant`. Watch for acreages with no decimal point ("CONT 0616 ACRES"
  = 0.0616 ac); only trust ones with a decimal.
- **A citywide average will hide local hex spikes.** When a user says they see distortion in
  the hexes, believe them — a single high-$/sqft sliver in a small/sparse hex dominates that
  hex's area-weighted value even though it's invisible in the citywide mean.

> **DEFERRED / future UX idea (flagged 2026-07-20, not yet scheduled — do not build without
> asking):** Right now the only tools for implausible assessor records are *hide* (remnant
> filter / `hideRemnants`) and *flag as erroneous* (the `gp-error` layer, driven by
> `REALLANDVA <= 0`). Both are blunt: they suppress or red-outline, but never *explain*. We
> should add a UX affordance that surfaces "anomalous" assessments to the user rather than
> silently dropping them — e.g. an "anomalies" toggle/panel, a popup annotation ("tiny parcel
> carrying a large value — $/sqft unreliable"), or a per-parcel confidence badge. Motivating
> case: Hartford's `0 OLIVE ST` stub — a genuine assessor record of a ~305 sqft fragment
> carrying $360,400 land value ($1,180/sqft vs a ~$2/sqft industrial block), i.e. value that
> economically belongs to a ~3–4 acre holding but is attached to a sliver polygon. Not a bug on
> our side (both the city GIS `TotAcreage` and CT CAMA `Land_Acres` agree it's ~305 sqft), so
> "fix the area" isn't an option — the honest move is to *communicate* the anomaly. Scope this
> as an app-wide feature (condos with `land_value=0` are the same class of problem), not per-city.

## 4. City-limits clipping

- **Clip on the authoritative boundary** (centroid-within), not on a situs-city or owner field.
  `addr_city`/mailing city is the OWNER's address and is unreliable for jurisdiction.
- **Multi-city units**: union the boundaries (Bryan/College Station = `ID IN (...)` → `unary_union`,
  one city entry covering both, parcels in either included).
- **Multi-county cities**: the city may span counties but appraisal data is per-county
  (City of Dallas spans 5 counties; DCAD only covers Dallas County → keep the Dallas-County
  portion, document the dropped slivers).

## 5. Classification

- **Texas SPTB state codes are statewide**, so one `categorize()` (prefix-based: A=SF, B=MF,
  C=vacant, D/E=ag, F1=commercial/F2=industrial, G=mineral, J=utility, L/M/N/O/S=personal,
  X=exempt) works for every TX city — copy it from run_dallas/run_sanantonio/run_bcs.
- **Non-Texas needs its own scheme.** Don't assume. Louisville/Jefferson KY uses
  `ClassGroup`/`PropClass` codes, not SPTB.
- **Exemptions**: prefer an authoritative flag (DCAD `TOTAL_EXEMPTION`, BCAD `Exemptions`
  starting `EX-`). Where there's no flag, fall back to state-class `X*` + an owner-keyword
  heuristic (city/county/state/ISD/university). Exclude `Utility`, `Mineral`, and
  `Personal Property/Inventory` categories from the shipped set.
- **Some assessors APPRAISE exempt property too** (St. Louis County MO: Washington University
  and the county government center carry full appraised + assessed values, coded "Commercial").
  A class/land-use exempt test leaves them in. Look for a separate tax-status code — St. Louis
  County's is `TAXCODE` (A = taxable, everything else an exemption type; lookup table item
  `d71ee5cf9cef4137b9781042abae20a9`). See `run_stlouis.py`.

## 6. Condos & multi-record parcels (a documented trap)

Condos are the classic parcel-data landmine — see `docs/add-city-playbook.md` §5 and the
"Fort Collins lesson". Failure modes:
- Per-unit tax records **stacked on one footprint** (N overlapping parcels at one spot).
- Condo units sitting on a **shared ground / common-area parcel** that a naive exempt filter
  strips out → unit parcels "floating above missing land in 3D."

Handling already in the repo:
- `run_fort_collins.py` — the sophisticated version: common-area/association detection,
  `CONDO_PARENT_MIN_RATIO`, condo-category merge. Copy from here for condo-heavy assessor feeds.
- Account dedup reference: the `ndup` block in `run_seattle.py` / `run_duluth.py`
  (first-value, union-geometry), or `run_baltimore.py` §3, which also asserts the broadcast first (see §2a).

**Account-level dedup alone does NOT handle condos** — condo units have *separate* accounts,
so `groupby(account)` won't merge them. Whether you need explicit condo logic depends on the
source: **diagnose it.** Count parcels sharing a footprint/centroid in the output:
```python
c = g.geometry.representative_point()
vc = (c.x.round(5).astype(str)+","+c.y.round(5).astype(str)).value_counts()
print("stacked clusters:", int((vc>1).sum()), "max stack:", int(vc.max()))
```
The hosted StratMap/PACS layers used for Dallas/San Antonio/Bryan-CS return **one footprint per
condo building** (verified: ~0 stacked clusters), so no condo collapse was needed. County
assessor feeds with true per-unit polygons (Fort Collins-style) WILL stack and need collapsing.
When you do collapse, **preserve common-area/parent parcels through the exempt filter first**,
then merge — drop leftover exempt parcels only after the ground parcel is formed.

### 6a. Smoke alarms: signals parcels are NOT properly treated (learned on Olympia, 2026-06)

These are the tells that a feed maps units as placeholder stubs and you have NOT merged them.
**Run these on the FINAL parquet before baking/uploading.** Any trip ⇒ stop and treat condos.
The reference implementation that handles every item below is
[run_olympia.py](data/jurisidictions/run_olympia.py) (Thurston County) — copy its
common-area capture + stub-merge block for any condo/suite/mobile-home-heavy assessor feed.

1. **Thin tall "pencils/slivers" in the 3D view** — the #1 visual tell. A tiny footprint with a
   real value extrudes into a needle. = unit placeholders (condos, office/retail/medical suites,
   mobile homes) mapped as ~100–400 sqft stub squares.
2. **`land_value_per_sqft` max/p99 wildly above neighbors** — compare to nearby *non-stub* parcels.
   Real Olympia downtown land was $40–164/sqft; stubs computed to $900–14,750/sqft. A 5–50× gap ⇒
   the area denominator is a stub footprint, not real land. ALWAYS calibrate against neighbors.
3. **Many sub-1000 sqft footprints carrying value** — `(geom_sqft < 1000) & (value > 0)`. Real lots
   jump to >2000 sqft; a spike at a fixed tiny size (100/168/224/400 sqft) is generated placeholders.
   A *fixed* size threshold misses the larger placeholder sizes — key off **effective land area**.
4. **Stated area (`TOTAL_ACRES`) == 0, or a tiny share, on valued parcels** — units carry value but
   little/no land; real parcels always carry a real stated acreage.
5. **Interior rings (holes) in a parcel polygon** — the assessor's common-area polygon is the
   development land with each unit footprint *punched out*. Merging onto it inherits the holes.
6. **A development rendering as several adjacent pencils** — perimeter-arranged units fragmented by
   a too-small clustering buffer (Black Lake's 13 units span 67×71 m; a 10 m buffer split them 3 ways).
7. **A short numeric `PARCEL_NO` parcel with NULL attributes** under/among a stub cluster — that IS
   the development's common-area LAND parcel (its number is the plat root the units share).

Diagnostic to drop into the ETL (projected CRS, e.g. the city's UTM zone):
```python
gp = final.to_crs(utm_epsg); a = gp.geometry.area * 10.7639          # footprint sqft
lv = pd.to_numeric(final["land_value"], errors="coerce") / final["land_area_sqft"]
print("footprint sqft p1/p5/p10:", [round(a.quantile(q)) for q in (.01,.05,.10)])
print("sub-500 / sub-1000 sqft:", int((a<500).sum()), int((a<1000).sum()))
print("land $/sqft p50/p99/max:", round(lv.median()), round(lv.quantile(.99)), round(lv.max()))
holes = final.geometry.apply(lambda g: 0 if g is None else
    sum(len(p.interiors) for p in (g.geoms if g.geom_type=="MultiPolygon" else [g])))
print("parcels with holes:", int((holes>0).sum()))
```

### 6b. The fix — merge units DOWN onto their real land parcel (gets condos right first try)

The structure: a feed maps each unit as a tiny stub carrying value; the development's **real land is
a separate parcel** — usually a **common-area parcel** (true footprint, NULL assessor attributes,
`PARCEL_NO` = the plat root that *prefixes* its units, e.g. units `35340000800` → common `3534`),
sometimes a **valued parent** with units carved out as holes (those holes are legit — real fee-simple
lots like townhomes — do NOT fill them).

1. **Capture common-area land parcels FIRST** (before any active/STATUS or exempt filter drops them):
   short numeric `PARCEL_NO` + null PROP_TYPE + null value; dissolve multi-polygon plats by number.
2. **Detect unit stubs**: `geom_sqft < 1000` AND (the account **prefix-matches a common plat** OR
   (it has a building AND **effective land area** < ~3000 sqft)). Effective land = stated acreage if
   present else geom — this is what inflates $/sqft, so it catches every placeholder size, zero-share
   AND small-share units; the plat-membership test additionally catches vacant units (no building) and
   units whose stated share exceeds the size cap.
3. **Split**: `land_value > 0` → MERGE; `land_value == 0` → DROP (mobile homes / personal property on
   leased land — the park land, e.g. Thurston `PROP_TYPE='PRK'`, is its own real parcel; don't confuse
   `PRK`=park with parking).
4. **Merge each development DOWN onto its common-area parcel** (longest `PARCEL_NO`-prefix match): sum
   land+building value onto the real footprint, and **fill the common parcel's holes** (keep the solid
   exterior — the holes are punched-out unit footprints that belong to the development). For the ~1%
   with no common parcel, fall back to a building-snapped convex hull (stubs ∪ overlapping Overture
   buildings) with a min-width floor so a collinear stub row isn't a thin wall.
5. **Re-calibrate**: merged developments' land $/sqft must land in the neighbors' range; if not, the
   footprint or the value-summing is wrong. Then **recompute any derived datasets** (surface parking
   spatial-joins to parcels; the underutilized/`parcels_under` layer) so they pick up the merged land.

Olympia result: 806 unit stubs → 94 development parcels (99% onto real common-area land); rendered
land $/sqft max 14,750 → 155; condos render as proper blocks instead of a forest of pencils.

### 6c. When units have NO polygon at all — look for a county ADDRESS-POINT layer

Olympia's units are tiny *stubs*; the other failure mode is units with **no geometry whatsoever**
(Gwinnett County GA: 0 of 1,402 condo records mapped). The development's land is a `$0`
"condo common area" parcel, so a naive build ships acres of $0 holes and loses the value
entirely. Don't conclude there's no key and document it as unfixable — **check the county's
address-point layer first.** Gwinnett's (`Address_Points/FeatureServer/16` — note the layer id
isn't 0) gives every unit a `PIN`, a **`COMMONPIN`** naming its common-area parcel, and a
coordinate: an exact unit→development key *and* a spatial city test. 749 units → 31
developments, +$20.3M land. Most county GIS portals publish one; it's usually named
`Address_Points`/`Site_Addresses` and is worth probing before any address- or PIN-prefix
heuristic.

Three things that will silently corrupt this merge:
- **A municipality/city field on the address layer is a POSTAL (MSAG) label, not a jurisdiction** —
  only 1,170 of 2,294 points labelled 'DULUTH' were inside the city. Clip **spatially**, always.
- **Exclude units already mapped as their own polygon** (apartment complexes) or you double-count.
- **Common-area/HOA class records are NOT units.** One stray $0 record won the dominant-class vote
  for a single-record "development" and silently re-labelled the city's only hotel as Common Area.

Calibrate residential and commercial separately: assessors often give **commercial** condo units a
token land value (Gwinnett: $1,000 each, all value in the building), so those merge to ~$0.15/sqft
against a $10 median. That's the assessor's own number — publish it and note it, don't invent a
replacement (Seattle Westlake Center precedent).

### 6c'. Don't "correct" the assessor's condo land (user decision, 2026-12-11)

Where we can see an assessor's condo land is a formula rather than a land price (Salt Lake
County sets unit land at a flat ~30% of unit value, so a merged downtown tower shows up to
$4,594/sq ft), ship the assessor's numbers as reported. Rearranging how a development's value
is distributed over parcels so it makes visual sense (merging units onto the common lot, §6b)
is fine; rewriting, discounting or hiding the assessor's land value is not ours to do. Fixing
OUR errors (broadcast copies counted twice, a record on the wrong shape) is still in scope.

### 6d. When the assessor never splits condo land at all (New England: MA, RI, CT)

Massachusetts (and Providence RI, and CT CAMA) assess a condo unit's WHOLE value as building:
unit `LAND = 0`, and the lot area sits on a $0 condo master record (Boston `LU=CM`, Cambridge
`CONDO-BLDG`). There is no land figure anywhere to merge. Where condos are a small share,
ship the $0 and let the gp-error layer flag it (Providence, Hartford metro). Where they are a
large share — Greater Boston: 17k lots, $110B, 32% of taxable value — the land map is
unreadable without an estimate, so `run_boston.py` estimates it: lot area x median land $/sqft
of the 15 nearest assessor-valued non-condo parcels in the same town, capped at 70% of the lot's
value, flagged `condo_land_imputed = 1`, assessor figure kept in `assessor_land_value`,
`--no-condo-impute` to turn it off. Gate the estimate on a real condo regime (a unit or master
record on the lot), NOT merely "land = 0": ~300 Boston commercial buildings are $0-land because
they sit on air rights or ground leases, and a taxable building on EXEMPT land (Massport, BPDA,
hospital leases) is genuinely $0 land to its owner. **MassGIS's statewide L3 layer
(`Massachusetts_Property_Tax_Parcels`) is a one-stop geometry+values source for every MA town
except Boston, whose roll there is stale (FY2023 in 2026)** — use data.boston.gov + Parcels26 for
Boston.

## 7. Frontend + deploy

- **`upload_city_dev.py <city>` is the consolidated, registry-driven uploader** — it pushes
  parcel parquet + PMTiles + metadata + parking (whatever exists locally). Do NOT write
  bespoke `upload_<city>_dev.py` scripts (the old ones were deleted).
- **`utils.dictionary.ts` auto-loads `dictionaries/<key>.json` via `import.meta.glob`** — no
  manual switch to edit (the playbook is stale on this). Just create the JSON.
- **Local dev serves tiles straight from the `parquets-dev` blob** (no `VITE_PMTILES_BASE_URL`).
  So: nothing shows on localhost until artifacts are uploaded, AND `config.ts` derives
  `PARKING_DATASET_URL`/`PMTILES` URLs at module load from the city registry → **restart
  `npm run dev` (not just HMR) after adding/editing `src/cities/<key>.json`** (the registry
  glob map is built at server start, same as dictionaries), or e.g. a newly-added
  `parkingFilename` stays null.
- **A brand-new `dictionaries/<key>.json` also needs a full `npm run dev` restart.**
  `utils.dictionary.ts` builds its `import.meta.glob('./dictionaries/*.json')` map at server
  start; a dictionary file created *after* the server is running is absent from that map, so
  `loadDataDictionary()` early-returns, `CITY_CONFIG` stays null, and **`cityUsesPmtiles()` is
  false** → the app silently falls back to the raw-parquet detail path and **never adds the H3
  `parcels_low` hex layer**. Symptom: detail parcels render when zoomed in (loaded from the
  `.parquet`) but **the low-zoom hexes are missing** — looks like a bake/data bug but is just a
  stale glob. Restart the dev server.
- **Bump `pmtilesVersion` (and `parkingVersion`) on every re-bake/re-upload.** The blob/CDN
  serves stale byte-ranges otherwise → corrupt/missing tiles even when the file is correct.
  The version is a cache-bust query param.
- Registration touchpoints for a new city: `data/parquet_registry.py`,
  `viz/src/cities/<key>.json` (CityDef fields + REQUIRED coords [lng, lat]; auto-discovered
  via import.meta.glob — cities.ts is now just the loader), `viz/src/dictionaries/<key>.json`
  (picker card is generated automatically — cities.html needs no edit),
  `scripts/smoke_dev_cities.py` list, and `CITY_OSM_QUERIES` in
  `data/scripts/parking_lot_extraction.py`.

## 8. Environment quirks

- **Windows console is cp1252** — scripts that `print` emoji (✅) crash with
  `UnicodeEncodeError`. Run Python with `PYTHONUTF8=1 PYTHONIOENCODING=utf-8`.
- **Parking has two modes — OSM-only (fast) and the real NAIP+ML satellite pipeline.** All
  *shipped* cities were `--osm-only`, which badly undercounts parking outside well-mapped
  downtowns. The ML path now works (NIR veg-strip + road removal + a parcel-context FP flag,
  all default-on) and finds the missing suburban/commercial parking. To run it set up the
  `data/.venv` (Python 3.12, CUDA torch, `transformers==4.46.3`, GDAL via cgohlke `osgeo`
  wheel) per `data/requirements-parking.txt` (the satellite pipeline's full setup notes are
  maintained in the maintainers' internal docs)
  — it has the Windows gotchas (the osgeo c-ares DNS blocker + rasterio fetch workaround), the
  area-CRS fix, and the tile/cost plan for citywide/all-cities runs. Classification + the
  parcel-context flag also work on OSM-only data (Overture buildings via DuckDB).
- **OSM Overpass fetches hang intermittently** (the fuel-station step especially: 180s
  timeouts × retries × cells → can spin 70+ min). It's transient — kill and re-run usually
  clears it first try. Set a Monitor on the log for `fuel features|Done!|Bailing|Traceback`
  to catch the outcome fast instead of waiting.
  If `overpass-api.de` is DOWN outright (curl to `/api/status` times out on both IPs — seen
  2026-09-28), point osmnx at a mirror: `OSMNX_OVERPASS_URL=https://maps.mail.ru/osm/tools/overpass/api`.
- **PMTiles bake on Windows uses WSL**: `--wsl` (tippecanoe + pmtiles live in WSL). tippecanoe **2.55.0 or newer** is preferred: `python data/scripts/install_tippecanoe.py` builds it. Ubuntu apt's 2.49.0 aliases distinct attribute strings (see the string-pool note below); the bake's pool guard makes 2.49 safe, so it is not refused. Verify a
  city's PMTiles contains all three expected layers with
  `wsl bash -c "pmtiles show --metadata <file>"` (expect `parcels` z13-14, `parcels_low` z0-12,
  and `parcels_under` z2-14). Note `wsl pmtiles show /mnt/c/...` from Git-bash mangles the path —
  wrap it in `wsl bash -c "..."`.
- **The "Vacant & Underdeveloped" tab renders a dedicated `parcels_under` layer, NOT the hexes.**
  That tab only ever shows the underutilized subset (Vacant / Parking Lot / Underdeveloped), which
  is a small fraction of parcels (Detroit: ~80k of ~300k). The full parcel layer can't tile below
  z13 (drop-densest deletes ~98%, no-drop coalescing stalls tippecanoe) — but the *subset* tiles
  cleanly across ALL zooms, so the bake emits it as `parcels_under` (z2-14, `--drop-densest-as-needed`)
  and writes `"underutilizedSourceLayer":"parcels_under"` into the metadata. The frontend reads that
  key to point the under tab at it; cities baked before this fall back to the z13+ `parcels` layer
  (under tab empty until you zoom in) → **re-bake to fix**. An H3 hex summary for this tab was tried
  and removed — the aggregate can't honour the category filter and a combined-% hex was unhelpful.
- **H3 is the standard low-zoom layer and is ON by default.** Any city large enough for PMTiles
  (rule of thumb **~100k+ parcels**, or when the browser GeoParquet path is sluggish/unstable)
  bakes its `parcels_low` aggregate as **H3 hexes** — `parquet_to_pmtiles.py` defaults to H3, so
  just run it; `--no-h3` is a legacy escape hatch for reproducing old square-grid bakes, not for
  new cities. (Historically `--h3` was opt-in; the default was flipped on 2026-06-10.) Pair with
  `--drop-remnants` whenever the city sets `hideRemnants:true` so the hexes match the filtered
  detail layer. Tune zoom bands via `H3_RESOLUTIONS`/`H3_ZOOM_BANDS` in the script.

## 9. Popups: derive, don't bake

Land size in the popup is **derived on demand** (see `buildPopupHTML` in `main.ts`). Since the
2026-07-13 bake, **per-sqft rates are NOT in PMTiles tile props.** The bake drops
`*_per_sqft` and the map computes `value ÷ (land_area_acres·43560)`. Anything that reads a
`*_per_sqft` prop directly from a tile feature gets `undefined`. Use `PER_SQFT_SRC` /
`perSqftExpr`, or the popup's derive step, instead. (The popup printed "—" for every per-sqft row
on every PMTiles city until 2026-10; issue #22.) The bake also aliases
`current_full_land_value` → `REALLANDVA`. The popup hides that alias when the city dictionary
labels the canonical column. Otherwise the core label "Land *Assessed* Value" would show a
*market* value, which is wrong in fractional-assessment states (Cook County 10/25%, GA 40%).
Don't add data columns or re-bake for values you can compute client-side.

## 10. Texas appraisal rolls & cloud-sandbox builds (learned on Arlington, 2026-11)

- **Shared helpers live in `data/jurisidictions/tx_common.py`** (paginated ArcGIS pull,
  `categorize_sptb`, stacked-footprint merge, account dedup, condo-stub merge). New Texas cities
  import from it; `run_arlington.py` is the reference.
- **Tarrant County (TAD):** the City of Fort Worth's `Parcels_Public_Vview` is a nightly copy of the
  whole TAD roll (2026 values, SPTB class, LAND_ACRE). Its non-Tarrant rows are 2023 data.
- **TAD's EXEMPTION_CODE is YES for homesteads too, and TAD almost never uses class X.** The full-
  exemption signal is `CITY_TAXABLE_VALUE == 0` with `APPRAISED_VALUE > 0` on non-residential parcels
  (763 of 768 city-owned). On homes it is mostly 100% disabled-veteran homesteads → keep them unless
  the owner is institutional. Check this field in other Texas CAD layers before trusting an owner list.
- **Stacked records on one polygon are partial values → SUM them** (`merge_stacked_footprints`):
  condo units all mapped onto the complex (491 on one polygon), undivided-interest owners each
  carrying a share, school/TIF boundary splits. Denominator = footprint area, not the unit's acres.
- **Condo / townhome developments → merge onto their land (`merge_condo_stubs`).** Texas Tax
  Code §23.18 values an association's common area at a nominal $1 ("COMMON AREA SECTION 23.18
  NOMINAL VALUE") because its value sits in the units, so the units' land value IS the whole
  development's land. Match the common-area parcel(s) by development NAME (legal prefix) within
  200 m: they SURROUND the units (holes), so a containment test misses them. Without one, grow
  the unit hull into unparcelled ground, never into another parcel or public road right-of-way
  (Overture roads buffered by class, `road_row_polygons`). A development qualifies by unit stubs,
  by having a common-area parcel, or as footprint-sized fee-simple townhome lots (median
  < 1,500 sqft) with one; then EVERY unit merges (selecting by size split a building in two).
  Condo = condo wording or a FRACTIONAL common-element share; "& PART OF COMMON AREA" on a real
  0.2-acre lot is a planned-development lot, leave it. Drop leftover nominal common areas.
- **Singularity policy (any city): `parcel_calculations.land_value_singularities`** flags land
  $/sqft >= 4x the 300 m neighbourhood median AND in the city's top 10%. Fix artifacts at the
  source (denominator, stacking, condo land), hide slivers, publish genuine appraiser values
  (commercial frontage, small fee-simple lots), and write the classified list to
  `<city>-<state>-singularities.csv` every run so the residue is reviewable. Relative to the
  neighbours is the point: downtown at 10x the suburbs is normal; a needle at 5x its block is not.
- **LAND_ACRE can hold square feet or junk fractions**: trust it only within 25% of the polygon.
- **Tarrant cities share `tad_city.py`** (`run_arlington.py`, `run_fortworth.py` are configs).
  The Fort Worth layer lacks the land/improvement split for ~12.7k Tarrant accounts (mostly class
  O builder lots + downtown); TAD's own PropertyData export (tad.org data downloads, refreshed
  weekly, pipe-delimited) fills them by account. Downloaded automatically on first run.
- **SPTB class O is RESIDENTIAL INVENTORY (builder lots, real land), not personal property.**
  The old categorizers lumped O with L/M/N/S and would drop whole new subdivisions (9.2k in
  Fort Worth). Check any older Texas script (run_dallas/run_sanantonio/run_bcs) before re-running.
- **Ag tracts can carry LAND_VAL = 0** with the market land value in AG_VAL / MARKET_VALUE: use
  market - improvements (TAD's export confirms). Drop "POSSESSORY INTEREST" records (leaseholds on
  public land, drawn as marker polygons).
- **Multi-county layers: key accounts by county** (Denton and Parker both have R000112537), and a
  county part drawn only inside a city layer can be CLIPPED: prorate value by drawn share when the
  roll acreage exceeds the polygon (Walsh Ranches: 60.5 ac on the roll, 0.16 ac drawn).
- **Big ArcGIS pulls: resolve the spatial filter to object IDs once, then fetch by ID chunks**
  (`fetch_arcgis_geojson`, chunk-cached, resumable). Offset paging over a polygon query timed out
  past ~60k rows; ID chunks pulled Fort Worth's 344k rows in one minute.
- **Shared Texas pipeline: `tx_pipeline.process()`** runs everything after a roll is loaded
  (exemptions, stacking, condos, area rules, export, sweep). Source modules only load + map
  columns: `tad_city.py` (Tarrant roll), `pacs_city.py` (district GIS + PACS certified export).
- **Prefer the district's own certified PACS export over GIS copies of the roll.** Many CADs
  (Cameron, Travis, ...) publish `cad/exports/certified/<year>/...appraisal-export...zip` (Legacy
  8.0.33 fixed-width; the layout workbook is inside). A GIS layer with `pyear` = next year is the
  WORK-IN-PROGRESS roll, not certified values. Use certified records only (sup_num 0).
- **PACS specifics:** land market = land hstd + non-hstd + ag_market + timber_market. Undivided
  interests are one record per owner with values prorated by `ownership_pct` → SUM (repeated
  100% records → take once). Total exemptions = the roll's EX flags (ex_exempt, EX-XV, EX-XG, ...).
- **Placeholder values exist in certified rolls:** Cameron 2026 had market == prop_id on 50 new
  builder lots. Check `value == id` before trusting a roll; Brownsville took those from the
  district's GIS copy.
- **Map local state codes through the district's own APPRAISAL_STATE_CODE table** (ships in the
  PACS export; `pacs_city.load_state_codes`). Local codes differ: El Paso C2 = COLONIA lots
  (statewide C2, residential - not "commercial vacant"), C10 = commercial vacant, X21-X23 = ranch
  improvements on ag land (statewide D2, NOT exempt). Never classify on a local code's first letter.
- **"As of Supplement" exports** carry each property's latest sup_num, not 0: keep the latest
  supplement per property (pacs_city does).
- **Condo legals vary by CAD.** `tx_common.development_key` handles Tarrant ("... BLOCK x LOT y &
  .002 OF COMMON AREA"), El Paso ("... CONDO #1 SOUTH (1895 SQ FT) & 11.46 UND% IN COMMON AREA",
  "UNT D32 BLD D PIAZZA ESCONDIDA ... PLUS 2.5 % INT IN COM AREA", "UND 1/50 INT IN COMMON AREA",
  "... REPLAT A 30 ...", "SURV 12 TR 2-C-4"). Units are clustered spatially (150 m) per name, so a
  repeated name never hulls distant units. Two separately drawn units are enough to merge.
- **Fragment polygons:** when the drawn polygon is 1/1000-2/3 of the parcel's OWN roll acreage,
  the polygon is a fragment - use the appraiser's area. But a parent tract's acreage repeated on
  every lot of a subdivision (El Paso: 12.129 ac on 0.04-ac lots) is not the parcel's own: skip
  acreages shared by >= 3 accounts that are mostly "fragments". Watch the sweep's neighbour medians:
  a wrong denominator on many neighbours shows up as absurd ratios on the parcels next to them.
- **A lot drawn both on its own polygon and on a shared one** (El Paso: lots 1/5/7/9 attached to
  one polygon, lot 7 also drawn alone) - drop its shared row before stacking, or it double-counts.
- **Manual-download CADs (browser challenge, e.g. epcad.org):** the user downloads the certified
  export; Google Drive works if drive.google.com + drive.usercontent.google.com are allowlisted
  (download by file id with `drive.usercontent.google.com/download?id=...&confirm=t`).
- **Parking without Overpass: `parking_lot_extraction.py --overture-only`.** OSM parking comes from
  Overture (`base/infrastructure` class=parking, OSM tags in `source_tags`), gas stations from
  Overture places, buildings via pyarrow (`data/scripts/overture_source.py`; no DuckDB extensions).
  Validated on Dallas: $2.51B vs $2.52B matched value against the Overpass build. A pruned
  `OVERTURE_RELEASE` pin now falls back to the newest live release instead of failing.
- **tippecanoe 2.49 (Ubuntu apt) collapses a layer to ONE feature per tile when features carry a
  per-feature `tippecanoe: {minzoom, maxzoom}` member.** The Linux/macOS bake now runs one
  tippecanoe pass per H3 band and tile-joins them. If hexes look empty, decode a tile
  (`pmtiles tile` + mapbox_vector_tile) and count `parcels_low` features before blaming the frontend.
- **tippecanoe < 2.55 gives features OTHER features' attribute values.** Its string pool compares
  FNV-1a hashes as `(int)(a - b)`, so two distinct values sharing the low 32 bits of their hash
  are stored as one (~100 per run at ~1M distinct values). Symptoms: a lone hex or parcel tower
  (El Paso: a hex's $25,943.55 land became another hex's $414,333.41 improvement value), a flat
  hex with 20,452 acres, a link that opens a different parcel. Ubuntu apt and WSL ship 2.49.
  `parquet_to_pmtiles.py` now predicts the collisions before every tippecanoe run and nudges
  one value of each pair by a few cents / 1e-6 acre (links get a trailing `#`); the bake log
  prints `tippecanoe pool guard: ...`. After any bake, run
  `python data/scripts/verify_pmtiles_attributes.py --city <c> --drop-remnants`, which decodes
  the tiles and compares every parcel (by link) and r11 hex with the source. The old "round to
  2 decimals to avoid pool overflow" note was this bug: rounding reduced it, never removed it.
  PMTiles baked before 2026-11-14 may carry such swaps; re-bake to fix.
- **A tower that shows only in hex form, never as a parcel:** besides the pool bug above,
  check for parcels whose polygon has no usable area. The parcel layer can't draw them, but
  the hex aggregate keeps their value against ~0 acres. `tx_pipeline` flags them `likely_remnant`.
- **Vacant strips priced as whole lots** (DCAD flat-prices a 665 sqft strip, lot 9R.1, at the full
  $55,000 lot price = $83/sqft): after the sweep, `tx_pipeline` hides parcels that are < 1,000 sqft,
  vacant, non-condo, >= 4x their neighbourhood and < 1/4 of the median lot within 300 m (cause
  "strip <1000 sqft with a lot-size value (hidden)"). Vacant townhome lots in a new PUD and built
  small lots stay visible.
