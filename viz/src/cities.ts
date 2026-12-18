/**
 * City registry — data-driven.
 *
 * Each city is a JSON file at ./cities/<key>.json holding its CityDef fields plus
 * `coords` ([lng, lat] map center). To add a city: drop in cities/<key>.json and
 * dictionaries/<key>.json — no shared-file edits needed. The filename (minus .json)
 * is the city key used in ?city=<key> URLs.
 *
 * A private/extra city pack can be injected by copying additional <key>.json files
 * into src/cities/ (+ dictionaries) before build; nothing else needs to change.
 */

export type CityKey = string;

export interface CityDef {
  /** Human-readable display name. */
  displayName: string;
  /** Two-letter state code (US) or country code (non-US, e.g. 'ee'). Used for the picker label. */
  state: string;
  /** Currency symbol for value formatting. Defaults to '$'. Set '€' for euro-denominated cities. */
  currencySymbol?: string;
  /** Overrides the region shown in the picker label ("<displayName>, <region>"). Defaults to the
   *  uppercased two-letter `state` (US style, e.g. "MD"). Set to a full name for non-US cities
   *  (e.g. "Estonia") so the label reads "Tallinn, Estonia" rather than "Tallinn, EE". */
  displayRegion?: string;
  /** Area unit system for value-per-area + area displays. Defaults to 'imperial' (per sqft / acres).
   *  'metric' shows per m² / hectares (non-US cities). */
  unitSystem?: 'imperial' | 'metric';
  /** The source has ONLY a single combined/total assessed value — no land-vs-building split
   *  (e.g. Oslo: the eiendomsskatt `skattegrunnlag` is total property value; Norway publishes no
   *  land valuation). The value still lives in REALLANDVA (the required field), but it is TOTAL
   *  value, so the UI must never call it "land value": the headline blurb says "total assessed
   *  value", and the meaningless land/improvement-split rows + metrics are suppressed. */
  combinedValueOnly?: boolean;
  /** Parquet filename in blob storage (top-level). */
  filename: string;
  /** PMTiles filename in blob storage, if generated. Leave undefined for smaller cities. */
  pmtilesFilename?: string;
  /** Optional cache-busting token appended to PMTiles + its metadata requests.
   *  Bump on every re-bake/re-upload so the API proxy / CDN serves the fresh file. */
  pmtilesVersion?: string;
  /** When true, hide the "Vacant & Underdeveloped" analysis tab for this city. Defaults to enabled. */
  hideUnderutilized?: boolean;
  /** When true, hide tiny sub-500-sqft sliver remnants (likely_remnant=1) whose per-sqft
   *  values are meaningless (a real account value sitting on a fragment polygon). */
  hideRemnants?: boolean;
  /** Dev-only city: never listed in the city picker, and on a deployed host it won't load even
   *  via ?city=<key> (falls back to the default). Reachable only on localhost via ?city=<key>. */
  devOnly?: boolean;
  /** Rollout stage. 'dev': loads on localhost AND the dev deployment (VITE_DEPLOY_ENV=dev), listed
   *  there in the picker under its state (see cities-page.ts for which get a map dot); never loads on prod (falls back to
   *  the default). Omit once the city is live everywhere. See cityAvailable(). */
  stage?: 'dev';
  /** Parking lot parquet filename inside the parking/ subfolder, or undefined if not available. */
  parkingFilename?: string;
  /** Optional cache-busting token appended to parking dataset requests. */
  parkingVersion?: string;
  /** Satellite-detected parking layer (model output with per-lot evidence), offered next to the
   *  OSM layer by a source switch on the parking page. Filename inside parking/, plus its own
   *  cache-busting token. */
  parkingModelFilename?: string;
  parkingModelVersion?: string;
  /** Aerial basemap option for the parking map: NAIP imagery of this year, tiled on demand by
   *  Microsoft Planetary Computer (the same imagery the parking model reads). */
  aerialImagery?: { collection: 'naip'; year: number; label?: string };
  /** Field holding the refined development category used for primary coloring/filtering. */
  devCategoryField: string;
  /** Field holding the original/raw land use category from the source data. */
  origCategoryField: string;
  /** URL-slug aliases that also resolve to this city (lower-cased). */
  aliases?: string[];
  /** Name of the parcel property holding the municipal jurisdiction tag (e.g. "jurisdiction").
   *  When set (and no jurisdictionGroups), the single-group de-emphasis treatment is enabled. */
  jurisdictionField?: string;
  /** The jurisdiction shown normally by default; all others are de-emphasized. */
  primaryJurisdiction?: string;
  /** Multiple region grouping schemes the user can switch between (e.g. municipal jurisdiction,
   *  council district, neighborhood). Each `field` is a categorical parcel/hex property; the bake
   *  emits a region->count map per field under metadata.groups. Takes precedence over
   *  jurisdictionField when present. `defaultMode` sets the initial selection for that group. */
  jurisdictionGroups?: Array<{
    field: string;
    label: string;
    primary?: string;
    defaultMode?: 'all' | 'primaryOnly';
    /** Static GeoJSON of this group's region boundaries (served from viz/public via
     *  import.meta.env.BASE_URL). Drives the 2D "Overlays" layer. */
    overlayUrl?: string;
    /** One muted line under the region list (e.g. how parcels were assigned to regions). */
    note?: string;
    /** Regions only partly inside the loaded data (marked in the list). */
    partial?: string[];
  }>;
  /** Optional rail transit overlay (lines colored by route + station markers) drawn on top of
   *  the parcel map, toggled by a "Show <label> stations & lines" checkbox. Both files are static
   *  GeoJSONs in viz/public. See transit.ts. */
  transitOverlay?: {
    lines: string;
    stations: string;
    label?: string;
  };
  /** VIEW over a county bake (docs/county-primitive.md). Names a bake in src/bakes/<key>.json;
   *  normalizeView() then fills filename / pmtilesFilename / pmtilesVersion / jurisdictionGroups /
   *  the dictionary from it, so a view file only says WHAT to look at. */
  bake?: string;
  /** The region this view is about, e.g. {field:'jurisdiction', value:'Plano'}. Its group is shown
   *  first with only the focus region lit (the rest of the bake drawn as grey context), the map
   *  opens on its bounds, and its outline is drawn. Omit for a whole-bake view. */
  focus?: { field: string; value: string };
  /** Initial camera for a city whose boundary extends well beyond its urban area. */
  openingBounds?: [[number, number], [number, number]];
  /** Legacy city keys this view stands in for, when they aren't simply its own key minus 'v-'
   *  (v-plano replaces plano without saying so). Wherever the view may load, the legacy city is
   *  left out of the picker and ?city=<legacy> opens the view instead. See replacementFor(). */
  replaces?: string[];
  /** What kind of place the view is; groups the breadcrumb switcher (and, later, the picker). */
  kind?: 'county' | 'city' | 'district';
  /** Dictionary file key (src/dictionaries/<key>.json) when it isn't the city key (views share
   *  their bake's dictionary). */
  dictionaryKey?: string;
  /** Display-only override of the default ("Auto") hex size, from the bake: H3 resolution ->
   *  [minzoom, maxzoom] tile zooms where Auto draws that resolution from the Detail (hexplus)
   *  archive instead of the baked pyramid. See hexSize.ts. */
  autoHexBands?: Record<string, [number, number]>;
  /** Free-form provenance/engineering notes carried over from the old inline comments.
   *  Not used by the app — documentation that travels with the city config. */
  notes?: string[];
}

type CityFile = CityDef & { coords: [number, number] };

/** A county bake (generated by data/jurisidictions/bake_cluster.py): one PMTiles archive holding
 *  several whole counties, shared by every county / city / district view inside it. */
export interface BakeDef {
  label: string;
  state: string;
  /** Outside the US (bake_cluster.py COUNTRY_DISPLAY): the counties' ISO 3166-1 code and how
   *  its views show values and areas. Each fills the view field of the same name. */
  country?: string;
  displayRegion?: string;
  currencySymbol?: string;
  unitSystem?: 'imperial' | 'metric';
  combinedValueOnly?: boolean;
  filename: string;
  pmtilesFilename: string;
  pmtilesVersion: string;
  /** Bake.auto_hex_bands (county_registry.py): see CityDef.autoHexBands. */
  autoHexBands?: Record<string, [number, number]>;
  /** Merged parking lots of the bake's counties (bake_cluster.py --parking), when baked. */
  parkingFilename?: string;
  parkingVersion?: string;
  counties: Array<{ fips: string; name: string; view: string }>;
  sources: Array<{ label: string; year: number; county: string }>;
  groups: Array<{ field: string; label: string; overlayUrl: string }>;
  /** field -> region names only partly inside the bake (e.g. a congressional district that
   *  reaches into a county we haven't loaded). */
  partial: Record<string, string[]>;
  /** field -> region -> [w, s, e, n]. */
  bounds: Record<string, Record<string, [number, number, number, number]>>;
}

const bakeModules = import.meta.glob<{ default: BakeDef }>('./bakes/*.json', { eager: true });
export const BAKES: Record<string, BakeDef> = {};
for (const [path, mod] of Object.entries(bakeModules)) {
  BAKES[path.replace('./bakes/', '').replace('.json', '')] = mod.default;
}

/** Shown under every region list of a county bake (Decision 2.3 in docs/county-primitive.md). */
const REGION_ASSIGNMENT_NOTE =
  'Each parcel counts toward the one region its center falls in, so totals along boundaries are approximate.';

/** Fill a view's data fields from its bake. Explicit fields in the view file win. */
function normalizeView(key: string, def: CityDef): CityDef {
  if (!def.bake) return def;
  const bake = BAKES[def.bake];
  if (!bake) throw new Error(`cities/${key}.json names bake '${def.bake}', but src/bakes/${def.bake}.json is missing`);
  const focus = def.focus;
  if (focus && !bake.groups.some(g => g.field === focus.field)) {
    throw new Error(`cities/${key}.json focuses on '${focus.field}', which bake '${def.bake}' does not have`);
  }
  // Focus group first (it is the active group on load), the rest in bake order.
  const groups = [...bake.groups].sort((a, b) =>
    Number(b.field === focus?.field) - Number(a.field === focus?.field));
  return {
    ...def,
    filename: def.filename ?? bake.filename,
    pmtilesFilename: def.pmtilesFilename ?? bake.pmtilesFilename,
    pmtilesVersion: def.pmtilesVersion ?? bake.pmtilesVersion,
    parkingFilename: def.parkingFilename ?? bake.parkingFilename,
    parkingVersion: def.parkingVersion ?? bake.parkingVersion,
    dictionaryKey: def.dictionaryKey ?? def.bake,
    displayRegion: def.displayRegion ?? bake.displayRegion,
    currencySymbol: def.currencySymbol ?? bake.currencySymbol,
    unitSystem: def.unitSystem ?? bake.unitSystem,
    combinedValueOnly: def.combinedValueOnly ?? bake.combinedValueOnly,
    autoHexBands: def.autoHexBands ?? bake.autoHexBands,
    devCategoryField: def.devCategoryField ?? 'property_land_use_refined',
    origCategoryField: def.origCategoryField ?? 'property_land_use_category',
    jurisdictionGroups: def.jurisdictionGroups ?? groups.map(g => ({
      field: g.field,
      label: g.label,
      overlayUrl: g.overlayUrl,
      ...(focus && g.field === focus.field
        ? { primary: focus.value, defaultMode: 'primaryOnly' as const }
        : { defaultMode: 'all' as const }),
      note: REGION_ASSIGNMENT_NOTE,
      partial: bake.partial?.[g.field] ?? [],
    })),
  };
}

const cityModules = import.meta.glob<{ default: CityFile }>('./cities/*.json', { eager: true });

export const CITIES: Record<CityKey, CityDef> = {};
/** [lng, lat] map center per city. */
export const CITY_COORDS: Record<CityKey, [number, number]> = {};

for (const [path, mod] of Object.entries(cityModules)) {
  const key = path.replace('./cities/', '').replace('.json', '');
  const { coords, ...def } = mod.default;
  if (!Array.isArray(coords) || coords.length !== 2) {
    throw new Error(`cities/${key}.json is missing a valid coords [lng, lat] pair`);
  }
  CITIES[key] = normalizeView(key, def as CityDef);
  CITY_COORDS[key] = coords;
}

/** Where this build runs: the local dev server, the dev deployment, or prod. A deployed build
 *  without VITE_DEPLOY_ENV=dev counts as prod, so an unknown host fails closed. */
export type Audience = 'local' | 'dev' | 'prod';
export function currentAudience(): Audience {
  const host = typeof window !== 'undefined' ? window.location.hostname : '';
  if (host === '' || host.includes('localhost') || host.includes('127.0.0.1')) return 'local';
  const env = String(((import.meta as any).env ?? {}).VITE_DEPLOY_ENV ?? '').trim().toLowerCase();
  return env === 'dev' ? 'dev' : 'prod';
}

/** Whether a city may load (and be listed) for this audience: devOnly = localhost only;
 *  stage 'dev' = localhost + dev deployment; otherwise everywhere. */
export function cityAvailable(key: CityKey, audience: Audience = currentAudience()): boolean {
  const def = CITIES[key];
  if (!def) return false;
  if (def.devOnly) return audience === 'local';
  if (def.stage === 'dev') return audience !== 'prod';
  return true;
}

/** Legacy city key -> the county-bake view that replaces it: v-<key> for <key>, plus any
 *  view's explicit `replaces`. Only legacy (non-bake) cities are replaced. */
export const REPLACED_BY: Record<CityKey, CityKey> = {};
for (const [key, def] of Object.entries(CITIES)) {
  if (!def.bake) continue;
  const legacy = [...(key.startsWith('v-') ? [key.slice(2)] : []), ...(def.replaces ?? [])];
  for (const l of legacy) if (CITIES[l] && !CITIES[l].bake) REPLACED_BY[l] = key;
}

/** The view to show instead of legacy city `key` for this audience, or null. The view must be
 *  allowed to load here: stage-'dev' views replace on localhost and the dev deployment, and
 *  prod keeps the legacy city until the view is promoted (stage dropped). */
export function replacementFor(key: CityKey, audience: Audience = currentAudience()): CityKey | null {
  const view = REPLACED_BY[key];
  return view && cityAvailable(view, audience) ? view : null;
}

/** Every view key sharing `bake`, in file order. */
export function viewsInBake(bake: string): CityKey[] {
  return CITY_KEYS.filter(k => CITIES[k].bake === bake);
}

/** Full state names keyed by the two-letter code used in CityDef.state. */
export const STATE_NAMES: Record<string, string> = {
  ak: 'Alaska', ca: 'California', co: 'Colorado', ct: 'Connecticut', dc: 'District of Columbia', ga: 'Georgia', il: 'Illinois', in: 'Indiana', la: 'Louisiana',
  ma: 'Massachusetts', md: 'Maryland', mi: 'Michigan',
  mn: 'Minnesota', mo: 'Missouri', nc: 'North Carolina', ne: 'Nebraska', nj: 'New Jersey', nm: 'New Mexico', ny: 'New York', oh: 'Ohio', ok: 'Oklahoma',
  or: 'Oregon', pa: 'Pennsylvania', ri: 'Rhode Island', tx: 'Texas', ut: 'Utah', va: 'Virginia', wa: 'Washington', wv: 'West Virginia',
  bc: 'British Columbia, Canada', ee: 'Estonia', dk: 'Denmark', no: 'Norway'
};

/** All valid city keys. */
export const CITY_KEYS = Object.keys(CITIES) as CityKey[];

/** Canonical UI label for a city, e.g. "Fort Collins, CO". */
export function formatCityLabel(cityKey: CityKey): string {
  const city = CITIES[cityKey];
  return `${city.displayName}, ${city.displayRegion ?? city.state.toUpperCase()}`;
}

/**
 * Resolve a raw URL param value to a CityKey.
 * Handles aliases (e.g. "st-paul" → "stpaul") and case-insensitivity.
 * Returns "southbend" if the value is missing or unrecognised.
 */
export function resolveCityKey(raw: string | null | undefined): CityKey {
  const c = (raw ?? '').toLowerCase().trim();
  if (!c) return 'southbend';
  if (c in CITIES) return c as CityKey;
  // Check aliases
  for (const [key, def] of Object.entries(CITIES)) {
    if (def.aliases?.includes(c)) return key as CityKey;
  }
  return 'southbend';
}
