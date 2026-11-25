import { z } from 'zod';
import { escapeReplyControls, inlineReplyValue, replyPath } from './document.js';
import { MTRACK_LIMITS } from './limits.js';

const requiredInputWords: Record<string, string> = {
  frame: 'frame',
  movie_path: 'the source movie path',
  result_path: 'the tracking result path',
};

const yx = z.tuple([z.number().finite(), z.number().finite()]);
const index = z.number().int().nonnegative();
const oneLine = (text: string): string => text.replace(/[\p{Cf}\u0890\u0891\u{13439}-\u{1343f}]/gu, '')
  .replace(/[\u0000-\u001f\u007f\u0085\u00a0\u2028\u2029]/gu, ' ').replace(/ +/gu, ' ');
const mark = z.object({
  id: z.string(),
  kind: z.enum(['point', 'line', 'area']),
  shape: z.enum(['rectangle', 'polygon']).optional(),
  frame: index.nullable(),
  z_index: index.optional(),
  time_s: z.number().finite().optional(),
  length_um: z.number().finite().positive().optional(),
  points_yx: z.array(yx).min(1),
  track_ids: z.array(index).optional(),
  note: z.string().refine(note => oneLine(note).trim().length <= 2000).optional(),
}).strict();

// Python's parser is authoritative. These schemas check the subprocess reply.
export const marksDocument = z.object({
  schema: z.literal('mtrack.marks.v1'),
  movie: z.object({ name: z.string(), sha256: z.string().optional() }).strict(),
  result_id: z.string().optional(),
  marks: z.array(mark),
}).strict();

/** The caption a copied mark uses for a source basename. */
export function clipboardMovieName(name: string): string {
  return oneLine(name).replace(/^[\p{White_Space}.·]+|[\p{White_Space}.·]+$/gu, '')
    .replace(/(?<= )·(?= )/gu, '-');
}

const call = z.object({
  tool: z.enum(['mt_look', 'mt_kymograph', 'mt_regions']),
  arguments: z.record(z.string(), z.unknown()),
  requires: z.array(z.string()),
});
const markRoute = z.object({
  id: z.string(),
  next_call: call.nullable(),
  redraw: z.string().optional(),
  scope: z.string().optional(),
});
export const marksReply = z.object({ document: marksDocument, routes: z.array(markRoute) });
export const importedMarks = z.object({
  document: marksDocument,
  text: z.string(),
  notices: z.array(z.tuple([z.string(), z.string()])),
});

function markFacts(mark: Mark): string {
  const kind = mark.shape === undefined ? mark.kind : `${mark.kind} (${mark.shape})`;
  const frame = mark.frame === null ? 'all frames' : `frame ${mark.frame} (Fiji ${mark.frame + 1})`;
  const time = mark.time_s === undefined ? '' : `, ${mark.time_s} s`;
  const tracks = mark.track_ids;
  const track = tracks === undefined ? '' : tracks.length === 0 ? ' · no tracks'
    : ` · ${tracks.length === 1 ? 'track' : 'tracks'} ${tracks.join(',')}`;
  const [y, x] = mark.points_yx[0]!;
  let location = `x ${x}, y ${y} px`;
  if (mark.kind === 'line') {
    location = mark.points_yx.map(([pointY, pointX]) => `x ${pointX}, y ${pointY}`).join(' to ') + ' px';
  } else if (mark.kind === 'area') {
    let minX = x, maxX = x, minY = y, maxY = y;
    for (const [pointY, pointX] of mark.points_yx) {
      minX = Math.min(minX, pointX);
      maxX = Math.max(maxX, pointX);
      minY = Math.min(minY, pointY);
      maxY = Math.max(maxY, pointY);
    }
    location = `x ${minX}–${maxX}, y ${minY}–${maxY} px`;
  }
  const length = mark.length_um === undefined ? '' : ` (${Math.max(mark.length_um, 0.1).toFixed(1)} µm long)`;
  const plane = mark.z_index === undefined ? '' : `, Fiji Z plane ${mark.z_index + 1}`;
  return `- ${kind} ${escapeReplyControls(mark.id)}, ${frame}${time}${plane} · ${location}${length}${track}`;
}

export function marksReplyText(
  { document, routes }: z.infer<typeof marksReply>, marksPath: string, resultPath: string | undefined,
  otherRun: { sameMovieVerified: boolean } | undefined, needsMoviePath: boolean,
  fiji?: Pick<z.infer<typeof importedMarks>, 'text' | 'notices'> & { placement: string; skipped_overlays: number },
): string {
  const n = document.marks.length;
  const hasPlanes = document.marks.some(mark => mark.z_index !== undefined);
  const sameMovie = otherRun?.sameMovieVerified ? ' of this movie' : '';
  // The viewer also accepts the saved marks format. It preserves names with
  // controls that the clipboard writer did not normalize, without printing them raw.
  const clipboard = fiji?.text.split('\n').some(line => line !== escapeReplyControls(line))
    ? inlineReplyValue(document) : fiji?.text;
  // The reply budget counts the prose above its list. Keep each mark and its
  // exact tool arguments together as one list item, even for long notes or ROIs.
  return [
    `Read ${n} mark${n === 1 ? '' : 's'}. Frames start at 0.`,
    ...(fiji === undefined ? [] : [fiji.placement]),
    `Marks file: ${replyPath(marksPath)}`,
    ...(resultPath === undefined ? [] : [`Result file: ${replyPath(resultPath)}`]),
    ...(otherRun === undefined ? [] : [
      n === 1 ? `The mark came from another tracking run${sameMovie}, so its track numbers were dropped.`
        : `The marks came from another tracking run${sameMovie}, so their track numbers were dropped.`,
      ...(otherRun.sameMovieVerified ? [] : ['The movie could not be verified.']),
    ]),
    ...(needsMoviePath ? ['Give the original movie path.'] : []),
    ...(fiji === undefined || n === 0 ? [] : [
      '',
      ...(resultPath === undefined ? [] : [
        '- Open these marks in the tracks viewer.',
        `  mt_export_viewer ${inlineReplyValue({ result_path: resultPath, marks_path: marksPath })}`,
      ]),
      '- Copy this block into Marks > Clipboard > Paste marks.',
      hasPlanes ? '  The viewer finds track numbers for marks on the tracked plane.'
        : '  Track numbers are filled in when you paste the marks into the viewer.',
      '', '```text', clipboard, '```',
    ]),
    '',
    ...(fiji?.skipped_overlays ? [
      `- Skipped ${fiji.skipped_overlays} overlay selection${fiji.skipped_overlays === 1 ? '' : 's'} by mtrack property or export name (tracks, comets, analysis regions and kymograph lines).`,
    ] : []),
    ...(fiji?.notices.map(([name, reason]) => `- Fiji ROI ${inlineReplyValue(name)}. ${escapeReplyControls(reason)}`) ?? []),
    ...document.marks.flatMap((mark, i) => {
      const route = routes[i]!;
      return [
        markFacts(mark),
        ...(mark.note === undefined ? [] : [`  Note ${inlineReplyValue(mark.note)}`]),
        ...(route.scope === undefined ? [] : [`  ${route.scope}`]),
        ...(route.next_call === null ? (route.redraw === undefined ? [] : [`  ${route.redraw}`]) : [
          ...(route.next_call.requires.length === 0 ? []
            : [`  Supply ${route.next_call.requires.map(name => requiredInputWords[name] ?? 'the missing input').join(' and ')} before calling.`]),
          `  ${route.next_call.tool} ${inlineReplyValue(route.next_call.arguments)}`,
        ]),
      ];
    }),
  ].join('\n');
}

export const lookReport = z.object({
  frame: index,
  x: z.number().finite(),
  y: z.number().finite(),
  radius_px: z.number().positive(),
  tracked_frame: z.boolean(),
  source_verified: z.boolean(),
  movie_medians: z.object({
    n_points: z.number().nonnegative().nullable(),
    n_gaps: z.number().nonnegative().nullable(),
    straightness: z.number().finite().nullable(),
    msd_alpha: z.number().finite().nullable(),
    median_snr: z.number().finite().nullable(),
  }).strict(),
  tracks: z.array(z.object({
    track_id: index,
    distance_px: z.number().nonnegative(),
    growth_rate_um_min: z.number().finite().nullable(),
    first_frame: index,
    last_frame: index,
    interpolated: z.boolean(),
    evidence: z.object({
      n_points: index,
      n_gaps: index,
      straightness: z.number().finite().nullable(),
      msd_alpha: z.number().finite().nullable(),
      median_snr: z.number().finite().nullable(),
      review_status: z.enum(['unreviewed', 'verified', 'rejected']),
      path_speed_unreliable: z.boolean().nullable(),
      high_path_inflation: z.boolean().nullable(),
      has_backward_segments: z.boolean(),
    }).strict(),
  }).strict()),
  crop_frames: z.array(index).min(1).max(6).optional(),
  picture_path: z.string(),
  summary: z.string(),
}).strict();

function nextCall(
  tool: z.infer<typeof call>['tool'],
  args: Record<string, unknown>,
  required: string[],
): z.infer<typeof call> {
  return {
    tool,
    arguments: Object.fromEntries(Object.entries(args).filter(([, value]) => value !== undefined)),
    requires: required.filter(key => args[key] === undefined),
  };
}

const positiveInteger = index.positive();
export const markMovieBounds = z.object({
  height: positiveInteger, width: positiveInteger, frames: positiveInteger,
});
type MarkMovieBounds = Partial<z.infer<typeof markMovieBounds>>;
type Mark = z.infer<typeof mark>;

type MarkRouteContext = {
  resultPath: string | undefined;
  resultId: string | undefined;
  moviePath: string | undefined;
  bounds: MarkMovieBounds;
  kymographSelection: Record<string, unknown>;
  kymographResult: string | undefined;
  fijiLineWidths: Record<string, number> | undefined;
  trackedPlane: number | undefined;
  projectionTracked: boolean;
  needsSelection: boolean;
  rectangularPixels: boolean;
  driftCorrected: boolean;
  acceptsKymograph: (args: Record<string, unknown>) => boolean;
  acceptsRegions: (args: Record<string, unknown>) => boolean;
};

function markProblem(mark: Mark, { width, height, frames }: MarkMovieBounds): string | undefined {
  if (mark.frame !== null && (mark.frame >= Number.MAX_SAFE_INTEGER || (frames !== undefined && mark.frame >= frames))) {
    return frames === undefined ? 'Redraw on a source frame.' : `Redraw on source frames 0 to ${frames - 1}.`;
  }
  if (mark.kind === 'point') {
    const [y, x] = mark.points_yx[0]!;
    if (x < -0.5 || y < -0.5 || (width !== undefined && x >= width - 0.5)
        || (height !== undefined && y >= height - 0.5)) {
      return width !== undefined && height !== undefined
        ? `Redraw the point inside the ${width} by ${height} px image.`
        : 'Redraw the point inside the source image.';
    }
  }
  if (mark.kind === 'line') {
    if (mark.points_yx.some(([y, x]) => y < 0 || x < 0
        || (height !== undefined && y > height - 1) || (width !== undefined && x > width - 1))) {
      return 'Redraw the line with every vertex on or between source pixel centres.';
    }
    let length = 0;
    for (let i = 1; i < mark.points_yx.length; i++) {
      const [y, x] = mark.points_yx[i]!;
      const [previousY, previousX] = mark.points_yx[i - 1]!;
      length += Math.hypot(y - previousY, x - previousX);
    }
    // Line mode samples the entire movie at its default step of 1 px.
    if (length <= 1e-12) return 'Redraw the line with distinct vertices.';
    if ((frames ?? 1) * (Math.floor(length) + 1) > MTRACK_LIMITS.maxKymographCellsPerRoi) {
      return 'Redraw a shorter line to fit the kymograph size limit.';
    }
  }
  return undefined;
}

export function markRoutes(document: z.infer<typeof marksDocument>, context: MarkRouteContext): z.infer<typeof markRoute>[] {
  const paths = { result_path: context.resultPath, movie_path: context.moviePath };
  return document.marks.map(mark => {
    const blocked = (redraw: string) => ({ id: mark.id, next_call: null, redraw });
    if (mark.z_index !== undefined && mark.z_index !== context.trackedPlane) {
      const tracking = context.trackedPlane !== undefined ? `Tracking used Fiji Z plane ${context.trackedPlane + 1}.`
        : context.projectionTracked ? 'Tracking used the projection.' : 'No tracked Z plane was given.';
      return { id: mark.id, next_call: null, scope: `${tracking} No growth rate for this mark.` };
    }
    if (mark.kind === 'point' && context.rectangularPixels) {
      return blocked('Spot inspection requires square source pixels. This movie has rectangular pixels.');
    }
    if (mark.kind === 'area' && context.driftCorrected) {
      return blocked('This result used drift correction, so the area would not line up with its tracks. Track the movie again without drift correction, then use the area with that result.');
    }
    const problem = markProblem(mark, context.bounds);
    if (problem !== undefined) return blocked(problem);
    if (mark.kind === 'point') {
      const [y, x] = mark.points_yx[0]!;
      return {
        id: mark.id,
        next_call: nextCall('mt_look', { ...paths, result_id: context.resultId, frame: mark.frame ?? undefined, x, y },
          ['result_path', 'movie_path', 'frame']),
      };
    }
    if (mark.kind === 'line') {
      const width = context.fijiLineWidths && Object.hasOwn(context.fijiLineWidths, mark.id)
        ? context.fijiLineWidths[mark.id] : undefined;
      const next = nextCall('mt_kymograph', {
        ...paths, result_path: context.kymographResult, ...context.kymographSelection,
        mode: 'line', lines_yx: [mark.points_yx], width_px: width,
        mark_name: mark.id.length <= 64 && !/[\s·\p{Cc}\p{Cf}\p{Cs}]/u.test(mark.id) ? mark.id : undefined,
      }, context.needsSelection ? ['movie_path', 'result_path'] : ['movie_path']);
      if (!context.acceptsKymograph({ movie_path: '/movie', ...next.arguments })) {
        if (mark.points_yx.length > MTRACK_LIMITS.maxKymographVerticesPerRoi) {
          return blocked(`Redraw the line with at most ${MTRACK_LIMITS.maxKymographVerticesPerRoi} vertices.`);
        }
        if (width !== undefined && width > 4096) {
          return blocked(`The Fiji line is ${width} px wide. Use a line at most 4096 px wide.`);
        }
        return blocked('Check source calibration and selection, or redraw the line inside the image.');
      }
      return { id: mark.id, next_call: next };
    }
    let outline = mark.points_yx;
    if (mark.shape === 'rectangle') {
      // Trace the outside pixel edges so the polygon mask counts the same
      // pixels as the inclusive rectangle in the viewer and Fiji macro.
      const ys = outline.map(([y]) => y);
      const xs = outline.map(([, x]) => x);
      const top = Math.ceil(Math.min(...ys)) - 0.5;
      const left = Math.ceil(Math.min(...xs)) - 0.5;
      const bottom = Math.floor(Math.max(...ys)) + 0.5;
      const right = Math.floor(Math.max(...xs)) + 0.5;
      if (bottom <= top || right <= left) return blocked('Redraw the rectangle to cover at least one pixel centre.');
      outline = [[top, left], [top, right], [bottom, right], [bottom, left]];
    }
    const next = nextCall('mt_regions', { ...paths, polygons: [{ vertices_yx: outline }] },
      ['result_path']);
    if (!context.acceptsRegions({ result_path: '/result', ...next.arguments })) {
      return blocked('Redraw the area as an outline with fewer vertices inside the image.');
    }
    return {
      id: mark.id,
      next_call: next,
      ...(mark.frame === null ? {} : { scope: `Area counted over all frames; drawn on frame ${mark.frame}.` }),
    };
  });
}
