// One growth population: the viewer's Stats rates, Plots dots and
// CSV exports count the segments Python flagged, the summary's population.
//   node viewer/growth-population-check.mjs VIEWER_BUNDLE.json
// Exit 1 when a surface's count or median differs from summary.growth_rate_um_min.
import { readFileSync } from 'node:fs';
import { buildModel } from './src/model.js';
import { segmentRates } from './src/result.js';
import { scopedSegmentsCsv } from './src/exports.js';

const path = process.argv[2];
if (!path) { console.error('usage: node viewer/growth-population-check.mjs BUNDLE.json'); process.exit(2); }
const raw = JSON.parse(readFileSync(path, 'utf8'));
const model = buildModel(raw, {});
const rate = model.summary.growth_rate_um_min;
const med = (v) => { const s = [...v].sort((a, b) => a - b); const n = s.length; return n % 2 ? s[(n - 1) / 2] : (s[n / 2 - 1] + s[n / 2]) / 2; };
const stats = segmentRates(model, 'growth');
const csv = scopedSegmentsCsv(model, model.tracks, 'all').trim().split('\n');
const head = csv[0].split(',');
const k = head.indexOf('counts_for_growth_rate');
const kind = head.indexOf('kind');
const flagged = k < 0 ? -1 : csv.slice(1).filter((r) => { const c = r.split(','); return c[kind] === 'growth' && c[k] === 'True'; }).length;
const rows = [
  ['summary (header)', rate.n, rate.median],
  ['Stats/Plots segmentRates', stats.length, med(stats)],
  ['CSV counts_for_growth_rate True', flagged, null],
];
for (const [name, n, m] of rows) console.log(`${name.padEnd(34)} n=${n} median=${m === null ? '-' : m.toFixed(2)}`);
const bad = stats.length !== rate.n || Math.abs(med(stats) - rate.median) > 5e-7 * Math.max(1, rate.median) || flagged !== rate.n;
if (bad) { console.error('FAIL: a viewer surface does not read the summary population'); process.exit(1); }
console.log('ok');
