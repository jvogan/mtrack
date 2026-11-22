/**
 * mt_regions: rates by part of the image, where comets disappear, and the picture.
 *
 * Python (`mtrack.regions`, `mtrack.events`) computes every number and writes
 * the sentences; this module adds the inputs that name parts of the image, the
 * argv that passes them, the reply's first lines, and the picture as an image
 * the assistant can look at. Nothing here computes a rate.
 */

import { statSync } from 'node:fs';
import { dirname, join } from 'node:path';

import { z } from 'zod';

import { mtrackRegionsResultSchema } from './contracts.js';
import { MTRACK_LIMITS } from './limits.js';
import { buildPythonModuleArgv, buildRegionsArgv } from './python.js';

/** The parts of the image `mtrack regions --part` names, in Python's spelling. */
export const REGION_PART_NAMES = [
  'left', 'right', 'top', 'bottom',
  'upper left', 'upper right', 'lower left', 'lower right', 'centre',
  'cell body', 'near the cell body', 'middle of the processes', 'far from the cell body',
] as const;

const polygonSchema = z.object({
  name: z.string().trim().min(1).max(80)
    .refine(value => !/[\u0000-\u001f\u007f]/u.test(value), { message: 'name must be one line of printable text' })
    .optional()
    .describe('Its name in the reply and on the picture.'),
  vertices_yx: z.array(z.tuple([z.number().finite(), z.number().finite()])).min(3).max(500)
    .describe('Corners as [y, x] pixels of the tracked movie, y down from the top.'),
}).strict();

/** Inputs added to mt_regions: named parts and polygons instead of a label image. */
export const regionsPartsInput = {
  parts: z.array(z.enum(REGION_PART_NAMES)).min(1).max(12).optional()
    .describe('Parts to compare with the rest: halves, quarters, centre; with movie_path, cell body and thirds of the distance along the processes. Must not overlap.'),
  polygons: z.array(polygonSchema).min(1).max(12).optional()
    .describe('Regions as polygons of [y, x] pixel corners, compared with the rest. Must not overlap.'),
};

export type RegionsEventsInvocation = {
  readonly resultPath: string;
  readonly outputPath: string;
  readonly labelsPath?: string;
  readonly roiFile?: string;
  readonly model?: string;
  readonly reviewStatus?: 'unreviewed' | 'reviewed' | 'corrected' | 'manual';
  readonly parts?: readonly string[];
  readonly polygons?: readonly { readonly name?: string | undefined; readonly vertices_yx: readonly (readonly [number, number])[] }[];
  readonly moviePath?: string;
  readonly htmlOutputPath?: string;
  readonly checkpoint?: string;
  readonly inputChannel?: string;
  readonly note?: string;
  readonly title?: string;
  readonly theme?: 'dark' | 'light' | 'auto';
  readonly temporalIdentityConfirmed?: boolean;
  readonly overwrite?: boolean;
};

/** One polygon as `--region=NAME=Y,X;Y,X;...`. */
function polygonArgument(polygon: NonNullable<RegionsEventsInvocation['polygons']>[number], index: number): string {
  const name = (polygon.name ?? `Region ${index}`).replace(/=/gu, '-');
  const vertices = polygon.vertices_yx.map(([y, x]) => `${y},${x}`).join(';');
  return `--region=${name}=${vertices}`;
}

/**
 * The closed argv for `python -m mtrack.regions`. With a label image it is the
 * existing builder's; otherwise parts and polygons (or nothing: the automatic
 * division) with every free-text value bound as --flag=value.
 */
export function buildRegionsEventsArgv(invocation: RegionsEventsInvocation): string[] {
  if (invocation.labelsPath !== undefined) {
    if (invocation.model === undefined || invocation.reviewStatus === undefined) {
      throw new Error('labels_path needs model and review_status: say what made the label image and whether a person checked it.');
    }
    return buildRegionsArgv({
      resultPath: invocation.resultPath,
      labelsPath: invocation.labelsPath,
      outputPath: invocation.outputPath,
      model: invocation.model,
      reviewStatus: invocation.reviewStatus,
      ...(invocation.moviePath === undefined ? {} : { moviePath: invocation.moviePath }),
      ...(invocation.htmlOutputPath === undefined ? {} : { htmlOutputPath: invocation.htmlOutputPath }),
      ...(invocation.checkpoint === undefined ? {} : { checkpoint: invocation.checkpoint }),
      ...(invocation.inputChannel === undefined ? {} : { inputChannel: invocation.inputChannel }),
      ...(invocation.note === undefined ? {} : { note: invocation.note }),
      ...(invocation.title === undefined ? {} : { title: invocation.title }),
      ...(invocation.theme === undefined ? {} : { theme: invocation.theme }),
      ...(invocation.temporalIdentityConfirmed === true ? { temporalIdentityConfirmed: true } : {}),
      ...(invocation.overwrite === true ? { overwrite: true } : {}),
    });
  }
  const argv = buildPythonModuleArgv('mtrack.regions', [
    '--result', invocation.resultPath,
    '--output', invocation.outputPath,
  ]);
  if (invocation.roiFile !== undefined) argv.push(`--roi-file=${invocation.roiFile}`);
  for (const part of invocation.parts ?? []) argv.push(`--part=${part}`);
  (invocation.polygons ?? []).forEach((polygon, index) => {
    argv.push(polygonArgument(polygon, (invocation.parts?.length ?? 0) + index + 1));
  });
  if (invocation.moviePath !== undefined) argv.push('--movie', invocation.moviePath);
  if (invocation.htmlOutputPath !== undefined) argv.push('--html-output', invocation.htmlOutputPath);
  if (invocation.model !== undefined) argv.push(`--model=${invocation.model}`);
  if (invocation.reviewStatus !== undefined) argv.push(`--review-status=${invocation.reviewStatus}`);
  if (invocation.note !== undefined) argv.push(`--note=${invocation.note}`);
  if (invocation.title !== undefined) argv.push(`--title=${invocation.title}`);
  if (invocation.theme !== undefined) argv.push(`--theme=${invocation.theme}`);
  if (invocation.overwrite === true) argv.push('--overwrite');
  return argv;
}

const finite = z.number().finite();
const rateBlock = z.object({
  name: z.string().max(200),
  status: z.string().max(40),
  reason: z.string().max(600).nullable().optional(),
  endings: z.number().int().nonnegative().optional(),
  intervals_at_risk: z.number().int().nonnegative().optional(),
  growth_time_at_risk_min: finite.optional(),
  rate_per_min: finite.nullable().optional(),
  ci95_per_min: z.array(finite).length(2).nullable().optional(),
  upper_bound_per_min: finite.nullable().optional(),
  catastrophes: z.number().int().nonnegative().optional(),
  rescues: z.number().int().nonnegative().optional(),
  catastrophe_per_min: finite.nullable().optional(),
  rescue_per_min: finite.nullable().optional(),
  growth_time_min: finite.optional(),
  shrink_time_min: finite.optional(),
  region_id: z.number().int().positive().optional(),
}).passthrough();

/** The `disappearance` block Python adds to the regions record. */
export const disappearanceSchema = z.object({
  first_line: z.string().min(1).max(1000).nullable(),
  lines: z.array(z.string().max(1000)).max(80).optional(),
  unavailable: z.string().max(1000).optional(),
  marker: z.enum(['comet', 'labelled_tip']).optional(),
  min_endings: z.number().int().positive().optional(),
  division: z.string().max(200).optional(),
  division_reason: z.string().max(600).optional(),
  whole_field: rateBlock.optional(),
  rest: rateBlock.optional(),
  regions: z.array(rateBlock).max(64).optional(),
  comparison: z.array(z.object({
    region_id: z.number().int().positive(),
    name: z.string().max(200),
    ratio: finite.nullable(),
    ratio_ci95: z.array(finite).length(2).nullable(),
    within_error: z.boolean().nullable(),
  }).passthrough()).max(64).optional(),
}).passthrough();

export type Disappearance = z.infer<typeof disappearanceSchema>;

const filesSchema = z.object({
  picture: z.string().min(1).max(255).nullable(),
  endings_csv: z.string().min(1).max(255).nullable(),
  labels: z.string().min(1).max(255).nullable(),
}).passthrough();

/** The picture, the endings table and a generated label image, beside the record. */
export type RegionsEventFiles = {
  readonly picture: string | null;
  readonly endingsCsv: string | null;
  readonly labels: string | null;
};

/** Read the disappearance block and the side files' absolute paths from a parsed record. */
export function readRegionsEvents(record: Record<string, unknown>, outputPath: string): {
  readonly disappearance: Disappearance | null;
  readonly files: RegionsEventFiles;
} {
  const parsed = disappearanceSchema.safeParse(record['disappearance']);
  const files = filesSchema.safeParse(record['files']);
  const folder = dirname(outputPath);
  const beside = (name: string | null | undefined): string | null => {
    if (typeof name !== 'string' || name.includes('/') || name.includes('\\')) return null;
    const path = join(folder, name);
    try {
      return statSync(path).isFile() ? path : null;
    } catch {
      return null;
    }
  };
  return {
    disappearance: parsed.success ? parsed.data : null,
    files: files.success
      ? { picture: beside(files.data.picture), endingsCsv: beside(files.data.endings_csv), labels: beside(files.data.labels) }
      : { picture: null, endingsCsv: null, labels: null },
  };
}

/**
 * The full names of the distance bands Python shortens in its per-region list,
 * so a row reads as the answer line does ("far from the cell body"). The field
 * outside the traced outline is not part of the comparison, and its row says so.
 */
const REGION_NAMES: Readonly<Record<string, string>> = {
  near: 'near the cell body',
  middle: 'middle of the processes',
  far: 'far from the cell body',
  'outside the outline': 'outside the cell (not compared)',
};

/**
 * The reply's opening lines: the answer (Python's first line), the interval and
 * status, the per-region list. The picture travels as an image item. Null when
 * the record carries no disappearance block (an older Python).
 */
export function disappearanceLines(disappearance: Disappearance | null): { lines: string[]; rows: string[] } | null {
  if (disappearance === null) return null;
  if (disappearance.first_line === null) {
    return disappearance.unavailable === undefined
      ? null
      : { lines: [`No disappearance rate by region: ${disappearance.unavailable.replace(/\.$/u, '')}.`], rows: [] };
  }
  // Python's per-region line ("Per min of growth after ... (endings): cell body 6.7 (284); ...") becomes the
  // unit, said once below the answer, and one row per region that keeps "per min".
  const lines = [disappearance.first_line];
  const rest: string[] = [];
  const rows: string[] = [];
  for (const line of (disappearance.lines ?? []).slice(0, 4)) {
    const perRegion = line.match(/^(Per min[^:]*?) \(endings\): (.+)\.$/u);
    if (perRegion === null) { rest.push(line); continue; }
    lines.push(`Rates are ${perRegion[1]!.charAt(0).toLowerCase()}${perRegion[1]!.slice(1)}.`);
    for (const item of perRegion[2]!.split('; ')) {
      const parts = item.match(/^(.+) (\S+) \(([\d,]+)\)$/u);
      const name = parts === null ? '' : REGION_NAMES[parts[1]!] ?? parts[1]!;
      rows.push(parts === null ? `- ${item}` : `- ${name}: ${parts[2] === 'withheld' ? 'withheld' : `${parts[2]} per min`} (${parts[3]} endings)`);
    }
  }
  lines.push(...rest);
  if (disappearance.division_reason !== undefined) lines.push(disappearance.division_reason);
  // A reason that ends in its own full stop is not given a second one.
  return { lines: lines.map(line => line.replace(/\.\.$/u, '.')), rows };
}

const disappearanceReceipt = z.object({
  firstLine: z.string().min(1).max(1000).nullable(),
  marker: z.enum(['comet', 'labelled_tip']).nullable(),
  wholeField: rateBlock.nullable(),
  rest: rateBlock.nullable(),
  regions: z.array(rateBlock).max(64),
  comparison: z.array(z.object({}).passthrough()).max(64),
  minEndings: z.number().int().positive().nullable(),
  unavailable: z.string().max(1000).nullable(),
}).strict();

/**
 * mt_regions' structured reply: the existing receipt plus the disappearance by
 * region and the side files. With a movie the page is a file beside the record
 * ("html-file", at htmlPath), and `artifact` gives that file's size and digest.
 */
export const regionsEventsResultSchema = z.strictObject({
  ...mtrackRegionsResultSchema.shape,
  delivery: z.enum(['html-file', 'record-only']),
  htmlPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).nullable(),
  disappearance: disappearanceReceipt.nullable(),
  picturePath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).nullable(),
  endingsCsvPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).nullable(),
}).superRefine((receipt, context) => {
  // The existing receipt's own checks (a page, its artifact entry and the movie
  // go together), with the page as a file where it once was attached.
  const { disappearance: _d, picturePath: _p, endingsCsvPath: _e, htmlPath, ...base } = receipt;
  const checked = mtrackRegionsResultSchema.safeParse({
    ...base, delivery: base.delivery === 'html-file' ? 'embedded-html-resource' : base.delivery,
  });
  if (!checked.success) {
    for (const issue of checked.error.issues) {
      context.addIssue({ code: 'custom', path: issue.path, message: issue.message });
    }
  }
  if ((receipt.delivery === 'html-file') !== (htmlPath !== null)) {
    context.addIssue({ code: 'custom', path: ['htmlPath'], message: 'a page file is named exactly when delivery is html-file' });
  }
});

/** The structured projection of the disappearance block. */
export function disappearanceReceiptOf(disappearance: Disappearance | null): z.infer<typeof disappearanceReceipt> | null {
  if (disappearance === null) return null;
  return {
    firstLine: disappearance.first_line,
    marker: disappearance.marker ?? null,
    wholeField: disappearance.whole_field ?? null,
    rest: disappearance.rest ?? null,
    regions: (disappearance.regions ?? []).slice(0, 64),
    comparison: (disappearance.comparison ?? []).slice(0, 64),
    minEndings: disappearance.min_endings ?? null,
    unavailable: disappearance.unavailable ?? null,
  };
}

const wordCount = (lines: readonly string[]): number => lines.join(' ').split(/\s+/u).filter(Boolean).length;

/**
 * The answered mt_regions reply, at most 60 words above its files: the answer,
 * its interval and status, the caveats that change its use, one next step. The
 * unit sentence and the per-region rows join only while they fit; with two
 * regions the answer line already gives both rates. The rest is in the summary file.
 * The next step names the picture's file, attached or not.
 */
export function regionsShortReply(parts: { lines: readonly string[]; rows: readonly string[]; actionNotes: readonly string[]; tyx: string | null; picture: boolean; pictureFile?: string | null }): string[] {
  const [answer = '', ...rest] = parts.lines;
  const unit = rest.find(line => line.startsWith('Rates are '));
  const others = rest.filter(line => line !== unit);
  const reply = [answer, ...others, ...parts.actionNotes, 'Regions of one cell are not replicates.', ...(parts.tyx === null ? [] : [parts.tyx])];
  const next = !parts.picture ? []
    : parts.pictureFile == null ? ['Next: show the picture of every ending.']
      : [`Next: show ${parts.pictureFile}, the picture of every ending.`];
  if (unit !== undefined && wordCount([...reply, unit, ...next]) <= 60) reply.splice(1, 0, unit);
  const rows = parts.rows.length > 2 && wordCount([...reply, ...next, ...parts.rows]) <= 60 ? ['', ...parts.rows] : [];
  return [...reply, ...next, ...rows];
}
