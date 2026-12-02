/**
 * Views over county bakes (docs/county-primitive.md): the frontend half of "counties are the data
 * primitive, cities / districts are views".
 *
 * A view (cities/<key>.json with `bake` + optional `focus`) loads its bake's single PMTiles archive
 * and differs from a legacy city only in what it emphasises. This module adds, for views only:
 *
 *   - focus bounds: the map opens on the focus region (bounds precomputed in src/bakes/<bake>.json),
 *   - ghost layers: regions switched off in the region panel draw as flat grey context instead of
 *     vanishing, so a city reads as "Plano, within its counties" (stats still cover only the lit
 *     regions; the ghost is purely visual),
 *   - the focus outline,
 *   - "available" outlines: other views you can jump to (cities in this bake; counties in other
 *     bakes), drawn as dashed outlines with a clickable name pill. Only places that HAVE a view are
 *     drawn, so the map never offers something you can't open,
 *   - the breadcrumb under the city name: which counties are loaded, a switcher listing every view
 *     in the bake, the value sources, and a notice when the focus is only partly loaded.
 *
 * ONE notion of "where you are": the region panel's state (active group + lit regions). The title,
 * the switcher's current marker, the focus outline, the jump labels and the URL are all derived
 * from it, and every way of moving (panel eyes, switcher, map labels, back/forward) changes it.
 * Moving to another view of the SAME bake happens in place (no reload): it just lights that
 * view's region and fits the map. The URL is ?city=<view> when the state is exactly a view's
 * focus, else ?city=<view>&g=<field>&r=<region>&r=… so any state can be shared and restored.
 *
 * Legacy cities (no `bake`) are untouched: every export is a no-op for them.
 */
import type * as maplibregl from 'maplibre-gl';
import { BAKES, CITIES, viewsInBake, type BakeDef, type CityKey } from './cities';
import { SELECTED_CITY } from './config';
import * as jurisdiction from './jurisdiction';

const GHOST_LOW = 'view-ghost-low';
const GHOST = 'view-ghost';
const FOCUS_SRC = 'view-focus';
const AVAIL_SRC = 'view-available';
const AVAIL_LABEL_SRC = 'view-available-labels';

const def = CITIES[SELECTED_CITY];
const bake: BakeDef | null = def?.bake ? BAKES[def.bake] ?? null : null;

export function isView(): boolean {
  return !!bake;
}

type Bounds = [[number, number], [number, number]];

/** Union of the precomputed bounds of `regions` in `field`; null if none are known. */
function regionsBounds(field: string, regions: string[]): Bounds | null {
  const bs = regions.map(r => bake?.bounds?.[field]?.[r]).filter(Boolean) as number[][];
  if (!bs.length) return null;
  return [[Math.min(...bs.map(x => x[0])), Math.min(...bs.map(x => x[1]))],
          [Math.max(...bs.map(x => x[2])), Math.max(...bs.map(x => x[3]))]];
}

/** The place the URL asks for: ?g=<field>&r=<region>… (g alone = every region of that group),
 *  over the view's own focus. */
function urlPlace(): { field: string; regions: string[] | 'all' } | null {
  const q = new URLSearchParams(window.location.search);
  const field = q.get('g');
  const regions = q.getAll('r');
  if (field && bake?.groups.some(g => g.field === field)) return { field, regions: regions.length ? regions : 'all' };
  return def?.focus ? { field: def.focus.field, regions: [def.focus.value] } : null;
}

function allRegions(field: string): string[] { return Object.keys(bake?.bounds?.[field] || {}); }

/** [[w,s],[e,n]] the map opens on: the URL's / view's place, else the whole bake. Null for
 *  legacy cities. */
export function focusBounds(): Bounds | null {
  if (!bake) return null;
  const p = urlPlace();
  return (p && regionsBounds(p.field, p.regions === 'all' ? allRegions(p.field) : p.regions))
    ?? regionsBounds('county', allRegions('county'));
}

/** Restore a shared ?g=&r= state. Call right after the region panel is configured. */
export function applyUrlState() {
  if (!bake) return;
  const q = new URLSearchParams(window.location.search);
  const p = urlPlace();
  if (p && q.get('g')) jurisdiction.setState(p.field, p.regions);
  refresh();
}

function viewUrl(key: CityKey): string {
  const u = new URL(window.location.href);
  u.searchParams.set('city', key);
  u.searchParams.delete('g');
  u.searchParams.delete('r');
  u.hash = '';  // the camera belongs to the old view
  return u.toString();
}

/** The view key whose focus is exactly this place (a single lit region of `field`), if any. */
function viewFor(field: string, regions: string[]): CityKey | null {
  if (regions.length !== 1 || !def?.bake) return null;
  return viewsInBake(def.bake).find(k => CITIES[k].focus?.field === field
    && CITIES[k].focus?.value === regions[0]) ?? null;
}

/** The current place: active group + its lit regions in panel order. */
function currentPlace(): { field: string; regions: string[]; all: boolean } | null {
  if (!bake || !jurisdiction.isActive()) return null;
  const lit = jurisdiction.getSelected();
  const ordered = jurisdiction.getActiveRegions();
  const regions = ordered.filter(r => lit.has(r));
  return { field: jurisdiction.getActiveField(), regions, all: regions.length === ordered.length };
}

/** "Plano" / "Plano + Frisco" / "Plano + 4 more" / the bake label when everything is lit. */
function placeTitle(p: { regions: string[]; all: boolean }): string {
  if (p.all || !bake) return bake?.label ?? '';
  const r = p.regions;
  if (!r.length) return 'No areas shown';
  if (r.length <= 3) return r.join(' + ');
  return `${r[0]} + ${r.length - 1} more`;
}

let mapRef: maplibregl.Map | null = null;
/** go() sets this so the refresh its setState() triggers records a NEW history entry (back works)
 *  instead of rewriting the current one. */
let pushNext = false;

/** Re-derive everything shown from the current place; push=true records a history entry. */
function refresh(push = false) {
  const p = currentPlace();
  if (!p) return;
  // Title (what the report/PDF code reads too) and the switcher.
  const nameEl = document.getElementById('cityName');
  if (nameEl) nameEl.textContent = `${placeTitle(p)}, ${def.displayRegion ?? def.state.toUpperCase()}`;
  const here = viewFor(p.field, p.regions);
  document.querySelectorAll<HTMLElement>('#viewCrumb .vc-item').forEach(el => {
    const on = el.dataset.view === here;
    el.classList.toggle('is-current', on);
    if (on) el.setAttribute('aria-current', 'page'); else el.removeAttribute('aria-current');
  });
  const crumbLabel = document.querySelector<HTMLElement>('#viewCrumb .vc-label');
  if (crumbLabel) crumbLabel.textContent = p.all ? 'Switch place' : `in ${bake!.label}`;
  const partialEl = document.querySelector<HTMLElement>('#viewCrumb .vc-partial');
  const partial = p.all ? [] : p.regions.filter(r => bake!.partial?.[p.field]?.includes(r));
  if (partialEl) {
    partialEl.hidden = !partial.length;
    partialEl.textContent = partial.length
      ? `◐ ${partial.join(', ')} ${partial.length > 1 ? 'extend' : 'extends'} beyond ${bake!.label}; only the loaded part is shown and counted.`
      : '';
  }
  // URL: the matching view's own key, else the explicit state.
  const u = new URL(window.location.href);
  u.searchParams.delete('g');
  u.searchParams.delete('r');
  if (here) u.searchParams.set('city', here);
  else {
    u.searchParams.set('g', p.field);
    if (!p.all) for (const r of p.regions) u.searchParams.append('r', r);
  }
  push = push || pushNext;
  pushNext = false;
  if (u.toString() !== window.location.href) {
    if (push) history.pushState(null, '', u); else history.replaceState(null, '', u);
  }
  refreshMapOverlays(p);
}

/** Move to another place. Same bake: in place (light it, fit the map, history entry); another
 *  bake: a normal page load. */
function go(key: CityKey) {
  const v = CITIES[key];
  if (!v) return;
  if (v.bake !== def.bake || !v.focus) {
    window.location.href = viewUrl(key);
    return;
  }
  pushNext = true;
  if (!jurisdiction.setState(v.focus.field, [v.focus.value])) {
    pushNext = false;
    window.location.href = viewUrl(key);
    return;
  }
  fitTo(v.focus.field, [v.focus.value]);
}

function fitTo(field: string, regions: string[]) {
  const b = regionsBounds(field, regions);
  if (b && mapRef) mapRef.fitBounds(b, { padding: 40, duration: 700 });
}

/** Back / forward: re-apply the place in the URL. */
function onPopState() {
  const q = new URLSearchParams(window.location.search);
  const key = q.get('city') || '';
  const v = CITIES[key];
  let field: string | null = q.get('g');
  let regions: string[] | 'all' = q.getAll('r');
  if (field && !regions.length) regions = 'all';
  if (!field && v?.bake === def.bake && v.focus) { field = v.focus.field; regions = [v.focus.value]; }
  if (!field || !regions.length) return;
  if (jurisdiction.setState(field, regions)) fitTo(field, regions === 'all' ? allRegions(field) : regions);
}

// ── Ghost layers (context for hidden regions) ────────────────────────────────────────────────

/** Add flat grey fills under the value layers, drawing whatever the region filter hides. */
function addGhostLayers(map: maplibregl.Map, o: LayerIds) {
  if (map.getLayer(GHOST)) return;
  const low = map.getLayer(o.hexLayerId) as any;
  const hi = map.getLayer(o.parcelLayerId) as any;
  const paint = { 'fill-color': '#8b949e', 'fill-opacity': 0.32, 'fill-outline-color': 'rgba(0,0,0,0)' };
  const nothing = ['boolean', false] as any;  // until the first updateGhost()
  if (low) {
    map.addLayer({ id: GHOST_LOW, type: 'fill', source: o.sourceId, 'source-layer': 'parcels_low',
      ...(low.maxzoom != null && low.maxzoom < 24 ? { maxzoom: low.maxzoom } : {}), filter: nothing, paint } as any,
      o.hexLayerId);
  }
  map.addLayer({ id: GHOST, type: 'fill', source: o.sourceId, 'source-layer': 'parcels',
    ...(hi?.minzoom ? { minzoom: hi.minzoom } : {}), filter: nothing, paint } as any,
    low ? o.hexLayerId : o.parcelLayerId);
}

/** Point the ghost layers at the complement of the region filter `sel` (main's applyExtrusion). */
export function updateGhost(map: maplibregl.Map, sel: any | null) {
  if (!bake) return;
  const f = sel ? ['!', sel] : ['boolean', false];
  if (map.getLayer(GHOST)) map.setFilter(GHOST, f as any);
  if (map.getLayer(GHOST_LOW)) map.setFilter(GHOST_LOW, f as any);
}

// ── Overlays: focus outline + places you can jump to ─────────────────────────────────────────

const overlayCache = new Map<string, Promise<any>>();
function loadGeojson(file: string): Promise<any> {
  const url = `${import.meta.env.BASE_URL}${file}`;
  if (!overlayCache.has(url)) {
    overlayCache.set(url, fetch(url).then(r => (r.ok ? r.json() : { features: [] })).catch(() => ({ features: [] })));
  }
  return overlayCache.get(url)!;
}

function overlayFor(field: string): string | null {
  return bake?.groups.find(g => g.field === field)?.overlayUrl ?? null;
}

/** A label point for a (multi)polygon: the bbox centre of its largest part. Good enough for the
 *  pilot; swap for a pole-of-inaccessibility if labels land outside ragged city shapes. */
function labelPoint(geom: any): [number, number] | null {
  const polys: number[][][][] = geom?.type === 'Polygon' ? [geom.coordinates]
    : geom?.type === 'MultiPolygon' ? geom.coordinates : [];
  let best: [number, number] | null = null;
  let bestArea = -1;
  for (const p of polys) {
    const ring = p[0] || [];
    let w = Infinity, s = Infinity, e = -Infinity, n = -Infinity;
    for (const [x, y] of ring) { w = Math.min(w, x); e = Math.max(e, x); s = Math.min(s, y); n = Math.max(n, y); }
    const a = (e - w) * (n - s);
    if (a > bestArea) { bestArea = a; best = [(w + e) / 2, (s + n) / 2]; }
  }
  return best;
}

function addFocusOutline(map: maplibregl.Map) {
  if (map.getSource(FOCUS_SRC)) return;
  map.addSource(FOCUS_SRC, { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
  map.addLayer({ id: 'view-focus-halo', type: 'line', source: FOCUS_SRC,
    paint: { 'line-color': '#ffffff', 'line-width': 5, 'line-opacity': 0.85 } });
  map.addLayer({ id: 'view-focus-line', type: 'line', source: FOCUS_SRC,
    paint: { 'line-color': '#111827', 'line-width': 2 } });
}

let outlineGen = 0;
/** Outline the lit regions (none when everything is lit), and hide jump labels for places
 *  already lit. */
async function refreshMapOverlays(p: { field: string; regions: string[]; all: boolean }) {
  const map = mapRef;
  if (!map) return;
  const gen = ++outlineGen;
  const file = overlayFor(p.field);
  const gj = file && !p.all ? await loadGeojson(file) : { features: [] };
  if (gen !== outlineGen) return;  // a newer change won
  const lit = new Set(p.regions);
  const features = (gj.features || []).filter((x: any) => lit.has(x.properties?.name));
  (map.getSource(FOCUS_SRC) as any)?.setData({ type: 'FeatureCollection', features });
  const litViews = viewsInBake(def.bake!).filter(k => CITIES[k].focus?.field === p.field
    && lit.has(CITIES[k].focus!.value));
  for (const kind of ['county', 'city']) {
    for (const id of [`view-avail-line-${kind}`, `view-avail-label-${kind}`]) {
      if (map.getLayer(id)) {
        map.setFilter(id, ['all', ['==', ['get', 'kind'], kind],
          ['!', ['in', ['get', 'view'], ['literal', litViews]]]] as any);
      }
    }
  }
}

async function addAvailable(map: maplibregl.Map) {
  if (!bake || map.getSource(AVAIL_SRC)) return;
  const shapes: any[] = [];
  // Other views in this bake, by their focus region's outline.
  for (const key of viewsInBake(def.bake!)) {
    const v = CITIES[key];
    if (!v.focus) continue;  // lit ones are hidden by refreshMapOverlays, not dropped here
    const file = overlayFor(v.focus.field);
    if (!file) continue;
    const gj = await loadGeojson(file);
    const feat = (gj.features || []).find((x: any) => x.properties?.name === v.focus!.value);
    if (feat) shapes.push({ type: 'Feature', geometry: feat.geometry,
      properties: { view: key, label: v.displayName, kind: v.kind || (v.focus.field === 'county' ? 'county' : 'city') } });
  }
  // Counties in OTHER bakes (county-index.geojson lists every county of every bake).
  const idx = await loadGeojson('county-index.geojson');
  for (const c of idx.features || []) {
    const p = c.properties || {};
    if (p.bake === def.bake || !CITIES[p.view]) continue;
    shapes.push({ type: 'Feature', geometry: c.geometry, properties: { view: p.view, label: p.name, kind: 'county' } });
  }
  // Districts would cover the whole map with overlapping outlines; they live in the switcher only.
  const drawn = shapes.filter(s => s.properties.kind !== 'district');
  if (!drawn.length) return;
  const labels = drawn.map(s => ({ type: 'Feature', properties: s.properties,
    geometry: { type: 'Point', coordinates: labelPoint(s.geometry) } })).filter(l => l.geometry.coordinates);

  map.addSource(AVAIL_SRC, { type: 'geojson', data: { type: 'FeatureCollection', features: drawn } as any });
  map.addSource(AVAIL_LABEL_SRC, { type: 'geojson', data: { type: 'FeatureCollection', features: labels } as any });
  // Counties read at metro zoom, cities from regional zoom; both fade out once you're down in
  // the parcels (z13), where they would only be noise.
  const zoomed = (kind: string) => (kind === 'county' ? { maxzoom: 11 } : { minzoom: 9, maxzoom: 13 });
  for (const kind of ['county', 'city']) {
    map.addLayer({ id: `view-avail-line-${kind}`, type: 'line', source: AVAIL_SRC, ...zoomed(kind),
      filter: ['==', ['get', 'kind'], kind],
      paint: { 'line-color': '#475569', 'line-width': kind === 'county' ? 1.6 : 1.2, 'line-dasharray': [3, 2], 'line-opacity': 0.8 } } as any);
    map.addLayer({ id: `view-avail-hover-${kind}`, type: 'line', source: AVAIL_SRC, ...zoomed(kind),
      filter: ['==', ['get', 'view'], ''],
      paint: { 'line-color': '#2563eb', 'line-width': 3 } } as any);
    map.addLayer({ id: `view-avail-label-${kind}`, type: 'symbol', source: AVAIL_LABEL_SRC, ...zoomed(kind),
      filter: ['==', ['get', 'kind'], kind],
      layout: { 'text-field': ['concat', ['get', 'label'], '  ›'], 'text-font': ['Noto Sans Regular'],
                'text-size': kind === 'county' ? 13 : 12, 'text-allow-overlap': false, 'text-padding': 4 },
      paint: { 'text-color': '#1e3a8a', 'text-halo-color': '#ffffff', 'text-halo-width': 2 } } as any);
    const labelId = `view-avail-label-${kind}`;
    map.on('mouseenter', labelId, (e: any) => {
      map.getCanvas().style.cursor = 'pointer';
      const key = e.features?.[0]?.properties?.view || '';
      map.setFilter(`view-avail-hover-${kind}`, ['==', ['get', 'view'], key] as any);
    });
    map.on('mouseleave', labelId, () => {
      map.getCanvas().style.cursor = '';
      map.setFilter(`view-avail-hover-${kind}`, ['==', ['get', 'view'], ''] as any);
    });
    map.on('click', labelId, (e: any) => {
      const key = e.features?.[0]?.properties?.view;
      if (key && CITIES[key]) go(key);
    });
  }
}

export interface LayerIds { sourceId: string; hexLayerId: string; parcelLayerId: string }

/** Call once the PMTiles value layers exist (and the region panel is configured). */
export function initMap(map: maplibregl.Map, ids: LayerIds) {
  if (!bake) return;
  mapRef = map;
  addGhostLayers(map, ids);
  // The region filter may already be applied (applyExtrusion ran before these layers existed).
  if (jurisdiction.isActive()) updateGhost(map, jurisdiction.selectedClause());
  addFocusOutline(map);
  addAvailable(map)
    .then(() => refresh())
    .catch(err => console.warn('[views] available outlines', err));
  refresh();
}

// ── Breadcrumb + switcher ────────────────────────────────────────────────────────────────────

const KIND_TITLES: Record<string, string> = { county: 'Counties', city: 'Cities & towns', district: 'Districts' };

function esc(s: string) { return s.replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]!)); }

/** Insert the "Collin + Denton Counties ▾" line under the city name. */
export function buildBreadcrumb() {
  if (!bake) return;
  const nameEl = document.getElementById('cityName');
  if (!nameEl || document.getElementById('viewCrumb')) return;
  ensureStyle();

  const byKind: Record<string, CityKey[]> = { county: [], city: [], district: [] };
  for (const k of viewsInBake(def.bake!)) {
    const v = CITIES[k];
    const kind = v.kind || (v.focus?.field === 'county' ? 'county' : v.focus?.field === 'jurisdiction' ? 'city' : 'district');
    (byKind[kind] ||= []).push(k);
  }
  const sections = Object.entries(byKind).filter(([, ks]) => ks.length).map(([kind, ks]) => `
      <div class="vc-section">${esc(KIND_TITLES[kind] || kind)}</div>
      ${ks.map(k => `<a class="vc-item" data-view="${esc(k)}" href="${esc(viewUrl(k))}">${esc(CITIES[k].displayName)}</a>`).join('')}`).join('');
  const sources = bake.sources.map(s => `${esc(s.label)} (${s.year})`).join(' · ');
  const multiSource = new Set(bake.sources.map(s => s.label)).size > 1;

  const wrap = document.createElement('div');
  wrap.id = 'viewCrumb';
  wrap.className = 'view-crumb';
  wrap.innerHTML = `
    <button type="button" class="vc-btn" aria-expanded="false" aria-haspopup="true">
      <span class="vc-label">in ${esc(bake.label)}</span> <span aria-hidden="true">▾</span>
    </button>
    <div class="vc-partial" hidden></div>
    <div class="vc-menu" role="menu" hidden>
      ${sections}
      <div class="vc-foot">Values: ${sources}.${multiSource
        ? ' Appraisal districts value property independently, so compare across county lines with care.' : ''}</div>
    </div>`;
  nameEl.insertAdjacentElement('afterend', wrap);

  const btn = wrap.querySelector<HTMLButtonElement>('.vc-btn')!;
  const menu = wrap.querySelector<HTMLElement>('.vc-menu')!;
  const setOpen = (open: boolean) => { menu.hidden = !open; btn.setAttribute('aria-expanded', String(open)); };
  btn.addEventListener('click', (e) => { e.stopPropagation(); setOpen(menu.hidden); });
  document.addEventListener('click', (e) => { if (!wrap.contains(e.target as Node)) setOpen(false); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') setOpen(false); });
  // Same-bake entries move in place; plain clicks only (new-tab / modified clicks keep the href).
  menu.addEventListener('click', (e) => {
    const a = (e.target as HTMLElement).closest<HTMLAnchorElement>('a.vc-item');
    const me = e as MouseEvent;
    if (!a || me.button !== 0 || me.metaKey || me.ctrlKey || me.shiftKey || me.altKey) return;
    e.preventDefault();
    setOpen(false);
    go(a.dataset.view as CityKey);
  });
  jurisdiction.subscribe(() => refresh(false));
  window.addEventListener('popstate', onPopState);
}

function ensureStyle() {
  if (document.getElementById('view-crumb-style')) return;
  const st = document.createElement('style');
  st.id = 'view-crumb-style';
  st.textContent = `
    .view-crumb { position: relative; margin-top: -6px; }
    .view-crumb .vc-btn { border: none; background: none; padding: 0; cursor: pointer; font: inherit;
      font-size: var(--text-sm, 13px); color: var(--text-secondary, #475569); }
    .view-crumb .vc-btn:hover { color: var(--accent-primary, #2563eb); text-decoration: underline; }
    .view-crumb .vc-partial { font-size: var(--text-xs, 12px); color: var(--text-tertiary, #64748b); margin-top: 2px; }
    .view-crumb .vc-menu { position: absolute; z-index: var(--z-dropdown, 1000); top: calc(100% + 4px); left: 0;
      min-width: 240px; max-height: 60vh; overflow-y: auto; padding: 6px 0;
      background: var(--bg-elevated, #fff); border: 1px solid var(--border-default, #d8dee9);
      border-radius: var(--radius-md, 8px); box-shadow: var(--shadow-lg, 0 8px 24px rgba(0,0,0,.15)); }
    .view-crumb .vc-section { font-size: var(--text-xs, 12px); font-weight: 600; text-transform: uppercase;
      letter-spacing: .04em; color: var(--text-tertiary, #64748b); padding: 8px 12px 2px; }
    .view-crumb .vc-item { display: block; padding: 4px 12px; font-size: var(--text-sm, 13px);
      color: var(--text-primary, #0f172a); text-decoration: none; }
    .view-crumb a.vc-item:hover { background: var(--bg-surface, #f1f5f9); }
    .view-crumb .vc-partial[hidden] { display: none; }
    .view-crumb .vc-item.is-current { font-weight: 600; }
    .view-crumb .vc-item.is-current::before { content: '● '; color: var(--accent-primary, #2563eb); }
    .view-crumb .vc-foot { font-size: var(--text-xs, 12px); color: var(--text-tertiary, #64748b);
      border-top: 1px solid var(--border-default, #d8dee9); margin-top: 6px; padding: 8px 12px 2px; line-height: 1.35; }`;
  document.head.appendChild(st);
}
