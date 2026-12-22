/**
 * Value notices: places whose published land values are not market values because of a law.
 * One registry decides where a notice applies; the map banner, "assessed" wording, parcel popups,
 * city list and PDF report all read from it. Only California (Prop 13) so far. To add a law,
 * add an entry to NOTICES.
 */
import { CITIES, type CityKey } from './cities';
import prop13Examples from './notices/prop13-examples.json';

interface LocalExample { old: number; new: number; oldLots: number; newLots: number; place: string; rollYear: number }

export interface ValueNotice {
  /** Two-letter CityDef.state this notice covers. */
  state: string;
  /** Tag beside the state's name in the city list. */
  tag: string;
  /** One sentence after the banner title. */
  summary: string;
  whyTitle: string;
  why: string;
  whyClosing: string;
  /** Local figures by city key (data/scripts/build_prop13_examples.py). Optional per city. */
  examples: Record<string, LocalExample>;
  exampleLabels: { old: string; new: string };
}

const NOTICES: ValueNotice[] = [{
  state: 'ca',
  tag: 'Not market values',
  summary: 'California’s Prop 13 ties each assessment to the last sale.',
  whyTitle: 'Similar lots, very different values',
  why: 'Under Proposition 13 (1978), a property is assessed at its value when it last changed hands or was newly built. After that, the assessment can rise by at most 2% a year.',
  whyClosing: 'Differences on this map often reflect when a parcel last sold, not what its land is worth.',
  examples: prop13Examples,
  exampleLabels: { old: 'Base year 1975\u2060–\u206079', new: 'Base year 2020 or later' }
}];

export const noticeForState = (state: string): ValueNotice | null =>
  NOTICES.find((n) => n.state === state) ?? null;
export const noticeForCity = (key: CityKey): ValueNotice | null =>
  CITIES[key] ? noticeForState(CITIES[key].state) : null;

const LAND_FIELD = /^(REALLANDVA|land_value|smooth_land_value|current_full_land_value)/;

/** Headline for the metric on screen; no field means the page shows land values. */
export function noticeTitle(field?: string | null): string {
  return !field || LAND_FIELD.test(field) ? 'These are not market land values.' : 'These are not market values.';
}

/** "Land value/land ft²" -> "Assessed land value/ft²". Shares, ratios and labels that already
 *  say "assessed" are unchanged. */
export function assessedLabel(label: string): string {
  if (/assessed|share|ratio/i.test(label)) return label;
  if (!/^(land value|improvements? value|total value|total land & improvements)/i.test(label)) return label;
  const short = label.replace(/^Land value\/land ft²$/i, 'Land value/ft²').replace('Total Land & Improvements', 'Total land & improvements');
  return 'Assessed ' + short[0].toLowerCase() + short.slice(1);
}

const ICON = '<svg class="value-notice-icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3 2 20.5h20L12 3Z"/><path d="M12 10v4.5"/><path d="M12 17.6v.01"/></svg>';

const money = (v: number): string => `$${v < 10 ? v.toFixed(2) : Math.round(v).toLocaleString('en-US')}/ft²`;

function exampleHtml(n: ValueNotice, key: CityKey): string {
  const ex = n.examples[key] ?? n.examples[`v-${key}`];  // a legacy city shares its view's figures
  if (!ex) return '';
  return `
    <div class="value-notice-stats">
      <div><strong>${money(ex.old)}</strong><span>${n.exampleLabels.old}</span></div>
      <div><strong>${money(ex.new)}</strong><span>${n.exampleLabels.new}</span></div>
    </div>
    <p class="value-notice-source">Median assessed land value of single-family lots in ${ex.place}, ${ex.rollYear} roll.</p>`;
}

/** Put the banner at the top of a map frame; the map keeps the space below it. It cannot be
 *  dismissed, and it travels with the frame into full screen. */
export function mountNoticeBanner(frame: HTMLElement | null, key: CityKey): void {
  const n = noticeForCity(key);
  if (!n || !frame || frame.querySelector(':scope > .value-notice')) return;
  const el = document.createElement('aside');
  el.className = 'value-notice';
  el.setAttribute('aria-label', 'About these values');
  el.innerHTML = `
    ${ICON}
    <p class="value-notice-text"><strong>${noticeTitle()}</strong> <span>${n.summary}</span></p>
    <button type="button" class="value-notice-why" aria-expanded="false">Why?</button>
    <div class="value-notice-panel" hidden>
      <h2>${n.whyTitle}</h2>
      <p>${n.why}</p>
      ${exampleHtml(n, key)}
      <p>${n.whyClosing}</p>
    </div>`;
  const btn = el.querySelector<HTMLButtonElement>('.value-notice-why')!;
  const panel = el.querySelector<HTMLElement>('.value-notice-panel')!;
  const setOpen = (open: boolean): void => {
    panel.hidden = !open;
    // The frame clips its overflow, so keep the panel inside it and let it scroll.
    if (open) panel.style.maxHeight = `${frame.clientHeight - el.offsetHeight - 22}px`;
    btn.setAttribute('aria-expanded', String(open));
    btn.textContent = open ? 'Close' : 'Why?';
  };
  btn.addEventListener('click', () => setOpen(panel.hidden));
  el.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || panel.hidden) return;
    e.stopPropagation();  // close the panel, not full screen
    setOpen(false);
    btn.focus();
  });
  frame.classList.add('has-value-notice');
  frame.prepend(el);
}

/** Match a frame's banner title to the metric it shows. */
export function setNoticeMetric(frame: HTMLElement | null, field: string | null): void {
  const title = frame?.querySelector(':scope > .value-notice .value-notice-text strong');
  if (title) title.textContent = noticeTitle(field);
}

/** Tidy the ETL's land_base_year: "2014", or "1994-2024 (7 units, median 2020)" for merged condo
 *  lots. 0 means the assessor has no base year, so those return null. */
export function parseBaseYear(raw: unknown): { years: string; units?: string } | null {
  const m = /^(\d{4})(?:-(\d{4}) \((\d+) units)?/.exec(String(raw ?? '').trim());
  if (!m) return null;
  return m[2] ? { years: `${m[1]}–${m[2]}`, units: m[3] } : { years: m[1] };
}

/** The notice inside a parcel or parking-lot popup. */
export function popupNoticeHtml(key: CityKey, baseYear?: unknown): string {
  const n = noticeForCity(key);
  if (!n) return '';
  const by = parseBaseYear(baseYear);
  const body = !by ? n.summary
    : by.units ? `Set by Prop 13 from the base years of this lot’s ${by.units} units, <strong>${by.years}</strong>. Each can rise by at most 2% a year after that.`
    : `Set by Prop 13 from this lot’s <strong>${by.years}</strong> base year. It can rise by at most 2% a year after that.`;
  return `<div class="value-notice-popup">${ICON}<div><strong>Not a market value</strong><p>${body}</p></div></div>`;
}
