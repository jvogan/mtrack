// The tracking summary names every caveat and blocking reason its result
// carries. Python's trust line names the first and counts the rest
// ("(+1 more)"); an in-app reply on DMSO_220412_cell0004 then told the person
// "the result records one more caveat that the summary didn't spell out".
//
// Run alone: node connector/scripts/caveat-list-regressions.mjs

import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const connectorRoot = resolve(dirname(realpathSync(fileURLToPath(import.meta.url))), '..');

const reason = (code, text) => ({ code, source: 'flag', reason: text });
// The cause half of a stored reason, as the summary is to quote it.
const causeOf = text => {
  const cause = text.replace(/\.$/u, '').split('; ')[0];
  return /^\p{Lu}\P{Lu}/u.test(cause) ? cause[0].toLowerCase() + cause.slice(1) : cause;
};

// The trust block of DMSO_220412_cell0004_after.ome.tif tracked with
// marker_mode=comet on 2026-11-15: two growth caveats, three event caveats.
const CELL0004_TRUST = {
  growth_rate: {
    status: 'usable_with_caveats',
    blocking: [],
    caveats: [
      reason('noise_dominated_tracking', 'Some tracks zigzag and are left out of the median track speed.'),
      reason('catastrophe_sampling_collapse', 'Check the zigzag tracks: 14 of 1,540 growth fits contain a direction change the segmentation did not resolve; the median tolerates this share.'),
    ],
    line: 'Growth rate usable with caveats: median 20.33 µm/min (IQR 16.60–24.68), 1540 segments from 1353 tracks; some tracks zigzag and are left out of the median track speed (+1 more).',
  },
  event_rates: {
    status: 'usable_with_caveats',
    blocking: [],
    caveats: [
      reason('segments_from_comets', 'EB comets mark growing ends only; a vanished comet is not necessarily a catastrophe.'),
      reason('catastrophe_near_sampling_ceiling', 'Direction changes were lost; a zero or missing comet-disappearance rate is not evidence of rarity.'),
      reason('border_censoring_informative', 'The disappearance rate is given with and without tracks ending at the image edge.'),
    ],
    line: 'Comet-disappearance rates usable with caveats: 4.69 unexplained endings and 0.586 back-gap reappearances per minute of growth (segmented growth time); EB comets mark growing ends only; a vanished comet is not necessarily a catastrophe (+2 more).',
  },
  routine_notes: ['many_short_tracks'],
};

export async function testSummaryNamesEveryCaveat({ document, text, scratch, pass = () => {} }) {
  const fixture = JSON.parse(readFileSync(join(connectorRoot, 'fixtures', 'minimal-result.v1.json'), 'utf8'));
  const project = (name, trust) => {
    const raw = JSON.parse(JSON.stringify(fixture));
    raw.qc.trust = trust;
    const path = join(scratch, `${name}.json`);
    writeFileSync(path, JSON.stringify(raw));
    return document.projectDocument(document.readMtrackDocument(path, name));
  };
  const reasonsOf = trust => ['growth_rate', 'event_rates']
    .flatMap(quantity => [...trust[quantity].blocking, ...trust[quantity].caveats]);

  // Every caveat on cell0004 reaches the short mt_track text and the long one.
  const cell = project('cell0004-trust', CELL0004_TRUST);
  for (const options of [{ includeCaveats: true, short: true }, { includeCaveats: true }]) {
    const summary = text.summaryText(cell, options);
    for (const entry of reasonsOf(CELL0004_TRUST)) {
      const clause = causeOf(entry.reason);
      assert(summary.includes(clause), `${entry.code} is missing from the summary: ${clause}\n${summary}`);
    }
    assert.match(summary, /^Growth rate caveats \(2\): some tracks zigzag/mu);
    assert.match(summary, /^Comet-disappearance rates caveats \(3\): EB comets mark growing ends only; direction changes were lost; the disappearance rate is given with and without tracks ending at the image edge\.$/mu);
  }

  // A line that already names its only caveat gets no second line.
  const single = JSON.parse(JSON.stringify(CELL0004_TRUST));
  single.growth_rate.caveats = single.growth_rate.caveats.slice(0, 1);
  single.growth_rate.line = single.growth_rate.line.replace(' (+1 more)', '');
  const singleLines = text.trustLines(project('single-caveat', single));
  assert.equal(singleLines.filter(line => line.startsWith('Growth rate caveats')).length, 0);

  // A withheld quantity names every blocking reason, and the list is bounded.
  const withheld = JSON.parse(JSON.stringify(CELL0004_TRUST));
  const many = Array.from({ length: 14 }, (_, index) => reason(`code_${index}`, `Cause number ${index} holds here; do something.`));
  withheld.growth_rate = {
    status: 'withheld',
    blocking: many,
    caveats: [],
    line: 'Growth rate withheld: cause number 0 holds here (+13 more).',
  };
  const withheldLines = text.trustLines(project('withheld-eight', withheld));
  const list = withheldLines.find(line => line.startsWith('Growth rate withheld because (14):'));
  assert(list, withheldLines.join('\n'));
  assert.match(list, /cause number 11 holds here; 2 more in the saved result\.$/u);
  assert.doesNotMatch(list, /cause number 12/u);
  // A long reason is cut, so the lists cannot crowd the rest of the summary out.
  const long = JSON.parse(JSON.stringify(CELL0004_TRUST));
  long.growth_rate.caveats.push(reason('long_one', `${'x'.repeat(1990)}.`));
  const longList = text.trustLines(project('long-caveat', long)).find(line => line.startsWith('Growth rate caveats (3):'));
  assert(longList && longList.length < 600, longList?.length);
  pass('the tracking summary names every caveat and blocking reason its trust block carries, one clause each, in a bounded list');
}

// Node reports the symlink-resolved path in import.meta.url unless it runs with
// --preserve-symlinks-main, which keeps the path as given. Compare the entry
// point as given first, then its real path, so both starts run the script. A
// mismatch exits 0 without output.
function isMain() {
  const entry = process.argv[1];
  if (!entry) return false;
  const given = resolve(entry);
  if (pathToFileURL(given).href === import.meta.url) return true;
  try {
    return pathToFileURL(realpathSync(given)).href === import.meta.url;
  } catch {
    return false;
  }
}

if (isMain()) {
  const { build } = await import('esbuild');
  const scratch = mkdtempSync(join(tmpdir(), 'mtrack-caveat-list-'));
  await build({
    entryPoints: {
      document: join(connectorRoot, 'src', 'document.ts'),
      text: join(connectorRoot, 'src', 'text.ts'),
    },
    outdir: join(scratch, 'modules'),
    bundle: true,
    platform: 'node',
    format: 'esm',
    target: 'node22',
    logLevel: 'silent',
  });
  const document = await import(pathToFileURL(join(scratch, 'modules', 'document.js')).href);
  const text = await import(pathToFileURL(join(scratch, 'modules', 'text.js')).href);
  try {
    await testSummaryNamesEveryCaveat({ document, text, scratch, pass: message => console.log(`PASS ${message}`) });
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
}
