// The Export tab's files: which tracks each one holds, what its columns mean,
// and what it is called. Every scoped CSV ends in an `export_scope` column and
// carries the scope in its file name, so a subset read on its own, or saved
// beside the full table, still says what it is.

import { isNum, median } from './util.js';
import { pathSpeedQcStatus } from './model.js';
import { STATUS_REJECTED, STATUS_UNREVIEWED, STATUS_VERIFIED, csvCell, curationTracksCsv, curationPointsCsv } from './curate.js';
import { growthRateCsvStatus, pathSpeedSummaryShown, quantityShown, rateScope, trustEntry, trustUnreadable } from './result.js';

/** Comment lines every exported CSV starts with; the table header follows. */
export const CSV_CALIBRATION_LINES = 3;

/**
 * The calibration behind a CSV's µm and µm/min columns, as the three comment
 * lines `mtrack.io.csv_calibration_preamble` writes, word for word. A value
 * whose source is not metadata or user is written as unknown: its physical
 * columns are blank, and quoting a fallback would make a guess look measured.
 */
export function csvCalibrationPreamble(pixelSizeUm, pixelSource, intervalS, intervalSource) {
  const g6 = (v) => String(Number(Number(v).toPrecision(6)));
  const line = (name, value, source, unit) => {
    // 'provided' too: the page reads it as known and fills the µm columns.
    const known = (source === 'metadata' || source === 'user' || source === 'provided') && isNum(value);
    return '# ' + name + ': ' + (known ? g6(value) + ' ' + unit : 'unknown') + ' (' + (source || 'assumed') + ')';
  };
  return '# mtrack calibration: skip these ' + CSV_CALIBRATION_LINES + ' lines to read the table'
    + ' (pandas: skiprows=' + CSV_CALIBRATION_LINES + '; R: skip=' + CSV_CALIBRATION_LINES + ')\n'
    + line('pixel_size_um', pixelSizeUm, pixelSource, 'µm') + '\n'
    + line('frame_interval_s', intervalS, intervalSource, 's') + '\n';
}

/** The preamble for a result as the page reads it: an axis the page treats as
 *  unknown (missing, or named by a blocking calibration reason) is unknown. */
export function modelCsvPreamble(model) {
  const c = model.calib;
  return csvCalibrationPreamble(
    c.hasSpatial ? c.pixelSizeUm : null, c.hasSpatial ? c.pixelSource : 'assumed',
    c.hasTemporal ? c.sourceIntervalS : null, c.hasTemporal ? c.timeSource : 'assumed',
  );
}

/** The three scopes, in the order the switch shows them. `id` is the token
 *  written into file names and the `export_scope` column. */
export const EXPORT_SCOPES = [
  { id: 'all', label: 'All tracks', phrase: 'all tracks' },
  { id: 'non_rejected', label: 'Not rejected', phrase: 'tracks not rejected' },
  { id: 'marked', label: 'Marked', phrase: 'marked tracks' },
];

export function scopeInfo(id) {
  return EXPORT_SCOPES.find((scope) => scope.id === id) || EXPORT_SCOPES[0];
}

/** The tracks a scope selects, in track-id order. */
export function scopedTracks(model, scope, marked) {
  let tracks = model.tracks;
  if (scope === 'non_rejected') tracks = tracks.filter((t) => t.status !== STATUS_REJECTED);
  else if (scope === 'marked') tracks = tracks.filter((t) => marked && marked.has(t.id));
  return tracks.slice().sort((a, b) => a.id - b.id);
}

/** Why the segments file cannot be written for this result, or ''. */
export function segmentsUnavailableReason(model) {
  if (!model.calib.physical) {
    return 'Needs both pixel size and frame interval: phase labels come from a speed threshold, so a result without both is not segmented.';
  }
  if (!model.tracks.some((t) => t.segments && t.segments.length)) {
    return 'This result has no growth, pause or shrink phases. After geometry edits, applying the curation log (mtrack apply-curation) recomputes them.';
  }
  return '';
}

/* ── column descriptions ─────────────────────────────────────────── *
 * One entry per column, in file order: name, unit, meaning. `axis` names the
 * calibration a physical column needs; it is blank in the file when that axis
 * is unknown, never a pixel or frame value. */

const SCOPE_COLUMN = ['export_scope', 'text', 'all, non_rejected or marked; the same on every row'];

export const EXPORT_COLUMNS = {
  tracks: [
    ['track_id', 'id', 'track identifier'],
    ['start_frame', 'frame', 'first frame, counted from 0'],
    ['end_frame', 'frame', 'last frame'],
    ['n_points', 'count', 'observed points'],
    ['n_gaps', 'count', 'frames the linker filled in'],
    ['duration_s', 's', 'time from first to last frame', 'time'],
    ['displacement_um', 'µm', 'straight-line distance from start to end', 'space'],
    ['path_length_um', 'µm', 'summed step lengths', 'space'],
    ['straightness', 'ratio', 'displacement ÷ path length'],
    ['mean_path_speed_um_min', 'µm/min', 'path speed: path length ÷ duration, not the growth rate', 'both'],
    ['path_speed_sd_um_min', 'µm/min', 'spread of step speeds', 'both'],
    ['direction_rad', 'rad', 'net heading, atan2(dy, dx)'],
    ['msd_alpha', 'exponent', 'MSD ~ t^α; blank under 5 points'],
    ['status', 'text', 'unreviewed, verified or rejected'],
    ['path_speed_qc_status', 'text', 'eligible, excluded, unavailable, not_assessed or rejected'],
    ['track_review_status', 'text', 'the same as status, under the name Python writes'],
    ['growth_rate_status', 'text', 'usable, usable_with_caveats, withheld or not_measured, from qc.trust'],
    SCOPE_COLUMN,
  ],
  points: [
    ['track_id', 'id', 'track identifier'],
    ['frame', 'frame', 'frame, counted from 0'],
    ['t_s', 's', 'frame × frame interval', 'time'],
    ['y_px', 'px', 'row position in source pixels'],
    ['x_px', 'px', 'column position in source pixels'],
    ['y_um', 'µm', 'y_px × pixel size', 'space'],
    ['x_um', 'µm', 'x_px × pixel size', 'space'],
    ['gap', 'True/False', 'True where the linker filled in the point'],
    ['intensity', 'detector units', 'background-subtracted peak from the detections table; not covered by result_id'],
    ['snr', 'ratio', 'signal-to-noise from the detections table; not covered by result_id'],
    ['status', 'text', 'the track’s review status'],
    SCOPE_COLUMN,
  ],
  segments: [
    ['track_id', 'id', 'track identifier'],
    ['segment_index', 'index', 'position in the track’s segment list'],
    ['kind', 'text', 'growth, pause, shrink or backward (a comet moving back)'],
    ['start_frame', 'frame', 'first frame of the phase'],
    ['end_frame', 'frame', 'last frame of the phase'],
    ['duration_s', 's', 'phase duration', 'time'],
    ['length_um', 'µm', 'distance covered in the phase', 'space'],
    ['speed_um_min', 'µm/min', 'fitted phase speed', 'both'],
    ['r2', 'ratio', 'linear-fit quality'],
    ['backward', 'True/False', 'comet moved backward: often two comets joined, not shrinkage'],
    ['track_review_status', 'text', 'the track’s review status; leave out rejected before analysing rates'],
    ['growth_rate_status', 'text', 'usable, usable_with_caveats, withheld or not_measured, from qc.trust; leave out withheld and not_measured'],
    ['counts_for_growth_rate', 'True/False', 'the segment enters the growth rate (growth with the track minimum of real detections); blank if the result predates the flag'],
    ['status', 'text', 'the track’s review status'],
    SCOPE_COLUMN,
  ],
  summary: [
    ['quantity', 'name', 'what was measured; the name ends in its unit'],
    ['value', 'see unit', 'the number, or words when unit is text; blank when it cannot be computed or the result withholds it'],
    ['unit', 'text', 'unit of value, in ASCII: um, um/min, s, 1/min, 1/um, %, ratio, text, tracks, points, segments'],
    ['n_tracks', 'count', 'tracks the value was computed over'],
    ['source', 'text', 'viewer (computed here over the scope) or python_run (the result’s own run summary)'],
    SCOPE_COLUMN,
  ],
};

/** Columns this result leaves blank because a calibration axis is unknown. */
export function blankedColumns(model, file) {
  const out = [];
  for (const column of EXPORT_COLUMNS[file] || []) {
    const axis = column[3];
    if (!axis) continue;
    const known = axis === 'space' ? model.calib.hasSpatial
      : axis === 'time' ? model.calib.hasTemporal
        : model.calib.physical;
    if (!known) out.push(column[0]);
  }
  return out;
}

export function exportColumnHeader(file) {
  return (EXPORT_COLUMNS[file] || []).map((column) => column[0]).join(',');
}

/* ── writers ─────────────────────────────────────────────────────── */

function requireExportable(model) {
  if (model.identityVerified === false || (model.calib && model.calib.frameStride > 1)) {
    throw new Error('Exports require a verified, unstrided source timeline.');
  }
}

export function scopedTracksCsv(model, tracks, scope) {
  return curationTracksCsv(model, { tracks, scope });
}

export function scopedPointsCsv(model, tracks, scope) {
  return curationPointsCsv(model, { tracks, scope });
}

/** One row per growth, pause or shrink phase of the tracks in scope.
 *
 *  The model keeps phases only when both calibration axes are known, and drops
 *  them from a track once a curation edit changes its geometry, so this never
 *  writes a phase label the viewer itself would withhold. */
export function scopedSegmentsCsv(model, tracks, scope) {
  requireExportable(model);
  const lines = [exportColumnHeader('segments')];
  const physical = model.calib.physical;
  const growthStatus = growthRateCsvStatus(model);
  for (const t of tracks) {
    if (!physical) break;
    const status = t.status || STATUS_UNREVIEWED;
    const segments = t.segments || [];
    for (let i = 0; i < segments.length; i++) {
      const s = segments[i];
      lines.push([
        String(t.id),
        String(Number.isInteger(s.segmentIndex) ? s.segmentIndex : i),
        s.backward ? 'backward' : s.kind,
        String(s.startFrame),
        String(s.endFrame),
        csvCell(s.durationS),
        csvCell(s.lengthUm),
        csvCell(s.speedUmMin),
        csvCell(s.r2),
        s.backward ? 'True' : 'False',
        status,
        growthStatus,
        s.countsForRate === null || s.countsForRate === undefined ? '' : s.countsForRate ? 'True' : 'False',
        status,
        scope,
      ].join(','));
    }
  }
  return lines.join('\n') + '\n';
}

export function segmentRowCount(model, tracks) {
  if (!model.calib.physical) return 0;
  return tracks.reduce((total, t) => total + (t.segments ? t.segments.length : 0), 0);
}

/* ── summary ─────────────────────────────────────────────────────── */

function medianOf(tracks, pick) {
  const values = [];
  for (const t of tracks) {
    const v = pick(t);
    if (isNum(v)) values.push(v);
  }
  return { value: values.length ? median(values) : NaN, n: values.length };
}

/** A raw path speed the analysis measured, not one the viewer filled in from
 *  the endpoints: that is a different estimator and the table marks it †. */
function measuredSpeed(t) {
  const derived = Array.isArray(t.stats.derived) && t.stats.derived.includes('mean_speed_um_min');
  return derived ? NaN : t.stats.mean_speed_um_min;
}

/** The quantity names for a labelled-tip result's transition rates, from the
 *  convention its summary records. Under the strict convention
 *  (`summary.dynamics.strict_transitions === true`) a catastrophe is
 *  growth→shrink per minute of growth and a rescue shrink→growth, and the
 *  canonical names stand. Otherwise the rates count entries into shrink (from
 *  growth or pause) and exits from it (to growth or pause), and they must not
 *  travel under the growth-only names: the entries are named by the
 *  denominator `catastrophe_freq_per_min.convention` records. A missing
 *  `strict_transitions` uses the legacy convention, which counted every
 *  entry into shrink per minute of growth. */
export function transitionQuantityNames(summary) {
  const s = summary && typeof summary === 'object' ? summary : {};
  const dyn = s.dynamics && typeof s.dynamics === 'object' ? s.dynamics : {};
  if (dyn.strict_transitions === true) {
    return {
      perTime: 'catastrophe_per_growth_time',
      perLength: 'catastrophe_per_growth_length',
      rescue: 'rescue',
    };
  }
  const perMin = s.catastrophe_freq_per_min;
  const convention = perMin && typeof perMin === 'object' ? perMin.convention : undefined;
  const exposure = convention === 'per minute of growth or pause'
    ? 'growth_or_pause_time'
    : 'growth_time';
  return {
    perTime: 'shrink_entry_per_' + exposure,
    perLength: 'shrink_entry_per_growth_length',
    rescue: 'shrink_exit_per_shrink_time',
  };
}

/** Rows copied from the result's run summary, gated exactly as the Summary
 *  tab gates them: physical rates need both axes, and comet-mode results omit
 *  shrinkage, rescue and dynamicity.
 *
 *  `qc.trust` decides which numbers may be printed (docs/CONTRACT.md, "Trust
 *  per quantity"). The growth-rate status covers the growth and shrink rates
 *  and dynamicity; the event-rate status covers the catastrophe, rescue and
 *  disappearance rates and the time in each state. A row whose quantity is
 *  withheld or not measured keeps its name and unit with a blank value, as
 *  the Summary tab keeps the row and prints the status word in place of the
 *  number. A result without `qc.trust` is written as before. */
function runSummaryRows(model) {
  const rows = [];
  if (!model.calib.physical) return rows;
  const s = model.summary || {};
  const comet = model.cometMode === true;
  const knownMode = model.cometMode === false;
  const growthShown = quantityShown(model, 'growth');
  const eventsShown = quantityShown(model, 'events');
  // `shown` false keeps the row and blanks its value.
  const add = (quantity, value, unit, nTracks, shown = true) => {
    if (isNum(value)) rows.push([quantity, shown ? value : '', unit, nTracks]);
  };
  const rate = (key, prefix) => {
    const r = s[key];
    if (!r || typeof r !== 'object') return;
    const n = isNum(r.n_tracks_contributing) ? r.n_tracks_contributing : NaN;
    add(prefix + '_median_um_min', r.median, 'um/min', n, growthShown);
    if (Array.isArray(r.iqr) && r.iqr.length >= 2) {
      add(prefix + '_iqr_low_um_min', r.iqr[0], 'um/min', n, growthShown);
      add(prefix + '_iqr_high_um_min', r.iqr[1], 'um/min', n, growthShown);
    }
    add(prefix + '_mean_um_min', r.mean, 'um/min', n, growthShown);
    add(prefix + '_sd_um_min', r.sd, 'um/min', n, growthShown);
    add(prefix + '_n_segments', r.n, 'segments', n, growthShown);
  };
  const freq = (key, prefix, unit, suffix) => {
    const v = s[key];
    const put = (quantity, value) => add(quantity, value, unit, NaN, eventsShown);
    if (typeof v === 'number') { put(prefix + suffix, v); return; }
    if (!v || typeof v !== 'object') return;
    const upper = v.unexplained_termination_rate ?? v.upper;
    const lower = v.backgap_linked_reappearance_rate ?? v.lower;
    if (!comet && isNum(v.point)) { put(prefix + suffix, v.point); return; }
    // A labelled tip has one transition count, written as equal `upper` and
    // `lower` when the block has no `point`. The two comet estimator names
    // below do not describe it, so it travels as one row.
    if (knownMode && isNum(upper) && upper === lower) {
      put(prefix + suffix, upper);
      return;
    }
    if (comet) {
      // The column names of Python's table (mtrack.table._estimates), so a
      // viewer export and `mtrack table` name the comet ending rate alike.
      put('comet_disappearance' + suffix, upper);
      put('comet_backgap_reappearance' + suffix, lower);
      if (!isNum(upper) && !isNum(lower)) put('comet_disappearance' + suffix, v.point);
      return;
    }
    put(prefix + '_unexplained_ends' + suffix, upper);
    put(prefix + '_backgap_linked' + suffix, lower);
    if (!isNum(upper) && !isNum(lower)) put(prefix + suffix, v.point);
  };
  const ending = comet ? 'comet_disappearance' : 'termination';
  const names = knownMode
    ? transitionQuantityNames(s)
    : {
      perTime: ending + '_per_growth_time',
      perLength: ending + '_per_growth_length',
      rescue: 'rescue',
    };
  rate('growth_rate_um_min', 'growth_rate');
  if (knownMode) rate('shrink_rate_um_min', 'shrink_rate');
  freq('catastrophe_freq_per_min', names.perTime, '1/min', '_per_min');
  // The two figures the Summary tab prints under the per-minute rate. They
  // keep the result's field names whatever the transition convention, except
  // that comet mode names the edge-excluded rate as Python's table does.
  const perMin = s.catastrophe_freq_per_min;
  if (perMin && typeof perMin === 'object') {
    add(comet ? 'comet_disappearance_excluding_border_per_min'
      : 'catastrophe_freq_excluding_border_per_min', perMin.excluding_border_terminations,
      '1/min', NaN, eventsShown);
    add('catastrophe_calibration_ratio', perMin.calibration_ratio, 'ratio', NaN, eventsShown);
  }
  freq('catastrophe_freq_per_um', names.perLength, '1/um', '_per_um');
  if (knownMode) freq('rescue_freq_per_min', names.rescue, '1/min', '_per_min');
  if (knownMode) add('dynamicity_um_min', s.dynamicity_um_min, 'um/min', NaN, growthShown);
  const pct = s.percent_time && typeof s.percent_time === 'object' ? s.percent_time : null;
  if (pct) {
    add('percent_time_growth', pct.growth, '%', NaN, eventsShown);
    add('percent_time_pause', pct.pause, '%', NaN, eventsShown);
    if (knownMode) add('percent_time_shrink', pct.shrink, '%', NaN, eventsShown);
  }
  return rows;
}

/** The run's two trust statuses and their lines, as `qc.trust` holds them.
 *  None for a result written before `qc.trust`. A block the page cannot read
 *  gets the status `unreadable`, so the blank values beside it are explained. */
function trustRows(model) {
  const rows = [];
  for (const [which, prefix] of [['growth', 'growth_rate'], ['events', 'event_rates']]) {
    if (trustUnreadable(model)) {
      rows.push([prefix + '_trust_status', 'unreadable', 'text', NaN]);
      rows.push([prefix + '_trust_line', 'qc.trust in this result cannot be read', 'text', NaN]);
      continue;
    }
    const entry = trustEntry(model, which);
    if (!entry) continue;
    rows.push([prefix + '_trust_status', entry.status, 'text', NaN]);
    rows.push([prefix + '_trust_line', entry.line, 'text', NaN]);
  }
  return rows;
}

/** After curation edits, in place of the run's rates: the median and count of
 *  the growth (and shrink) segments of the tracks in scope that are not
 *  rejected, the run's growth-rate status, and one line saying that applying
 *  the log in Python gives the measured value. After a geometry edit the
 *  edited tracks have no phases, so the values are blank. */
function keptRateRows(model, tracks) {
  const rows = [];
  if (!model.calib.physical) return rows;
  const stale = rateScope(model) === 'stale';
  const shown = quantityShown(model, 'growth') && !stale;
  const kept = tracks.filter((t) => t.status !== STATUS_REJECTED);
  const kinds = model.cometMode === false
    ? [['growth', 'growth_rate'], ['shrink', 'shrink_rate']] : [['growth', 'growth_rate']];
  for (const [kind, prefix] of kinds) {
    const values = [];
    let contributing = 0;
    for (const t of kept) {
      const v = (t.segments || []).filter((s) => s.kind === kind && isNum(s.speedUmMin))
        .filter((s) => kind !== 'growth' || s.countsForRate !== false) // the rate's segments
        .map((s) => Math.abs(s.speedUmMin));
      if (v.length) contributing++;
      values.push(...v);
    }
    if (kind === 'shrink' && !values.length) continue;
    rows.push([prefix + '_median_um_min', shown && values.length ? median(values) : '', 'um/min', contributing, 'viewer']);
    rows.push([prefix + '_n_segments', shown ? values.length : '', 'segments', contributing, 'viewer']);
  }
  const entry = trustEntry(model, 'growth');
  if (trustUnreadable(model)) rows.push(['growth_rate_trust_status', 'unreadable', 'text', NaN, 'python_run']);
  else if (entry) rows.push(['growth_rate_trust_status', entry.status, 'text', NaN, 'python_run']);
  rows.push(['growth_rate_trust_line', stale
    ? 'Rates pending: edited tracks have no phases until the curation log is applied in Python.'
    : 'Rates from the kept segments, computed here; applying the curation log in Python gives the measured value.',
  'text', NaN, 'viewer']);
  return rows;
}

/** A text cell. Quoted, with inner quotes doubled, only when it holds a comma
 *  or a quote; a line break becomes a space, so each row stays one line. */
function csvText(value) {
  const text = String(value).replace(/[\r\n]+/g, ' ');
  return /[",]/.test(text) ? '"' + text.replace(/"/g, '""') + '"' : text;
}

/** Long-format summary: one quantity per row, its unit in its own column.
 *
 *  Rows marked `viewer` are computed here over exactly the tracks in scope.
 *  Rows marked `python_run` are the result's own run summary; they describe
 *  every analysed track, so they appear only in the all-tracks file, and not
 *  at all once this session has curation edits the run summary predates;
 *  then every file carries the kept segments' rates (`keptRateRows`). */
export function scopedSummaryCsv(model, tracks, scope) {
  requireExportable(model);
  const rows = [];
  const count = (status) => tracks.filter((t) => (t.status || STATUS_UNREVIEWED) === status).length;
  const n = tracks.length;
  rows.push(['n_tracks', n, 'tracks', n, 'viewer']);
  rows.push(['n_verified', count(STATUS_VERIFIED), 'tracks', n, 'viewer']);
  rows.push(['n_rejected', count(STATUS_REJECTED), 'tracks', n, 'viewer']);
  rows.push(['n_unreviewed', count(STATUS_UNREVIEWED), 'tracks', n, 'viewer']);
  rows.push(['n_points', tracks.reduce((a, t) => a + (t.stats.n_points || 0), 0), 'points', n, 'viewer']);
  rows.push(['n_gap_points', tracks.reduce((a, t) => a + (t.stats.n_gaps || 0), 0), 'points', n, 'viewer']);
  const duration = medianOf(tracks, (t) => (model.calib.hasTemporal ? t.stats.duration_s : NaN));
  rows.push(['median_duration_s', duration.value, 's', duration.n, 'viewer']);
  const displacement = medianOf(tracks, (t) => (model.calib.hasSpatial ? t.stats.displacement_um : NaN));
  rows.push(['median_displacement_um', displacement.value, 'um', displacement.n, 'viewer']);
  // Beside a withheld rate the path-speed rows keep their n and lose their value.
  const speedShown = pathSpeedSummaryShown(model);
  const raw = medianOf(tracks, (t) => (model.calib.physical ? measuredSpeed(t) : NaN));
  rows.push(['median_raw_path_speed_um_min', speedShown ? raw.value : '', 'um/min', raw.n, 'viewer']);
  if (model.pathSpeedReport) {
    const eligible = medianOf(
      tracks.filter((t) => pathSpeedQcStatus(model, t) === 'eligible'),
      (t) => (model.calib.physical ? t.stats.mean_speed_um_min : NaN),
    );
    rows.push(['median_qc_eligible_path_speed_um_min', speedShown ? eligible.value : '', 'um/min', eligible.n, 'viewer']);
  }
  if (scope === 'all' && !model.curationPending) {
    for (const row of trustRows(model)) rows.push([row[0], row[1], row[2], row[3], 'python_run']);
    for (const row of runSummaryRows(model)) rows.push([row[0], row[1], row[2], row[3], 'python_run']);
  } else if (model.curationPending) {
    for (const row of keptRateRows(model, tracks)) rows.push(row);
  }
  const lines = [exportColumnHeader('summary')];
  for (const row of rows) {
    lines.push([
      row[0],
      typeof row[1] === 'string' ? csvText(row[1]) : csvCell(row[1]),
      row[2],
      isNum(row[3]) ? String(Math.round(row[3])) : '',
      row[4],
      scope,
    ].join(','));
  }
  return lines.join('\n') + '\n';
}

export function summaryRowCount(model, tracks, scope) {
  return scopedSummaryCsv(model, tracks, scope).split('\n').length - 2;
}
