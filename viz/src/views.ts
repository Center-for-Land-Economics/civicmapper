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

/** [[w,s],[e,n]] of the focus region, else of the whole bake; null for legacy cities. */
export function focusBounds(): [[number, number], [number, number]] | null {
  if (!bake) return null;
  const f = def.focus;
  const b = f ? bake.bounds?.[f.field]?.[f.value] : null;
  if (b) return [[b[0], b[1]], [b[2], b[3]]];
  const all = Object.values(bake.bounds?.county || {});
  if (!all.length) return null;
  return [[Math.min(...all.map(x => x[0])), Math.min(...all.map(x => x[1]))],
          [Math.max(...all.map(x => x[2])), Math.max(...all.map(x => x[3]))]];
}

function viewUrl(key: CityKey): string {
  const u = new URL(window.location.href);
  u.searchParams.set('city', key);
  u.hash = '';  // the camera belongs to the old view
  return u.toString();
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

async function addFocusOutline(map: maplibregl.Map) {
  const f = def.focus;
  const file = f && overlayFor(f.field);
  if (!f || !file) return;
  const gj = await loadGeojson(file);
  const features = (gj.features || []).filter((x: any) => x.properties?.name === f.value);
  if (!features.length || map.getSource(FOCUS_SRC)) return;
  map.addSource(FOCUS_SRC, { type: 'geojson', data: { type: 'FeatureCollection', features } });
  map.addLayer({ id: 'view-focus-halo', type: 'line', source: FOCUS_SRC,
    paint: { 'line-color': '#ffffff', 'line-width': 5, 'line-opacity': 0.85 } });
  map.addLayer({ id: 'view-focus-line', type: 'line', source: FOCUS_SRC,
    paint: { 'line-color': '#111827', 'line-width': 2 } });
}

async function addAvailable(map: maplibregl.Map) {
  if (!bake || map.getSource(AVAIL_SRC)) return;
  const shapes: any[] = [];
  // Other views in this bake, by their focus region's outline.
  for (const key of viewsInBake(def.bake!)) {
    const v = CITIES[key];
    if (key === SELECTED_CITY || !v.focus) continue;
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
      if (key && CITIES[key]) window.location.href = viewUrl(key);
    });
  }
}

export interface LayerIds { sourceId: string; hexLayerId: string; parcelLayerId: string }

/** Call once the PMTiles value layers exist (and the region panel is configured). */
export function initMap(map: maplibregl.Map, ids: LayerIds) {
  if (!bake) return;
  addGhostLayers(map, ids);
  // The region filter may already be applied (applyExtrusion ran before these layers existed).
  if (jurisdiction.isActive()) updateGhost(map, jurisdiction.selectedClause());
  addFocusOutline(map).catch(err => console.warn('[views] focus outline', err));
  addAvailable(map).catch(err => console.warn('[views] available outlines', err));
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
      ${ks.map(k => k === SELECTED_CITY
        ? `<span class="vc-item is-current" aria-current="page">${esc(CITIES[k].displayName)}</span>`
        : `<a class="vc-item" href="${esc(viewUrl(k))}">${esc(CITIES[k].displayName)}</a>`).join('')}`).join('');
  const sources = bake.sources.map(s => `${esc(s.label)} (${s.year})`).join(' · ');
  const multiSource = new Set(bake.sources.map(s => s.label)).size > 1;

  const f = def.focus;
  const partial = f && bake.partial?.[f.field]?.includes(f.value);

  const wrap = document.createElement('div');
  wrap.id = 'viewCrumb';
  wrap.className = 'view-crumb';
  wrap.innerHTML = `
    <button type="button" class="vc-btn" aria-expanded="false" aria-haspopup="true">
      ${f && f.field !== 'county' ? 'in ' : ''}${esc(bake.label)} <span aria-hidden="true">▾</span>
    </button>
    ${partial ? `<div class="vc-partial">◐ ${esc(f!.value)} extends beyond ${esc(bake.label)}; only the loaded part is shown and counted.</div>` : ''}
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
    .view-crumb .vc-item.is-current { font-weight: 600; }
    .view-crumb .vc-item.is-current::before { content: '● '; color: var(--accent-primary, #2563eb); }
    .view-crumb .vc-foot { font-size: var(--text-xs, 12px); color: var(--text-tertiary, #64748b);
      border-top: 1px solid var(--border-default, #d8dee9); margin-top: 6px; padding: 8px 12px 2px; line-height: 1.35; }`;
  document.head.appendChild(st);
}
