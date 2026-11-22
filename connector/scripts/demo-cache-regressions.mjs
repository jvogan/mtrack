import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import {
  chmodSync,
  chownSync,
  existsSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  realpathSync,
  rmdirSync,
  symlinkSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const DATASET = 'zenodo-4501412-eb3-timelapse';

/**
 * Whether a folder made read-only with chmod refuses a new entry here. It does
 * not for root, so a group that needs refused writes says it did not run.
 */
function chmodRefuses(base) {
  const probe = join(base, 'chmod-probe');
  mkdirSync(probe, { recursive: true });
  chmodSync(probe, 0o500);
  try {
    mkdirSync(join(probe, 'entry'));
    return false;
  } catch {
    return true;
  } finally {
    chmodSync(probe, 0o700);
  }
}
const PYTHON_SOURCE = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..', 'python', 'src');

/**
 * Where mt_demo keeps a demo when the repository refuses writes: the managed
 * folder's `demo`, each level a real folder below the approved root, and a
 * fallback that refuses writes passed over for the next one.
 */
export function testDemoCacheFolders({ runtimePaths, scratch, pass }) {
  const base = join(scratch, 'demo-cache-folders');
  const repository = join(base, 'read-only-repository');
  const refused = join(repository, 'out', 'mtrack-results');
  const sandbox = join(base, 'operon-sandbox');
  const temporary = join(base, 'system-temporary');
  const outside = join(base, 'outside');
  for (const folder of [refused, sandbox, temporary, outside]) mkdirSync(folder, { recursive: true });
  const probe = { sandboxFolder: sandbox, temporaryFolder: temporary };
  const slug = 'zenodo-4501412-eb3-timelapse-7f7446a56e1a';
  const levels = [['demo'], ['demo', 'data'], ['demo', 'results'], ['demo', 'results', slug]];
  if (!chmodRefuses(base)) {
    process.stdout.write('- testDemoCacheFolders did not run: chmod does not refuse writes here (root?)\n');
    return;
  }

  assert.equal(runtimePaths.demoCacheConfigured({}), false);
  for (const name of ['MTRACK_DEMO_CACHE', 'MTRACK_DATA_HOME']) {
    assert.equal(runtimePaths.demoCacheConfigured({ [name]: base }), true, name);
    assert.equal(runtimePaths.demoCacheConfigured({ [name]: '  ' }), false, `blank ${name}`);
  }
  assert.equal(runtimePaths.demoCacheConfigured({ MTRACK_OUTPUT_ROOTS: '' }), true, 'MTRACK_OUTPUT_ROOTS set, even empty');

  // The write test makes nothing on the path it tests: it probes the deepest folder
  // that exists, and leaves no trace there.
  const before = readdirSync(base).sort();
  assert.equal(runtimePaths.refusesWrites(join(base, 'open', 'data')), false);
  assert.deepEqual(readdirSync(base).sort(), before, 'the write test left something behind');
  const locked = join(base, 'locked');
  mkdirSync(join(locked, 'data'), { recursive: true });
  chmodSync(join(locked, 'data'), 0o500);
  chmodSync(locked, 0o500);
  try {
    assert.equal(runtimePaths.refusesWrites(join(locked, 'data')), true, 'an existing read-only folder');
    assert.equal(runtimePaths.refusesWrites(join(locked, 'results', slug)), true, 'a folder that cannot be created');
  } finally {
    chmodSync(locked, 0o700);
    chmodSync(join(locked, 'data'), 0o700);
  }
  assert.deepEqual(readdirSync(locked), ['data']);
  assert.deepEqual(readdirSync(join(locked, 'data')), []);
  // A file where a folder belongs is not a refused write: the caller meets it as it always did.
  const fileInTheWay = join(base, 'file-in-the-way');
  writeFileSync(fileInTheWay, '');
  assert.equal(runtimePaths.refusesWrites(join(fileInTheWay, 'results', slug)), false);
  // A test entry that cannot be removed is named, not left silently.
  let leftBehind;
  assert.throws(
    () => runtimePaths.refusesWrites(join(base, 'removal'), {
      makeEntry: prefix => { leftBehind = `${prefix}stub`; mkdirSync(leftBehind); return leftBehind; },
      removeEntry: () => { throw Object.assign(new Error('refused'), { code: 'EPERM' }); },
    }),
    error => error.message === `mtrack could not remove its write test, the empty folder ${leftBehind} (EPERM). Remove it, then call again.`,
  );
  rmdirSync(leftBehind);

  // A managed folder another user can write, or one below a folder another user
  // can write, is refused, and so is a level another user can write.
  const shared = join(base, 'shared');
  mkdirSync(join(shared, 'mtrack-results'), { recursive: true, mode: 0o700 });
  chmodSync(shared, 0o777);
  try {
    assert.throws(() => runtimePaths.managedDemoFolder({ path: join(shared, 'mtrack-results') }, slug), /is not safe to use/u,
      'a managed folder below a folder anyone may write');
    assert.deepEqual(readdirSync(join(shared, 'mtrack-results')), []);
    chmodSync(shared, 0o1777);
    assert.equal(runtimePaths.managedDemoFolder({ path: join(shared, 'mtrack-results') }, slug).folder,
      join(shared, 'mtrack-results', 'demo'), 'a sticky parent, as /tmp');
  } finally {
    chmodSync(shared, 0o755);
  }
  // Folders a umask of 002 makes (group-writable, the group being this user's own) are accepted above the managed folder.
  const umask002 = join(base, 'umask-002', 'inner');
  mkdirSync(join(umask002, 'mtrack-results'), { recursive: true, mode: 0o700 });
  for (const folder of [join(base, 'umask-002'), umask002]) {
    chownSync(folder, process.getuid(), process.getgid());
    chmodSync(folder, 0o775);
  }
  assert.equal(runtimePaths.managedDemoFolder({ path: join(umask002, 'mtrack-results') }, slug).folder,
    join(umask002, 'mtrack-results', 'demo'), 'folders above made with a umask of 002');
  // One that others may write, not sticky, is refused.
  chmodSync(umask002, 0o777);
  assert.throws(() => runtimePaths.managedDemoFolder({ path: join(umask002, 'mtrack-results') }, slug), /is not safe to use/u,
    'a folder above that others may write');
  chmodSync(umask002, 0o755);
  const groupWritable = join(base, 'group-writable-results');
  mkdirSync(groupWritable, { mode: 0o700 });
  chmodSync(groupWritable, 0o775);
  assert.throws(() => runtimePaths.managedDemoFolder({ path: groupWritable }, slug),
    error => error.message === `The results folder ${groupWritable} is not safe to use; set MTRACK_DATA_HOME to choose another.`);
  assert.deepEqual(readdirSync(groupWritable), [], 'a refused managed folder was written');
  // A managed folder others may read is accepted; a level below it that others may open, write or not, is refused.
  chmodSync(groupWritable, 0o755);
  mkdirSync(join(groupWritable, 'demo', 'data'), { recursive: true, mode: 0o700 });
  for (const [level, mode] of [['demo', 0o777], [join('demo', 'data'), 0o777], [join('demo', 'data'), 0o755]]) {
    chmodSync(join(groupWritable, level), mode);
    assert.throws(() => runtimePaths.managedDemoFolder({ path: groupWritable }, slug),
      error => error.message === `The results folder ${join(groupWritable, level)} is not safe to use; set MTRACK_DATA_HOME to choose another.`,
      `${level} at ${mode.toString(8)}`);
    chmodSync(join(groupWritable, level), 0o700);
  }
  assert.equal(runtimePaths.managedDemoFolder({ path: groupWritable }, slug).folder, join(groupWritable, 'demo'));
  // An existing repository folder that passes the permission check and still refuses the
  // write, as a folder the app shares does, sends results to the fallback.
  const refusingShare = { makeEntry: prefix => {
    if (prefix.startsWith(join(repository, ''))) throw Object.assign(new Error('refused'), { code: 'EPERM' });
    return mkdtempSync(prefix);
  } };
  assert.deepEqual(runtimePaths.chooseAnalysisRoot(repository, {}, probe), { path: refused }, 'a writable repository folder');
  assert.deepEqual(runtimePaths.chooseAnalysisRoot(repository, {}, { ...probe, writeTest: refusingShare }), {
    path: join(sandbox, 'mtrack'), refused, approved: join(sandbox, 'mtrack'),
  });
  assert.deepEqual(readdirSync(refused), [], 'the write test left an entry in the repository folder');
  // A fallback below a folder another user can write is passed over, as one whose parent they can write is.
  const sharedSandbox = join(base, 'shared-above', 'sandbox');
  mkdirSync(sharedSandbox, { recursive: true });
  chmodSync(join(base, 'shared-above'), 0o777);
  chmodSync(refused, 0o500);
  try {
    assert.equal(runtimePaths.chooseAnalysisRoot(repository, {}, { ...probe, sandboxFolder: sharedSandbox }).path,
      join(temporary, 'mtrack-results'));
    assert.deepEqual(readdirSync(sharedSandbox), []);
  } finally {
    chmodSync(refused, 0o700);
    chmodSync(join(base, 'shared-above'), 0o755);
  }

  chmodSync(refused, 0o500);
  try {
    const choice = runtimePaths.chooseAnalysisRoot(repository, {}, probe);
    const root = choice.approved;
    const managed = runtimePaths.managedDemoFolder(choice, slug);
    assert.equal(managed.folder, join(root, 'demo'));
    managed.unchanged();
    // A level replaced after the check, even by a real folder of this user's, is refused at the next use.
    const swapped = join(root, 'demo', 'results', slug);
    spawnSync('mv', [swapped, join(base, 'swapped-away')]);
    mkdirSync(swapped, { mode: 0o700 });
    assert.throws(() => managed.unchanged(),
      error => error.message === `The results folder ${swapped} is not safe to use; set MTRACK_DATA_HOME to choose another.`);
    runtimePaths.managedDemoFolder(choice, slug).unchanged();
    for (const parts of levels) {
      const entry = lstatSync(join(root, ...parts));
      assert(entry.isDirectory() && !entry.isSymbolicLink(), parts.join('/'));
    }
    // A symbolic link at any level is refused, and nothing reaches its target.
    for (const [index, parts] of levels.entries()) {
      const folder = join(root, ...parts);
      const moved = join(base, `moved-${index}`);
      spawnSync('mv', [folder, moved]);
      symlinkSync(outside, folder);
      try {
        assert.throws(
          () => runtimePaths.managedDemoFolder(choice, slug),
          error => error.message === `The results folder ${folder} is not safe to use; set MTRACK_DATA_HOME to choose another.`,
          `a symbolic link at ${parts.join('/')}`,
        );
      } finally {
        spawnSync('mv', [folder, join(base, `link-${index}`)]);
        spawnSync('mv', [moved, folder]);
      }
      assert.deepEqual(readdirSync(outside), [], `${parts.join('/')} wrote through the link`);
    }
    // The managed folder must still be the one approved.
    assert.throws(
      () => runtimePaths.managedDemoFolder({ ...choice, approved: outside }, slug),
      /is not safe to use/u,
    );
    // A real folder of this user's made at the approved path after the approval is not the folder approved.
    spawnSync('mv', [root, join(base, 'approved-away')]);
    mkdirSync(root, { mode: 0o700 });
    try {
      for (const use of [() => runtimePaths.managedDemoFolder(choice, slug), () => runtimePaths.createRunDirectory(choice, 'track')]) {
        assert.throws(use,
          error => error.message === `The results folder ${choice.path} is not safe to use; set MTRACK_DATA_HOME to choose another.`);
      }
      assert.deepEqual(readdirSync(root), [], 'a replaced fallback folder was written');
    } finally {
      spawnSync('mv', [root, join(base, 'replacement')]);
      spawnSync('mv', [join(base, 'approved-away'), root]);
    }
    runtimePaths.managedDemoFolder(choice, slug).unchanged();
    // An approved folder that refuses writes is passed over for the next candidate.
    chmodSync(root, 0o500);
    try {
      assert.deepEqual(runtimePaths.chooseAnalysisRoot(repository, {}, probe), {
        path: join(temporary, 'mtrack-results'),
        refused,
        approved: join(temporary, 'mtrack-results'),
      });
    } finally {
      chmodSync(root, 0o700);
    }
  } finally {
    chmodSync(refused, 0o700);
  }
  // The managed folder itself as a link, as a repository's out/mtrack-results can be, is refused before the link is followed.
  const linkTarget = join(base, 'link-target');
  const linked = join(base, 'linked-results');
  mkdirSync(linkTarget, { mode: 0o700 });
  symlinkSync(linkTarget, linked);
  assert.throws(() => runtimePaths.managedDemoFolder({ path: linked }, slug),
    error => error.message === `The results folder ${linked} is not safe to use; set MTRACK_DATA_HOME to choose another.`);
  assert.deepEqual(readdirSync(linkTarget), [], 'the demo wrote through a link at the managed folder');
  pass('a demo in a read-only repository goes to a real demo folder below the approved managed folder; a symbolic link (the managed folder itself included), a folder another user can write or change, a level swapped after the check, or a fallback replaced after its approval is refused; the write test makes nothing');
}

/**
 * The patch a test interpreter applies to the dataset layer: the registered
 * demo stands for a small simulated movie, so inspection, fetch, tracking and
 * the connector's verification of the cached pair all run for real, offline.
 */
const DATASET_PATCH = (moviePath) => String.raw`
import shutil as _shutil
from pathlib import Path as _Path
import mtrack as _mtrack
from mtrack import datasets as _datasets
_SOURCE = _Path(${JSON.stringify(moviePath)})
_original_get_dataset = _datasets.get_dataset
def _get_dataset(dataset_id, registry=None):
    entry = dict(_original_get_dataset(dataset_id, registry))
    entry.pop("calibration", None)
    entry["sha256"] = None
    return entry
def _verify_file(path, entry=None):
    if _Path(path).read_bytes() != _SOURCE.read_bytes():
        raise _datasets.VerificationError(f"{path} is not the test movie", reason="sha256")
def _fetch(dataset_id, dest=None, allow_noncommercial=False, **_ignored):
    out = _Path(dest) / _datasets.get_dataset(dataset_id)["filename"]
    if not out.exists():
        _shutil.copyfile(_SOURCE, out)
    return out
def _load(dataset_id, dest=None, fetch_if_missing=True, allow_noncommercial=False, frame_range=None, quiet=False, **_ignored):
    path = _datasets.local_path(dataset_id, dest)
    _verify_file(path)
    # A file whose bytes verify and that the loader still cannot read: its answer, as for a damaged frame.
    _unreadable = _SOURCE.parent / "answer-on-load"
    if _unreadable.exists():
        raise _mtrack.io.MovieAnswer(_unreadable.read_text(encoding="utf-8"))
    return _mtrack.io.load_movie(str(path), frame_range=frame_range, pixel_size_um=0.26666673777779676, frame_interval_s=10.000061988830566)
_datasets.get_dataset = _get_dataset
_datasets.verify_file = _verify_file
_datasets.fetch = _fetch
_datasets.load = _load
`;

/**
 * A Python that logs each demo step and applies DATASET_PATCH. A `fail-track`
 * file makes tracking fail: an empty one with exit 1, one with text with that
 * text as Python's answer (exit 3).
 */
const WRAPPER = String.raw`
import json, os, sys
real, patch_path, log_path, fail_path = sys.argv[1:5]
argv = sys.argv[5:]
if len(argv) > 6 and argv[:4] == ["-I", "-B", "-u", "-c"]:
    at = 6 + int(argv[5])
    code = argv[at] if at < len(argv) else ""
    if "from mtrack import datasets" in code:
        step = "inspect" if "def load_from" in code else "track" if "mtrack.track(" in code else "fetch"
        with open(log_path, "a", encoding="utf-8") as log:
            log.write(json.dumps({"step": step, "folder": argv[at + 2]}) + "\n")
        if step == "track" and os.path.exists(fail_path):
            with open(fail_path, encoding="utf-8") as fail:
                answer = fail.read()
            if answer:
                sys.stderr.write("warning: first\nerror: " + answer + "\n")
                sys.exit(3)
            sys.exit(1)
        if step == "fetch" and os.path.exists(os.path.join(os.path.dirname(fail_path), "fetch-fails")):
            sys.exit(4)
        if step == "fetch" and os.path.exists(os.path.join(os.path.dirname(fail_path), "fetch-offline")):
            print(json.dumps({"kind": "unavailable", "message": "offline"}))
            sys.exit(0)
        swap_path = os.path.join(os.path.dirname(fail_path), "swap-on-inspect")
        if step == "inspect" and os.path.exists(swap_path):
            # Another folder takes the checked folder's place while the connector waits.
            with open(swap_path, encoding="utf-8") as swap:
                folder = swap.read()
            if folder != argv[at + 2] and os.path.isdir(folder):
                os.rename(folder, folder + ".away")
                os.mkdir(folder, 0o700)
        with open(patch_path, encoding="utf-8") as patch:
            argv[at] = patch.read() + code
os.execv(real, [real] + argv)
`;

/**
 * mt_demo in a repository that refuses writes, as Claude Science shares it,
 * through a server whose stand-ins for the app's sandbox and the system
 * temporary folder are private folders reached through a symbolic link.
 */
export async function testDemoInReadOnlyRepository({ scratch, pass, withProbedClient, realPython, writeExecutable }) {
  const base = join(scratch, 'demo-read-only');
  mkdirSync(base);
  if (!chmodRefuses(base)) {
    process.stdout.write('- testDemoInReadOnlyRepository did not run: chmod does not refuse writes here (root?)\n');
    return;
  }
  const movie = join(base, 'movie.tif');
  const made = spawnSync(realPython, ['-I', '-c', [
    'import sys',
    'sys.path.insert(0, sys.argv[2])',
    'from mtrack import synth',
    'movie, _ = synth.simulate(n_frames=10, height_px=96, width_px=96, n_microtubules=4, seed=3)',
    'synth.write_movie(movie, sys.argv[1])',
  ].join('\n'), movie, PYTHON_SOURCE], { encoding: 'utf8' });
  assert.equal(made.status, 0, made.stderr);
  const patch = join(base, 'patch.py');
  writeFileSync(patch, DATASET_PATCH(movie));
  const wrapper = join(base, 'wrapper.py');
  writeFileSync(wrapper, WRAPPER);
  const log = join(base, 'calls.jsonl');
  const failTrack = join(base, 'fail-track');
  const python = join(base, 'python');
  const quote = value => `'${value.replaceAll("'", "'\\''")}'`;
  writeExecutable(python, `#!/bin/sh\nexec ${[realPython, '-I', wrapper, realPython, patch, log, failTrack].map(quote).join(' ')} "$@"\n`);
  const steps = () => {
    const lines = existsSync(log) ? readFileSync(log, 'utf8').trim().split('\n').filter(Boolean) : [];
    writeFileSync(log, '');
    return lines.map(line => JSON.parse(line));
  };

  /** A repository, and stand-ins for the sandbox and system temporary folder behind a symbolic link. */
  const place = name => {
    const root = join(base, name);
    const standIns = join(root, 'stand-ins');
    mkdirSync(join(standIns, 'sandbox'), { recursive: true });
    mkdirSync(join(standIns, 'temporary'));
    symlinkSync(standIns, join(root, 'stand-ins-link'));
    mkdirSync(join(root, 'repository', 'out'), { recursive: true });
    return {
      repository: join(root, 'repository'),
      legacy: join(root, 'repository', 'out', 'mt-demo'),
      sandbox: join(standIns, 'sandbox'),
      managed: join(standIns, 'sandbox', 'mtrack'),
      probe: [join(root, 'stand-ins-link', 'sandbox'), join(root, 'stand-ins-link', 'temporary')],
    };
  };
  const demo = async (where, maxFrames, environment = {}, datasetId = DATASET) => withProbedClient(
    { MTRACK_PYTHON: python, MTRACK_PYTHONPATH: PYTHON_SOURCE, MTRACK_ROOT: where.repository, ...environment },
    where.probe,
    client => client.callTool(
      { name: 'mt_demo', arguments: { dataset_id: datasetId, max_frames: maxFrames, timeout_ms: 600_000 } },
      undefined,
      { timeout: 600_000 },
    ),
  );
  const locked = [];
  const lock = (...folders) => { for (const folder of folders) { chmodSync(folder, 0o555); locked.push(folder); } };
  const ready = (reply, label) => {
    assert.notEqual(reply.isError, true, `${label}: ${JSON.stringify(reply.content).slice(-1500)}`);
    assert.equal(reply.structuredContent.status, 'ready', label);
    return reply.structuredContent;
  };

  try {
    // A writable repository: the demo is fetched, tracked and kept in out/mt-demo,
    // and no managed folder is made.
    const first = place('first');
    steps();
    const fresh = ready(await demo(first, 8), 'writable repository');
    assert.deepEqual(fresh.cache, { movie: 'downloaded', result: 'computed' });
    const legacy = realpathSync(first.legacy);
    assert.equal(fresh.cacheDirectory, legacy);
    assert(fresh.outputPath.startsWith(join(legacy, 'results')), fresh.outputPath);
    assert.deepEqual(steps().map(step => step.step), ['inspect', 'fetch', 'track']);
    assert.equal(existsSync(join(first.repository, 'out', 'mtrack-results')), false, 'a writable repository made out/mtrack-results');
    assert.deepEqual(readdirSync(first.sandbox), [], 'a writable repository wrote to the sandbox');
    const slugFolder = join(legacy, 'results', readdirSync(join(legacy, 'results'))[0]);

    // The app shares the repository read-only. The complete demo there is used
    // as it is: same files, no fetch, no tracking, nothing written anywhere.
    lock(slugFolder, join(legacy, 'results'), join(legacy, 'data'), legacy, join(first.repository, 'out'), first.repository);
    const reused = ready(await demo(first, 8), 'complete earlier demo');
    assert.deepEqual(reused.cache, { movie: 'verified-hit', result: 'verified-hit' });
    assert.equal(reused.outputPath, fresh.outputPath);
    assert.equal(reused.viewerBundlePath, fresh.viewerBundlePath);
    assert.deepEqual(steps().map(step => step.step), ['inspect']);
    assert.deepEqual(readdirSync(first.sandbox), [], 'reusing a complete demo wrote to the sandbox');
    assert.doesNotMatch(JSON.stringify(reused.notes), /Results are in/u);

    // Another frame count: the movie is read where it is and the new result goes
    // to the managed folder, which the reply names.
    const managedDemo = join(first.managed, 'demo');
    const computed = await demo(first, 7);
    const moved = ready(computed, 'earlier movie, new result');
    assert.deepEqual(moved.cache, { movie: 'verified-hit', result: 'computed' });
    assert.equal(moved.cacheDirectory, managedDemo);
    assert(moved.outputPath.startsWith(join(managedDemo, 'results')), moved.outputPath);
    assert(moved.moviePath.startsWith(join(legacy, 'data')), moved.moviePath);
    assert.deepEqual(steps().map(step => [step.step, step.folder]), [
      ['inspect', join(legacy, 'data')],
      ['track', join(legacy, 'data')],
    ]);
    assert(computed.content[0].text.includes(`Results are in ${first.managed}:`), computed.content[0].text);

    // A second call finds that result.
    const again = ready(await demo(first, 7), 'result in the managed folder');
    assert.deepEqual(again.cache, { movie: 'verified-hit', result: 'verified-hit' });
    assert.equal(again.outputPath, moved.outputPath);
    assert.deepEqual(steps().map(step => step.step), ['inspect']);

    // A replacement that fails leaves both earlier demos usable.
    writeFileSync(failTrack, '');
    const failed = await demo(first, 6);
    assert.equal(failed.isError, true, JSON.stringify(failed.content).slice(0, 600));
    assert.equal(failed.structuredContent.status, 'failed');
    assert.match(failed.content[0].text, /Tracking exited with code 1/u);
    steps();
    // Python's answer from the tracking step is the whole reply.
    const answer = 'Choose one with series.\n  0 "name --series 7"\n  error: this line belongs to the answer\npip install --upgrade "nd2>=0.12"';
    writeFileSync(failTrack, answer);
    const answered = await demo(first, 6);
    assert.equal(answered.isError, true);
    assert.equal(answered.content[0].text, answer);
    assert.deepEqual(steps().map(step => step.step), ['inspect', 'track']);
    assert.equal(ready(await demo(first, 8), 'earlier demo after a failure').outputPath, fresh.outputPath);
    assert.equal(ready(await demo(first, 7), 'managed demo after a failure').outputPath, moved.outputPath);
    assert.deepEqual(steps().map(step => step.step), ['inspect', 'inspect']);
    unlinkSync(failTrack);

    // No earlier demo at all: the movie is fetched into the managed folder.
    const second = place('second');
    lock(join(second.repository, 'out'), second.repository);
    const fetched = ready(await demo(second, 8), 'no earlier demo');
    const secondDemo = join(second.managed, 'demo');
    assert.deepEqual(fetched.cache, { movie: 'downloaded', result: 'computed' });
    assert(fetched.moviePath.startsWith(join(secondDemo, 'data')), fetched.moviePath);
    assert.deepEqual(steps().map(step => [step.step, step.folder]), [
      ['inspect', join(second.legacy, 'data')],
      ['inspect', join(secondDemo, 'data')],
      ['fetch', join(secondDemo, 'data')],
      ['track', join(secondDemo, 'data')],
    ]);
    assert.equal(existsSync(second.legacy), false);

    // A movie fetched in a terminal into the repository's data folder (mtrack's own
    // data folder; MTRACK_DATA_DIR names it here) is read there, and its result
    // goes to the managed folder.
    const fourth = place('fourth');
    const dataFolder = join(fourth.repository, 'data');
    mkdirSync(dataFolder);
    writeFileSync(join(dataFolder, 'eb3_timelapse.tif'), readFileSync(movie));
    lock(dataFolder, join(fourth.repository, 'out'), fourth.repository);
    steps();
    const fetchedEarlier = ready(await demo(fourth, 8, { MTRACK_DATA_DIR: dataFolder }), 'movie in the data folder');
    const fourthDemo = join(fourth.managed, 'demo');
    assert.deepEqual(fetchedEarlier.cache, { movie: 'verified-hit', result: 'computed' });
    assert(fetchedEarlier.moviePath.startsWith(realpathSync(dataFolder)), fetchedEarlier.moviePath);
    assert(fetchedEarlier.outputPath.startsWith(join(fourthDemo, 'results')), fetchedEarlier.outputPath);
    assert.deepEqual(steps().map(step => [step.step, step.folder]), [
      ['inspect', join(fourth.legacy, 'data')],
      ['track', realpathSync(dataFolder)],
    ]);

    // A symbolic link planted in the managed folder is refused before anything is written through it.
    const third = place('third');
    const outside = join(base, 'third', 'outside');
    mkdirSync(outside);
    mkdirSync(join(third.managed, 'demo'), { recursive: true, mode: 0o700 });
    chmodSync(third.managed, 0o700);
    symlinkSync(outside, join(third.managed, 'demo', 'data'));
    lock(join(third.repository, 'out'), third.repository);
    const refused = await demo(third, 8);
    assert.equal(refused.isError, true);
    assert.match(refused.content[0].text, /demo\/data is not safe to use; set MTRACK_DATA_HOME to choose another\./u);
    assert.deepEqual(readdirSync(outside), []);
    assert.deepEqual(steps().map(step => [step.step, step.folder]), [['inspect', join(third.legacy, 'data')]]);

    // A licence refusal comes before anything is made in the managed folder.
    const licensed = place('licensed');
    lock(join(licensed.repository, 'out'), licensed.repository);
    const optIn = await demo(licensed, 8, {}, 'ssbd-11740-venus-eb1');
    assert.equal(optIn.isError, true);
    assert.match(optIn.content[0].text, /^mt_demo refuses 'ssbd-11740-venus-eb1' without the explicit local-use opt-in/u);
    assert.deepEqual(readdirSync(licensed.sandbox), [], 'a licence refusal made folders');
    assert.deepEqual(steps().map(step => step.step), ['inspect']);

    // A folder swapped while the connector waits for an inspection is refused before it is used.
    const fifth = place('fifth');
    lock(join(fifth.repository, 'out'), fifth.repository);
    const swappedFolder = join(fifth.managed, 'demo', 'results', basename(slugFolder));
    writeFileSync(join(base, 'swap-on-inspect'), swappedFolder);
    try {
      const swapped = await demo(fifth, 8);
      assert.equal(swapped.isError, true, JSON.stringify(swapped.content).slice(0, 600));
      assert.equal(swapped.content[0].text.split('\n')[0],
        `The results folder ${swappedFolder} is not safe to use; set MTRACK_DATA_HOME to choose another.`);
      assert.deepEqual(steps().map(step => step.step), ['inspect', 'inspect'], 'a swapped folder was fetched into or tracked into');
      assert.deepEqual(readdirSync(swappedFolder), []);
    } finally {
      unlinkSync(join(base, 'swap-on-inspect'));
    }

    // A fetch that fails leaves nothing in the managed folder, and the next call fetches and tracks.
    const failedFetch = place('failed-fetch');
    lock(join(failedFetch.repository, 'out'), failedFetch.repository);
    writeFileSync(join(base, 'fetch-fails'), '');
    try {
      const broken = await demo(failedFetch, 8);
      assert.equal(broken.isError, true);
      assert.match(broken.content[0].text, /The dataset fetch process exited with code 4/u);
    } finally {
      unlinkSync(join(base, 'fetch-fails'));
    }
    assert.deepEqual(readdirSync(join(failedFetch.managed, 'demo', 'data')), [], 'a failed fetch left a file');
    steps();
    const recovered = ready(await demo(failedFetch, 8), 'after a failed fetch');
    assert.deepEqual(recovered.cache, { movie: 'downloaded', result: 'computed' });
    assert.deepEqual(steps().map(step => step.step), ['inspect', 'inspect', 'fetch', 'track']);

    // A cached movie that verifies but cannot be read gives the loader's answer: a bad cache,
    // named and left as it is, never a traceback.
    const unreadable = place('unreadable');
    ready(await demo(unreadable, 8), 'writable repository before the movie is damaged');
    const cachedMovie = join(realpathSync(unreadable.legacy), 'data', 'eb3_timelapse.tif');
    const cachedBytes = readFileSync(cachedMovie);
    writeFileSync(join(base, 'answer-on-load'), 'eb3_timelapse.tif: frame 3 cannot be read.');
    try {
      steps();
      const damaged = await demo(unreadable, 8);
      const text = damaged.content[0].text;
      assert.equal(damaged.isError, true, text.slice(0, 600));
      assert.equal(damaged.structuredContent.cache.movie, 'invalid', text.slice(0, 600));
      assert(text.includes(`The cached movie ${cachedMovie} failed verification, so mt_demo will not track it, and it leaves the file as it is.`), text.slice(0, 900));
      assert(text.includes('Verification said: eb3_timelapse.tif: frame 3 cannot be read.'), text.slice(0, 900));
      // The fetch leaves the file too, and the reply gives the command that replaces it.
      assert(text.includes('Nothing was downloaded or tracked: the fetch left the file already in the cache as it is. Python said: eb3_timelapse.tif: frame 3 cannot be read.'), text.slice(-900));
      assert.match(damaged.structuredContent.fetchCommand ?? '', /--force/u, text.slice(-900));
      assert(text.includes(damaged.structuredContent.fetchCommand), text.slice(-900));
      assert.doesNotMatch(text, /Traceback|MovieAnswer/u);
      assert.deepEqual(readFileSync(cachedMovie), cachedBytes, 'the damaged movie was replaced');
      assert.equal(steps()[0].step, 'inspect');
    } finally {
      unlinkSync(join(base, 'answer-on-load'));
    }
    steps();

    // Offline, the command to fetch in a terminal writes to mtrack's own data folder,
    // which a restart does not empty and mt_demo reads, as the quickstart says.
    const offline = place('offline');
    lock(join(offline.repository, 'out'), offline.repository);
    writeFileSync(join(base, 'fetch-offline'), '');
    try {
      const unavailable = await demo(offline, 8);
      assert.equal(unavailable.structuredContent.status, 'offline', JSON.stringify(unavailable.content).slice(0, 600));
      const exact = reply => { const lines = reply.content[0].text.split('\n'); return lines[lines.indexOf('Exact command:') + 1]; };
      const command = exact(unavailable);
      assert(command.includes("'mtrack.datasets' 'fetch' 'zenodo-4501412-eb3-timelapse'"), unavailable.content[0].text);
      assert(!command.includes('MTRACK_DATA_DIR='), command);
      const configured = await demo(offline, 8, { MTRACK_DATA_DIR: join(base, 'offline', 'data-folder') });
      assert(exact(configured).includes(`MTRACK_DATA_DIR='${join(base, 'offline', 'data-folder')}' `), exact(configured));
    } finally {
      unlinkSync(join(base, 'fetch-offline'));
    }
    steps();

    // out/mt-demo refuses writes and out/mtrack-results takes them but another user
    // may write it too: the demo is refused rather than kept where a folder could be swapped.
    const sharedResults = place('shared-results');
    const groupResults = join(sharedResults.repository, 'out', 'mtrack-results');
    mkdirSync(sharedResults.legacy);
    mkdirSync(groupResults);
    chmodSync(groupResults, 0o775);
    lock(sharedResults.legacy);
    const unsafe = await demo(sharedResults, 8);
    assert.equal(unsafe.isError, true);
    assert.equal(unsafe.content[0].text, `The results folder ${groupResults} is not safe to use; set MTRACK_DATA_HOME to choose another.`);
    assert.deepEqual(readdirSync(groupResults), []);
    assert.deepEqual(readdirSync(sharedResults.sandbox), []);
    steps();

    // A complete earlier demo whose movie was fetched into mtrack's data folder, with
    // no out/mt-demo/data, is found and used as it is.
    const sixth = place('sixth');
    const sixthData = join(sixth.repository, 'data');
    mkdirSync(sixthData);
    writeFileSync(join(sixthData, 'eb3_timelapse.tif'), readFileSync(movie));
    const earlierRun = ready(await demo(sixth, 8, { MTRACK_DATA_DIR: sixthData }), 'writable run, movie in the data folder');
    rmdirSync(join(sixth.legacy, 'data'));
    lock(sixthData, ...readdirSync(join(sixth.legacy, 'results')).map(name => join(sixth.legacy, 'results', name)),
      join(sixth.legacy, 'results'), sixth.legacy, join(sixth.repository, 'out'), sixth.repository);
    steps();
    const reusedFromData = ready(await demo(sixth, 8, { MTRACK_DATA_DIR: sixthData }), 'complete demo, movie in the data folder');
    assert.deepEqual(reusedFromData.cache, { movie: 'verified-hit', result: 'verified-hit' });
    assert.equal(reusedFromData.outputPath, earlierRun.outputPath);
    assert.deepEqual(steps().map(step => step.step), ['inspect']);
    assert.deepEqual(readdirSync(sixth.sandbox), []);

    // In a read-only checkout, an out/mt-demo that leads outside the checkout is not read.
    const seventh = place('seventh');
    const elsewhere = join(base, 'seventh', 'elsewhere');
    mkdirSync(join(elsewhere, 'data'), { recursive: true });
    symlinkSync(elsewhere, seventh.legacy);
    lock(join(elsewhere, 'data'), elsewhere, join(seventh.repository, 'out'), seventh.repository);
    const linked = await demo(seventh, 8);
    assert.equal(linked.isError, true);
    assert.equal(linked.content[0].text.split('\n')[0],
      `${seventh.legacy} leads outside the checkout, to ${elsewhere}. Remove the link, or set MTRACK_DEMO_CACHE to the folder you mean.`);
    assert.deepEqual(steps(), []);
    assert.deepEqual(readdirSync(seventh.sandbox), []);

    // A writable repository gives the licence refusal first too, whether
    // out/mt-demo/results is absent or a file, and neither the refusal nor the
    // write test makes a folder.
    const writable = place('writable');
    const absentReply = await demo(writable, 8, {}, 'ssbd-11740-venus-eb1');
    assert.match(absentReply.content[0].text, /^mt_demo refuses 'ssbd-11740-venus-eb1' without the explicit local-use opt-in/u);
    assert.equal(existsSync(writable.legacy), false, 'a licence refusal made out/mt-demo');
    mkdirSync(writable.legacy);
    writeFileSync(join(writable.legacy, 'results'), '');
    const fileReply = await demo(writable, 8, {}, 'ssbd-11740-venus-eb1');
    assert.equal(fileReply.content[0].text, absentReply.content[0].text);
    assert.deepEqual(readdirSync(writable.legacy), ['results'], 'a licence refusal made out/mt-demo/data');
    assert.deepEqual(readdirSync(writable.sandbox), []);
    // A configured demo folder is refused the same way, with nothing made.
    const configuredCache = join(base, 'configured-cache');
    const configuredReply = await demo(writable, 8, { MTRACK_DEMO_CACHE: configuredCache }, 'ssbd-11740-venus-eb1');
    assert.equal(configuredReply.content[0].text, absentReply.content[0].text);
    assert.equal(existsSync(configuredCache), false, 'a licence refusal made the configured demo folder');
    steps();
  } finally {
    for (const folder of locked.reverse()) chmodSync(folder, 0o755);
  }
  pass('mt_demo in a read-only repository reuses a complete earlier demo with no write, reads an earlier movie in place, keeps new results in the managed folder, survives a failed replacement, refuses a folder swapped or writable by others; every route refuses a licence before a write test or a folder');
}

/**
 * In a repository that refuses writes, Python's answer (exit status 3) is the
 * whole reply: the line that says where results went waits for the next reply.
 */
export async function testAnswerInReadOnlyRepository({ scratch, pass, withProbedClient, writeExecutable }) {
  const base = join(scratch, 'answer-read-only');
  mkdirSync(base);
  if (!chmodRefuses(base)) {
    process.stdout.write('- testAnswerInReadOnlyRepository did not run: chmod does not refuse writes here (root?)\n');
    return;
  }
  const answer = 'cell.nd2 holds 2 images. Choose one with series:\n  0  "a"\n  1  "b"';
  const exitFile = join(base, 'exit');
  const python = join(base, 'python');
  writeExecutable(python, `#!${process.execPath}
process.stderr.write(${JSON.stringify(`error: ${answer}\n`)});
process.exit(Number(require('node:fs').readFileSync(${JSON.stringify(exitFile)}, 'utf8')));
`);
  const repository = join(base, 'repository');
  mkdirSync(join(repository, 'out'), { recursive: true });
  const standIns = [join(base, 'sandbox'), join(base, 'temporary')];
  for (const folder of standIns) mkdirSync(folder);
  const movie = join(base, 'cell.nd2');
  writeFileSync(movie, Buffer.alloc(64, 1));
  chmodSync(join(repository, 'out'), 0o555);
  chmodSync(repository, 0o555);
  try {
    await withProbedClient({ MTRACK_PYTHON: python, MTRACK_PYTHONPATH: PYTHON_SOURCE, MTRACK_ROOT: repository }, standIns, async client => {
      writeFileSync(exitFile, '3');
      const first = await client.callTool({ name: 'mt_track', arguments: { movie_path: movie } });
      assert.equal(first.isError, true);
      assert.equal(first.content[0].text, answer);
      writeFileSync(exitFile, '2');
      const second = await client.callTool({ name: 'mt_track', arguments: { movie_path: movie } });
      assert.match(second.content[0].text, new RegExp(`Results are in ${join(base, 'sandbox', 'mtrack')}:`, 'u'), second.content[0].text);
    });
  } finally {
    chmodSync(repository, 0o755);
    chmodSync(join(repository, 'out'), 0o755);
  }
  pass('in a read-only repository the answer is the whole reply, and the results line comes with the next reply');
}
