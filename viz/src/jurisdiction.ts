/**
 * Region show/hide + overlay outlines, with switchable grouping schemes (Houston).
 *
 * Parcels (and the dominant value per low-zoom hex) are tagged with several different ways to
 * partition the city — municipal jurisdiction, city council district, super neighborhood, civic
 * club. Each is a "group". The user picks ONE active group; the region list is always open.
 *
 * Each region row has two icon toggles and a name:
 *   - eye    → VISIBILITY: whether the region renders in the value surface (parcels/hexes).
 *   - square → OUTLINE: whether the region's boundary outline is drawn on the map. These squares
 *              are the ONE control for region outlines (views draw no outline of their own).
 *   - name   → PICK: show only that region and outline it (views also zoom + record history).
 * A header row above the list has a global eye and global square that toggle all regions at once.
 *
 * Outlines follow navigation: picking a place (name click, setState from the views switcher / map
 * click / back-forward, or a primary-only default) outlines exactly what is shown, and nothing
 * when everything is shown. Hiding a region with its eye drops its outline. Otherwise the squares
 * are the user's.
 *
 * main ANDs `selectedClause()` (active field ∈ visible regions) into the parcel + hex layer
 * filters, so hidden regions don't render; and reads `getOverlayRegions()` to draw the boundary
 * overlays for the regions whose square is on. Switching group switches the whole context.
 *
 * Gated on the active city declaring `jurisdictionField` (or `jurisdictionGroups`) in cities.ts;
 * other cities unaffected.
 *
 * INSTANCING: the module exposes a `createJurisdiction()` factory so each map (the parcel map in
 * main.ts and the separate parking map in parking.ts) can own an independent instance — its own
 * state and its own onChange/onOverlaysChange callbacks. A default instance is created here and
 * its methods are re-exported as the historical named exports, so `import * as jurisdiction` in
 * main.ts keeps working unchanged.
 */
import type * as maplibregl from 'maplibre-gl';
import eyeOpenUrl from './svg/eye.svg';
import eyeClosedUrl from './svg/eye_closed.svg';

type Expr = any;

const NONE_VALUE = '(None)';

// Visibility uses the open/closed eye illustrations (self-describing — no tint).
const eyeImg = (visible: boolean) =>
  `<img class="jur-eye-img" src="${visible ? eyeOpenUrl : eyeClosedUrl}" width="18" height="18" alt="" draggable="false">`;

// Qualitative palette (Tableau/d3 category20) — assigned to regions BY ORDER so the list swatch
// and the map overlay agree. main reads regionColor()/regionColorIndex() so the two never drift.
export const OVERLAY_PALETTE = [
  '#1f77b4', '#ff7f0e', '#2ca02c', '#d62728', '#9467bd', '#8c564b', '#e377c2', '#7f7f7f',
  '#bcbd22', '#17becf', '#aec7e8', '#ffbb78', '#98df8a', '#ff9896', '#c5b0d5', '#c49c94',
  '#f7b6d2', '#dbdb8d', '#9edae5', '#393b79',
];

// Per-row overlay square: a swatch in the region's overlay color (outline when off, filled when on)
// so it matches the boundary drawn on the map. The global square stays monochrome (currentColor).
const squareSvg = (color: string, on: boolean) =>
  `<svg viewBox="0 0 24 24" width="14" height="14"><rect x="3.5" y="3.5" width="17" height="17" rx="2.5" fill="${on ? color : 'none'}" stroke="${color}" stroke-width="2.4"/></svg>`;
const SQUARE_MONO = `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.4"><rect x="3.5" y="3.5" width="17" height="17" rx="2.5"/></svg>`;

/** One grouping scheme (e.g. municipal jurisdiction, or council district). */
export interface GroupConfig {
  field: string;                       // parcel/hex property name to filter on
  label: string;                       // human label shown in the group selector
  primary?: string;                    // region pinned to top + used by "primary only" default
  defaultMode?: 'all' | 'primaryOnly'; // initial visibility when this group is active
  counts?: Record<string, number>;     // region -> parcel count (PMTiles path)
  ids?: string[];                      // id-ordered names: tiles store integer id i, ids[i]=name.
                                       // Present only for int-encoded tiles → filter maps name->id.
  overlayUrl?: string;                 // GeoJSON of region boundaries for the overlay layer
  note?: string;                       // one muted line under the region list
  partial?: string[];                  // regions only partly inside the loaded data (marked ◐)
}

interface GroupState {
  field: string;
  label: string;
  primary: string;                     // '' if the group has no primary
  defaultMode: 'all' | 'primaryOnly';
  regions: string[];                   // ordered: primary first, rest by count, "(None)" last
  counts: Record<string, number>;
  visible: Set<string>;                // eye on — renders in the value surface
  overlays: Set<string>;               // square on — boundary outline drawn
  overlayUrl?: string;
  nameToId: Map<string, number> | null; // non-null when tiles store integer ids for this field
  note?: string;
  partial: Set<string>;
}

interface State {
  active: boolean;
  groups: GroupState[];
  activeIdx: number;
}

const EMPTY_GROUP: GroupState = { field: '', label: '', primary: '', defaultMode: 'all', regions: [], counts: {}, visible: new Set(), overlays: new Set(), nameToId: null, partial: new Set() };

/** Where buildPanel inserts its card. Defaults match the land-value tab (main.ts). */
export interface PanelPlacement {
  containerSelector?: string;     // host element to insert the card into
  cardId?: string;                // unique id for the card (dedupe guard)
  insertBeforeSelector?: string;  // insert before the first match within the container, if any
  insertAfterSelector?: string;   // else insert after the first match within the container, if any
}

/** Order a group's regions: primary first, then descending count, with "(None)" pushed last. */
function orderRegions(counts: Record<string, number>, primary: string): string[] {
  const byCount = Object.keys(counts).sort((a, b) => counts[b] - counts[a]);
  const head = primary && counts[primary] ? [primary] : [];
  const mid = byCount.filter(r => r !== primary && r !== NONE_VALUE);
  const tail = counts[NONE_VALUE] ? [NONE_VALUE] : [];
  return [...head, ...mid, ...tail];
}

function ensureStyle() {
  if (document.getElementById('jur-style')) return;
  const st = document.createElement('style');
  st.id = 'jur-style';
  st.textContent = `
    .jur-box { border:1px solid var(--border, #d8dee9); border-radius:8px; padding:6px 8px; }
    .jur-toolbar { display:flex; gap:6px; align-items:center; }
    .jur-toolbar > .jur-group-select { flex:1 1 55%; min-width:0; }
    .jur-toolbar > .jur-filter { flex:1 1 45%; min-width:0; font-size:var(--text-sm); }
    .jur-toolbar > .jur-filter[hidden] { display:none; }
    .jur-labels-switch { margin-left:auto; display:inline-flex; align-items:center; gap:6px; padding:2px 0 2px 6px;
      border:0; background:none; cursor:pointer; font-size:12px; color:var(--text-secondary, #475569); }
    .jur-switch { position:relative; width:28px; height:16px; border-radius:9px; background:#cbd5e1;
      transition:background .15s; flex:none; }
    .jur-switch::after { content:''; position:absolute; left:2px; top:2px; width:12px; height:12px;
      border-radius:50%; background:#fff; transition:left .15s; }
    .jur-labels-switch[aria-checked="true"] .jur-switch { background:var(--accent-primary, #5b8def); }
    .jur-labels-switch[aria-checked="true"] .jur-switch::after { left:14px; }
    .jur-labels-switch:focus-visible { outline:2px solid var(--accent-primary, #5b8def); outline-offset:2px; border-radius:4px; }
    .jur-head { display:flex; align-items:center; gap:1px; padding-bottom:5px; margin-bottom:4px;
                border-bottom:1px solid var(--border, #d8dee9); }
    .jur-list { max-height:187px; overflow-y:auto; padding-right:6px; }
    .jur-row { display:flex; align-items:center; gap:1px; padding:1px 0; }
    .jur-row .jur-name { flex:1; min-width:0; margin-left:6px; padding:2px 0; border:none; background:none; cursor:pointer;
      font:inherit; font-size:var(--text-sm); color:inherit; text-align:left; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
    .jur-row .jur-name:hover { text-decoration:underline; }
    .jur-row .jur-name:focus-visible { outline:2px solid var(--accent-primary, #5b8def); outline-offset:1px; border-radius:3px; }
    .jur-row .jur-count { font-size:var(--text-xs); }
    .jur-ico { display:inline-flex; align-items:center; justify-content:center; flex:none;
               width:20px; height:24px; padding:0; border:none; background:none; cursor:pointer;
               color:var(--text-muted, #90a4ae); border-radius:5px; transition:color .12s, background .12s; }
    .jur-ico:hover { background:rgba(127,127,127,.16); }
    .jur-ico.is-on { color:var(--accent-primary, #5b8def); }
    .jur-eye-img { width:18px; height:18px; display:block; pointer-events:none; }
    .jur-partial { font-size:var(--text-xs); color:var(--text-muted, #90a4ae); margin-right:4px; cursor:help; }
    .jur-note { font-size:var(--text-xs); color:var(--text-muted, #90a4ae); margin-top:6px; line-height:1.35; }`;
  document.head.appendChild(st);
}

const setOn = (btn: HTMLElement | null, on: boolean) => {
  if (!btn) return;
  btn.classList.toggle('is-on', on);
  btn.setAttribute('aria-pressed', String(on));
};
// Visibility buttons swap the open/closed eye image (the icon conveys state, not a tint).
const updateEye = (btn: HTMLElement | null, visible: boolean) => {
  if (!btn) return;
  const img = btn.querySelector('img');
  if (img) img.setAttribute('src', visible ? eyeOpenUrl : eyeClosedUrl);
  btn.setAttribute('aria-pressed', String(visible));
};

function escapeHtml(s: string) { return s.replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]!)); }

/** The outline set that goes with a shown set: the shown regions, or none when all are shown. */
function outlinesFor(visible: Set<string>, regions: string[]): Set<string> {
  return visible.size && visible.size < regions.length ? new Set(visible) : new Set();
}

/** Create an independent region widget instance (own state + callbacks). */
export function createJurisdiction() {
  const S: State = { active: false, groups: [], activeIdx: 0 };
  // id -> name for EVERY int-encoded group field, including groups configure() skips for having a
  // single region (a one-county bake's `county`): the popup still has to print "Oslo", not "0".
  let idNames = new Map<string, string[]>();
  let onChange: () => void = () => {};          // visibility changed → re-filter the map
  let onOverlaysChange: () => void = () => {};  // overlay set / labels changed → re-draw overlays
  let labelsOn = false;                         // overlay region-name labels (the "Aa" toggle)
  // When set (views), the "Aa" toggle drives these map labels instead of the overlay labels.
  let labelsHook: ((on: boolean) => void) | null = null;
  let panelCard: HTMLElement | null = null;     // the built panel, so setState() can re-render it
  // When set (views), a name click goes through the views navigation (fit + history) instead.
  let pickHook: ((field: string, region: string) => void) | null = null;
  const listeners: Array<() => void> = [];      // subscribe(): told after every state change
  /** Visibility or the active group changed (user or setState): re-filter, then tell listeners. */
  const changed = () => { onChange(); for (const fn of listeners) fn(); };

  /** The active group (safe when inactive). */
  function ag(): GroupState { return S.groups[S.activeIdx] || EMPTY_GROUP; }

  /** Palette index for a region in the active group (by its position in the ordered list). */
  function regionColorIndex(region: string): number {
    const i = ag().regions.indexOf(region);
    return (i >= 0 ? i : 0) % OVERLAY_PALETTE.length;
  }
  function regionColor(region: string): string { return OVERLAY_PALETTE[regionColorIndex(region)]; }

  function isActive() { return S.active; }
  /** The set of regions currently VISIBLE in the active group (by name). */
  function getSelected(): Set<string> { return new Set(ag().visible); }
  /** A predicate testing whether a raw tile value for the active group's field is visible. Handles
   *  int-encoded tiles (maps the visible names to their ids). Used by the 3D-print "Selected only". */
  function makeVisibleTest(): (v: any) => boolean {
    const g = ag();
    if (g.nameToId) {
      const ids = new Set<number>();
      for (const n of g.visible) { const id = g.nameToId.get(n); if (id !== undefined) ids.add(id); }
      return (v) => ids.has(v as number);
    }
    const names = new Set(g.visible);
    return (v) => names.has(v);
  }
  /** Decode a raw tile value for a group `field` to its region name. Returns the name for
   *  int-encoded tiles (tiles store id i, ids[i]=name), or null when `field` isn't a group /
   *  isn't int-encoded / the id is unknown. Lets the popup show "West Hartford", not "0". */
  function nameForId(field: string, value: any): string | null {
    if (typeof value !== 'number') return null;
    const ids = idNames.get(field);
    if (ids) return ids[value] ?? null;
    const g = S.groups.find(x => x.field === field);
    if (!g || !g.nameToId) return null;
    for (const [name, id] of g.nameToId) if (id === value) return name;
    return null;
  }
  /** The set of regions whose boundary OVERLAY is on (main draws these). */
  function getOverlayRegions(): Set<string> { return new Set(ag().overlays); }
  /** Whether overlay region-name labels should be drawn (only for regions whose overlay is on). */
  function labelsEnabled(): boolean { return labelsHook ? false : labelsOn; }
  /** Hand the "Aa" toggle to another label layer (views' clickable place names); `on` is the
   *  starting state, and `fn` runs now and on every toggle. */
  function bindMapLabels(fn: (on: boolean) => void, on: boolean) {
    labelsHook = fn;
    labelsOn = on;
    fn(on);
    syncLabelsBtn();
  }
  function syncLabelsBtn() {
    panelCard?.querySelector<HTMLButtonElement>('.jur-labels-switch')?.setAttribute('aria-checked', String(labelsOn));
  }
  /** The parcel/hex property the active group filters on (3D-print region filter). */
  function getActiveField(): string { return ag().field; }
  /** The active group's human label (e.g. "City Council District"). */
  function getActiveLabel(): string { return ag().label; }
  /** Total number of regions in the active group (visible + hidden). */
  function getRegionCount(): number { return ag().regions.length; }
  /** The active group's region-boundary GeoJSON URL (for the overlay layer), or null. */
  function getActiveOverlayUrl(): string | null { return ag().overlayUrl || null; }

  /**
   * Called once the city + data are known. Supply `groups` (multi-group) with per-group `counts`
   * (PMTiles path) and/or `features` to scan (GeoParquet path). A single-field city may instead
   * pass the legacy `field`/`primary`/`counts`. Returns false if no group ends up with at least
   * two regions (nothing to toggle).
   */
  function configure(opts: {
    groups?: GroupConfig[];
    features?: GeoJSON.Feature[];
    onChange: () => void;
    onOverlaysChange?: () => void;                   // (re)draw the region boundary overlays
    // legacy single-group:
    field?: string; primary?: string; counts?: Record<string, number>;
  }): boolean {
    const defs: GroupConfig[] = opts.groups && opts.groups.length
      ? opts.groups
      : opts.field
        ? [{ field: opts.field, label: 'Region', primary: opts.primary,
             defaultMode: opts.primary ? 'primaryOnly' : 'all', counts: opts.counts }]
        : [];
    idNames = new Map(defs.filter(d => d.ids && d.ids.length).map(d => [d.field, d.ids!] as [string, string[]]));
    if (!defs.length) { S.active = false; return false; }

    const built: GroupState[] = [];
    for (const def of defs) {
      let counts: Record<string, number> = {};
      if (def.counts && Object.keys(def.counts).length) {
        counts = { ...def.counts };
      } else {
        for (const f of opts.features || []) {
          const v = (f.properties || {})[def.field];
          if (v == null || v === '') continue;
          counts[v] = (counts[v] || 0) + 1;
        }
      }
      // Need ≥2 real (non-"(None)") regions to be worth a group. A lone region plus a degenerate
      // "(None)" bucket — or a single region — is not a meaningful partition, so skip the group.
      if (Object.keys(counts).filter(k => k !== NONE_VALUE).length < 2) continue;

      const primary = def.primary && counts[def.primary] ? def.primary : '';
      const defaultMode: 'all' | 'primaryOnly' = def.defaultMode || (primary ? 'primaryOnly' : 'all');
      const regions = orderRegions(counts, primary);
      const visible = defaultMode === 'primaryOnly' && primary ? new Set([primary]) : new Set(regions);
      // Int-encoded tiles ship an id-ordered name list (ids[i] = name); build name->id so the layer
      // filter can use the integer ids the tiles actually store.
      const nameToId = def.ids && def.ids.length
        ? new Map(def.ids.map((n, i) => [n, i] as [string, number]))
        : null;
      built.push({ field: def.field, label: def.label, primary, defaultMode, regions, counts, visible, overlays: outlinesFor(visible, regions), overlayUrl: def.overlayUrl, nameToId,
                   note: def.note, partial: new Set(def.partial || []) });
    }

    if (!built.length) { S.active = false; return false; }
    S.active = true;
    S.groups = built;
    S.activeIdx = 0;
    onChange = opts.onChange;
    onOverlaysChange = opts.onOverlaysChange || (() => {});
    return true;
  }

  // ── filter clause ──────────────────────────────────────────────────────────────
  /** Matches the VISIBLE regions of the active group. main ANDs this into the parcel + hex layer
   *  filters; hidden regions are simply not rendered. When the tiles are int-encoded, map the
   *  selected names to their integer ids (which is what the tiles store). */
  function selectedClause(): Expr {
    const g = ag();
    const sel = Array.from(g.visible);
    const vals: any[] = g.nameToId
      ? sel.map(n => g.nameToId!.get(n)).filter(v => v !== undefined)
      : sel;
    return ['in', ['get', g.field], ['literal', vals]];
  }

  // ── control panel (group selector + always-open region list with per-row toggles) ──
  function buildPanel(_map: maplibregl.Map, placement?: PanelPlacement) {
    if (!S.active) return;
    const containerSelector = placement?.containerSelector ?? '#controls .land-sidebar-stack';
    const cardId = placement?.cardId ?? 'jurisdiction-card';
    const insertBeforeSelector = placement?.insertBeforeSelector
      ?? (placement ? undefined : '.parking-controls-card:not(#jurisdiction-card)');
    const stack = document.querySelector(containerSelector);
    if (!stack || document.getElementById(cardId)) return;
    ensureStyle();

    const groupSelect = S.groups.length > 1 ? `
          <select id="${cardId}-group" class="input select jur-group-select" aria-label="Region grouping">
            ${S.groups.map((g, i) => `<option value="${i}" ${i === S.activeIdx ? 'selected' : ''}>${escapeHtml(g.label)}</option>`).join('')}
          </select>` : '';

    const card = document.createElement('div');
    card.className = 'parking-controls-card';
    card.id = cardId;
    card.innerHTML = `
      <div class="parking-controls-stack">
        <div class="jur-toolbar">
          ${groupSelect}
          <input type="text" placeholder="Filter…" class="jur-filter input" aria-label="Filter regions"/>
        </div>
        <div class="control-group">
          <div class="jur-region-body jur-box"></div>
        </div>
      </div>`;
    // Placement: insert-before (land: above the Filter box) → insert-after (parking: below the
    // legend card) → append.
    const before = insertBeforeSelector ? stack.querySelector(insertBeforeSelector) : null;
    const after = placement?.insertAfterSelector ? stack.querySelector(placement.insertAfterSelector) : null;
    if (before) stack.insertBefore(card, before);
    else if (after && after.parentElement === stack) stack.insertBefore(card, after.nextSibling);
    else stack.appendChild(card);

    panelCard = card;
    renderGroupBody(card);

    // Client-side filter: show/hide rows whose region name matches the query.
    card.querySelector<HTMLInputElement>('.jur-filter')?.addEventListener('input', (e) => {
      const q = (e.target as HTMLInputElement).value.trim().toLowerCase();
      card.querySelectorAll<HTMLElement>('.jur-row').forEach(row => {
        const name = (row.dataset.region || '').toLowerCase();
        row.style.display = !q || name.includes(q) ? '' : 'none';
      });
    });

    // Switching the group switches the whole region context (visibility + overlays).
    card.querySelector<HTMLSelectElement>(`#${cardId}-group`)?.addEventListener('change', (e) => {
      S.activeIdx = Number((e.target as HTMLSelectElement).value) || 0;
      renderGroupBody(card);
      changed();
      onOverlaysChange();
    });
  }

  // Per-row overlay squares re-render their swatch (fill on/off) in the region's overlay color.
  const updateSquare = (btn: HTMLElement | null, region: string, on: boolean) => {
    if (!btn) return;
    btn.innerHTML = squareSvg(regionColor(region), on);
    btn.setAttribute('aria-pressed', String(on));
  };

  /** (Re)build the active group's region list: filter box, global toggles header, scrollable rows. */
  function renderGroupBody(card: HTMLElement) {
    const body = card.querySelector<HTMLElement>('.jur-region-body');
    if (!body) return;
    const g = ag();
    const allVisible = () => g.regions.length > 0 && g.visible.size === g.regions.length;
    const allOverlaid = () => g.regions.length > 0 && g.overlays.size === g.regions.length;

    // Filter box only worth it for long lists (e.g. 470 civic clubs); a new group starts unfiltered.
    const filter = card.querySelector<HTMLInputElement>('.jur-filter');
    if (filter) { filter.value = ''; filter.hidden = g.regions.length <= 14; }
    const rows = g.regions.map(r => `
      <div class="jur-row" data-region="${escapeHtml(r)}">
        <button class="jur-ico jur-eye" data-region="${escapeHtml(r)}" type="button"
                title="Show/hide this region" aria-label="Show/hide this region: ${escapeHtml(r)}" aria-pressed="${g.visible.has(r)}">${eyeImg(g.visible.has(r))}</button>
        <button class="jur-ico jur-sq" data-region="${escapeHtml(r)}" type="button"
                title="Show/hide this overlay" aria-label="Show/hide this overlay: ${escapeHtml(r)}" aria-pressed="${g.overlays.has(r)}">${squareSvg(regionColor(r), g.overlays.has(r))}</button>
        <button class="jur-name" data-region="${escapeHtml(r)}" type="button"
                title="Show only ${escapeHtml(r)}">${escapeHtml(r)}</button>
        ${g.partial.has(r) ? '<span class="jur-partial" title="Only partly inside the loaded counties: the count and totals cover the loaded part only">◐</span>' : ''}
        <span class="muted jur-count">${(g.counts[r] || 0).toLocaleString()}</span>
      </div>`).join('');

    body.innerHTML = `
      <div class="jur-head">
        <button class="jur-eye-all jur-ico jur-eye" type="button"
                title="Show/hide all regions" aria-label="Show/hide all regions">${eyeImg(allVisible())}</button>
        <button class="jur-sq-all jur-ico ${allOverlaid() ? 'is-on' : ''}" type="button"
                title="Show/hide all overlays" aria-label="Show/hide all overlays">${SQUARE_MONO}</button>
        <button type="button" class="jur-labels-switch" role="switch" aria-checked="${labelsOn}"
                title="Show/hide region names on the map">Map labels<span class="jur-switch" aria-hidden="true"></span></button>
      </div>
      <div class="jur-list">${rows}</div>
      ${g.note || g.partial.size ? `<div class="jur-note">${g.partial.size ? '◐ = only partly inside the loaded counties. ' : ''}${escapeHtml(g.note || '')}</div>` : ''}`;

    const eyeAll = body.querySelector<HTMLButtonElement>('.jur-eye-all');
    const sqAll = body.querySelector<HTMLButtonElement>('.jur-sq-all');
    // The global eye is also a per-row eye visually (.jur-eye); exclude it from the row sweeps.
    const rowEyes = () => Array.from(body.querySelectorAll<HTMLButtonElement>('.jur-row .jur-eye'));
    const syncGlobals = () => { updateEye(eyeAll, allVisible()); setOn(sqAll, allOverlaid()); };

    // Per-row eye: toggle visibility for that region.
    rowEyes().forEach(btn => btn.addEventListener('click', () => {
      const r = btn.dataset.region as string;
      if (g.visible.has(r)) g.visible.delete(r); else g.visible.add(r);
      updateEye(btn, g.visible.has(r));
      // A hidden region is never left outlined.
      const dropped = !g.visible.has(r) && g.overlays.delete(r);
      if (dropped) updateSquare(body.querySelector<HTMLElement>(`.jur-sq[data-region="${CSS.escape(r)}"]`), r, false);
      syncGlobals(); changed();
      if (dropped) onOverlaysChange();
    }));
    // Name: pick this region (show only it, outline it; views also zoom and record history).
    body.querySelectorAll<HTMLButtonElement>('.jur-name').forEach(btn => btn.addEventListener('click', () => {
      const r = btn.dataset.region as string;
      if (pickHook) pickHook(g.field, r); else setState(g.field, [r]);
    }));
    // Per-row square: toggle the boundary overlay for that region.
    body.querySelectorAll<HTMLButtonElement>('.jur-sq').forEach(btn => btn.addEventListener('click', () => {
      const r = btn.dataset.region as string;
      if (g.overlays.has(r)) g.overlays.delete(r); else g.overlays.add(r);
      updateSquare(btn, r, g.overlays.has(r)); syncGlobals(); onOverlaysChange();
    }));
    // "Map labels" switch: region names on the map (views: the clickable place names).
    body.querySelector<HTMLButtonElement>('.jur-labels-switch')?.addEventListener('click', () => {
      labelsOn = !labelsOn;
      syncLabelsBtn();
      if (labelsHook) labelsHook(labelsOn); else onOverlaysChange();
    });
    // Global eye: show all, or (when already all on) hide all.
    eyeAll?.addEventListener('click', () => {
      const turnOn = !allVisible();
      g.visible = turnOn ? new Set(g.regions) : new Set();
      rowEyes().forEach(b => updateEye(b, turnOn));
      const hadOutlines = !turnOn && g.overlays.size > 0;
      if (hadOutlines) {
        g.overlays = new Set();
        body.querySelectorAll<HTMLButtonElement>('.jur-sq').forEach(b => updateSquare(b, b.dataset.region as string, false));
      }
      syncGlobals(); changed();
      if (hadOutlines) onOverlaysChange();
    });
    // Global square: outline all, or (when already all on) clear all.
    sqAll?.addEventListener('click', () => {
      const turnOn = !allOverlaid();
      g.overlays = turnOn ? new Set(g.regions) : new Set();
      body.querySelectorAll<HTMLButtonElement>('.jur-sq').forEach(b => updateSquare(b, b.dataset.region as string, turnOn));
      syncGlobals(); onOverlaysChange();
    });
  }

  /** The active group's regions, in panel order (primary first, by count, "(None)" last). */
  function getActiveRegions(): string[] { return [...ag().regions]; }
  /** Every group's field, in panel order. */
  function getGroupFields(): string[] { return S.groups.map(g => g.field); }

  /** Set the active group and which of its regions are lit, as if the user had done it in the
   *  panel (views.ts navigates this way). Unknown regions are ignored; `'all'` lights them all.
   *  Returns false when `field` is not a group. Re-renders the panel when it is built. */
  function setState(field: string, regions: string[] | 'all'): boolean {
    const idx = S.groups.findIndex(g => g.field === field);
    if (!S.active || idx < 0) return false;
    S.activeIdx = idx;
    const g = ag();
    g.visible = regions === 'all' ? new Set(g.regions) : new Set(regions.filter(r => g.regions.includes(r)));
    g.overlays = outlinesFor(g.visible, g.regions);  // navigation: outline what is shown
    if (panelCard) {
      const sel = panelCard.querySelector<HTMLSelectElement>(`#${panelCard.id}-group`);
      if (sel) sel.value = String(idx);
      renderGroupBody(panelCard);
    }
    changed();
    onOverlaysChange();
    return true;
  }

  /** Route name clicks through `fn` (views: fit the map + history) instead of a plain setState. */
  function bindPick(fn: (field: string, region: string) => void) { pickHook = fn; }

  /** Be told after every visibility / group change. */
  function subscribe(fn: () => void) { listeners.push(fn); }

  return {
    configure, buildPanel, selectedClause, getSelected, getOverlayRegions, getActiveOverlayUrl,
    getActiveField, getActiveLabel, getRegionCount, labelsEnabled, bindMapLabels, isActive, makeVisibleTest,
    regionColor, regionColorIndex, nameForId, getActiveRegions, getGroupFields, setState, subscribe, bindPick,
  };
}

export type Jurisdiction = ReturnType<typeof createJurisdiction>;

// Default instance — the parcel map (main.ts) uses these named exports unchanged.
const _default = createJurisdiction();
export const configure = _default.configure;
export const buildPanel = _default.buildPanel;
export const selectedClause = _default.selectedClause;
export const getSelected = _default.getSelected;
export const getOverlayRegions = _default.getOverlayRegions;
export const getActiveOverlayUrl = _default.getActiveOverlayUrl;
export const getActiveField = _default.getActiveField;
export const getActiveLabel = _default.getActiveLabel;
export const getRegionCount = _default.getRegionCount;
export const labelsEnabled = _default.labelsEnabled;
export const bindMapLabels = _default.bindMapLabels;
export const isActive = _default.isActive;
export const makeVisibleTest = _default.makeVisibleTest;
export const regionColor = _default.regionColor;
export const regionColorIndex = _default.regionColorIndex;
export const nameForId = _default.nameForId;
export const getActiveRegions = _default.getActiveRegions;
export const getGroupFields = _default.getGroupFields;
export const setState = _default.setState;
export const bindPick = _default.bindPick;
export const subscribe = _default.subscribe;
