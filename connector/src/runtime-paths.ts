import {
  accessSync,
  chmodSync,
  existsSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  realpathSync,
  rmdirSync,
  statSync,
} from 'node:fs';
import { constants, type Stats } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, isAbsolute, join, normalize } from 'node:path';

import { MTRACK_LIMITS } from './limits.js';

/**
 * Writable storage for selected demo movies and verified outputs.
 *
 * Native plugins are commonly installed under a read-only root, so mutable
 * state must never be inferred from the server bundle's location when the host
 * supplies its plugin-data directory.
 */
export function resolveDemoCacheRoot(
  repositoryRoot: string,
  environment: NodeJS.ProcessEnv = process.env,
): string {
  const explicitlyConfigured = environment['MTRACK_DEMO_CACHE']?.trim();
  const dataHome = environment['MTRACK_DATA_HOME']?.trim();
  const requested = explicitlyConfigured
    || (dataHome ? join(dataHome, 'demo') : join(repositoryRoot, 'out', 'mt-demo'));
  const source = explicitlyConfigured ? 'MTRACK_DEMO_CACHE' : dataHome ? 'MTRACK_DATA_HOME' : 'repository fallback';
  if (!isAbsolute(requested)) {
    throw new Error(`${source} must resolve to an absolute path; received ${JSON.stringify(requested)}.`);
  }
  if (requested.includes('\0') || requested.length > MTRACK_LIMITS.maxPathChars) {
    throw new Error(`The demo cache path from ${source} is invalid.`);
  }
  return normalize(requested);
}

/**
 * Whether the demo cache's folder is the owner's choice: MTRACK_DEMO_CACHE,
 * MTRACK_DATA_HOME or MTRACK_OUTPUT_ROOTS is set. mt_demo then uses it as set
 * and never moves to another folder.
 */
export function demoCacheConfigured(environment: NodeJS.ProcessEnv = process.env): boolean {
  return Boolean(environment['MTRACK_DEMO_CACHE']?.trim() || environment['MTRACK_DATA_HOME']?.trim())
    || environment['MTRACK_OUTPUT_ROOTS'] !== undefined;
}

/**
 * Connector-managed analysis output root.
 *
 * A caller that omits an output filename gets a private, unpredictable
 * subdirectory here instead of a guessed path beside the input movie. The
 * latter is frequently outside the connector's write grant in Claude Science.
 */
export function resolveAnalysisRoot(
  repositoryRoot: string,
  environment: NodeJS.ProcessEnv = process.env,
): string {
  const dataHome = environment['MTRACK_DATA_HOME']?.trim();
  const requested = dataHome
    ? join(dataHome, 'results')
    : join(repositoryRoot, 'out', 'mtrack-results');
  const source = dataHome ? 'MTRACK_DATA_HOME' : 'repository fallback';
  if (!isAbsolute(requested)) {
    throw new Error(
      `${source} must resolve to an absolute analysis path; received ${JSON.stringify(requested)}.`,
    );
  }
  if (requested.includes('\0') || requested.length > MTRACK_LIMITS.maxPathChars) {
    throw new Error(`The analysis output path from ${source} is invalid.`);
  }
  return normalize(requested);
}

/**
 * The scratch folder of Claude Science's sandbox. The app shares every granted
 * folder read-only, connectors included, but lets a connector write here and
 * the assistant read it.
 */
export const APP_SANDBOX_FOLDER = '/tmp/operon-sandbox';

/** The errors a refused write gives: the app's sandbox, file permissions, a read-only disk. */
const REFUSED_WRITE = new Set(['EPERM', 'EACCES', 'EROFS']);

export interface AnalysisRootChoice {
  /** The folder managed results go to. */
  path: string;
  /** The repository folder mtrack could not write, when `path` is the fallback. */
  refused?: string;
  /** The canonical name of the fallback folder privateFolder approved. */
  approved?: string;
}

/** Test seams: what refuses a write, and the two fallback folders. */
export interface WriteProbe {
  access?: (path: string, mode: number) => void;
  sandboxFolder?: string;
  /** How a fallback folder's parent and the folders above it are read (lstat); tests stand in another owner or group. */
  parentStat?: (path: string) => FolderStat;
  temporaryFolder?: string;
  /** The write test's two steps; tests stand in a share that passes the permission check and refuses the write. */
  writeTest?: WriteTestSteps;
}

function writable(path: string, access: NonNullable<WriteProbe['access']>, create: boolean, steps?: WriteTestSteps): boolean {
  try {
    if (create) mkdirSync(path, { recursive: true, mode: 0o700 });
    access(path, constants.W_OK | constants.X_OK);
  } catch (error) {
    if (REFUSED_WRITE.has((error as NodeJS.ErrnoException).code ?? '')) return false;
    throw error;
  }
  // A folder the app shares read-only passes the permission check and still refuses the write.
  return !refusesWrites(path, steps);
}

type FolderStat = Pick<Stats, 'isDirectory' | 'isSymbolicLink' | 'uid' | 'mode'> & Partial<Pick<Stats, 'gid'>>;

/**
 * Whether no other user can rename or replace an entry below `folder`, a
 * canonical path: no folder from it up to the root lets other users write,
 * unless sticky (as /tmp is). A folder its group may write passes when that
 * group is this user's own primary group, as a umask of 002 makes folders.
 * The owner of a folder above is not checked: containers and network homes
 * have folders above owned by other ids.
 */
export function trustedAncestors(folder: string, stat: (path: string) => FolderStat = lstatSync): boolean {
  const gid = process.getgid?.();
  for (let current = folder; ; current = dirname(current)) {
    const entry = stat(current);
    if (!entry.isDirectory() || entry.isSymbolicLink()) return false;
    const sticky = (entry.mode & 0o1000) !== 0;
    const groupWrites = (entry.mode & 0o020) !== 0 && !(gid !== undefined && entry.gid === gid);
    if (!sticky && ((entry.mode & 0o002) !== 0 || groupWrites)) return false;
    if (dirname(current) === current) return true;
  }
}

/**
 * A fallback folder no other user can have prepared: created 0700 when absent,
 * then accepted only as a real folder (not a symlink), owned by this user, that
 * no group or other user may open. Its name is fixed, so stored results are
 * found again across calls and restarts.
 */
function privateFolder(path: string, parentStat: NonNullable<WriteProbe['parentStat']>): boolean {
  // Whoever can write the parent, or any folder above it, could swap the folder
  // after this check.
  const parent = parentStat(dirname(path));
  const uid = process.getuid?.();
  if (!parent.isDirectory() || parent.isSymbolicLink() || !trustedAncestors(realpathSync(dirname(path)), parentStat)) {
    return false;
  }
  try {
    mkdirSync(path, { mode: 0o700 });
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'EEXIST') return false;
  }
  const entry = lstatSync(path);
  return entry.isDirectory() && !entry.isSymbolicLink()
    && (uid === undefined || entry.uid === uid) && (entry.mode & 0o077) === 0;
}

/**
 * The canonical name of a folder, or the name as given when it cannot be
 * resolved. The system temporary folder can itself be a link (/tmp on macOS);
 * the fallback's checks then run on the folder it names, and the managed
 * folder below it is still checked without following it.
 */
function canonicalFolder(path: string): string {
  try {
    return realpathSync(path);
  } catch {
    return path;
  }
}

/**
 * Where managed results go. MTRACK_DATA_HOME decides when it is set, and
 * MTRACK_OUTPUT_ROOTS keeps the repository folder its checks expect. Otherwise
 * the repository's out/mtrack-results, unless that folder cannot be written:
 * then the app's sandbox folder when it exists and is writable, else the
 * system temporary folder, each only when privateFolder accepts it and it takes
 * writes. The connector chooses rather than the launcher, so
 * every host and every way of starting the server gets the same folder, and
 * the reply can say where results went.
 */
export function chooseAnalysisRoot(
  repositoryRoot: string,
  environment: NodeJS.ProcessEnv = process.env,
  probe: WriteProbe = {},
): AnalysisRootChoice {
  const path = resolveAnalysisRoot(repositoryRoot, environment);
  // A folder the owner named, or output folders the owner limited, are kept as set.
  if (environment['MTRACK_DATA_HOME']?.trim() || environment['MTRACK_OUTPUT_ROOTS'] !== undefined) return { path };
  const access = probe.access ?? accessSync;
  if (writable(path, access, true, probe.writeTest)) return { path };
  const sandbox = probe.sandboxFolder ?? APP_SANDBOX_FOLDER;
  const candidates = [
    ...(existsSync(sandbox) && writable(sandbox, access, false, probe.writeTest) ? [join(sandbox, 'mtrack')] : []),
    join(canonicalFolder(probe.temporaryFolder ?? tmpdir()), 'mtrack-results'),
  ];
  const parentStat = probe.parentStat ?? lstatSync;
  // A private folder that refuses writes (mode 0500, say) is passed over for the next one.
  const fallback = candidates.find(candidate => privateFolder(candidate, parentStat)
    && writable(candidate, access, false, probe.writeTest));
  if (fallback === undefined) throw notSafe(candidates.at(-1)!);
  const approved = realpathSync(fallback);
  const entry = lstatSync(approved);
  const choice: AnalysisRootChoice = { path: normalize(fallback), refused: path, approved };
  approvedIdentity.set(choice, { dev: entry.dev, ino: entry.ino });
  return choice;
}

/**
 * The device and inode of the fallback folder each choice approved. A folder
 * made later at the same path is not the folder privateFolder checked.
 */
const approvedIdentity = new WeakMap<AnalysisRootChoice, { dev: number; ino: number }>();

/**
 * The canonical name of the managed folder `choice` names, created when
 * absent. A fallback folder must still be the folder privateFolder approved:
 * the same canonical name, device and inode.
 */
export function approvedRoot(choice: AnalysisRootChoice): string {
  mkdirSync(choice.path, { recursive: true, mode: 0o700 });
  const root = realpathSync(choice.path);
  if (choice.approved === undefined) return root;
  const identity = approvedIdentity.get(choice);
  const entry = lstatSync(root);
  if (root !== choice.approved || identity === undefined || !entry.isDirectory()
    || entry.dev !== identity.dev || entry.ino !== identity.ino) throw notSafe(choice.path);
  return root;
}

/** The two steps of the write test; tests stand in a removal that fails. */
export interface WriteTestSteps {
  makeEntry?: (prefix: string) => string;
  removeEntry?: (path: string) => void;
}

/**
 * Whether a write below `target` is refused, as every folder the app shares
 * refuses one. The deepest folder that exists on the path gets an empty entry,
 * removed at once, and nothing else is made: a share the app mounts read-only
 * can pass a permission check and still refuse the write. Only a refused write
 * answers true. A file where a folder belongs, or any other failure, answers
 * false, so the caller's own steps meet it as they would without the test.
 */
export function refusesWrites(target: string, steps: WriteTestSteps = {}): boolean {
  let folder = target;
  for (;;) {
    let entry: Stats | undefined;
    try {
      entry = statSync(folder);
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code ?? '';
      if (REFUSED_WRITE.has(code)) return true;
      if (code !== 'ENOENT' && code !== 'ENOTDIR') return false;
    }
    if (entry !== undefined) {
      if (!entry.isDirectory()) return false;
      break;
    }
    if (dirname(folder) === folder) return false;
    folder = dirname(folder);
  }
  let made: string;
  try {
    made = (steps.makeEntry ?? mkdtempSync)(join(folder, '.mtrack-write-check-'));
  } catch (error) {
    return REFUSED_WRITE.has((error as NodeJS.ErrnoException).code ?? '');
  }
  try {
    (steps.removeEntry ?? rmdirSync)(made);
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code ?? 'an error';
    throw new Error(`mtrack could not remove its write test, the empty folder ${made} (${code}). Remove it, then call again.`);
  }
  return false;
}

/** mt_demo's folder in the managed results folder, held to the folders that were checked. */
export interface ManagedDemoFolder {
  /** The `demo` folder. */
  folder: string;
  /** Throws notSafe when the managed folder or a level below it is no longer the folder that was checked. */
  unchanged: () => void;
}

/**
 * mt_demo's folder in the managed results folder `choice` names: `demo`, with
 * `data` and `results/<slug>` below it. The managed folder must be a real
 * folder owned by this user that no other user can write, below folders no
 * other user can change; each level is created 0700 and must be a real folder
 * owned by this user that no other user can open, with the canonical name
 * expected. A symbolic link at any level, or a folder
 * another user could swap, cannot send a download or a result elsewhere.
 * `unchanged` checks the same folders again at each use.
 */
export function managedDemoFolder(choice: AnalysisRootChoice, slug: string): ManagedDemoFolder {
  // The managed folder itself is read before any link is followed: a link there would send the demo to its target.
  if (lstatSync(choice.path, { throwIfNoEntry: false })?.isSymbolicLink()) throw notSafe(choice.path);
  const root = approvedRoot(choice);
  const uid = process.getuid?.();
  // The managed folder may be readable by others (a repository's out/mtrack-results often is); each level below it is private.
  const own = (entry: Stats, others: number): boolean => entry.isDirectory() && !entry.isSymbolicLink()
    && (uid === undefined || entry.uid === uid) && (entry.mode & others) === 0;
  const rootEntry = lstatSync(root);
  if (!own(rootEntry, 0o022) || !trustedAncestors(dirname(root))) throw notSafe(choice.path);
  const checked: Array<{ folder: string; dev: number; ino: number }> = [{ folder: root, dev: rootEntry.dev, ino: rootEntry.ino }];
  for (const parts of [['demo'], ['demo', 'data'], ['demo', 'results'], ['demo', 'results', slug]]) {
    const folder = join(root, ...parts);
    try {
      mkdirSync(folder, { mode: 0o700 });
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error;
    }
    const entry = lstatSync(folder);
    if (!own(entry, 0o077) || realpathSync(folder) !== folder) throw notSafe(folder);
    checked.push({ folder, dev: entry.dev, ino: entry.ino });
  }
  return {
    folder: join(root, 'demo'),
    unchanged: () => {
      for (const [index, { folder, dev, ino }] of checked.entries()) {
        const entry = lstatSync(folder, { throwIfNoEntry: false });
        if (entry === undefined || !own(entry, index === 0 ? 0o022 : 0o077) || entry.dev !== dev || entry.ino !== ino) {
          throw notSafe(folder);
        }
      }
    },
  };
}

/** The refusal when no fallback folder passes privateFolder, or the approved one changed. */
export function notSafe(folder: string): Error {
  return new Error(`The results folder ${folder} is not safe to use; set MTRACK_DATA_HOME to choose another.`);
}

/** The line a reply gives the first time results go to the fallback folder. */
export function resultsFolderLine(choice: AnalysisRootChoice): string | undefined {
  if (choice.refused === undefined) return undefined;
  // The canonical name, as the reply's file list prints it (/private/tmp on macOS).
  let folder = choice.path;
  try { folder = realpathSync(folder); } catch { /* Not created yet. */ }
  return `Results are in ${folder}: the app does not let mtrack write to ${dirname(choice.refused)}.`;
}

/** The first line of a reply's list, as the reply budget finds it (scripts/lib/reply-budget.mjs). */
const LIST_START = /^\s*(?:Files|Wrote|Files written)\b|^- /u;

/**
 * The reply with `line` added: last above its list of files when the words
 * above the list stay within `limit`, otherwise after the list, where a
 * reader still finds it beside the paths it explains.
 */
export function withResultsLine(text: string, line: string, limit = 60): string {
  const lines = text.split('\n');
  const listAt = lines.findIndex(entry => LIST_START.test(entry));
  const above = listAt < 0 ? lines : lines.slice(0, listAt);
  const words = (part: string) => part.split(/\s+/u).filter(Boolean).length;
  if (listAt >= 0 && words(above.join('\n')) + words(line) <= limit) {
    let at = listAt;
    while (at > 0 && lines[at - 1]!.trim() === '') at -= 1;
    lines.splice(at, 0, line);
    return lines.join('\n');
  }
  return `${text.replace(/\s+$/u, '')}\n\n${line}`;
}

/**
 * Create one private run directory after verifying the configured root.
 *
 * Resolve the parent folder before checking it and creating a run directory.
 * Symlinked folders are common on macOS and name ordinary canonical folders.
 */
export function createManagedRunDirectory(
  repositoryRoot: string,
  kind: RunKind,
  environment: NodeJS.ProcessEnv = process.env,
  probe: WriteProbe = {},
): string {
  return createRunDirectory(chooseAnalysisRoot(repositoryRoot, environment, probe), kind);
}

export type RunKind = 'track' | 'kymograph' | 'synth' | 'regions' | 'gallery' | 'table' | 'compare' | 'viewer' | 'look' | 'marks';

/** One private run directory below the root chooseAnalysisRoot gave. */
export function createRunDirectory(choice: AnalysisRootChoice, kind: RunKind): string {
  const root = approvedRoot(choice);
  const leaf = lstatSync(root);
  if (!leaf.isDirectory()) {
    throw new Error(`The connector-managed analysis root is not a directory: ${root}.`);
  }
  accessSync(root, constants.R_OK | constants.W_OK | constants.X_OK);
  if (root.length > MTRACK_LIMITS.maxPathChars - 80) {
    throw new Error('The connector-managed analysis root is too long to hold a run directory.');
  }
  const directory = mkdtempSync(join(root, `${kind}-`));
  chmodSync(directory, 0o700);
  return directory;
}
