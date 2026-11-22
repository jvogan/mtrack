#!/usr/bin/env node
/**
 * Check where the tools write and how they refuse unsafe destinations. A stand-in records
 * Python invocations, and writes stay inside the scratch folder.
 *
 *     node connector/scripts/boundary-regressions.mjs
 */
import assert from 'node:assert/strict';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { createRequire, registerHooks } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const connector = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const source = join(connector, 'src');
const ts = createRequire(join(source, 'server.ts'))('typescript');
const pythonModule = pathToFileURL(join(source, 'python.ts')).href;

registerHooks({
  resolve(specifier, context, next) {
    if (specifier.startsWith('.') && specifier.endsWith('.js') && context.parentURL?.startsWith(pathToFileURL(source).href)) {
      const candidate = new URL(`${specifier.slice(0, -3)}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(candidate))) return next(candidate.href, context);
    }
    return next(specifier, context);
  },
  load(url, context, next) {
    if (url === pythonModule) {
      const text = readFileSync(fileURLToPath(url), 'utf8');
      const names = [...text.matchAll(/^export (?:async )?(?:function|const|class) (\w+)/gmu)].map(match => match[1])
        .filter(name => !['resolveInterpreterForRequest', 'runPython'].includes(name));
      return { format: 'module', shortCircuit: true, source: `
        export { ${names.join(',')} } from ${JSON.stringify(`${url}?real`)};
        export const resolveInterpreterForRequest = async () => ({ path: '/stand-in/python' });
        export const runPython = (...args) => globalThis.standInPython(...args);` };
    }
    if (url.startsWith(pathToFileURL(source).href) && /\.ts(?:\?real)?$/u.test(url)) {
      return { format: 'module', shortCircuit: true, source: ts.transpileModule(readFileSync(fileURLToPath(url), 'utf8'), {
        compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
      }).outputText };
    }
    return next(url, context);
  },
});

const scratch = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), 'mtrack-boundary-'));
const allowed = join(scratch, 'allowed');
const outside = join(scratch, 'outside');
mkdirSync(allowed, { recursive: true });
mkdirSync(outside, { recursive: true });
process.env.MTRACK_OUTPUT_ROOTS = allowed;
process.env.MTRACK_DATA_HOME = join(allowed, 'data');
process.env.MTRACK_BATCH_WAIT_MS = '2000';

const result = join(allowed, 'run.mtrack.json');
copyFileSync(join(connector, 'fixtures', 'minimal-result.v1.json'), result);
const movie = join(allowed, 'movie.tif');
writeFileSync(movie, 'a movie stand-in: the checks under test run before Python reads it');

/** Each run the server asks for; `answer` decides what the stand-in returns. */
const runs = [];
let answer = async () => ({ exitCode: 2, signal: null, timedOut: false, stdout: '', stderr: 'error: stand-in refusal' });
globalThis.standInPython = async (_interpreter, argv, options) => {
  runs.push(argv);
  return answer(argv, options);
};

const { createMtrackServer } = await import(pathToFileURL(join(source, 'server.ts')).href);
const server = createMtrackServer({ root: resolve(connector, '..'), version: 'boundary', readViewerHtml: async () => '', readArtifactTemplate: async () => '' });
const extra = () => ({ signal: new AbortController().signal, requestId: 1, sendNotification: async () => {}, sendRequest: async () => {} });
async function call(name, args) {
  const tool = server._registeredTools[name];
  const reply = await tool.handler(tool.inputSchema.parse(args), extra());
  return { ...reply, text: reply.content?.find(part => part.type === 'text')?.text ?? '' };
}
/** A canary outside the allowed folder and a link to it at `leaf`. */
function linkOutside(leaf) {
  const target = join(outside, `${Date.now()}-${Math.random().toString(16).slice(2)}`);
  writeFileSync(target, 'CANARY');
  rmSync(leaf, { force: true });
  symlinkSync(target, leaf);
  return target;
}
const fresh = name => { const folder = join(allowed, name); mkdirSync(folder, { recursive: true }); return folder; };
let passed = 0;
async function check(name, run) {
  await run();
  passed += 1;
  process.stdout.write(`ok ${name}\n`);
}

try {
  await check('mt_compare refuses a link in place of one of its files', async () => {
    for (const leaf of ['compare.json', 'compare.png', 'compare_tracks.csv']) {
      const folder = fresh(`compare-link-${leaf}`);
      const target = linkOutside(join(folder, leaf));
      const before = runs.length;
      const reply = await call('mt_compare', { result_a: result, result_b: result, output_dir: folder });
      assert.equal(reply.isError, true, reply.text);
      assert.match(reply.text, /symbolic link/u);
      assert.equal(runs.length, before, `${leaf}: Python ran`);
      assert.equal(readFileSync(target, 'utf8'), 'CANARY');
    }
  });

  await check('mt_compare leaves an unrelated file alone', async () => {
    const folder = fresh('compare-unrelated');
    writeFileSync(join(folder, 'compare_tracks.csv'), 'LAB NOTE: keep\n');
    const before = runs.length;
    const reply = await call('mt_compare', { result_a: result, result_b: result, output_dir: folder });
    assert.equal(reply.isError, true, reply.text);
    assert.equal(runs.length, before);
    assert.equal(readFileSync(join(folder, 'compare_tracks.csv'), 'utf8'), 'LAB NOTE: keep\n');
  });

  await check('mt_regions refuses a link in place of its picture, table or label image', async () => {
    for (const leaf of ['regions-labels.tif', 'regions.png', 'regions-endings.csv']) {
      const folder = fresh(`regions-link-${leaf}`);
      const target = linkOutside(join(folder, leaf));
      const before = runs.length;
      const reply = await call('mt_regions', { result_path: result, output_path: join(folder, 'regions.json'), parts: ['left'], overwrite: true });
      assert.equal(reply.isError, true, reply.text);
      assert.match(reply.text, /symbolic link/u, `${leaf}: ${reply.text}`);
      assert.equal(runs.length, before, `${leaf}: Python ran`);
      assert.equal(readFileSync(target, 'utf8'), 'CANARY');
    }
  });

  await check('mt_kymograph refuses a link in place of either picture', async () => {
    for (const leaf of ['kymo.lines.png', 'kymo.png']) {
      const folder = fresh(`kymograph-link-${leaf}`);
      const target = linkOutside(join(folder, leaf));
      const before = runs.length;
      const reply = await call('mt_kymograph', { movie_path: movie, output_path: join(folder, 'kymo.json'), mode: 'line', lines_yx: [[[16, 10], [16, 40]]], overwrite: true });
      assert.equal(reply.isError, true, reply.text);
      assert.match(reply.text, /symbolic link/u, `${leaf}: ${reply.text}`);
      assert.equal(runs.length, before, `${leaf}: Python ran`);
      assert.equal(readFileSync(target, 'utf8'), 'CANARY');
    }
  });

  await check('mt_track_planes returns no file outside its own folder', async () => {
    const victim = join(outside, 'planes.csv');
    writeFileSync(victim, 'CANARY');
    answer = async argv => {
      const out = argv[argv.indexOf('--out') + 1];
      writeFileSync(join(out, 'planes.csv'), 'plane\n');
      return { exitCode: 0, signal: null, timedOut: false, stderr: '', stdout: JSON.stringify({
        schema: 'mtrack.planes.v1', file: 'stack.tif', movie, n_z_planes: 2, n_frames: 3, survey_frames: [0], ranked: [0, 1],
        best_plane: 0, best_sentence: 'Best: plane 0.', planes: [], table_csv: victim, gallery_html: null,
        seconds: { survey: 1, total: 1 }, reply: ['Best: plane 0.'],
      }) };
    };
    const reply = await call('mt_track_planes', { movie_path: movie, planes: 'best' });
    assert.equal(reply.isError, true, reply.text);
    assert.match(reply.text, /outside its own folder/u);
  });

  /** Two calls started together while the stand-in holds every run open. */
  async function together(name, first, second) {
    const release = [];
    answer = () => new Promise(done => release.push(() => done({ exitCode: 2, signal: null, timedOut: false, stdout: '', stderr: 'error: stand-in refusal' })));
    const before = runs.length;
    const replies = [call(name, first), call(name, second)];
    await new Promise(done => setTimeout(done, 100));
    const started = runs.length - before;
    release.splice(0).forEach(open => open());
    return { started, replies: await Promise.all(replies) };
  }

  await check('two comparisons into one folder: the second is refused in one sentence', async () => {
    const folder = fresh('compare-race');
    const { started, replies } = await together('mt_compare',
      { result_a: result, result_b: result, output_dir: folder, label_a: 'first' },
      { result_a: result, result_b: result, output_dir: folder, label_a: 'second' });
    assert.equal(started, 1);
    const busy = replies.find(reply => /is busy/u.test(reply.text));
    assert(busy, replies.map(reply => reply.text).join(' | '));
    assert.equal(busy.text.split(/(?<=[.;]) /u).filter(part => part.endsWith('.')).length, 1, busy.text);
  });

  for (const [name, args] of [
    ['mt_kymograph', { movie_path: movie, mode: 'line', lines_yx: [[[16, 10], [16, 40]]] }],
    ['mt_regions', { result_path: result, parts: ['left'] }],
  ]) {
    await check(`the same ${name} call twice is one job`, async () => {
      const { started } = await together(name, args, args);
      assert.equal(started, 1);
    });
  }

  await check('a Python refusal is the whole reply of mt_kymograph and mt_regions', async () => {
    answer = async () => ({ exitCode: 2, signal: null, timedOut: false, stdout: '', stderr: 'Traceback noise\nerror: No z plane 99: this file has 51.\n' });
    for (const [name, args] of [
      ['mt_kymograph', { movie_path: movie, mode: 'line', lines_yx: [[[16, 10], [16, 41]]] }],
      ['mt_regions', { result_path: result, parts: ['right'] }],
    ]) {
      const reply = await call(name, args);
      assert.equal(reply.text, 'No z plane 99: this file has 51.', `${name}: ${reply.text}`);
    }
  });

  await check('a missing file in a visible folder is one sentence', async () => {
    const reply = await call('mt_compare', { result_a: join(allowed, 'nope.json'), result_b: result });
    assert.equal(reply.text, `No file nope.json in ${allowed}.`);
  });

  await check('a plane out of range is refused before the survey', async () => {
    const before = runs.length;
    answer = async argv => (argv.includes('--describe')
      ? { exitCode: 0, signal: null, timedOut: false, stderr: '', stdout: JSON.stringify({ n_z_planes: 51 }) }
      : { exitCode: 2, signal: null, timedOut: false, stdout: '', stderr: 'error: surveyed every plane first' });
    const reply = await call('mt_track_planes', { movie_path: movie, planes: [3, 99] });
    assert.equal(reply.text, 'No plane 99: this stack has 51 planes, numbered 0 to 50.');
    // The short probe for where Python imports mtrack from (the kept-result
    // check) may run too; the survey must not.
    const ran = runs.slice(before).filter(argv => !argv.some(part => String(part).includes('find_spec("mtrack")')));
    assert.equal(ran.length, 1, 'more than the one-time-point read ran');
    assert(ran.every(argv => argv.includes('--describe')), 'the survey ran before the refusal');
  });

  await check('a bare csv_prefix name writes the tables beside the result', async () => {
    const folder = fresh('track-bare-prefix');
    answer = async () => ({ exitCode: 2, signal: null, timedOut: false, stdout: '', stderr: 'error: stand-in refusal' });
    const before = runs.length;
    await call('mt_track', { movie_path: movie, output_path: join(folder, 'cell1.json'), csv_prefix: 'cell1' });
    const argv = runs.slice(before).find(entry => entry.includes('--csv'));
    assert(argv, 'mt_track did not run with --csv');
    assert.equal(argv[argv.indexOf('--csv') + 1], join(realpathSync(folder), 'cell1'));
    const words = server._registeredTools.mt_track.inputSchema.shape.csv_prefix.description.split(/\s+/u).length;
    assert(words <= 25, `csv_prefix is ${words} words`);
  });

  await check('a csv_prefix outside the allowed folders is refused before the run', async () => {
    const before = runs.length;
    const reply = await call('mt_track', { movie_path: movie, output_path: join(fresh('track-outside-prefix'), 'r.json'), csv_prefix: join(outside, 'cell1') });
    assert.equal(reply.isError, true);
    assert.match(reply.text, /outside the folders/u);
    assert.equal(runs.length, before);
  });

  await check('the assay input is at most 25 words', async () => {
    const words = server._registeredTools.mt_track.inputSchema.shape.assay.description.split(/\s+/u).length;
    assert(words <= 25, `${words} words`);
  });
} finally {
  rmSync(scratch, { recursive: true, force: true });
}
process.stdout.write(`${passed} boundary checks passed\n`);
