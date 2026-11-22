import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { chmodSync, existsSync, mkdirSync, readFileSync, rmSync, statSync, utimesSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

/**
 * mt_track past the host's limit, over stdio and real Python. A slow
 * interpreter (a wrapper that waits before running the real one) and the
 * MTRACK_BATCH_WAIT_MS override make a call outlast its wait. The reply of a
 * call that finishes is the reply mt_track always gave; one that does not is
 * one line; the same call again attaches to the job; a changed movie is
 * tracked again rather than answered from the old job; and closing the
 * connector stops the job's Python process.
 */
export async function testLongCalls({ withClient, scratch, repositoryRoot, pass }) {
  const python = process.env.MTRACK_PYTHON;
  assert(python, 'set MTRACK_PYTHON to the development interpreter');
  const directory = join(scratch, 'long-calls');
  mkdirSync(directory, { recursive: true });
  const movie = join(directory, 'movie.npy');
  const makeMovie = (path, seed) => spawnSync(python, ['-c', [
    'import numpy as np, sys',
    'rng=np.random.default_rng(int(sys.argv[2]))',
    'a=rng.normal(100, 2, (30,64,128)).astype("float32")',
    'y,x=np.mgrid[:64,:128]',
    'for t in range(30):',
    ' for cy,cx in [(10,6),(22,12),(34,4),(46,16),(56,8)]:',
    '  a[t] += 80*np.exp(-((y-cy)**2+(x-cx-1.5*t)**2)/(2*1.3**2))',
    'np.save(sys.argv[1], a)',
  ].join('\n'), path, String(seed)], { encoding: 'utf8', env: { ...process.env, PYTHONPATH: join(repositoryRoot, 'python/src') } });
  const made = makeMovie(movie, 7);
  assert.equal(made.status, 0, made.stderr);

  // The connector runs the interpreter in its own process group, so SIGTERM
  // reaches this wrapper and the real interpreter together.
  const slowPython = (name, delayMs) => {
    const path = join(directory, name);
    const log = `${path}.log`;
    writeFileSync(path, [
      `#!${process.execPath}`,
      "const { spawn } = require('node:child_process');",
      "const { appendFileSync } = require('node:fs');",
      'const args = process.argv.slice(2);',
      `const log = ${JSON.stringify(log)};`,
      "const isTrack = args.includes('track') && args.includes('--output');",
      `const run = () => { const child = spawn(${JSON.stringify(python)}, args, { stdio: 'inherit' });`,
      "  child.on('exit', code => { if (isTrack) appendFileSync(log, `exit ${code}\\n`); process.exit(code ?? 1); }); };",
      'if (!isTrack) run();',
      'else {',
      "  appendFileSync(log, 'start\\n');",
      "  process.on('SIGTERM', () => { appendFileSync(log, 'terminated\\n'); process.exit(143); });",
      `  setTimeout(run, ${delayMs});`,
      '}',
      '',
    ].join('\n'));
    chmodSync(path, 0o755);
    return { path, events: () => (existsSync(log) ? readFileSync(log, 'utf8').trim().split('\n') : []) };
  };
  const text = reply => reply.content.find(part => part.type === 'text')?.text ?? '';
  const calibration = { pixel_size_um: 0.1, frame_interval_s: 1, axes: 'TYX', threshold_snr: 6 };
  const call = (client, args) => client.callTool({ name: 'mt_track', arguments: args }, undefined, { timeout: 600_000 });
  const stillRunning = /^Still running: mt_track on movie\.npy, \d+ s so far(?:, started over because movie\.npy changed)?\. Send the same call again to get the result\.$/u;
  const until = async (client, args, attempts = 240) => {
    let reply;
    for (let attempt = 0; attempt < attempts; attempt += 1) {
      reply = await call(client, args);
      if (!text(reply).startsWith('Still running: ') && !text(reply).startsWith('Stopping the earlier ')) return reply;
    }
    assert.fail(`mt_track was still running after ${attempts} calls: ${text(reply)}`);
  };
  // The parts of a reply that differ between two runs of the same call: the
  // output path, the interpreter, the run time, and the result's write time
  // and file hash.
  const comparable = (reply, outputPath) => {
    const stem = outputPath.replace(/\.json$/u, '');
    const value = JSON.parse(JSON.stringify(reply).replaceAll(stem, 'OUTPUT').replaceAll(stem.split('/').at(-1), 'OUTPUT'));
    const { durationMs: _duration, interpreter: _interpreter, ...rest } = value.structuredContent;
    const { generatedAt: _at, sha256: _sha, ...document } = rest.document;
    return { ...value, structuredContent: { ...rest, document } };
  };

  // A call that finishes inside the wait.
  const fastOutput = join(directory, 'zq-finished.json');
  const fast = await withClient({ MTRACK_PYTHON: python, MTRACK_BATCH_WAIT_MS: '300000' }, client =>
    call(client, { movie_path: movie, output_path: fastOutput, ...calibration }));
  assert.notEqual(fast.isError, true, text(fast));
  assert.match(text(fast), /^Growth rate (?:usable|withheld|not measured)/u, text(fast));
  assert.doesNotMatch(text(fast), /Still running|send the same call again/iu);

  // mt_check runs behind the same job: a check slower than the wait replies
  // in one line, and the same call sent again collects the finished check,
  // run once.
  const checkLog = join(directory, 'slow-check.log');
  const checkPython = join(directory, 'slow-check-python');
  writeFileSync(checkPython, [
    `#!${process.execPath}`,
    "const { spawn } = require('node:child_process');",
    "const { appendFileSync } = require('node:fs');",
    'const args = process.argv.slice(2);',
    "const isCheck = args.includes('check') && args.includes('--request');",
    `const run = () => { const child = spawn(${JSON.stringify(python)}, args, { stdio: 'inherit' });`,
    `  child.on('exit', code => { if (isCheck) appendFileSync(${JSON.stringify(checkLog)}, \`exit \${code}\\n\`); process.exit(code ?? 1); }); };`,
    `if (isCheck) { appendFileSync(${JSON.stringify(checkLog)}, 'start\\n'); setTimeout(run, 3000); } else run();`,
    '',
  ].join('\n'));
  chmodSync(checkPython, 0o755);
  await withClient({ MTRACK_PYTHON: checkPython, MTRACK_BATCH_WAIT_MS: '1000', MTRACK_DATA_HOME: join(directory, 'check-managed') }, async client => {
    const args = { movie_path: movie, ...calibration };
    const checkCall = () => client.callTool({ name: 'mt_check', arguments: args }, undefined, { timeout: 600_000 });
    const first = await checkCall();
    // Not an error: an assistant reads the mark as a failure. The schema takes a still-running shape.
    assert.notEqual(first.isError, true, text(first));
    assert.equal(first.structuredContent?.stillRunning?.label, 'mt_check on movie.npy', JSON.stringify(first.structuredContent));
    assert.deepEqual(Object.keys(first.structuredContent), ['stillRunning']);
    assert.match(text(first), /^Still running: mt_check on movie\.npy, \d+ s so far\. Send the same call again to get the result\.$/u);
    let reply = first;
    for (let attempt = 0; attempt < 240 && text(reply).startsWith('Still running: '); attempt += 1) reply = await checkCall();
    assert.notEqual(reply.isError, true, text(reply));
    assert.match(text(reply), /^(?:Growth rate across linking distances[ :]|\d+ of \d+ linking distances gave a rate: )/u, text(reply));
    // One line per run is in check.json; the reply names the runs with no rate and why.
    assert.match(text(reply), /^No rate at \d+\.\d px(?: and \d+\.\d px)* \(withheld, [^)]+\)\.$/mu, text(reply));
    assert.ok(reply.structuredContent && Array.isArray(reply.structuredContent.runs), 'the collected check has its structured runs');
  });
  const checkEvents = existsSync(checkLog) ? readFileSync(checkLog, 'utf8').trim().split('\n') : [];
  assert.deepEqual(checkEvents, ['start', 'exit 0'], 'the check ran once');

  // A slow call: one line, then the same call collects the same reply, and
  // the movie was tracked once.
  const slow = slowPython('slow-python', 3000);
  const slowOutput = join(directory, 'zq-collected.json');
  await withClient({ MTRACK_PYTHON: slow.path, MTRACK_BATCH_WAIT_MS: '1000' }, async client => {
    const args = { movie_path: movie, output_path: slowOutput, ...calibration };
    const first = await call(client, args);
    assert.notEqual(first.isError, true);
    assert.equal(first.structuredContent?.stillRunning?.stopping, false);
    assert.equal(first.content.length, 1);
    assert.match(text(first), stillRunning, text(first));
    const second = await call(client, { ...calibration, output_path: slowOutput, movie_path: movie });
    assert.match(text(second), stillRunning, 'the same call with its keys in another order did not attach');
    const done = await until(client, args);
    assert.notEqual(done.isError, true, text(done));
    assert.deepEqual(slow.events(), ['start', 'exit 0'], 'the repeated calls tracked the movie more than once');
    assert.deepEqual(comparable(done, slowOutput), comparable(fast, fastOutput),
      'a collected reply differs from the reply of a call that finished inside the wait');
  });

  // Two identical calls at once, with a managed output: one run, one folder.
  const shared = slowPython('shared-python', 1500);
  await withClient({ MTRACK_PYTHON: shared.path, MTRACK_BATCH_WAIT_MS: '300000', MTRACK_DATA_HOME: join(directory, 'managed') }, async client => {
    const args = { movie_path: movie, ...calibration };
    const [left, right] = await Promise.all([call(client, args), call(client, args)]);
    assert.notEqual(left.isError, true, text(left));
    assert.equal(left.structuredContent.outputPath, right.structuredContent.outputPath, 'two identical calls tracked into two folders');
    assert.equal(text(left), text(right));
    assert.deepEqual(shared.events(), ['start', 'exit 0']);
    // Collected once: the next identical call is a new run.
    const later = await call(client, args);
    assert.notEqual(later.structuredContent.outputPath, left.structuredContent.outputPath);
    assert.deepEqual(shared.events(), ['start', 'exit 0', 'start', 'exit 0']);
  });

  // A movie that changes while its job runs, or after it finished unread, is
  // tracked again; the old job is never the answer.
  const changing = slowPython('changing-python', 3000);
  const touch = seconds => {
    const stamp = statSync(movie);
    utimesSync(movie, stamp.atime, new Date(stamp.mtimeMs + seconds * 1000));
  };
  await withClient({ MTRACK_PYTHON: changing.path, MTRACK_BATCH_WAIT_MS: '1000' }, async client => {
    const output = join(directory, 'changing.json');
    const args = { movie_path: movie, output_path: output, overwrite: true, ...calibration };
    assert.match(text(await call(client, args)), stillRunning);
    touch(5);
    const changed = Date.now();
    const restarted = await call(client, args);
    assert.match(text(restarted), /started over because movie\.npy changed|^Stopping the earlier mt_track on movie\.npy: movie\.npy changed\./u, text(restarted));
    const done = await until(client, args);
    assert.notEqual(done.isError, true, text(done));
    assert.deepEqual(changing.events(), ['start', 'terminated', 'start', 'exit 0'], 'the job of the old movie was not stopped and replaced');
    assert(statSync(output).mtimeMs >= changed - 1000, 'the result predates the change');

    // Finished but never collected, then the movie changed.
    assert.match(text(await call(client, args)), stillRunning);
    for (let waited = 0; waited < 600 && changing.events().length < 6; waited += 1) {
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    assert.deepEqual(changing.events().slice(4), ['start', 'exit 0'], 'the third run did not finish');
    touch(10);
    const stale = await call(client, args);
    assert.match(text(stale), stillRunning, `a finished job was answered after its movie changed: ${text(stale).slice(0, 200)}`);
    assert.match(text(stale), /started over because movie\.npy changed/u);
    const fresh = await until(client, args);
    assert.notEqual(fresh.isError, true, text(fresh));
    assert.deepEqual(changing.events().slice(6), ['start', 'exit 0']);
  });

  // A call already waiting when another call finds the movie changed gets
  // the new run's reply, not the stopped run's; a reply kept for later whose
  // result file changed is not returned.
  const waiting = slowPython('waiting-python', 3000);
  await withClient({ MTRACK_PYTHON: waiting.path, MTRACK_BATCH_WAIT_MS: '300000' }, async client => {
    const output = join(directory, 'waiting.json');
    const args = { movie_path: movie, output_path: output, overwrite: true, ...calibration };
    const first = call(client, args);
    for (let waited = 0; waited < 300 && !waiting.events().includes('start'); waited += 1) {
      await new Promise(resolve => setTimeout(resolve, 20));
    }
    touch(15);
    const [early, late] = await Promise.all([first, call(client, args)]);
    assert.notEqual(early.isError, true, `the call already waiting got the stopped run: ${text(early).slice(0, 300)}`);
    assert.equal(text(early), text(late));
    assert.deepEqual(waiting.events(), ['start', 'terminated', 'start', 'exit 0']);
  });
  // The connector stamps a finished job's files when its handler resolves,
  // after Python exits and the reply is built (batch.ts); a change before then
  // is part of the stamp. MTRACK_MCP_TRACE reports that moment on stderr as
  // tool.finish, so the file changes only after it.
  await withClient({ MTRACK_PYTHON: changing.path, MTRACK_BATCH_WAIT_MS: '1000', MTRACK_MCP_TRACE: '1' }, async client => {
    let trace = '';
    client.transport.stderr.on('data', chunk => { trace += chunk; });
    const finished = /^\[mtrack\] tool\.finish tool=mt_track status=ok /mu;
    const output = join(directory, 'kept.json');
    const args = { movie_path: movie, output_path: output, overwrite: true, ...calibration };
    const before = changing.events().length;
    assert.match(text(await call(client, args)), stillRunning);
    for (let waited = 0; waited < 600 && !finished.test(trace); waited += 1) {
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    assert.match(trace, finished, 'the job did not finish');
    assert.deepEqual(changing.events().slice(before), ['start', 'exit 0']);
    const stamp = statSync(output);
    utimesSync(output, stamp.atime, new Date(stamp.mtimeMs + 5000));
    const kept = await call(client, args);
    assert.match(text(kept), /^Still running: mt_track on movie\.npy, \d+ s so far, started over because kept\.json changed\./u, text(kept).slice(0, 300));
    assert.notEqual((await until(client, args)).isError, true);
  });

  // Two waiting calls cancelled together stop the job.
  const cancelled = slowPython('cancelled-python', 30_000);
  await withClient({ MTRACK_PYTHON: cancelled.path, MTRACK_BATCH_WAIT_MS: '300000' }, async client => {
    const args = { movie_path: movie, output_path: join(directory, 'cancelled.json'), ...calibration };
    const controllers = [new AbortController(), new AbortController()];
    const pending = controllers.map(controller => client.callTool({ name: 'mt_track', arguments: args }, undefined, { signal: controller.signal, timeout: 600_000 })
      .then(() => 'replied', () => 'cancelled'));
    for (let waited = 0; waited < 300 && !cancelled.events().includes('start'); waited += 1) {
      await new Promise(resolve => setTimeout(resolve, 20));
    }
    await new Promise(resolve => setTimeout(resolve, 300));
    for (const controller of controllers) controller.abort();
    assert.deepEqual(await Promise.all(pending), ['cancelled', 'cancelled']);
    for (let waited = 0; waited < 100 && !cancelled.events().includes('terminated'); waited += 1) {
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    assert.deepEqual(cancelled.events(), ['start', 'terminated'], 'a job kept running after every call waiting on it was cancelled');
  });

  // mt_track_many stopped with its connector resumes the interrupted movie
  // in the next process instead of recording it as failed.
  const batchFolder = join(directory, 'batch');
  mkdirSync(batchFolder);
  // Two different movies: mtrack table refuses one movie listed twice.
  assert.equal(makeMovie(join(batchFolder, 'one.npy'), 11).status, 0);
  assert.equal(makeMovie(join(batchFolder, 'two.npy'), 13).status, 0);
  const batchArgs = { folder: batchFolder, ...calibration, output_dir: join(directory, 'batch-out') };
  const interrupted = slowPython('batch-python', 30_000);
  await withClient({ MTRACK_PYTHON: interrupted.path, MTRACK_BATCH_WAIT_MS: '1000' }, async client => {
    let reply = await client.callTool({ name: 'mt_track_many', arguments: batchArgs }, undefined, { timeout: 600_000 });
    for (let attempt = 0; attempt < 120 && !interrupted.events().includes('start'); attempt += 1) {
      reply = await client.callTool({ name: 'mt_track_many', arguments: batchArgs }, undefined, { timeout: 600_000 });
    }
    assert.equal(reply.structuredContent?.status, 'running', text(reply));
  });
  // Movies run side by side, so both may have started: each one started is stopped.
  const count = event => interrupted.events().filter(seen => seen === event).length;
  for (let waited = 0; waited < 100 && count('terminated') < count('start'); waited += 1) {
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  assert(count('start') >= 1 && count('terminated') === count('start'), `a movie kept running after its connector closed: ${interrupted.events()}`);
  await withClient({ MTRACK_PYTHON: python, MTRACK_BATCH_WAIT_MS: '300000' }, async client => {
    const resumed = await client.callTool({ name: 'mt_track_many', arguments: batchArgs }, undefined, { timeout: 600_000 });
    assert.equal(resumed.structuredContent?.status, 'complete', text(resumed));
    assert.deepEqual(resumed.structuredContent.movies.map(entry => entry.state), ['tracked', 'tracked'], text(resumed));
  });

  // Closing the connector stops the job's Python process.
  const orphan = slowPython('orphan-python', 30_000);
  await withClient({ MTRACK_PYTHON: orphan.path, MTRACK_BATCH_WAIT_MS: '1000' }, async client => {
    assert.match(text(await call(client, { movie_path: movie, output_path: join(directory, 'orphan.json'), ...calibration })), stillRunning);
  });
  for (let waited = 0; waited < 100 && !orphan.events().includes('terminated'); waited += 1) {
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  assert.deepEqual(orphan.events(), ['start', 'terminated'], 'a job kept running after its connector closed');

  rmSync(directory, { recursive: true, force: true });
  pass('mt_track past the wait replies in one line, the same call collects the unchanged reply, a changed movie or result is tracked again, cancelled callers and a closed connector stop the job, an interrupted batch resumes, and a slow mt_check replies still running and is then collected, run once');
}
