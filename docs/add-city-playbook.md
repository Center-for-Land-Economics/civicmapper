# Add A New City

This document is the end-to-end playbook for adding a new city to CivicMapper.
It is written for engineers and coding agents. The goal is that a new city can be
added without tribal knowledge.

This repo has three separate concerns:

1. Parcel ETL: find source data, clean it, classify it, exclude exempt parcels, export canonical GeoParquet.
2. App integration: register the city, add the data dictionary, optionally generate PMTiles and parking datasets.
3. Deployment: verify locally, upload to dev, validate, then promote to prod.

Use this document as the checklist.

> **County first (read before step 1).** New places are built as **counties** in
> `data/jurisidictions/county_registry.py`, and cities and districts become views over a county
> bake (`docs/county-primitive.md`). Existing single-city ("legacy") builds keep working. Migrate
> one only when you revisit it for a data change (new roll, data fix, an overlapping request),
> never as a bulk sweep. The trigger table and the migration steps are in
> `.claude/skills/add-city/SKILL.md` §0. The single-city steps below still apply to legacy
> maintenance and to the per-county row modules.

## Outcome

For a fully integrated city, you should end with:

- A city ETL notebook or script under `data/jurisidictions/`
- A canonical parcel parquet named `<city>-<state>-parcels.parquet`
- Optionally PMTiles + metadata for larger cities
- Optionally parking data under `parking/<city>-<state>-parking-lots.*`
- A city registry file `viz/src/cities/<city>.json`
- A city dictionary in `viz/src/dictionaries/<city>.json`
- A city card in [cities.html](../viz/cities.html)
- Dev deployment validated
- Prod deployment validated

## 1. Choose The City Key And Filenames

Pick these first and keep them stable:

- `city key`: lowercase slug used in URLs and code, for example `baltimore`, `nyc`, `stpaul`
- `state`: two-letter lowercase state code
- canonical parcel filename: `<city>-<state>-parcels.parquet`
- PMTiles filename: `<city>-<state>-parcels.pmtiles`
- PMTiles metadata filename: `<city>-<state>-parcels-metadata.json`
- parking filename: `<city>-<state>-parking-lots.parquet`
- parking metadata filename: `<city>-<state>-parking-lots-metadata.json`

Register the canonical naming in [parquet_registry.py](../data/parquet_registry.py) if the city is new.

## 2. Find The Source Data

### Picking a candidate in the first place

If you are choosing *which* city to add rather than working from a request, the
cheapest wins share six properties. [prospect_cities.py](../data/scripts/prospect_cities.py)
probes candidates live and scores them against exactly these:

| Property | Why it matters |
|---|---|
| city == county | §4 (the city clip) disappears — the easiest place to silently ship bad data |
| values ON the geometry layer | no join, so no N× value-inflation risk (see the skill's field notes) |
| land-use class with readable labels | §7 refined categories without inventing heuristics |
| explicit exemption field | §6 without owner-name guessing |
| under ~100k parcels | §10 PMTiles/H3/tippecanoe bake skipped entirely |
| endpoint reachable | appraisal-district GIS is frequently firewalled from CI/dev machines |

```bash
python data/scripts/prospect_cities.py --only va      # score a group
python data/scripts/prospect_cities.py --json out.json
```

Two structural classes score well because of the first row: **Virginia independent
cities** (legally outside any county) and **consolidated city-counties** (Nashville,
Anchorage, Broomfield, New Orleans…). Charlottesville, Newport News, Richmond and
Lynchburg all came from the first group.

Expect roughly one excellent candidate per ten probed, and treat the score as a
shortlist, not a verdict — **always verify the top pick by hand.** Known blind spots:
the search only sees ArcGIS Online items, so cities self-hosting their GIS are missed;
and a plausible-looking layer can still be a subset of the roll.

### What to find for a chosen city

For each city, find:

- parcel geometry source
- assessed land value source
- assessed improvement/building value source
- parcel identifier source
- parcel detail link source, if available
- exemption fields or ownership fields
- land use fields

Typical sources:

- ArcGIS FeatureServer / MapServer
- city open data portals
- county assessor portals
- state parcel datasets

Important:

- Many “city” projects actually start from a countywide or regional dataset. Restrict to the city boundary before export.
- Some cities expose city-only data already. Baltimore is an example of a city-only source.

When the source is broader than the city:

- obtain a reliable city boundary
- filter to parcels intersecting or contained by that boundary
- document the filter logic in the notebook/script

Do not assume the dataset is already city-only.

## 3. Create The ETL Notebook Or Script

Use existing notebooks as patterns:

- Denver: PMTiles large-city pattern
- NYC: PMTiles large-city pattern with explicit metadata generation
- Cincinnati / Spokane / St. Paul: parcel export plus optional parking
- Baltimore: city-specific run script plus PMTiles and parking

Recommended location:

- notebook: `data/jurisidictions/<city>.ipynb`
- optional script: `data/jurisidictions/run_<city>.py`

The ETL should be explicit and reproducible. Do not bury critical logic in ad hoc notebook cells with no comments.

## 4. Restrict To The City

If the source is countywide or larger:

- filter on jurisdiction field if the source has one
- otherwise spatially clip/filter using a city boundary

Validate before moving on:

- total row count looks plausible
- bounds look correct
- obvious neighboring municipalities are excluded

This is one of the easiest places to silently ship bad data.

## 5. Handle Condos, Duplicates, And Multi-Parcel Cases

Before classification/export, inspect duplicate parcel identifiers.

Common patterns:

- condo units duplicated on the same footprint
- multiple tax records sharing one geometry
- one assessor parcel split into multiple rows
- condo buildings or units sitting on a separate shared land parcel that has no normal assessor schedule row

Typical fix:

- detect duplicates on the parcel key, in BOTH the raw geometry layer and the value table
- **values:** sum only when the rows are distinct value records (condo units, sub-PINs). When
  one account's value is broadcast to several polygons (multi-part parcels), take `first`.
  Summing multiplies the value. Check `groupby(key)[value].nunique()`.
- keep categorical fields with a deterministic rule such as `first`
- **geometry: always `unary_union` every row with the key, before computing area.** Never
  `drop_duplicates` or keep-largest. That puts the whole value on one fragment and drops the rest
  of the footprint (Chicago, issue #22: a 64-acre PIN drawn as its 1.3-acre piece at 36× its
  neighbors' $/sqft).
- assert the final output has one row per key

See `.claude/skills/add-city/SKILL.md` §2 and §2a. Reference implementation: the `ndup` block in
`run_seattle.py`, or `run_baltimore.py` §3 (asserts the values really are broadcast before
taking `first`). (`run_austin.py` used to sum broadcast values; fixed 2026-10-02.)

Fort Collins lesson for future cities:

- some condo complexes did not fail as duplicate keys at all; the visible “tower” rows were valid child parcels sitting on top of a different shared ground parcel
- the real ground parcel sometimes had a blank/null schedule field, but in other cases it was an association/common-area parcel that looked exempt or non-taxable and would be removed by a normal exempt filter
- this means condo cleanup has to happen before you permanently disregard those parent candidates, or you will leave unit parcels floating above missing land in 3D

Short diagnostic for future cities:

- if condo rows still look wrong after duplicate-key or same-footprint collapse, search the raw geometry feed for larger polygons that spatially intersect many condo rows, even if they have blank schedules, association owners, common-area names, or non-taxable account types
- pay extra attention when the condo child rows all have zero or near-zero land square footage, or when there is an obvious missing parcel underneath the buildings in the map
- subdivision name can help confirm the pattern, but it should be a sanity check, not the only merge key; spatial overlap and shared site geometry are more reliable
- prefer a hierarchy like: shared raw ground parcel first, common-element plat second, and only then narrower fallback heuristics
- when you do exempt filtering, make sure condo parent candidates are preserved long enough to participate in the merge, then drop the leftover exempt parcels after the condo ground parcel is formed

Do not skip this step for cities with condo-heavy downtowns.

## 6. Exclude Exempt Parcels Correctly

This is mandatory. Exempt land often has distorted or unusable assessed values and will skew the map badly.

You need an `exemption_flag` field in the export.

Examples already in the repo:

- direct exemption flag from source, for example `full_exmp`, `TaxExemptYN`
- derived from category such as `E/EC`
- derived from exempt value fields such as `LANDEXMP` and `IMPREXMP`
- derived from government ownership when source coding is inconsistent

Rule:

- If a parcel is truly exempt, set `exemption_flag = 1`
- Exclude those parcels from the shipped parcel dataset unless there is a strong reason not to

Baltimore-specific lesson:

- government-owned parcels can be miscoded as commercial and have zero exempt value fields
- ownership heuristics may be necessary

At minimum, inspect:

- government-owned parcels
- schools
- parks
- utility land
- public housing
- state and federal property

Sanity checks:

- `exemption_flag` should not be all zeros unless the city truly lacks exempt data
- sample obviously public parcels manually
- compare high-value outliers; many “weird giant bars” are exempt/government records that leaked in

## 7. Build Original And Refined Property Categories

Every city needs:

- original/raw category field
- refined underutilization field

Usually these become:

- `property_land_use_category` or `PROPERTY_CATEGORY`
- `property_land_use_refined` or `property_category_refined`

The refined field is used for the main “Vacant / Parking Lot / Underdeveloped” logic.

Typical refined logic:

```python
def categorize_property_refined(row):
    cat = str(row["PROPERTY_CATEGORY"])
    if "Vacant" in cat:
        return "Vacant"
    elif "Parking" in cat:
        return "Parking Lot"
    elif row["improvement_value"] < 0.5 * (row["land_value"] + row["improvement_value"]):
        return "Underdeveloped"
    else:
        return None
```

You should adapt the original categorization to the local schema first:

- use land use code fields
- use use-group fields
- use building class codes
- use vacancy flags

The classification should be city-specific, not generic.

Always print value counts for:

- original category
- refined category

Review those counts before exporting.

## 8. Compute Canonical Fields

The app expects the canonical parcel schema documented in
[parcel-parquet-format.md](../docs/parcel-parquet-format.md).

Common fields to populate:

- `geometry`
- `exemption_flag`
- `property_land_use_category` or `PROPERTY_CATEGORY`
- `property_land_use_refined` or `property_category_refined`
- `current_full_land_value`
- `improvement_value`
- `full_market_value`
- per-sqft fields
- `TLLDIMPROV`
- `IMPR_LAND_RATIO`
- `IMPR_LAND_PCT`
- `IMPR_PCT_TOTAL`
- `link`

Notes:

- geometry must be polygonal and valid
- CRS must be `EPSG:4326`
- parcel area should be computed from geometry if the source area is unreliable
- links should point to the assessor/source record when possible

The helper [add_improvement_ratio_fields](../data/parcel_calculations.py)
should be used for the improvement/land ratio metrics.

## 9. Save The Canonical Parcel Output

Preferred local output path:

- `data/jurisidictions/data/<city>/<city>-<state>-parcels.parquet`

Also save:

- a dated parquet snapshot when useful
- raw/cache parquet if the source extraction is expensive

Use canonical names that match `data/parquet_registry.py`.

## 10. Decide Whether The City Needs PMTiles

Small and moderate cities can use the raw GeoParquet browser path.
Larger cities should use PMTiles.

Use PMTiles when any of these hold:

- **parcel count is large — rule of thumb ~100k+ parcels** (when in doubt, bake it)
- browser parsing is slow
- the full dataset makes the map unstable
- low-zoom rendering needs a pre-aggregated layer

Examples already using PMTiles: Denver, NYC, Baltimore, Houston, Austin, Dallas,
San Antonio, Detroit.

### H3 hex aggregation is the standard low-zoom layer

**Every PMTiles city ships an H3 hexagon low-zoom aggregate.** It is the default —
`parquet_to_pmtiles.py` builds the H3 `parcels_low` layer unless you explicitly pass
`--no-h3`. H3 hexes (rates area-weighted, totals summed) render cleanly when zoomed out
and avoid the artifacts of the legacy square-grid aggregate; `--no-h3` exists only to
reproduce old bakes. **Do not add a new PMTiles city without H3.**

Generate PMTiles with (H3 is on by default):

```bash
python data/scripts/parquet_to_pmtiles.py \
  --city <city> \
  --file data/jurisidictions/data/<city>/<city>-<state>-parcels.parquet \
  --drop-remnants \   # if the city sets hideRemnants:true (keeps hexes consistent)
  --wsl \             # on Windows (tippecanoe + pmtiles live in WSL)
  --upload --overwrite
```

This script:

- computes PMTiles metadata
- builds the H3 low-zoom aggregate layer (`parcels_low`)
- builds `parcels_under` — the underutilized subset (Vacant / Parking Lot / Underdeveloped)
  tiled across ALL zooms, so the "Vacant & Underdeveloped" tab renders when zoomed out
  (the full parcel layer can't tile low-zoom; the subset is small enough that it can)
- creates `.pmtiles` (H3 hexes z0–12 + full parcels z13–14 + `parcels_under` z2–14, tile-joined)
- uploads PMTiles + metadata to blob storage

Verify the bake contains all three layers before uploading:

```bash
pmtiles show --metadata <file>.pmtiles   # expect vector_layers:
#   parcels (z13-14), parcels_low (z0-12), parcels_under (z2-14)
# NOTE: for most cities the bake prunes the r12 hex band (finer than the median parcel)
# and hands off early: parcels (z12-14), parcels_low (z0-11). The bake log prints the
# decided ladder, and the metadata JSON's `parcelMinZoom` (which the frontend prefers
# over the dictionary's static 13) must match. See docs/pmtiles-h3-hexagons.md.
```

The metadata JSON gets `"underutilizedSourceLayer": "parcels_under"`, which the frontend
reads to point the underutilized tab at the all-zoom subset (older bakes lacking the key
fall back to the z13+ `parcels` layer, so re-bake to give that tab low-zoom rendering).

If a city looks bad fully zoomed out, tune the H3 zoom bands / resolutions in:

- [parquet_to_pmtiles.py](../data/scripts/parquet_to_pmtiles.py) (`H3_RESOLUTIONS`, `H3_ZOOM_BANDS`)
- city dictionary `_config` (`lowZoomFadeStart`/`lowZoomFadeEnd`/`parcelMinZoom`)

## 11. Optional: Run The Surface Parking Pipeline

Parking is a separate dataset and page. It is not derived automatically from parcel ETL.

Output location:

- `data/parking/<city>/`

Primary script:

- [parking_lot_extraction.py](../data/scripts/parking_lot_extraction.py)

Two modes:

- full NAIP + ML segmentation pipeline (recommended — OSM-only badly undercounts parking
  outside well-mapped downtowns). Default-on quality steps: NIR vegetation strip, OSM road
  removal, and a parcel-context false-positive flag. Needs the `data/.venv` GPU env; see
  `data/scripts/parking_lot_extraction.py` and `data/scripts/cloud_bootstrap.sh` for setup
  (including the Windows NAIP-fetch DNS workaround baked into the fetch path).
- `--osm-only` fast fallback (what all shipped cities currently use).

Examples:

```bash
python data/scripts/parking_lot_extraction.py --city <city> --upload --overwrite
python data/scripts/parking_lot_extraction.py --city <city> --osm-only --upload --overwrite
# disable a post-processing step if needed: --no-nir-strip / --no-remove-roads
```

Requirements for the parking UI to show:

- city has `parkingFilename` in its `viz/src/cities/<city>.json`
- city dictionary `_config.hasParkingData` is `true`
- `VITE_PARKING_ENABLED` is enabled in the build
- the parking parquet and metadata exist in blob storage under `parking/`

For county-bake views, `python scripts/audit_parking_views.py [--bake <key>]` checks all of the
above per view, plus lots in the view's focus region and lots tagged with the wrong region (exit 1
on any FAIL). Run it after every `bake_cluster.py --parking` upload.

## 12. Register The City In The Frontend

Create `viz/src/cities/<city>.json` — the registry is data-driven and discovers
every JSON in that folder via `import.meta.glob`, so this file is the ONLY
registration step (no shared source files change; the city picker card is
generated automatically). The filename minus `.json` is the city key used in
`?city=<key>` URLs. Include:

- `displayName`
- `state`
- `coords` — `[lng, lat]` map center (REQUIRED; the loader rejects the file without it)
- `filename`
- `pmtilesFilename` if using PMTiles
- `parkingFilename` if parking exists
- `devCategoryField`
- `origCategoryField`
- `aliases` if needed

See any existing file in [viz/src/cities/](../viz/src/cities/) for the shape;
the full field reference is the `CityDef` interface in
[cities.ts](../viz/src/cities.ts).

## 13. Create The Data Dictionary

Add `viz/src/dictionaries/<city>.json`.

This file does two things:

1. labels fields for UI display
2. stores city `_config`

Common `_config` keys:

- `usePmtiles`
- `pmtilesUrl`
- `pmtilesMetadataUrl`
- `hasParkingData`
- `lowZoomOpacityMultiplier`
- `lowZoomFadeStart`
- `lowZoomFadeEnd`
- city-specific smoothing or field overrides if needed

Only fields in the dictionary survive into popup rendering, so include any field you want visible in the app.

## 14. Local Verification

Start local app + API:

```bash
./start-local.sh
```

Local URLs:

- app: `http://localhost:5173/app.html?city=<city>`
- parking: `http://localhost:5173/parking.html?city=<city>`

### Preview a city that is not on the dev blob yet

`./start-local.sh` proxies `/data` at the dev blob. A city that has not been uploaded 404s, and the app reports that the dataset is not available at the live dev path yet. The parquet and PMTiles are gitignored, so a checkout of the branch does not contain them.

Build them locally, then serve the tiles from `viz/public/`.

Python dependencies and Tippecanoe installation, from the repo root:

```bash
python -m pip install -r data/requirements.txt
python data/scripts/install_tippecanoe.py
```

The installer builds tippecanoe 2.55.0 when the apt package is older. Ubuntu 24.04's 2.49.0 can write another feature's land value onto some hexes; the bake's pool-collision guard nudges those values apart, so 2.49 still bakes correctly.

`parquet_to_pmtiles.py` imports `azure.storage.blob` and `h3` even for a local bake with no upload. No Azure connection string is required for that.

Produce the parcel file, then bake PMTiles when the city uses them (see section 10; on Windows pass `--wsl` so tippecanoe and pmtiles run there):

```bash
python data/jurisidictions/run_<city>.py
python data/scripts/parquet_to_pmtiles.py --city <city> --drop-remnants
```

Copy the two bake outputs into `viz/public/` (Vite serves that folder at the site root):

- `data/jurisidictions/data/<city>/<city>-<state>-parcels.pmtiles`
- `data/jurisidictions/data/<city>/<city>-<state>-parcels-metadata.json`

`*.pmtiles` is gitignored. The metadata JSON is not, so do not commit the copy under `viz/public/`.

Point Vite at those files. Create `viz/env/.env.local` (gitignored; Vite reads env from `viz/env/`, not the package root):

```bash
VITE_PMTILES_BASE_URL=http://localhost:5173
VITE_PMTILES_LOCAL_PREFIX=<city>-<state>-parcels
```

`VITE_PMTILES_BASE_URL` must be the same origin you open in the browser. `VITE_PMTILES_LOCAL_PREFIX` limits the override to that city's `.pmtiles` and `-metadata.json`, so other cities still load from the blob. Restart `npm run dev` after writing the env file, then open `http://localhost:5173/app.html?city=<city>`.

A city that does not use PMTiles can skip the bake and the env file. Copy `<city>-<state>-parcels.parquet` into `viz/public/` instead. In dev, the app prefers that local parquet when it is present.

### Pre-deployment checklist

Before deploying, verify:

- city appears in selector / city card list
- map loads without console errors
- PMTiles city loads via proxied `/api/data/...` path
- exempt parcels are absent
- category filters work
- popup fields are correct
- parking link appears only when expected
- parking page loads when expected

Build the frontend locally:

```bash
cd viz
npm run build
```

Run API tests when backend/CORS behavior changes:

```bash
cd api
npm test
```

## 15. Dev Deployment

### Frontend

The dev frontend deploy is automatic on push to `develop` when files under `viz/**` change.

Workflow:

- [deploy-frontend-dev.yml](../.github/workflows/deploy-frontend-dev.yml)

Important build env:

- `VITE_API_BASE` / `VITE_TILE_API_URL`: the dev deploy workflow injects the
  dev API/tile endpoints (see `.github/workflows/deploy-frontend-dev.yml`)
- `VITE_PARKING_ENABLED=true`

### Backend

The dev backend deploy is automatic on push to `develop` when files under `api/**` change.

Workflow:

- [deploy-backend-dev.yml](../.github/workflows/deploy-backend-dev.yml)

### Data

Frontend/backend deploys do not upload city data automatically.
Parcel, PMTiles, and parking datasets must be uploaded explicitly to blob storage.

Dev blob targets:

- top-level parcel files: `parquets-dev/<file>`
- PMTiles files: `parquets-dev/<file>`
- parking files: `parquets-dev/parking/<file>`

After upload, validate on the dev deployment:

- `/app.html?city=<city>`
- `/parking.html?city=<city>` if parking exists

## 16. Prod Deployment

### Code

Merge `develop` into `main`, then push `main`.

That triggers:

- [deploy-frontend-prod.yml](../.github/workflows/deploy-frontend-prod.yml)
- [deploy-backend-prod.yml](../.github/workflows/deploy-backend-prod.yml)

The prod frontend workflow already builds with:

- `VITE_API_BASE=https://api.civicmapper.org`
- `VITE_TILE_API_URL=https://tiles.civicmapper.org`
- `VITE_PARKING_ENABLED=true`

### Data

Promote or upload the validated dev artifacts to `parquets-prod`.

Required prod artifacts, depending on city:

- parcel parquet
- PMTiles
- PMTiles metadata
- parking parquet
- parking metadata

Validate live prod URLs:

- `https://civicmapper.org/app.html?city=<city>`
- `https://civicmapper.org/parking.html?city=<city>`

## 17. CORS And Data Access

Do not solve city-specific deployment issues by changing Azure Blob CORS for every new file.

Current model:

- local dev can use direct blob access or Vite proxy
- deployed apps should use the API proxy for data access
- parking datasets also go through the API proxy
- PMTiles metadata and files should also go through the API proxy in deployed environments

Relevant files:

- [viz/src/config.ts](../viz/src/config.ts)
- [api/src/server.js](../api/src/server.js)
- [viz/vite.config.ts](../viz/vite.config.ts)
- [staticwebapp.config.json](../viz/public/staticwebapp.config.json)

Rules:

- new city files should be referenced through existing `/data/...` and `/data/parking/...` API proxy routes in deployed environments
- if a deployment shows CORS errors, first confirm the app is using the proxy path instead of direct blob URLs
- if you change frontend/API origins, update API allowlists and CSP/connect-src as needed

For ordinary new-city additions, no new per-city CORS configuration should be required.

## 18. Final Release Checklist

- Source data identified and documented
- City restriction applied if source is larger than the city
- Duplicate/condo logic handled
- Exempt parcels excluded correctly
- Refined categories validated
- Canonical parquet exported in `EPSG:4326`
- City registered in `parquet_registry.py`
- City registry file `viz/src/cities/<city>.json` created (with `coords`)
- City dictionary `viz/src/dictionaries/<city>.json` added (auto-discovered)
- City card added to `cities.html`
- PMTiles generated for large cities
- Parking dataset generated if needed
- Dev blob artifacts uploaded
- Dev app validated
- Prod blob artifacts promoted/uploaded
- `develop` merged to `main`
- Prod app validated

## 19. Practical Warnings

- Never assume exempt logic from one city applies to another.
- Never assume ownership fields are clean.
- Never assume a city dataset is actually city-only.
- Large cities should bias toward PMTiles.
- Parking data is a separate deployment path from parcel data.
- A city can appear in the app but still fail if:
  - dictionary import is missing
  - PMTiles metadata was not uploaded
  - parking files were uploaded but `hasParkingData` is false
  - build-time env flags were not present in the deployed bundle

When in doubt, inspect the live deployed JS bundle and the live API responses, not just local code.
