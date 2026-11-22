#!/usr/bin/env node

/**
 * Check that the connector caveat agrees with the zero-detection flag from `mtrack.qc`.
 * The flag recommends the measured threshold when an override was used. If the measured
 * threshold already yielded no detections, it suggests checking the channel, z plane and
 * background. A result with no threshold suggestion has no measured value to quote.
 *
 * Run each case through Python and the connector to compare the two messages.
 *
 *     node connector/scripts/no-detections-caveat-check.mjs
 */

import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { build } from 'esbuild';

const connectorRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repositoryRoot = resolve(connectorRoot, '..');
const scratch = mkdtempSync(join(tmpdir(), 'mtrack-no-detections-caveat-'));

let passes = 0;
function pass(name) {
  passes += 1;
  process.stdout.write(`✓ ${name}\n`);
}

/**
 * The interpreter that can import the repository's `mtrack` and its test
 * fixtures. Resolution is explicit and its failure is loud: an interpreter that
 * cannot import them makes every assertion below unreachable.
 */
function resolveInterpreter() {
  const candidates = [
    process.env.MTRACK_PYTHON,
    join(repositoryRoot, '.venv', 'bin', 'python'),
    'python3',
  ].filter(candidate => typeof candidate === 'string' && candidate.length > 0);
  const failures = [];
  for (const candidate of candidates) {
    if (candidate.includes('/') && !existsSync(candidate)) {
      failures.push(`${candidate}: not on disk`);
      continue;
    }
    const probe = spawnSync(candidate, ['-c', 'import numpy, pandas, scipy'], {
      encoding: 'utf8',
    });
    if (probe.status === 0) return candidate;
    failures.push(`${candidate}: ${(probe.stderr || probe.error?.message || '').trim().split('\n').pop()}`);
  }
  throw new Error(
    'No Python interpreter can import numpy/pandas/scipy, so the zero-detection '
    + 'documents cannot be written and this gate cannot run. Set MTRACK_PYTHON to an '
    + `interpreter that can. Tried:\n  ${failures.join('\n  ')}`,
  );
}

/**
 * Write the four zero-detection documents.
 *
 * The fixture is `zero_detection_result` from `python/tests/test_qc.py` rather
 * than a copy: a copy would drift away from the branches the Python suite pins,
 * and drift between the two halves of this seam is the defect being guarded.
 */
const WRITE_DOCUMENTS = String.raw`
import os, sys
sys.path.insert(0, os.path.join(sys.argv[1], "python", "tests"))
import test_qc as t
import mtrack.qc as qcmod
import mtrack.io as mio

# The connector reads counts from the summary, so a hand-built Result needs the
# three the document validator requires. All zero: nothing was detected, nothing
# was linked, nothing was analysed.
SUMMARY = {
    "min_track_length_frames": 5,
    "dynamics": {"comet_mode": True},
    "n_detections": 0,
    "n_tracks": 0,
    "n_tracks_analysed": 0,
}

CASES = (
    ("suggestion-not-used", dict(detect_threshold_snr=100.0)),
    ("suggestion-was-used", dict(detect_threshold_snr=t.KNEE_SUGGESTION["threshold_snr"])),
    ("no-suggestion", dict(detect_suggestion=None, detect_threshold_snr=100.0)),
)

outdir = sys.argv[2]
os.makedirs(outdir, exist_ok=True)
for label, kwargs in CASES:
    result = t.zero_detection_result(summary=dict(SUMMARY), **kwargs)
    result.qc = qcmod.assess(result)
    mio.write_result(result, os.path.join(outdir, label + ".json"))

# A zero-detection result carrying no no_detections flag at all: an older
# document, or one whose QC never ran. The caveat must not send its reader to a
# flag that is not there.
result = t.zero_detection_result(summary=dict(SUMMARY), detect_threshold_snr=100.0)
result.qc = qcmod.assess(result)
result.flags[:] = [f for f in result.flags if f.code != "no_detections"]
result.qc["flags"] = [f for f in result.qc["flags"] if f["code"] != "no_detections"]
mio.write_result(result, os.path.join(outdir, "flag-absent.json"))

# Dynamics ran, but no carrier recorded which marker was imaged. Without a
# caveat of its own this falls through to the generic catastrophe advice —
# "quote it with the total growth time" — about a frequency that may not be
# observable at all.
import mtrack.dynamics as dyn

# One track only: make_points spaces tracks 1000 px apart on purpose, which is
# fine for QC arithmetic and outside any real image, so more than one would be
# rejected by the document validator before this fixture could be read.
points = t.make_points(1, 20, step_px=1.0)
segments = dyn.segment_tracks(points, t.CAL, comet_mode=True)
blind = t.make_result(
    points,
    segments=segments,
    summary=dyn.compute_summary(points, None, segments, t.CAL, n_frames=300),
)
blind.summary.update({
    "n_detections": int(len(blind.detections)),
    "n_tracks": int(points["track_id"].nunique()),
    "n_tracks_analysed": int(points["track_id"].nunique()),
    "min_track_length_frames": 5,
})
# Every carrier of the marker mode, removed.
blind.summary.pop("dynamics", None)
blind.params.pop("dynamics", None)
blind.segments.attrs.pop("mtrack_dynamics", None)
blind.qc = qcmod.assess(blind)
mio.write_result(blind, os.path.join(outdir, "marker-mode-unrecorded.json"))
`;

/**
 * The control the caveat must stay off. The connector's own tracked fixture
 * rather than another synthesised document: `test_qc`'s point fixtures scatter
 * tracks a thousand pixels apart on purpose, which is fine for QC arithmetic and
 * outside any real image, so the document validator rejects them.
 */
const trackedFixture = join(connectorRoot, 'fixtures', 'minimal-result.v1.json');

async function loadModules() {
  const outdir = join(scratch, 'modules');
  await build({
    entryPoints: {
      document: join(connectorRoot, 'src', 'document.ts'),
      limits: join(connectorRoot, 'src', 'limits.ts'),
      text: join(connectorRoot, 'src', 'text.ts'),
    },
    outdir,
    bundle: true,
    platform: 'node',
    format: 'esm',
    target: 'node22',
    logLevel: 'silent',
  });
  return {
    document: await import(pathToFileURL(join(outdir, 'document.js'))),
    limits: await import(pathToFileURL(join(outdir, 'limits.js'))),
    text: await import(pathToFileURL(join(outdir, 'text.js'))),
  };
}

function projected(documentModule, path, label) {
  return documentModule.projectDocument(
    documentModule.parseMtrackContent(readFileSync(path, 'utf8'), `${label}.json`),
  );
}

function zeroDetectionCaveat(caveats, label) {
  const line = caveats.find(caveat => caveat.startsWith('NOTHING WAS MEASURED'));
  assert(line, `${label}: no zero-detection caveat was emitted at all`);
  return line;
}

function fileFlagMessage(path) {
  const flag = JSON.parse(readFileSync(path, 'utf8')).qc.flags.find(entry => entry.code === 'no_detections');
  assert(flag, `${path}: the result file carries no no_detections flag`);
  return flag.message;
}

function noDetectionsFlag(document, label) {
  const flag = document.qc.flags.find(entry => entry.code === 'no_detections');
  assert(flag, `${label}: the projected document carries no no_detections flag`);
  return flag.message;
}

async function main() {
  const python = resolveInterpreter();
  const documents = join(scratch, 'documents');
  const written = spawnSync(python, ['-', repositoryRoot, documents], {
    input: WRITE_DOCUMENTS,
    encoding: 'utf8',
  });
  assert.equal(
    written.status,
    0,
    `writing the zero-detection documents failed:\n${written.stderr || written.stdout}`,
  );
  pass(`zero-detection documents written by ${python}`);

  const { document: documentModule, limits, text } = await loadModules();
  const { MTRACK_LIMITS } = limits;

  // What each branch's flag must still be telling the reader after the
  // connector has truncated it, and the advice the caveat must never contradict.
  const branches = [
    {
      label: 'suggestion-not-used',
      action: 'Re-run at measured threshold_snr=5',
      thresholdIsTheRemedy: true,
    },
    {
      label: 'suggestion-was-used',
      action: 'check the channel, z-plane and background',
      thresholdIsTheRemedy: false,
    },
    {
      label: 'no-suggestion',
      action: 'run `mtrack suggest`',
      thresholdIsTheRemedy: false,
    },
  ];

  // Wording that asserts a remedy the caveat cannot know is the right one. The
  // first is the sentence that shipped; the rest are the ways it could come back.
  const ASSERTED_REMEDIES = [
    /the detection threshold is what to change/iu,
    /lower(?:ing)? the (?:detection )?threshold/iu,
    /carries the value this movie/iu,
  ];

  for (const branch of branches) {
    const document = projected(
      documentModule,
      join(documents, `${branch.label}.json`),
      branch.label,
    );
    const flagMessage = noDetectionsFlag(document, branch.label);
    const caveat = zeroDetectionCaveat(text.caveatLines(document), branch.label);
    const fileMessage = fileFlagMessage(join(documents, `${branch.label}.json`));

    // 1. The flag's own advice survives. Without this the caveat's deferral
    //    points at a sentence that was cut before it said anything, which is
    //    how the auto-selected branch failed: the reader was left holding the
    //    noise-only floor and no instruction. no_detections withholds both
    //    rates, so the reply shows the flag's opening sentence (as the command
    //    line does) and says the full message is in the result file; the full
    //    advice must then be in that file, and the reply must say so.
    assert(
      fileMessage.includes(branch.action),
      `${branch.label}: the flag in the result file has lost its advice (${branch.action}):\n${fileMessage}`,
    );
    if (document.qc.flagsNote === undefined) {
      assert(
        flagMessage.includes(branch.action),
        `${branch.label}: the rendered flag has lost its advice (${branch.action}).\n`
        + `Rendered at ${flagMessage.length} chars, `
        + `limit ${MTRACK_LIMITS.maxFlagMessageChars}:\n${flagMessage}`,
      );
    } else {
      assert.equal(flagMessage, documentModule.flagOpening(fileMessage), `${branch.label}: not the opening sentence`);
      assert.match(document.qc.flagsNote, /^Full flag messages: qc\.flags in the result file\.$/u, branch.label);
    }

    // 2. The caveat asserts no remedy of its own.
    for (const pattern of ASSERTED_REMEDIES) {
      assert(
        !pattern.test(caveat),
        `${branch.label}: the caveat asserts a remedy (${pattern}) it cannot know is `
        + `right — the flag says: ${flagMessage}\ncaveat: ${caveat}`,
      );
    }

    // 3. It defers to the flag instead, which is the only thing that knows.
    assert(
      caveat.includes('Read the no_detections QC flag'),
      `${branch.label}: the caveat neither asserts nor defers: ${caveat}`,
    );

    // 4. The honesty clause is untouched. It is the hard-won half of this line
    //    and no rewording of the advice may cost it.
    assert(
      caveat.includes(
        'The nulls are missing data, not measurements that came out zero, and none of '
        + 'them may be quoted, compared or pooled.',
      ),
      `${branch.label}: the honesty clause was altered: ${caveat}`,
    );

    // 5. It fits the notes array it is placed into. A caveat over the bound
    //    throws after mt_track has already written its files.
    assert(
      caveat.length <= MTRACK_LIMITS.maxNoteChars,
      `${branch.label}: the caveat is ${caveat.length} chars, over the `
      + `${MTRACK_LIMITS.maxNoteChars} a note may carry`,
    );

    // 6. The specific contradiction, stated as such: in the branch where the
    //    threshold is not the remedy, nothing in the caveat may say it is.
    if (!branch.thresholdIsTheRemedy) {
      assert(
        !/threshold/iu.test(caveat.split('Read the no_detections QC flag')[0]),
        `${branch.label}: the caveat names the threshold before deferring: ${caveat}`,
      );
    }
    pass(`${branch.label}: flag keeps its advice, caveat defers rather than contradicting it`);
  }

  // The text block a model reads carries the flag *above* the caveat, so the
  // deferral resolves in the same message rather than pointing off it.
  const wasUsed = projected(
    documentModule,
    join(documents, 'suggestion-was-used.json'),
    'suggestion-was-used',
  );
  const block = text.summaryText(wasUsed, { includeCaveats: true });
  const wasUsedMessage = noDetectionsFlag(wasUsed, 'suggestion-was-used');
  const flagAt = block.indexOf(
    wasUsed.qc.flagsNote === undefined ? 'check the channel, the z-plane and the background' : wasUsedMessage,
  );
  const caveatAt = block.indexOf('Read the no_detections QC flag');
  if (wasUsed.qc.flagsNote !== undefined) {
    assert(block.includes('Full flag messages: qc.flags in'), `the summary text does not say where the full flag is:\n${block}`);
  }
  assert(flagAt >= 0, `the summary text lost the flag's advice:\n${block}`);
  assert(caveatAt >= 0, `the summary text lost the caveat's deferral:\n${block}`);
  assert(
    flagAt < caveatAt,
    `the caveat defers to a flag printed after it, at ${flagAt} vs ${caveatAt}:\n${block}`,
  );
  pass('summary text prints the flag above the caveat that defers to it');

  // A zero-detection result with no such flag must not send anyone to one.
  const flagAbsent = projected(documentModule, join(documents, 'flag-absent.json'), 'flag-absent');
  assert.equal(
    flagAbsent.qc.flags.some(entry => entry.code === 'no_detections'),
    false,
    'the flag-absent fixture still carries a no_detections flag',
  );
  const absentCaveat = zeroDetectionCaveat(text.caveatLines(flagAbsent), 'flag-absent');
  assert(
    absentCaveat.includes('carries no no_detections QC flag'),
    `flag-absent: the caveat does not say the flag is missing: ${absentCaveat}`,
  );
  assert(
    !absentCaveat.includes('Read the no_detections QC flag'),
    `flag-absent: the caveat points at a flag that is not there: ${absentCaveat}`,
  );
  for (const pattern of ASSERTED_REMEDIES) {
    assert(!pattern.test(absentCaveat), `flag-absent: the caveat asserts ${pattern}: ${absentCaveat}`);
  }
  assert(
    absentCaveat.length <= MTRACK_LIMITS.maxNoteChars,
    `flag-absent: the caveat is ${absentCaveat.length} chars, over ${MTRACK_LIMITS.maxNoteChars}`,
  );
  pass('a zero-detection result without the flag is told so, not sent to it');

  // An unrecorded marker mode must reach the caveat surface, not just the flag
  // list. `segments_from_comets` is absent both for a genuine labelled-tip run
  // and for one whose mode was lost, so without its own branch this result took
  // the generic catastrophe caveat and was told to quote a frequency that may
  // not be observable at all.
  const blind = projected(
    documentModule,
    join(documents, 'marker-mode-unrecorded.json'),
    'marker-mode-unrecorded',
  );
  const blindCodes = blind.qc.flags.map(entry => entry.code);
  assert(
    blindCodes.includes('marker_mode_unrecorded'),
    `marker-mode fixture did not raise the flag: ${blindCodes.join(', ')}`,
  );
  assert(
    !blindCodes.includes('segments_from_comets'),
    'the fixture still records a marker mode, so it cannot test the unknown path',
  );
  const blindCaveats = text.caveatLines(blind);
  const modality = blindCaveats.find(line => line.startsWith('MODALITY UNKNOWN'));
  assert(modality, `no modality-unknown caveat:\n${blindCaveats.join('\n')}`);
  assert(
    modality.includes('none of them may be quoted, compared or pooled'),
    `the caveat does not withhold the four quantities: ${modality}`,
  );
  assert(
    modality.length <= MTRACK_LIMITS.maxNoteChars,
    `modality caveat is ${modality.length} chars, over ${MTRACK_LIMITS.maxNoteChars}`,
  );
  // The advice it must NOT have fallen through to.
  for (const caveat of blindCaveats) {
    assert(
      !/catastrophe frequency with the total growth time/u.test(caveat),
      `an unknown marker mode was told to quote a catastrophe frequency: ${caveat}`,
    );
    assert(
      !/plus-end comets mark growth only/u.test(caveat),
      `an unknown marker mode was asserted to be comet data: ${caveat}`,
    );
  }
  pass('an unrecorded marker mode gets its own caveat, not the catastrophe advice');

  // The control. If this emitted the caveat too, every assertion above would be
  // satisfied by a renderer that emits it unconditionally.
  const tracked = projected(documentModule, trackedFixture, 'tracked');
  assert(
    tracked.counts.nDetections !== 0,
    `the control fixture detected nothing: ${JSON.stringify(tracked.counts)}`,
  );
  assert.equal(
    text.caveatLines(tracked).some(caveat => caveat.startsWith('NOTHING WAS MEASURED')),
    false,
    'the zero-detection caveat fired on a run that detected and tracked something',
  );
  pass('a run with detections gets no zero-detection caveat');

  process.stdout.write(`\n${passes} zero-detection caveat checks passed\n`);
}

try {
  await main();
} finally {
  rmSync(scratch, { recursive: true, force: true });
}
