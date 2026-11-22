#!/usr/bin/env node
// Check that `viewer/build.mjs --check` detects stale distribution files and stale Python
// assets without rewriting them.

import { spawnSync } from 'node:child_process';
import {
  appendFileSync,
  cpSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs';
import { dirname, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const temporaryRoot = mkdtempSync(resolve(tmpdir(), 'mtrack-viewer-build-check-'));
const temporaryViewer = resolve(temporaryRoot, 'viewer');
const temporaryBuild = resolve(temporaryViewer, 'build.mjs');
const temporaryDistJs = resolve(temporaryViewer, 'dist', 'mtrack-viewer.js');
const temporaryDistCss = resolve(temporaryViewer, 'dist', 'mtrack-viewer.css');
const temporaryPythonAsset = resolve(
  temporaryRoot,
  'python',
  'src',
  'mtrack',
  '_viewer_assets.py',
);
let assertions = 0;

function check(condition, message) {
  assertions++;
  if (!condition) throw new Error(message);
}

function runBuild(...args) {
  return spawnSync(process.execPath, [temporaryBuild, ...args], {
    cwd: temporaryRoot,
    encoding: 'utf8',
  });
}

function output(result) {
  return (result.stdout || '') + (result.stderr || '');
}

const HASH_LINE = /^\s*hash\s+([0-9a-f]{16})\s*$/mu;

try {
  mkdirSync(dirname(temporaryPythonAsset), { recursive: true });
  cpSync(resolve(HERE, 'src'), resolve(temporaryViewer, 'src'), { recursive: true });
  cpSync(resolve(HERE, 'build.mjs'), temporaryBuild);

  const built = runBuild();
  check(built.status === 0, 'initial build failed:\n' + output(built));

  const current = runBuild('--check');
  check(current.status === 0, 'current outputs failed the freshness check:\n' + output(current));
  check(
    current.stdout.includes('generated outputs are current'),
    'successful freshness check did not report that outputs are current',
  );
  const currentHash = HASH_LINE.exec(current.stdout);
  check(currentHash !== null, 'a passing freshness check printed no scrapable hash line');

  // 1. A stale bundle is caught, named by path, and not silently repaired.
  const marker = '\n// build-check stale marker\n';
  appendFileSync(temporaryDistJs, marker);
  const staleJs = runBuild('--check');
  check(staleJs.status !== 0, 'stale JavaScript passed the freshness check');
  check(
    output(staleJs).includes('stale viewer/dist/mtrack-viewer.js'),
    'stale JavaScript was not identified by path:\n' + output(staleJs),
  );
  check(
    readFileSync(temporaryDistJs, 'utf8').endsWith(marker),
    'the freshness check rewrote the stale JavaScript',
  );
  // The contract four callers depend on: a failing check still says what the
  // source builds to. Without this they cannot tell "stale" from "will not
  // build", and two of them would report the wrong one.
  check(
    HASH_LINE.test(staleJs.stdout),
    'a failing freshness check dropped the hash line its callers scrape:\n' + staleJs.stdout,
  );

  // 2. The same for the committed Python asset — the output that actually
  //    reaches a release, and the one `git diff --exit-code` guards today.
  let rebuilt = runBuild();
  check(rebuilt.status === 0, 'rebuild after the stale-bundle check failed:\n' + output(rebuilt));
  appendFileSync(temporaryPythonAsset, '\n# build-check stale marker\n');
  const stalePy = runBuild('--check');
  check(stalePy.status !== 0, 'a stale Python asset passed the freshness check');
  check(
    output(stalePy).includes('stale python/src/mtrack/_viewer_assets.py'),
    'stale Python asset was not identified by path:\n' + output(stalePy),
  );

  // 3. A missing *committed* output is a defect and must be named.
  rebuilt = runBuild();
  check(rebuilt.status === 0, 'rebuild after the stale-asset check failed:\n' + output(rebuilt));
  unlinkSync(temporaryPythonAsset);
  const missingPy = runBuild('--check');
  check(missingPy.status !== 0, 'a missing Python asset passed the freshness check');
  check(
    output(missingPy).includes('missing python/src/mtrack/_viewer_assets.py'),
    'missing Python asset was not identified by path:\n' + output(missingPy),
  );
  check(
    !existsSync(temporaryPythonAsset),
    'the freshness check recreated the missing Python asset',
  );

  // 4. A missing *gitignored* output is a fresh checkout, not a defect.
  //
  //    This is the one place this gate deliberately differs from its kymograph
  //    twin, and the difference is the whole reason `release-gates.yml` had to
  //    delete `node kymograph-viewer/build.mjs --check`: viewer/dist is
  //    gitignored, so on CI it does not exist, and a check that calls that
  //    `missing` can never pass on a clean checkout. It was green on developer
  //    machines only because dist was already there.
  rebuilt = runBuild();
  check(rebuilt.status === 0, 'rebuild before the clean-checkout case failed:\n' + output(rebuilt));
  rmSync(resolve(temporaryViewer, 'dist'), { recursive: true, force: true });
  const cleanCheckout = runBuild('--check');
  check(
    cleanCheckout.status === 0,
    'a clean checkout with no viewer/dist failed the freshness check — this is '
    + 'the exact failure that made the kymograph twin unusable on CI:\n'
    + output(cleanCheckout),
  );
  check(
    !existsSync(temporaryDistCss),
    'the freshness check wrote viewer/dist while only checking',
  );

  // 5. `--hash` answers one question and compares nothing, so that its exit
  //    code means only "the viewer source does not build" — which is what all
  //    four callers already assume it means.
  rebuilt = runBuild();
  check(rebuilt.status === 0, 'rebuild before the --hash cases failed:\n' + output(rebuilt));
  const hashFresh = runBuild('--hash');
  check(hashFresh.status === 0, '--hash failed on current outputs:\n' + output(hashFresh));
  const hashMatch = HASH_LINE.exec(hashFresh.stdout);
  check(hashMatch !== null, '--hash printed no scrapable hash line:\n' + hashFresh.stdout);
  check(
    hashMatch && currentHash && hashMatch[1] === currentHash[1],
    '--hash and --check disagree about what the source builds to',
  );

  //    The case the whole mode exists for: stale outputs must not make it fail.
  appendFileSync(temporaryDistJs, marker);
  const hashStale = runBuild('--hash');
  check(
    hashStale.status === 0,
    '--hash failed on stale outputs, so a caller cannot tell "stale" from '
    + '"does not build" — the exact confusion this mode removes:\n' + output(hashStale),
  );
  check(
    HASH_LINE.test(hashStale.stdout),
    '--hash dropped its hash line when outputs were stale:\n' + hashStale.stdout,
  );
  check(
    runBuild('--check').status !== 0,
    '--check stopped catching the staleness that --hash is allowed to ignore',
  );
  check(
    readFileSync(temporaryDistJs, 'utf8').endsWith(marker),
    '--hash wrote to viewer/dist',
  );

  //    And a genuinely broken source must still fail, or the exit code promises
  //    nothing at all.
  const entry = resolve(temporaryViewer, 'src', 'app.js');
  const goodEntry = readFileSync(entry, 'utf8');
  writeFileSync(entry, "import { nope } from './does-not-exist.js';\n" + goodEntry);
  const hashBroken = runBuild('--hash');
  check(hashBroken.status !== 0, 'a source that cannot build passed --hash');
  check(
    !HASH_LINE.test(hashBroken.stdout),
    'a source that cannot build still printed a hash, which a caller would scrape',
  );
  writeFileSync(entry, goodEntry);

  // 6. CSS is inlined in a raw-text <style> element. A closing tag inside a
  //    string terminates that element in the HTML parser just as surely as a
  //    script-closing tag terminates JavaScript.
  const cssSource = resolve(temporaryViewer, 'src', 'style.css');
  const goodCss = readFileSync(cssSource, 'utf8');
  writeFileSync(cssSource, goodCss + '\n.trap::after { content: "</StYlE>"; }\n');
  const cssBreakout = runBuild('--hash');
  check(cssBreakout.status !== 0, 'CSS containing </style> passed the inline-safety gate');
  check(
    /CSS.*<\/style>|<style> element/i.test(output(cssBreakout)),
    'the CSS breakout was refused without identifying the style boundary:\n' + output(cssBreakout),
  );
  writeFileSync(cssSource, goodCss);

  // 7. The two modes contradict each other about what a non-zero exit means,
  //    so asking for both must be refused rather than silently resolved.
  const bothModes = runBuild('--check', '--hash');
  check(bothModes.status !== 0, '--check --hash together were silently accepted');
  check(
    output(bothModes).includes('mutually exclusive'),
    'combining --check and --hash was refused without saying why:\n' + output(bothModes),
  );

  process.stdout.write('viewer build check: ' + assertions + ' assertions passed\n');
} finally {
  rmSync(temporaryRoot, { recursive: true, force: true });
}
