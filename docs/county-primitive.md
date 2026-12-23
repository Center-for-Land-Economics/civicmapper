# Counties as the data primitive (pilot: Collin + Denton, TX)

Status: **pilot on branch `claude/loving-turing-thpaz3`**. Nothing existing is changed or removed:
every legacy city loads exactly as before, and the new views are `stage: "dev"` (localhost and the
dev site, never prod).

## Why

Requests increasingly overlap what we already have: a county, a congressional or legislative
district, a city that spans counties. DFW is the clearest case. Dallas, Plano, Frisco, McKinney,
Denton, Garland, Irving, Grand Prairie, Arlington and Fort Worth are ten separate ETLs and ten
separate bakes, all reading the same five county appraisal-district sources and each clipped to
city limits. Every new overlapping request would add another copy.

## The model: three layers

| Layer | Unit | Built by | Count grows with |
|---|---|---|---|
| **County** (geography) | one parquet per county or county-equivalent, keyed by 5-digit FIPS (outside the US, `<iso3166-1>-<local id>`: [Outside the US](#outside-the-us)), covering exactly the county polygon, every parcel tagged with every region it falls in | `build_county.py <fips>` | counties we cover |
| **Bake** (serving) | a set of counties concatenated into ONE PMTiles archive | `bake_cluster.py <bake>` | metros we cover |
| **View** (what people open) | `viz/src/cities/<key>.json` with `bake` + `focus` (+ `kind`) | hand-written, ~15 lines | requests (free) |

`data/jurisidictions/county_registry.py` holds counties, their sources and bakes.
`viz/src/bakes/<bake>.json` is generated: tiles filename and version, groups, value sources,
region bounds, and which regions are only partly inside the bake. `cities.ts normalizeView()` fills
each view's data fields from it, so bumping a bake's `pmtilesVersion` is one edit for every view.

### County, not "assessment unit"

The county is the **geography** (fixed boundary, FIPS key). Assessment units are **sources** that
fill it. A county lists one or more source datasets:

- normally one, the county assessor / appraisal district (`covers=None`);
- when a city assesses itself, a second source with `covers=<place GEOID>`. `build_county.py`
  gives that source exactly the city polygon and the county source the rest, keeps each row only
  inside its own source's area (by representative point), and logs coverage per source.

So the answer to "do we patch together a county from several assessment datasets?" is yes. It's
first-class, and every county still comes out the same shape.

### Edge cases to plan for

| Case | Examples | How the model handles it |
|---|---|---|
| City assesses itself inside a county | NY towns and cities, Michigan cities and townships, WI / NJ municipalities | second `Source` with `covers`; build checks gaps and overlap |
| Consolidated city-county | Denver, SF, Philadelphia, Nashville | one county, one source; city view = county view |
| Independent city (county-equivalent) | Virginia cities, Baltimore, St. Louis City | its own FIPS county; works as-is |
| One source covering several counties | NYC (5 boroughs = 5 counties, one DOF roll); CT statewide CAMA layer | the source's `rows` clips to whichever county is being built; the download is cached and shared |
| No counties / changed county-equivalents | CT (planning regions replaced counties as Census county-equivalents in 2022), New England towns | use Census county-equivalent FIPS as-is; towns are sources |
| Different valuation level or year within a county | NY equalization rates per town; staggered CT revaluations | carry `valuation_year` and, where needed, an equalization factor per source; show it in the popup (Hartford precedent) |
| Values withheld | Alexandria, Falls Church, Loudoun (DMV) | the source exists but has no values; the county still builds, and those parcels render as "no value" with a source note |
| Parcel straddles a county line | TX split accounts (Fort Worth Denton / Parker parts) | each county keeps its own clipped part; the `home_county` proration in `tx_pipeline` already handles this |
| Very large counties | Harris (~1.4M), LA, Cook, Maricopa | profile first (below). If needed, split into sub-county bakes along city lines; views don't care |
| Region partly outside the bake | a congressional district reaching into an unbaked county | marked ◐ in the list and a notice under the name; **pinned** (see below) |
| Boundary churn | annexations, redistricting | TIGER vintage is pinned (`TIGER2025`); bump it deliberately and re-bake |
| Non-US | Oslo (pilot, `oslometro`); Tallinn, Copenhagen, Vancouver still legacy | the unit is the country's municipality, keyed `<iso3166-1>-<local id>` (`no-0301`); see [Outside the US](#outside-the-us) |

## The B2 trade-off, stated plainly

**B2 (what we chose):** a bake is a set of counties, and the browser loads ONE archive per view.

- **Costs:**
  - more storage and bake time per archive, because a bake holds whole counties rather than one clipped city;
  - a re-bake whenever any county in it changes;
  - the first load of a view in a big bake fetches tiles for the surrounding context too.
- **Gains:**
  - `main.ts` stays single-source. Filters, color breaks, metadata totals, popups and the 3D export keep working unchanged.
  - The hex layer is computed once across county lines, so it is seamless with no double-drawn hexes.
  - Views are free.
  - Every view in a bake shares one set of cached tiles.

Storage stays roughly flat **if each county belongs to exactly one bake**: `bake_for_county()`
enforces that. Storage then grows with counties, not with views. Today's DFW layout (10 city
bakes, overlapping) is the worst case; one or two bakes would replace it.

**B1 (deferred):** loading several county archives at once. It's elegant, but it means refactoring
every `SOURCE_ID` use in `main.ts`, merging metadata and color breaks across archives, and fixing
hexes double-drawn along county lines. Revisit when the pinned partial-region case (or a district
spanning bakes) actually needs it.

**Performance to profile before going bigger:** bake Collin + Denton for real (about 900k
parcels) and measure bake time, archive size, first-load bytes for `v-plano` vs legacy `plano`,
and frame time when panning across the county. Then re-bake Harris whole and compare with the
2026-06 numbers that led us to drop unincorporated Harris.

## Dividing up a selection (regions)

`region_tagging.py` tags every county parcel from TIGER 2025, using each parcel's
representative point:

| field | example | notes |
|---|---|---|
| `county` | Collin County | |
| `jurisdiction` | Plano / Unincorporated Collin County | incorporated places only (`FUNCSTAT='A'`); CDPs count as unincorporated. In `JURISDICTION_FROM_COUSUB` states (PA so far) it is the county subdivision instead (`FUNCSTAT` A or F): townships are governments there but not Census places, and there is no unincorporated land. Townships keep "Township" in the name; the group is labelled "Municipality" |
| `congressional_district` | TX-3 | 119th Congress |
| `state_senate` / `state_house` | State Senate District 8 | |
| `school_district` | Plano Independent School District | unified district, else elementary (ELSD): Illinois, CA, OK and others split land into elementary + high-school districts |
| `school_district_secondary` | Township High School District 211 | opt-in per bake (`Bake.region_fields`; `chicagometro` only): unified district, else secondary (SCSD) |

- These names are statewide-unique, so nothing collides across counties.
- Local layers (council districts, neighborhoods) get added per city, prefixed with the city name (`Plano · District 1`).
- `parquet_to_pmtiles.py` int-encodes these fields **only for county bakes** (parquet has `county_fips`), so legacy re-bakes are byte-for-byte unaffected.
- Each field adds a dominant-value id to every hex, so watch the list and keep it short.

**Where we say totals are approximate:** one muted line under the region list in the panel
("Each parcel counts toward the one region its center falls in, so totals along boundaries are
approximate."). That's where someone reading a region total is already looking. The breadcrumb
menu carries the value-source credit and the "compare across county lines with care" note.

## Frontend (views)

`viz/src/views.ts`, a no-op for legacy cities:

- **Focus:** the view's region group is active first with only the focus region lit, so the
  existing Houston `primaryOnly` mechanism keeps stats and blurb scoped to the focus. The map
  opens on the focus bounds and the focus outline is drawn.
- **Ghost context:** regions switched off render as flat grey parcels/hexes instead of vanishing,
  so "Plano within Collin + Denton" reads at a glance. This is visual only; stats never include it.
- **Jump to neighbours:** dashed outlines with a clickable name pill for every *other view* (cities
  in the bake from z9 to z13; counties of other bakes below z11, from `county-index.geojson`).
  Only places that have a view are drawn, so the map never offers something you can't open.
  Districts stay in the switcher only, because they overlap everything.
- **Breadcrumb:** "in Collin + Denton Counties ▾" under the name. It opens a switcher of every
  view in the bake (counties / cities / districts), plus value sources, plus a notice when the focus
  is only partly loaded.

**One "where you are": the region panel's state.** That state is the active group plus the lit
regions, and everything else is derived from it.
- **Title:**
  - one region lit → "Denton County, TX";
  - two or three → "Plano + Frisco";
  - more → "Plano + 4 more";
  - all lit → the bake's name, with the crumb reading "Switch place".
- **Other things derived from it:** the switcher's current entry, the focus outline (every lit
  region), the hidden jump labels (places already lit), the stats blurb and the URL.
- **Every way of moving changes that one state:** panel eyes, the switcher, map labels, and
  back/forward.
- **Moving between views of the same bake happens in place:** it lights the region, fits the map
  and adds a history entry, with no reload.
- **URL:** `?city=<view>` when the state is exactly a view's focus. Otherwise
  `?city=<view>&g=<field>&r=<region>&r=…`, where `g` alone means every region of that group.
  Shared links restore the state.

Known pilot gaps:
- Switching the region group (e.g. to School District) shows all of that group, as Houston does;
  it could instead default to the regions touching the current place.
- No Parking or Underused tab on views yet.

## Pinned

- **Regions partly outside any bake** (congressional districts, school districts across metros).
  We mark and count the loaded part only. A real fix is B1 (multi-archive), or a dedicated bake for
  that district's counties.
- **Picker modality switcher** (Cities / Counties / Districts). Mockups to settle the design; the
  picker lists `stage: "dev"` views in their state group (localhost + dev site only); which get a
  dot follows [Which places are on the picker map](#which-places-are-on-the-picker-map).

## Which places are on the picker map

One standard, generated by `data/jurisidictions/map_places.py` into `viz/src/map-places.json`
(re-run it after adding a bake or a view). A city or town in a bake is **on the map** (a dot and a
list row) when any of these holds:

1. 100,000+ people (Census Vintage 2024 estimates);
2. it is its county's **anchor**: the county's largest loaded city, with at least 25% of the
   county's people (Bellingham, Lynchburg);
3. it is a **state capital**, or 4. a **county seat** (the `SEATS` table; county-equivalent cities
   are their own seat);
5. a manual **override** (`OVERRIDES`: Flint, Bryan, Olympia, Culver City, Princeton, Duluth GA,
   Rockville, Somerville MA, Brookline).

Rules 1 and 2 need at least half the city's Census area inside the bake, so a city that mostly
lies in counties we haven't loaded (Round Rock, League City, Rio Rancho) gets no dot of its own.
A county view, or a whole-bake view, is on the map only when no on-map city lies inside it
(Fairfax County, Arlington County). Legacy cities (no bake) are always on the map.

Everything else is **off the map**: no dot and no row of its own, but the picker search finds it,
and it is selectable inside its county / region. The script writes a view for every on-map city
that has none (`v-losangeles`, `v-trenton`, ...).

## Where a city loads: `devOnly` and `stage`

`cities.ts cityAvailable()` is the one rule, used by the URL resolver and the picker:

| Flag | localhost | dev site (`VITE_DEPLOY_ENV=dev`) | prod |
|---|---|---|---|
| `devOnly: true` | loads | falls back to default | falls back to default |
| `stage: "dev"` | loads, listed in the picker | loads, listed in the picker | falls back to default; not listed |
| neither | loads | loads | loads |

A deployed build without `VITE_DEPLOY_ENV=dev` counts as prod, so an unknown host fails closed.
Preview views get no picker map dot: they sit on the legacy city they will replace.

## Rollout plan (agreed 2026-12-02)

Every stage is additive until the last; legacy cities keep loading exactly as they do now.
Changes reach `develop` (dev site) and `main` (prod) through pull requests only, never pushes.

0. **Dev-visible tier.** `stage: "dev"` (above). Done.
1. **Collin + Denton on dev.**
   - Upload `dfwnorth-tx-parcels.pmtiles` and its metadata to `parquets-dev`: new files, nothing overwritten.
   - A pull request into `develop` with the eight `v-*` views.
   - Check the views on the dev site, and run `scripts/smoke_dev_cities.py` to confirm legacy cities are unchanged.
2. **Close the gaps before any flip.**
   - Parking per county: parking extraction plus `apply_parking_category.py` on each county parquet, then enable the Parking and Underused tabs on views.
   - Re-run parity.
   - Profile load size behind the real proxy.
3. **Flip on dev, one city per pull request.** See the deprecation plan below. Prod gets a flip only when
   `develop` merges to `main` and the bake's files are promoted to the prod container.
4. **One DFW bake.** Dallas, Tarrant, Collin, Denton (+ Ellis, Rockwall and Kaufman slivers as needed), about 2.3M parcels.
   - Chosen so no DFW city is split across bakes: Dallas spans Dallas, Collin and Denton counties, and Fort Worth spans Tarrant and Denton.
   - Doubles as the performance stress test: bake memory, archive size, first-load bytes.
   - It replaces `dfwnorth`. Then Harris, profiled the same way.
   - **Result (2026-12-07):** Dallas, Tarrant, Collin, Denton; 2,098,786 parcels.
     - County builds: Collin ~10 min, Denton ~4, Tarrant ~11, Dallas ~18.
     - Tile bake: ~11 min, peak memory 9.7 GB, 364 MB archive, largest tile 1.2 MB.
     - First load: 3.7 MB for city and county views (Dallas, Fort Worth, Dallas County, Tarrant County).
     - Parity against the legacy builds:
       - Dallas, Irving, McKinney: 0.00%.
       - Plano, Frisco, Denton, Arlington, Garland: within ±0.2%.
       - Fort Worth: −1.0%, which is exactly its Parker/Wise/Johnson parcels. Leaving those out, within 0.13%.
       - Grand Prairie: −1.9%, which is exactly its Ellis parcels. Leaving those out, within 0.14%.
     - Whole-county fixes it needed:
       - the singularity sweep joins neighbours in chunks (identical output);
       - the TAD export download sends a plain User-Agent.
     - The Tarrant exemption signal stays the city's taxable value: the layer populates no other taxable field, and unincorporated parcels have none (null, not $0).
   - Not yet included: Ellis, Rockwall, Kaufman, Parker, Wise and Johnson counties. Dallas, Fort Worth and Grand Prairie show "partly loaded".
5. **Retire.** After the prod soak, see the deprecation plan's last step.

## Overlap register (scanned 2026-12-08)

The scan computes each legacy city's counties: from its TIGER 2025 place polygon (counties
holding at least 1% of its area), or from its documented parts for composite builds. It then
groups cities that share a county. Overlapping cities are migrated now; everything else waits
for its own trigger (`.claude/skills/add-city/SKILL.md` §0).

| Cluster | Shared counties | Status / plan |
|---|---|---|
| Dallas, Fort Worth, Arlington, Irving, Garland, Grand Prairie, Plano, Frisco, McKinney, Denton | Dallas, Tarrant, Collin, Denton (+ Ellis, Parker, Rockwall slivers) | **Baked** (`dfw`), all ten at parity. Flips pending. |
| Harris County (dev), Houston | Harris County | **Baked** (`greaterhouston`, 2026-12-08) from raw HCAD 2026 files (`harris_county.py`). 1,389,137 parcels; county build ~11 min, bake ~10 min, peak ~11 GB, 255 MB archive; 6,900 parking lots. Views: `v-harriscounty`, `v-houston` and the 25 cities at least half inside Harris (Pasadena, Baytown, Bellaire, ...). Houston's local layers (council districts, super neighborhoods, civic clubs) ride along. Parity vs legacy `houston`: same-account land values 97% identical; Houston land +7% because legacy lacks ~20k parcels ($9.6B land, no legacy polygon at all) and repeats stacked condo polygons (630k rows, 569k distinct shapes); small cities within about ±5% land, lower counts where stacked condo records are merged. Total value in Tomball (−6.5%) and Webster (−6.9%), checked 2026-12-09: Webster is all value vintage, since legacy carried older HCAD values (Great Wolf Lodge −$97M) and the same accounts at current values match the bake to $3M. Tomball is −$79M vintage plus −$235M from 29 accounts that legacy put in Tomball and TIGER 2025 puts 0.2–1.3 km outside it (Interchange 249 Business Park, likely a post-TIGER annexation). County-wide, 0.33% of matched accounts change city between legacy (HCAD_Cities layer) and the bake (TIGER places). About $3.3B of that is only name spelling (Spring Valley / Spring Valley Village, Morgans / Morgan's Point); the rest (~585 accounts, ~$1.1B) is boundary vintage and TIGER edge misalignment (e.g. 110 West University Place lots along its western edge fall in a TIGER gap and read as unincorporated). A largest-overlap fallback was tested and rejected: legacy has no unincorporated parcels, so it can't rule out false moves into cities. The proper fix is tagging Harris cities from HCAD_Cities (gis.hctx.net) instead of TIGER. Legacy `houston` / `harris` stay until the views are promoted. |
| DMV (dev), Rockville, Washington | DC, Montgomery, Prince George's, Fairfax, Arlington, City of Fairfax | **Baked** (`dcmetro`, 2026-12-09), the first multi-state bake. 982,231 parcels: DC 125,397 (`run_dc.build`), Montgomery 267,576 and Prince George's 253,014 (MD SDAT), Fairfax 291,626, Arlington 36,945, City of Fairfax 7,673 (`run_dmv` adapters as finished-frame sources). DC source decided: `run_dc` (OTR exemption codes + condo rollup). The old DMV DC adapter kept federal land (US Capitol $1.9B land, the White House, the Mall), which was the whole 57% gap; where both builds have a parcel, land agrees within 2%. DC's roll has a keying error at 750 1st St NE (land $28,690,690,470 vs last year's $28,690,470); `run_dc` now falls back to last year's land above $20k/sqft. Parity: DC vs `washington` −0.5% land; Rockville vs `rockville` −2.6% land (DMV built 2026-07); every MD/VA county vs the `dmv` build within 1%. Views: 6 county views (v-dc and v-fairfaxcity focus on their city for the title) + 12 cities with 2,000+ parcels, all with the Metro overlay. Not yet in: Alexandria, Falls Church, Loudoun, Prince William (no open values); parking lots. Legacy `washington` / `rockville` / `dmv` stay until the views are promoted. |
| Pittsburgh, Allegheny County (Center-for-Land-Economics/civicmapper#35) | Allegheny | **Baked** (`greaterpittsburgh`, 2026-12-09), replacing #35's two standalone cities. Source: #35's ETL (`run_allegheny.build`, Allegheny parcel layer + WPRDC assessments, FAIRMARKET 2012 base-year values, exempt dropped, condos merged) as a finished-frame source. 535,090 parcels, land $21.8B, building $69.8B; all 130 municipalities tagged from TIGER county subdivisions, 0 unincorporated. Parity: Pittsburgh in the bake 119,709 parcels, land $4.883B, building $16.911B vs #35's boundary-clipped city 119,705 / $4.883B / $16.911B. Baked with tippecanoe 2.55.0: on 2.49 the pool guard left 98 colliding address pairs (strings cannot be nudged). Views: `v-alleghenycounty`, `v-pittsburgh` + 8 municipalities. Not yet in: parking lots; neighbouring counties (Pittsburgh is wholly inside Allegheny). |
| Richmond, Baltimore, Denver, New Orleans, Charlottesville, Harrisonburg, Lynchburg, Newport News (city = county-equivalent) | their own | **Baked** (2026-12-09), one `<city>metro` bake each, from the legacy city parquet (`legacy_frames.py` via `_legacy_frame`: the city IS the county, so the frame covers it exactly). `legacy_frames` fills `land_area_acres` when missing and collapses stacked condo rows (identical polygons) onto one lot, values summed: Baltimore 14,527 rows → 359 lots, Denver 48,379 → 1,920, Charlottesville 1,857 → 80. Their legacy acreage was 3–9× the real area for that reason (Denver 360k summed vs 40.5k). Land vs legacy within 0.03% everywhere (the difference is parcels outside the Census county polygon). Parking is the legacy lots, merged unchanged (totals identical). Views `v-<city>`, stage dev. A view whose focus group has one region (the city) now reads "in <city>" when every region is shown. Legacy configs stay until the views are promoted. |
| St. Louis (City 29510 + St. Louis County 29189) | their own | **Baked** (2026-12-10), group C: `stlouismetro`. Both counties take the legacy `stlouis` parquet (`run_stlouis.py`, the City and County assessors' appraised = market values, tax year 2026) through `_legacy_frame`; `build_county` keeps each county's part (110,166 City + 356,650 County parcels, 2 of 466,818 lost on the line). Parity vs legacy: land $58.08B and market $181.26B both unchanged; jurisdictions are Census places (88 incl. unincorporated) and agree with the legacy `municipality` on 98.97% of County parcels ("Town and Country" vs "Town & Country"; the rest straddle borders). Views `v-stlouis`, `v-stlouiscounty`. |
| Greater Boston (Suffolk + Middlesex + Norfolk MA); Hartford (Capitol Planning Region CT); Providence (Providence County RI); Somerset + Princeton (Somerset + Mercer NJ) | their own | **Baked** (2026-12-11), group E, the town/township states: `bostonmetro`, `hartfordregion`, `providencemetro`, `centralnj`. Jurisdictions come from TIGER county subdivisions (`JURISDICTION_FROM_COUSUB` now MA, CT, NJ, RI as well as PA, MI; FUNCSTAT C counted). **MA**: Boston keeps the legacy City of Boston FY2026 roll (`covers` place 2507000); every other town is the MassGIS Level 3 standardized parcels (`run_boston.build_county`, fetched by object-id batches; MassGIS TOWN_ID is the town's alphabetical position under MassGIS names), each town's latest roll (FY2022–FY2027; FY ships per parcel), condo lot land estimated as in the legacy build. Suffolk 111,882 / Middlesex 397,761 / Norfolk 194,001 parcels. Parity vs legacy `boston`: Boston, Brookline, Somerville identical; Cambridge −4.2% land / −4.3% market (MassGIS now has its FY2027 roll; legacy FY2026). Census names some MA cities "<X> Town" (Winthrop Town, Braintree Town); kept as Census spells them. **CT**: the Capitol Planning Region (09110, CT's county-equivalent since 2022) from the statewide CAMA and Parcel Layer (`run_hartfordmetro.py --county 09110`), all 37 towns, 286,582 parcels, land $30.48B. Exemption uses the legacy owner-keyword heuristic, so this one build reads the Owner field (by decision, 2026-12-10); owner is never written out. The 12 legacy towns land −2% vs legacy (newer revaluations). Avon publishes no CAMA values and stays empty. **RI**: Providence County holds only the City of Providence roll (legacy `providence`; no county-wide RI source), so the county links to `v-providence`. **NJ**: Somerset is the legacy `somerset` MOD-IV build; Mercer is `run_somerset.py --county mercer` (NJOGIS parcels + MOD-IV, 2025 Mercer equalization ratios, all 12 municipalities, 104,790 parcels, land $22.63B); Princeton identical to legacy (6,794 parcels, $5.274B land). New: the stray rule in `region_tagging` (a region with under 2% loaded coverage AND under 1% of the county's parcels is folded into its loaded neighbour; e.g. 24 parcels out of Avon). Views: `v-boston`, `v-cambridge`, `v-somerville`, `v-brookline`, `v-suffolkcounty`, `v-middlesexcounty`, `v-norfolkcounty`, `v-capitolregion` (replaces `hartfordmetro`), `v-hartford`, `v-providence`, `v-somerset`, `v-princeton`, `v-mercercounty`. |
| San Antonio (Bexar); Brownsville (Cameron); Bryan, College Station (Brazos) | their own | **Baked** (2026-12-09): `sanantoniometro`, `brownsvillemetro`, `brazosvalley`. Bexar: `run_sanantonio.build(county=True)` (Bexar Appraisal District public GIS layer, TAX_YEAR 2022, 625,463 parcels). Parity vs legacy `sanantonio`: +32k parcels / +$7.8B land inside the city, fully explained: the legacy pull filtered `SITUS_CITY='SAN ANTONIO'`, but that field is the OWNER's mailing city (in-city parcels read HOUSTON, AUSTIN, DALLAS), so 43,909 parcels ($10.7B land) with out-of-town owners were missing; and 11,586 parcels ($2.9B) are inside the city's COSABoundary layer but outside the TIGER place (likely limited-purpose annexation areas). Cameron: `_pacs_rows("run_brownsville")` (the PACS city build with the county as boundary; 169,647 parcels); Brownsville within 0.1% of legacy on rows, land and market. Brazos: `run_bcs.build(county=True)` (63,600 parcels); the data is identical to legacy, but TIGER Bryan + College Station hold 3,491 more parcels ($226M land) than the county's Brazos_County_City_Limits layer, which looks stale for College Station (~42 sq mi vs ~50 in TIGER; the gap is mostly single-family subdivisions). Parking: Overture per county (`--overture-only`), replacing the legacy OSM-only city files. |
| El Paso; Corpus Christi (Nueces, San Patricio); Amarillo (Potter, Randall); Laredo (Webb); Lubbock | their own | **Baked** (2026-12-09): `elpasometro`, `corpuschristimetro`, `amarillometro`, `laredometro`, `lubbockmetro`. Raw inputs are manual downloads in `civicmapper-raw-sources` (`raw_files` per Source). PACS districts (El Paso, Nueces, San Patricio) go through `_pacs_rows(<run_city>, county)`: the city build's certified-roll + GIS join with the county as boundary. Potter/Randall via `prad_county.prad_rows` (PRAD certified exports of 2026-12-03, newer than the legacy city's 2026-10-01, + PRAD certified GIS shapefile). Webb via `webb_county.webb_rows` (certified 2026-08-06 export on TxGIO StratMap). Lubbock stays PROVISIONAL like the legacy city: StratMap only, classes from the City of Lubbock's zoning, so improved parcels outside the city read as Other; `County.strip_max_sqft=2500` carries the city build's setting. Parity inside each city vs legacy (land value): El Paso −0.03%, Corpus Christi −0.4% (Kleberg's 4 tracts not included), Amarillo −0.4% (newer supplement), Laredo −0.2%, Lubbock identical. San Patricio surfaced a tx_pipeline case: an undivided interest drawn on several polygons, each stacked with different co-owners; such accounts' pieces are now unioned before stacking. |
| Austin (Travis) | Travis (+ Williamson, Hays slivers) | **Baked** (`austinmetro`, 2026-12-09) from TCAD's 2026 certified export (supplement 0) on Travis County taxmaps geometry (`run_austin.build(county=True)`; 360,776 parcels). Parity vs legacy `austin`: the same 194,586 accounts carry −1.5% land / −6.6% market (legacy holds an older roll); +8,501 parcels ($3.9B land) are in the TIGER place but not legacy, 8,290 of them in Austin's LIMITED-purpose annexation areas (legacy clipped to the FULL-purpose boundary; the city levies no property tax there). Kept the TIGER rule by decision. Williamson and Hays parts not yet included. |
| Lincoln (Lancaster); Pueblo; Omaha (Douglas NE); Albuquerque (Bernalillo); Lakewood (Jefferson CO, with Denver); Vancouver WA (Clark); Fort Collins (Larimer); Provo (Utah County); Seattle, Tacoma (King, Pierce); Olympia (Thurston); Cleveland (Cuyahoga); Duluth GA (Gwinnett) | their own (Jefferson joins Denver) | **Baked** (2026-12-10), group D batch 1: `lincolnmetro`, `pueblometro`, `omahametro`, `albuquerquemetro`, `denverregion` (Denver + Jefferson), `clarkcountywa`, `larimermetro`, `provometro`, `pugetsound` (King + Pierce), `olympiametro` (Thurston), `clevelandmetro` (Cuyahoga), `gwinnettmetro` (Gwinnett). Each source is the legacy city script run whole-county (`run_<city>.build(county=True)`). Parity, city part vs legacy land value: Lincoln −0.14%, Omaha −0.8%, Lakewood −0.03%, Vancouver +1.0%, Fort Collins +0.8%, Provo −0.6%, Seattle −0.3%, Tacoma +0.07%; Pueblo −2.6% and Albuquerque −2.0% are boundary only (267 / 1,585 parcels the legacy city polygon held but TIGER puts outside; matched parcels identical); Olympia −5.5% land / +0.4% market on the same parcels: the live Thurston layer carries the 2027 roll. Seattle land area −4%: three King County hydrography polygons (`…HYDR`, 1,700 ac) the legacy build counted as land. `denvermetro` (Denver alone) is **frozen**: its published blobs and JSON stay as they are; `bake_cluster.py` refuses to re-bake it and the county index skips it; v-denver moved to `denverregion`. Rural/mountain bakes and `pugetsound` cap fine hexes (r11 OOM). Cleveland: source is the county's new server (gis.cuyahogacounty.gov, CCFO/Parcel_Fabric_Taxparcels); the old MyPLACE service is down. Land +3.2% vs legacy: same parcels +0.31%, plus 5,436 parcels ($194M) inside TIGER Cleveland that the legacy postal-city filter missed; 762 legacy parcels gone from the new fabric. Duluth GA: source is Property_and_Tax layer 7 ("Parcel Owners"); the Tax Master and Land Value tables the legacy build used are removed. Layer 7 has no rows for condo units without their own polygon, so Duluth's 33 condo developments are **grafted from the published 2026-09-11 Duluth parquet** (a parcel worth under 5% of the published row takes the published attributes): land +0.03%, market −0.66% vs legacy. **Known gap, to fix later:** condo units elsewhere in Gwinnett are unvalued (needs an assessor extract). |
| Cincinnati (Hamilton); Spokane (Spokane County); Portland (Multnomah); Culver City (Los Angeles County) | their own | **Baked** (2026-12-10), group D batch 2: `cincinnatimetro`, `spokanemetro`, `portlandmetro`, `lacounty`. Cincinnati and Spokane had notebooks only; `run_cincinnati.py` and `run_spokane.py` are new (city mode reproduces the notebooks, published-file quirks included). Parity, city part vs legacy: Culver City land +0.01%. Portland land +1.3% / market +3.7%: county mode no longer counts the special-assessment and deferral codes (SA, SARC, FAU, FOU, TFA, WLH) as exemptions; SA alone is on about 85% of Troutdale and Fairview lots, and the legacy build dropped about 5,700 SA-only Portland parcels. Cincinnati land −3.3% / market −6.2%: the legacy build sums CLASS across GRPPCLID groups, so publicly owned groups (CLASS 6xx: stadiums, hospitals, schools; about 2,900 parcels, $3.3B market) read as "Other" and were kept; county mode keeps CLASS a code and drops them; matched parcels land +1.1%. Spokane land −9.4% / market −13.5%: the published file kept about 4,250 parcels whose taxable_amt is now 0 (schools, airport, parks), which the script drops as exempt; matched parcels land +3.4%; county mode uses geodesic area (the published file's Web Mercator Shape__Area made $/sqft about 2.2× too low). LA County: 2.0M parcels, pulled in 7 AIN first-digit parts; parking extraction OOMs county-wide, so it ran in four spatial quarters (about 500k parcels each) and was merged (11,014 lots, no seam duplicates); `hex_fine_cap=500_000`. `run_portland.py` also needed OBJECTID (OBJECTID_1 is gone) and request retries. |
| Minneapolis + St. Paul (Hennepin + Ramsey); Detroit (Wayne); Flint (Genesee); Columbus (Franklin OH); Tulsa (Tulsa County) | their own | **Baked** (2026-12-10), group D batch 3: `twincities` (Hennepin + Ramsey), `detroitmetro`, `flintmetro`, `columbusmetro`, `tulsametro`. **Hennepin has two sources**: the City of Minneapolis Assessor 2026 roll `covers` the Minneapolis place (2743000); the Hennepin County LAND_PROPERTY layer (2025 assessment, one year older; exempt = all values $0) covers the rest. Ramsey: county OpenData layer, same schema and year as PAULIE. **Wayne is county-wide since 2026-12-10 (re-baked in batch 4; view `v-waynecounty`)**: the City of Detroit's own build `covers` the Detroit place (2622000); the other 42 units come from Wayne County Equalization's 2026 post-March-Board-of-Review roll (a BS&A fixed-width export, manual download in the raw-sources container) joined on the packed parcel number to the county's 2018 parcel polygons (`run_wayne.py`). 79% of the non-Detroit taxable real records (72% of their value) find a 2018 polygon; Dearborn, Canton, Northville Twp, Brownstown, Plymouth Twp and Belleville are under 60%, and most condo units have no polygon. The Detroit part is unchanged (identical rows and totals). `detroitmetro` is labelled "Wayne County". Genesee's GC_Parcels has SEV but no land value, so `flintmetro` is Flint only (run_flint county mode can use GC_Parcels with market = 2×SEV, land NULL). (Since 2026-12-23 the whole county is in `geneseemetro`, total value only; see the Kent / Genesee row.) Franklin: the City of Columbus "Central Ohio Parcels" layer carries the whole Franklin Auditor roll; county mode adds owner keywords for other cities, villages, townships, school boards. Tulsa: INCOG Parcels_TulsaCo. Parity, city part vs legacy: Minneapolis 0.00%; St. Paul land −0.01% / market −0.06%; Detroit −0.08% / −0.15%; Flint −0.08% / −0.08%; Tulsa +0.5% / −0.3%; Columbus land −1.2% / market +5.9% / area −7.3%: matched parcels land +2.4%, market +10% (the layer carries newer values than the published file), and 4,837 published PIDs no longer exist in the source (splits/merges/retirements). Fixed on the way (both modes): GDAL 3.12 follows `exceededTransferLimit` as a paging URL and fails, so pages are parsed with `from_features` or stripped first; pandas 3 keeps NaN through `astype(str)`, which broke "nan" string checks (Tulsa county no longer unions 5,540 account-less polygons; Columbus drops its valueless GIS-only polygons as intended). |
| Chicago (Cook); South Bend (St. Joseph IN); Morgantown (Monongalia WV) | their own | **Baked** (2026-12-10), group D batch 4: `chicagometro`, `southbendmetro`, `morgantownmetro` (plus the Wayne re-bake above). **Cook**: `run_chicago.py` county mode, the same sources as the city build on datacatalog.cookcountyil.gov: geometry "ccgisdata - Parcel 2021" (77tz-riq7, all 1.43M rows, the newest parcel polygons on that portal; newer ones are only on Cook's ArcGIS hosts), values "Assessor - Assessed Values" (uzyt-m557), newest certified year per PIN (2025, else 2024) divided by the class level of assessment (10/20/25%). Cook reassesses one triad a year, so the values mix reassessment years exactly as the County's roll does. Exempt classes and valueless PINs dropped; condo units summed onto the pin10 footprint. 93.0% of footprints get a value. The Chicago part matches the city build (all 551,518 city PINs, same values). Illinois splits suburban schools into elementary + high-school districts, so `region_tagging` now falls back to TIGER ELSD under `school_district` and `chicagometro` also carries `school_district_secondary` (unified, else SCSD). **St. Joseph**: `run_southbend.py` (St. Joseph County Auditor layer on gis.southbendin.gov); land = REALLANDVA, market = land + REALIMPROV; class 600–699 / zero AV exempt. **Monongalia**: `run_morgantown.py` (Monongalia County AGOL layer, appraised values at 100%); WVU and public owners dropped as exempt; land use from the published Morgantown categories by parcel id, else Vacant/Other (the WV IAS API path needs a key we don't have). Parity, city part vs legacy: Chicago land +0.1% / market +0.15% (Census place vs city PIN list); South Bend rows +0.9%, land +1.3%, market −15% (exempt parcels dropped + lower improvement values in the live layer); Morgantown rows −2.2%, land −24%, market −58% (WVU/public parcels dropped, ~$2.6B; matched parcels +1%). Not done: Rochester + Syracuse (`run_rochester.py`, `run_syracuse.py`, `ny_rps.py`; need gisservices.its.ny.gov) and Bellingham (`run_bellingham.py`; needs wcgis.whatcomcounty.us). |
| Atlanta, Sandy Springs, South Fulton (Fulton + DeKalb GA; civicmapper#117) | Fulton, DeKalb (College Park partly in Clayton, Doraville 2% in Gwinnett: not loaded) | **Baked** (`atlantametro`, 2026-12-19, dev). New place, no legacy build. Fulton: `fulton_county.py` (from #117, transform rewritten) on the assessor's basemap layer 105, labelled TaxYear 2027 on every Fulton layer (no 2026 layer is published; likely the working year carrying 2026 values). 303,381 parcels, land $69.75B. Fulton draws condo units as 100 sq ft placeholder squares stacked where the building stands, mostly in ground the parcel map leaves undrawn: `merge_stubs` puts 30k units on 505 developments (host parcel, or the empty lot around them less street right-of-way); garden condos stacked on one polygon are summed. DeKalb: `dekalb_county.py` on the 2025 roll (`Tax_Parcels_2025`; the 2026 layer has no land split), 219,304 parcels, land $29.82B. Shared GA helpers in `ga_common.py` (condo merge onto common areas, sliver hiding). Gwinnett stays in `gwinnettmetro`. |
| Bellingham (Whatcom WA) | their own | **Baked** (2026-12-10), group D batch 5: `bellinghammetro` (Whatcom County, 93,972 parcels, land $27.7B). `run_bellingham.py` reads the Whatcom County Assessor "Tax Parcels" layer on wcgis.whatcomcounty.us (gis.whatcomcounty.us resets TLS from here); exempt = taxable_val_total <= 0 (EX / U500). The published Bellingham file covered more than the city: 99.2% of its 41,021 rows match a current polygon, land +4.1% on those. The city's 25 neighborhoods ride as a local layer. **Same batch:** Wayne now uses the county's live Parcels_AssessmentData polygons (edited 2026-10) instead of the 2018 shapefile, 96.3% of non-Detroit records matched (was 79%); Michigan jurisdictions come from COUSUB like PA (43 Wayne units, townships named "<X> Township"; `Source.covers` still reads Census places via `region_tagging.places`); `tulsametro` re-tagged so the ELSD fallback fills Keystone (1,481 parcels); `lacounty` re-baked with `school_district` (76) + `school_district_secondary` (57). **Cook** county mode now takes geometry from the Cook County Assessor's own parcel layer (CookViewer3_Parcel on services2.arcgis.com, CUR='Y', edited 2026-12; 1,417,774 PIN10s; its id query caps at 1M so ids are paged by OBJECTID) instead of the 2021 Socrata layer; values unchanged. 93.2% of footprints get a value; 1,320,668 parcels after exemptions (was 1,315,376), land $168.7B (was $166.6B), market $743.6B (was $730.8B). On the 1.29M PINs in both builds land is identical ($150.4B) and areas agree within 0.1%; the difference is ~26k newer PINs (subdivisions, re-PINs) vs ~21k retired ones. Chicago part 554,015 parcels, land $84.8B (was 551,965, $83.9B). The city build still uses the 2021 layer. Not done: Rochester + Syracuse (gisservices.its.ny.gov answers every request with an empty reply). |
| Rochester (Monroe NY); Syracuse (Onondaga NY) | their own | **Baked** (2026-12-11), group D, city-only like Providence: `rochestermetro`, `syracusemetro`. The NYS Tax Parcels layer that would cover the rest of each county (gisservices.its.ny.gov) answers every request with an empty reply, so each county holds only its city's legacy roll (`_legacy_frame(..., slim=True)`: canonical columns only, so Syracuse's raw street number/name and id columns are not carried) and its other towns stay empty. Values are the cities' own assessments as in the legacy builds (Rochester unequalized AV; no full-market column in either). Parity vs legacy: Rochester land $1,150,052,061 and improvement $14.051B identical (64,160 parcels: 688 stacked rows collapsed onto 89 lots, 3 exempt dropped); Syracuse identical to the legacy non-exempt rows (34,008 parcels, land $609.7M, improvement $2.387B; the legacy file also carried 5,711 exempt rows, which the app already left out of its totals). Legacy parking lots reused (the legacy builds already mark Parking Lot parcels, so no `--mark-parking-lots`). New: the stray rule also considers the synthetic "Unincorporated <County>" region (the county minus Census places), so a city-only source's edge parcels just over the Census line stay in the city (103 Rochester parcels, median 20 m out). Views: `v-rochester`, `v-syracuse`. To widen to the whole counties: put the NYS Tax Parcels Public files for Monroe + Onondaga in raw-sources and switch to `run_rochester.py` / `run_syracuse.py` county mode. |
| Tallinn (Estonia); Copenhagen (Denmark, pending) | their own | **Tallinn baked** (2026-12-11), group G: `tallinnmetro`, the second non-US bake after Oslo. `regions_intl` gains Estonia (omavalitsused from Maa- ja Ruumiamet, formerly Maa-amet; geoportaal.maaamet.ee now redirects to geoportaal.maaruum.ee) and Denmark (DAGI kommuner via Dataforsyningen). `ee-0784` Tallinn takes the legacy `tallinn` build (Maa-amet national cadastre, maksustamishind = assessed LAND value; Estonia has no building value) through `_legacy_frame`; its 8 linnaosad ride as a local layer (`tallinn-district-overlay.geojson`). Parity: identical to legacy, 38,616 parcels, EUR 12.876B land; 3 parcels on district edges re-tag to the neighbouring linnaosa. Parking is the legacy lots (5,461); `--mark-parking-lots` is skipped because it needs an improvement value and the legacy build already marks 2,903 parcels Parking Lot. View `v-tallinn` (replaces `tallinn`). **Copenhagen is registered but not baked**: `dk-0101` København + `dk-0147` Frederiksberg over the legacy `copenhagen` build, parish (sogn) overlay dissolved from that build, legacy parking in place. Blocked on the Danish boundaries: Dataforsyningen moved to a new platform (late 2026); the old `api.dataforsyningen.dk/kommuner` and DAGI WFS refuse new-platform API keys (403), and the new Download-API (download.dataforsyningen.dk, `Authorization: Bearer <API key>`) returned 502 from here on 2026-12-11. The views `v-copenhagen` (no focus: both kommuner) and `v-frederiksberg` land with the bake. County slugs now transliterate (København -> `koebenhavn-hovedstaden`) instead of dropping letters. |
| Salt Lake City, West Valley City, West Jordan (Salt Lake County UT) | their own | **Baked** (2026-12-11), county-first (no legacy city): `saltlakemetro` (Salt Lake County, 313,504 parcels, land $103.3B, market $308.8B; Salt Lake City part 51,049 parcels, land $26.1B). Source `saltlake_county.py`: UGRC's `Parcels_SaltLake_LIR` sheet (2026 roll, CURRENT_ASOF 2026-09-29). Unlike Utah County's sheet (run_provo.py), value coverage is complete: ~300 of 393k classed rows lack land value. Salt Lake County values exempt property at market, so exempt = PROP_CLASS `Tax Exempt*` or any TAXEXEMPT_TYPE, except Greenbelt (its 'Other' marks the farmland-assessment reduction). Condo units are ~75 sqft placeholder squares (0.01 deed ac) carrying their own land value: 50,328 units in 1,406 plats (book+page+block, first 7 digits of the parcel id) merged onto the plat's common-area parcel; 7,661 units in 350 plats with no common parcel (the land is an unparcelled gap, e.g. Aspen Plaza, Sandy) grown into the gap, never into other parcels or Overture road ROW. Land totals are unchanged by the merges. Known residue: downtown high-rise condos sum to very high land $/sqft on their real lot (99 West: $61.5M on 0.31 ac); that is the assessor's per-unit land allocation, published as is. Not verified against the assessor's own pages: slco.org / apps.saltlakecounty.gov are blocked from the build host, so the parcel links are unchecked. Views: v-saltlakecounty, v-saltlakecity, v-westvalleycity, v-westjordan (map_places.py). |
| Bloomington, Normal (McLean County IL) | their own | **Baked** (2026-12-11), county-first (no legacy city), city-only like Rochester: `bloomingtonnormal` (McLean County holds only the City of Bloomington and the Town of Normal; its other townships, villages and farmland stay empty). Source `mclean_county.py`: the parcel files assembled for the Bloomington–Normal land value work in the CLE `landslide` repo (`cities/mclean_il_shared`, copied to `data/jurisidictions/data/mclean/`): 2026 Supervisor of Assessments AV, pre-Board of Review, on McLean County GIS parcels; Bloomington from the City of Bloomington Township Assessor, Normal from the county DevNet portal (Normal Township + annexed Towanda / Dry Grove, incl. the Rivian plant). Illinois outside Cook assesses at one third of market, so values = AV × 3 (the views' dictionary says so). Condo units share their building's polygon (`geo_pin`) and are summed onto it: 2,154 unit rows → 254 buildings. Class 0090 / exempt / state-assessed dropped (827). 39,309 parcels; AV land $970.0M, building $3,891.3M (identical to the landslide README totals, less exempt rows); land $/sqft p99 $14.86, max $91. Tiles verified (`verify_pmtiles_attributes.py`: every parcel and r11 hex matches). Inputs stored in raw-sources `us/us-il/17113-mclean/2026/` (landslide @ f4db214, with its README). Checked 2026-12-11: exemptions: every exempt parcel in both rolls carries $0 except 3 Bloomington 0090 rows ($293K AV), so nothing exempt leaks through on value; Bloomington's 62 zero-rate rows (tax code 4060) are private downtown homes and condos, kept. Condos: each unit is its own PIN (no repeats), no base-PIN (…000) row sits in any group, every group has one shape, so the sum is right; condo land $/sqft p50 $5.61 vs $5.88 for other parcels. The top three (212 N Center, 318 N Main, 221 E Front: $62–91 vs ~$9 on their blocks) are downtown buildings whose per-unit land shares stack on a small lot, published as is (Salt Lake 99 West precedent). Normal's class 0041 is a model home (35 ILCS 200/10-25), not a condo. Parking: Overture (`--overture-only`), 276 lots, 480 ac, 28 parcels tagged Parking Lot. Views `v-bloomington`, `v-normal`, `v-bloomingtonnormal` (county view, focus = McLean County, so it opens on the whole county). On the picker map, `v-bloomingtonnormal` takes the one dot ("Bloomington–Normal") in place of the two towns (`map_places.COMBINED`). Not yet in: the rest of McLean County. |
| Raleigh, Cary and the rest of Wake County (NC) | their own | **Baked** (2026-12-11), county-first (no legacy city): `raleighmetro` (Wake County, 414,967 parcels, land $88.3B, improvements $199.5B; Raleigh 132,270 parcels). Source `wake_county.py`, which replaces the unmerged single-city `run_raleigh.py` (branch claude/adoring-keller-2b8b72) and keeps its data handling without the city clip: Wake County GIS parcels (maps.wake.gov, whole county, 440,083 rows, owner fields not requested) plus the Tax Administration fixed-width roll (RealEstData12092026, stored in raw-sources `us/us-nc/37183-wake/2024/`). Values are the Jan 1 2024 reappraisal at 100% of market; the next reappraisal is effective Jan 1 2027 and then every two years, so plan a rebuild then. Condo units and leaseholds with no polygon (18,166 roll records, $10.6B building) are summed onto their host PIN (exact key); Wake values condo units as all building, so condo masters carry the assessor's ~$0 land (not imputed, §6c'). Exempt: billing class 3 (7,340) and HOA common area (16,025, condo masters kept); utilities dropped. TYPE_AND_USE 72 ("MOBILE") is a manufactured home on its own lot (Single Family); only LAND_CLASS MHP is a park. Deed acres vs polygon: median ratio 1.000; 11 records at >= 20x their polygon flagged likely_remnant. Singularity sweep: 819 flagged, 754 of them footprint-sized fee-simple townhome lots with a flat per-lot land price, published as is. Parking: Overture, 6,957 lots, 4,444 ac, 338 parcels tagged Parking Lot. Baked with `--hex-plus` (Detail control) and region curves. Raleigh's Research Triangle Park sliver is in Durham County (not loaded), so Raleigh shows as partly loaded. Views `v-wakecounty`, `v-raleigh`, plus those `map_places.py` generates. |
| Kent County (Grand Rapids) and all of Genesee County (MI) | Kent; Genesee | **Baked, not yet uploaded** (2026-12-23): `grandrapidsmetro` (Kent, 204,579 parcels, total value $106.2B) and `geneseemetro` (Genesee, 168,210 parcels, $35.9B). **Total value only (`combined_value_only`)**: neither county publishes a land value per parcel, so values are 2 × SEV (`michigan_sev.py`). Checked for land value and found none: Kent `ParcelsPublicView`, Genesee `Parcels2025County`, every public layer in the Genesee County and City of Grand Rapids ArcGIS organisations. Kent's other parcel services need a login; BS&A Online and Kent's property search block automated access. Vacant parcels are not a shortcut: in Flint 2 × SEV is within 2% of the assessor's land value on only 33% of taxable vacant residential parcels. Check against the State Tax Commission's 2025 real-property SEV: Genesee $17.95B vs $17.955B (−0.02%); Kent $53.1B (2026 roll) vs $49.9B (2025), +6.5%, a year of growth. SEV 0 = exempt and dropped in Kent (no exemption field on the layer). Kent condo units sharing a polygon are summed; Genesee condos have their own footprint polygons, so their value per ft² reads high. `flintmetro` is **frozen**: `v-flint` keeps it because the City of Flint's own roll does have land values. No Parking tab (it prices lots at land value). To add land: get each county's equalization roll (Wayne precedent), join on parcel number, drop `combined_value_only`, then move `v-flint` over. Views: `v-kentcounty`, `v-grandrapids`, `v-geneseecounty`. |
| NYC, NYC (IBX) | the five boroughs | **Not a real overlap.** IBX is an alternate dataset for NYC itself. Leave both legacy until NYC is revisited; then the 5 boroughs come from one source (DOF). |

**Span several counties without overlapping another city** (migrate when revisited):
Austin (Travis, Williamson, Hays), Chicago (Cook, DuPage), Columbus (Franklin, Delaware),
Corpus Christi (Nueces + 2), Tulsa (Tulsa + 2), Amarillo (Potter, Randall), Greater Boston
(Suffolk, Middlesex, Norfolk), St. Louis (City + County).

**Single county, no overlap** (lowest priority): every other US city. Non-US cities migrate
when revisited, like any other legacy city ([Outside the US](#outside-the-us)): Oslo is the
pilot (`oslometro`, view `v-oslo`); Tallinn and Copenhagen need a `regions_intl` provider
(Estonian EHAK, Danish kommune codes) first.

## Outside the US

The model doesn't change outside the US; only the unit does. A non-US "county" is the country's
lowest general-purpose government that publishes one assessment roll, usually the
municipality: Oslo kommune, a Danish kommune, an Estonian omavalitsus.

- **Id:** `<iso3166-1>-<the country's own unit code>`, e.g. `no-0301`. A bare 5-digit id is a
  US FIPS code (`regions_intl.unit_country`), so the two can never collide. `County.state`
  holds the ISO 3166-2 subdivision (`03` for Oslo fylke), so `region_code` is `no-03` and
  `raw_prefix` is `no/no-03/0301-oslo/`. `County.label` is the unit's own name ("Oslo"), not
  "Oslo County".
- **Boundaries:** `regions_intl.py` stands in for TIGER. One `PROVIDERS` entry per country: a
  national file with one polygon per unit, its id and name columns, and the group label
  ("Municipality (kommune)"). Norway uses Kartverket's municipality layer (CC BY 4.0).
  `region_tagging.county_boundary` / `county_name` / `region_polygons("county")` dispatch on
  the id, so `build_county.py no-0301` and the bake's county index need no special cases.
- **Region fields:** only `county` (value: the unit's own name). Jurisdiction, congressional,
  legislative and school districts are US layers; a non-US bake sets `region_fields=("county",)`
  and the registry refuses anything else. City districts and neighbourhoods come in as
  `local_layers` like Houston's (Oslo: the 17 bydeler as `district`).
- **Display:** a non-US `Bake` sets `country` (and `combined_value_only` where the roll has
  only total value). `bake_cluster.py` writes `country`, `displayRegion`, `currencySymbol`,
  `unitSystem` (from `COUNTRY_DISPLAY`) and `combinedValueOnly` into `src/bakes/<key>.json`,
  and `normalizeView()` hands them to every view of the bake. A bake's counties must share
  one country.
- **Metric on PMTiles:** `land_value_per_sqm` is dropped from the tiles and derived in the
  browser as value / (land_area_acres × 4,046.86), the same way as the per-ft² rates; the bake
  writes its percentiles and colour curves.
- **Write the dictionary by hand.** `bake_cluster.py` only creates `dictionaries/<bake>.json`
  when it is missing, with US labels; a non-US bake needs its own labels (copy the legacy
  city's) and its `_config` pointing at the bake's PMTiles.

**Oslo (pilot, 2026-12-10).** County `no-0301`, bake `oslometro` (not `oslo`: that stem is the
legacy city's blob), view `v-oslo` (focus `county=Oslo`, `kind: city`, `stage: dev`). The source
is `run_oslo.build(write=False)`, the same ETL as the legacy city, so parity is exact: 63,717
parcels, 2,561.1 bn kr, 112,393 acres, every category 0.0%. `district` is re-tagged from the
bydel overlay by representative point, which moves a handful of parcels on bydel lines (one
Marka-edge parcel falls outside every bydel and reads "(None)"). The legacy `oslo` city is
untouched; flip it later like any other. Baked with `bake_cluster.py oslometro --tiles --hex-plus`,
so the Detail control (manual hex size, `oslometro-no-hexplus.pmtiles` + `.json`) works as on
`columbusmetro`.

**California (Prop 13).** Every place with `"state": "ca"` automatically gets the "not market land
values" notice and "assessed" wording from `viz/src/notices.ts`; no per-city setup. Keep
`land_base_year` in the parcel data and the bake's dictionary so popups can show it. After adding or
rebuilding a California bake, run `python data/scripts/build_prop13_examples.py` to refresh the local
figures in the "Why?" panel. A view without figures still gets the notice.

**Vancouver, BC (2026-12-15).** The Canadian boundary provider currently covers only
[the City of Vancouver](https://opendata.vancouver.ca/explore/assets/city-boundary/),
census subdivision `ca-5915022`. The city view is `v-vancouverbc`. The existing
`v-vancouver` and `vancouver` keys still refer to Washington.

The [property tax report](https://opendata.vancouver.ca/explore/assets/property-tax-report/)
has no explicit exemption flag. We include 2026 folios with a positive tax notice, which
can include utilities and other charges. Reported land and improvement values are
assessments in CAD. Each strata folio contributes its share. We union the
[polygon pieces](https://opendata.vancouver.ca/explore/assets/property-parcel-polygons/)
for each land coordinate, then combine coordinates sharing the same ground. A site
may have several addresses. The map displays one. Zoning does not establish vacancy.

From the repository root, run the following commands with the parking dependencies installed.

```sh
d=data/jurisidictions/data/counties/vancouver-bc
python data/jurisidictions/build_county.py ca-5915022
python data/scripts/parking_lot_extraction.py --overture-only --file "$d/vancouver-bc-parcels.parquet" --output-dir "$d/parking"
python data/jurisidictions/bake_cluster.py vancouverbc --mark-parking-lots --parking --tiles --hex-plus --version "$VERSION" --parking-version "$VERSION"
```

Set `VERSION` to a fresh cache key before rebuilding. Alongside the six printed upload
paths, publish the two `vancouverbc-bc-hexplus` files for manual hex sizes. For the
parking share, `vancouverbc-bc-land-totals.json` uses the parcel metadata's
`cityTotals.land` for both `land` and `nonExemptLand` in `citywide` and
`groups.county.Vancouver`. Both tabs thereby exclude the same tiny remnants.

### Adopting a legacy whole-county build

When a legacy build already covers whole counties (Harris, the DMV's jurisdictions), the
migration can **adopt** it instead of rebuilding from raw sources:
1. Split it by county (TIGER county polygon, representative point).
2. Add the standard region tags and `county_fips`.
3. Write it as the county parquet.

Its values and categories are the legacy build's exactly, so parity is by construction. The
next real revisit of that county (a new roll) rebuilds it properly through `build_county.py`.

## Deprecation plan (non-destructive until the very last step)

1. **Coexist (now).** Views are `v-*` and `stage: "dev"`. Legacy cities, parquets, PMTiles and blob
   objects are untouched.
2. **Parity.** For each legacy city covered by a bake:
   `python compare_view_to_legacy.py dfwnorth jurisdiction=Plano <legacy parquet>`. Rule of thumb:
   counts and value totals within 1%, no category off by more than 3%. Investigate anything bigger.
3. **Flip (one PR per city, trivially revertible).**
   - Rename `v-plano.json` to `plano.json`, so the URL key and share links keep working. Carry over `aliases`, parking fields and anything else the legacy file had, and drop `stage`.
   - Move the old `plano.json` to `data/legacy/cities/` for reference.
   - The old run script stays.
   - No blob deletes.
4. **Soak.** Leave it for N weeks on prod. Rolling back is a git revert.
5. **Retire (separate, explicit PR, only after soak).**
   - Delete the legacy run script and the legacy PMTiles and parquet blobs, listed by name in the PR.
   - Remove the `parquet_registry` entry.
   - This is the only destructive step, and it never shares a PR with a flip.

## Raw source files (Azure)

Manually downloaded inputs (certified exports, geodatabases) live in the **private** Azure container
`civicmapper-raw-sources`, never in `parquets-dev`, which is publicly readable and served by
filename. Layout, keyed like the county registry (`County.raw_prefix`):

```
civicmapper-raw-sources/
  <iso3166-1>/<iso3166-2>/<local unit id>-<name>/<tax year>/<file as downloaded>
  us/us-tx/48121-denton/2026/denton-2026-certified.zip
  us/us-tx/48121-denton/2026/nightly_geodatabase.gdb.zip
```

- The first segment is the ISO 3166-1 country (`us`), so the top level stays short. The second is
  the full **ISO 3166-2** subdivision code, lower-cased (`us-tx`, `ee/ee-37` Harju,
  `dk/dk-84` Capital Region), so a folder name is self-describing on its own.
- The local unit id is the country's own code for the unit: US county FIPS, Estonian EHAK,
  Danish or Norwegian kommune code (`no/no-03/0301-oslo/`; `County.local_id` drops the
  `no-` prefix).
- The year folder means a new roll never overwrites the last one.
- Sources fetched live (Collin CAD's ArcGIS layer) have no files here, unless the pull has to stay
  matched to a stored roll: Wake's parcel layer is pinned as a dated snapshot
  (`wake-nc-parcels-gis-2026-12-11.parquet`) next to its roll, and every build compares it with
  the live layer and logs whether upstream has moved on (`wake_county.py --check-upstream`).

## Running the pilot locally

From `data/jurisidictions/` (same venv as the other TX runs; Denton CAD's manual downloads must
already be where `denton_county.py` expects them, as for `run_denton.py`):

```bash
python build_county.py 48085 48121
```

The first run fetches the whole Collin County CCAD layer from ArcGIS and Overture roads for each
county's bbox. Both are cached under `data/jurisidictions/data/counties/<slug>/`. Expect this to
be slower than a city build; how much slower is one of the numbers we want.

```bash
python bake_cluster.py dfwnorth --tiles --wsl
```

This writes `data/jurisidictions/data/bakes/dfwnorth-tx-parcels.pmtiles` + `-metadata.json` and
refreshes the overlays and `viz/src/bakes/dfwnorth.json` (those are committed; a re-run with the
same TIGER vintage reproduces them).

Serve the archive locally. Copy the `.pmtiles` and `-metadata.json` into `viz/public/` (both are
local-only; don't commit the metadata) and create `viz/env/.env.local`:

```
VITE_PMTILES_BASE_URL=http://localhost:5173
VITE_PMTILES_LOCAL_PREFIX=dfwnorth
```

Then `start-local` and open:
- `app.html?city=v-plano`, `v-frisco`, `v-mckinney`, `v-denton`
- `app.html?city=v-collincounty`, `v-dentoncounty`
- `app.html?city=v-tx03` (partial district), `v-txhd67`

Compare against `app.html?city=plano` (legacy) and run the parity script.
