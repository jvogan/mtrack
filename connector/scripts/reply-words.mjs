// Every tool reply but mt_track's (track-reply-regressions.mjs checks that one)
// leads with its answer on line 1, stays inside its word budget, and carries no
// flag code or internal name. The tools that report a saved result (mt_summarize,
// mt_view, mt_export_viewer, mt_demo_menu, the curation tools, mt_save_curation)
// run on fixtures; the analysis tools run with real Python on small simulated
// movies. mt_demo needs a downloaded movie, so it is not called here; it opens
// with the same block as mt_summarize.
// Run alone with `node scripts/regression-tests.mjs --group=testRepliesAnswerFirst`.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { assertWithinBudget, summaryFileOf } from './lib/reply-budget.mjs';

const connectorRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const fixture = name => join(connectorRoot, 'fixtures', name);
const words = text => text.split(/\s+/u).filter(Boolean).length;

// The 60-word limit, the counter and the exempt and not-yet lists are in lib/reply-budget.mjs.
// mt_track's reply text is held to the same limit in track-reply-regressions.mjs.
const textOf = reply => (reply.content ?? []).filter(part => part.type === 'text').map(part => part.text).join('\n');

// The control neuron's trust block (DMSO_220412_cell0004), as Python wrote it.
const CONTROL_TRUST = {
  growth_rate: {
    status: 'usable', blocking: [], caveats: [],
    line: 'Growth rate usable: median 19.8 µm/min (IQR 16.3–23.3), 1224 segments in 1147 tracks; expected error about ±4% (simulated at 2.2 px per frame); 19.4 to 20.0 µm/min across settings.',
    next_step: 'compare cells and experiments with mtrack table.',
  },
  event_rates: {
    status: 'usable_with_caveats', blocking: [],
    caveats: [
      { code: 'segments_from_comets', source: 'flag', reason: 'EB comets mark growing ends only; a vanished comet is not necessarily a catastrophe.' },
      { code: 'border_censoring_informative', source: 'flag', reason: 'The disappearance rate is given with and without tracks ending at the image edge.' },
    ],
    line: "Comet disappearance rate usable with caveats: 7.16 comets stop being tracked per minute of growth after a comet's fifth detection (1,062 endings), 7.07 without edge endings, 0.593 back-gap reappearances per minute of growth, and this movie resolves up to 15.0 per minute; EB comets mark growing ends only; a vanished comet is not necessarily a catastrophe (+1 more caveat).",
    next_step: 'compare cells and experiments with mtrack table.',
  },
  routine_notes: ['many_short_tracks'],
};

// Growth-rate trust entries mtrack wrote for real runs: taxol cell 0, the control neuron
// restricted to a region, the curated control and the hz25 plane whose rate is withheld.
const SAVED_GROWTH = {
  taxol: { phrase: "linking distance 0.81 µm unchecked", growth: {"status": "usable_with_caveats", "blocking": [], "caveats": [{"code": "growth_rate_linking_unmeasured", "source": "measurement", "reason": "Linking distance 0.81 µm unchecked: other distances tried gave no rate."}], "line": "Growth rate usable with caveats: median 15.8 µm/min (IQR 12.8–19.9), 464 segments in 440 tracks; expected error about ±4%; 15.8 to 15.9 µm/min across settings; linking distance 0.81 µm unchecked: other distances tried gave no rate.", "next_step": "quote the median with its expected error, track count and caveats."} },
  roi: { phrase: "region of interest only", growth: {"status": "usable_with_caveats", "blocking": [], "caveats": [{"code": "roi_restricted", "source": "flag", "reason": "Region of interest only; divide per-area values by its area."}], "line": "Growth rate usable with caveats: median 19.6 µm/min (IQR 16.3–23.3), 951 segments in 886 tracks; 19.6 to 19.9 µm/min across settings; region of interest only; divide per-area values by its area.", "next_step": "quote the median with its track count and caveats; its expected error is unknown."} },
  curated: { phrase: "this result was curated after tracking", growth: {"status": "usable_with_caveats", "blocking": [], "caveats": [{"code": "human_curated", "source": "flag", "reason": "This result was curated after tracking; cite the curation log with its numbers."}, {"code": "assistant_edits_unreviewed", "source": "flag", "reason": "Unconfirmed assistant track decisions make this result assistant-curated."}], "line": "Growth rate usable with caveats: median 19.8 µm/min (IQR 16.3–23.3), 1224 segments in 1147 tracks; 19.8 to 20.0 µm/min across settings; this result was curated after tracking; cite the curation log with its numbers (+1 more caveat).", "next_step": "quote the median with its track count and caveats; its expected error is unknown."} },
  withheld: { phrase: "comets move too far between frames to follow", growth: {"status": "withheld", "blocking": [{"code": "linking_gate_truncates_growth", "source": "linking_gate", "reason": "Steps between frames reach the 0.84 µm (8.41 px) linking distance, and a longer one would join neighbouring spots; shorten the frame interval."}, {"code": "linking_too_permissive", "source": "flag", "reason": "Crowded spots make speeds and rates unreliable."}], "caveats": [{"code": "z_plane_2d", "source": "flag", "reason": "One focal plane of a Z stack; read speeds as in-plane, endings as possible exits."}], "line": "Growth rate withheld: comets move too far between frames to follow, and leave this plane; image faster (shorter frame interval) (+1 more reason).", "next_step": "shorten the frame interval."} },
};

// What stays in structuredContent and the result file, never in the words.
const BANNED = [
  [/\[[a-z][a-z0-9_]*\]/u, 'a bracketed flag code'],
  [/\bcontract\b/iu, '"contract"'], [/\bgates?\b/iu, '"gate"'], [/back-?gap/iu, '"back-gap"'],
  [/QC verdict/iu, '"QC verdict"'], [/\bPASS\b|\bWARN\b|\bFAIL\b/u, 'a verdict word'],
  [/across settings/u, '"across settings" (name what was varied)'],
  [/mtrack\.[a-z_]+(?:\.[a-z0-9_]+)*/u, 'a schema or function name'],
  [/source tree|parameter profile|\bsha-?256\b/iu, 'a source or profile hash'],
  // A pixel size keeps the digits its metadata gives.
  // A pixel size is quoted as the file records it ("0.107 µm/px", "0.107 µm per pixel").
  [/\b\d+\.\d{3,}\b(?! µm\/px| µm per pixel)/u, 'a number past its precision'],
];
// A methods paragraph cites the software version; no other reply prints one.
const VERSION_LINE = [/\bmtrack \d+\.\d+/u, 'a version line'];

/** Fails on a banned name, a reply over budget, or a first line that does not answer. */
function checkReply(tool, reply, { budget = 220, line1, flagCodes }) {
  const text = textOf(reply);
  // Paths, the select object and tool names are handles the assistant acts on; the rest is read by a person.
  const prose = text.split('\n').filter(line => !line.startsWith('/') && !line.startsWith('{')).join('\n')
    .replace(/(^|[\s(])\/[^\s)]+/gu, '$1').replace(/\bmt_[a-z_]+\b/gu, '');
  for (const [pattern, what] of tool === 'mt_methods' ? BANNED : [...BANNED, VERSION_LINE]) {
    assert.doesNotMatch(prose, pattern, `${tool}: ${what} in the reply:\n${text}`);
  }
  // Every flag code the result carries stays out of the words.
  for (const code of flagCodes ?? (reply.structuredContent?.document?.qc?.flags ?? []).map(flag => flag.code)) {
    assert(!prose.includes(code), `${tool}: flag code ${code} in the reply:\n${text}`);
  }
  assert(words(text) <= budget, `${tool}: ${words(text)} words, budget ${budget}:\n${text}`);
  // At most 60 words above the files; the exempt list is in lib/reply-budget.mjs.
  assertWithinBudget(tool.split(' ')[0], reply, assert);
  assert.match(text.split('\n')[0], line1, `${tool}: line 1 does not answer:\n${text}`);
  assert((text.match(/^Next: /gmu) ?? []).length <= 1, `${tool}: more than one Next line`);
  return text;
}

const QUOTED = String.raw`\d+\.\d µm\/min(?: ±\d+%)?, usable(?: with caveats)? \(\d+ segments(?:, \d+| in \d+ of \d+) tracks\)`;

/** Line 1 of each tool's reply: the answer to what the caller asked. */
const LINE_1 = {
  mt_synth: new RegExp(String.raw`^Growth rate: ${QUOTED}.*\. The simulated truth is \d+\.\d µm\/min \(\d+ growth episodes\)\.$`, 'u'),
  mt_check: /^(?:Growth rate across linking distances(?: \d+\.\d px to \d+\.\d px: \d+\.\d to \d+\.\d µm\/min, \d+\.\d% apart|: \d+ of \d+ runs gave a rate)|\d+ of \d+ linking distances gave a rate: \d+\.\d to \d+\.\d µm\/min over )/u,
  'mt_check threshold': /^(?:Growth rate across detection thresholds|\d+ of \d+ detection thresholds gave a rate)/u,
  // Tracks another tool made were imported, not detected or tracked here.
  mt_methods: /^[A-Z][^\n]* (?:were|was) (?:detected|tracked|imported)/u,
  // Where comets disappear leads; regions with too few endings say so and give the field's rate.
  mt_regions: /^(?:Comets disappear |No part stands out: comets disappear |Too few comet endings to compare: )/u,
  mt_export: /^Wrote \d[\d,]* tracks \(\d[\d,]* observed points\) as tracks-csv\.$/u,
  mt_import_tracks: new RegExp(String.raw`^Growth rate from the TrackMate tracks(?:: ${QUOTED}| withheld[ :(]| not measured[ :(])`, 'u'),
  mt_stats_table: new RegExp(String.raw`^\S+: ${QUOTED}`, 'u'),
  // The lines by name, then the streaks measured (never a comet count).
  mt_kymograph: /^(?:Tracks? \d[\d, ]*|Lines? [A-H](?:–[A-H])?|\d+ lines)[,:][^\n]* (?:\d+ streaks? measured|no streak)/u,
  mt_review_gallery: /^Review page: \d+ tiles?, \d+ tracked/u,
  mt_open_movie: /^(?:This is a movie, not a tracking result|[^\n:]+: \d+ frames)/u,
  mt_suggest: /^Detection threshold: \d+(?:\.\d)?/u,
  // The comparison leads when the table could make one; otherwise the progress line, then the group means.
  mt_track_many: /^(?:Growth rate, \S+ against \S+: [+-]?\d+\.\d µm\/min.*\.$|\d+ of \d+ movies tracked\.$)/u,
  mt_dataset_catalog: /^\d+ of \d+ datasets match/u,
};

const BUDGET = { mt_methods: 320 };

/** An analysis tool's reply: no error, then its own line 1 and budget. */
function analysed(tool, reply, flagCodes) {
  assert.notEqual(reply.isError, true, `${tool}: ${JSON.stringify(reply.content).slice(0, 600)}`);
  return checkReply(tool, reply, { budget: BUDGET[tool] ?? 220, line1: LINE_1[tool], flagCodes });
}

/** Numbers round as Python prints them, and a label, a date or a pixel size keeps every digit. */
function numbersKeepTheirMeaning(replyText) {
  const { oneDecimal, shortNumber, comparisonText, biologyReply, growthLine } = replyText;
  // Python's f"{x:.1f}" takes the even digit on an exact tie; 19.35 lies above its tie.
  assert.deepEqual([19.25, 19.75, 0.25, 19.35, -19.25].map(oneDecimal), ['19.2', '19.8', '0.2', '19.4', '-19.2']);
  assert.deepEqual([0.125, 19.25, 7].map(shortNumber), ['0.12', '19.2', '7']);

  const group = 'nocodazole 0.05 µM';
  const reference = 'DMSO 12.04.2022';
  const headline = `${group} 17.16 against ${reference} 20.66 µm/min: -3.50 µm/min (-16.9%), 95% CI -6.27 to -0.73 µm/min over 3 movies per group.`;
  const text = `${headline} Pixel size differs between groups (0.107 µm against 0.065 µm).`;
  const line = comparisonText({ reference, means_um_min: [20.663841, 17.163719], difference_um_min: -3.500122, difference_pct: -16.93839, ci95_um_min: [-6.27145, -0.728794], headline, text });
  assert.equal(line, `${group} 17.2 against ${reference} 20.7 µm/min: -3.5 µm/min (-16.9%), 95% CI -6.3 to -0.7 µm/min over 3 movies per group. Pixel size differs between groups (0.107 µm against 0.065 µm).`);
  assert.equal(comparisonText({ reference, text }), text, 'without its numbers a comparison is printed as Python wrote it');
  const single = `${group} 12.00 against ${reference} 6.00 µm/min: +6.00 µm/min (+100.0%), no interval from one movie in a group.`;
  assert.equal(comparisonText({ reference, means_um_min: [6, 12], difference_um_min: 6, difference_pct: 100, ci95_um_min: null, headline: single, text: single }),
    `${group} 12.0 against ${reference} 6.0 µm/min: +6.0 µm/min (+100.0%), no interval from one movie in a group.`);
  // The name ends at the one " against <reference> " that the reference mean and " µm/min: " follow,
  // so a label holding " against DMSO ", brackets, dots, bars or plus signs keeps every character.
  const demo = { means_um_min: [20.663841, 17.163719], difference_um_min: -3.500122, difference_pct: -16.93839, ci95_um_min: [-6.27145, -0.728794] };
  const demoRow = (name, against, referenceMean = '20.66') => {
    const head = `${name} 17.16 against ${against} ${referenceMean} µm/min: -3.50 µm/min (-16.9%), 95% CI -6.27 to -0.73 µm/min over 3 movies per group.`;
    return { reference: against, ...demo, headline: head, text: `${head} 3 movies per group from one imaging date (2022-04-12).` };
  };
  for (const [name, against] of [['x A against DMSO 1.25', 'DMSO'], ['A (+)', 'a.b'], ['a.b', 'A|B'], ['A|B', 'A (+)'], [group, 'DMSO'], ['Taxol', 'DMSO']]) {
    assert.equal(comparisonText(demoRow(name, against)),
      `${name} 17.2 against ${against} 20.7 µm/min: -3.5 µm/min (-16.9%), 95% CI -6.3 to -0.7 µm/min over 3 movies per group. 3 movies per group from one imaging date (2022-04-12).`);
  }
  // A number after the split that is not the reference mean, or the split found twice: Python's words.
  for (const row of [demoRow('A', 'DMSO', '20.67'), demoRow('A against DMSO 20.66 µm/min: B', 'DMSO')]) {
    assert.equal(comparisonText(row), row.text);
  }
  const table = biologyReply([
    `Measurement    ${group}    ${reference}    ${group} - ${reference}`,
    'Comet density    33.51 per 100 µm² (3)    30.02 per 100 µm² (3)    +3.49, 95% CI -1.23 to +8.21',
    'Pixel size differs between groups (0.107 µm against 0.065 µm).',
  ], 2);
  assert.deepEqual(table.lines, [
    `Comet density: ${group} 33.5 per 100 µm² (3), ${reference} 30.0 per 100 µm² (3); difference +3.5, 95% CI -1.2 to +8.2.`,
    'Pixel size differs between groups (0.107 µm against 0.065 µm).',
  ]);

  // Rules before revision 8 stated no error, so an older line's silence is not "unknown".
  const plain = { status: 'usable', line: 'Growth rate usable: median 15.0 µm/min (IQR 12.0–18.0), 20 segments in 20 tracks.', caveats: [] };
  assert.equal(growthLine(plain, { revision: 7 }), 'Growth rate: 15.0 µm/min, usable (20 segments, 20 tracks).');
  assert.equal(growthLine(plain, { revision: null }), 'Growth rate: 15.0 µm/min, usable (20 segments, 20 tracks).');
  assert.equal(growthLine(plain, { revision: 12 }), 'Growth rate: 15.0 µm/min, usable (20 segments, 20 tracks); expected error unknown.');
  const region = { ...SAVED_GROWTH.roi.growth };
  assert.match(growthLine(region, { revision: 7 }), /; region of interest only; expected error unknown\.$/u);
  // The growth entry of a simulated movie saved under rules revision 6, with the arguments mt_stats_table (one line
  // per movie) and mt_regions ("Whole field") pass: no "expected error unknown", and the stored "14.87" reads "14.9".
  const revision6 = {
    status: 'usable_with_caveats',
    caveats: [{ code: 'few_tracks', source: 'flag', reason: 'Only 24 growth segments, under 30; pool more fields of view before comparing conditions.' }],
    line: 'Growth rate usable with caveats: median 14.87 µm/min (IQR 13.12–15.64), 24 segments from 23 tracks; only 24 growth segments, under 30; pool more fields of view before comparing conditions.',
  };
  for (const label of ['movie', 'Whole field']) {
    assert.equal(growthLine(revision6, { label, revision: 6 }), `${label}: 14.9 µm/min, usable with caveats; only 24 growth segments, under 30.`);
  }
}

/** Every caveat code mtrack.trust writes has a short name of at most 4 words (replyText.ts CAVEAT_SHORT_NAMES). */
function checkCaveatShortNames(named) {
  const trust = readFileSync(resolve(connectorRoot, '..', 'python', 'src', 'mtrack', 'trust.py'), 'utf8');
  const effects = trust.slice(trust.indexOf('\nFLAG_EFFECTS'), trust.indexOf('\n_FLAG_PRIORITY'));
  const codes = new Set([
    ...[...trust.matchAll(/_reason\(\s*"([a-z_0-9]+)"/gu)].map(match => match[1]),
    ...[...trust.matchAll(/"code": "([a-z_0-9]+)"/gu)].map(match => match[1]),
    ...[...effects.matchAll(/^\s+"([a-z_0-9]+)": \{[^\n]*CAVEAT/gmu)].map(match => match[1]),
  ]);
  assert(codes.size >= 30, `found only ${codes.size} caveat codes in trust.py`);
  for (const code of codes) {
    assert(typeof named[code] === 'string', `caveat code ${code} has no short name in replyText.ts CAVEAT_SHORT_NAMES`);
    assert(words(named[code]) <= 4, `${code}: short name over 4 words`);
  }
}

export async function testRepliesAnswerFirst({ withClient, scratch, repositoryRoot, modules, pass = () => {} }) {
  numbersKeepTheirMeaning(modules.replyText);
  checkCaveatShortNames(modules.replyText.CAVEAT_SHORT_NAMES);
  const python = process.env.MTRACK_PYTHON?.trim() || 'auto';
  const directory = join(scratch, 'reply-words');
  mkdirSync(directory, { recursive: true });
  // A usable result: the minimal fixture with the control neuron's growth rate and trust block.
  const usable = JSON.parse(readFileSync(fixture('minimal-result.v1.json'), 'utf8'));
  usable.summary.growth_rate_um_min = { median: 19.78239, mad: 5.121887, mean: 20.002535, sd: 5.648097, n: 1224, n_tracks_contributing: 1147 };
  usable.summary.catastrophe_freq_per_min = { ...usable.summary.catastrophe_freq_per_min, unexplained_termination_rate: 7.156779, excluding_border_terminations: 7.067778 };
  usable.qc.trust = CONTROL_TRUST;
  const usablePath = join(directory, 'usable.json');
  writeFileSync(usablePath, JSON.stringify(usable));
  const bundlePath = join(directory, 'bundle.json');
  copyFileSync(fixture('minimal-bundle.v1.json'), bundlePath);
  const resultPath = join(directory, 'result.json');
  copyFileSync(fixture('minimal-result.v1.json'), resultPath);

  await withClient({ MTRACK_PYTHON: python, MTRACK_DATA_HOME: join(directory, 'data') }, async client => {
    const call = (name, args) => client.callTool({ name, arguments: args }, undefined, { timeout: 600000 });

    const summary = checkReply('mt_summarize', await call('mt_summarize', { result_path: usablePath }), {
      line1: /^Growth rate: 19\.8 µm\/min ±4%, usable \(1224 segments(?:, 1147| in 1147 of \d+) tracks\)\.$/u,
    });
    // Two sentences of at most 20 words each (the one sentence was 35).
    // The rate, then each stored caveat in a few words (the block was 63 words, now 25).
    assert.match(summary, /^Comet disappearance rate: 7\.2 per min of growth after a comet's fifth detection \(1,062 endings\); usable with caveats\.\n7\.1 without edge endings; not a catastrophe frequency\.$/mu);
    assert.equal(summary.split('catastrophe frequency').length - 1, 1, 'the comet caveat is said once');
    // What the reply leaves out stays in the one file it lists: each caveat's full reason and the movie.
    const listed = summary.split('\n').slice(summary.split('\n').indexOf('Files') + 1);
    assert.deepEqual(listed, [usablePath]);
    const kept = JSON.parse(readFileSync(usablePath, 'utf8'));
    assert.deepEqual(kept.qc.trust.event_rates.caveats.map(caveat => caveat.reason), CONTROL_TRUST.event_rates.caveats.map(caveat => caveat.reason));
    assert.match(kept.qc.trust.event_rates.line, /7\.07 without edge endings, .* resolves up to 15\.0 per minute/u);
    assert.deepEqual([kept.source.filename, kept.source.n_frames, kept.source.pixel_size_um, kept.source.frame_interval_s], ['eb3_tirf_demo.tif', 8, 0.107, 2]);
    assert(!/^Movie: /mu.test(summary), 'the movie line is back in the reply');

    const measured = join(directory, 'with-biology');
    mkdirSync(measured);
    const measuredPath = join(measured, 'result.json');
    copyFileSync(usablePath, measuredPath);
    const { biology_table: biology } = JSON.parse(readFileSync(fixture('cell0004-track-reply.v1.json'), 'utf8'));
    writeFileSync(join(measured, 'biology.json'), JSON.stringify({
      schema: 'mtrack.biology.v1',
      source: { filename: kept.source.filename, n_frames: kept.source.n_frames },
      table_text: biology.join('\n'),
    }));
    const measuredReply = await call('mt_summarize', { result_path: measuredPath });
    assert.notEqual(measuredReply.isError, true, textOf(measuredReply));
    assertWithinBudget('mt_summarize', measuredReply, assert);
    const measurements = textOf(measuredReply);
    assert.match(measurements, /^- 86% of growth segments in processes head away from the cell body \(CI 83-88%; 776 segments\)\.$/mu);
    assert.match(measurements, /^- Growth direction: .*Rayleigh p 0\.0029/mu);

    // More than three caveats (the taxol cell's five): one line of short names, none dropped or merged,
    // and the one file the reply lists keeps each caveat's full sentence.
    const many = JSON.parse(readFileSync(usablePath, 'utf8'));
    many.qc.trust = JSON.parse(readFileSync(fixture('trust-five-caveats.v1.json'), 'utf8'));
    many.summary.dynamics = { ...many.summary.dynamics, f_cat_max_observable_per_min: 15 };
    // 20 analysed tracks: the fixture's 2 would add a small-sample line the taxol cell (440 tracks) does not have.
    many.tracks = Array.from({ length: 20 }, (_, index) => ({ ...many.tracks[index % many.tracks.length], id: index }));
    Object.assign(many.summary, { n_tracks: 20, n_tracks_analysed: 20 });
    const manyPath = join(directory, 'five-caveats.json');
    writeFileSync(manyPath, JSON.stringify(many));
    const manyReply = await call('mt_summarize', { result_path: manyPath });
    const manyText = checkReply('mt_summarize (five caveats)', manyReply, {
      line1: /^Growth rate: 19\.8 µm\/min, usable with caveats \(1224 segments(?:, 1147| in 1147 of \d+) tracks\); expected error unknown\.$/u,
    });
    assertWithinBudget('mt_summarize', manyReply, assert);
    const caveatLines = manyText.split('\n').filter(line => line.startsWith('Caveats: '));
    assert.equal(caveatLines.length, 1, manyText);
    const names = caveatLines[0].slice('Caveats: '.length).replace(/\.$/u, '').split('; ');
    assert.deepEqual(names, ['drift unchecked', '7.1 without edge endings', 'ceiling 15/min', 'not catastrophe frequency', 'linking distance untested']);
    for (const name of names) assert(words(name) <= 4, `${name}: over 4 words`);
    const codes = new Set([...many.qc.trust.growth_rate.caveats, ...many.qc.trust.event_rates.caveats].map(caveat => caveat.code));
    assert.equal(codes.size, names.length, 'one short name per caveat');
    const manyListed = manyText.split('\n').slice(manyText.split('\n').indexOf('Files') + 1);
    assert.deepEqual(manyListed, [manyPath]);
    const manyKept = JSON.stringify(JSON.parse(readFileSync(manyPath, 'utf8')).qc.trust);
    for (const caveat of [...many.qc.trust.growth_rate.caveats, ...many.qc.trust.event_rates.caveats]) {
      assert(manyKept.includes(JSON.stringify(caveat.reason)), `${caveat.code}: its sentence is not in ${manyPath}`);
    }
    checkReply('mt_summarize (curated, rate withheld)', await call('mt_summarize', { result_path: fixture('curated-unknown-count.v1.json') }), {
      line1: /^Growth rate withheld \(4 segments, 4 tracks\): only 4 growth segments, under 12; pool more cells or fields of view first\.$/u,
    });
    assert.equal(textOf(await call('mt_summarize', { result_path: fixture('curated-unknown-count.v1.json') })).split('only 4 growth segments').length
      + textOf(await call('mt_summarize', { result_path: fixture('curated-unknown-count.v1.json') })).split('Only 4 growth segments').length, 3,
      'the growth rate\'s reason is said once');
    checkReply('mt_summarize (older result)', await call('mt_summarize', { result_path: resultPath }), { line1: /^Growth rate: 15\.0 µm\/min/u });

    // Each caveat or reason reaches the reader, in mt_summarize and mt_view, on real trust entries.
    for (const [name, { phrase, growth }] of Object.entries(SAVED_GROWTH)) {
      const saved = JSON.parse(readFileSync(usablePath, 'utf8'));
      saved.qc.trust = { ...CONTROL_TRUST, growth_rate: growth };
      saved.qc.trust_rules_revision = 12;
      const path = join(directory, `saved-${name}.json`);
      writeFileSync(path, JSON.stringify(saved));
      for (const tool of ['mt_summarize', 'mt_view']) {
        const reply = await call(tool, { result_path: path });
        assert.notEqual(reply.isError, true, `${tool} on ${name}: ${textOf(reply).slice(0, 400)}`);
        // Over three caveats, the reply names each on one "Caveats:" line by its short name.
        const named = textOf(reply).split('\n').find(line => line.startsWith('Caveats: '))?.slice('Caveats: '.length).replace(/\.$/u, '').split('; ') ?? [];
        const short = modules.replyText.CAVEAT_SHORT_NAMES[growth.caveats?.[0]?.code];
        assert(textOf(reply).includes(phrase) || named.includes(short), `${tool} on ${name} does not say "${phrase}" or "${short}":\n${textOf(reply)}`);
      }
    }
    // A result saved under rules that stated no error says nothing about the error.
    const older = JSON.parse(readFileSync(usablePath, 'utf8'));
    older.qc.trust = { ...CONTROL_TRUST, growth_rate: { ...CONTROL_TRUST.growth_rate, line: 'Growth rate usable: median 19.8 µm/min (IQR 16.3–23.3), 1224 segments in 1147 tracks.' } };
    older.qc.trust_rules_revision = 7;
    writeFileSync(join(directory, 'older.json'), JSON.stringify(older));
    checkReply('mt_summarize (rules revision 7)', await call('mt_summarize', { result_path: join(directory, 'older.json') }), {
      line1: /^Growth rate: 19\.8 µm\/min, usable \(1224 segments(?:, 1147| in 1147 of \d+) tracks\)\.$/u,
    });

    const view = await call('mt_view', { result_path: bundlePath });
    const viewText = checkReply('mt_view', view, { line1: /^Requested the viewer for eb3_tirf_demo\.tif \((?:\d+ movie frames|no movie frames)\)\.$/u, budget: 120 });
    assert.match(viewText.split('\n')[1], /^Growth rate[ :]/u, 'mt_view: the growth line does not follow the receipt');
    checkReply('mt_export_viewer', await call('mt_export_viewer', { result_path: bundlePath }), {
      line1: /^Viewer page saved: \S+\.html \([\d.]+ [KM]iB, (?:\d+ movie frames inside|no movie frames)\)\.$/u,
    });
    checkReply('mt_demo_menu', await call('mt_demo_menu', {}), { line1: /^Start here: call mt_synth with no arguments\./u });

    const select = await call('mt_curation_select', { result_path: resultPath, criterion: 'frame_span_below', parameters: { frames: 100 } });
    checkReply('mt_curation_select', select, { line1: /^Tracks that span fewer than 100 frames: \d+ of the \d+ analysed tracks\. Nothing was changed\.$/u });
    const trackId = select.structuredContent?.matched?.[0]?.trackId;
    assert(Number.isInteger(trackId), 'mt_curation_select matched no track');
    const logPath = join(directory, 'log.json');
    const added = await call('mt_curation_add_ops', {
      result_path: resultPath, output_path: logPath, operations: [{ op: 'reject_track', track_id: trackId }], author_name: 'Claude',
    });
    const addedText = checkReply('mt_curation_add_ops', added, { line1: new RegExp(`^Added 1 assistant operation \\(author Claude\\) to the log, affecting track ${trackId}\\.$`, 'u') });
    assert.match(addedText, new RegExp(`^Rejected by an assistant and left out of the numbers when applied, awaiting a person in the viewer: ${trackId}\\.$`, 'mu'));
    checkReply('mt_curation_review', await call('mt_curation_review', { result_path: resultPath, curation_path: logPath }), {
      line1: new RegExp(`^1 track awaits a person: ${trackId}, rejected by an assistant, already left out of the measurements\\.$`, 'u'),
    });
    const applied = await call('mt_apply_curation', { result_path: resultPath, curation_path: logPath, output_path: join(directory, 'curated.json') });
    const appliedText = checkReply('mt_apply_curation', applied, { line1: /^Growth rate[ :]/u });
    // At most 60 words: what was replayed, then one step, the person's confirmation.
    assert.match(appliedText, /^Replayed 1 edit: 1 track rejected\.\nNext: the person confirms the edits in the viewer; detail: mt_summarize on curated\.json\.\n/mu, appliedText);
    assert.doesNotMatch(appliedText, /curated after tracking/u, 'line 1 says the curation the replay line says');
    // The sentences that left the reply are in the summary file it lists first.
    const appliedSummary = summaryFileOf(applied);
    assert.equal(appliedText.split('\nFiles\n')[1].split('\n')[0], join(directory, 'curated.summary.txt'));
    if (/^Comet disappearance rate: /mu.test(appliedSummary)) assert.match(appliedSummary, /not a catastrophe frequency\.$/mu, appliedSummary);
    for (const sentence of ['Replayed 1 curation operation: 1 track rejected. 1 of 1 by an assistant; 1 track awaits a person.',
      'Rejected tracks stay in the tables, marked "rejected"; the statistics leave them out.',
      'Next: These numbers include assistant decisions no person has confirmed; the person confirms or undoes them in the viewer.']) {
      assert(appliedSummary.includes(sentence), `the summary file lacks ${JSON.stringify(sentence)}:\n${appliedSummary}`);
    }

    const saved = await call('mt_save_curation', { bundle_id: view.structuredContent.bundle.id, kind: 'curation', text: readFileSync(logPath, 'utf8') });
    checkReply('mt_save_curation', saved, { line1: /^(Saved curation, [\d,]+ bytes|.+)/u });
  });

  await replyWordsOfAnalysisTools({ withClient, scratch, repositoryRoot, python });
  pass('tool replies answer first, inside their word budget, with no flag codes or internal names');
}

async function replyWordsOfAnalysisTools({ withClient, scratch, repositoryRoot, python }) {
  assert(python !== 'auto', 'set MTRACK_PYTHON to the development interpreter');
    const directory = join(scratch, 'analysis-replies');
  mkdirSync(directory, { recursive: true });
  await withClient({ MTRACK_PYTHON: python, MTRACK_DATA_HOME: join(directory, 'data') }, async client => {
    const call = (name, args) => client.callTool({ name, arguments: args }, undefined, { timeout: 900_000, resetTimeoutOnProgress: true });

    const synthReply = await call('mt_synth', { output_dir: join(directory, 'synth'), seed: 2 });
    const synth = synthReply.structuredContent;
    const movie = synth.moviePath;
    const synthResult = JSON.parse(readFileSync(synth.resultPath, 'utf8'));
    const synthText = analysed('mt_synth', synthReply, (synthResult.qc?.flags ?? []).map(flag => flag.code));
    // mt_synth scores the growth rate; the event rate and its caveats (seed 2 stores the image-edge and
    // sampling-ceiling ones) moved to the result file the reply lists, where mt_summarize reads them.
    const eventCaveats = (synthResult.qc?.trust?.event_rates?.caveats ?? []).map(caveat => caveat.code);
    for (const code of ['border_censoring_informative', 'catastrophe_near_sampling_ceiling']) {
      assert(eventCaveats.includes(code), `mt_synth seed 2 no longer stores the ${code} caveat: ${eventCaveats.join(', ')}`);
    }
    assert(synthText.split('\n').includes(synth.resultPath), `mt_synth does not list its result file:\n${synthText}`);
    assert.doesNotMatch(synthText, /^Comet disappearance rate/mu, 'mt_synth prints the event rate again');
    // It says what it scores: tracked spots (mt_compare with the truth scores every detected spot).
    assert.match(synthText, /^Tracked spots: \d+% of simulated comets found, \d+% real; tracks \d+% pure\.$/mu);
    // The synth result was tracked from memory; the other tools need a result tracked from the movie file.
    const tracked = await call('mt_track', { movie_path: movie, output_path: join(directory, 'result.json'), viewer_bundle_path: join(directory, 'viewer.json') });
    assert.notEqual(tracked.isError, true, JSON.stringify(tracked.content).slice(0, 600));
    // The one real mt_track call here is held to 60 words too (three demo runs once passed 60 unseen).
    assertWithinBudget('mt_track', tracked, assert);
    const result = join(directory, 'result.json');
    // mt_curation_select on a result with many tracks (the fixture above has two): ten ids in words,
    // every id in the select object; 98 words above nothing on the control neuron before it was shortened.
    const manySelect = await call('mt_curation_select', { result_path: result, criterion: 'frame_span_below', parameters: { frames: 1000 } });
    const manySelectText = checkReply('mt_curation_select', manySelect, {
      line1: /^Tracks that span fewer than 1000 frames: \d+ of the \d+ analysed tracks\. Nothing was changed\.$/u,
    });
    const allIds = manySelect.structuredContent.select.expect_track_ids;
    assert(allIds.length > 10, `the synth result has ${allIds.length} tracks; this pin needs more than ten`);
    const shownIds = manySelect.structuredContent.matched.slice(0, 10).map(entry => entry.trackId);
    assert.match(manySelectText, new RegExp(`^Track ids: ${shownIds.join(', ')}, and ${manySelect.structuredContent.nMatched - 10} more\\.$`, 'mu'), manySelectText);
    assert(manySelectText.split('\n').includes(JSON.stringify(manySelect.structuredContent.select)), 'the select object left the reply');
    assert.match(manySelectText, /^Next: show the person these tracks; if they agree, pass this object unchanged to mt_curation_add_ops as \{"op": "reject_track", "select": <it>\}:\n\{/mu);
    // The sentence on judged tracks and a changed log moved to the tool's description.
    const selectTool = (await client.listTools()).tools.find(tool => tool.name === 'mt_curation_select');
    assert.match(selectTool.description, /mt_curation_add_ops, which skips person-judged tracks and refuses it after the log changes\./u);
    assert.doesNotMatch(manySelectText, /person-judged|a person judged/u);
    const flagCodes = (JSON.parse(readFileSync(result, 'utf8')).qc?.flags ?? []).map(flag => flag.code);

    const checked = await call('mt_check', { movie_path: movie, result_path: result });
    const checkText = analysed('mt_check', checked, flagCodes);
    // Each run's rate, counts and full reason moved to the check file the reply lists.
    assert(checkText.split('\n').includes(checked.structuredContent.check_path), checkText);
    const checkFile = JSON.parse(readFileSync(checked.structuredContent.check_path, 'utf8'));
    assert(checkFile.runs.length >= 2 && checkFile.runs.every(run => typeof run.growth_rate.line === 'string' && run.growth_rate.line !== ''), 'a run lost its line in the check file');
    assert.doesNotMatch(checkText, /^\d+\.\d px(?: \(as tracked\))?: /mu, 'mt_check prints one line per run again');
    // The threshold check came out at 72 words on the control neuron.
    analysed('mt_check threshold', await call('mt_check', { movie_path: movie, result_path: result, vary: 'threshold' }), flagCodes);
    analysed('mt_methods', await call('mt_methods', { result_path: result }), flagCodes);

    const labels = join(directory, 'halves.npy');
    const made = spawnSync(python, ['-c', [
      'import sys, numpy as np, tifffile',
      'h, w = tifffile.imread(sys.argv[1]).shape[-2:]',
      'labels = np.ones((h, w), dtype=np.int32); labels[:, w // 2:] = 2',
      'np.save(sys.argv[2], labels)',
    ].join('\n'), movie, labels], { encoding: 'utf8', env: { ...process.env, PYTHONPATH: join(repositoryRoot, 'python/src') } });
    assert.equal(made.status, 0, made.stderr);
    const regions = await call('mt_regions', {
      result_path: result, labels_path: labels, movie_path: movie, model: 'manual annotation', review_status: 'manual',
      output_path: join(directory, 'regions.json'),
    });
    const regionText = analysed('mt_regions', regions, flagCodes);
    const growthRows = regionText.split('\n').filter(line => line.startsWith('- Growth rate in '));
    assert(growthRows.length > 0, regionText);
    const nextAt = regionText.indexOf('\nNext: ');
    assert(nextAt > regionText.lastIndexOf('\n- Growth rate in '), regionText);
    const measuredRegions = regions.structuredContent.regions.filter(region => region.growthRateMedianUmMin !== null);
    assert(measuredRegions.length > 0, 'the synthetic result needs a reportable per-region growth rate');
    for (const region of measuredRegions) {
      const row = growthRows.find(line => line.startsWith(`- Growth rate in ${region.name} `));
      assert(row, `no growth rate in reply for ${region.name}`);
      assert.match(row, new RegExp(`\\d+ µm/min \\(${region.growthRateN} segments?, descriptive, with no regional error estimate\\)$`, 'u'));
    }
    assert(!regionText.split('\n').includes(result), 'Files lists the input result');

    const csv = join(directory, 'tracks.csv');
    analysed('mt_export', await call('mt_export', { result_path: result, to: 'tracks-csv', output_path: csv }), flagCodes);
    const imported = await call('mt_import_tracks', {
      movie_path: movie, tracks_path: csv, tracker_name: 'TrackMate', mtrack_result_path: result,
    });
    analysed('mt_import_tracks', imported, flagCodes);
    // The Methods paragraph of imported tracks says they were imported from a table.
    const importedMethods = analysed('mt_methods', await call('mt_methods', { result_path: imported.structuredContent.result_path }), flagCodes);
    assert.match(importedMethods, /^Tracks of EB comets made with \S+ were imported from a CSV table/u, importedMethods);
    const statsText = analysed('mt_stats_table', await call('mt_stats_table', { result_paths: [result], output_prefix: join(directory, 'table') }), flagCodes);
    // The value rows are a list under their heading, and one short next step follows.
    if (/^(?:Values for this movie|Mean of movie values)/mu.test(statsText)) assert.match(statsText, /^(?:Values for this movie|Mean of movie values[^\n]*):\n- /mu, statsText);
    assert.match(statsText, /^Next: look at the tracks; compare movies or replicates, not tracks\.$/mu, statsText);
    analysed('mt_kymograph', await call('mt_kymograph', {
      movie_path: movie, mode: 'track', result_path: result, track_ids: [JSON.parse(readFileSync(result, 'utf8')).tracks?.[0]?.track_id ?? 1],
      marker_mode: 'comet', output_path: join(directory, 'kymo.json'),
    }), flagCodes);
    analysed('mt_review_gallery', await call('mt_review_gallery', {
      items: [{ bundle: join(directory, 'viewer.json'), label: 'seed 2', group: 'A' }, { movie, label: 'seed 2 movie', group: 'B' }],
      output_path: join(directory, 'gallery.html'),
    }), flagCodes);
    analysed('mt_open_movie', await call('mt_open_movie', { path: movie }), flagCodes);
    analysed('mt_suggest', await call('mt_suggest', { movie_path: movie }), flagCodes);
    analysed('mt_dataset_catalog', await call('mt_dataset_catalog', { query: 'EB3' }), flagCodes);

    // Two groups of two different movies (mtrack table refuses one movie twice).
    const folder = join(directory, 'movies');
    mkdirSync(folder, { recursive: true });
    copyFileSync(movie, join(folder, 'A_1.tif'));
    for (const [seed, name] of [[3, 'A_2'], [4, 'B_1'], [5, 'B_2']]) {
      const made = (await call('mt_synth', { output_dir: join(directory, `synth${seed}`), seed })).structuredContent;
      copyFileSync(made.moviePath, join(folder, `${name}.tif`));
    }
    let many = await call('mt_track_many', { folder, pattern: '*.tif', groups: { A: 'A_*', B: 'B_*' }, output_dir: join(directory, 'many') });
    for (let attempt = 0; attempt < 120 && many.structuredContent?.status === 'running'; attempt += 1) {
      await new Promise(resolve => setTimeout(resolve, 2000));
      many = await call('mt_track_many', { folder, pattern: '*.tif', groups: { A: 'A_*', B: 'B_*' }, output_dir: join(directory, 'many') });
    }
    const manyText = analysed('mt_track_many', many, flagCodes);
    assert.doesNotMatch(manyText, /\nNo table: /u, manyText);
    if (!manyText.startsWith('Growth rate')) assert.match(manyText, /\nGroups \(mean of movie medians\):\nA: \d+\.\d µm\/min, 2 movies\nB: /u, manyText);
    else assert.match(manyText.split('\n')[1], /^Means of movie medians: \S+ \d+\.\d, \S+ \d+\.\d µm\/min\.$/u, manyText);
    // Every sentence above the movie rows keeps to 20 words.
    for (const sentence of manyText.split('\n').slice(0, 2).join(' ').split(/(?<=\.) /u)) {
      assert(words(sentence) <= 20, `mt_track_many: a ${words(sentence)}-word sentence: ${sentence}`);
    }
    // The comparison figure carries no caption sentence; the summary file the reply lists holds it.
    const manySummary = manyText.split('\n').find(line => line.endsWith('_summary.txt'));
    assert(manySummary !== undefined && /: each point is one movie; lines are group means\.$/mu.test(readFileSync(manySummary, 'utf8')), `the figure's caption left the summary file:\n${manyText}`);
  });
}
