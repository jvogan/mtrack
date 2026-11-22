import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, realpathSync, symlinkSync, unlinkSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const MICROSCOPE_SUFFIXES = ['.nd2', '.czi', '.lif', '.lsm', '.oib', '.oif'];
const ANSWER_EXIT_STATUS = 3;

/**
 * An answer as Python could word it. The connector must pass it on as it is:
 * an image name with a flag in it, a pip command with --upgrade and an indented
 * line with "error: " in it are all part of the text, and none of its words is
 * read. No line inside an answer starts "error: ": that marks where it begins.
 */
const ANSWER = [
  'cell.nd2 holds 3 images. Choose one with series:',
  '  0 (Fiji series 1)  "name --series 7"  axes TYX  shape 10 x 96 x 96',
  '  1 (Fiji series 2)  "cell --output 1"  axes TYX  shape 10 x 96 x 96',
  '  error: this line belongs to the answer',
  'To read it, pip install --upgrade "nd2>=0.12.0"',
].join('\n');

/** The wording an earlier Python gave a list, as a refusal (exit 2) that is not an answer. */
const OLD_LIST = [
  'cell.nd2 holds 3 images, and mtrack opens one at a time. Choose one with series, by index counted from 0 or by name (Python: series=0; command line: --series 0):',
  '  0  "Position 1"  axes TYX  shape 10 x 96 x 96',
  '  1  "Position 2"  axes TYX  shape 10 x 96 x 96',
];

const FIXTURES = join(dirname(fileURLToPath(import.meta.url)), '..', 'fixtures');

/**
 * Microscope files reach Python, `series` selects the same image on every route,
 * and an answer Python marks with its exit status is the reply as Python wrote
 * it, on each route a tool takes to Python. Text from any other failure keeps
 * the handling it had.
 */
export async function testMicroscopeFiles({ withClient, scratch, pass, batch }) {
  const directory = join(scratch, 'microscope-files');
  mkdirSync(directory, { recursive: true });
  const log = join(directory, 'calls.jsonl');
  const answerFile = join(directory, 'stderr.txt');
  const stdoutFile = join(directory, 'stdout.txt');
  const exitFile = join(directory, 'exit.txt');
  const stub = join(directory, 'python-stub');
  writeFileSync(stub, `#!${process.execPath}
const fs = require('node:fs');
const argv = process.argv.slice(2);
const at = argv.indexOf('--request');
const request = at < 0 ? null : JSON.parse(fs.readFileSync(argv[at + 1], 'utf8'));
const specAt = argv.indexOf('--spec');
const spec = specAt < 0 ? null : JSON.parse(fs.readFileSync(argv[specAt + 1], 'utf8'));
fs.appendFileSync(${JSON.stringify(log)}, JSON.stringify({ argv, request, spec }) + '\\n');
process.stderr.write(fs.readFileSync(${JSON.stringify(answerFile)}, 'utf8'));
if (fs.existsSync(${JSON.stringify(stdoutFile)})) process.stdout.write(fs.readFileSync(${JSON.stringify(stdoutFile)}, 'utf8'));
process.exit(Number(fs.readFileSync(${JSON.stringify(exitFile)}, 'utf8')));
`, { mode: 0o755 });
  const answer = (text, exitCode) => {
    writeFileSync(answerFile, text);
    writeFileSync(exitFile, String(exitCode));
    writeFileSync(log, '');
  };
  const calls = () => (existsSync(log) ? readFileSync(log, 'utf8').trim().split('\n').filter(Boolean).map(line => JSON.parse(line)) : []);
  const movie = suffix => {
    const path = join(directory, `cell${suffix}`);
    writeFileSync(path, Buffer.alloc(64, 1));
    return path;
  };
  const text = reply => reply.content.find(part => part.type === 'text').text;
  const nd2 = movie('.nd2');
  const tracks = join(directory, 'tracks.csv');
  writeFileSync(tracks, 'track_id,frame,y_px,x_px\n1,0,10,10\n1,1,11,11\n');
  const result = join(FIXTURES, 'minimal-result.v1.json');

  await withClient({ MTRACK_PYTHON: stub }, async client => {
    const { tools } = await client.listTools();
    const track = tools.find(tool => tool.name === 'mt_track');
    assert.doesNotMatch(track.inputSchema.properties.movie_path.description, /converted first/u, 'mt_track still says to convert a format');
    for (const name of ['mt_track', 'mt_kymograph', 'mt_suggest', 'mt_check', 'mt_track_many', 'mt_import_tracks', 'mt_track_planes']) {
      const tool = tools.find(entry => entry.name === name);
      assert(tool.inputSchema.properties.series !== undefined, `${name} takes no series`);
    }
    const gallery = tools.find(tool => tool.name === 'mt_review_gallery');
    assert(JSON.stringify(gallery.inputSchema.properties.items).includes('"series"'), 'mt_review_gallery items take no series');

    // Every microscope format goes to Python, and Python's answer is the reply, unchanged.
    for (const suffix of MICROSCOPE_SUFFIXES) {
      answer(`error: ${ANSWER}\n`, ANSWER_EXIT_STATUS);
      const reply = await client.callTool({ name: 'mt_track', arguments: { movie_path: movie(suffix), output_path: join(directory, `r${suffix}.json`) } });
      assert.equal(reply.isError, true);
      assert.equal(text(reply), ANSWER, suffix);
      assert.equal(calls().length, 1, `${suffix} did not reach Python`);
      assert(!calls()[0].argv.some(token => token.startsWith('--series')), 'series was sent although it was not given');
    }

    // series reaches each route as one selector: on the command line `index:N` for a
    // number, text that starts with index: or name: as given, and `name:TEXT` for
    // other text, digits included; in a request or a spec, the value as given, which
    // Python reads the same way. The log is cleared before each call, so each
    // assertion reads that call alone.
    const sent = async (name, args) => {
      answer('error: stop here\n', 2);
      await client.callTool({ name, arguments: args });
      return calls();
    };
    // The series tokens of each call whose arguments include `word`, one list per call.
    const tokens = (log, word) => log.filter(call => call.argv.includes(word))
      .map(call => call.argv.filter(token => token.startsWith('--series')));
    // The series of each request (or the first spec item), one per call that sent one.
    const requested = (log, key = 'request') => log.filter(call => call[key] !== null)
      .map(call => (key === 'spec' ? call.spec.items[0].series : call.request.series));
    for (const [series, flag] of [[2, '--series=index:2'], ['Position 3', '--series=name:Position 3'], ['-scan', '--series=name:-scan'], ['0', '--series=name:0'],
      ['name:0', '--series=name:0'], ['index:3', '--series=index:3'], ['name:index:3', '--series=name:index:3'],
      ['cell.czi #2', '--series=name:cell.czi #2'], ['cell.nd2 (series 2)', '--series=name:cell.nd2 (series 2)'],
      ['Series 2', '--series=name:Series 2']]) {
      const label = `${JSON.stringify(series)} was not sent as ${flag}`;
      const given = `${JSON.stringify(series)} was not sent as given`;
      assert.deepEqual(tokens(await sent('mt_track', { movie_path: nd2, series, output_path: join(directory, 'series.json'), overwrite: true }), 'track'), [[flag]], `mt_track: ${label}`);
      assert.deepEqual(tokens(await sent('mt_kymograph', { movie_path: nd2, series, mode: 'auto' }), 'kymograph'), [[flag]], `mt_kymograph: ${label}`);
      // A list of planes is checked against the stack's plane count first: one description, then one survey.
      const planes = await sent('mt_track_planes', { movie_path: nd2, series, planes: [0] });
      assert.deepEqual(tokens(planes, '--describe'), [[flag]], `mt_track_planes' plane count: ${label}`);
      assert.deepEqual(tokens(planes, '--out'), [[flag]], `mt_track_planes' survey: ${label}`);
      const suggested = await sent('mt_suggest', { movie_path: nd2, series });
      assert.deepEqual(requested(suggested), [series], `mt_suggest: ${given}`);
      assert.deepEqual(tokens(suggested, '--describe'), [[flag]], `mt_suggest's plane description: ${label}`);
      assert.deepEqual(requested(await sent('mt_check', { movie_path: nd2, series })), [series], `mt_check: ${given}`);
      assert.deepEqual(requested(await sent('mt_import_tracks', { tracks_path: tracks, tracker_name: 'TrackMate', movie_path: nd2, series })), [series], `mt_import_tracks: ${given}`);
      assert.deepEqual(requested(await sent('mt_review_gallery', { items: [{ movie: nd2, series }] }), 'spec'), [series], `mt_review_gallery: ${given}`);
      assert.deepEqual(tokens(await sent('mt_open_movie', { path: nd2, series }), '--describe'), [[flag]], `mt_open_movie: ${label}`);
    }
    assert((await sent('mt_open_movie', { path: nd2 })).every(call => !call.argv.some(token => token.startsWith('--series'))), 'mt_open_movie sent a series');
    // One number selects one image on every route: the index form on the command line, the number in a request.
    const suggestedZero = await sent('mt_suggest', { movie_path: nd2, series: 0 });
    assert.deepEqual(requested(suggestedZero), [0], 'mt_suggest: image 0 was not requested');
    assert.deepEqual(tokens(suggestedZero, '--describe'), [['--series=index:0']], 'mt_suggest: image 0 was not described');
    assert.deepEqual(tokens(await sent('mt_track', { movie_path: nd2, series: 0, output_path: join(directory, 'zero.json'), overwrite: true }), 'track'), [['--series=index:0']], 'mt_track: image 0 was not selected');
    const second = join(directory, 'second.czi');
    writeFileSync(second, Buffer.alloc(64, 1));
    const batched = await sent('mt_track_many', { movies: [nd2, second], series: 0 });
    assert.deepEqual(requested(batched), [0, 0], 'mt_track_many: image 0 was not requested');
    assert.deepEqual(tokens(batched, '--describe'), [['--series=index:0'], ['--series=index:0']], 'mt_track_many: image 0 was not described');
    // A malformed selector is refused before Python starts, in the same words on every route.
    for (const [series, problem] of [
      ['index:-1', 'series index: takes an index counted from 0, as in index:0'],
      ['index:', 'series index: takes an index counted from 0, as in index:0'],
      ['index:1.5', 'series index: takes an index counted from 0, as in index:0'],
      ['name:', "series name: takes the image's name, as in name:1"],
      ['name:  ', "series name: takes the image's name, as in name:1"],
      ['   ', 'series needs an image index counted from 0 or an image name'],
    ]) {
      for (const [name, args] of [
        ['mt_track', { movie_path: nd2, series, output_path: join(directory, 'malformed.json'), overwrite: true }],
        ['mt_suggest', { movie_path: nd2, series }],
        ['mt_check', { movie_path: nd2, series }],
        ['mt_kymograph', { movie_path: nd2, series, mode: 'auto' }],
        ['mt_track_planes', { movie_path: nd2, series }],
        ['mt_track_many', { movies: [nd2, second], series }],
        ['mt_import_tracks', { tracks_path: tracks, tracker_name: 'TrackMate', movie_path: nd2, series }],
        ['mt_review_gallery', { items: [{ movie: nd2, series }] }],
        ['mt_open_movie', { path: nd2, series }],
      ]) {
        answer('error: stop here\n', 2);
        const reply = await client.callTool({ name, arguments: args });
        assert.equal(reply.isError, true, `${name} accepted series ${JSON.stringify(series)}`);
        assert(text(reply).includes(problem), `${name}, series ${JSON.stringify(series)}: ${text(reply).slice(0, 300)}`);
        assert.deepEqual(calls(), [], `${name} started Python for series ${JSON.stringify(series)}`);
      }
    }
    // mt_check with a result sends Python the result's path, so the sweep runs on the image the result
    // measured; without it, a check of another image could be saved beside the result.
    const checkResult = join(directory, 'image-3.result.json');
    copyFileSync(result, checkResult);
    const checkedResults = log => log.filter(call => call.request !== null).map(call => [call.request.result_path, call.request.series]);
    assert.deepEqual(checkedResults(await sent('mt_check', { movie_path: nd2, result_path: checkResult })), [[realpathSync(checkResult), undefined]],
      'mt_check did not send the result path');
    assert.deepEqual(checkedResults(await sent('mt_check', { movie_path: nd2, result_path: checkResult, series: 0 })), [[realpathSync(checkResult), 0]],
      'mt_check did not send the result path with the series');
    assert.deepEqual(checkedResults(await sent('mt_check', { movie_path: nd2, series: 0 })), [[undefined, 0]]);
    // Python's refusal of another image is the reply, and no check is saved beside the result.
    const beforeRefusal = readdirSync(directory).sort();
    answer(`error: ${ANSWER}\n`, ANSWER_EXIT_STATUS);
    const otherImage = await client.callTool({ name: 'mt_check', arguments: { movie_path: nd2, result_path: checkResult, series: 0 } });
    assert.equal(otherImage.isError, true);
    assert.equal(text(otherImage), ANSWER);
    assert.deepEqual(readdirSync(directory).sort(), beforeRefusal, 'a refused check left a file');
    // series selects an image of a movie; a result opened with one is refused before Python.
    answer('', 0);
    const misplaced = await client.callTool({ name: 'mt_open_movie', arguments: { path: result, series: 1 } });
    assert.equal(misplaced.isError, true, text(misplaced));
    assert.match(text(misplaced), /^series selects an image of a movie file/u);
    assert.deepEqual(calls(), []);

    // mtrack prints the answer last on stderr after "error: "; a warning before it is not part of it.
    const WARNING = '/x/mtrack/io.py:120: UserWarning: the frame times are irregular\n  warnings.warn(message)\n';
    answer(`${WARNING}error: ${ANSWER}\n`, ANSWER_EXIT_STATUS);
    const warned = await client.callTool({ name: 'mt_track', arguments: { movie_path: nd2, output_path: join(directory, 'warned.json'), overwrite: true } });
    assert.equal(text(warned), ANSWER);
    // The status with no answer text still gives a sentence, never an empty reply.
    for (const silence of ['', 'error: \n', '\n']) {
      answer(silence, ANSWER_EXIT_STATUS);
      const silent = await client.callTool({ name: 'mt_track', arguments: { movie_path: nd2, output_path: join(directory, 'silent.json'), overwrite: true } });
      assert.equal(silent.isError, true);
      assert.equal(text(silent), 'mtrack stopped with exit status 3, which marks an answer, but printed no answer text.', JSON.stringify(silence));
    }

    // Each route that starts Python passes the answer on as Python wrote it.
    const routes = [
      ['mt_track', { movie_path: nd2, series: 'name --series 7', output_path: join(directory, 'answer.json'), overwrite: true }],
      ['mt_kymograph', { movie_path: nd2, series: 1, mode: 'auto' }],
      ['mt_track_planes', { movie_path: nd2, series: 1 }],
      ['mt_suggest', { movie_path: nd2 }],
      ['mt_check', { movie_path: nd2, series: 1 }],
      ['mt_import_tracks', { tracks_path: tracks, tracker_name: 'TrackMate', movie_path: nd2 }],
      ['mt_review_gallery', { items: [{ movie: nd2 }] }],
      ['mt_export', { result_path: result, to: 'tracks-csv' }],
      ['mt_regions', { result_path: result, movie_path: nd2 }],
    ];
    for (const [name, args] of routes) {
      answer(`error: ${ANSWER}\n`, ANSWER_EXIT_STATUS);
      const reply = await client.callTool({ name, arguments: args });
      assert(calls().length > 0, `${name} did not reach Python: ${text(reply).slice(0, 300)}`);
      assert.equal(reply.isError, true, name);
      assert.equal(text(reply), ANSWER, name);
    }
    // mt_open_movie reads one time point; the answer is its reply, which is not an error.
    answer(`error: ${ANSWER}\n`, ANSWER_EXIT_STATUS);
    const opened = await client.callTool({ name: 'mt_open_movie', arguments: { path: nd2 } });
    assert.notEqual(opened.isError, true, text(opened));
    assert.equal(text(opened), ANSWER);
    assert.equal(opened.structuredContent.kind, 'movie');
    // The answer stands alone: no viewer link, and no tracking step for the app to show.
    assert.deepEqual(opened.content.map(part => part.type), ['text'], 'an answer from mt_open_movie carries a viewer link');
    assert.equal(opened.structuredContent.nextStep, ANSWER, 'an answer from mt_open_movie gives the app a tracking step');
    assert.deepEqual(opened.structuredContent.notes, []);

    // Text from any other failure keeps its handling: a refusal (exit 2) is its last
    // "error: " sentence, with flags said as argument names, however it is worded.
    answer(`usage: mtrack track MOVIE\nerror: ${OLD_LIST.join('\n')}\n`, 2);
    const refused = await client.callTool({ name: 'mt_track', arguments: { movie_path: nd2, output_path: join(directory, 'refusal.json'), overwrite: true } });
    assert.equal(text(refused), OLD_LIST[0].replace('--series 0', 'series=0'));
    answer(['Traceback (most recent call last):', '  File "app_tools.py", line 30, in suggest', `ValueError: ${OLD_LIST.join('\n')}`, ''].join('\n'), 1);
    const crashed = await client.callTool({ name: 'mt_suggest', arguments: { movie_path: nd2 } });
    assert.match(text(crashed), /^mtrack suggest failed: /u);
    // The plane description's own refusal (exit 2, the reason inside its JSON) is shown as its lines.
    answer('', 2);
    writeFileSync(stdoutFile, `${JSON.stringify({
      schema: 'mtrack.planes.v1.describe', file: 'cell.nd2', readable: false,
      refusal: OLD_LIST.join('\n'), lines: [OLD_LIST.join('\n')],
    })}\n`);
    const described = await client.callTool({ name: 'mt_open_movie', arguments: { path: nd2 } });
    unlinkSync(stdoutFile);
    assert.notEqual(described.isError, true, text(described));
    assert(text(described).startsWith(`${OLD_LIST.join('\n')}\nNext: call mt_track on this movie_path`), text(described));
    // mt_open_movie with series describes that image, and its next step names it.
    answer('', 0);
    writeFileSync(stdoutFile, `${JSON.stringify({ schema: 'mtrack.planes.v1.describe', file: 'cell.nd2', readable: true, lines: ['cell.nd2: 10 frames'] })}\n`);
    const chosen = await client.callTool({ name: 'mt_open_movie', arguments: { path: nd2, series: 'Position 3' } });
    unlinkSync(stdoutFile);
    assert.equal(text(chosen), 'cell.nd2: 10 frames\nNext: call mt_track on this movie_path with series "Position 3".');
    // The app's next step names the image in the call and in the Python cell, so following either opens it.
    assert(chosen.structuredContent.nextStep.includes(`mt_track with movie_path ${nd2}, series "Position 3", output_path `), chosen.structuredContent.nextStep);
    assert(chosen.structuredContent.nextStep.includes(`res = mtrack.track(${JSON.stringify(nd2)},\n                   series="Position 3",\n`), chosen.structuredContent.nextStep);
    assert.equal(described.structuredContent.nextStep.includes('series'), false, 'a next step without a chosen image names one');
    // A long path and a long image name: the Python cell arrives whole, so it runs, and the call stays in.
    const longPath = join(directory, `${'p'.repeat(123 - directory.length - 5)}.nd2`);
    assert.equal(longPath.length, 123, longPath);
    writeFileSync(longPath, Buffer.alloc(64, 1));
    answer('', 0);
    writeFileSync(stdoutFile, `${JSON.stringify({ schema: 'mtrack.planes.v1.describe', file: 'long.nd2', readable: true, lines: ['long.nd2: 10 frames'] })}\n`);
    const spaced = await client.callTool({ name: 'mt_open_movie', arguments: { path: longPath, series: 'Position with spaces' } });
    unlinkSync(stdoutFile);
    const spacedStep = spaced.structuredContent.nextStep;
    assert(spacedStep.length <= 2000 && !spacedStep.includes('[cut at 2,000 characters]'), spacedStep);
    assert(spacedStep.includes(`mt_track with movie_path ${longPath}, series "Position with spaces", output_path `), spacedStep);
    const spacedCell = spacedStep.match(/environment:\n\n([\s\S]*)\n\nthen call mt_view on the bundle\.$/u)?.[1];
    assert(spacedCell?.includes('series="Position with spaces"'), spacedStep);
    const compiled = spawnSync(process.env.MTRACK_PYTHON || 'python3', ['-c', 'import sys; compile(sys.stdin.read(), "cell", "exec")'],
      { input: spacedCell, encoding: 'utf8' });
    assert.equal(compiled.status, 0, `${compiled.stderr}\n${spacedCell}`);
    answer('error: stop here\n', 2);
    const unread = await client.callTool({ name: 'mt_open_movie', arguments: { path: nd2, series: 1 } });
    assert.match(text(unread), new RegExp(`\\nNext: call mt_track with movie_path ${nd2.replace(/[.*+?^${}()|[\]\\]/gu, '\\$&')} and series 1, then `, 'u'), text(unread));
    assert(unread.structuredContent.nextStep.includes(`mt_track with movie_path ${nd2}, series 1, output_path `), unread.structuredContent.nextStep);
    assert(unread.structuredContent.nextStep.includes('\n                   series=1,\n'), unread.structuredContent.nextStep);

    // In a batch, a movie Python answered for says where to find the answer.
    answer(`error: ${ANSWER}\n`, ANSWER_EXIT_STATUS);
    const other = join(directory, 'other.czi');
    writeFileSync(other, Buffer.alloc(64, 1));
    const many = await client.callTool({ name: 'mt_track_many', arguments: { movies: [nd2, other] } });
    assert.match(text(many), /cell: failed \(mt_track on this movie alone says what it needs\)\./u, text(many));
    assert.doesNotMatch(text(many), /name --series 7/u);
  });

  // An .oif keeps its pixels in its companion folder. A plane file changed there, with the .oif
  // itself untouched, gives mt_track_many another managed folder and makes a stored batch stale.
  const oif = join(directory, 'stage.oif');
  writeFileSync(oif, Buffer.alloc(64, 2));
  mkdirSync(`${oif}.files`);
  const plane = join(`${oif}.files`, 's_C001T001.tif');
  writeFileSync(plane, Buffer.alloc(32, 1));
  const partner = join(directory, 'partner.czi');
  writeFileSync(partner, Buffer.alloc(64, 3));
  const batchDirectory = join(directory, 'oif-batch');
  const batchCall = (client, args) => client.callTool({ name: 'mt_track_many', arguments: { movies: [oif, partner], ...args } });
  const changePlane = fill => writeFileSync(plane, Buffer.alloc(32, fill));
  let managedFirst;
  await withClient({ MTRACK_PYTHON: stub }, async client => {
    answer('error: stop here\n', 2);
    const first = await batchCall(client, {});
    managedFirst = first.structuredContent?.outputDir;
    assert(typeof managedFirst === 'string', text(first).slice(0, 600));
    answer('error: stop here\n', 2);
    await batchCall(client, { output_dir: batchDirectory });
    assert(JSON.parse(readFileSync(join(batchDirectory, 'batch.json'), 'utf8')).movies[0].companions, 'the batch did not record the .oif plane files');
    changePlane(5);
    answer('error: stop here\n', 2);
    const stale = await batchCall(client, { output_dir: batchDirectory });
    assert.equal(stale.isError, true, text(stale).slice(0, 600));
    assert.match(text(stale), /stage\.oif changed after this batch started/u);
    answer('error: stop here\n', 2);
    const moved = await batchCall(client, {});
    assert.notEqual(moved.structuredContent?.outputDir, managedFirst, 'a changed .oif plane file reused the managed batch folder');
  });
  // A new session reads the stored batch from disk and refuses it in the same way.
  await withClient({ MTRACK_PYTHON: stub }, async client => {
    changePlane(7);
    answer('error: stop here\n', 2);
    const stale = await batchCall(client, { output_dir: batchDirectory });
    assert.equal(stale.isError, true, text(stale).slice(0, 600));
    assert.match(text(stale), /stage\.oif changed after this batch started/u);
  });
  assert.deepEqual(batch.noRateLines([
    { name: 'cell', path: '/x/cell.nd2', group: 'a', state: 'failed', reason: batch.ANSWER_REASON },
    { name: 'other', path: '/x/other.nd2', group: 'a', state: 'failed', reason: OLD_LIST[0] },
  ]), ['cell: failed (mt_track on this movie alone says what it needs).', 'other: failed (cell.nd2 holds 3 images, and mtrack).']);
  pass('microscope files reach Python and series selects the same image on every route; an answer marked by its exit status is the whole reply as Python wrote it, and other failures keep their handling');
}

/**
 * mt_kymograph on a stack whose z planes were merged: Python flags the record
 * planes_merged, and the connector accepts the flag where the record allows
 * it (a Z axis reduced by max or mean) and refuses it anywhere else. A stack
 * of one plane gives no flag and is accepted too.
 */
export async function testKymographOfMergedPlanes({ withClient, scratch, pass, kymographDocument, realPython }) {
  const { spawnSync } = await import('node:child_process');
  const directory = join(scratch, 'kymograph-merged-planes');
  mkdirSync(directory, { recursive: true });
  const made = spawnSync(realPython, ['-I', '-c', [
    'import sys, numpy as np, tifffile',
    'rng = np.random.default_rng(3)',
    'for name, planes in (("three", 3), ("one", 1)):',
    '    stack = rng.integers(0, 200, size=(6, planes, 32, 32)).astype(np.uint16)',
    '    for t in range(6):',
    '        stack[t, 0, 8 + t, 4:28] = 4000',
    '    tifffile.imwrite(f"{sys.argv[1]}/{name}.ome.tif", stack, metadata={"axes": "TZYX"})',
    'frame = rng.integers(0, 200, size=(32, 32)).astype(np.uint16)',
    'frame[8, 4:28] = 4000',
    'tifffile.imwrite(f"{sys.argv[1]}/frame.ome.tif", frame, metadata={"axes": "YX"})',
  ].join('\n'), directory], { encoding: 'utf8' });
  assert.equal(made.status, 0, made.stderr);
  const record = async (client, name) => {
    const reply = await client.callTool({ name: 'mt_kymograph', arguments: {
      movie_path: join(directory, `${name}.ome.tif`), mode: 'line', lines_yx: [[[4, 16], [28, 16]]],
      output_path: join(directory, `${name}.kymograph.json`), overwrite: true,
    } }, undefined, { timeout: 300_000 });
    assert.notEqual(reply.isError, true, `${name}: ${reply.content?.[0]?.text?.slice(0, 600)}`);
    return JSON.parse(readFileSync(join(directory, `${name}.kymograph.json`), 'utf8'));
  };
  // The server runs the interpreter the suite was given, not one it discovers.
  await withClient({ MTRACK_PYTHON: realPython }, async client => {
    const merged = await record(client, 'three');
    assert.equal(merged.qc.flags[0]?.code, 'planes_merged', JSON.stringify(merged.qc.flags.map(flag => flag.code)));
    const single = await record(client, 'one');
    assert(!single.qc.flags.some(flag => flag.code === 'planes_merged'), 'one plane was flagged as merged');

    // The flag where no planes can have been merged is refused.
    const check = (mutate, label) => {
      const copy = structuredClone(merged);
      mutate(copy);
      copy.kymograph_id = kymographDocument.computeKymographId(copy);
      const path = join(directory, `${label}.kymograph.json`);
      writeFileSync(path, JSON.stringify(copy));
      return () => kymographDocument.readKymographRecord(path);
    };
    assert.throws(check(copy => { copy.source.raw_axes = 'TYX'; copy.source.effective_axes = 'TYX'; }, 'no-z-axis'), /qc\.flags must exactly match/u);
    assert.throws(check(copy => { copy.source.z_reduction = 0; }, 'one-plane-chosen'), /qc\.flags must exactly match/u);
    check(() => {}, 'unchanged')();
    // A merged Z axis without the flag is a stack of one plane, which Python does not flag.
    check(copy => { copy.qc.flags.shift(); }, 'z-axis-without-flag')();
    // One sampled frame: Python flags the record as having no time axis, and the connector accepts it.
    const oneFrame = await record(client, 'frame');
    assert(oneFrame.qc.flags.some(flag => flag.code === 'single_frame_no_time_axis'), JSON.stringify(oneFrame.qc.flags.map(flag => flag.code)));
  });
  pass('mt_kymograph accepts a stack of merged z planes and its planes_merged flag, a one-plane stack without it, a one-frame record and its flag, and refuses planes_merged where no planes were merged');
}

/**
 * mt_export's napari line opens the image mtrack tracked: for a result that
 * records the image of a file that holds several, it reads the movie with
 * mtrack.io.load_movie and that image (index 0 too), and says which image; a
 * result that records none keeps its line.
 */
export async function testNapariOpensTheTrackedImage({ withClient, scratch, pass }) {
  const directory = join(scratch, 'napari-image');
  mkdirSync(directory, { recursive: true });
  const movie = join(directory, 'two.ome.tif');
  writeFileSync(movie, Buffer.alloc(64, 1));
  const tracks = join(directory, 'tracks-napari.csv');
  writeFileSync(tracks, 'track_id,t,y,x\n1,0,1,1\n');
  const stub = join(directory, 'python-stub');
  writeFileSync(stub, `#!${process.execPath}
process.stdout.write(JSON.stringify({ schema: 'mtrack.mcp.export.v1', to: 'napari', path: ${JSON.stringify(tracks)},
  files: [${JSON.stringify(tracks)}], n_files: 1, n_tracks: 1, n_points: 1, selection: {}, movie_path: ${JSON.stringify(movie)}, movie_missing: null }) + '\\n');
`, { mode: 0o755 });
  const base = JSON.parse(readFileSync(join(FIXTURES, 'minimal-result.v1.json'), 'utf8'));
  const resultWith = (load, name) => {
    const document = structuredClone(base);
    document.source.filename = 'two.ome.tif';
    document.source.effective_axes = 'TYX';
    if (load !== undefined) document.params.load = load;
    const path = join(directory, `${name}.json`);
    writeFileSync(path, JSON.stringify(document));
    return path;
  };
  const napari = text => text.split('\n')[1];
  await withClient({ MTRACK_PYTHON: stub }, async client => {
    const exported = async path => {
      const reply = await client.callTool({ name: 'mt_export', arguments: { result_path: path, to: 'napari' } });
      assert.notEqual(reply.isError, true, reply.content?.[0]?.text);
      return napari(reply.content[0].text);
    };
    const quoted = JSON.stringify(movie);
    for (const index of [1, 0]) {
      const line = await exported(resultWith({ channel: 0, z_reduction: 'max', axes_override: null, series: { index, name: 'second', count: 2 } }, `series-${index}`));
      assert(line.startsWith(`In Python with napari and mtrack installed, paste this; it opens image ${index} of two.ome.tif, the image mtrack tracked: `), line);
      assert(line.includes(`viewer.add_image(mtrack.io.load_movie(${quoted}, series=${index}, channel=0, z="max").frames, name="movie")`), line);
      assert(!line.includes('tifffile'), line);
    }
    // A z plane and an axis order mtrack was told are passed on as well.
    const chosen = await exported(resultWith({ channel: 1, z_reduction: 2, axes_override: 'TZCYX', series: { index: 3, name: null, count: 4 } }, 'chosen'));
    assert(chosen.includes(`mtrack.io.load_movie(${quoted}, series=3, channel=1, z=2, axes="TZCYX").frames`), chosen);
    // A result of a file of one image keeps the line it had.
    const plain = await exported(resultWith({ channel: 0, z_reduction: 'max', axes_override: null }, 'plain'));
    assert.equal(plain, `In Python with napari installed, paste: import napari, numpy, tifffile; viewer = napari.Viewer(); viewer.add_image(tifffile.imread(${quoted}), name="movie"); viewer.add_tracks(numpy.loadtxt(${JSON.stringify(tracks)}, delimiter=",", skiprows=1), name="tracks"); napari.run()`);
  });

  // A result saved in another folder than its movie: the line opens the movie this session
  // tracked, or a movie_path with the result's checksum, and never a path whose checksum differs.
  const tracked = join(directory, 'tracked');
  const elsewhere = join(directory, 'elsewhere');
  mkdirSync(tracked, { recursive: true });
  mkdirSync(elsewhere, { recursive: true });
  const three = join(tracked, 'three.ome.tif');
  writeFileSync(three, 'the tracked movie');
  const other = join(tracked, 'other.ome.tif');
  writeFileSync(other, 'another movie');
  const saved = structuredClone(base);
  saved.source = { ...base.source, filename: 'three.ome.tif', path: null, effective_axes: 'TYX',
    sha256: createHash('sha256').update('the tracked movie').digest('hex') };
  saved.params.load = { channel: 0, z_reduction: 'max', axes_override: null, series: { index: 1, name: 'second', count: 3 } };
  const savedPath = join(elsewhere, 'three.json');
  writeFileSync(savedPath, JSON.stringify(saved));
  // mtrack track writes the result; the export finds no movie beside it.
  const sessionStub = join(directory, 'python-session-stub');
  writeFileSync(sessionStub, `#!${process.execPath}
const fs = require('node:fs');
const argv = process.argv.slice(2);
if (argv.includes('track')) fs.writeFileSync(argv[argv.indexOf('--output') + 1], ${JSON.stringify(JSON.stringify(saved))});
else if (argv.includes('export')) process.stdout.write(JSON.stringify({ schema: 'mtrack.mcp.export.v1', to: 'napari', path: ${JSON.stringify(tracks)},
  files: [${JSON.stringify(tracks)}], n_files: 1, n_tracks: 1, n_points: 1, selection: {}, movie_path: null, movie_missing: 'three.ome.tif is not beside the result' }) + '\\n');
`, { mode: 0o755 });
  const exportLines = async (client, extra = {}) => {
    const reply = await client.callTool({ name: 'mt_export', arguments: { result_path: savedPath, to: 'napari', ...extra } });
    assert.notEqual(reply.isError, true, reply.content?.[0]?.text);
    return reply.content[0].text.split('\n');
  };
  const opens = `viewer.add_image(mtrack.io.load_movie(${JSON.stringify(three)}, series=1, channel=0, z="max").frames, name="movie")`;
  await withClient({ MTRACK_PYTHON: sessionStub }, async client => {
    await client.callTool({ name: 'mt_track', arguments: { movie_path: three, series: 1, output_path: join(elsewhere, 'tracked.json') } });
    const [, line] = await exportLines(client);
    assert(line.includes(opens), line);
  });
  await withClient({ MTRACK_PYTHON: sessionStub }, async client => {
    // A new session remembers no movie: the line says so and names the input that adds it.
    const lines = await exportLines(client);
    assert(!lines.join('\n').includes('add_image'), lines.join('\n'));
    assert.equal(lines[2], 'Movie not found: three.ome.tif is not beside the result or at a path this connector tracked from. Pass movie_path to open image 1 of three.ome.tif with the tracks.');
    const [, given] = await exportLines(client, { movie_path: three });
    assert(given.includes(opens), given);
    const wrong = await exportLines(client, { movie_path: other });
    assert(!wrong.join('\n').includes(other), wrong.join('\n'));
    assert(!wrong.join('\n').includes('add_image'), wrong.join('\n'));
    assert.equal(wrong[2], 'movie_path was left out: its checksum differs from that of three.ome.tif, the movie this result was tracked from.');
    // The line names the path that was hashed: a link's target, and a name without the spaces around it.
    const link = join(elsewhere, 'link.ome.tif');
    symlinkSync(three, link);
    const [, linked] = await exportLines(client, { movie_path: link });
    assert(linked.includes(`load_movie(${JSON.stringify(realpathSync(three))}, `), linked);
    assert(!linked.includes(JSON.stringify(link)), linked);
    const [, padded] = await exportLines(client, { movie_path: ` ${three} ` });
    assert(padded.includes(opens), padded);
    // A result without a checksum cannot verify a movie_path: it is left out, and not said to differ.
    const unsummed = structuredClone(saved);
    unsummed.source.sha256 = null;
    const unsummedPath = join(elsewhere, 'unsummed.json');
    writeFileSync(unsummedPath, JSON.stringify(unsummed));
    const reply = await client.callTool({ name: 'mt_export', arguments: { result_path: unsummedPath, to: 'napari', movie_path: three } });
    const unverified = reply.content[0].text.split('\n');
    assert(!unverified.join('\n').includes('add_image'), unverified.join('\n'));
    assert.equal(unverified[2], 'movie_path was left out: it could not be verified as three.ome.tif, the movie this result was tracked from (the result records no checksum).');
  });
  // A matching movie larger than the document-size cap is hashed whole and opened; it is never said to differ.
  const large = join(tracked, 'large.ome.tif');
  const largeBytes = Buffer.alloc(3 * 1024 * 1024 + 7, 9);
  writeFileSync(large, largeBytes);
  const largeResult = structuredClone(saved);
  largeResult.source = { ...saved.source, filename: 'large.ome.tif', sha256: createHash('sha256').update(largeBytes).digest('hex') };
  const largePath = join(elsewhere, 'large.json');
  writeFileSync(largePath, JSON.stringify(largeResult));
  await withClient({ MTRACK_PYTHON: sessionStub, MTRACK_MAX_INPUT_BYTES: String(1024 * 1024) }, async client => {
    const reply = await client.callTool({ name: 'mt_export', arguments: { result_path: largePath, to: 'napari', movie_path: large } });
    assert.notEqual(reply.isError, true, reply.content?.[0]?.text);
    const text = reply.content[0].text;
    assert(text.includes(`load_movie(${JSON.stringify(large)}, series=1, channel=0, z="max").frames`), text);
    assert.doesNotMatch(text, /checksum differs/u);
  });
  pass('mt_export\'s napari line opens the recorded image of a file that holds several with load_movie and names it, also for a result saved away from its movie; a path whose checksum differs is never written; a one-image result keeps its line');
}

/**
 * An Olympus .oif keeps its pixels in the plane files of the folder beside it,
 * so mtrack records a checksum over the .oif and those files. The connector
 * computes the same checksum, and a changed plane file changes both the
 * checksum and the stamp that tells whether the movie changed during a run.
 */
export async function testOifChecksumMatchesPython({ scratch, pass, repositoryRoot, fileHash, realPython }) {
  const { spawnSync } = await import('node:child_process');
  const directory = join(scratch, 'oif-checksum');
  const planes = join(directory, 'cell.oif.files');
  mkdirSync(planes, { recursive: true });
  const movie = join(directory, 'cell.oif');
  writeFileSync(movie, 'oif settings');
  for (const [name, text] of [['s_C001T002.tif', 'plane 2'], ['s_C001T001.tif', 'plane 1'], ['s_C001T001.pty', 'settings 1'], ['B.TIF', 'upper'], ['notes.roi', 'not read']]) {
    writeFileSync(join(planes, name), text);
  }
  const python = () => {
    const run = spawnSync(realPython, ['-I', '-c', 'import sys; sys.path.insert(0, sys.argv[1]); from mtrack.io import movie_sha256; print(movie_sha256(sys.argv[2]))',
      join(repositoryRoot, 'python', 'src'), movie], { encoding: 'utf8' });
    assert.equal(run.status, 0, run.stderr);
    return run.stdout.trim();
  };
  const connector = () => fileHash.movieSha256(movie, { label: 'movie' });
  const before = await connector();
  assert.equal(before, python());
  assert.notEqual(before, (await fileHash.sha256OfFile(movie, { label: 'movie' })).sha256, 'the .oif was hashed alone');
  // Any other movie's checksum is its own file's.
  const tif = join(directory, 'plain.tif');
  writeFileSync(tif, 'one file');
  assert.equal(await fileHash.movieSha256(tif, { label: 'movie' }), (await fileHash.sha256OfFile(tif, { label: 'movie' })).sha256);
  assert.equal(fileHash.movieCompanionStamp(tif), '');
  // A plane rewritten with the same size is a changed movie.
  const stamp = fileHash.movieCompanionStamp(movie);
  writeFileSync(join(planes, 's_C001T002.tif'), 'plane 9');
  assert.notEqual(fileHash.movieCompanionStamp(movie), stamp, 'a changed plane file left the movie stamp unchanged');
  const after = await connector();
  assert.notEqual(after, before);
  assert.equal(after, python());
  pass('an Olympus .oif\'s checksum covers its plane files as mtrack records it, and a changed plane file changes the movie\'s checksum and stamp');
}
