export function numOrNull(v: any): number | null {
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

export function fmt(n: any, digits = 2): string {
  const x = Number(n);
  if (!Number.isFinite(x)) return String(n ?? '—');
  if (Math.abs(x) >= 1) return x.toLocaleString(undefined, { maximumFractionDigits: digits });
  if (x === 0) return '0';
  return x.toLocaleString(undefined, { maximumSignificantDigits: 3 });
}

// One-entry memo of the last array sorted by percentile(). Callers ask for many percentiles of
// the SAME value array in a row (quantileBreaks → k−1 calls, the legend's p1/p99/p99.9, one per
// colour-break handle), and each call used to copy + comparator-sort the whole array — ~10 full
// sorts of 80k values per metric switch on the larger GeoParquet cities. Keyed by identity, and
// re-validated by length + three sampled elements so an array mutated in place is re-sorted.
let _memoSrc: number[] | null = null;
let _memoLen = -1;
let _memoProbe: [number, number, number] = [NaN, NaN, NaN];
let _memoSorted: Float64Array | null = null;

function sortedValues(vals: number[]): Float64Array {
  const n = vals.length;
  const probe: [number, number, number] = [vals[0], vals[n >> 1], vals[n - 1]];
  if (
    _memoSrc === vals && _memoLen === n && _memoSorted &&
    Object.is(_memoProbe[0], probe[0]) && Object.is(_memoProbe[1], probe[1]) && Object.is(_memoProbe[2], probe[2])
  ) {
    return _memoSorted;
  }
  // Typed-array sort is numeric (no comparator callback) and several times faster than
  // Array#sort((x, y) => x - y) for the same finite values.
  const sorted = Float64Array.from(vals).sort();
  _memoSrc = vals; _memoLen = n; _memoProbe = probe; _memoSorted = sorted;
  return sorted;
}

export function percentile(vals: number[], p: number): number {
  if (!vals.length) return NaN;
  const a = sortedValues(vals);
  const idx = (p / 100) * (a.length - 1);
  const lo = Math.floor(idx), hi = Math.ceil(idx);
  if (lo === hi) return a[lo];
  const t = idx - lo;
  return a[lo] + (a[hi] - a[lo]) * t;
}

export function quantileBreaks(values: number[], k: number, lowPct = 1, highPct = 99): number[] {
  const ks = Math.max(2, Math.min(k, 12));
  const out: number[] = [];
  for (let i = 1; i < ks; i++) {
    const p = lowPct + (highPct - lowPct) * (i / ks);
    const q = percentile(values, p);
    if (Number.isFinite(q)) out.push(q);
  }
  out.sort((a,b)=>a-b);
  return out.filter((v, i) => i === 0 || v > out[i-1]);
}

// Number of points in a colour curve: the value at cumulative fraction 0, 0.01, …, 1. Matches
// CURVE_POINTS in data/scripts/parquet_to_pmtiles.py (the bake ships the same curves for PMTiles).
export const CURVE_POINTS = 101;

/** 101-point CDF curve of `values`, capped at their p99.9 (the colour domain's robust top).
 *  Without weights: the plain count quantiles. With weights (same length; non-finite or ≤ 0
 *  entries are ignored): the weighted quantile — the value below which fraction f of the total
 *  weight sits — so even fractions split the weight (e.g. dollars) into equal shares.
 *  Mirrors compute_render_curves() in parquet_to_pmtiles.py. Returns null when there's no data. */
export function cdfCurve(values: number[], weights?: number[] | null): number[] | null {
  if (!values.length) return null;
  const cap = percentile(values, 99.9);
  const fr = Array.from({ length: CURVE_POINTS }, (_, i) => i / (CURVE_POINTS - 1));
  if (!weights) return fr.map(f => Math.min(percentile(values, f * 100), cap));
  const idx: number[] = [];
  for (let i = 0; i < values.length; i++) {
    const w = weights[i];
    if (Number.isFinite(values[i]) && Number.isFinite(w) && w > 0) idx.push(i);
  }
  if (!idx.length) return null;
  idx.sort((a, b) => values[a] - values[b]);
  const cum = new Float64Array(idx.length);
  let total = 0;
  for (let i = 0; i < idx.length; i++) { total += weights[idx[i]]; cum[i] = total; }
  const out: number[] = [];
  let j = 0;
  for (const f of fr) {
    const target = f * total;
    while (j < idx.length - 1 && cum[j] < target) j++;   // first index with cum ≥ target
    out.push(Math.min(values[idx[j]], cap));
  }
  out[0] = Math.min(values[idx[0]], cap);
  return out;
}

/** Value at fraction f (0..1) of a curve from cdfCurve / the bake, linear between its points. */
export function curveAt(curve: number[], f: number): number {
  const x = Math.min(1, Math.max(0, f)) * (curve.length - 1);
  const i = Math.floor(x);
  if (i >= curve.length - 1) return curve[curve.length - 1];
  return curve[i] + (curve[i + 1] - curve[i]) * (x - i);
}
