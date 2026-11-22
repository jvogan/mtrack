import assert from 'node:assert/strict';
import { chmodSync, copyFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const REPOSITORY = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
const FIXTURES = join(REPOSITORY, 'connector', 'fixtures');

/**
 * An answer as Python could word it: a flag inside an image name, an indented
 * line with "error: " in it and a pip command are all part of the text, so a
 * reply that reads, rewrites or adds to any of it differs from it. No line
 * inside an answer starts "error: ": that marks where it begins.
 */
const ANSWER = [
  'cell.czi holds 2 images. Choose one with series:',
  '  0  "name --series 7"',
  '  1  "Scene 1"',
  '  error: this line belongs to the answer',
  'To read it, pip install --upgrade "czifile>=2019.7.2"',
].join('\n');

/** What Python prints for an answer: a warning first, then the answer after "error: ". */
const ANSWERED = { code: 3, stderr: `warning: first\nerror: ${ANSWER}\n` };

/**
 * A Python stand-in. Each call is logged with its phase: `probe` (the import
 * check), `describe` (planes --describe) or `run` (anything else), and the
 * decode budget it was given. It replies as the configuration says for that
 * phase, after `delay` milliseconds.
 */
function pythonStub(directory) {
  const stub = join(directory, 'python');
  const config = join(directory, 'config.json');
  const log = join(directory, 'calls.jsonl');
  writeFileSync(stub, `#!${process.execPath}
const fs = require('node:fs');
const argv = process.argv.slice(2);
const phase = argv.some(arg => arg.includes('find_spec')) ? 'probe' : argv.includes('--describe') ? 'describe' : 'run';
fs.appendFileSync(${JSON.stringify(log)}, JSON.stringify({ phase, budget: process.env.MTRACK_MAX_DECODE_BYTES ?? null }) + '\\n');
const config = JSON.parse(fs.readFileSync(${JSON.stringify(config)}, 'utf8'));
if (config.delay) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, config.delay);
const record = config[phase] ?? { code: 0 };
if (record.stdout) fs.writeSync(1, record.stdout);
if (record.stderr) fs.writeSync(2, record.stderr);
process.exit(record.code);
`, { mode: 0o755 });
  return {
    stub,
    reply(phases) {
      writeFileSync(config, JSON.stringify(phases));
      writeFileSync(log, '');
    },
    calls() {
      return existsSync(log) ? readFileSync(log, 'utf8').trim().split('\n').filter(Boolean).map(line => JSON.parse(line)) : [];
    },
  };
}

const textOf = reply => reply.content.find(part => part.type === 'text')?.text;

/** Runs every case, then fails once with the list of cases that failed. */
async function cases(list) {
  const failed = [];
  for (const [name, run] of list) {
    try { await run(); } catch (error) { failed.push(`${name}: ${String(error?.message ?? error).split('\n').slice(0, 6).join(' | ')}`); }
  }
  assert.deepEqual(failed, [], `${failed.length} case(s) failed:\n${failed.join('\n')}`);
}

/**
 * On every tool route that starts Python, exit status 3 makes Python's answer
 * the whole reply: no phase runs after it, and no catch, rewording or
 * diagnostic changes it. Other exit statuses keep their own handling.
 */
export async function testEveryPythonRouteKeepsTheAnswer({ withClient, scratch, pass }) {
  const directory = join(scratch, 'answer-routes');
  const root = join(directory, 'root');
  mkdirSync(root, { recursive: true });
  const python = pythonStub(directory);
  const file = name => join(directory, name);
  const movie = file('cell.czi');
  writeFileSync(movie, Buffer.alloc(64, 1));
  const result = file('result.json');
  copyFileSync(join(FIXTURES, 'minimal-result.v1.json'), result);
  const curation = file('curation.json');
  writeFileSync(curation, JSON.stringify({ schema: 'mtrack.curation.v1', operations: [] }));
  const tracks = file('tracks.csv');
  writeFileSync(tracks, 'track_id,frame,y_px,x_px\n1,0,1,1\n1,1,2,2\n');
  const check = file('valid.check.json');
  writeFileSync(check, JSON.stringify({
    schema: 'mtrack.check.v1', runs: [],
    spread: { n_runs_with_rate: 0, median_low_um_min: null, median_high_um_min: null, percent_of_reference: null },
    conclusion: 'A stand-in check.',
  }));

  const environment = {
    MTRACK_PYTHON: python.stub,
    MTRACK_ROOT: root,
    MTRACK_PYTHONPATH: join(REPOSITORY, 'python', 'src'),
    MTRACK_APP_HTML: join(REPOSITORY, 'connector', 'dist', 'mtrack-mcp-app.html'),
    MTRACK_ARTIFACT_HTML: join(REPOSITORY, 'connector', 'dist', 'mtrack-viewer-artifact.html'),
  };
  await withClient(environment, async client => {
    const call = (name, args) => client.callTool({ name, arguments: args });
    /** The reply is the answer exactly, and Python ran only `phases`. */
    const answers = (name, args, phases, config = { run: ANSWERED, describe: ANSWERED }) => [name, async () => {
      python.reply(config);
      const reply = await call(name, args);
      assert.equal(textOf(reply), ANSWER);
      assert.deepEqual(python.calls().map(entry => entry.phase).sort(), [...phases].sort());
    }];
    const failing = { code: 1, stderr: 'Traceback (most recent call last):\nRuntimeError: a later phase ran\n' };

    await cases([
      answers('mt_track', { movie_path: movie, output_path: file('track.json') }, ['run']),
      // A library line that starts "error: " before the answer is not part of it.
      ['mt_track (library error line first)', answers('mt_track', { movie_path: movie, output_path: file('track.json') }, ['run'], {
        run: { code: 3, stderr: `error: something else, from a library\nwarning: first\nerror: ${ANSWER}\n` },
      })[1]],
      answers('mt_synth', { output_dir: file('synth'), track: false }, ['run']),
      answers('mt_kymograph', { movie_path: movie, mode: 'auto' }, ['run']),
      answers('mt_regions', { movie_path: movie, result_path: result }, ['run']),
      // The plane-count preflight answers: the survey does not start.
      answers('mt_track_planes', { movie_path: movie, planes: [0] }, ['probe', 'describe'], { run: failing, describe: ANSWERED }),
      ['mt_track_planes (survey)', answers('mt_track_planes', { movie_path: movie }, ['probe', 'run'])[1]],
      answers('mt_open_movie', { path: movie }, ['describe']),
      // mt_suggest starts the suggestion and the description together; an answer from either is the reply.
      answers('mt_suggest', { movie_path: movie }, ['run', 'describe']),
      ['mt_suggest (description answers)', answers('mt_suggest', { movie_path: movie }, ['run', 'describe'], { run: failing, describe: ANSWERED })[1]],
      answers('mt_check', { movie_path: movie }, ['run']),
      answers('mt_methods', { result_path: result }, ['run']),
      ['mt_methods (check file)', answers('mt_methods', { result_path: result, check_path: check }, ['run'])[1]],
      answers('mt_apply_curation', { result_path: result, curation_path: curation, output_path: file('applied.json') }, ['run']),
      answers('mt_export', { result_path: result, to: 'tracks-csv' }, ['run']),
      answers('mt_import_tracks', { movie_path: movie, tracks_path: tracks, tracker_name: 'Example' }, ['run']),
      answers('mt_review_gallery', { items: [{ movie }] }, ['run']),
      answers('mt_stats_table', { result_paths: [result], output_prefix: file('table') }, ['run']),
      answers('mt_compare', { result_a: result, result_b: result }, ['run']),
      answers('mt_curation_add_ops', {
        result_path: result, output_path: file('added.json'), author_name: 'Example', operations: [{ op: 'verify_track', track_id: 1 }],
      }, ['run']),
      answers('mt_curation_review', { result_path: result, curation_path: curation }, ['run']),
      answers('mt_curation_select', {
        result_path: result, curation_path: curation, criterion: 'n_points_below', parameters: { n_points: 3 },
      }, ['run']),

      // Exit 1 is not an answer: a description that exits 1 is not read, whatever it printed.
      ['mt_open_movie (exit 1)', async () => {
        python.reply({ describe: {
          code: 1, stderr: 'Traceback (most recent call last):\nRuntimeError: boom\n',
          stdout: `${JSON.stringify({ readable: true, n_z_planes: 3, lines: ['A LINE FROM A FAILED RUN'] })}\n`,
        } });
        const text = textOf(await call('mt_open_movie', { path: movie }));
        assert.doesNotMatch(text, /A LINE FROM A FAILED RUN/u);
        assert.match(text, /^This is a movie, not a tracking result: track it before it can open here\.\n/u);
      }],
      // Exit 2 keeps its reply: the file's refusal, as the description words it.
      ['mt_open_movie (exit 2)', async () => {
        python.reply({ describe: {
          code: 2,
          stdout: `${JSON.stringify({ readable: false, refusal: 'cell.czi: no image', lines: ['cell.czi: no image'] })}\n`,
        } });
        assert.equal(textOf(await call('mt_open_movie', { path: movie })).split('\n')[0], 'cell.czi: no image');
      }],
      // Exit 1 from compare is a fault, also when a line starts "error: ".
      ['mt_compare (exit 1)', async () => {
        python.reply({ run: { code: 1, stderr: 'Traceback (most recent call last):\nerror: internal, not a request\n' } });
        assert.match(textOf(await call('mt_compare', { result_a: result, result_b: result })), /^mtrack compare failed, which is a bug to report/u);
      }],
      ['mt_compare (exit 2)', async () => {
        python.reply({ run: { code: 2, stderr: 'error: These results come from different movies.\n' } });
        assert.equal(textOf(await call('mt_compare', { result_a: result, result_b: result })), 'These results come from different movies.');
      }],

      // Two runs at once: the second gets a share of the decode budget, and an
      // answer that mentions the budget still gains no explanation.
      ['decode budget (answer)', async () => {
        python.reply({ delay: 800, run: { code: 3, stderr: `warning: the decode budget is shared\nerror: ${ANSWER}\n` } });
        const replies = await Promise.all(['one', 'two'].map(name => call('mt_track', { movie_path: movie, output_path: file(`parallel-${name}.json`) })));
        assert.equal(python.calls().filter(entry => entry.budget !== null).length, 1, 'the two runs did not overlap');
        assert.deepEqual(replies.map(textOf), [ANSWER, ANSWER]);
      }],
      ['decode budget (refusal)', async () => {
        python.reply({ delay: 800, run: { code: 2, stderr: 'error: the decode budget is 10 bytes\n' } });
        const replies = await Promise.all(['three', 'four'].map(name => call('mt_track', { movie_path: movie, output_path: file(`parallel-${name}.json`) })));
        assert.equal(python.calls().filter(entry => entry.budget !== null).length, 1, 'the two runs did not overlap');
        assert.equal(replies.filter(reply => JSON.stringify(reply.structuredContent).includes('of the decode budget')).length, 1);
      }],
    ]);
  });
  pass('each tool route that starts Python returns its exit-3 answer alone, and exit 1 and 2 keep their handling');
}

/**
 * The results-folder notice a fallback queues goes with the next reply that is
 * not Python's answer: mt_synth and mt_open_movie answers stay as Python wrote
 * them. Each tool gets its own server, since the notice is given once.
 */
export async function testResultsNoticeWaitsAfterAnAnswer({ withProbedClient, scratch, pass }) {
  const base = join(scratch, 'answer-notice');
  mkdirSync(base);
  const probe = join(base, 'chmod-probe');
  mkdirSync(probe);
  chmodSync(probe, 0o500);
  let refuses = false;
  try { mkdirSync(join(probe, 'entry')); } catch { refuses = true; }
  chmodSync(probe, 0o700);
  if (!refuses) {
    process.stdout.write('- testResultsNoticeWaitsAfterAnAnswer did not run: chmod does not refuse writes here (root?)\n');
    return;
  }
  const python = pythonStub(base);
  const repository = join(base, 'repository');
  mkdirSync(join(repository, 'out'), { recursive: true });
  const standIns = [join(base, 'sandbox'), join(base, 'temporary')];
  for (const folder of standIns) mkdirSync(folder);
  const movie = join(base, 'cell.czi');
  writeFileSync(movie, Buffer.alloc(64, 1));
  const environment = {
    MTRACK_PYTHON: python.stub,
    MTRACK_PYTHONPATH: join(REPOSITORY, 'python', 'src'),
    MTRACK_ROOT: repository,
    MTRACK_APP_HTML: join(REPOSITORY, 'connector', 'dist', 'mtrack-mcp-app.html'),
    MTRACK_ARTIFACT_HTML: join(REPOSITORY, 'connector', 'dist', 'mtrack-viewer-artifact.html'),
  };
  const sessions = [
    ['mt_synth', { output_dir: join(base, 'synth'), track: false }],
    ['mt_open_movie', { path: movie }],
  ];
  chmodSync(join(repository, 'out'), 0o555);
  chmodSync(repository, 0o555);
  try {
    await cases(sessions.map(([name, args]) => [name, async () => {
      await withProbedClient(environment, standIns, async client => {
        python.reply({ run: ANSWERED, describe: ANSWERED });
        // A run without output_path falls back to the sandbox and queues the notice.
        assert.equal(textOf(await client.callTool({ name: 'mt_track', arguments: { movie_path: movie } })), ANSWER);
        assert.equal(textOf(await client.callTool({ name, arguments: args })), ANSWER);
        python.reply({ run: { code: 2, stderr: 'error: an ordinary refusal\n' } });
        const after = textOf(await client.callTool({ name: 'mt_track', arguments: { movie_path: movie } }));
        assert.match(after, /Results are in /u, 'the notice was not kept for the next reply');
      });
    }]));
  } finally {
    chmodSync(repository, 0o755);
    chmodSync(join(repository, 'out'), 0o755);
  }
  pass('a queued results-folder notice waits past mt_synth and mt_open_movie answers');
}
