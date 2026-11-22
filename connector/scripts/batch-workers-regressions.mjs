import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { chmodSync, mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

/**
 * mt_track_many runs its movies side by side, and the answer does not change.
 * Three small movies tracked with one worker and with three give the same
 * reply, the same batch record, the same per-movie result files (bar the time
 * each was written) and the same table, figure and biology files. With three
 * workers more than one mtrack run is in progress at once; with one, never.
 * The same call sent again, and the same call in a new connector process,
 * return the finished batch and track nothing again.
 */
export async function testTrackManyWorkers({ modules, withClient, scratch, repositoryRoot, pass }) {
  const python = process.env.MTRACK_PYTHON;
  assert(python, 'set MTRACK_PYTHON to the development interpreter');
  const { batchWorkers, eachSideBySide } = modules.batch;

  // The worker count: half the cores, at most 4, one on three cores or fewer; the setting wins.
  assert.equal(batchWorkers({}, 10), 4);
  assert.equal(batchWorkers({}, 6), 3);
  assert.equal(batchWorkers({}, 3), 1);
  assert.equal(batchWorkers({}, 1), 1);
  assert.equal(batchWorkers({ MTRACK_BATCH_WORKERS: '1' }, 10), 1);
  assert.equal(batchWorkers({ MTRACK_BATCH_WORKERS: ' ' }, 10), 4);
  assert.throws(() => batchWorkers({ MTRACK_BATCH_WORKERS: '5' }, 10), /MTRACK_BATCH_WORKERS must be a whole number from 1 to 4/u);
  assert.throws(() => batchWorkers({ MTRACK_BATCH_WORKERS: '0' }, 10), /from 1 to 4/u);

  // The pool: at most `workers` at once, started in order; a failure starts nothing new and is thrown.
  const started = [];
  let running = 0;
  let most = 0;
  await eachSideBySide([1, 2, 3, 4, 5], 2, async item => {
    started.push(item);
    running += 1;
    most = Math.max(most, running);
    await new Promise(resolve => setTimeout(resolve, 20 + 10 * (item % 2)));
    running -= 1;
  });
  assert.deepEqual(started, [1, 2, 3, 4, 5]);
  assert.equal(most, 2);
  const begun = [];
  await assert.rejects(eachSideBySide([1, 2, 3, 4], 2, async item => {
    begun.push(item);
    await new Promise(resolve => setTimeout(resolve, 10));
    if (item === 1) throw new Error('movie 1 broke');
  }), /movie 1 broke/u);
  assert.deepEqual(begun, [1, 2], 'no movie may start after another one threw');
  const stop = new AbortController();
  const afterStop = [];
  await eachSideBySide([1, 2, 3], 1, async item => { afterStop.push(item); stop.abort(); }, stop.signal);
  assert.deepEqual(afterStop, [1], 'no movie may start once the job is stopped');

  const directory = join(scratch, 'track-many-workers');
  const folder = join(directory, 'movies');
  mkdirSync(folder, { recursive: true });
  // Three movies, two speeds: a mix-up between movies changes a rate.
  const made = spawnSync(python, ['-c', [
    'import numpy as np, sys, os',
    'folder=sys.argv[1]',
    'for name, speed, seed in [("a_1", 1.0, 3), ("a_2", 1.0, 4), ("b_1", 2.0, 5)]:',
    ' rng=np.random.default_rng(seed)',
    ' a=rng.normal(100, 2, (30,128,128)).astype("float32")',
    ' y,x=np.mgrid[:128,:128]',
    ' for t in range(30):',
    '  for i in range(14):',
    '   cy, s = 6+8*i, (speed if i%2==0 else -speed)',
    '   cx = (6,12,4,16,8)[i%5] if s > 0 else 120-(6,12,4,16,8)[i%5]',
    '   a[t] += 80*np.exp(-((y-cy)**2+(x-cx-s*t)**2)/(2*1.3**2))',
    ' np.save(os.path.join(folder, name + ".npy"), a)',
  ].join('\n'), folder], { encoding: 'utf8', env: { ...process.env, PYTHONPATH: join(repositoryRoot, 'python/src') } });
  assert.equal(made.status, 0, made.stderr);

  // Each mtrack run writes its start and end, so the test sees how many ran at once.
  const log = join(directory, 'runs.log');
  const counted = join(directory, 'python');
  writeFileSync(counted, [
    `#!${process.execPath}`,
    "const { spawn } = require('node:child_process');",
    "const { appendFileSync } = require('node:fs');",
    'const args = process.argv.slice(2);',
    "const step = ['suggest', 'track'].find(name => args.includes(name));",
    `if (step) appendFileSync(${JSON.stringify(log)}, \`\${Date.now()} +1 \${step}\\n\`);`,
    `spawn(${JSON.stringify(python)}, args, { stdio: 'inherit' }).on('exit', code => {`,
    `  if (step) appendFileSync(${JSON.stringify(log)}, \`\${Date.now()} -1 \${step}\\n\`);`,
    '  process.exit(code ?? 1);',
    '});',
    '',
  ].join('\n'));
  chmodSync(counted, 0o755);
  const mostAtOnce = () => {
    const events = readFileSync(log, 'utf8').trim().split('\n').map(line => line.split(' '))
      .map(([at, change]) => [Number(at), Number(change)]).sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    let now = 0;
    let peak = 0;
    for (const [, change] of events) { now += change; peak = Math.max(peak, now); }
    return { peak, runs: events.filter(([, change]) => change > 0).length };
  };

  const text = reply => reply.content.find(part => part.type === 'text')?.text ?? '';
  const request = output => ({
    folder, output_dir: output, pixel_size_um: 0.1, frame_interval_s: 1, axes: 'TYX', max_frames: 30,
    groups: { slow: 'a_*', fast: 'b_*' },
  });
  const run = async (workers, output) => {
    writeFileSync(log, '');
    return withClient({ MTRACK_PYTHON: counted, MTRACK_BATCH_WAIT_MS: '300000', MTRACK_BATCH_WORKERS: String(workers), MTRACK_DATA_HOME: join(directory, 'managed') }, async client => {
      const reply = await client.callTool({ name: 'mt_track_many', arguments: request(output) }, undefined, { timeout: 600_000 });
      assert.notEqual(reply.isError, true, text(reply));
      assert.equal(reply.structuredContent.status, 'complete', text(reply));
      return reply;
    });
  };
  const one = join(directory, 'one');
  const three = join(directory, 'three');
  const serial = await run(1, one);
  const serialRuns = mostAtOnce();
  const side = await run(3, three);
  const sideRuns = mostAtOnce();
  assert.equal(serialRuns.peak, 1, 'one worker ran two mtrack runs at once');
  assert.equal(serialRuns.runs, 6, 'one worker: three suggestions and three tracks');
  assert.equal(sideRuns.runs, 6, 'three workers: three suggestions and three tracks');
  assert(sideRuns.peak >= 2, `three workers never ran two movies at once (${sideRuns.peak})`);

  const masked = (value, output) => JSON.stringify(value).split(output).join('OUT');
  // The reply, word for word.
  assert.equal(text(side).split(three).join('OUT'), text(serial).split(one).join('OUT'));
  // The batch record, bar when each movie was tracked.
  const record = output => {
    const manifest = JSON.parse(readFileSync(join(output, 'batch.json'), 'utf8'));
    for (const movie of manifest.movies) delete movie.trackedAt;
    return masked(manifest, output);
  };
  assert.equal(record(three), record(one));
  // Each movie's result file, bar its time and the id made with it.
  const files = output => readdirSync(output).filter(name => name !== 'batch.json').sort();
  assert.deepEqual(files(three), files(one));
  for (const name of files(one)) {
    if (name.endsWith('.result.json')) {
      const result = output => {
        const document = JSON.parse(readFileSync(join(output, name), 'utf8'));
        delete document.generated_at;
        delete document.result_id;
        return masked(document, output);
      };
      assert.equal(result(three), result(one), `${name} differs between one and three workers`);
    } else if (/\.(csv|txt|json)$/u.test(name)) {
      // The table, the figure's numbers, the biology table and the summary.
      const body = output => readFileSync(join(output, name), 'utf8').split(output).join('OUT');
      assert.equal(body(three), body(one), `${name} differs between one and three workers`);
    }
  }

  // The same call again, and in a new connector process: the finished batch, nothing tracked again.
  const stamps = () => files(three).filter(name => name.endsWith('.result.json')).map(name => statSync(join(three, name)).mtimeMs);
  const before = stamps();
  for (let round = 0; round < 2; round += 1) {
    writeFileSync(log, '');
    await withClient({ MTRACK_PYTHON: counted, MTRACK_BATCH_WAIT_MS: '300000', MTRACK_BATCH_WORKERS: '3', MTRACK_DATA_HOME: join(directory, 'managed') }, async client => {
      const call = () => client.callTool({ name: 'mt_track_many', arguments: request(three) }, undefined, { timeout: 600_000 });
      for (const again of round === 0 ? [await call(), await call()] : [await call()]) {
        assert.equal(again.structuredContent.status, 'complete', text(again));
        assert.equal(text(again).split('\n')[0], text(side).split('\n')[0]);
      }
    });
    assert.equal(mostAtOnce().runs, 0, 'a finished batch was tracked again');
  }
  assert.deepEqual(stamps(), before);
  pass('mt_track_many: three movies side by side give the one-worker reply, record, result files and table; a repeated or resumed call returns the finished batch');
}

/**
 * A folder call waits up to 55 s after it arrives, inside the app's 60 s, and
 * answers the moment the batch ends: a batch that ends at about 47 s comes
 * back in one call, where a 45 s wait needed a second call and approval.
 */
export async function testTrackManyCallWaitsForTheBatch({ modules, withClient, scratch, repositoryRoot, pass }) {
  const python = process.env.MTRACK_PYTHON;
  assert(python, 'set MTRACK_PYTHON to the development interpreter');
  const { batchCallWaitMs } = modules.batch;
  assert.equal(batchCallWaitMs(1000, {}, 1000), 55_000);
  assert.equal(batchCallWaitMs(1000, {}, 31_000), 25_000);
  assert.equal(batchCallWaitMs(1000, {}, 90_000), 1000, 'a late call still waits a moment');
  assert.equal(batchCallWaitMs(1000, { MTRACK_BATCH_WAIT_MS: '300000' }, 31_000), 300_000, 'the setting wins');
  assert.equal(batchCallWaitMs(1000, { MTRACK_BATCH_WAIT_MS: '' }, 1000), 55_000, 'an empty setting is unset');
  const directory = join(scratch, 'track-many-wait');
  const folder = join(directory, 'movies');
  mkdirSync(folder, { recursive: true });
  const made = spawnSync(python, ['-c', [
    'import numpy as np, sys, os',
    'folder=sys.argv[1]',
    'for name, speed, seed in [("a_1", 1.0, 3), ("b_1", 2.0, 5)]:',
    ' rng=np.random.default_rng(seed)',
    ' a=rng.normal(100, 2, (30,128,128)).astype("float32")',
    ' y,x=np.mgrid[:128,:128]',
    ' for t in range(30):',
    '  for i in range(14):',
    '   cy, s = 6+8*i, (speed if i%2==0 else -speed)',
    '   cx = (6,12,4,16,8)[i%5] if s > 0 else 120-(6,12,4,16,8)[i%5]',
    '   a[t] += 80*np.exp(-((y-cy)**2+(x-cx-s*t)**2)/(2*1.3**2))',
    ' np.save(os.path.join(folder, name + ".npy"), a)',
  ].join('\n'), folder], { encoding: 'utf8', env: { ...process.env, PYTHONPATH: join(repositoryRoot, 'python/src') } });
  assert.equal(made.status, 0, made.stderr);
  // Real mtrack runs; the table step holds its exit until 47 s after the call was sent.
  const sent = join(directory, 'sent-at');
  const held = join(directory, 'python');
  writeFileSync(held, [
    `#!${process.execPath}`,
    "const { spawn } = require('node:child_process');",
    "const { readFileSync } = require('node:fs');",
    'const args = process.argv.slice(2);',
    `spawn(${JSON.stringify(python)}, args, { stdio: 'inherit' }).on('exit', code => {`,
    `  const until = args.includes('table') ? Number(readFileSync(${JSON.stringify(sent)}, 'utf8')) + 47_000 : 0;`,
    '  setTimeout(() => process.exit(code ?? 1), Math.max(0, until - Date.now()));',
    '});',
    '',
  ].join('\n'));
  chmodSync(held, 0o755);
  const text = reply => reply.content.find(part => part.type === 'text')?.text ?? '';
  const output = join(directory, 'out');
  const request = {
    folder, output_dir: output, pixel_size_um: 0.1, frame_interval_s: 1, axes: 'TYX', max_frames: 30,
    groups: { slow: 'a_*', fast: 'b_*' },
  };
  // Track both movies first, so the timed call has only the table left: a busy machine cannot stretch it.
  writeFileSync(sent, '0');
  await withClient({ MTRACK_PYTHON: python, MTRACK_BATCH_WAIT_MS: '300000', MTRACK_DATA_HOME: join(directory, 'managed') }, async client => {
    const reply = await client.callTool({ name: 'mt_track_many', arguments: request }, undefined, { timeout: 600_000 });
    assert.equal(reply.structuredContent.status, 'complete', text(reply));
  });
  const record = JSON.parse(readFileSync(join(output, 'batch.json'), 'utf8'));
  delete record.table;
  writeFileSync(join(output, 'batch.json'), JSON.stringify(record));
  // An empty MTRACK_BATCH_WAIT_MS is unset: the tool's own wait applies.
  await withClient({ MTRACK_PYTHON: held, MTRACK_BATCH_WAIT_MS: '', MTRACK_DATA_HOME: join(directory, 'managed') }, async client => {
    const started = Date.now();
    writeFileSync(sent, String(started));
    const reply = await client.callTool({ name: 'mt_track_many', arguments: request }, undefined, { timeout: 120_000 });
    const seconds = (Date.now() - started) / 1000;
    assert.doesNotMatch(text(reply), /^Still running/u, `a batch of about 47 s took a second call (${seconds} s): ${text(reply).split('\n')[0]}`);
    assert.equal(reply.structuredContent.status, 'complete', text(reply));
    assert(seconds >= 47 && seconds < 56, `the call answered after ${seconds} s, not when the batch ended`);
  });
  pass('mt_track_many: one call waits up to 55 s, inside the app\'s 60 s, and answers when the batch ends');
}
