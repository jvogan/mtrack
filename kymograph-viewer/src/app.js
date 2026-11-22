/* mtrack kymograph review viewer.
 *
 * This file is deliberately a classic script. The build copies it unchanged
 * into a Python module so the artifact can run without a network or package
 * manager. Data reaches the DOM only through textContent/value and canvas APIs.
 */
(function () {
  'use strict';

  const SCHEMA = 'mtrack.kymograph.v1';
  const REVIEW_SCHEMA = 'mtrack.kymograph.review.v1';
  const MAX_ROIS = 8;
  const MAX_FLOATS_PER_ROI = 8_000_000;
  const MAX_FLOATS = 12_000_000;
  const MAX_TOTAL_BYTES = 48_000_000 + 32 * 1024 * 1024;
  const MAX_PNG_BYTES = 32 * 1024 * 1024;
  const MAX_INSET_MOVIE_BYTES = 2 * 1024 * 1024;
  const INSET_MOVIE_LONG_SIDE_PX = 192;
  const MOVIE_FPS = 12;
  const CHAT_COPIED = 'Copied. Paste it into the chat.';
  const FIJI_RESAMPLED = 'This movie has rectangular pixels. Draw the line on the original movie in Fiji.';
  // A compressed PNG can be tiny while its decoded RGBA surface is enormous.
  // Keep one projection under roughly 256 MiB after browser decode.
  const MAX_PROJECTION_PIXELS = 64 * 1024 * 1024;
  // The record contract permits a million measurements. Keep accepting and
  // exporting all of them, but bound synchronous DOM/canvas presentation.
  const MAX_RENDERED_MEASUREMENTS = 2_000;
  const DIGEST_RE = /^sha256:[0-9a-f]{64}$/;
  const HEX = '0123456789abcdef';
  const MARKERS = new Set(['lattice', 'labelled_tip', 'comet', 'unknown']);
  const ENDS = new Set(['plus', 'minus', 'unknown']);
  const DIRECTIONS = new Set(['start_to_end', 'end_to_start', 'unknown']);
  const REVIEW_STATES = new Set(['proposed', 'accepted', 'rejected']);
  const ROI_SOURCES = new Set(['manual', 'track_axis', 'auto_ridge']);
  const INTERPOLATIONS = new Set(['nearest', 'linear', 'cubic']);
  const REDUCERS = new Set(['mean', 'max', 'sum']);
  const PROJECTIONS = new Set(['max', 'mean', 'std', 'sum']);
  const CALIBRATION_SOURCES = new Set(['metadata', 'user', 'assumed']);
  const AXIS_INTERPRETATION_SOURCES = new Set(['metadata', 'user', 'inferred']);
  const Z_REDUCTIONS = new Set(['max', 'mean', 'middle']);
  const SOURCE_KEYS = [
    'axes_override',
    'axis_interpretation_source',
    'calibration_source',
    'channel',
    'dtype',
    'effective_axes',
    'filename',
    'frame_interval_calibration_source',
    'frame_interval_s',
    'height_px',
    'n_frames',
    'path',
    'pixel_size_calibration_source',
    'pixel_size_um',
    'raw_axes',
    'sha256',
    'source_frame_indices',
    'source_n_frames',
    'width_px',
    'z_reduction',
  ];
  const ROOT_KEYS = [
    'generated_at',
    'kymograph_id',
    'measurements',
    'mtrack_version',
    'observation',
    'params',
    'projection',
    'qc',
    'rois',
    'schema',
    'source',
    'summary',
  ];
  const OBSERVATION_KEYS = ['end', 'marker_mode'];
  const PARAM_KEYS = [
    'channel',
    'execution',
    'image_stage',
    'interpolation',
    'projection',
    'reduce',
    'roi_mode',
    'roi_selection',
    'step_px',
    'width_px',
  ];
  const EXECUTION_KEYS = [
    'dependencies',
    'implementation',
    'parameter_profile_sha256',
    'platform',
    'python_version',
    'semantic_version',
    'source_dirty',
    'source_revision',
    'source_tree_sha256',
  ];
  const PROJECTION_KEYS = [
    'contrast',
    'data_url',
    'encoding',
    'height_px',
    'image_stage',
    'method',
    'sha256',
    'width_px',
  ];
  const CONTRAST_KEYS = ['hi', 'invert', 'lo'];
  const ROI_KEYS = [
    'axes',
    'coords_yx',
    'direction_source',
    'growth_direction',
    'id',
    'label',
    'length_px',
    'review_status',
    'sampling',
    'source',
    'source_track_id',
    'step_px',
    'vertices_yx',
    'width_px',
  ];
  const SAMPLING_KEYS = [
    'byte_count',
    'data_base64',
    'display',
    'dtype',
    'frame_indices',
    'intensity_sha256',
    'interpolation',
    'reduce',
    'shape',
  ];
  const DISPLAY_KEYS = ['hi', 'invert', 'lo'];
  const AXES_KEYS = ['distance', 'time'];
  const AXIS_KEYS = ['physical', 'unit', 'values'];
  const SUMMARY_KEYS = ['n_measurements', 'n_rois', 'status'];
  const LINE_SELECTION_KEYS = ['mode'];
  const TRACK_SELECTION_KEYS = [
    'coordinate_fields',
    'extend_fraction',
    'extend_px',
    'geometry',
    'include_gap_points',
    'mode',
    'sample_all_frames',
    'source_result_id',
    'source_result_path',
    'track_ids',
  ];
  const AUTO_SELECTION_KEYS = [
    'extend_px',
    'min_separation_px',
    'mode',
    'n_lines_requested',
    'ridge',
    'straight',
  ];
  const RIDGE_KEYS = [
    'black_ridges',
    'method',
    'min_length_px',
    'min_size_px',
    'noise_floor_sd',
    'sigmas_px',
    'simplify_eps_px',
    'threshold_spec',
    'threshold_value',
  ];
  const MEASUREMENT_KEYS = [
    'classification',
    'classification_note',
    'distance_px',
    'distance_um',
    'duration_s',
    'elapsed_frames',
    'end',
    'growth_axis_rate',
    'growth_axis_slope_px_per_frame',
    'growth_axis_speed_um_min',
    'id',
    'rate',
    'roi_id',
    'slope_px_per_frame',
    'source',
    'speed_um_min',
    'start',
  ];
  const ENDPOINT_KEYS = [
    'column',
    'distance_px',
    'distance_um',
    'frame',
    'row',
    'time_s',
  ];
  const RATE_KEYS = ['unit', 'value'];
  // The canvas draws its own text, so it has to name a family, and it must be
  // the family the document is using or the axis labels and the page disagree
  // on a machine that happens to have one of them installed. This string is the
  // same characters as --mt-font in style.css, which --mk-sans aliases; the
  // smoke test reads it back out of a live artifact and fails if they drift.
  // Every canvas label, numbers included, is in this one sans face. No web
  // font can close the gap instead: the artifact ships font-src 'none' and
  // Chromium blocks even a data: face.
  const SANS_STACK =
    'system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif';
  const sansFont = (spec) => spec + ' ' + SANS_STACK;
  const CLASSIFICATION_LABELS = {
    unclassified: 'Unclassified',
    growth: 'Growth',
    pause: 'Pause',
    shrink: 'Shrinkage',
  };
  // Marks on the kymograph are coloured by reviewer classification. The draft
  // keeps the dashed accent so an uncommitted line never reads as saved.
  //
  // growth and pause are the tracking viewer's SEGMENT_COLORS exactly, so those
  // two phases read the same in both viewers. shrink is `#e55a32` here against
  // `#E4572E` there — ΔE 1.61 under normal vision, imperceptible, and worth
  // reconciling but not a divergence anyone can see. `unclassified` has no
  // counterpart at all: SEGMENT_COLORS has no such key, which is exactly how it
  // came to be the one mark nobody ever re-derived. The imagery is always on
  // the black matte whatever the page theme, so the canvas takes the dark
  // values in both. The contrast figures below are against that matte,
  // #090a0c, and the page backgrounds #ffffff and #17191d.
  const CLASSIFICATION_COLORS = {
    unclassified: '#5e72af',
    growth: '#00A878',
    pause: '#679FC9',
    shrink: '#e55a32',
  };
  // Pause and unclassified marks use a 1.25 px stroke and a hollow endpoint. Growth and
  // shrink use 2.0 px strokes. Against the #090a0c matte, contrast times stroke width is
  // 12.96 for growth (6.48:1), 11.02 for shrink (5.51:1) and 8.70 for pause (6.96:1).
  //
  // `makeIntensityCanvas` writes an achromatic raster. The marks use chroma to remain
  // visible over bright streaks. On the EB3 kymograph after a 9 px blur, peak chromatic
  // residual in the line's midsection is 15 for growth (#00A878), 24 for shrink (#e55a32)
  // and 9 for unclassified (#5e72af), compared to 1 on the bare plot.
  //
  // Unclassified has a contrast ratio of 4.25:1 against the imagery and 4.66:1 and 3.77:1
  // against the two page backgrounds. Its indigo hue near 285 retains chroma under all
  // three colour-vision simulations. Its minimum C* is 36.0, compared with 11.8 for growth
  // and 10.0 for pause.
  const QUIET_CLASSIFICATIONS = new Set(['pause', 'unclassified']);
  // The ROI centreline, sample-band edges and draft segment are white with a dark rim so
  // they remain visible across the greyscale raster. Phase and warning colours keep their
  // own meanings.
  const DRAFT_COLOR = '#ffffff';
  // Streak direction along the path, A (first vertex) to B (last). Colour,
  // lightness and line style all carry it, so a reader who cannot tell red from
  // green still reads the direction; the safe palette swaps to blue and orange.
  // The pair is the tracking viewer's away and toward (viewer/src/colors.js,
  // DIRECTION_COLORS): light green, dark red.
  const DIRECTION_PALETTES = {
    standard: { ab: '#5BD88F', ba: '#D5333A' },
    safe: { ab: '#56B4E9', ba: '#E69F00' },
  };
  const DIRECTION_DASH = { ab: [], ba: [9, 5] };
  const DIRECTION_WORDS = { ab: 'start to end', ba: 'end to start' };
  const NOT_MEASURED_INK = '#9aa1ab';
  // With this many streaks on one path the speed labels collide: only the
  // picked streak and the tracked comet keep a label.
  const LABEL_ALL_BELOW = 15;
  const OVERLAY_INK = '#ffffff';
  const OVERLAY_RIM = 'rgba(0, 0, 0, .8)';
  // The halo under each piece of the tracked comet.
  const TRACKED_HALO = 'rgba(255, 255, 255, .9)';
  // Canvas chrome. The imagery sits on the black matte (--mt-matte) whatever
  // the page theme, so none of these follow data-theme. Text is white or
  // light grey on a 60%-black plate and never smaller than 13px.
  const MATTE = '#090a0c';
  const CANVAS_INK = '#ffffff';
  const CANVAS_INK_2 = '#c3c8d0';
  const CANVAS_RULE = 'rgba(255, 255, 255, .38)';
  const CANVAS_PLATE = 'rgba(0, 0, 0, .6)';
  const CANVAS_WARN = '#f0c36a';
  // The A and B end markers keep the colours they have always had.
  const END_MARK_INK = '#eaf2ed';
  const END_MARK_FILL = 'rgba(8,10,9,.82)';
  // The review sequence, in the order the page is laid out. Each entry names
  // the control the strip jumps to, so the numbered steps and the page cannot
  // drift apart. `hint` opens the status sentence under the strip while the
  // step is the current one.
  const STEP_DEFS = [
    { label: 'Choose ROI', target: 'roi', hint: 'Choose the ROI to review' },
    {
      label: 'Check path',
      target: 'projection',
      hint: 'Compare the centreline and band with the projection',
    },
    {
      label: 'Decide ROI',
      target: 'direction',
      hint: 'Accept or reject this ROI and set its growth direction',
    },
    {
      label: 'Read kymograph',
      target: 'kymograph',
      hint: 'Read the sampled intensity; adjust the display range if it helps',
    },
    {
      label: 'Draw segment',
      target: 'endpoints',
      hint: 'Drag across the kymograph or type the four endpoint fields',
    },
    { label: 'Set phase', target: 'classification', hint: 'Choose a phase for each segment' },
    // Not "export": the artifact is inlined into a classic script, and the
    // builder rejects a line that begins with an import or export keyword.
    {
      label: 'Export review',
      target: 'exportReview',
      hint: 'Export the review JSON, then apply it in Python',
    },
  ];
  const STEP_STATE_WORDS = {
    done: 'done',
    now: 'current step',
    todo: 'not started',
    blocked: 'unavailable',
  };
  // The display window is derived here rather than trusted from the record, so
  // a record whose stored window is the raw min/max still opens on a stretch.
  // The preset control reaches the record window and the full raw range.
  const DISPLAY_PERCENTILES = [0.01, 0.995];

  class KymographError extends Error {
    constructor(message) {
      super(message);
      this.name = 'KymographError';
    }
  }

  function fail(message) {
    throw new KymographError(message);
  }

  function isPlainObject(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
    const proto = Object.getPrototypeOf(value);
    return proto === Object.prototype || proto === null;
  }

  function object(value, path) {
    if (!isPlainObject(value)) fail(path + ' must be an object.');
    return value;
  }

  function exactKeys(value, path, required, optional = []) {
    object(value, path);
    const actual = Object.keys(value).sort();
    const extra = optional.filter((key) => Object.hasOwn(value, key));
    const expected = extra.length ? [...required, ...extra].sort() : required;
    if (
      actual.length !== expected.length ||
      actual.some((key, index) => key !== expected[index])
    ) {
      fail(path + ' must contain exactly ' + expected.join(', ') + '.');
    }
    return value;
  }

  function array(value, path, min, max) {
    if (!Array.isArray(value)) fail(path + ' must be an array.');
    if (value.length < min || value.length > max) {
      fail(path + ' must contain ' + min + '–' + max + ' items.');
    }
    return value;
  }

  function string(value, path, maxLength, allowEmpty) {
    if (typeof value !== 'string') fail(path + ' must be a string.');
    if ((!allowEmpty && !value.length) || value.length > maxLength) {
      fail(path + ' has an invalid length.');
    }
    return value;
  }

  function isoTimestamp(value, path) {
    string(value, path, 64, false);
    const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(?:Z|\+00(?::?00)?)$/u.exec(value);
    if (!match) fail(path + ' must be a timezone-aware UTC ISO timestamp.');
    const [year, month, day, hour, minute, second] = match.slice(1, 7).map(Number);
    const daysInMonth = month >= 1 && month <= 12
      ? new Date(Date.UTC(year, month, 0)).getUTCDate()
      : 0;
    if (
      year < 1 || day < 1 || day > daysInMonth || hour > 23 || minute > 59 ||
      second > 59 || !Number.isFinite(Date.parse(value))
    ) {
      fail(path + ' must be a valid timezone-aware UTC ISO timestamp.');
    }
    return value;
  }

  function finite(value, path, min, max) {
    if (typeof value !== 'number' || !Number.isFinite(value) || value < min || value > max) {
      fail(path + ' must be a finite number from ' + min + ' to ' + max + '.');
    }
    return value;
  }

  function integer(value, path, min, max) {
    if (!Number.isSafeInteger(value) || value < min || value > max) {
      fail(path + ' must be a safe integer from ' + min + ' to ' + max + '.');
    }
    return value;
  }

  function enumValue(value, path, allowed) {
    if (!allowed.has(value)) fail(path + ' has unsupported value "' + String(value) + '".');
    return value;
  }

  function digest(value, path) {
    string(value, path, 71, false);
    if (!DIGEST_RE.test(value)) fail(path + ' must be sha256 followed by 64 lowercase hex digits.');
    return value;
  }

  function optionalCalibration(value, path) {
    if (value === null) return null;
    return finite(value, path, Number.MIN_VALUE, 1e9);
  }

  function calibrationSource(value, path, allowNull) {
    if (allowNull && value === null) return null;
    return enumValue(value, path, CALIBRATION_SOURCES);
  }

  function optionalSourceAxes(value, path) {
    if (value === null) return null;
    const yCount = typeof value === 'string'
      ? [...value].filter(axis => axis === 'Y').length : 0;
    const xCount = typeof value === 'string'
      ? [...value].filter(axis => axis === 'X').length : 0;
    const repeated = typeof value === 'string' && [...new Set(value)].some(
      axis => axis !== 'Q' && value.indexOf(axis) !== value.lastIndexOf(axis),
    );
    if (
      typeof value !== 'string' || value.length > 64 || !/^[A-Z]+$/u.test(value) ||
      yCount !== 1 || xCount !== 1 || repeated
    ) {
      fail(
        path + ' must be null or at most 64 uppercase ASCII axis letters ' +
        'containing exactly one Y and one X; only Q may repeat.',
      );
    }
    return value;
  }

  function validateSource(source) {
    exactKeys(source, 'source', SOURCE_KEYS, ['pixel_resample']);
    if (source.filename !== null) string(source.filename, 'source.filename', 2048, false);
    if (source.path !== null) string(source.path, 'source.path', 16384, false);
    if (source.sha256 !== null) digest(source.sha256, 'source.sha256');
    integer(source.n_frames, 'source.n_frames', 1, 10_000_000);
    integer(source.source_n_frames, 'source.source_n_frames', source.n_frames, 10_000_000);
    const sourceFrames = array(
      source.source_frame_indices,
      'source.source_frame_indices',
      source.n_frames,
      source.n_frames,
    );
    for (let index = 0; index < sourceFrames.length; index++) {
      integer(
        sourceFrames[index],
        'source.source_frame_indices[' + index + ']',
        0,
        source.source_n_frames - 1,
      );
      if (index && sourceFrames[index] <= sourceFrames[index - 1]) {
        fail('source.source_frame_indices must be strictly increasing.');
      }
    }
    integer(source.height_px, 'source.height_px', 1, 100_000);
    integer(source.width_px, 'source.width_px', 1, 100_000);
    if (Object.hasOwn(source, 'pixel_resample')) {
      const path = 'source.pixel_resample';
      const resample = exactKeys(source.pixel_resample, path, ['axis', 'factor', 'method', 'source_shape_yx']);
      const [height, width] = array(resample.source_shape_yx, path + '.source_shape_yx', 2, 2)
        .map((value) => integer(value, path + ' source size', 1, 100_000));
      const axis = enumValue(resample.axis, path + '.axis', new Set(['X', 'Y']));
      const factor = finite(resample.factor, path + '.factor', 1, Number.MAX_VALUE);
      const alongY = axis === 'Y';
      const original = alongY ? height : width;
      const loaded = alongY ? source.height_px : source.width_px;
      const fixed = alongY ? width === source.width_px : height === source.height_px;
      if (factor <= 1 || resample.method !== 'linear interpolation along ' + axis || !fixed ||
          Math.floor((original - 1) * factor + 1e-9) + 1 !== loaded) {
        fail(path + ' disagrees with the loaded image size or interpolation.');
      }
    }
    string(source.dtype, 'source.dtype', 128, false);
    integer(source.channel, 'source.channel', 0, 100_000);
    if (source.z_reduction !== null) {
      if (typeof source.z_reduction === 'number') {
        integer(source.z_reduction, 'source.z_reduction', 0, Number.MAX_SAFE_INTEGER);
      } else {
        enumValue(source.z_reduction, 'source.z_reduction', Z_REDUCTIONS);
      }
    }
    const axes = optionalSourceAxes(source.axes_override, 'source.axes_override');
    const rawAxes = optionalSourceAxes(source.raw_axes, 'source.raw_axes');
    const effectiveAxes = optionalSourceAxes(source.effective_axes, 'source.effective_axes');
    const axisSource = source.axis_interpretation_source;
    if (axisSource !== null) {
      enumValue(axisSource, 'source.axis_interpretation_source', AXIS_INTERPRETATION_SOURCES);
      if (effectiveAxes === null) {
        fail('source.axis_interpretation_source requires source.effective_axes.');
      }
    }
    if (axes !== null) {
      if (effectiveAxes !== null && effectiveAxes !== axes) {
        fail('source.effective_axes must equal source.axes_override when an override was used.');
      }
      if (axisSource !== null && axisSource !== 'user') {
        fail('source.axis_interpretation_source must be user when an axes override was used.');
      }
      if (source.channel !== 0 && !axes.includes('C')) {
        fail('source.channel must be 0 when source.axes_override has no C axis.');
      }
      if (
        source.z_reduction !== null &&
        source.z_reduction !== 'max' &&
        !axes.includes('Z')
      ) {
        fail(
          'source.z_reduction must be null or "max" when ' +
          'source.axes_override has no Z axis.',
        );
      }
    }
    void rawAxes;
    optionalCalibration(source.pixel_size_um, 'source.pixel_size_um');
    optionalCalibration(source.frame_interval_s, 'source.frame_interval_s');
    calibrationSource(source.calibration_source, 'source.calibration_source', false);
    calibrationSource(
      source.pixel_size_calibration_source,
      'source.pixel_size_calibration_source',
      false,
    );
    calibrationSource(
      source.frame_interval_calibration_source,
      'source.frame_interval_calibration_source',
      false,
    );
  }

  function validateRoiSelection(selection, roiMode) {
    object(selection, 'params.roi_selection');
    if (selection.mode !== roiMode) fail('params.roi_selection.mode must match params.roi_mode.');
    if (roiMode === 'line') {
      exactKeys(selection, 'params.roi_selection', LINE_SELECTION_KEYS);
      return;
    }
    if (roiMode === 'track') {
      exactKeys(selection, 'params.roi_selection', TRACK_SELECTION_KEYS);
      digest(selection.source_result_id, 'params.roi_selection.source_result_id');
      if (selection.source_result_path !== null) {
        string(selection.source_result_path, 'params.roi_selection.source_result_path', 16384, false);
      }
      array(selection.track_ids, 'params.roi_selection.track_ids', 1, 8)
        .forEach((value, index) => integer(value, 'params.roi_selection.track_ids[' + index + ']', 0, 1e9));
      enumValue(
        selection.geometry,
        'params.roi_selection.geometry',
        new Set(['principal_axis', 'smoothed_track_path', 'track_shape']),
      );
      const fields = array(selection.coordinate_fields, 'params.roi_selection.coordinate_fields', 2, 2);
      if (fields[0] !== 'y_px' || fields[1] !== 'x_px') {
        fail('params.roi_selection.coordinate_fields must be ["y_px","x_px"].');
      }
      if (typeof selection.include_gap_points !== 'boolean') {
        fail('params.roi_selection.include_gap_points must be boolean.');
      }
      if (selection.extend_px !== null) {
        finite(selection.extend_px, 'params.roi_selection.extend_px', 0, 1e6);
      }
      finite(selection.extend_fraction, 'params.roi_selection.extend_fraction', 0, 100);
      if (typeof selection.sample_all_frames !== 'boolean') {
        fail('params.roi_selection.sample_all_frames must be boolean.');
      }
      return;
    }
    exactKeys(selection, 'params.roi_selection', AUTO_SELECTION_KEYS);
    const ridge = exactKeys(
      selection.ridge,
      'params.roi_selection.ridge',
      RIDGE_KEYS,
    );
    integer(selection.n_lines_requested, 'params.roi_selection.n_lines_requested', 1, MAX_ROIS);
    finite(selection.extend_px, 'params.roi_selection.extend_px', 0, 1e6);
    if (typeof selection.straight !== 'boolean') fail('params.roi_selection.straight must be boolean.');
    finite(selection.min_separation_px, 'params.roi_selection.min_separation_px', 0, 1e6);
    enumValue(ridge.method, 'params.roi_selection.ridge.method', new Set(['sato', 'frangi', 'meijering']));
    array(ridge.sigmas_px, 'params.roi_selection.ridge.sigmas_px', 1, 128)
      .forEach((value, index) => finite(value, 'params.roi_selection.ridge.sigmas_px[' + index + ']', Number.MIN_VALUE, 1e6));
    if (ridge.black_ridges !== false) fail('params.roi_selection.ridge.black_ridges must be false.');
    finite(ridge.threshold_value, 'params.roi_selection.ridge.threshold_value', -1e30, 1e30);
    if (
      ridge.threshold_spec !== null &&
      typeof ridge.threshold_spec !== 'string' &&
      typeof ridge.threshold_spec !== 'number'
    ) {
      fail('params.roi_selection.ridge.threshold_spec must be null, string, or number.');
    }
    if (typeof ridge.threshold_spec === 'number') {
      finite(ridge.threshold_spec, 'params.roi_selection.ridge.threshold_spec', -1e30, 1e30);
    } else if (typeof ridge.threshold_spec === 'string') {
      string(ridge.threshold_spec, 'params.roi_selection.ridge.threshold_spec', 512, true);
    }
    finite(ridge.noise_floor_sd, 'params.roi_selection.ridge.noise_floor_sd', 0, 1e30);
    finite(ridge.min_length_px, 'params.roi_selection.ridge.min_length_px', 0, 1e9);
    integer(ridge.min_size_px, 'params.roi_selection.ridge.min_size_px', 1, 1e9);
    finite(ridge.simplify_eps_px, 'params.roi_selection.ridge.simplify_eps_px', 0, 1e9);
  }

  function validateParams(params) {
    exactKeys(
      params,
      'params',
      Object.hasOwn(params, 'execution')
        ? PARAM_KEYS
        : PARAM_KEYS.filter(key => key !== 'execution'),
    );
    const roiMode = enumValue(params.roi_mode, 'params.roi_mode', new Set(['line', 'track', 'auto']));
    enumValue(params.projection, 'params.projection', PROJECTIONS);
    finite(params.width_px, 'params.width_px', Number.MIN_VALUE, 100_000);
    finite(params.step_px, 'params.step_px', Number.MIN_VALUE, 100_000);
    enumValue(params.interpolation, 'params.interpolation', INTERPOLATIONS);
    enumValue(params.reduce, 'params.reduce', REDUCERS);
    if (params.image_stage !== 'loaded') fail('params.image_stage must be "loaded".');
    integer(params.channel, 'params.channel', 0, 100_000);
    if (Object.hasOwn(params, 'execution')) {
      const execution = exactKeys(params.execution, 'params.execution', EXECUTION_KEYS);
      string(execution.semantic_version, 'params.execution.semantic_version', 64, true);
      if (execution.source_revision !== null) {
        string(execution.source_revision, 'params.execution.source_revision', 40, true);
        if (!/^[a-f0-9]{40}$/u.test(execution.source_revision)) {
          fail('params.execution.source_revision must be a 40-character Git hash or null.');
        }
      }
      if (execution.source_dirty !== null && typeof execution.source_dirty !== 'boolean') {
        fail('params.execution.source_dirty must be boolean or null.');
      }
      for (const key of ['source_tree_sha256', 'parameter_profile_sha256']) {
        string(execution[key], 'params.execution.' + key, 64, true);
        if (!/^[a-f0-9]{64}$/u.test(execution[key])) {
          fail('params.execution.' + key + ' must be a SHA-256 hex digest.');
        }
      }
      for (const key of ['python_version', 'platform', 'implementation']) {
        string(execution[key], 'params.execution.' + key, 4096, true);
      }
      const dependencies = object(execution.dependencies, 'params.execution.dependencies');
      if (Object.keys(dependencies).length === 0) {
        fail('params.execution.dependencies must be non-empty.');
      }
      for (const [name, version] of Object.entries(dependencies)) {
        string(name, 'params.execution dependency name', 256, true);
        if (version !== null) string(version, 'params.execution.dependencies.' + name, 256, true);
      }
    }
    validateRoiSelection(params.roi_selection, roiMode);
  }

  function strictBase64(value, path, maxBytes) {
    string(value, path, Math.ceil(maxBytes / 3) * 4 + 8, true);
    // Linear checks only. The former single pattern repeated a group with `*`
    // across the whole payload, and V8 recursed once per group: a valid
    // 1500 × 1589 ROI (2.4M floats, 12.7 MB of base64, inside the contract's
    // 8M-per-ROI limit) failed to open with "Maximum call stack size exceeded".
    // Same rule: whole quartets of the base64 alphabet, with '=' only as one
    // or two trailing padding characters.
    const pad = value.indexOf('=');
    if (
      value.length % 4 !== 0 ||
      /[^A-Za-z0-9+/=]/.test(value) ||
      (pad >= 0 && (pad < value.length - 2 || /[^=]/.test(value.slice(pad)) ||
        ('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'.indexOf(value[pad - 1]) &
          (value.length - pad === 2 ? 15 : 3))))
    ) {
      fail(path + ' is not canonical base64.');
    }
    let binary;
    try {
      binary = atob(value);
    } catch {
      fail(path + ' could not be decoded.');
    }
    if (binary.length > maxBytes) fail(path + ' exceeds the decoded byte limit.');
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    return bytes;
  }

  function validateProjection(projection, source) {
    exactKeys(projection, 'projection', PROJECTION_KEYS);
    enumValue(projection.method, 'projection.method', PROJECTIONS);
    if (projection.image_stage !== 'loaded') fail('projection.image_stage must be "loaded".');
    integer(projection.width_px, 'projection.width_px', 1, 100_000);
    integer(projection.height_px, 'projection.height_px', 1, 100_000);
    if (projection.width_px * projection.height_px > MAX_PROJECTION_PIXELS) {
      fail(
        'projection dimensions exceed the decoded-pixel limit of ' +
        MAX_PROJECTION_PIXELS + ' pixels.',
      );
    }
    if (projection.width_px !== source.width_px || projection.height_px !== source.height_px) {
      fail('projection dimensions must match source dimensions.');
    }
    if (projection.encoding !== 'png') fail('projection.encoding must be "png".');
    digest(projection.sha256, 'projection.sha256');
    string(projection.data_url, 'projection.data_url', Math.ceil(MAX_PNG_BYTES / 3) * 4 + 64, false);
    const prefix = 'data:image/png;base64,';
    if (!projection.data_url.startsWith(prefix)) {
      fail('projection.data_url must be a base64 PNG data URL.');
    }
    const bytes = strictBase64(
      projection.data_url.slice(prefix.length),
      'projection.data_url',
      MAX_PNG_BYTES,
    );
    if (
      bytes.length < 24 ||
      bytes[0] !== 137 || bytes[1] !== 80 || bytes[2] !== 78 || bytes[3] !== 71 ||
      bytes[4] !== 13 || bytes[5] !== 10 || bytes[6] !== 26 || bytes[7] !== 10
    ) {
      fail('projection.data_url does not contain a PNG file.');
    }
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    if (
      view.getUint32(16, false) !== projection.width_px ||
      view.getUint32(20, false) !== projection.height_px
    ) {
      fail('projection PNG dimensions do not match projection metadata.');
    }
    const contrast = exactKeys(
      projection.contrast,
      'projection.contrast',
      CONTRAST_KEYS,
    );
    finite(contrast.lo, 'projection.contrast.lo', -1e30, 1e30);
    finite(contrast.hi, 'projection.contrast.hi', -1e30, 1e30);
    if (!(contrast.hi > contrast.lo)) fail('projection.contrast.hi must be greater than lo.');
    if (typeof contrast.invert !== 'boolean') fail('projection.contrast.invert must be boolean.');
    return bytes;
  }

  function pointList(value, path, min, max, source) {
    const points = array(value, path, min, max);
    for (let index = 0; index < points.length; index++) {
      const point = array(points[index], path + '[' + index + ']', 2, 2);
      finite(point[0], path + '[' + index + '][0]', 0, source.height_px - 1);
      finite(point[1], path + '[' + index + '][1]', 0, source.width_px - 1);
    }
    return points;
  }

  function validateAxes(axes, shape, roi, source) {
    if (axes === undefined) fail('roi.axes is required.');
    exactKeys(axes, 'roi.axes', AXES_KEYS);
    const distance = exactKeys(
      axes.distance,
      'roi.axes.distance',
      AXIS_KEYS,
    );
    const time = exactKeys(axes.time, 'roi.axes.time', AXIS_KEYS);
    enumValue(distance.unit, 'roi.axes.distance.unit', new Set(['µm', 'px']));
    enumValue(time.unit, 'roi.axes.time.unit', new Set(['s', 'frame']));
    if (typeof distance.physical !== 'boolean' || typeof time.physical !== 'boolean') {
      fail('roi.axes physical fields must be boolean.');
    }
    if (distance.physical !== (distance.unit === 'µm')) {
      fail('roi.axes.distance physical flag and unit disagree.');
    }
    if (time.physical !== (time.unit === 's')) {
      fail('roi.axes.time physical flag and unit disagree.');
    }
    const dv = array(distance.values, 'roi.axes.distance.values', shape[1], shape[1]);
    const tv = array(time.values, 'roi.axes.time.values', shape[0], shape[0]);
    for (let i = 0; i < dv.length; i++) {
      finite(dv[i], 'roi.axes.distance.values[' + i + ']', -1e30, 1e30);
      if (i === 0 && Math.abs(dv[i]) > 1e-9) fail('roi.axes.distance.values must start at 0.');
      if (i && !(dv[i] > dv[i - 1])) fail('roi.axes.distance.values must be strictly increasing.');
    }
    for (let i = 0; i < tv.length; i++) {
      finite(tv[i], 'roi.axes.time.values[' + i + ']', -1e30, 1e30);
      if (i && !(tv[i] > tv[i - 1])) fail('roi.axes.time.values must be strictly increasing.');
    }
    const spatial = physicalAxis(source.pixel_size_um, source.pixel_size_calibration_source);
    const temporal = physicalAxis(source.frame_interval_s, source.frame_interval_calibration_source);
    if (distance.physical && !spatial) fail('Physical distance axis requires calibrated source.pixel_size_um.');
    if (time.physical && !temporal) fail('Physical time axis requires calibrated source.frame_interval_s.');
    for (let i = 0; i < dv.length; i++) {
      const expected = i * roi.step_px * (distance.physical ? source.pixel_size_um : 1);
      const tolerance = Math.max(1e-7, Math.abs(expected) * 1e-6);
      if (Math.abs(dv[i] - expected) > tolerance) {
        fail('roi.axes.distance.values disagree with roi.step_px and calibration.');
      }
    }
    for (let i = 0; i < tv.length; i++) {
      const expected = roi.sampling.frame_indices[i] * (time.physical ? source.frame_interval_s : 1);
      const tolerance = Math.max(1e-7, Math.abs(expected) * 1e-6);
      if (Math.abs(tv[i] - expected) > tolerance) {
        fail('roi.axes.time.values disagree with frame_indices and calibration.');
      }
    }
    return axes;
  }

  function validateInsetMovie(roi, path, source, remainingBytes) {
    const movie = exactKeys(roi.inset_movie, path, [
      'bounds_yx', 'data_base64', 'height_px', 'row_stride', 'sha256', 'width_px',
    ]);
    const [top, left, bottom, right] = array(movie.bounds_yx, path + '.bounds_yx', 4, 4)
      .map((value) => integer(value, path + '.bounds_yx edge', 0, 100_000));
    const h = bottom - top;
    const w = right - left;
    if (h <= 0 || w <= 0 || bottom > source.height_px || right > source.width_px ||
        roi.vertices_yx.some(([y, x]) => y + 0.5 < top || y + 0.5 >= bottom || x + 0.5 < left || x + 0.5 >= right)) {
      fail(path + '.bounds_yx must contain the line inside the source image.');
    }
    const longSide = Math.max(h, w);
    const limit = Math.min(longSide, INSET_MOVIE_LONG_SIDE_PX);
    const displaySize = (size) => Math.max(1, Math.round(size * limit / longSide));
    if (movie.height_px !== displaySize(h) || movie.width_px !== displaySize(w)) {
      fail(path + ' dimensions disagree with its crop.');
    }
    const last = roi.sampling.shape[0] - 1;
    const stride = integer(movie.row_stride, path + '.row_stride', 1, Math.max(1, last));
    const count = Math.ceil(last / stride) + 1;
    const length = count * movie.height_px * movie.width_px;
    if (length > remainingBytes) fail(path + ' exceeds the record’s decoded byte limit.');
    digest(movie.sha256, path + '.sha256');
    const bytes = strictBase64(movie.data_base64, path + '.data_base64', length);
    if (bytes.byteLength !== length) fail(path + '.data_base64 length disagrees with its dimensions and stride.');
    return {
      bytes, count, stride, last,
      width: movie.width_px, height: movie.height_px, view: { x: left, y: top, w, h },
    };
  }

  function validateRoi(roi, index, source, seenIds, remainingInsetBytes) {
    const path = 'rois[' + index + ']';
    exactKeys(roi, path, ROI_KEYS, ['inset_movie', 'mark_name']);
    integer(roi.id, path + '.id', 0, 1e9);
    if (seenIds.has(roi.id)) fail('ROI ids must be unique.');
    seenIds.add(roi.id);
    string(roi.label, path + '.label', 1024, false);
    enumValue(roi.source, path + '.source', ROI_SOURCES);
    if (Object.hasOwn(roi, 'mark_name')) {
      const name = string(roi.mark_name, path + '.mark_name', 64, false);
      if (/[\s·\p{Cc}\p{Cf}\p{Cs}]/u.test(name) || roi.source !== 'manual') {
        fail(path + '.mark_name must be a single mark name on a manual line.');
      }
    }
    enumValue(roi.review_status, path + '.review_status', REVIEW_STATES);
    if (roi.source_track_id !== null) {
      integer(roi.source_track_id, path + '.source_track_id', 0, 1e9);
    }
    pointList(roi.vertices_yx, path + '.vertices_yx', 2, 100_000, source);
    const sampling = exactKeys(
      roi.sampling,
      path + '.sampling',
      SAMPLING_KEYS,
    );
    const shape = array(sampling.shape, path + '.sampling.shape', 2, 2);
    const rows = integer(shape[0], path + '.sampling.shape[0]', 1, source.n_frames);
    const cols = integer(
      shape[1],
      path + '.sampling.shape[1]',
      2,
      MAX_FLOATS_PER_ROI,
    );
    if (rows * cols > MAX_FLOATS_PER_ROI) {
      fail(path + '.sampling.shape exceeds the per-ROI sample limit.');
    }
    pointList(roi.coords_yx, path + '.coords_yx', cols, cols, source);
    finite(roi.width_px, path + '.width_px', Number.MIN_VALUE, 100_000);
    finite(roi.step_px, path + '.step_px', Number.MIN_VALUE, 100_000);
    finite(roi.length_px, path + '.length_px', 0, 1e10);
    const expectedLength = (cols - 1) * roi.step_px;
    if (Math.abs(roi.length_px - expectedLength) > Math.max(1e-12, expectedLength * 1e-12)) {
      fail(path + '.length_px does not match sampling shape and step_px.');
    }
    enumValue(roi.growth_direction, path + '.growth_direction', DIRECTIONS);
    enumValue(
      roi.direction_source,
      path + '.direction_source',
      new Set(['track_motion', 'reviewer', 'unknown']),
    );
    const frames = array(sampling.frame_indices, path + '.sampling.frame_indices', rows, rows);
    for (let i = 0; i < frames.length; i++) {
      integer(frames[i], path + '.sampling.frame_indices[' + i + ']', 0, source.n_frames - 1);
      if (i && frames[i] <= frames[i - 1]) {
        fail(path + '.sampling.frame_indices must be strictly increasing.');
      }
    }
    enumValue(sampling.interpolation, path + '.sampling.interpolation', INTERPOLATIONS);
    enumValue(sampling.reduce, path + '.sampling.reduce', REDUCERS);
    if (sampling.dtype !== 'float32-le') fail(path + '.sampling.dtype must be "float32-le".');
    const expectedBytes = rows * cols * 4;
    integer(
      sampling.byte_count,
      path + '.sampling.byte_count',
      4,
      MAX_FLOATS_PER_ROI * 4,
    );
    if (sampling.byte_count !== expectedBytes) fail(path + '.sampling.byte_count does not match shape.');
    digest(sampling.intensity_sha256, path + '.sampling.intensity_sha256');
    const bytes = strictBase64(
      sampling.data_base64,
      path + '.sampling.data_base64',
      expectedBytes,
    );
    if (bytes.byteLength !== expectedBytes) {
      fail(path + '.sampling.data_base64 byte size does not match shape.');
    }
    const display = exactKeys(
      sampling.display,
      path + '.sampling.display',
      DISPLAY_KEYS,
    );
    finite(display.lo, path + '.sampling.display.lo', -1e30, 1e30);
    finite(display.hi, path + '.sampling.display.hi', -1e30, 1e30);
    if (!(display.hi > display.lo)) fail(path + '.sampling.display.hi must be greater than lo.');
    if (typeof display.invert !== 'boolean') fail(path + '.sampling.display.invert must be boolean.');
    const floatBytes = bytes.slice();
    const intensity = new Float32Array(rows * cols);
    const view = new DataView(floatBytes.buffer, floatBytes.byteOffset, floatBytes.byteLength);
    for (let i = 0; i < intensity.length; i++) {
      const value = view.getFloat32(i * 4, true);
      if (!Number.isFinite(value)) fail(path + '.sampling contains NaN or Infinity.');
      intensity[i] = value;
    }
    validateAxes(roi.axes, [rows, cols], roi, source);
    const movie = Object.hasOwn(roi, 'inset_movie')
      ? validateInsetMovie(roi, path + '.inset_movie', source, remainingInsetBytes) : null;
    return { bytes: floatBytes, intensity, rows, cols, movie };
  }

  function validateExistingMeasurement(measurement, index, doc, roiById) {
    const path = 'measurements[' + index + ']';
    exactKeys(measurement, path, MEASUREMENT_KEYS);
    string(measurement.id, path + '.id', 1024, false);
    integer(measurement.roi_id, path + '.roi_id', 0, 1e9);
    const roi = roiById.get(measurement.roi_id);
    if (!roi) fail(path + ' references an unknown ROI.');
    if (roi.review_status !== 'accepted') fail(path + ' references an ROI that is not accepted.');
    if (measurement.source !== 'python') fail(path + '.source must be "python".');
    enumValue(
      measurement.classification,
      path + '.classification',
      new Set(['unclassified', 'growth', 'pause', 'shrink']),
    );
    if (roi.growth_direction === 'unknown' && measurement.classification !== 'unclassified') {
      fail(path + ' must remain unclassified while ROI direction is unknown.');
    }
    if (
      doc.observation.marker_mode === 'comet' &&
      (measurement.classification === 'pause' || measurement.classification === 'shrink')
    ) {
      fail(path + ' makes a phase claim that comet pixels do not support.');
    }
    if (doc.observation.marker_mode === 'unknown' && measurement.classification !== 'unclassified') {
      fail(path + ' must remain unclassified when marker mode is unknown.');
    }
    const classificationNote = measurement.classification_note === undefined
      ? ''
      : string(measurement.classification_note, path + '.classification_note', 2000, true);
    if (measurement.classification === 'pause' && !classificationNote.trim()) {
      fail(path + '.classification_note is required for a pause classification.');
    }
    const shape = roi.sampling.shape;
    const endpoints = {};
    const closeValue = (actual, expected, fieldPath) => {
      if (expected === null) {
        if (actual !== null) fail(fieldPath + ' must be null.');
        return;
      }
      finite(actual, fieldPath, -1e30, 1e30);
      if (Math.abs(actual - expected) > Math.max(1e-9, Math.abs(expected) * 1e-9)) {
        fail(fieldPath + ' contains stale endpoint arithmetic.');
      }
    };
    for (const name of ['start', 'end']) {
      const endpointPath = path + '.' + name;
      const endpoint = exactKeys(measurement[name], endpointPath, ENDPOINT_KEYS);
      const row = finite(endpoint.row, path + '.' + name + '.row', 0, shape[0] - 1);
      const column = finite(endpoint.column, path + '.' + name + '.column', 0, shape[1] - 1);
      const expectedFrame = interpolate(roi.sampling.frame_indices, row);
      const expectedDistance = column * roi.step_px;
      finite(endpoint.frame, path + '.' + name + '.frame', 0, doc.source.n_frames - 1);
      finite(endpoint.distance_px, path + '.' + name + '.distance_px', 0, roi.length_px + roi.step_px);
      if (Math.abs(endpoint.frame - expectedFrame) > 1e-6) {
        fail(path + '.' + name + '.frame disagrees with its row.');
      }
      if (Math.abs(endpoint.distance_px - expectedDistance) > 1e-6) {
        fail(path + '.' + name + '.distance_px disagrees with its column.');
      }
      closeValue(
        endpoint.distance_um,
        doc.source.pixel_size_um === null
          ? null
          : expectedDistance * doc.source.pixel_size_um,
        endpointPath + '.distance_um',
      );
      closeValue(
        endpoint.time_s,
        doc.source.frame_interval_s === null
          ? null
          : expectedFrame * doc.source.frame_interval_s,
        endpointPath + '.time_s',
      );
      endpoints[name] = { row, column, frame: expectedFrame, distance_px: expectedDistance };
    }
    if (!(endpoints.end.frame > endpoints.start.frame)) {
      fail(path + ' must end later in time than it starts.');
    }
    const elapsed = endpoints.end.frame - endpoints.start.frame;
    const displacement = endpoints.end.distance_px - endpoints.start.distance_px;
    const slope = displacement / elapsed;
    const pixelSize = doc.source.pixel_size_um;
    const frameInterval = doc.source.frame_interval_s;
    const expectedDurationS = frameInterval === null ? null : elapsed * frameInterval;
    const expectedDistanceUm = pixelSize === null ? null : displacement * pixelSize;
    const expectedSpeed = pixelSize === null || frameInterval === null
      ? null
      : slope * pixelSize * 60 / frameInterval;
    const rate = pixelSize !== null && frameInterval !== null
      ? { value: expectedSpeed, unit: 'µm/min' }
      : pixelSize !== null
        ? { value: slope * pixelSize, unit: 'µm/frame' }
        : frameInterval !== null
          ? { value: slope * 60 / frameInterval, unit: 'px/min' }
          : { value: slope, unit: 'px/frame' };
    const growthSign = roi.growth_direction === 'start_to_end'
      ? 1
      : roi.growth_direction === 'end_to_start' ? -1 : null;
    const expectedGrowthSlope = growthSign === null ? null : slope * growthSign;
    const expectedGrowthRate = growthSign === null
      ? null
      : { value: rate.value * growthSign, unit: rate.unit };
    if (
      (measurement.classification === 'growth' && !(expectedGrowthSlope > 0)) ||
      (measurement.classification === 'shrink' && !(expectedGrowthSlope < 0))
    ) {
      fail(path + ' classification contradicts its growth-axis slope.');
    }
    finite(measurement.elapsed_frames, path + '.elapsed_frames', Number.MIN_VALUE, 1e10);
    finite(measurement.distance_px, path + '.distance_px', -1e10, 1e10);
    finite(measurement.slope_px_per_frame, path + '.slope_px_per_frame', -1e10, 1e10);
    if (
      Math.abs(measurement.elapsed_frames - elapsed) > 1e-6 ||
      Math.abs(measurement.distance_px - displacement) > 1e-6 ||
      Math.abs(measurement.slope_px_per_frame - slope) > 1e-6
    ) {
      fail(path + ' contains stale endpoint arithmetic.');
    }
    const close = (actual, expected, field) =>
      closeValue(actual, expected, path + '.' + field);
    close(measurement.duration_s, expectedDurationS, 'duration_s');
    close(measurement.distance_um, expectedDistanceUm, 'distance_um');
    close(measurement.speed_um_min, expectedSpeed, 'speed_um_min');
    close(
      measurement.growth_axis_slope_px_per_frame,
      expectedGrowthSlope,
      'growth_axis_slope_px_per_frame',
    );
    close(
      measurement.growth_axis_speed_um_min,
      growthSign === null || expectedSpeed === null ? null : expectedSpeed * growthSign,
      'growth_axis_speed_um_min',
    );
    const validateRate = (actual, expected, field) => {
      if (expected === null) {
        if (actual !== null) fail(path + '.' + field + ' must be null.');
        return;
      }
      exactKeys(actual, path + '.' + field, RATE_KEYS);
      if (actual.unit !== expected.unit) fail(path + '.' + field + '.unit is invalid.');
      close(actual.value, expected.value, field + '.value');
    };
    validateRate(measurement.rate, rate, 'rate');
    validateRate(measurement.growth_axis_rate, expectedGrowthRate, 'growth_axis_rate');
    return {
      id: measurement.id,
      roi_id: measurement.roi_id,
      source: 'reviewer',
      classification: measurement.classification,
      classification_note: classificationNote,
      start: endpoints.start,
      end: endpoints.end,
      authoritative: measurement,
    };
  }

  // Automatic streak measurements (auto_measurements). Optional: older records
  // have none. Checked for shape only; Python owns the arithmetic.
  const AUTO_STATUSES = new Set(['auto', 'accepted', 'rejected']);
  // QC codes shown on the first screen, in a biologist's words.
  const FIRST_SCREEN_QC = {
    single_frame_no_time_axis: 'One frame only: no time axis, so no speed.',
    no_calibration: 'Not fully calibrated: speeds are in pixels or frames.',
    // A requested track with no path says why in its own sentence.
    track_path_refused: null,
  };
  function validateAutoMeasurements(auto, doc) {
    object(auto, 'auto_measurements');
    string(auto.method, 'auto_measurements.method', 128, false);
    const roiIds = new Set(doc.rois.map((roi) => roi.id));
    if (Object.hasOwn(auto, 'lines')) {
      const lines = array(auto.lines, 'auto_measurements.lines', 0, MAX_ROIS);
      for (const [index, roi] of doc.rois.entries()) {
        if (roi.mark_name !== undefined &&
            (lines[index]?.roi_id !== roi.id || lines[index]?.letter !== roi.mark_name)) {
          fail('auto_measurements.lines must preserve each mark_name.');
        }
      }
    }
    const ids = new Set();
    array(auto.segments, 'auto_measurements.segments', 0, 400).forEach((segment, index) => {
      const path = 'auto_measurements.segments[' + index + ']';
      object(segment, path);
      string(segment.id, path + '.id', 128, false);
      if (ids.has(segment.id)) fail(path + '.id is duplicated.');
      ids.add(segment.id);
      if (!roiIds.has(segment.roi_id)) fail(path + '.roi_id names no ROI.');
      enumValue(segment.status, path + '.status', AUTO_STATUSES);
      for (const end of ['start', 'end']) {
        object(segment[end], path + '.' + end);
        finite(segment[end].row, path + '.' + end + '.row');
        finite(segment[end].column, path + '.' + end + '.column');
      }
      object(segment.rate, path + '.rate');
      finite(segment.rate.value, path + '.rate.value');
      string(segment.rate.unit, path + '.rate.unit', 16, false);
      object(segment.quality, path + '.quality');
      if (typeof segment.quality.passes !== 'boolean') fail(path + '.quality.passes must be boolean.');
    });
    array(auto.rois, 'auto_measurements.rois', 0, MAX_ROIS);
    object(auto.pooled, 'auto_measurements.pooled');
    return auto;
  }

  function validateDocument(documentValue) {
    const hasAuto = isPlainObject(documentValue) &&
      Object.prototype.hasOwnProperty.call(documentValue, 'auto_measurements');
    const doc = exactKeys(
      documentValue,
      'document',
      hasAuto ? [...ROOT_KEYS, 'auto_measurements'].sort() : ROOT_KEYS,
    );
    if (doc.schema !== SCHEMA) fail('document.schema must be "' + SCHEMA + '".');
    string(doc.mtrack_version, 'document.mtrack_version', 128, false);
    isoTimestamp(doc.generated_at, 'document.generated_at');
    digest(doc.kymograph_id, 'document.kymograph_id');
    validateSource(doc.source);
    exactKeys(doc.observation, 'observation', OBSERVATION_KEYS);
    enumValue(doc.observation.marker_mode, 'observation.marker_mode', MARKERS);
    enumValue(doc.observation.end, 'observation.end', ENDS);
    validateParams(doc.params);
    if (doc.params.execution && doc.params.execution.semantic_version !== doc.mtrack_version) {
      fail('params.execution.semantic_version must match document.mtrack_version.');
    }
    if (doc.params.channel !== doc.source.channel) {
      fail('params.channel must match source.channel.');
    }
    for (const [valueKey, sourceKey] of [
      ['pixel_size_um', 'pixel_size_calibration_source'],
      ['frame_interval_s', 'frame_interval_calibration_source'],
    ]) {
      const assumed = doc.source[sourceKey] === 'assumed';
      if ((doc.source[valueKey] === null) !== assumed) {
        fail('source.' + valueKey + ' must be null exactly when ' + sourceKey + ' is assumed.');
      }
    }
    const axisSources = [
      doc.source.pixel_size_calibration_source,
      doc.source.frame_interval_calibration_source,
    ];
    const expectedAggregate = axisSources.includes('assumed')
      ? 'assumed'
      : axisSources.includes('user') ? 'user' : 'metadata';
    if (doc.source.calibration_source !== expectedAggregate) {
      fail('source.calibration_source disagrees with per-axis provenance.');
    }
    const projectionBytes = validateProjection(doc.projection, doc.source);
    if (doc.projection.method !== doc.params.projection) {
      fail('projection.method must match params.projection.');
    }
    const rois = array(doc.rois, 'rois', 1, MAX_ROIS);
    const decoded = [];
    const seenIds = new Set();
    let totalBytes = projectionBytes.byteLength;
    let totalFloats = 0;
    let remainingInsetBytes = MAX_INSET_MOVIE_BYTES;
    for (let i = 0; i < rois.length; i++) {
      const value = validateRoi(rois[i], i, doc.source, seenIds, remainingInsetBytes);
      totalBytes += value.bytes.byteLength;
      totalFloats += value.intensity.length;
      remainingInsetBytes -= value.movie?.bytes.byteLength ?? 0;
      if (totalFloats > MAX_FLOATS) fail('All ROI arrays together exceed 12,000,000 samples.');
      if (totalBytes > MAX_TOTAL_BYTES) fail('Decoded image data exceeds the artifact memory budget.');
      decoded.push(value);
    }
    const expectedRoiSource = { line: 'manual', track: 'track_axis', auto: 'auto_ridge' }[
      doc.params.roi_mode
    ];
    for (let i = 0; i < rois.length; i++) {
      const roi = rois[i];
      if (roi.source !== expectedRoiSource) {
        fail('rois[' + i + '].source does not match params.roi_mode.');
      }
      if (roi.source === 'track_axis' && roi.source_track_id === null) {
        fail('Track-derived ROIs require source_track_id.');
      }
      if (roi.source !== 'track_axis' && roi.source_track_id !== null) {
        fail('Only track-derived ROIs may have source_track_id.');
      }
      if (roi.direction_source === 'track_motion' && roi.source !== 'track_axis') {
        fail('Only track-derived ROIs may use track_motion direction provenance.');
      }
      if (roi.growth_direction === 'unknown' && roi.direction_source !== 'unknown') {
        fail('Unknown ROI direction requires unknown direction provenance.');
      }
      if (roi.growth_direction !== 'unknown' && roi.direction_source === 'unknown') {
        fail('Known ROI direction requires direction provenance.');
      }
      if (roi.sampling.interpolation !== doc.params.interpolation) {
        fail('ROI sampling interpolation must match params.interpolation.');
      }
      if (roi.sampling.reduce !== doc.params.reduce) {
        fail('ROI sampling reducer must match params.reduce.');
      }
      if (roi.width_px !== doc.params.width_px || roi.step_px !== doc.params.step_px) {
        fail('ROI width and step must match params.');
      }
    }
    if (doc.params.roi_mode === 'track') {
      const allFrames = rois.every((roi) =>
        roi.sampling.frame_indices.length === doc.source.n_frames &&
        roi.sampling.frame_indices.every((frame, index) => frame === index));
      if (doc.params.roi_selection.sample_all_frames !== allFrames) {
        fail('params.roi_selection.sample_all_frames disagrees with sampled frame indices.');
      }
      const sourceTrackIds = rois.map((roi) => roi.source_track_id);
      if (
        new Set(sourceTrackIds).size !== sourceTrackIds.length ||
        (sourceTrackIds.length !== doc.params.roi_selection.track_ids.length &&
          !(doc.params.roi_selection.geometry === 'track_shape' && sourceTrackIds.length > 0)) ||
        sourceTrackIds.some((id) => !doc.params.roi_selection.track_ids.includes(id))
      ) {
        fail('Track selection ids must match ROI source_track_id values exactly.');
      }
    }
    const measurementValues = array(doc.measurements, 'measurements', 0, 1_000_000);
    const roiById = new Map(rois.map((roi) => [roi.id, roi]));
    const initialMeasurements = [];
    const measurementIds = new Set();
    for (let i = 0; i < measurementValues.length; i++) {
      const parsed = validateExistingMeasurement(measurementValues[i], i, doc, roiById);
      if (measurementIds.has(parsed.id)) fail('Measurement ids must be unique.');
      measurementIds.add(parsed.id);
      initialMeasurements.push(parsed);
    }
    exactKeys(doc.summary, 'summary', SUMMARY_KEYS);
    enumValue(doc.summary.status, 'summary.status', new Set(['image_only', 'measured']));
    integer(doc.summary.n_rois, 'summary.n_rois', 0, MAX_ROIS);
    integer(doc.summary.n_measurements, 'summary.n_measurements', 0, 1_000_000);
    if (doc.summary.n_rois !== rois.length) fail('summary.n_rois must equal rois.length.');
    if (doc.summary.n_measurements !== doc.measurements.length) {
      fail('summary.n_measurements must equal measurements.length.');
    }
    if ((doc.measurements.length > 0) !== (doc.summary.status === 'measured')) {
      fail('summary.status must be measured exactly when measurements are present.');
    }
    object(doc.qc, 'qc');
    if (
      Object.keys(doc.qc).sort().join(',') !==
      'flags,physical_rate_calibrated,review_complete'
    ) {
      fail('qc must contain exactly physical_rate_calibrated, review_complete, and flags.');
    }
    if (typeof doc.qc.physical_rate_calibrated !== 'boolean') {
      fail('qc.physical_rate_calibrated must be boolean.');
    }
    if (typeof doc.qc.review_complete !== 'boolean') fail('qc.review_complete must be boolean.');
    const flags = array(doc.qc.flags, 'qc.flags', 0, 10_000);
    flags.forEach((flag, index) => {
      object(flag, 'qc.flags[' + index + ']');
      enumValue(flag.level, 'qc.flags[' + index + '].level', new Set(['info', 'warn', 'error']));
      string(flag.code, 'qc.flags[' + index + '].code', 256, false);
      string(flag.message, 'qc.flags[' + index + '].message', 4096, false);
    });
    const spatial = physicalAxis(doc.source.pixel_size_um, doc.source.pixel_size_calibration_source);
    const temporal = physicalAxis(doc.source.frame_interval_s, doc.source.frame_interval_calibration_source);
    if (doc.qc.physical_rate_calibrated !== (spatial && temporal)) {
      fail('qc.physical_rate_calibrated disagrees with per-axis calibration provenance.');
    }
    const expected = expectedQc(doc, spatial, temporal);
    const flagsMatch = flags.length === expected.flags.length &&
      flags.every((flag, index) => {
        const wanted = expected.flags[index];
        const legacyCalibration = wanted.code === 'no_calibration' &&
          flag.message === wanted.message.replace(' are not given.', ' are null.');
        return flag.level === wanted.level &&
          flag.code === wanted.code &&
          (flag.message === wanted.message || legacyCalibration) &&
          Object.keys(flag).length === 3;
      });
    if (doc.qc.review_complete !== expected.review_complete || !flagsMatch) {
      fail(
        'qc must exactly match the warnings derived from calibration, ROI review state, ' +
        'growth direction, and marker mode.',
      );
    }
    doc.qc.flags = expected.flags;
    if (hasAuto) validateAutoMeasurements(doc.auto_measurements, doc);
    return { doc, projectionBytes, decoded, spatial, temporal, initialMeasurements };
  }

  function physicalAxis(value, source) {
    return typeof value === 'number' && Number.isFinite(value) && value > 0 &&
      (source === 'metadata' || source === 'user');
  }

  function expectedQc(doc, spatial, temporal) {
    const flags = [];
    // Mirrors kymograph._refused_track_ids: requested tracks with no ROI.
    const selection = doc.params.roi_selection;
    if (selection.mode === 'track' && selection.geometry === 'track_shape') {
      const drawn = new Set(doc.rois.map((roi) => roi.source_track_id));
      selection.track_ids.filter((id) => !drawn.has(id)).forEach((id) => {
        flags.push({ level: 'warn', code: 'track_path_refused',
          message: 'Track ' + id + ' has no kymograph: its points do not follow one smooth path. Draw a line along its microtubule by hand instead.' });
      });
    }
    // Mirrors the Python derivation, including flag order. Every ROI samples
    // the same frame array, so the smallest row count is the record's
    // time-sample count; fewer than two rows means there is no time axis.
    const timeSamples = doc.rois.reduce(
      (fewest, roi) => Math.min(fewest, roi.sampling.shape[0]),
      doc.rois.length ? Infinity : 2,
    );
    if (timeSamples < 2) {
      flags.push({
        level: 'warn',
        code: 'single_frame_no_time_axis',
        message:
          'Only one frame was sampled, so this record has no time axis: the sampled image ' +
          'is one intensity row, not a kymograph, and no slope, duration or rate can be ' +
          'measured from it. Sample at least two frames.',
      });
    }
    const missing = [];
    if (!spatial) missing.push('pixel size');
    if (!temporal) missing.push('frame interval');
    if (missing.length) {
      flags.push({
        level: 'warn',
        code: 'no_calibration',
        message:
          'Physical values that require ' + missing.join(' and ') +
          ' are not given. Pixel and frame measurements remain available.',
      });
    }
    if (doc.rois.some((roi) => roi.review_status === 'proposed')) {
      flags.push({
        level: 'warn',
        code: 'roi_requires_review',
        message:
          'At least one ROI is a proposal. Review its path and direction ' +
          'against the projection before measuring a slope.',
      });
    }
    if (doc.rois.some((roi) => roi.growth_direction === 'unknown')) {
      flags.push({
        level: 'warn',
        code: 'unknown_growth_direction',
        message:
          'At least one ROI has unknown growth direction. Its signed ' +
          'slope is along the drawn ROI only.',
      });
    }
    if (doc.observation.marker_mode === 'unknown') {
      flags.push({
        level: 'warn',
        code: 'unknown_marker_mode',
        message:
          'Marker mode is unknown. Measurements remain unclassified ' +
          'until the marker is identified.',
      });
    }
    if (doc.observation.marker_mode === 'comet') {
      flags.push({
        level: 'warn',
        code: 'comet_marks_growth_only',
        message:
          'An EB comet marks growth. Its disappearance can reflect pause, ' +
          'shrinkage, missed detection, focal-plane motion, bleaching, or ' +
          'leaving the ROI; comet pixels do not distinguish these causes.',
      });
    }
    return {
      physical_rate_calibrated: spatial && temporal,
      review_complete: doc.rois.every((roi) => roi.review_status !== 'proposed'),
      flags,
    };
  }

  function bytesHex(bytes) {
    let out = '';
    for (let i = 0; i < bytes.length; i++) {
      out += HEX[bytes[i] >>> 4] + HEX[bytes[i] & 15];
    }
    return out;
  }

  async function sha256(bytes) {
    // Chromium can leave SubtleCrypto's file-origin service pending after
    // several self-contained artifacts are opened in one process. These
    // payloads are small, so use the deterministic local implementation for
    // file:// artifacts and reserve the native API for ordinary web origins.
    if (globalThis.location?.protocol !== 'file:' && globalThis.crypto?.subtle) {
      let timeout;
      try {
        const result = await Promise.race([
          globalThis.crypto.subtle.digest('SHA-256', bytes),
          new Promise((resolveTimeout) => {
            timeout = globalThis.setTimeout(() => resolveTimeout(null), 5_000);
          }),
        ]);
        if (result !== null) return bytesHex(new Uint8Array(result));
      } catch {
        // Opaque and file origins differ across hosts. The deterministic
        // fallback below verifies the same bytes when SubtleCrypto rejects.
      } finally {
        if (timeout !== undefined) globalThis.clearTimeout(timeout);
      }
    }
    return sha256Fallback(bytes);
  }

  // Small SHA-256 fallback for opaque sandbox origins where SubtleCrypto is
  // absent, rejects, or stalls. It verifies the same bytes and does not relax
  // artifact integrity.
  function sha256Fallback(input) {
    const K = [
      0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1,
      0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3,
      0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,
      0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
      0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147,
      0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,
      0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
      0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
      0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a,
      0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
      0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
    ];
    const bitLength = input.length * 8;
    const paddedLength = Math.ceil((input.length + 9) / 64) * 64;
    const data = new Uint8Array(paddedLength);
    data.set(input);
    data[input.length] = 0x80;
    const dv = new DataView(data.buffer);
    const hi = Math.floor(bitLength / 0x100000000);
    const lo = bitLength >>> 0;
    dv.setUint32(paddedLength - 8, hi, false);
    dv.setUint32(paddedLength - 4, lo, false);
    const h = new Uint32Array([
      0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
      0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
    ]);
    const w = new Uint32Array(64);
    const rotr = (x, n) => (x >>> n) | (x << (32 - n));
    for (let offset = 0; offset < data.length; offset += 64) {
      for (let i = 0; i < 16; i++) w[i] = dv.getUint32(offset + i * 4, false);
      for (let i = 16; i < 64; i++) {
        const a = w[i - 15];
        const b = w[i - 2];
        const s0 = rotr(a, 7) ^ rotr(a, 18) ^ (a >>> 3);
        const s1 = rotr(b, 17) ^ rotr(b, 19) ^ (b >>> 10);
        w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
      }
      let a = h[0], b = h[1], c = h[2], d = h[3];
      let e = h[4], f = h[5], g = h[6], hh = h[7];
      for (let i = 0; i < 64; i++) {
        const s1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
        const ch = (e & f) ^ (~e & g);
        const t1 = (hh + s1 + ch + K[i] + w[i]) >>> 0;
        const s0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
        const maj = (a & b) ^ (a & c) ^ (b & c);
        const t2 = (s0 + maj) >>> 0;
        hh = g; g = f; f = e; e = (d + t1) >>> 0;
        d = c; c = b; b = a; a = (t1 + t2) >>> 0;
      }
      h[0] = (h[0] + a) >>> 0; h[1] = (h[1] + b) >>> 0;
      h[2] = (h[2] + c) >>> 0; h[3] = (h[3] + d) >>> 0;
      h[4] = (h[4] + e) >>> 0; h[5] = (h[5] + f) >>> 0;
      h[6] = (h[6] + g) >>> 0; h[7] = (h[7] + hh) >>> 0;
    }
    const out = new Uint8Array(32);
    const ov = new DataView(out.buffer);
    for (let i = 0; i < 8; i++) ov.setUint32(i * 4, h[i], false);
    return bytesHex(out);
  }

  function identityView(doc) {
    const rois = doc.rois.map((roi) => {
      const out = {};
      for (const key of Object.keys(roi)) {
        if (key === 'label' || key === 'axes') continue;
        if (key === 'sampling') {
          const sampling = {};
          for (const sampleKey of Object.keys(roi.sampling)) {
            if (sampleKey === 'data_base64' || sampleKey === 'display') continue;
            sampling[sampleKey] = roi.sampling[sampleKey];
          }
          out.sampling = sampling;
        } else if (key === 'inset_movie') {
          const { data_base64: _pixels, ...movie } = roi.inset_movie;
          out.inset_movie = movie;
        } else {
          out[key] = roi[key];
        }
      }
      return out;
    });
    const projection = {};
    for (const key of Object.keys(doc.projection)) {
      if (key === 'data_url' || key === 'contrast') continue;
      projection[key] = doc.projection[key];
    }
    const params = { ...doc.params };
    delete params.execution;
    const view = {
      schema: doc.schema,
      mtrack_version: doc.mtrack_version,
      source: doc.source,
      observation: doc.observation,
      params,
      projection,
      rois,
      measurements: doc.measurements,
    };
    // Part of the identity only when present, so older records keep theirs.
    if (doc.auto_measurements !== undefined) view.auto_measurements = doc.auto_measurements;
    return view;
  }

  function canonicalNumbers(value) {
    if (value === null || typeof value === 'string' || typeof value === 'boolean') return value;
    if (typeof value === 'number') {
      if (!Number.isFinite(value)) fail('Identity input contains NaN or Infinity.');
      if (Number.isInteger(value) && !Number.isSafeInteger(value)) {
        fail('Identity input contains an unsafe integer.');
      }
      const bytes = new Uint8Array(8);
      new DataView(bytes.buffer).setFloat64(0, value, false);
      return 'f64:' + bytesHex(bytes);
    }
    if (Array.isArray(value)) return value.map(canonicalNumbers);
    const out = {};
    for (const key of Object.keys(value).sort()) out[key] = canonicalNumbers(value[key]);
    return out;
  }

  async function verifyIntegrity(validated) {
    const failures = [];
    const projectionHash = 'sha256:' + await sha256(validated.projectionBytes);
    if (projectionHash !== validated.doc.projection.sha256) {
      failures.push('the movie picture has changed');
    }
    for (let i = 0; i < validated.doc.rois.length; i++) {
      const actual = 'sha256:' + await sha256(validated.decoded[i].bytes);
      if (actual !== validated.doc.rois[i].sampling.intensity_sha256) {
        failures.push('the sampled values of ' + validated.doc.rois[i].id + ' have changed');
      }
    }
    const identityJson = JSON.stringify(canonicalNumbers(identityView(validated.doc)));
    const identityHash = 'sha256:' + await sha256(new TextEncoder().encode(identityJson));
    if (identityHash !== validated.doc.kymograph_id) {
      failures.push('the record has changed');
    }
    return failures;
  }

  // The raw byte arrays exist only so integrity can hash the exact payload.
  // Keeping them after verification duplicates every Float32 ROI buffer for the
  // rest of the review session (up to 48 MB at the contract limit).
  function releaseVerificationBytes(validated) {
    if (!validated) return;
    validated.projectionBytes = null;
    for (const decoded of validated.decoded || []) decoded.bytes = null;
  }

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [key, value] of Object.entries(attrs)) {
        if (value === null || value === undefined) continue;
        if (key === 'class') node.className = value;
        else if (key === 'text') node.textContent = String(value);
        else if (key === 'value') node.value = String(value);
        else if (key === 'checked') node.checked = !!value;
        else if (key === 'disabled') node.disabled = !!value;
        else if (key === 'selected') node.selected = !!value;
        else node.setAttribute(key, String(value));
      }
    }
    if (children) {
      for (const child of children) if (child) node.appendChild(child);
    }
    return node;
  }

  function fmt(value, digits) {
    return Number.isFinite(value) ? value.toFixed(digits).replace(/\.?0+$/, '') : '—';
  }

  // Significant figures, not decimal places, for anything derived from where a
  // reviewer put two endpoints.
  //
  // fmt() takes decimal places, which is right for a count or a coordinate and
  // wrong for a rate: it printed 1.05443 µm/min directly above 1.815 µm/min,
  // five and four figures of a quantity where a one-pixel endpoint slip is
  // already about 11% of the displacement. Every figure after the third was
  // noise the reviewer had no way to identify as noise.
  //
  // Deliberately does NOT strip trailing zeros the way fmt() does: 1.50 and 1.5
  // say different things about how well the value is known, and the zero is the
  // one carrying that.
  //
  // Match the rounding rule in viewer/src/util.js. Both finiteness checks
  // reject non-numbers without coercion. The kymograph build uses a classic
  // script, and the tracking viewer build flattens ES modules.
  // viewer/fmtsig-twins-check.mjs checks both implementations.
  function fmtSig(value, sig = 3) {
    if (!Number.isFinite(value)) return '—';
    if (value === 0) return '0';
    const magnitude = Math.abs(value);
    if (magnitude < 1e-3 || magnitude >= 1e6) return value.toExponential(sig - 1);
    const digits = Math.max(0, sig - 1 - Math.floor(Math.log10(magnitude)));
    return value.toFixed(Math.min(digits, 6));
  }

  // Fewer streaks than this give no median (the reply's MIN_STREAKS_FOR_RATE):
  // comets in one cell differ, so a median of 1-4 is not a rate.
  const MIN_STREAKS_FOR_RATE = 5;

  // A speed per minute to one decimal, as the reply prints it (8.3, not 8.27);
  // a speed per frame keeps three significant figures (0.62 px/frame).
  function fmtRate(value, unit) {
    return Number.isFinite(value) && /\/min$/.test(unit || '') ? value.toFixed(1) : fmtSig(value);
  }

  // "19.7", "11.0, 12.2 and 14.5", four as their range: the speeds of a few streaks.
  function fewRates(values, unit) {
    const sorted = [...values].sort((a, b) => a - b).map((value) => fmtRate(value, unit));
    if (sorted.length > 3) return sorted[0] === sorted[sorted.length - 1] ? sorted[0] : sorted[0] + '–' + sorted[sorted.length - 1];
    return sorted.length === 1 ? sorted[0] : sorted.slice(0, -1).join(', ') + ' and ' + sorted[sorted.length - 1];
  }

  // Significant figures, like every other derived quantity: a duration is the
  // difference of two endpoints the reviewer placed, not a count of anything
  // exact, because the rows those endpoints sit on are fractional by design.
  function framesLabel(value) {
    return fmtSig(value, 3) + (Math.abs(value - 1) < 1e-9 ? ' frame' : ' frames');
  }

  function sourceLabel(source) {
    if (source === 'track_axis') return 'track axis';
    if (source === 'auto_ridge') return 'auto proposal';
    return 'manual';
  }

  function markerLabel(marker) {
    if (marker === 'labelled_tip') return 'labelled tip';
    return marker;
  }

  // A line's start is where its letter sits on the projection and the left
  // edge of the kymograph; its end carries the arrowhead.
  function directionLabel(direction) {
    if (direction === 'start_to_end') return 'start to end';
    if (direction === 'end_to_start') return 'end to start';
    return 'unknown';
  }

  // "A" to "Z", then "AA": a line's letter by its place in the list, for a
  // record that does not name one.
  function letterAt(index) {
    let text = '';
    let n = Math.max(0, index);
    do {
      text = String.fromCharCode(65 + (n % 26)) + text;
      n = Math.floor(n / 26) - 1;
    } while (n >= 0);
    return text;
  }

  // Copied mark text is read by an AI agent, so a field taken from the record
  // must stay on its line: control
  // characters, DEL, NEL and the Unicode line and paragraph separators become
  // a space, runs of spaces become one, and the ends are trimmed.
  const LINE_BREAKERS = /[\u0000-\u001f\u007f\u0085\u2028\u2029]/g;
  function oneLine(value) {
    return String(value ?? '').replace(LINE_BREAKERS, ' ').replace(/ {2,}/g, ' ').trim();
  }

  // Arc length is what the kymograph samples; the straight start-to-end distance is what
  // a reviewer measures off the projection by eye. Their ratio says how much
  // the ROI bends, which is the difference between the two numbers.
  function roiGeometry(roi) {
    const vertices = roi.vertices_yx;
    const first = vertices[0];
    const last = vertices[vertices.length - 1];
    const endpointPx = Math.hypot(last[0] - first[0], last[1] - first[1]);
    return {
      vertices: vertices.length,
      pathPx: roi.length_px,
      endpointPx,
      ratio: endpointPx > 0 ? roi.length_px / endpointPx : null,
    };
  }

  function sameLinePoints(a, b) {
    return a.length === b.length && a.every((point, i) => point[0] === b[i][0] && point[1] === b[i][1]);
  }

  function lineHasPath(points) {
    return points.length >= 2 && points.some((point) => point[0] !== points[0][0] || point[1] !== points[0][1]);
  }

  function physicalLabel(validated) {
    if (validated.spatial && validated.temporal) return 'space + time calibrated';
    if (validated.spatial) return 'space calibrated; time in frames';
    if (validated.temporal) return 'time calibrated; distance in pixels';
    return 'pixel/frame units';
  }

  // A heading for a section that belongs to a numbered step. The number is
  // part of the heading text, in tertiary ink, so the sentence "accept this
  // ROI in step 3" points at something on the page.
  function stepHeading(tag, step, text) {
    return el(tag, {}, [
      el('span', { class: 'mk-step-ref', text: step + ' · ' }),
      document.createTextNode(text),
    ]);
  }

  function makeOption(value, label, selected) {
    return el('option', { value, text: label, selected });
  }

  function control(label, input, extraClass) {
    return el('label', { class: 'mk-control' + (extraClass ? ' ' + extraClass : '') }, [
      el('span', { text: label }),
      input,
    ]);
  }

  // The live intensity sits on the label line rather than below the track, so
  // the number a reviewer is chasing stays next to the word that names it.
  function sliderControl(label, input, valueNode) {
    return el('label', { class: 'mk-control mk-slider' }, [
      el('span', { class: 'mk-slider-head' }, [
        el('span', { text: label }),
        valueNode,
      ]),
      input,
    ]);
  }

  function interpolate(values, position) {
    const lo = Math.max(0, Math.min(values.length - 1, Math.floor(position)));
    const hi = Math.max(0, Math.min(values.length - 1, Math.ceil(position)));
    if (lo === hi) return values[lo];
    const f = position - lo;
    return values[lo] * (1 - f) + values[hi] * f;
  }

  function inverseMonotonic(values, target) {
    if (target <= values[0]) return 0;
    const last = values.length - 1;
    if (target >= values[last]) return last;
    let lo = 0;
    let hi = last;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (values[mid] <= target) lo = mid;
      else hi = mid;
    }
    const span = values[hi] - values[lo];
    return span > 0 ? lo + (target - values[lo]) / span : lo;
  }

  // A 4096-bin histogram keeps the percentile stretch linear in the sample
  // count; sorting several million floats on every load would not.
  function percentileRange(intensity, min, max, fractions) {
    if (!(max > min) || intensity.length === 0) return { lo: min, hi: max };
    const bins = 4096;
    const counts = new Int32Array(bins);
    const scale = bins / (max - min);
    for (let i = 0; i < intensity.length; i++) {
      let bin = Math.floor((intensity[i] - min) * scale);
      if (bin < 0) bin = 0;
      else if (bin >= bins) bin = bins - 1;
      counts[bin]++;
    }
    const edge = (fraction, upper) => {
      const wanted = fraction * intensity.length;
      let seen = 0;
      for (let bin = 0; bin < bins; bin++) {
        seen += counts[bin];
        if (seen >= wanted) return min + ((bin + (upper ? 1 : 0)) / bins) * (max - min);
      }
      return max;
    };
    const lo = edge(fractions[0], false);
    const hi = edge(fractions[1], true);
    return hi > lo ? { lo, hi } : { lo: min, hi: max };
  }

  function tickValues(lo, hi, target) {
    if (!Number.isFinite(lo) || !Number.isFinite(hi) || !(hi > lo)) return [];
    const rough = (hi - lo) / Math.max(1, target);
    const magnitude = Math.pow(10, Math.floor(Math.log10(rough)));
    const normalized = rough / magnitude;
    const step = magnitude * (
      normalized <= 1 ? 1 : normalized <= 2 ? 2 : normalized <= 2.5 ? 2.5 : normalized <= 5 ? 5 : 10
    );
    const values = [];
    const first = Math.ceil(lo / step - 1e-9) * step;
    for (let value = first; value <= hi + step * 1e-9 && values.length < 40; value += step) {
      values.push(Math.abs(value) < step * 1e-9 ? 0 : value);
    }
    return values;
  }

  // fmt() strips trailing zeros, which would turn a tick at 20 into "2". Axis
  // labels only drop zeros that follow a decimal point.
  function tickLabel(value, digits) {
    const text = value.toFixed(digits);
    return digits > 0 ? text.replace(/\.?0+$/, '') : text;
  }

  function tickDigits(values) {
    if (values.length < 2) return 2;
    const step = Math.abs(values[1] - values[0]);
    if (!(step > 0)) return 2;
    return Math.max(0, Math.min(6, Math.ceil(-Math.log10(step)) + 1));
  }

  function segmentDistance(point, a, b) {
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const lengthSq = dx * dx + dy * dy;
    if (!(lengthSq > 0)) return Math.hypot(point.x - a.x, point.y - a.y);
    let t = ((point.x - a.x) * dx + (point.y - a.y) * dy) / lengthSq;
    t = Math.max(0, Math.min(1, t));
    return Math.hypot(point.x - (a.x + t * dx), point.y - (a.y + t * dy));
  }

  function canvasSize(canvas) {
    const rect = canvas.getBoundingClientRect();
    const dpr = Math.min(2, globalThis.devicePixelRatio || 1);
    const width = Math.max(120, Math.round(rect.width));
    const height = Math.max(120, Math.round(rect.height));
    const bw = Math.round(width * dpr);
    const bh = Math.round(height * dpr);
    if (canvas.width !== bw || canvas.height !== bh) {
      canvas.width = bw;
      canvas.height = bh;
    }
    const ctx = canvas.getContext('2d', { alpha: false });
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, width, height, dpr };
  }

  function loadImage(dataUrl) {
    return new Promise((resolve, reject) => {
      const image = new Image();
      image.onload = () => {
        image.onload = null;
        image.onerror = null;
        resolve(image);
      };
      image.onerror = () => {
        releaseLoadedImage(image);
        reject(new KymographError('The projection PNG could not be decoded.'));
      };
      image.src = dataUrl;
    });
  }

  function releaseLoadedImage(image) {
    if (!image) return;
    image.onload = null;
    image.onerror = null;
    try { image.removeAttribute('src'); } catch { /* best effort */ }
    try { image.src = ''; } catch { /* best effort */ }
  }

  class ReviewApp {
    constructor(root, validated, projectionImage) {
      this.root = root;
      this.v = validated;
      this.doc = validated.doc;
      this.projectionImage = projectionImage;
      this.destroyed = false;
      this.reviewDirty = false;
      this.lineHandoff = null;
      this.reviewHandedOff = null;
      this.reviewVersion = 0;
      this.handoffVersion = 0;
      this.handoffOperationVersion = 0;
      this.actionVersion = 0;
      this.handoffReturnFocus = null;
      this.onDestroy = null;
      this.selected = 0;
      this.movieIndex = 0;
      this.movieTimer = null;
      this.movieRaster = null;
      this.integrity = 'checking';
      this.integrityProblems = [];
      this.reviews = new Map();
      // validateDocument already produced app-owned measurement and endpoint
      // objects. Cloning them again allocated three more objects per record —
      // three million avoidable allocations at the valid contract maximum.
      // Transfer that array into the app and drop the validation handoff so a
      // later filter/delete cannot leave a second full editable set retained.
      this.measurements = validated.initialMeasurements;
      validated.initialMeasurements = null;
      this.measurementPresentation = null;
      this.nextMeasurement = this.measurements.length + 1;
      this.heldMeasurementIds = new Set();
      this.draft = null;
      this.dragging = false;
      this.dragPointerId = null;
      this.dragOrigin = null;
      this.editing = null;
      this.hovered = null;
      this.hoveredMeasurement = null;
      this.rowNodes = new Map();
      this.downloadUrls = new Set();
      this.downloadTimers = new Set();
      this.history = [];
      this.historyPosition = 0;
      this.redrawing = null;
      this.linePrompt = false;
      this.aspect = 'fit';
      // The endpoint fields open empty. Until the reviewer actually defines a
      // line, there is no measurement to commit or draw.
      this.endpointsAuthored = false;
      // ROIs whose kymograph the reviewer has touched (hovered, focused, drawn
      // on, or changed the display of). Step 4 ticks only for these.
      this.kymoReadRois = new Set();
      this.cursor = { row: 0, column: 0 };
      this.projectionCursor = null;
      this.dprMedia = null;
      this.dprHandler = () => {
        if (this.destroyed) return;
        this.armDprWatch();
        this.drawProjection();
        this.drawKymograph();
      };
      this.contrast = [];
      // One derived RGBA raster per ROI. Foreground cursor/mark redraws reuse
      // it; a contrast change replaces only that ROI's entry.
      this.intensityCanvases = new Array(this.doc.rois.length).fill(null);
      this.kymoPlot = null;
      this.projectionPlot = null;
      for (let i = 0; i < this.doc.rois.length; i++) {
        const roi = this.doc.rois[i];
        this.reviews.set(roi.id, {
          review_status: roi.review_status,
          growth_direction: roi.growth_direction,
          direction_source: roi.direction_source,
        });
        this.contrast.push({
          lo: roi.sampling.display.lo,
          hi: roi.sampling.display.hi,
          invert: roi.sampling.display.invert,
        });
      }
      // ROI 1 is preselected so the page opens on a picture. With more than
      // one ROI that is not the reviewer's choice, and counting step 1 done
      // put "Step 2 of 7" over the "Step 1" section. Choosing an ROI, or
      // deciding or measuring on one, completes the step.
      this.roiChosen = false;
      this.tool = 'pick';
      this.autoStatus = new Map();
      for (const segment of this.doc.auto_measurements?.segments || []) {
        this.autoStatus.set(segment.id, segment.status);
      }
      // Open on the path with the most measured streaks (the first of a
      // tie): a results page that opens on an empty or thin path has little
      // to show.
      const measuredOn = new Map();
      for (const segment of this.doc.auto_measurements?.segments || []) {
        if (segment.quality.passes && segment.status !== 'rejected') {
          measuredOn.set(segment.roi_id, (measuredOn.get(segment.roi_id) || 0) + 1);
        }
      }
      let most = -1;
      let mostCount = 0;
      this.doc.rois.forEach((roi, index) => {
        const count = roi.review_status === 'rejected' ? 0 : measuredOn.get(roi.id) || 0;
        if (count > mostCount) { most = index; mostCount = count; }
      });
      if (most > 0) this.selected = most;
      this.hoveredAuto = null;
      this.dragHandle = null;
      this.build();
      this.selectRoi(this.selected);
      this.resizeHandler = () => {
        this.drawProjection();
        this.drawKymograph();
        this.syncTableOverflow();
      };
      this.blurHandler = () => this.cancelKymoDrag();
      globalThis.addEventListener('resize', this.resizeHandler);
      globalThis.addEventListener('blur', this.blurHandler);
      this.armDprWatch();
      // Bound on the root rather than the canvas so both routes back reach a
      // reviewer wherever their focus is — typically an endpoint field or the
      // table, not the plot.
      this.keyHandler = (event) => {
        if (event.isComposing) return;
        if (event.key === 'Escape') {
          if (this.escape()) event.preventDefault();
          return;
        }
        if (event.defaultPrevented) return;
        const target = event.target;
        if (event.key === 'Enter' && !event.repeat && !this.draftBar.hidden &&
            !this.addMeasurementButton.disabled && !event.shiftKey &&
            (target === this.classificationNote || target === this.kymoCanvas)) {
          event.preventDefault();
          this.finishDraft();
          return;
        }
        if (target.closest?.('input, select, textarea, [contenteditable]')) return;
        const undoChord = (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'z';
        if (undoChord) {
          if (this.stepHistory(event.shiftKey ? 1 : -1)) event.preventDefault();
          return;
        }
        if (event.altKey || event.ctrlKey || event.metaKey || event.repeat) return;
        const key = event.key.toLowerCase();
        if (key === 'c') {
          if (this.copyChatButton.disabled) return;
          event.preventDefault();
          this.copyForChat();
          return;
        }
        if (key === 'delete' && this.tool === 'pick') {
          const measurement = this.pickedMeasurement();
          if (measurement) {
            event.preventDefault();
            this.deleteMeasurement(measurement);
          }
          return;
        }
        if (!['y', 'x', 'r'].includes(key)) return;
        const streakAction = this.streakActions.querySelector('[data-key="' + key + '"]');
        const lineAction = key === 'r' ? null : key === 'y' ? this.chipAccept : this.chipReject;
        const visible = (button) => button && !button.disabled && button.getClientRects().length > 0;
        const action = this.linePrompt || !visible(streakAction) ? lineAction : streakAction;
        if (visible(action)) {
          event.preventDefault();
          action.click();
        }
      };
      this.root.addEventListener('keydown', this.keyHandler);
      this.playbackKeys = (event) => {
        if (this.root.contains(event.target) ||
            (event.target === document.body && this.root.id === 'mtrack-kymograph-root')) {
          this.onPlaybackKey(event);
        }
      };
      document.addEventListener('keydown', this.playbackKeys);
      this.onCopyReplyAction = (event) => {
        if (!this.root.contains(event.target) && !(event.type === 'keydown' &&
            event.target === document.body && this.root.id === 'mtrack-kymograph-root')) return;
        if (['Shift', 'Control', 'Meta', 'Alt'].includes(event.key)) return;
        this.actionVersion++;
        if (this.statusSay.textContent === CHAT_COPIED) this.say('');
      };
      document.addEventListener('keydown', this.onCopyReplyAction, true);
      this.root.addEventListener('pointerdown', this.onCopyReplyAction, true);
      this.closeOutside = (event) => {
        if (this.openPopover && !this.openPopover.panel.contains(event.target) &&
            !this.openPopover.button.contains(event.target)) this.closePopover();
      };
      document.addEventListener('pointerdown', this.closeOutside);
      this.beforeUnloadHandler = (event) => {
        if (!this.hasUnsavedReview()) return;
        event.preventDefault();
        event.returnValue = '';
      };
      globalThis.addEventListener('beforeunload', this.beforeUnloadHandler);
      // The toggle's label follows the theme however it changes: the toggle
      // itself, a host page setting data-theme, or the system setting under
      // data-theme="auto".
      this.themeHandler = () => this.syncThemeButton();
      this.themeObserver = typeof MutationObserver === 'function'
        ? new MutationObserver(this.themeHandler)
        : null;
      this.themeObserver?.observe(document.documentElement, {
        attributes: true,
        attributeFilter: ['data-theme'],
      });
      this.themeMedia = globalThis.matchMedia?.('(prefers-color-scheme: dark)') || null;
      this.themeMedia?.addEventListener?.('change', this.themeHandler);
      this.syncReviewSaveState();
    }

    hasUnsavedReview() {
      return this.reviewDirty || this.hasUnsavedLine();
    }

    hasUnsavedLine() {
      const move = this.move;
      if (!this.lineDraftChanged() || !move.pts.length) return false;
      const saved = this.lineHandoff;
      return !saved || saved.roiIndex !== move.roiIndex || saved.isNew !== move.isNew ||
        !sameLinePoints(saved.pts, move.pts);
    }

    markReviewDirty() {
      this.reviewVersion++;
      this.reviewDirty = true;
      this.syncReviewSaveState();
    }

    // Use `how` to distinguish a download from a clipboard copy in the review status.
    markReviewSaved(how = 'exported') {
      this.reviewDirty = false;
      this.reviewHandedOff = how;
      this.syncReviewSaveState();
    }

    syncReviewSaveState() {
      this.root.dataset.unsavedReview = String(this.hasUnsavedReview());
      this.syncPrimaryAction();
      if (!this.saveStateBadge) return;
      this.saveStateBadge.dataset.state = this.reviewDirty ? 'dirty' : 'saved';
      // The line's glyph: warn while there is work nobody has exported, ok
      // once it has been handed off, a neutral dot before anything changed.
      this.saveStateLine.dataset.state = this.reviewDirty
        ? 'warn'
        : this.reviewHandedOff ? 'ok' : 'neutral';
      this.saveStateBadge.textContent = this.reviewDirty
        ? 'Review not exported'
        : this.reviewHandedOff === 'copied'
          ? 'Review copied'
          : this.reviewHandedOff === 'exported' ? 'Review exported' : 'Nothing to export yet';
    }

    reportReplacementIssue(message) {
      if (!this.alert) return;
      this.alert.dataset.level = 'error';
      this.alert.textContent = message;
      // A closed disclosure would fold the message and refuse the focus.
      if (this.alertDetails) this.alertDetails.open = true;
      this.detailsSection.open = true;
      this.openDrawer('info');
      this.alert.focus({ preventScroll: true });
    }

    // CSS dimensions do not necessarily change when a window crosses from a
    // standard-density display to a Retina display. Re-arm after every change
    // so the next transition is observed too; canvasSize() then rebuilds both
    // backing stores at the current DPR without changing their CSS geometry.
    armDprWatch() {
      if (this.destroyed || !globalThis.matchMedia) return;
      this.dprMedia?.removeEventListener?.('change', this.dprHandler);
      this.dprMedia = globalThis.matchMedia(
        '(resolution: ' + (globalThis.devicePixelRatio || 1) + 'dppx)',
      );
      this.dprMedia.addEventListener?.('change', this.dprHandler);
    }

    destroy() {
      if (this.destroyed) return;
      this.destroyed = true;
      clearInterval(this.movieTimer);
      this.movieRaster = null;
      this.stageObserver?.disconnect();
      clearTimeout(this.sayTimer);
      globalThis.removeEventListener('resize', this.resizeHandler);
      globalThis.removeEventListener('blur', this.blurHandler);
      globalThis.removeEventListener('beforeunload', this.beforeUnloadHandler);
      this.root.removeEventListener('keydown', this.keyHandler);
      document.removeEventListener('keydown', this.playbackKeys);
      document.removeEventListener('keydown', this.onCopyReplyAction, true);
      this.root.removeEventListener('pointerdown', this.onCopyReplyAction, true);
      document.removeEventListener('pointerdown', this.closeOutside);
      for (const timer of this.copyTimers?.values() || []) clearTimeout(timer);
      this.dprMedia?.removeEventListener?.('change', this.dprHandler);
      this.dprMedia = null;
      this.themeObserver?.disconnect();
      this.themeObserver = null;
      this.themeMedia?.removeEventListener?.('change', this.themeHandler);
      this.themeMedia = null;
      for (const timer of this.downloadTimers) globalThis.clearTimeout(timer);
      this.downloadTimers.clear();
      for (const url of this.downloadUrls) URL.revokeObjectURL(url);
      this.downloadUrls.clear();
      if (this.dragPointerId !== null) {
        try {
          this.kymoCanvas?.releasePointerCapture?.(this.dragPointerId);
        } catch {
          // Capture may already have been released by the browser teardown.
        }
      }
      this.dragging = false;
      this.dragPointerId = null;
      this.dragOrigin = null;
      releaseLoadedImage(this.projectionImage);
      this.projectionImage = null;
      this.intensityCanvases = [];
      this.bandLayer = null;
      if (typeof this.onDestroy === 'function') this.onDestroy();
    }

    build() {
      this.root.replaceChildren();
      this.root.className = 'mk-app mk-pnl';

      this.integrityBadge = el('div', {
        class: 'mk-integrity',
        text: 'Checking file integrity',
        'data-state': 'checking',
        role: 'status',
        'aria-live': 'polite',
      });
      this.saveStateBadge = el('div', {
        class: 'mk-save-state',
        text: 'Nothing to export yet',
        'data-state': 'saved',
        role: 'status',
        'aria-live': 'polite',
      });
      this.saveStateLine = el('div', {
        class: 'mk-status-line mk-save-line',
        'data-state': 'neutral',
      }, [
        el('span', { class: 'mk-glyph', 'aria-hidden': 'true' }),
        this.saveStateBadge,
      ]);
      this.themeButton = el('button', { type: 'button', class: 'mk-theme-toggle' });
      this.themeButton.addEventListener('click', () => this.toggleTheme());
      this.syncThemeButton();
      // The movie's name without ".ome.tif", as every page shows it; the full
      // file name is on hover.
      const fileName = this.doc.source.filename;
      const sourceName = fileName
        ? fileName.replace(/(\.ome)?\.[^.]+$/i, '') || fileName
        : 'in-memory movie';
      const endLabel = this.doc.observation.end === 'unknown'
        ? 'observed end unknown'
        : this.doc.observation.end + ' end observed';
      const facts = [
        markerLabel(this.doc.observation.marker_mode) + ' marker',
        endLabel,
        physicalLabel(this.v),
      ];
      // The shared mtrack header: product and page above, the subject (the
      // movie file) as the title, the theme button on the title's row, and
      // the facts that qualify every number below at full width under them.
      // Details holds the page label so the kymograph stays visible at panel size.
      // The panel's title row: the movie's name on one line (cut with an
      // ellipsis, the full name on hover), the answer beside it (a click
      // opens the Streaks tab), then Export and the "⋯" menu. The host puts
      // its own button over the top-right 100 x 40 px, so the row keeps that
      // corner empty (.mk-header-row).
      this.summaryChip = el('button', {
        type: 'button',
        class: 'mk-summary-chip',
        title: 'Open the streaks table',
      });
      this.summaryChip.addEventListener('click', () => this.openDrawer('streaks'));
      const header = el('header', { class: 'mk-header' }, [
        el('div', { class: 'mk-header-row' }, [
          el('h1', { class: 'mk-title', title: fileName || sourceName, text: sourceName }),
          this.summaryChip,
          el('div', { class: 'mk-header-actions' }, [
            this.buildExportMenu(), this.buildHelp(),
          ]),
        ]),
      ]);
      this.factsLine = facts.join(' · ');
      this.alert = el('p', {
        class: 'mk-alert',
        text: 'The browser is checking the projection, sampled intensities, and document identity.',
        role: 'status',
        'aria-live': 'polite',
        tabindex: '-1',
      });
      // The hash sentence sits behind a disclosure while the digests match. A
      // failure opens it and hides the summary, so the reason is never folded.
      this.alertDetails = el('details', { class: 'mk-integrity-more' }, [
        el('summary', { text: 'More' }),
        this.alert,
      ]);
      this.integrityLine = el('div', {
        class: 'mk-status-line mk-integrity-line',
        'data-state': 'checking',
      }, [
        el('span', { class: 'mk-glyph', 'aria-hidden': 'true' }),
        this.integrityBadge,
        this.alertDetails,
      ]);
      this.qcBanner = this.buildQcBanner();
      const status = el('div', { class: 'mk-status' }, [
        this.integrityLine,
        this.saveStateLine,
      ]);
      this.summary = el('p', { class: 'mk-summary' });
      // Flags that change what a reader can do with the number stay on the
      // first screen; the rest live in Details with the full messages.
      const shown = this.doc.qc.flags.filter((flag) => Object.hasOwn(FIRST_SCREEN_QC, flag.code));
      this.qcAlert = shown.length ? el('ul', {
        class: 'mk-qc-alert',
        'aria-label': 'Warnings that change the numbers',
      }, shown.map((flag) => el('li', { 'data-code': flag.code }, [
        el('span', { class: 'mk-glyph', 'aria-hidden': 'true' }),
        el('span', { text: FIRST_SCREEN_QC[flag.code] ?? flag.message, title: flag.message }),
      ]))) : null;
      this.sidebar = this.buildSidebar();
      const kymoCard = this.buildKymographCard();
      this.buildMeasureCard();
      this.resultsTable = this.buildResultsTable();
      this.decideCard = this.buildDecideCard();
      this.measurementsCard = this.buildMeasurementsCard();
      this.context = this.buildContextCard();
      this.projectionPanel = this.buildProjectionPanel();
      this.context.querySelector('summary').after(status);
      this.context.append(this.summary, this.kymoCounts, this.buildFooter());

      // ---- The panel: the same rows as the tracks viewer ----
      // Title / tool strip / status line / the pictures / playback / drawer tabs. The
      // page never scrolls; the pictures take what the rows leave. Under
      // 560 px of height the strip is a rail at the pictures' left (CSS).
      const icon = (name, node) => { node.dataset.icon = name; return node; };
      icon('chat', this.copyChatButton);
      icon('fiji', this.fijiButton);
      this.displayButton = icon('layers', el('button', {
        type: 'button',
        class: 'mk-display-toggle',
        text: 'Layers',
        title: 'Contrast, pixel shape and colours',
        'aria-expanded': 'false',
      }));
      // In the short panel the drawer has no tab row of its own: this rail
      // button opens it, as on the tracks viewer.
      this.railDrawerButton = icon('results', el('button', {
        type: 'button',
        class: 'mk-rail-drawer',
        text: 'Streaks',
        title: 'Streaks, lines and info',
        'aria-expanded': 'false',
      }));
      this.railDrawerButton.addEventListener('click', () => this.toggleDrawer(this.drawerTab || 'streaks'));
      for (const button of [this.displayButton, this.fijiButton, this.copyChatButton, this.railDrawerButton]) {
        const label = button.textContent;
        button.setAttribute('aria-label', label);
        button.replaceChildren(el('span', {
          class: 'mk-tool-label', text: label,
        }));
      }
      const toolButton = (name, label, title, onClick) => {
        const button = icon(name, el('button', {
          type: 'button', title, 'aria-label': label,
        }, [el('span', { class: 'mk-tool-label', text: label })]));
        button.addEventListener('click', onClick);
        return button;
      };
      this.toolButtons = new Map([
        ['pick', toolButton('pick', 'Pick', 'Pick a streak', () => this.setTool('pick'))],
        ['streak', toolButton('streak', 'Streak', 'Draw a streak on the kymograph', () => this.setTool('streak'))],
        ['line', toolButton('line', 'Line', 'Move the line on the movie or draw a new one', () => this.setTool('line'))],
      ]);
      this.stripUndo = toolButton('undo', 'Undo', 'Undo the last change (Cmd or Ctrl + Z)', () => this.stepHistory(-1));
      this.movieTransport = this.buildMovieTransport();
      this.syncTools();
      const strip = el('div', { class: 'mk-toolstrip', role: 'toolbar', 'aria-label': 'Tools' }, [
        el('div', { class: 'mk-tgroup' }, [...this.toolButtons.values(), this.stripUndo]),
        el('div', { class: 'mk-tgroup mk-tright' }, [
          this.displayButton, this.fijiButton, this.copyChatButton, this.railDrawerButton,
        ]),
      ]);
      kymoCard.querySelector('.mk-line-actions')?.remove();

      // The status line: the cursor's place on the kymograph (or the movie),
      // then the reply to the last action, then the line's name as a hint.
      this.statusCursor = el('span', { class: 'mk-st-cursor', 'data-part': 'cursor' });
      this.statusSay = el('span', { class: 'mk-st-say', role: 'status', 'aria-live': 'polite' });
      this.kymoReadout.classList.add('mk-sr-only');
      this.streakTarget = el('span', { class: 'mk-st-draft', role: 'status' });
      this.draftRate = el('span', { class: 'mk-st-draft', 'data-part': 'draft-rate', role: 'status' });
      this.chipAccept = el('button', { type: 'button', text: 'Accept', 'aria-label': 'Accept proposed line', title: 'Accept line (y)' });
      this.chipReject = el('button', { type: 'button', text: 'Reject', 'aria-label': 'Reject proposed line', title: 'Reject line (x)' });
      const decide = (status) => {
        this.setReviewStatus(status);
        if (this.rejectConfirm.hidden) this.kymoCanvas.focus({ preventScroll: true });
      };
      this.chipAccept.addEventListener('click', () => decide('accepted'));
      this.chipReject.addEventListener('click', () => decide('rejected'));
      this.chipName = el('strong', { class: 'mk-chip-name' });
      this.chipCompact = el('button', { type: 'button', class: 'mk-compact-decision', hidden: true });
      this.chipCompact.addEventListener('click', () => {
        this.openDrawer('lines');
        this.acceptButton.focus({ preventScroll: true });
      });
      this.lineChip = el('div', { class: 'mk-line-chip', role: 'group', 'aria-label': 'Proposed line', hidden: true },
        [this.chipName, this.chipAccept, this.chipReject, this.chipCompact]);
      this.lineSwitches = el('div', { class: 'mk-line-switches', role: 'group', 'aria-label': 'Choose line' });
      this.lineSwitches.hidden = this.doc.rois.length < 2;
      this.lineSwitchButtons = this.doc.rois.map((roi, index) => {
        const button = el('button', {
          type: 'button', text: this.lineLetter(roi.id), 'aria-label': this.lineName(roi.id),
        });
        button.addEventListener('click', () => {
          if (this.selected !== index) this.selectRoi(index);
        });
        return button;
      });
      this.lineSwitches.append(...this.lineSwitchButtons);
      this.statusLine = el('div', { class: 'mk-statusline' }, [
        this.statusSay,
        this.kymoNotice,
        this.draftRate,
        this.streakTarget,
        this.lineSwitches,
        this.lineChip,
        this.streakBar,
        el('div', { class: 'mk-st-hint' }, [this.kymoTitle, this.kymoHelp]),
        this.statusCursor,
        this.projectionReadout,
      ]);


      // Fit the movie beside or above the kymograph where there is room.
      // A smaller stage uses a corner inset.
      const contrastRow = this.blackInput.closest('.mk-toolbar');
      kymoCard.replaceChildren(
        this.lineMarkNode,
        this.kymoDesc,
        this.kymoCanvas.closest('.mk-kymo-wrap'),
        this.kymoReadout,
        this.kymoCursorStatus,
      );
      this.matteKey = el('div', { class: 'mk-matte-key', role: 'group', 'aria-label': 'Streak key' });
      kymoCard.append(this.matteKey);
      this.stage = el('div', { class: 'mk-stage' }, [kymoCard, this.projectionPanel, this.draftBar]);

      this.drawerEl = this.buildDrawer({
        streaks: [this.resultsTable, this.measurementsCard],
        lines: [this.decideCard, this.measureSection, this.sidebar],
        info: [this.buildMethodSection(), this.context],
      });

      this.root.append(header);
      if (this.qcAlert) this.root.append(this.qcAlert);
      this.root.append(strip, this.statusLine, this.handoff,
        this.stage, this.movieTransport, this.drawerEl, this.buildFijiMenu(), this.helpPopover,
        this.buildLayers(contrastRow));
      this.syncHandoffActions();
      // Redraw both pictures at their new sizes, once per frame.
      if (typeof globalThis.ResizeObserver === 'function') {
        let queued = false;
        this.stageObserver = new globalThis.ResizeObserver(() => {
          if (queued || this.destroyed) return;
          queued = true;
          requestAnimationFrame(() => {
            queued = false;
            if (this.destroyed) return;
            this.drawProjection();
            this.drawKymograph();
            this.placeDraftCard();
          });
        });
        this.stageObserver.observe(this.stage);
        this.stageObserver.observe(this.projectionCanvas);
      }
      this.renderSummary();
    }

    // The drawer: closed by default; the tab row is its handle. One open
    // pane at a time; a click on the open tab closes it.
    buildDrawer(panes) {
      const names = { streaks: 'Streaks', lines: 'Lines', info: 'Info' };
      this.drawerTabs = new Map();
      this.drawerPanes = new Map();
      this.drawerOpen = false;
      this.drawerTab = null;
      const tabs = el('div', { class: 'mk-tabs', role: 'tablist', 'aria-label': 'Drawer' });
      const host = el('div', { class: 'mk-pane-host' });
      for (const [key, children] of Object.entries(panes)) {
        const tab = el('button', {
          type: 'button',
          class: 'mk-tab',
          role: 'tab',
          id: 'mk-tab-' + key,
          'aria-selected': 'false',
          'aria-controls': 'mk-pane-' + key,
          'data-tab': key,
          text: names[key],
        });
        tab.addEventListener('click', () => this.toggleDrawer(key));
        const pane = el('div', {
          class: 'mk-pane',
          role: 'tabpanel',
          id: 'mk-pane-' + key,
          'aria-labelledby': 'mk-tab-' + key,
          'data-pane': key,
          hidden: 'hidden',
        }, children.filter(Boolean));
        tabs.appendChild(tab);
        host.appendChild(pane);
        this.drawerTabs.set(key, tab);
        this.drawerPanes.set(key, pane);
      }
      this.drawerToggle = el('button', {
        type: 'button',
        class: 'mk-drawer-toggle',
        text: '▴',
        'aria-label': 'Open the drawer',
        'aria-expanded': 'false',
      });
      this.drawerToggle.addEventListener('click', () => {
        if (this.drawerOpen) this.closeDrawer();
        else this.openDrawer(this.drawerTab || 'streaks');
      });
      return el('div', { class: 'mk-drawer' }, [
        el('div', { class: 'mk-tabbar' }, [tabs, this.drawerToggle]),
        host,
      ]);
    }

    toggleDrawer(key) {
      if (this.drawerOpen && this.drawerTab === key) this.closeDrawer();
      else this.openDrawer(key);
    }

    openDrawer(key) {
      if (!this.drawerPanes?.has(key)) return;
      this.drawerOpen = true;
      this.drawerTab = key;
      this.syncDrawer();
    }

    closeDrawer() {
      if (!this.drawerOpen) return false;
      this.drawerOpen = false;
      this.syncDrawer();
      return true;
    }

    syncDrawer() {
      const open = this.drawerOpen;
      this.root.classList.toggle('mk-drawer-open', open);
      for (const [name, tab] of this.drawerTabs) {
        const shown = open && name === this.drawerTab;
        tab.setAttribute('aria-selected', String(name === this.drawerTab));
        this.drawerPanes.get(name).hidden = !shown;
      }
      this.drawerToggle.textContent = open ? '▾' : '▴';
      this.drawerToggle.setAttribute('aria-label', open ? 'Close the drawer' : 'Open the drawer');
      this.drawerToggle.setAttribute('aria-expanded', String(open));
      this.displayButton.setAttribute('aria-expanded', String(open && this.drawerTab === 'display'));
      this.railDrawerButton.setAttribute('aria-expanded', String(open));
      this.drawProjection();
      this.drawKymograph();
      if (open) this.syncTableOverflow();
    }

    // A reply in the status line. A failure stays; anything else clears
    // after a few seconds, so the line goes back to the cursor and the hint.
    say(text, keep = false) {
      if (!this.statusSay) return;
      clearTimeout(this.sayTimer);
      if (!this.linePrompt) this.statusLine.classList.remove('mk-line-prompt');
      this.statusSay.textContent = text;
      this.statusSay.title = text;
      this.statusLine.classList.toggle('mk-status-priority', !!text);
      this.syncLineChip();
      if (!keep && text) {
        this.sayTimer = setTimeout(() => {
          if (!this.destroyed && this.statusSay.textContent === text) this.say('');
        }, 4000);
      }
    }

    // Keep the kymograph and its frame cursor visible under an enlarged movie.
    setMovieBig(big) {
      this.root.dataset.movie = big ? 'big' : '';
      if (this.movieToggle) {
        const label = big ? 'Shrink movie' : 'Enlarge movie';
        this.movieToggle.dataset.icon = big ? 'shrink' : 'enlarge';
        this.movieToggle.setAttribute('aria-label', label);
        this.movieToggle.title = label;
        this.movieToggle.setAttribute('aria-pressed', String(!!big));
      }
      this.drawProjection();
      this.drawKymograph();
    }

    canPlayMovie() {
      const movie = this.currentDecoded()?.movie;
      return movie?.count > 1 && this.integrity === 'verified' && this.tool === 'pick';
    }

    buildMovieTransport() {
      this.playMovieButton = el('button', { type: 'button', class: 'mk-play-movie' });
      this.playMovieButton.addEventListener('click', () => this.toggleMovie());
      this.movieCounter = el('span', { class: 'mk-movie-counter' });
      this.movieCounterWidth = el('span', { class: 'mk-movie-counter-width', 'aria-hidden': 'true' });
      const counter = this.movieCounterButton = el('button', {
        type: 'button', class: 'mk-movie-counter-btn', 'aria-label': 'Frame: click to type one',
        title: 'Click to type a movie frame. Fiji counts from 1.',
      }, [this.movieCounter, this.movieCounterWidth]);
      const entry = this.movieEntry = el('input', {
        type: 'text', inputmode: 'numeric', autocomplete: 'off',
        'aria-label': 'Go to a frame number, then press Enter',
      });
      const message = el('span', { class: 'mk-movie-entry-msg', role: 'status', hidden: true });
      const edit = this.movieEdit = el('span', { class: 'mk-movie-edit', hidden: true }, [entry, message]);
      const clearError = () => {
        entry.removeAttribute('aria-invalid');
        message.hidden = true;
      };
      const close = () => {
        edit.hidden = true;
        counter.hidden = false;
        clearError();
      };
      counter.addEventListener('click', () => {
        const movie = this.currentDecoded().movie;
        entry.value = String(this.sourceFrameForRow(this.movieRowAt(this.movieIndex, movie)));
        counter.hidden = true;
        edit.hidden = false;
        entry.focus();
        entry.select();
      });
      entry.addEventListener('blur', close);
      entry.addEventListener('input', clearError);
      entry.addEventListener('keydown', (event) => {
        if (event.key !== 'Enter' && event.key !== 'Escape') return;
        event.preventDefault();
        event.stopPropagation();
        if (event.key === 'Enter') {
          const input = entry.value.trim();
          const frame = Number(input);
          if (!/^\d+$/.test(input) || !Number.isSafeInteger(frame)) {
            entry.setAttribute('aria-invalid', 'true');
            message.textContent = 'Type a movie frame number.';
            message.hidden = false;
            return;
          }
          const movie = this.currentDecoded().movie;
          const distance = (index) => Math.abs(this.sourceFrameForRow(this.movieRowAt(index, movie)) - frame);
          let nearest = 0;
          for (let i = 1; i < movie.count; i++) {
            if (distance(i) < distance(nearest)) nearest = i;
          }
          this.seekMovieIndex(nearest);
        }
        close();
        counter.focus({ preventScroll: true });
      });
      this.movieSlider = el('input', {
        type: 'range', class: 'mk-movie-slider', min: '0', max: '0', step: '1', value: '0',
        'aria-label': 'Frame',
      });
      this.movieSlider.addEventListener('input', () => this.seekMovieIndex(Number(this.movieSlider.value)));
      return el('div', { class: 'mk-movie-transport', role: 'group', 'aria-label': 'Frames' }, [
        this.playMovieButton, counter, edit, this.movieSlider,
      ]);
    }

    syncMovieControls() {
      const movie = this.currentDecoded()?.movie;
      const playing = this.movieTimer !== null;
      const action = playing ? 'Pause' : 'Play';
      const enabled = this.canPlayMovie();
      this.movieTransport.hidden = !(movie?.count > 1);
      this.playMovieButton.disabled = this.movieSlider.disabled = this.movieCounterButton.disabled = !enabled;
      if (!enabled && !this.movieEdit.hidden) this.movieEntry.blur();
      this.playMovieButton.textContent = playing ? '❙❙' : '▶';
      this.playMovieButton.setAttribute('aria-label', action + ' movie');
      this.playMovieButton.title = action + ' movie (Space)';
      if (movie?.count > 1) {
        this.movieSlider.max = String(movie.count - 1);
        const last = this.sourceFrameForRow(movie.last);
        this.movieCounterWidth.replaceChildren(el('b', { text: String(last) }),
          ' / ' + last + this.movieTimeLabel(movie.last));
        this.syncMoviePosition();
      }
    }

    movieTimeLabel(row) {
      const time = this.sourceTime(this.currentRoi().sampling.frame_indices[row]);
      return time === null ? '' : ' · ' + time.toFixed(1) + '\u00a0s';
    }

    syncMoviePosition() {
      const movie = this.currentDecoded().movie;
      const index = this.movieIndex;
      const row = this.movieRowAt(index, movie);
      const frame = this.sourceFrameForRow(row);
      const context = this.movieTimeLabel(row);
      this.movieCounter.replaceChildren(el('b', { text: String(frame) }),
        ' / ' + this.sourceFrameForRow(movie.last) + context);
      this.movieSlider.value = String(index);
      this.movieSlider.style.setProperty('--fill', (100 * index / (movie.count - 1)) + '%');
      this.movieSlider.setAttribute('aria-valuetext', 'Frame ' + frame + context);
    }

    pauseMovie() {
      if (this.movieTimer === null) return;
      clearInterval(this.movieTimer);
      this.movieTimer = null;
      this.syncMovieControls();
      this.renderMovieCursor();
    }

    toggleMovie() {
      if (!this.canPlayMovie()) return;
      if (this.movieTimer !== null) {
        this.pauseMovie();
        return;
      }
      const last = this.currentDecoded().movie.count - 1;
      this.movieTimer = setInterval(() => {
        this.showMovieFrame(this.movieIndex + 1);
        if (this.movieIndex === last) this.pauseMovie();
      }, 1000 / MOVIE_FPS);
      this.syncMovieControls();
      this.showMovieFrame(this.movieIndex >= last ? 0 : this.movieIndex);
    }

    onPlaybackKey(event) {
      const sliderFocused = event.target === this.movieSlider;
      if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey ||
          !this.canPlayMovie() ||
          (!sliderFocused && event.target?.closest?.('input, select, textarea, [contenteditable]'))) return false;
      if (event.key === ' ') {
        if (event.target !== this.movieToggle &&
            event.target?.closest?.('button, a, summary, [role="tab"], [role="dialog"], [tabindex]:not(canvas)')) return false;
        event.preventDefault();
        if (!event.repeat) this.toggleMovie();
        return true;
      }
      const index = this.movieIndex;
      const step = event.shiftKey ? 10 : 1;
      let next;
      switch (event.key) {
        case 'Home': next = 0; break;
        case 'End': next = this.currentDecoded().movie.count - 1; break;
        case 'ArrowLeft':
        case ',': next = index - step; break;
        case 'ArrowRight':
        case '.': next = index + step; break;
        case '<': next = index - 1; break;
        case '>': next = index + 1; break;
        default: return false;
      }
      event.preventDefault();
      this.seekMovieIndex(next);
      return true;
    }

    seekMovieIndex(index) {
      if (!this.canPlayMovie()) return;
      this.pauseMovie();
      this.showMovieFrame(index);
      const frame = this.kymoCanvas.dataset.movieFrame;
      if (this.kymoCursorStatus) this.kymoCursorStatus.textContent = 'Movie frame ' + frame;
    }

    showMovieFrame(index) {
      const movie = this.currentDecoded().movie;
      this.movieIndex = Math.max(0, Math.min(index, movie.count - 1));
      this.syncMoviePosition();
      this.drawProjection();
      this.renderMovieCursor();
    }

    seekMovieRow(row) {
      const { stride, count, last } = this.currentDecoded().movie;
      const index = Math.min(count - 1, Math.round(row / stride));
      const nearest = Math.abs(last - row) < Math.abs(index * stride - row) ? count - 1 : index;
      this.seekMovieIndex(nearest);
    }

    movieRowAt(index, movie) {
      return Math.min(index * movie.stride, movie.last);
    }

    movieRow() {
      const movie = this.currentDecoded()?.movie;
      return movie && this.integrity === 'verified' && this.tool === 'pick'
        ? this.movieRowAt(this.movieIndex, movie) : null;
    }

    renderMovieCursor() {
      const row = this.movieRow();
      const plot = this.kymoPlot;
      const shown = row !== null && plot !== null && !this.pictureExport;
      this.movieSweep.hidden = !shown;
      if (!shown) {
        delete this.kymoCanvas.dataset.movieFrame;
        delete this.kymoCanvas.dataset.movieRow;
        return;
      }
      const { y } = this.canvasPoint({ row, column: this.viewSpan().lo });
      const bottom = plot.top + plot.plotH;
      Object.assign(this.movieSweep.style, {
        left: plot.left + 'px', top: Math.min(y, bottom - 1) + 'px',
        width: plot.plotW + 'px', height: Math.max(1, bottom - y) + 'px',
      });
      this.movieSweep.toggleAttribute('data-playing', this.movieTimer !== null);
      this.kymoCanvas.dataset.movieRow = String(row);
      this.kymoCanvas.dataset.movieFrame = String(this.sourceFrameForRow(row));
    }

    sourceFrameForRow(row) {
      return this.sourceFrame(this.currentRoi().sampling.frame_indices[row]);
    }

    movieFrameImage(movie) {
      if (!this.movieRaster) {
        const canvas = document.createElement('canvas');
        canvas.width = movie.width;
        canvas.height = movie.height;
        const context = canvas.getContext('2d', { alpha: false });
        this.movieRaster = { canvas, context, image: context.createImageData(movie.width, movie.height), index: -1 };
      }
      const raster = this.movieRaster;
      if (raster.index !== this.movieIndex) {
        const size = movie.width * movie.height;
        const start = size * this.movieIndex;
        for (let i = 0; i < size; i++) {
          const gray = movie.bytes[start + i];
          const at = i * 4;
          raster.image.data[at] = gray;
          raster.image.data[at + 1] = gray;
          raster.image.data[at + 2] = gray;
          raster.image.data[at + 3] = 255;
        }
        raster.context.putImageData(raster.image, 0, 0);
        raster.index = this.movieIndex;
      }
      return raster.canvas;
    }

    // One Export button, three plain choices. A host that blocks downloads
    // gets the copy-out panel instead (deliver).
    buildExportMenu() {
      this.exportToggle = el('button', {
        type: 'button',
        class: 'mk-btn-quiet mk-export-toggle',
        text: 'File',
        'aria-expanded': 'false',
      });
      const choice = (text, kind, title) => {
        const button = el('button', { type: 'button', class: 'mk-export-choice', text, title, disabled: 'disabled' });
        button.addEventListener('click', () => {
          this.closeExportMenu(true);
          this.deliver(kind, true);
        });
        return button;
      };
      const marks = choice('Marks file', 'json', 'Your accept, reject and drawn streaks, to apply later');
      const csv = choice('Streaks table', 'csv', 'Every streak with its speed, direction and status');
      const png = choice('Picture', 'png', 'Save the kymograph and its streaks');
      this.exportButtons = [marks, csv, png];
      this.exportMenu = el('div', {
        class: 'mk-export-menu',
        role: 'group',
        'aria-label': 'Export choices',
        hidden: 'hidden',
      }, [csv, png, marks]);
      this.exportToggle.addEventListener('click', () => {
        if (this.exportMenu.hidden) {
          this.openExportMenu();
        } else {
          this.closeExportMenu();
        }
      });
      this.exportMenu.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') {
          event.stopPropagation();
          this.closeExportMenu(true);
        }
      });
      return el('div', { class: 'mk-export' }, [this.exportToggle, this.exportMenu]);
    }

    openExportMenu() {
      this.closePopover();
      this.exportMenu.hidden = false;
      this.exportToggle.setAttribute('aria-expanded', 'true');
      this.exportMenu.querySelector('button:not(:disabled)')?.focus();
    }

    closeExportMenu(returnFocus = false) {
      if (!this.exportMenu || this.exportMenu.hidden) return false;
      this.exportMenu.hidden = true;
      this.exportToggle.setAttribute('aria-expanded', 'false');
      if (returnFocus) this.exportToggle.focus();
      return true;
    }

    buildHelp() {
      const button = el('button', {
        type: 'button', class: 'mk-btn-quiet mk-help-toggle', text: '?', title: 'Help', 'aria-label': 'Help',
      });
      const row = (key, words) => el('li', {}, [
        el('kbd', { text: key }), document.createTextNode(' ' + words),
      ]);
      this.helpPopover = el('div', {
        class: 'mk-popover mk-help-popover', role: 'dialog', 'aria-label': 'Help', hidden: true, tabindex: '-1',
      }, [
        el('h2', { text: 'Keyboard shortcuts' }),
        el('ul', {}, [
          ...(this.v.decoded.some(({ movie }) => movie?.count > 1) ? [
            row('Space', 'Play or pause the movie'),
            row('← → , .', 'Step movie frames'),
            row('Home End', 'First or last movie frame'),
            row('← / →', 'Step through movie frames with Pick'),
          ] : []),
          row('c', 'Copy for chat'),
          row('y / x', 'Accept or reject the picked streak or named line'),
          row('r', 'Redraw the picked streak'),
          row('Delete', 'Delete the picked drawn streak'),
          row('⌘Z / Ctrl+Z', 'Undo'),
          row('⇧⌘Z / Shift+Ctrl+Z', 'Redo'),
          row('Enter', 'Add a draft streak'),
          row('Esc', 'Close or cancel'),
        ]),
      ]);
      this.bindPopover(button, this.helpPopover, 'dialog');
      return button;
    }

    buildLayers(contrast) {
      const panel = el('div', {
        class: 'mk-popover mk-layers-popover', role: 'dialog', 'aria-label': 'Layers', hidden: true,
      }, [contrast, this.scaleReadout, this.legend, this.themeButton]);
      this.bindPopover(this.displayButton, panel, 'dialog');
      return panel;
    }

    // The identity line every mtrack page ends with, in the gallery's form.
    // Every field is one the record already carries.
    buildFooter() {
      const doc = this.doc;
      return el('footer', { class: 'mk-footer' }, [
        // The record's schema name and id stay in the exported files.
        el('span', { text: 'mtrack ' + doc.mtrack_version }),
        el('span', { text: 'made ' + doc.generated_at.replace('T', ' ').replace(/Z$/, ' UTC') }),
        el('span', { text: 'works offline' }),
      ]);
    }

    // data-theme lives on <html>. Python writes "light" unless asked otherwise;
    // "auto" follows the operating system and is the only value that does.
    currentTheme() {
      const theme = document.documentElement.getAttribute('data-theme');
      if (theme === 'dark') return 'dark';
      if (theme === 'auto' && globalThis.matchMedia?.('(prefers-color-scheme: dark)').matches) {
        return 'dark';
      }
      return 'light';
    }

    toggleTheme() {
      const next = this.currentTheme() === 'dark' ? 'light' : 'dark';
      document.documentElement.setAttribute('data-theme', next);
      this.syncThemeButton();
    }

    // The label names what the button does, not the theme on screen. The
    // visible words are the whole accessible name: "Switch to dark theme"
    // did not start with "Dark theme", so a voice command saying what is on
    // the button matched only by luck.
    syncThemeButton() {
      if (!this.themeButton) return;
      const dark = this.currentTheme() === 'dark';
      this.themeButton.textContent = dark ? 'Light theme' : 'Dark theme';
      this.themeButton.removeAttribute('aria-label');
    }

    // Show record-level QC codes before the measurements. The provenance card carries
    // their complete messages.
    buildQcBanner() {
      const flags = this.doc.qc.flags;
      if (!flags.length) return null;
      const counts = new Map();
      for (const flag of flags) counts.set(flag.level, (counts.get(flag.level) || 0) + 1);
      // Order is warn first: the level that changes the values leads.
      const summary = ['warn', 'info']
        .filter((level) => counts.has(level))
        .map((level) => counts.get(level) + (level === 'warn' ? ' warnings' : ' for reference'))
        .concat(
          [...counts.keys()]
            .filter((level) => level !== 'warn' && level !== 'info')
            .map((level) => counts.get(level) + (level === 'warn' ? ' warnings' : ' for reference')),
        )
        .join(' · ');
      // Show counts here and full flag messages in provenance.
      const jump = el('button', {
        type: 'button',
        class: 'mk-qc-jump',
        text: 'Full messages',
      });
      jump.addEventListener('click', () => this.goToStep('provenance'));
      return el('section', {
        class: 'mk-qc',
        'data-worst': counts.has('warn') ? 'warn' : 'info',
        'aria-label': 'Notes from the source file',
      }, [
        el('p', { class: 'mk-status-line mk-qc-line' }, [
          el('span', { class: 'mk-glyph', 'aria-hidden': 'true' }),
          el('span', { class: 'mk-qc-body' }, [
            el('span', {
              class: 'mk-qc-count',
              text: 'Source record: ' + flags.length +
                (flags.length === 1 ? ' note' : ' notes') +
                ' (' + summary + ')',
            }),
          ]),
        ]),
        el('details', { class: 'mk-qc-more' }, [
          el('summary', { text: 'What these levels mean' }),
          el('p', {
            class: 'mk-qc-note',
            text: 'Warnings change the reported values. Other notes explain how the file was made.',
          }),
          jump,
        ]),
      ]);
    }

    // The strip is built once and then updated in place. Rebuilding it on every
    // pointer move during a drag would churn focus and the accessibility tree.
    //
    // One row of numbered circles. Only a blocked step shows its note, under
    // its label; the current step's note goes into the one status sentence
    // under the row. Every note stays on the button's title and aria-label.
    buildSteps() {
      const list = el('ol', { class: 'mk-step-list' });
      this.stepNodes = STEP_DEFS.map((def, index) => {
        const note = el('span', { class: 'mk-step-note' });
        const circle = el('span', {
          class: 'mk-step-index',
          'aria-hidden': 'true',
          text: String(index + 1),
        });
        const button = el('button', { type: 'button', class: 'mk-step', 'data-state': 'todo' }, [
          circle,
          el('span', { class: 'mk-step-body' }, [
            el('span', { class: 'mk-step-label', text: def.label }),
            note,
          ]),
        ]);
        button.addEventListener('click', () => this.goToStep(def.target));
        const item = el('li', {}, [button]);
        list.appendChild(item);
        return { def, button, note, circle, item };
      });
      // Not live: the sentence follows every drag move, and the step buttons
      // already carry the same state in their accessible names.
      this.stepStatus = el('p', { class: 'mk-step-status' });
      this.stepScroller = el('div', { class: 'mk-steps-scroll' }, [list]);
      this.currentStepIndex = -1;
      return el('nav', { class: 'mk-steps', 'aria-label': 'Kymograph review sequence' }, [
        this.stepScroller,
        this.stepStatus,
      ]);
    }

    // The strip is a shortcut, not a wizard: every step stays reachable, and
    // pressing one moves focus to the control that does the work.
    goToStep(target) {
      const targets = {
        roi: this.roiList.querySelector('.mk-roi[aria-current="true"]') ||
          this.roiList.querySelector('.mk-roi'),
        projection: this.projectionCanvas,
        direction: this.directionSelect,
        kymograph: this.kymoCanvas,
        endpoints: this.startFrame,
        classification: this.classSelect,
        exportReview: this.exportButtons?.[0],
        // Not a review step: the QC banner's route to the full flag text. The
        // section is rebuilt on every ROI change, so it is read at call time.
        provenance: this.qcHeading || this.provenance,
      };
      const node = targets[target];
      if (!node) return;
      if (target === 'provenance') this.openDrawer('info');
      if (target === 'provenance' && this.detailsSection) this.detailsSection.open = true;
      // Set `scroll-margin` on each jump target so `scrollIntoView` leaves space around it
      // without changing layout.
      node.style.scrollMarginTop = '16px';
      node.style.scrollMarginBottom = '96px';
      // block: 'nearest' with no behavior option means an instant jump, which
      // is what a reduced-motion preference asks for anyway.
      node.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      if (!node.disabled) node.focus({ preventScroll: true });
    }

    // Each step reports done/blocked from state the page already holds. The
    // first step that is neither becomes the current one, so the strip cannot
    // claim progress the record does not show.
    updateSteps() {
      if (!this.stepNodes) return;
      const roi = this.currentRoi();
      const review = this.currentReview();
      const decided = this.doc.rois.filter(
        (value) => this.reviews.get(value.id).review_status !== 'proposed',
      ).length;
      const total = this.doc.rois.length;
      const geometry = roiGeometry(roi);
      const decoded = this.currentDecoded();
      const timeAxis = this.hasTimeAxis();
      const presentation = this.measurementPresentationState();
      const roiSegments = presentation.roiCounts.get(roi.id) || 0;
      const phased = presentation.phasedByRoi.get(roi.id) || 0;
      const directionKnown = review.growth_direction !== 'unknown';
      const phaseAvailable = directionKnown && this.doc.observation.marker_mode !== 'unknown';
      // A blocked step names what unblocks it. "no segment on this ROI" in the
      // warning colour described the result of the block, not its cause.
      const drawBlocker = !timeAxis
        ? 'one frame: no time axis'
        : review.review_status === 'rejected'
          ? 'ROI rejected'
          : review.review_status !== 'accepted' ? 'accept the ROI first' : null;
      const roiChosen = this.roiChosen || total === 1 || decided > 0 ||
        this.measurements.length > 0;
      const states = [
        {
          done: roiChosen,
          blocked: false,
          // Count first: the label is free text and the clamp cuts its end.
          note: decided + ' of ' + total + ' decided · ' + this.lineName(roi.id),
        },
        {
          done: review.review_status !== 'proposed',
          blocked: false,
          // No-break spaces keep each number with its unit when the note wraps.
          note: 'along\u00a0' + fmt(geometry.pathPx, 1) + '\u00a0px, straight\u00a0' +
            fmt(geometry.endpointPx, 1) + '\u00a0px',
        },
        {
          done: review.review_status === 'accepted' && directionKnown,
          blocked: review.review_status === 'rejected',
          note: review.review_status === 'rejected'
            ? 'rejected: nothing to measure'
            : review.review_status + ' · direction ' + directionLabel(review.growth_direction),
          reason: 'This ROI is rejected, so nothing on it can be measured.',
        },
        {
          // Reading is done once the reviewer has touched the kymograph (or
          // already has segments on it); accepting the ROI alone is not.
          done: review.review_status === 'accepted' && timeAxis &&
            (this.kymoReadRois.has(roi.id) || roiSegments > 0),
          blocked: !timeAxis,
          note: timeAxis
            ? decoded.rows + '\u00a0frames × ' + decoded.cols + '\u00a0samples'
            : 'one frame: no time axis',
          reason: 'One loaded frame: the kymograph has no time axis.',
        },
        {
          done: roiSegments > 0,
          blocked: drawBlocker !== null,
          note: drawBlocker && !roiSegments
            ? drawBlocker
            : roiSegments
              ? roiSegments + (roiSegments === 1 ? ' segment' : ' segments') +
                ' on this ROI'
              : 'no segment on this ROI',
          reason: !timeAxis
            ? 'Drawing needs a time axis, and this movie has one loaded frame.'
            : review.review_status === 'rejected'
              ? 'Drawing is closed on a rejected ROI.'
              : 'Drawing opens when you accept the ROI in Step 3.',
        },
        {
          done: roiSegments > 0 && phased === roiSegments,
          blocked: !phaseAvailable,
          note: !phaseAvailable
            ? (directionKnown ? 'marker mode unknown' : 'set a growth direction first')
            : roiSegments
              ? phased + ' of ' + roiSegments + ' segments have a phase'
              : 'no segment yet',
          reason: directionKnown
            ? 'Only unclassified is available while the marker mode is unknown.'
            : 'Phases open when you set a growth direction.',
        },
        {
          done: false,
          blocked: this.integrity !== 'verified',
          note: this.integrity === 'checking'
            ? 'blocked: checking file integrity'
            : this.integrity === 'failed'
              ? 'blocked: digests do not match'
              : decided + ' of ' + total + ' ROI decisions · ' + this.measurements.length +
                (this.measurements.length === 1 ? ' segment' : ' segments'),
          reason: this.integrity === 'failed'
            ? 'Export is off because the file digests do not match.'
            : 'Export opens when the file integrity checks finish.',
        },
      ];
      let currentAssigned = false;
      let current = -1;
      let previousDone = false;
      states.forEach((state, index) => {
        const node = this.stepNodes[index];
        // A tick means this step and every step before it is done, so the strip
        // never shows a later step ticked while an earlier one is current.
        const earned = state.done && (index === 0 || previousDone);
        let name = state.blocked ? 'blocked' : earned ? 'done' : 'todo';
        if (!currentAssigned && !state.blocked && !earned) {
          name = 'now';
          currentAssigned = true;
          current = index;
        }
        node.button.dataset.state = name;
        node.circle.textContent = name === 'done' ? '\u2713' : String(index + 1);
        node.item.dataset.afterDone = String(previousDone);
        previousDone = name === 'done';
        node.note.textContent = state.note;
        // Notes wrap to two lines; step 1's carries the free-text ROI label and
        // can still be clamped. Set unconditionally rather than on a measured
        // overflow: the measurement would have to be redone on every resize,
        // and a title that is sometimes absent is worse than one that is
        // sometimes redundant. The aria-label below already carries the same
        // text for readers who never see a tooltip.
        node.note.title = state.note;
        if (name === 'now') node.button.setAttribute('aria-current', 'step');
        else node.button.removeAttribute('aria-current');
        node.button.setAttribute(
          'aria-label',
          'Step ' + (index + 1) + ', ' + node.def.label + ', ' +
            STEP_STATE_WORDS[name] + ': ' + state.note + '.',
        );
      });
      this.renderStepStatus(current, states);
    }

    // One sentence for the current step, then at most one for what is
    // holding a later step back: the first blocked step after the current
    // one, or the first blocked step at all when none is current.
    renderStepStatus(current, states) {
      if (!this.stepStatus) return;
      const blocked = states.findIndex((state, index) => state.blocked && index > current);
      const reason = blocked >= 0 ? ' ' + states[blocked].reason : '';
      if (current < 0) {
        this.stepStatus.replaceChildren(
          el('strong', { text: 'No step is open.' }),
          document.createTextNode(reason),
        );
      } else {
        const def = STEP_DEFS[current];
        this.stepStatus.replaceChildren(
          el('strong', {
            text: 'Step ' + (current + 1) + ' of ' + STEP_DEFS.length + ' · ' + def.label + '.',
          }),
          document.createTextNode(' ' + def.hint + '.' + reason),
        );
      }
      // When the row scrolls sideways in a narrow pane, keep the current step
      // on screen. Measured only when the current step changes.
      if (current === this.currentStepIndex) return;
      this.currentStepIndex = current;
      const scroller = this.stepScroller;
      if (current < 0 || !scroller || scroller.scrollWidth <= scroller.clientWidth + 1) return;
      const box = scroller.getBoundingClientRect();
      const item = this.stepNodes[current].item.getBoundingClientRect();
      scroller.scrollLeft += item.left - box.left - (box.width - item.width) / 2;
    }

    buildSidebar() {
      // A list of buttons, not a list of listitems: role="listitem" on the
      // button would replace its button role, and the control would stop
      // announcing that it can be pressed.
      this.roiList = el('ul', { class: 'mk-rois', role: 'list', 'aria-label': 'Kymograph ROIs' });
      this.roiSummary = el('p', {
        class: 'mk-rois-summary',
        role: 'status',
        'aria-live': 'polite',
      });
      this.roiHead = el('h2', { class: 'mk-side-head', text: this.linesHeading() });
      const sidebar = el('aside', { class: 'mk-sidebar', 'aria-label': 'Lines' }, [
        this.roiHead,
        this.roiList,
        this.roiSummary,
      ]);
      this.renderRoiList();
      return sidebar;
    }

    // Open the measurement column beside the ROI list on wide screens and after the
    // projection on narrow screens.
    buildDecideCard() {
      this.decideRoiName = el('p', { class: 'mk-decide-roi' });
      this.decideRoiName.className = 'mk-sr-only';
      return el('section', { class: 'mk-card mk-decide-card', 'aria-label': 'Line' }, [
        this.decideRoiName,
        this.buildReviewControls(),
      ]);
    }

    buildContextCard() {
      this.provenance = el('div', { class: 'mk-side-section' });
      this.geometry = el('div', { class: 'mk-side-section' });
      // Length along the line and straight across: reference, so it lives here.
      this.projectionGeometry = el('p', { class: 'mk-help mk-geometry' });
      this.detailsSection = el('details', { class: 'mk-card mk-context mk-closed-section' }, [
        el('summary', { text: 'Details' }),
        el('p', { class: 'mk-kicker', text: 'mtrack · Kymographs' }),
        el('p', { class: 'mk-help', text: 'Source, sampling and checks for the selected line.' }),
        el('p', { class: 'mk-help mk-facts', text: this.factsLine || '' }),
        this.qcBanner,
        this.provenance,
        this.geometry,
        this.projectionGeometry,
      ]);
      return this.detailsSection;
    }

    // Closed by default. Written for a biologist reading a number, not for
    // someone auditing the code.
    buildMethodSection() {
      const p = (text) => el('p', { class: 'mk-help', text });
      return el('section', { class: 'mk-side-section mk-method' }, [
        el('h3', { text: 'How rates are computed' }),
        p('A kymograph stacks the intensity along one path, frame after frame. ' +
          'Time runs down, distance along the path runs across.'),
        p('A growing tip marked by EB comets draws a bright diagonal streak. ' +
          'Its slope is the growth speed: distance moved divided by time taken.'),
        p('mtrack finds each streak itself. It removes the still background, ' +
          'locates the brightest point in every frame, links points into streaks, ' +
          'and fits a straight line to each one, ignoring stray points.'),
        p('Each speed comes with an uncertainty from the fit. Short, faint or ' +
          'ragged streaks fail a quality cut-off and are not measured.'),
        p('The summary gives the median speed of the streaks that pass, with the ' +
          'middle half of the values (quartiles) as spread. Under 5 streaks it ' +
          'lists their speeds instead: too few for a rate.'),
        p('For a path that follows a tracked comet, the tracker\u2019s speed for that comet ' +
          'is shown beside it. The two methods are independent, so a large gap is worth a look.'),
        p('Comets mark growth only. They cannot show pauses or shrinkage.'),
        p('Speeds are shown to three significant figures: a one-pixel shift at an ' +
          'end already moves the third figure.'),
        p('Streaks you draw or edit are exact on this page. Apply the exported review ' +
          'to store them in the record.'),
      ]);
    }

    buildProjectionPanel() {
      this.projectionDesc = el('p', {
        id: 'mk-projection-description',
        class: 'mk-help',
        text: 'The movie projection with this line and its sampled band. The letter marks the ' +
          'line\u2019s start, the arrowhead its end: left to right on the kymograph. ' +
          'Other lines are dashed; click one to open it.',
      });
      this.projectionDesc.className = 'mk-sr-only';
      this.projectionCanvas = el('canvas', {
        class: 'mk-projection',
        tabindex: '0',
        role: 'img',
        'aria-label': 'Source movie projection and selected sampling ROI',
        'aria-describedby': 'mk-projection-description',
      });
      this.movieFrameLabel = el('span', { hidden: true });
      this.movieStrideLabel = el('span', { hidden: true });
      this.movieCaption = el('div', { class: 'mk-movie-caption', hidden: true }, [
        this.movieFrameLabel, this.movieStrideLabel,
      ]);
      // The panel's CSS sizes the picture (beside the kymograph, an inset in
      // its corner, or enlarged); the drawing keeps the movie's shape.
      const source = this.doc.source;
      this.projectionReadout = el('div', { class: 'mk-readout' });
      this.projectionCanvas.addEventListener('pointermove', (event) => this.onProjectionPointer(event));
      // Moving a line: drag a point, or press on the line to add a bend there.
      this.projectionCanvas.addEventListener('pointerdown', (event) => this.onMovePointerDown(event));
      this.projectionCanvas.addEventListener('pointerup', (event) => this.finishLineDrag(event));
      this.projectionCanvas.addEventListener('pointercancel', (event) => this.finishLineDrag(event, true));
      this.projectionCanvas.addEventListener('lostpointercapture', (event) => this.finishLineDrag(event, true));
      this.projectionCanvas.addEventListener('keydown', (event) => this.onMoveKey(event));
      this.moveBox = el('div', { class: 'mk-move', hidden: true });
      // A click on another path's faint line opens that path's kymograph.
      this.projectionCanvas.addEventListener('click', (event) => {
        if (this.move) return;
        // The small inset in the kymograph's corner: a click enlarges it.
        if (this.root.dataset.movie !== 'big' &&
          getComputedStyle(this.projectionCanvas).getPropertyValue('--mk-inset').trim() === '1') {
          this.setMovieBig(true);
          return;
        }
        const rect = this.projectionCanvas.getBoundingClientRect();
        const p = { x: event.clientX - rect.left, y: event.clientY - rect.top };
        let best = null;
        let bestD = 8;
        for (const other of this.projectionOthers || []) {
          for (let i = 1; i < other.pts.length; i++) {
            const d = segmentDistance(p, { x: other.pts[i - 1][0], y: other.pts[i - 1][1] },
              { x: other.pts[i][0], y: other.pts[i][1] });
            if (d < bestD) { bestD = d; best = other.index; }
          }
        }
        if (best !== null) this.selectRoi(best);
      });
      this.projectionCanvas.addEventListener('pointerleave', () => {
        this.projectionCursor = null;
        this.renderProjectionReadout();
        this.drawProjection();
      });
      this.projectionGeometry ||= el('p', { class: 'mk-help mk-geometry' });
      return el('section', { class: 'mk-panel mk-movie-panel' }, [
        el('h2', { class: 'mk-panel-head' }, [
          el('span', { text: 'Line on movie' }),
          el('span', {
            class: 'mk-panel-meta',
            'data-value': 'size',
            text: source.width_px + ' × ' + source.height_px + ' px',
          }),
        ]),
        this.projectionDesc,
        el('div', { class: 'mk-movie-bar' }, [this.moveBox]),
        el('div', { class: 'mk-canvas-wrap' }, [this.projectionCanvas, this.movieCaption, this.buildMovieToggle()]),
        this.projectionReadout,
      ]);
    }

    buildMovieToggle() {
      this.movieToggle = el('button', {
        type: 'button',
        class: 'mk-movie-toggle',
        'data-icon': 'enlarge',
        'aria-label': 'Enlarge movie',
        'aria-pressed': 'false',
        title: 'Enlarge movie',
      });
      this.movieToggle.addEventListener('click', () => this.setMovieBig(this.root.dataset.movie !== 'big'));
      return this.movieToggle;
    }

    // Move a line: the person drags its points on the movie and the page hands
    // back the mt_kymograph arguments that draw it there. The page computes
    // nothing about the movie; it only reports the points, in source pixels.
    startMove() {
      const roi = this.currentRoi();
      // The shown line's own points, not rounded: before any drag the moved
      // line's copy says what Copy for chat says. A dragged point snaps to a
      // pixel centre (moveSourcePoint); an arrow key moves a point by one.
      const pts = roi.vertices_yx.map((point) => point.slice());
      this.move = { roiIndex: this.selected, pts, start: roi.vertices_yx, active: 0, dragging: -1 };
      this.renderMoveBox();
      this.drawProjection();
      this.projectionCanvas.focus({ preventScroll: true });
    }

    startNewLine() {
      this.move = { roiIndex: this.selected, pts: [], start: [], active: 0, dragging: -1, isNew: true };
      this.say('');
      this.renderMoveBox();
      this.drawProjection();
      this.projectionCanvas.focus({ preventScroll: true });
    }

    endMove() {
      this.setTool('pick');
      this.kymoCanvas.focus({ preventScroll: true });
    }

    resetMove() {
      if (!this.move) return;
      const before = this.moveState();
      this.move.pts = this.move.start.map((p) => p.slice());
      this.move.active = 0;
      this.recordLineMove(before);
      this.renderMoveBox();
      this.drawProjection();
      this.projectionCanvas.focus({ preventScroll: true });
    }

    // A new bend halfway between the chosen point and the next one.
    addBend() {
      const move = this.move;
      if (!move || move.pts.length < 2) return;
      const before = this.moveState();
      const i = Math.min(move.active, move.pts.length - 2);
      const a = move.pts[i];
      const b = move.pts[i + 1];
      move.pts.splice(i + 1, 0, [Math.round((a[0] + b[0]) / 2), Math.round((a[1] + b[1]) / 2)]);
      move.active = i + 1;
      this.recordLineMove(before);
      this.renderMoveBox();
      this.drawProjection();
    }

    // ---- hand-off: a line as an mtrack mark and as an ImageJ macro ----

    // The movie's file name as a mark names it: no folder, one line, never
    // " · " (the separator). Replacing " · " can make a new one from " · · ",
    // so it repeats until none is left.
    markMovieName() {
      let name = oneLine(String(this.doc.source.filename || '').split(/[\\/]/).pop());
      while (name.includes(' · ')) name = name.replace(/ · /g, ' - ');
      return name && name !== '.' && name !== '..' ? name : 'unnamed movie';
    }

    // The tracking result the lines came from, as the 12 characters a mark carries.
    markResultPrefix() {
      const id = this.doc.params?.roi_selection?.source_result_id;
      const hex = typeof id === 'string' ? id.replace(/^sha256:/, '') : '';
      return /^[0-9a-f]{64}$/.test(hex) ? hex.slice(0, 12) : null;
    }

    // One mark block, as read by Python's marks.parse_text:
    //   mtrack mark A · movie.ome.tif · result 3f9a2c1e7b0d
    //   all frames · line x 120.0, y 88.0 to x 240.0, y 150.0 px (135.1 px, 19.9 µm) · track 57
    //   note: ...
    // Points are [y, x] in source pixels, origin at the centre of the top-left
    // pixel; the text puts x first, to one decimal, as Fiji reads them.
    lineMarkText(points, { id, roi = null, note = '' }) {
      const one = (value) => Number(value).toFixed(1);
      const header = ['mtrack mark ' + id, this.markMovieName()];
      const result = this.markResultPrefix();
      if (result) header.push('result ' + result);
      let px = 0;
      for (let i = 1; i < points.length; i++) {
        px += Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]);
      }
      const umPerPx = this.doc.source.pixel_size_um;
      const length = one(px) + ' px' +
        (Number.isFinite(umPerPx) && umPerPx > 0 ? ', ' + one(px * umPerPx) + ' µm' : '');
      const detail = ['all frames',
        'line ' + points.map((p) => 'x ' + one(p[1]) + ', y ' + one(p[0])).join(' to ') + ' px (' + length + ')'];
      if (roi && Number.isInteger(roi.source_track_id)) detail.push('track ' + roi.source_track_id);
      const block = [header.join(' · '), detail.join(' · ')];
      const words = oneLine(note).replace(/\s+/g, ' ');
      if (words) block.push('note: ' + words);
      return block.join('\n');
    }

    currentLineMark() {
      const roi = this.currentRoi();
      return this.lineMarkText(roi.vertices_yx, { id: this.lineLetter(roi.id), roi });
    }

    chatRequest(sentence, lines) {
      return sentence + '\n\n```text\nFor the assistant\n' + lines.join('\n') + '\n```';
    }

    chatText() {
      const line = 'line ' + this.lineLetter(this.currentRoi().id);
      const movie = this.markMovieName();
      const streak = this.pickedSegment() || this.pickedMeasurement();
      const mark = this.currentLineMark();
      if (!streak) return this.chatRequest('Look at the kymograph along ' + line + ' of ' + movie + '.', [mark]);
      const rate = streak.rate || this.handRate(streak);
      const rateText = fmtRate(rate.value, rate.unit) + ' ' + rate.unit;
      const temporal = this.v.temporal;
      const time = (point) => this.sourceTime(point.frame);
      const span = (value) => fmt(value(streak.start), 1) + '–' + fmt(value(streak.end), 1);
      const frames = span((point) => this.sourceFrame(point.frame));
      const end = (point) => {
        const distance = this.v.spatial ? point.distance_px * this.doc.source.pixel_size_um : point.distance_px;
        return fmt(distance, 1) + ' ' + (this.v.spatial ? 'µm' : 'px') + ', ' +
          (temporal ? fmt(time(point), 1) + ' s' : 'frame ' + fmt(this.sourceFrame(point.frame), 1));
      };
      return this.chatRequest('Look at this streak on ' + line +
        ' of ' + movie + ': ' + rateText + ', ' + (temporal ? span(time) + ' s' : 'frames ' + frames) + '.', [
        'Streak ID: ' + oneLine(streak.id),
        'Rate: ' + rateText,
        'Phase: ' + CLASSIFICATION_LABELS[streak.classification],
        'Start: ' + end(streak.start),
        'End: ' + end(streak.end),
        ...(temporal ? ['Movie frames: ' + frames] : []),
        '',
        mark,
      ]);
    }

    copyForChat() {
      if (this.copyChatButton.disabled) return;
      const move = this.tool === 'line' ? this.moveRequest() : null;
      if (this.tool === 'line' && !move) return;
      return this.copyText(move || this.chatText(), this.copyChatButton,
        'Copy for chat', CHAT_COPIED, !!move);
    }

    fijiRequest() {
      return this.chatRequest('Make a kymograph from the line I drew in Fiji for ' + this.markMovieName() + '.', [
        'I will attach the line as a .roi or RoiSet.zip file from Fiji’s ROI Manager.',
        'Use mt_kymograph with mode "line" and pass the attached file as roi_file.',
      ]);
    }

    // Fiji line vertices share our pixel-centre coordinates. The macro uses
    // validated numbers and a generated line letter, with no free-text fields.
    currentLineMacro() {
      if (this.doc.source.pixel_resample) return '';
      const roi = this.currentRoi();
      const points = this.displayedLinePoints();
      if (!lineHasPath(points)) return '';
      const { width_px: width, height_px: height } = this.doc.source;
      const name = this.lineLetter(roi.id);
      const letter = /^[A-Z]{1,3}$|^m[0-9]{1,6}$/.test(name) ? name : letterAt(this.selected);
      const one = (value) => Number(value).toFixed(1);
      const xs = points.map((p) => one(p[1]));
      const ys = points.map((p) => one(p[0]));
      const draw = points.length === 2
        ? 'makeLine(' + xs[0] + ', ' + ys[0] + ', ' + xs[1] + ', ' + ys[1] + ');'
        : 'makeSelection("polyline", newArray(' + xs.join(', ') + '), newArray(' + ys.join(', ') + '));';
      return [
        '// mtrack kymograph line ' + letter,
        '// In Fiji: Plugins > New > Macro, paste, Run.',
        'if (nImages == 0) exit("Open the movie in Fiji first.");',
        // Older records carry no pixel resampling metadata. Keep Fiji's aspect
        // check for those records and for the image the person actually opens.
        'getPixelSize(unit, pixelWidth, pixelHeight, voxelDepth);',
        'if (abs(pixelWidth - pixelHeight) > 0.001 * maxOf(pixelWidth, pixelHeight)) ' +
          'exit("This movie has rectangular pixels. Draw the line in Fiji on the movie itself.");',
        'if (getWidth() != ' + width + ' || getHeight() != ' + height + ') exit("This image is not the movie the marks were drawn on: that movie is ' +
          width + ' x ' + height + ' pixels.");',
        'run("Line Width...", "line=' + roi.width_px + '");',
        draw,
        'roiManager("Add");',
        'roiManager("Select", roiManager("count") - 1);',
        'roiManager("Rename", "' + letter + '");',
        'RoiManager.setPosition(0);',
      ].join('\n');
    }

    buildFijiMenu() {
      const item = (text, title, content, reply, copiesLine = false) => {
        const button = el('button', { type: 'button', role: 'menuitem', text, title });
        button.addEventListener('click', () => {
          this.closePopover(true);
          this.copyText(content(), this.fijiButton, text, reply, copiesLine);
        });
        return button;
      };
      this.fijiItems = [
        item('Copy for ImageJ', 'Copy a macro that adds this line to the ROI Manager',
          () => this.currentLineMacro(), 'Copied. In Fiji, open Plugins › New › Macro.', true),
        item('Copy request: a line from Fiji', 'Ask the assistant to make a kymograph from a line you saved in Fiji',
          () => this.fijiRequest(), CHAT_COPIED),
      ];
      const blockedNote = this.doc.source.pixel_resample
        ? el('p', { class: 'mk-help mk-fiji-note', text: FIJI_RESAMPLED }) : null;
      const menu = el('div', { class: 'mk-popover mk-fiji-menu', role: 'menu', 'aria-label': 'Fiji', hidden: true },
        [this.fijiItems[0], blockedNote, this.fijiItems[1]]);
      this.bindPopover(this.fijiButton, menu, 'menu');
      return menu;
    }

    bindPopover(button, panel, role) {
      button.setAttribute('aria-expanded', 'false');
      button.setAttribute('aria-haspopup', role);
      button.addEventListener('click', () => {
        if (this.openPopover?.panel === panel) {
          this.closePopover(true);
          return;
        }
        this.closePopover();
        this.closeExportMenu();
        panel.hidden = false;
        button.setAttribute('aria-expanded', 'true');
        this.openPopover = { button, panel };
        const anchor = button.getBoundingClientRect();
        const short = innerHeight < 560;
        const left = short ? anchor.right + 6 : anchor.right - panel.offsetWidth;
        const top = short ? Math.min(anchor.top, innerHeight - panel.offsetHeight - 8) : anchor.bottom + 5;
        panel.style.left = Math.max(8, Math.min(left, innerWidth - panel.offsetWidth - 8)) + 'px';
        panel.style.top = Math.max(40, top) + 'px';
        (panel.querySelector('button:not(:disabled), select, input') || panel).focus({ preventScroll: true });
      });
      if (role === 'menu') panel.addEventListener('keydown', (event) => {
        if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return;
        const items = [...panel.querySelectorAll('[role="menuitem"]:not(:disabled)')];
        if (!items.length) return;
        const next = items.indexOf(document.activeElement) + (event.key === 'ArrowDown' ? 1 : -1);
        items[(next + items.length) % items.length]?.focus();
        event.preventDefault();
      });
    }

    closePopover(returnFocus = false) {
      if (!this.openPopover) return false;
      const { button, panel } = this.openPopover;
      this.openPopover = null;
      panel.hidden = true;
      button.setAttribute('aria-expanded', 'false');
      if (returnFocus) button.focus({ preventScroll: true });
      return true;
    }

    // Copy, say so on the button for a moment, or open the copy-out panel with
    // the text when the host refuses the clipboard.
    async copyText(text, button, title, reply, copiesLine = false) {
      if (!text || this.integrity !== 'verified') return;
      const draft = copiesLine && this.hasUnsavedLine() ? this.moveState() : null;
      const lineSaved = () => {
        if (!draft) return;
        this.lineHandoff = draft;
        this.syncReviewSaveState();
      };
      const operationVersion = ++this.handoffOperationVersion;
      const actionVersion = this.actionVersion;
      try {
        if (!globalThis.navigator?.clipboard?.writeText) throw new Error('no clipboard');
        // A frame whose policy refuses the clipboard goes straight to the panel.
        const policy = document.permissionsPolicy || document.featurePolicy;
        if (policy?.allowsFeature && !policy.allowsFeature('clipboard-write')) throw new Error('clipboard refused');
        await navigator.clipboard.writeText(text);
        if (this.destroyed || operationVersion !== this.handoffOperationVersion) return;
        lineSaved();
        const labelNode = button.querySelector('.mk-tool-label') || button;
        const label = button.dataset.label || labelNode.textContent;
        button.dataset.label = label;
        labelNode.textContent = 'Copied';
        if (reply !== CHAT_COPIED || actionVersion === this.actionVersion) this.say(reply);
        this.copyTimers ||= new Map();
        clearTimeout(this.copyTimers.get(button));
        this.copyTimers.set(button, setTimeout(() => {
          if (!this.destroyed) labelNode.textContent = label;
        }, 1600));
      } catch {
        if (this.destroyed || operationVersion !== this.handoffOperationVersion) return;
        this.showHandoff(title, text, button);
        if (draft) {
          this.handoff.querySelector('textarea')?.addEventListener('copy', (event) => {
            const field = event.currentTarget;
            if (event.isTrusted && field.selectionStart === 0 && field.selectionEnd === text.length) lineSaved();
          });
        }
      }
    }

    displayedLinePoints() {
      return this.move?.roiIndex === this.selected ? this.move.pts : this.currentRoi().vertices_yx;
    }

    moveMark() {
      const move = this.move;
      const points = this.displayedLinePoints();
      if (!move || !lineHasPath(points)) return '';
      const letter = this.lineLetter(this.currentRoi().id);
      return this.lineMarkText(points, move.isNew ? {
        id: letter + '-new',
        note: 'make a kymograph along this new path, with the same settings as line ' + letter,
      } : {
        id: letter + '-moved',
        note: 'redraw kymograph line ' + letter + ' along this path, with the same settings',
      });
    }

    moveRequest() {
      const mark = this.moveMark();
      if (!mark) return '';
      const line = 'line ' + this.lineLetter(this.currentRoi().id);
      const movie = this.markMovieName();
      const sentence = this.move.isNew
        ? 'Make a kymograph along this new line in ' + movie + '.'
        : 'Redraw kymograph ' + line + ' of ' + movie + ' along this path.';
      return this.chatRequest(sentence, [mark]);
    }

    renderMoveBox() {
      if (!this.moveBox) return;
      this.syncReviewSaveState();
      this.syncHandoffActions();
      const move = this.move;
      this.moveBox.hidden = !move;
      this.projectionCanvas.toggleAttribute('data-moving', !!move);
      if (!move) {
        this.moveBox.replaceChildren();
        return;
      }
      this.projectionCanvas.dataset.moving = String(move.pts.length);
      const mark = this.moveMark();
      const ready = !!mark;
      const label = move.isNew ? 'Copy new line' : 'Copy moved line';
      const copy = el('button', {
        type: 'button', text: label, disabled: this.copyChatButton.disabled,
        title: this.copyChatButton.disabled ? this.copyChatButton.title : null,
        'aria-label': move.isNew ? 'Copy the new line for the chat' : 'Copy the moved line for the chat',
      });
      copy.addEventListener('click', () => this.copyText(this.moveRequest(), copy,
        move.isNew ? 'New line' : 'Moved line', CHAT_COPIED, true));
      const button = (label, action, disabled = false) => {
        const node = el('button', { type: 'button', class: 'mk-btn-quiet', text: label, disabled });
        node.addEventListener('click', action);
        return node;
      };
      this.syncToolHint();
      this.moveBox.replaceChildren(
        el('code', { text: mark, class: 'mk-sr-only' }),
        el('div', { class: 'mk-btn-row' }, [
          copy,
          button(move.isNew ? 'Move line' : 'New line', () => {
            if (move.isNew) this.startMove();
            else this.startNewLine();
          }),
          button('Add bend', () => this.addBend(), !ready),
          button('Reset', () => this.resetMove()),
          button('Done', () => this.endMove()),
        ]),
      );
    }

    // Canvas position of a source pixel, as drawProjection draws it.
    moveCanvasPoint(p) {
      const { x0, y0, scale } = this.projectionPlot;
      return { x: x0 + (p[1] + 0.5) * scale, y: y0 + (p[0] + 0.5) * scale };
    }

    moveSourcePoint(event) {
      const rect = this.projectionCanvas.getBoundingClientRect();
      const { x0, y0, scale } = this.projectionPlot;
      const source = this.doc.source;
      const x = (event.clientX - rect.left - x0) / scale - 0.5;
      const y = (event.clientY - rect.top - y0) / scale - 0.5;
      return [
        Math.min(Math.max(Math.round(y), 0), source.height_px - 1),
        Math.min(Math.max(Math.round(x), 0), source.width_px - 1),
      ];
    }

    onMovePointerDown(event) {
      const move = this.move;
      if (!move || !this.projectionPlot || event.button !== 0 ||
          event.isPrimary === false || move.pointerId !== undefined) return;
      const rect = this.projectionCanvas.getBoundingClientRect();
      const p = { x: event.clientX - rect.left, y: event.clientY - rect.top };
      const at = move.isNew && move.pts.length < 2 ? [] : move.pts.map((q) => this.moveCanvasPoint(q));
      const before = this.moveState();
      let hit = -1;
      let hitD = 12;
      at.forEach((q, i) => {
        const d = Math.hypot(q.x - p.x, q.y - p.y);
        if (d < hitD) { hitD = d; hit = i; }
      });
      move.dragOrigin = hit < 0 ? null : { x: event.clientX, y: event.clientY };
      if (hit < 0) {
        let seg = -1;
        let segD = 8;
        for (let i = 1; i < at.length; i++) {
          const d = segmentDistance(p, at[i - 1], at[i]);
          if (d < segD) { segD = d; seg = i; }
        }
        if (seg < 0) {
          if (!move.isNew) return;
          hit = move.pts.length;
          move.pts.push(this.moveSourcePoint(event));
          move.firstDragPoint = hit === 0;
        } else {
          move.pts.splice(seg, 0, this.moveSourcePoint(event));
          hit = seg;
        }
      }
      move.active = hit;
      move.dragging = hit;
      move.pointerId = event.pointerId;
      move.before = before;
      this.projectionCanvas.focus({ preventScroll: true });
      this.projectionCanvas.setPointerCapture?.(event.pointerId);
      event.preventDefault();
      this.renderMoveBox();
      this.drawProjection();
    }

    finishLineDrag(event, cancelled = false) {
      const move = this.move;
      if (!move || move.pointerId !== event.pointerId) return;
      if (!cancelled) this.onProjectionPointer(event);
      move.dragging = -1;
      move.dragOrigin = null;
      move.pointerId = undefined;
      move.firstDragPoint = false;
      const before = move.before;
      move.before = null;
      if (cancelled) this.restoreLineMove(before);
      else this.recordLineMove(before);
    }

    moveState() {
      const { roiIndex, pts, start, active, isNew } = this.move;
      return { roiIndex, pts: pts.map((point) => point.slice()), start, active, isNew };
    }

    restoreLineMove(state) {
      if (this.tool !== 'line') this.setTool('line');
      this.move = { ...state, pts: state.pts.map((point) => point.slice()), dragging: -1 };
      this.renderMoveBox();
      this.syncToolHint();
      this.drawProjection();
      this.projectionCanvas.focus({ preventScroll: true });
    }

    recordLineMove(before) {
      const after = this.moveState();
      if (sameLinePoints(before.pts, after.pts)) return;
      this.recordChange('line move', () => this.restoreLineMove(before), () => this.restoreLineMove(after), true);
    }

    onMoveKey(event) {
      const move = this.move;
      if (!move || !move.pts.length) return;
      const steps = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] };
      const source = this.doc.source;
      if (event.key === 'Enter') {
        move.active = (move.active + 1) % move.pts.length;
      } else if (steps[event.key]) {
        const before = this.moveState();
        const k = event.shiftKey ? 10 : 1;
        const p = move.pts[move.active];
        p[0] = Math.min(Math.max(p[0] + steps[event.key][0] * k, 0), source.height_px - 1);
        p[1] = Math.min(Math.max(p[1] + steps[event.key][1] * k, 0), source.width_px - 1);
        this.recordLineMove(before);
      } else {
        return;
      }
      event.preventDefault();
      this.renderMoveBox();
      this.drawProjection();
    }

    // Path length is what the kymograph's distance axis measures. The straight
    // start-to-end distance is what the projection shows. A ratio above 1 is the amount
    // by which the two disagree, which a bent ROI has to declare.
    renderProjectionGeometry() {
      if (!this.projectionGeometry) return;
      const roi = this.currentRoi();
      const geometry = roiGeometry(roi);
      const pixelSize = this.v.spatial ? this.doc.source.pixel_size_um : null;
      // One decimal of a pixel and three figures of a micrometre: the ROI is
      // placed by hand, so 65.867 µm claimed precision the line never had.
      const withUm = (value) => fmt(value, 1) + ' px' +
        (pixelSize === null ? '' : ' (' + fmtSig(value * pixelSize, 3) + ' µm)');
      const parts = [
        'along the line ' + withUm(geometry.pathPx),
        'start to end straight ' + withUm(geometry.endpointPx),
        geometry.ratio === null
          ? 'path/straight unavailable: start and end coincide'
          : 'path/straight ' + geometry.ratio.toFixed(3),
        geometry.vertices + (geometry.vertices === 1 ? ' vertex' : ' vertices'),
      ];
      this.projectionGeometry.textContent = parts.join(' · ') +
        (geometry.ratio !== null && geometry.ratio > 1.02
          ? '. The line bends, so kymograph distance runs along it, not straight from start to end.'
          : '');
    }

    buildKymographCard() {
      this.rangeSelect = el('select', { 'aria-label': 'Kymograph display range preset' }, [
        makeOption('percentile', 'Percentile 1–99.5%', true),
        makeOption('record', 'Record display range', false),
        makeOption('full', 'Full data range', false),
        makeOption('custom', 'Custom (sliders)', false),
      ]);
      this.rangeSelect.addEventListener('change', () => this.applyRangePreset());
      this.blackInput = el('input', {
        type: 'range', min: '0', max: '1000', step: '1',
        'aria-label': 'Kymograph black point',
      });
      this.whiteInput = el('input', {
        type: 'range', min: '0', max: '1000', step: '1',
        'aria-label': 'Kymograph white point',
      });
      this.invertInput = el('input', { type: 'checkbox' });
      this.blackValue = el('span', { class: 'mk-small' });
      this.whiteValue = el('span', { class: 'mk-small' });
      const blackWrap = sliderControl('Black point', this.blackInput, this.blackValue);
      const whiteWrap = sliderControl('White point', this.whiteInput, this.whiteValue);
      const invertWrap = control('Invert display', this.invertInput, 'mk-check');
      for (const input of [this.blackInput, this.whiteInput, this.invertInput]) {
        input.addEventListener('input', () => this.updateContrast(true));
      }
      this.aspectSelect = el('select', { 'aria-label': 'Kymograph pixel aspect' }, [
        makeOption('fit', 'Stretch to panel', true),
        makeOption('square', 'Square pixels', false),
      ]);
      this.aspectSelect.addEventListener('change', () => {
        this.aspect = this.aspectSelect.value;
        this.markKymoRead();
        this.drawKymograph();
      });
      this.scaleReadout = el('div', {
        class: 'mk-scale',
        role: 'status',
        'aria-live': 'polite',
      });
      this.kymoNotice = el('p', { class: 'mk-notice', hidden: 'hidden', role: 'status' });

      this.kymoDesc = el('p', {
        id: 'mk-kymograph-description',
        class: 'mk-sr-only',
        text: 'Distance runs from the line\u2019s start, left to right; time runs down. With Streak, drag to ' +
          'draw a streak, or use the arrow keys and Enter at each end.',
      });
      this.kymoTitle = el('h2', { class: 'mk-kymo-title' });
      this.kymoCounts = el('p', { class: 'mk-line-counts', 'data-part': 'line-counts', hidden: true });
      this.kymoHelp = el('p', {
        class: 'mk-help',
      });
      this.kymoCanvas = el('canvas', {
        class: 'mk-kymograph',
        tabindex: '0',
        role: 'img',
        'aria-label': 'Intensity kymograph, distance horizontally and time downward',
        'aria-describedby': 'mk-kymograph-description',
      });
      this.movieSweep = el('div', { class: 'mk-movie-sweep', hidden: true, 'aria-hidden': 'true' });
      this.kymoCanvas.addEventListener('pointerdown', (event) => this.onKymoDown(event));
      this.kymoCanvas.addEventListener('pointermove', (event) => this.onKymoMove(event));
      this.kymoCanvas.addEventListener('pointerup', (event) => this.onKymoUp(event));
      this.kymoCanvas.addEventListener('pointercancel', (event) => this.cancelKymoDrag(event));
      this.kymoCanvas.addEventListener(
        'lostpointercapture',
        (event) => this.cancelKymoDrag(event),
      );
      this.kymoCanvas.addEventListener('pointerleave', () => {
        this.kymoHover = false;
        if (this.statusCursor) this.statusCursor.textContent = '';
        if (!this.dragging && this.hoveredAuto) {
          this.hoveredAuto = null;
          this.drawKymograph();
        }
        if (this.dragging || this.hovered === null) return;
        this.hovered = null;
        this.hoveredMeasurement = null;
        this.syncRowHighlight();
        this.drawKymograph();
      });
      this.kymoCanvas.addEventListener('keydown', (event) => this.onKymoKey(event));
      this.kymoCanvas.addEventListener('focus', () => this.markKymoRead());
      // Pointer motion can update this dozens of times a second. Making the
      // visible readout live flooded assistive technology with coordinates;
      // the dedicated hidden status below is updated only by keyboard moves.
      this.kymoReadout = el('div', { class: 'mk-readout' });
      this.kymoCursorStatus = el('div', {
        class: 'mk-sr-only',
        role: 'status',
        'aria-live': 'polite',
        'aria-atomic': 'true',
      });

      this.draftBar = el('div', {
        class: 'mk-draft-bar',
        role: 'group',
        'aria-label': 'Streak draft',
        hidden: true,
      });

      // The two hand-offs for the shown line, above the picture so they are on
      // the first screen at every panel size: a mark for the chat, a macro for
      // ImageJ. Each is a copy; where the clipboard is refused the text opens
      // in the copy-out panel to copy by hand.
      this.copyChatButton = el('button', {
        type: 'button',
        class: 'mk-btn-primary mk-copy-chat',
        text: 'Copy for chat',
        title: 'Copy the picked streak or shown line for chat (c)',
        'aria-keyshortcuts': 'C',
      });
      this.copyChatButton.addEventListener('click', () => this.copyForChat());
      this.fijiButton = el('button', {
        type: 'button',
        class: 'mk-copy-imagej',
        text: 'Fiji',
        title: 'Send this line to Fiji or bring a line back',
      });
      // The mark as page text too, for a host's own pointing tool, which reads
      // element text and not canvas pixels.
      this.lineMarkNode = el('p', { class: 'mk-sr-only', 'data-v': '', 'data-mark': 'line' });
      this.kymoCard = el('section', { class: 'mk-card mk-kymo-card' }, [
        el('div', { class: 'mk-card-head mk-kymo-head' }, [
          this.kymoTitle,
          el('div', { class: 'mk-line-actions', role: 'group', 'aria-label': 'Hand off this line' }, [
            this.copyChatButton,
            this.fijiButton,
          ]),
          this.kymoCounts,
          this.lineMarkNode,
          this.kymoDesc,
          this.kymoHelp,
        ]),
        // Two groups, so a narrow pane wraps the contrast pair and the view
        // options as units instead of leaving one control on a row alone.
        el('div', { class: 'mk-toolbar mk-control-row', role: 'group', 'aria-label': 'Contrast' }, [
          el('span', { class: 'mk-control-label', text: 'Contrast' }),
          el('div', { class: 'mk-toolbar-group' }, [blackWrap, whiteWrap]),
          el('div', { class: 'mk-toolbar-group' }, [
            this.rangeSelect,
            this.aspectSelect,
            invertWrap,
          ]),
        ]),
        this.kymoNotice,
        el('div', { class: 'mk-kymo-wrap' }, [
          el('div', { class: 'mk-canvas-wrap' }, [this.kymoCanvas, this.movieSweep]),
        ]),
        this.buildLegend(),
        this.scaleReadout,
        this.kymoReadout,
        this.kymoCursorStatus,
        this.draftBar,
      ]);
      return this.kymoCard;
    }

    // Step 5 sits inside the kymograph card, between the image and the draft
    // strip, so the page reads 4, 5, 6 top to bottom.
    buildMeasureCard() {
      const section = el('section', { class: 'mk-panel mk-step5' }, [
        this.buildDraftControls(),
      ]);
      this.measureSection = section;
      this.kymoCard.insertBefore(section, this.draftBar);
      return section;
    }

    buildReviewControls() {
      this.directionSelect = el('select', {
        'aria-label': 'Growth direction for selected ROI',
        disabled: 'disabled',
      }, [
        makeOption('unknown', 'Unknown', false),
        makeOption('start_to_end', 'Start to end', false),
        makeOption('end_to_start', 'End to start', false),
      ]);
      this.directionSelect.addEventListener('change', () => {
        // The app is visible while its asynchronous file hashes are running.
        // Scripted events can still reach disabled controls, so guard the
        // mutation as well as disabling its UI until verification succeeds.
        if (this.integrity !== 'verified') {
          this.directionSelect.value = this.currentReview().growth_direction;
          return;
        }
        const roi = this.currentRoi();
        const review = this.reviews.get(roi.id);
        const previous = { ...review };
        const affected = this.measurements.filter((measurement) => measurement.roi_id === roi.id);
        const priorMarks = affected.map((measurement) => ({ ...measurement }));
        this.roiChosen = true;
        review.growth_direction = this.directionSelect.value;
        review.direction_source = review.growth_direction === 'unknown' ? 'unknown' : 'reviewer';
        let downgraded = 0;
        for (const measurement of affected) {
          measurement.authoritative = null;
          if (review.growth_direction === 'unknown') {
            if (measurement.classification !== 'unclassified') downgraded++;
            measurement.classification = 'unclassified';
          } else if (
            measurement.classification === 'growth' ||
            measurement.classification === 'shrink'
          ) {
            const slope = this.previewFor(measurement).growth_axis_slope_px_per_frame;
            const conflicts = measurement.classification === 'growth' ? slope <= 0 : slope >= 0;
            if (conflicts) {
              measurement.classification = 'unclassified';
              downgraded++;
            }
          }
        }
        const updated = { ...review };
        const updatedMarks = affected.map((measurement) => ({ ...measurement }));
        const apply = (state, marks) => {
          Object.assign(review, state);
          affected.forEach((measurement, index) => Object.assign(measurement, marks[index]));
        };
        this.recordChange('line direction', () => apply(previous, priorMarks), () => apply(updated, updatedMarks));
        if (review.growth_direction === 'unknown') this.classSelect.value = 'unclassified';
        // Direction review can downgrade classifications and always replaces
        // Python authority for this ROI, both of which feed the cached table
        // summary even though the visible record set itself is unchanged.
        this.invalidateMeasurementPresentation();
        this.populateClassifications();
        this.renderRoiList();
        this.renderProvenance();
        this.renderPreview();
        if (downgraded) {
          this.addPreviewNote(downgraded +
            (downgraded === 1 ? ' existing phase was' : ' existing phases were') +
            ' cleared to unclassified because the direction changed.');
        }
        this.renderDecisionState();
        this.renderTable();
        this.drawProjection();
        this.drawKymograph();
        this.markReviewDirty();
      });
      this.acceptButton = el('button', {
        type: 'button', text: 'Accept line', disabled: 'disabled',
      });
      this.rejectButton = el('button', {
        type: 'button',
        text: 'Reject line',
        class: 'mk-btn-danger',
        disabled: 'disabled',
      });
      this.acceptButton.addEventListener('click', () => this.setReviewStatus('accepted'));
      this.rejectButton.addEventListener('click', () => this.setReviewStatus('rejected'));
      // Rejecting an ROI that holds segments asks first, on the page. It used
      // to ask through window.confirm(), which an artifact host that sandboxes
      // the page without allow-modals ignores: Chromium logs "Ignored call to
      // 'confirm()'" and returns false, so Reject silently did nothing.
      this.rejectConfirmText = el('p', { class: 'mk-reject-confirm-text' });
      this.rejectConfirmButton = el('button', { type: 'button', class: 'mk-btn-danger' });
      this.rejectKeepButton = el('button', { type: 'button', text: 'Keep line' });
      this.rejectConfirmButton.addEventListener('click', () => {
        this.setReviewStatus('rejected', true);
      });
      this.rejectKeepButton.addEventListener('click', () => this.closeRejectConfirm(true));
      this.rejectConfirm = el('div', {
        class: 'mk-reject-confirm',
        role: 'group',
        'aria-label': 'Confirm rejecting this ROI',
        hidden: 'hidden',
      }, [
        this.rejectConfirmText,
        el('div', { class: 'mk-btn-row' }, [this.rejectConfirmButton, this.rejectKeepButton]),
      ]);
      this.decisionState = el('p', {
        class: 'mk-decision-state',
        role: 'status',
        'aria-live': 'polite',
      });
      return el('div', { class: 'mk-review-controls' }, [
        el('div', { class: 'mk-decide-row mk-control-row' }, [
          el('span', { class: 'mk-control-label', text: 'Line' }),
          control('Growth direction', this.directionSelect),
          el('div', { class: 'mk-btn-row' }, [this.acceptButton, this.rejectButton]),
        ]),
        this.rejectConfirm,
        this.decisionState,
      ]);
    }

    // Returns whether a confirmation was open, so Escape can report that it
    // acted. Focus goes back to Reject only when the reviewer chose to keep.
    closeRejectConfirm(returnFocus = false) {
      if (!this.rejectConfirm || this.rejectConfirm.hidden) return false;
      this.rejectConfirm.hidden = true;
      if (returnFocus && !this.rejectButton.disabled) this.rejectButton.focus();
      return true;
    }

    // The decision line says what the current ROI state permits, so a reviewer
    // does not have to infer it from a disabled button further down the page.
    renderDecisionState() {
      if (!this.decisionState) return;
      const review = this.currentReview();
      const status = review.review_status;
      // A dot for a neutral state, ✓ for ok, ✕ for a failure. A proposal, a
      // rejection, and an accepted ROI still waiting for its direction are
      // decisions in progress, not warnings.
      let tone = 'neutral';
      let text;
      if (this.integrity === 'checking') {
        text = 'Checking the file. Editing unlocks when it passes.';
      } else if (this.integrity === 'failed') {
        tone = 'bad';
        text = 'File check failed. Editing and export are off.';
      } else if (status === 'rejected') {
        text = 'Rejected. Its drawn streaks were removed.';
      } else if (status === 'proposed') {
        text = 'Accept the line to draw streaks on it.';
      } else if (review.growth_direction === 'unknown') {
        text = 'Accepted. Set a growth direction to give streaks a phase.';
      } else {
        tone = 'ok';
        text = 'Accepted, growth ' + directionLabel(review.growth_direction) + '.';
      }
      this.decisionState.dataset.tone = tone;
      this.decisionState.textContent = text;
      if (this.decideRoiName) {
        this.decideRoiName.textContent = this.lineName(this.currentRoi().id);
      }
      this.acceptButton.dataset.active = String(status === 'accepted');
      this.rejectButton.dataset.active = String(status === 'rejected');
      this.chipName.textContent = 'Line ' + this.lineLetter(this.currentRoi().id) + ' (proposed)';
      this.chipCompact.textContent = this.chipName.textContent;
      this.chipCompact.title = 'Review ' + this.chipName.textContent;
      this.syncLineChip();
      this.lineSwitchButtons.forEach((button, index) => {
        button.setAttribute('aria-pressed', String(this.selected === index));
      });
      this.chipAccept.disabled = this.chipReject.disabled = this.integrity !== 'verified';
      this.syncToolHint();
      this.syncPrimaryAction();
    }

    syncLineChip() {
      if (!this.lineChip) return;
      const changed = this.lineDraftChanged();
      this.lineChip.hidden = changed || this.currentReview().review_status !== 'proposed';
      this.acceptButton.hidden = this.rejectButton.hidden = changed;
      if (changed) this.closeRejectConfirm();
      const compact = !this.linePrompt && !this.streakBar.hidden;
      this.chipCompact.hidden = !compact;
      this.chipName.hidden = this.chipAccept.hidden = this.chipReject.hidden = compact;
    }

    // One primary button at a time, on the next thing to do: Accept while the
    // ROI on screen waits for a decision, Add while a drawn segment can be
    // added, and Export once every ROI has a decision and the review holds
    // changes nobody has exported. The three conditions cannot hold together.
    syncPrimaryAction() {
      if (!this.acceptButton || !this.addMeasurementButton || !this.exportButtons) return;
      const verified = this.integrity === 'verified';
      const proposed = this.currentReview().review_status === 'proposed';
      const allDecided = this.doc.rois.every(
        (roi) => this.reviews.get(roi.id).review_status !== 'proposed',
      );
      const addReady = !this.addMeasurementButton.disabled;
      this.acceptButton.classList.toggle('mk-btn-primary', verified && proposed);
      this.addMeasurementButton.classList.toggle('mk-btn-primary', addReady);
      this.exportButtons[0].classList.toggle(
        'mk-btn-primary',
        verified && allDecided && !addReady && this.reviewDirty,
      );
    }

    buildDraftControls() {
      this.startFrame = el('input', {
        type: 'number',
        step: 'any',
        title: 'Frames may be fractional; time is interpolated.',
        placeholder: 'frame',
      });
      this.startDistance = el('input', {
        type: 'number', min: '0', step: 'any', placeholder: 'px',
        'aria-label': 'Start distance in pixels',
      });
      this.endFrame = el('input', {
        type: 'number',
        step: 'any',
        title: 'Frames may be fractional; time is interpolated.',
        placeholder: 'frame',
      });
      this.endDistance = el('input', {
        type: 'number', min: '0', step: 'any', placeholder: 'px',
        'aria-label': 'End distance in pixels',
      });
      this.classSelect = el('select', { 'aria-label': 'Segment phase' });
      // A disabled select shows no tooltip, so the reason it is disabled is
      // written under it as well as in its title.
      this.classHint = el('p', { class: 'mk-help', id: 'mk-phase-hint' });
      this.classSelect.setAttribute('aria-describedby', 'mk-phase-hint');
      this.classificationNote = el('input', {
        type: 'text',
        maxlength: '2000',
        placeholder: 'Note',
        title: 'A note on this streak; a pause needs its threshold here',
        'aria-label': 'Note',
      });
      // Typing an endpoint authors the measurement; changing its label does
      // not. The fields open empty, with a placeholder naming the unit.
      this.endpointInputs = [this.startFrame, this.startDistance, this.endFrame, this.endDistance];
      this.exactEnds = new Map();
      this.endpointHints = new Map();
      for (const input of this.endpointInputs) {
        input.addEventListener('input', () => {
          this.exactEnds.delete(input);
          if (this.tool !== 'streak') this.setTool('streak');
          this.endpointsAuthored = true;
          this.draftFromInputs();
          this.updateEditControls();
        });
        input.addEventListener('change', () => {
          if (input.value !== '' && !this.exactEnds.has(input) && input.getAttribute('aria-invalid') !== 'true') {
            this.showExactEnd(input, Number(input.value));
          }
        });
      }
      for (const input of [this.classSelect, this.classificationNote]) {
        input.addEventListener('input', () => this.renderPreview());
      }
      const add = el('button', {
        type: 'button',
        text: 'Add streak',
        class: 'mk-btn-primary',
      });
      add.addEventListener('click', () => this.finishDraft());
      this.addMeasurementButton = add;
      const cancel = el('button', { type: 'button', class: 'mk-draft-cancel', text: 'Discard' });
      cancel.addEventListener('click', () => {
        if (this.editing !== null) this.cancelEdit();
        else this.discardDraft();
        this.kymoCanvas.focus({ preventScroll: true });
      });
      this.cancelEditButton = cancel;
      this.editNotice = el('p', { class: 'mk-edit-notice', hidden: 'hidden', role: 'status' });
      this.previewStats = el('div', { class: 'mk-preview-stats' });
      // Add's description: while Add is off, this sentence is the reason.
      this.previewNote = el('p', { class: 'mk-preview-note', id: 'mk-preview-note' });
      add.setAttribute('aria-describedby', 'mk-preview-note');
      this.preview = el('div', {
        class: 'mk-preview',
        role: 'status',
        'aria-live': 'polite',
      }, [this.previewStats, this.previewNote]);
      this.draftBar.replaceChildren(
        el('div', { class: 'mk-draft-actions' }, [add, cancel]),
        this.classSelect,
        this.classificationNote,
        this.preview,
        this.editNotice,
        this.classHint,
      );
      this.endpointsDetails = el('details', { class: 'mk-endpoints-details' }, [
        el('summary', { text: 'Exact ends' }),
      ]);
      const measure = el('div', { class: 'mk-measure' }, [this.endpointsDetails]);
      const endpointControl = (label, input, index) => {
        const hint = el('span', { id: 'mk-endpoint-range-' + index, hidden: true });
        this.endpointHints.set(input, hint);
        input.setAttribute('aria-describedby', hint.id);
        const field = control(label, input);
        field.append(hint);
        return field;
      };
      this.endpointsDetails.appendChild(
        el('fieldset', { class: 'mk-fieldset mk-endpoints' }, [
          el('legend', { class: 'mk-sr-only', text: 'Streak ends' }),
          el('div', { class: 'mk-form-row' }, [
            endpointControl('Start frame', this.startFrame, 0),
            endpointControl('Start (px along)', this.startDistance, 1),
            endpointControl('End frame', this.endFrame, 2),
            endpointControl('End (px along)', this.endDistance, 3),
          ]),
        ]),
      );
      return measure;
    }

    buildMeasurementsCard() {
      this.tableSummary = el('p', {
        class: 'mk-table-summary',
        role: 'status',
        'aria-live': 'polite',
      });
      this.tableWrap = el('div', { class: 'mk-table-wrap' });
      this.tableScrollHint = el('p', {
        class: 'mk-table-hint',
        role: 'status',
        'aria-live': 'polite',
        hidden: 'hidden',
      });
      // The way back from a delete. Lives beside the table rather than in a
      // toast: a toast that expires turns an undo into a race, and the row it
      // would restore may hold Python-recomputed values the reviewer never
      // authored and cannot re-author.
      this.undoButton = el('button', {
        type: 'button',
        class: 'mk-undo-button',
        text: 'Undo',
      });
      this.undoButton.addEventListener('click', () => this.stepHistory(-1));
      this.undoBar = el('div', {
        class: 'mk-undo',
        role: 'status',
        'aria-live': 'polite',
        hidden: 'hidden',
      }, [this.undoButton]);
      this.handoff = el('div', {
        class: 'mk-handoff',
        hidden: 'hidden',
        role: 'region',
        'aria-label': 'Export copy-out',
      });
      // The commands name the files this page writes. The record's own path
      // is the one name the page cannot know: Python wrote it, and nothing in
      // the record says where.
      const base = this.exportBase();
      const reviewName = base + '.review.json';
      const reviewedName = base + '.reviewed.json';
      const csvName = base + '.measurements.csv';
      const card = el('section', { class: 'mk-card mk-export-card' }, [
        el('div', { class: 'mk-card-head' }, [
          el('h2', { text: 'Drawn streaks' }),
        ]),
        this.tableSummary,
        this.undoBar,
        this.tableWrap,
        this.tableScrollHint,
        el('details', { class: 'mk-actions mk-closed-section mk-keep-edits' }, [
          el('summary', { text: 'Keep your edits' }),
          el('div', { class: 'mk-apply-note', role: 'note' }, [
            el('p', {}, [
              document.createTextNode('Export the marks file, then apply it:'),
            ]),
            el('ul', {}, [
              // One argument per line, as the docs print it: the names are
              // long, and wrapped mid-name they split "--csv" from its file.
              el('li', {}, [
                document.createTextNode('command line:'),
                el('pre', { class: 'mk-command' }, [el('code', {
                  text: 'mtrack kymograph-apply-review RECORD.json \\\n  ' + reviewName +
                    ' \\\n  --output ' + reviewedName + ' \\\n  --csv ' + csvName,
                })]),
              ]),
              // The chat instruction identifies the exported file.
              el('li', {}, [
                document.createTextNode('in the chat: ask the assistant to apply '),
                el('code', { text: reviewName }),
                document.createTextNode(' to this kymograph'),
              ]),
            ]),
            el('p', { text: 'RECORD.json is the record this page came from.' }),
          ]),
        ]),
        this.handoff,
      ]);
      this.renderTable();
      return card;
    }

    setTool(tool) {
      if (this.tool === tool) return;
      this.pauseMovie();
      this.cancelKymoDrag();
      if (tool !== 'streak' && (this.endpointsAuthored || this.redrawing)) {
        if (this.editing !== null) this.cancelEdit();
        else this.discardDraft();
      }
      if (this.tool === 'line') {
        this.move = null;
        this.renderMoveBox();
      }
      this.tool = tool;
      this.linePrompt = false;
      this.redrawAfterAccept = null;
      this.say(this.integrity === 'failed' ? 'File check failed. See Info.' : '', true);
      this.syncTools();
      this.syncToolHint();
      this.syncDraftVisibility();
      if (tool === 'line') {
        this.closeDrawer();
        this.startMove();
      } else {
        this.setMovieBig(false);
      }
    }

    syncTools() {
      this.root.dataset.tool = this.tool;
      for (const [tool, button] of this.toolButtons) {
        button.dataset.tool = tool;
        button.setAttribute('aria-pressed', String(tool === this.tool));
      }
      this.stripUndo.disabled = this.integrity !== 'verified' || this.historyPosition === 0;
      this.syncMovieControls();
      this.renderMovieCursor();
    }

    lineDraftChanged() {
      const move = this.move;
      return !!move && (move.isNew || !sameLinePoints(move.pts, move.start));
    }

    syncToolHint() {
      const move = this.move;
      const moved = this.lineDraftChanged() && !move.isNew;
      this.syncLineChip();
      this.root.toggleAttribute('data-new-line', this.tool === 'line' && !!move?.isNew);
      this.statusLine.classList.toggle('mk-line-moved', moved);
      this.kymoHelp.textContent = this.tool === 'line'
        ? move?.isNew
          ? move.pts.length === 0 ? 'Click the start, then the end' :
            move.pts.length === 1 ? 'Click the end of the line' : 'Copy the new line for chat'
          : moved ? 'Line moved. Copy for chat asks for a new kymograph along it.' : 'Drag a point on the movie'
        : this.tool === 'streak' ? this.redrawing ? 'Drag to redraw the streak' : 'Drag to draw a streak'
          : this.hasTimeAxis() ? 'Click a streak' : '';
      this.kymoHelp.title = this.tool === 'line' && !moved
        ? 'Drag a point or use arrows. Enter picks the next point. Click the line to add a bend.'
        : this.kymoHelp.textContent;
      this.kymoTitle.hidden = this.tool === 'line';
    }

    canDrawStreak() {
      if (this.integrity !== 'verified' || !this.hasTimeAxis()) return false;
      const status = this.currentReview().review_status;
      if (status === 'accepted') return true;
      if (status === 'proposed') {
        this.linePrompt = true;
        this.statusLine.classList.add('mk-line-prompt');
        this.say('Line ' + this.lineLetter(this.currentRoi().id) + ' is proposed: Accept (y) or Reject (x)', true);
      } else {
        this.say('Accept the line in Lines to draw on it.');
      }
      return false;
    }

    finishDraft() {
      this.commitMeasurement();
      if (this.draftBar.hidden) {
        const next = this.drawerOpen && this.drawerTab === 'lines' && this.endpointsDetails.open
          ? this.startFrame : this.kymoCanvas;
        next.focus({ preventScroll: true });
      }
    }

    autoRecord() {
      return this.doc.auto_measurements || null;
    }

    autoStatusOf(segment) {
      return this.autoStatus.get(segment.id) || segment.status;
    }

    // Every automatic segment on one path, earliest first.
    autoSegmentsFor(roiId) {
      const auto = this.autoRecord();
      if (!auto) return [];
      return auto.segments
        .filter((segment) => segment.roi_id === roiId)
        .sort((a, b) => a.start.row - b.start.row || a.start.column - b.start.column);
    }

    // A segment counts when it passes the quality cut-off, nobody rejected it,
    // and its path is not rejected (Python's pooling drops those too).
    autoCounts(segment) {
      return segment.quality.passes && this.autoStatusOf(segment) !== 'rejected' &&
        !this.pathRejected(segment.roi_id);
    }

    pathRejected(roiId) {
      return this.reviews.get(roiId)?.review_status === 'rejected';
    }

    // Along the line: a positive slope moves from its start toward its end.
    segmentDirection(segment) {
      return segment.slope_px_per_frame >= 0 ? 'ab' : 'ba';
    }

    // A drawn streak's direction, from its ends (time always runs down).
    drawnDirection(measurement) {
      const dc = measurement.end.column - measurement.start.column;
      const dr = measurement.end.row - measurement.start.row;
      return dc * (dr >= 0 ? 1 : -1) >= 0 ? 'ab' : 'ba';
    }

    // A drawn growth streak takes its direction's colour and dash; other
    // phases keep their phase colour, solid. Canvas and table share this.
    drawnStyle(measurement) {
      const direction = this.drawnDirection(measurement);
      const moving = measurement.classification === 'growth';
      return {
        direction,
        moving,
        dir: moving ? direction : 'phase',
        color: moving ? this.directionColor(direction)
          : CLASSIFICATION_COLORS[measurement.classification] || CLASSIFICATION_COLORS.unclassified,
      };
    }

    // The words for a line's two directions: away from and toward the cell
    // body on a line the record says runs outward (auto_measurements.lines),
    // otherwise start to end and end to start.
    dirWord(direction, roiId = this.currentRoi().id) {
      return this.lineOutward(roiId)
        ? (direction === 'ab' ? 'away from the cell body' : 'toward the cell body')
        : DIRECTION_WORDS[direction];
    }

    lineEntry(roiId) {
      const lines = this.autoRecord()?.lines;
      return Array.isArray(lines) ? lines.find((entry) => entry && entry.roi_id === roiId) || null : null;
    }

    lineOutward(roiId) {
      return this.lineEntry(roiId)?.outward === true;
    }

    // A line's name is its letter, as in the reply and its overview picture;
    // a record without lines[i].letter gets letters by line order.
    lineLetter(roiId) {
      const mark = this.doc.rois.find((roi) => roi.id === roiId)?.mark_name;
      if (mark !== undefined) return mark;
      const letter = this.lineEntry(roiId)?.letter;
      if (typeof letter === 'string' && /^[A-Z]{1,3}$/.test(letter)) return letter;
      return letterAt(this.doc.rois.findIndex((roi) => roi.id === roiId));
    }

    lineName(roiId) {
      return 'Line ' + this.lineLetter(roiId);
    }

    // How the lines were made, said once: the heading of the list.
    linesHeading() {
      const rois = this.doc.rois;
      const method = (roi) => this.lineEntry(roi.id)?.method;
      if (rois.every((roi) => roi.source === 'track_axis' || method(roi) === 'track')) {
        const ids = [...new Set(rois.map((roi) => roi.source_track_id).filter(Number.isInteger))];
        if (ids.length) return (ids.length === 1 ? 'Along track ' : 'Along tracks ') + ids.join(', ');
      }
      if (rois.every((roi) => roi.source === 'auto_ridge' ||
        ['comet_traffic', 'image_ridge'].includes(method(roi)))) return 'Lines found by mtrack';
      if (rois.every((roi) => roi.source === 'manual' || method(roi) === 'given')) return 'Lines';
      return 'Lines';
    }

    // One short row per line, in the reply's words: streaks found, measured
    // and not measured with why. The legend carries the counts by direction.
    lineCountsText(roi) {
      const entry = (this.autoRecord()?.rois || []).find((value) => value && value.roi_id === roi.id);
      const counted = this.autoSegmentsFor(roi.id).filter((segment) => this.autoCounts(segment));
      if (!entry || !Number.isInteger(entry.n_found)) {
        return { text: counted.length ? counted.length + ' measured' : '', title: '' };
      }
      const SHORT = { faint: 'too faint', uncertain: 'speed uncertain', short: 'too short', scatter: 'too ragged',
        still: 'barely moving', alias: 'ambiguous', slope: 'no clear slope', rejected: 'rejected' };
      const groups = Array.isArray(entry.left_out) ? entry.left_out.filter((g) => g && g.n > 0) : [];
      const why = (g) => (typeof g.reason === 'string' && g.reason && g.reason.split(' ').length <= 3
        ? g.reason : SHORT[g.code] || 'other');
      const keep = groups.length > 4 ? 3 : 4;
      const shown = groups.slice(0, keep).map((g) => g.n + ' ' + why(g));
      const rest = groups.slice(keep).reduce((sum, g) => sum + g.n, 0);
      if (rest) shown.push(rest + ' other');
      // The reasons are a separate part: a narrow panel moves them to the
      // tooltip so the row stays one line above the kymograph.
      return {
        text: entry.n_found + ' found, ' + counted.length + ' measured' +
          (entry.n_left_out ? ', ' + entry.n_left_out + ' not measured' : ''),
        why: entry.n_left_out && shown.length ? ': ' + shown.join(', ') : '',
        title: groups.map((g) => g.n + ' ' + g.reason).join('; '),
      };
    }

    directionColor(direction) {
      return DIRECTION_PALETTES[this.palette === 'safe' ? 'safe' : 'standard'][direction];
    }

    // Drawn streaks that join the headline: on an accepted path, growth when
    // the record pools growth, in the pooled unit.
    drawnCounted(unit, classification) {
      return this.measurements.filter((measurement) =>
        this.reviews.get(measurement.roi_id)?.review_status === 'accepted' &&
        (classification !== 'growth' || measurement.classification === 'growth') &&
        (!unit || this.handRate(measurement).unit === unit));
    }

    // The streak ids on a path's tracked comet: every piece listed in
    // params.seeded_segment_ids, and the cross-checked streaks an older
    // record names. Each is labelled, highlighted and counted in the path list.
    trackedIds(roiId) {
      const ids = new Set(this.autoRoiEntry(roiId)?.cross_check?.segment_ids || []);
      const seeded = this.autoRecord()?.params?.seeded_segment_ids;
      if (Array.isArray(seeded) && seeded.length) {
        const wanted = new Set(seeded);
        for (const segment of this.autoSegmentsFor(roiId)) {
          if (wanted.has(segment.id)) ids.add(segment.id);
        }
      }
      return ids;
    }

    autoRoiEntry(roiId) {
      return this.autoRecord()?.rois?.find((entry) => entry.roi_id === roiId) || null;
    }

    // Pooled over the counted segments with the reviewer's current decisions.
    // Quartiles interpolate linearly, as numpy.percentile does by default.
    pooledAuto() {
      const auto = this.autoRecord();
      if (!auto) return null;
      const counted = auto.segments.filter((segment) => this.autoCounts(segment));
      const unitName = auto.pooled.unit || (auto.segments[0]?.rate.unit ?? '');
      const drawn = this.drawnCounted(unitName, auto.pooled.classification);
      const values = counted.map((segment) => segment.rate.value)
        .concat(drawn.map((measurement) => this.handRate(measurement).value))
        .sort((a, b) => a - b);
      const directions = { ab: 0, ba: 0 };
      for (const segment of counted) directions[this.segmentDirection(segment)]++;
      for (const measurement of drawn) directions[this.drawnDirection(measurement)]++;
      const quantile = (q) => {
        if (!values.length) return null;
        const position = (values.length - 1) * q;
        const lo = Math.floor(position);
        const hi = Math.ceil(position);
        return values[lo] + (values[hi] - values[lo]) * (position - lo);
      };
      const rois = new Set(counted.map((segment) => segment.roi_id));
      return {
        n: values.length,
        values,
        nAuto: counted.length,
        nDrawn: drawn.length,
        directions,
        nRois: rois.size,
        median: quantile(0.5),
        q1: quantile(0.25),
        q3: quantile(0.75),
        unit: unitName,
        classification: auto.pooled.classification,
        cross: this.pooledCross(),
      };
    }

    // A comparison stands only while every streak matched to the track is
    // unrejected; Python drops it on apply in the same case.
    crossFor(roiId) {
      const cross = this.autoRoiEntry(roiId)?.cross_check || null;
      if (!cross) return null;
      if (this.pathRejected(roiId)) {
        return { ...cross, kymograph_rate: null, tracker_rate: null, difference: null,
          reason: 'path rejected in review' };
      }
      const byId = new Map((this.autoRecord()?.segments || []).map((segment) => [segment.id, segment]));
      const broken = (cross.segment_ids || []).some((id) => {
        const segment = byId.get(id);
        return segment && this.autoStatusOf(segment) === 'rejected';
      });
      if (!broken) return cross;
      return { ...cross, kymograph_rate: null, tracker_rate: null, difference: null,
        reason: 'a matched streak was rejected' };
    }

    // Both sides from the same comets: the pairs whose kymograph and tracker
    // rates both stand. pooled.cross_check in the record, recomputed so a
    // reviewer's decisions move it as Python's apply would.
    pooledCross() {
      const tracked = this.doc.rois.filter((roi) => this.autoRoiEntry(roi.id)?.cross_check);
      const pairs = tracked
        .map((roi) => this.crossFor(roi.id))
        .filter((cross) => cross && cross.tracker_rate !== null && cross.kymograph_rate !== null &&
          cross.difference !== null);
      const median = (list) => {
        const values = [...list].sort((a, b) => a - b);
        const mid = values.length >> 1;
        if (!values.length) return null;
        return values.length % 2 ? values[mid] : (values[mid - 1] + values[mid]) / 2;
      };
      return {
        n_tracked: tracked.length,
        n_pairs: pairs.length,
        median_difference: median(pairs.map((cross) => cross.difference)),
      };
    }

    handRate(measurement) {
      const shown = this.measurementDisplay(measurement);
      const rate = shown.growthRate || shown.rate;
      return { value: Math.abs(rate.value), unit: rate.unit };
    }

    // One line: paths, the pooled result, the direction split, and the
    // cross-check over the same comets only. The pooled median and a tracker
    // median from a different set of comets are never put side by side.
    renderSummary() {
      if (!this.summary) return;
      const n = this.doc.rois.length;
      const strong = (text) => el('strong', { 'data-value': 'summary', text });
      const text = (value) => document.createTextNode(value);
      const parts = [text(n + (n === 1 ? ' line' : ' lines'))];
      const pooled = this.pooledAuto();
      const hand = this.measurements;
      const median = (list) => {
        const values = [...list].sort((a, b) => a - b);
        const mid = values.length >> 1;
        return values.length % 2 ? values[mid] : (values[mid - 1] + values[mid]) / 2;
      };
      if (pooled) {
        parts.push(el('span', { 'data-part': 'count' }, [
          text(pooled.n + (pooled.n === 1 ? ' streak' : ' streaks') + ' measured'),
          pooled.nDrawn ? text(' (' + pooled.nAuto + ' automatic, ' + pooled.nDrawn + ' drawn)') : null,
        ]));
        if (pooled.n && pooled.n < MIN_STREAKS_FOR_RATE) {
          parts.push(el('span', { 'data-part': 'few' }, [
            strong(fewRates(pooled.values, pooled.unit) + ' ' + pooled.unit),
            text(', too few for a rate'),
          ]));
        } else if (pooled.n) {
          parts.push(el('span', { 'data-part': 'median' }, [
            text('median '),
            strong(fmtRate(pooled.median, pooled.unit) + ' ' + pooled.unit),
            text(', IQR ' + fmtRate(pooled.q1, pooled.unit) + '–' + fmtRate(pooled.q3, pooled.unit)),
          ]));
          // Direction counts are per line (the legend): start to end means
          // away from the cell body on one path and toward it on another, so
          // a pooled pair would add unlike things.
        }
        const cross = pooled.cross;
        if (cross.n_pairs >= 3) {
          const d = cross.median_difference;
          parts.push(el('span', { 'data-part': 'cross' }, [
            text(cross.n_pairs + ' comets measured both ways differ by a median of '),
            // One decimal and its sign, as the command-line reply prints it.
            strong((Math.abs(d).toFixed(1) === '0.0' ? '' : d > 0 ? '+' : '-') +
              Math.abs(d).toFixed(1) + ' ' + pooled.unit),
          ]));
        }
      } else if (hand.length) {
        const rates = hand.map((measurement) => this.handRate(measurement));
        const few = hand.length < MIN_STREAKS_FOR_RATE;
        parts.push(el('span', { 'data-part': 'count' }, [
          text(hand.length + (hand.length === 1 ? ' drawn streak measured, ' : ' drawn streaks measured, ') + (few ? '' : 'median ')),
          strong((few ? fewRates(rates.map((rate) => rate.value), rates[0].unit)
            : fmtRate(median(rates.map((rate) => rate.value)), rates[0].unit)) + ' ' + rates[0].unit),
          few ? text(', too few for a rate') : null,
        ]));
      } else {
        parts.push(text('no streaks measured'));
      }
      if (this.summaryChip) {
        const roiId = this.currentRoi().id;
        const measured = this.autoSegmentsFor(roiId).filter((segment) => this.autoCounts(segment));
        const drawn = this.measurementPresentationState().roiCounts.get(roiId) || 0;
        const count = measured.length + (measured.length === 1 ? ' streak' : ' streaks');
        let chip = measured.length ? count : 'No streaks measured';
        if (measured.length >= MIN_STREAKS_FOR_RATE) {
          chip = 'Median ' + fmtRate(median(measured.map((segment) => segment.rate.value)), measured[0].rate.unit) +
            ' ' + measured[0].rate.unit + ' · ' + count;
        }
        if (drawn) chip = (measured.length ? chip : '0 measured') + ' · + ' + drawn + ' drawn';
        this.summaryChip.textContent = chip;
        this.summaryChip.title = chip + ' — open Streaks';
      }
      this.summary.replaceChildren(...parts.flatMap((part, index) => (
        index ? [el('span', { class: 'mk-sep', 'aria-hidden': 'true', text: ' · ' }), part] : [part]
      )));
    }

    buildResultsTable() {
      this.resultsBody = el('div', { class: 'mk-results-body' });
      this.crossLine = el('p', { class: 'mk-cross', 'data-value': 'cross' });
      return el('section', { class: 'mk-card mk-results', 'aria-label': 'Streaks on this line' }, [
        this.buildStreakBar(),
        this.resultsBody,
        this.crossLine,
      ]);
    }

    segmentDuration(segment) {
      if (segment.start.time_s !== null && segment.start.time_s !== undefined &&
        segment.end.time_s !== null && segment.end.time_s !== undefined) {
        return fmt(segment.end.time_s - segment.start.time_s, 1) + ' s';
      }
      return fmtSig(segment.elapsed_frames) + ' frames';
    }

    segmentLength(segment) {
      if (segment.start.distance_um !== null && segment.start.distance_um !== undefined &&
        segment.end.distance_um !== null && segment.end.distance_um !== undefined) {
        return fmtSig(Math.abs(segment.end.distance_um - segment.start.distance_um)) + ' µm';
      }
      return fmt(Math.abs(segment.distance_px), 1) + ' px';
    }

    renderResultsTable() {
      if (!this.resultsBody) return;
      const roi = this.currentRoi();
      if (this.pickedAuto && !this.autoSegmentsFor(roi.id).some((segment) => segment.id === this.pickedAuto)) {
        this.pickedAuto = null;
      }
      if (this.pickedDrawn && !this.measurements.some((measurement) =>
        measurement.id === this.pickedDrawn && measurement.roi_id === roi.id)) {
        this.pickedDrawn = null;
      }
      this.renderStreakBar();
      if (this.kymoTitle) {
        this.kymoTitle.title = this.lineName(roi.id);
        this.kymoTitle.textContent = this.lineName(roi.id);
        if (this.lineMarkNode) this.lineMarkNode.textContent = this.currentLineMark();
        const counts = this.lineCountsText(roi);
        this.kymoCounts.replaceChildren(
          document.createTextNode(counts.text),
          ...(counts.why ? [el('span', { class: 'mk-counts-why', text: counts.why })] : []),
        );
        this.kymoCounts.title = counts.title;
        this.kymoCounts.hidden = !counts.text;
      }
      const auto = this.autoRecord();
      const segments = this.autoSegmentsFor(roi.id);
      const hand = this.savedMarks();
      const rows = [];
      const unmeasured = [];
      const startCell = (point) => {
        const frame = fmt(this.sourceFrame(point.frame), 1);
        return el('td', {
          class: 'mk-num', 'data-value': 'start',
          text: this.v.temporal ? fmt(this.sourceTime(point.frame), 1) + ' s' : frame,
          title: 'Movie frame ' + frame,
        });
      };
      this.autoRowNodes = new Map();
      const tracked = this.trackedIds(roi.id);
      segments.forEach((segment) => {
        const status = this.autoStatusOf(segment);
        const quality = segment.quality;
        const counted = this.autoCounts(segment);
        const unit = segment.rate.unit;
        const direction = this.segmentDirection(segment);
        const words = this.dirWord(direction);
        const row = el('tr', {
          'data-status': quality.passes ? status : 'weak',
          'data-segment': segment.id,
          'data-tracked': tracked.has(segment.id) ? 'true' : null,
          'data-picked': this.pickedAuto === segment.id ? 'true' : 'false',
          tabindex: '0',
          // A narrow table drops these columns; the row keeps them on hover.
          title: words + ' · ' + this.segmentDuration(segment) + ' · ' + this.segmentLength(segment) +
            ' · quality ' + quality.score.toFixed(2),
        }, [
          el('td', { class: 'mk-num', 'data-value': 'speed' }, [
            el('strong', { text: fmtRate(segment.rate.value, segment.rate.unit) }),
            document.createTextNode(' ± ' + fmtSig(segment.rate.se, 2) + ' ' + unit),
          ]),
          el('td', { class: 'mk-dir-cell', 'data-value': 'direction', 'data-dir': direction }, [
            el('span', { 'aria-label': words, title: words, text: direction === 'ab' ? '→' : '←' }),
          ]),
          startCell(segment.start),
          el('td', { class: 'mk-num mk-col-minor', 'data-value': 'duration', text: this.segmentDuration(segment) }),
          el('td', { class: 'mk-num mk-col-minor', 'data-value': 'length', text: this.segmentLength(segment) }),
          el('td', {
            class: 'mk-num mk-col-minor',
            'data-value': 'quality',
            text: quality.score.toFixed(2),
            title: quality.rows + ' rows · SNR ' + fmtSig(quality.snr, 2) + ' · fit RMS ' +
              fmt(quality.rms_px, 1) + ' px' +
              (quality.passes ? '' : ' · below quality cut-off'),
          }),
          el('td', {}, [el('span', {
            class: 'mk-state',
            'data-state': quality.passes ? status : 'weak',
            text: quality.passes ? (status === 'auto' ? 'Measured' : status === 'accepted' ? 'Accepted' : 'Rejected')
              : 'Not measured',
          }), tracked.has(segment.id) ? document.createTextNode(' ') : null,
          tracked.has(segment.id) ? el('span', {
            class: 'mk-state',
            'data-state': 'tracked',
            title: 'A piece of the comet the tracker followed on this path',
            text: 'tracked',
          }) : null]),
        ]);
        if (!counted) row.classList.add('mk-row-dim');
        const pick = () => this.pickStreak({ auto: segment.id });
        row.addEventListener('click', pick);
        row.addEventListener('keydown', (event) => {
          if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); pick(); }
        });
        row.addEventListener('pointerenter', () => { this.hoveredAuto = segment.id; this.drawKymograph(); });
        row.addEventListener('pointerleave', () => { this.hoveredAuto = null; this.drawKymograph(); });
        this.autoRowNodes.set(segment.id, row);
        (counted ? rows : unmeasured).push(row);
      });
      hand.forEach(({ measurement, number }) => {
        const shown = this.measurementDisplay(measurement);
        const rate = shown.growthRate || shown.rate;
        const preview = shown.preview;
        const duration = preview.duration_s !== undefined && preview.duration_s !== null
          ? fmt(preview.duration_s, 1) + ' s'
          : fmtSig(preview.duration_frames) + ' frames';
        const length = preview.displacement_um !== undefined && preview.displacement_um !== null
          ? fmtSig(Math.abs(preview.displacement_um)) + ' µm'
          : fmt(Math.abs(preview.displacement_px), 1) + ' px';
        const direction = this.drawnDirection(measurement);
        const words = this.dirWord(direction, measurement.roi_id);
        const row = el('tr', {
          'data-status': 'hand',
          'data-measurement': measurement.id,
          'data-picked': this.pickedDrawn === measurement.id ? 'true' : 'false',
          tabindex: '0',
          title: words + ' · ' + duration + ' · ' + length,
        }, [
          el('td', { class: 'mk-num', 'data-value': 'speed' }, [
            el('strong', { text: fmtRate(Math.abs(rate.value), rate.unit) }),
            document.createTextNode(' ' + rate.unit),
          ]),
          el('td', { class: 'mk-dir-cell', 'data-value': 'direction', 'data-dir': direction }, [
            el('span', { 'aria-label': words, title: words, text: direction === 'ab' ? '→' : '←' }),
          ]),
          startCell(measurement.start),
          el('td', { class: 'mk-num mk-col-minor', 'data-value': 'duration', text: duration }),
          el('td', { class: 'mk-num mk-col-minor', 'data-value': 'length', text: length }),
          el('td', { class: 'mk-num mk-col-minor', text: '—' }),
          el('td', {}, [el('span', {
            class: 'mk-state',
            'data-state': 'hand',
            text: 'drawn ' + number,
          })]),
        ]);
        const pickDrawn = () => this.pickStreak({ drawn: measurement.id });
        row.addEventListener('click', pickDrawn);
        row.addEventListener('keydown', (event) => {
          if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); pickDrawn(); }
        });
        row.addEventListener('pointerenter', () => {
          this.hovered = measurement.id;
          this.hoveredMeasurement = measurement;
          this.drawKymograph();
        });
        row.addEventListener('pointerleave', () => {
          this.hovered = null;
          this.hoveredMeasurement = null;
          this.drawKymograph();
        });
        rows.push(row);
      });
      if (!rows.length && !unmeasured.length) {
        const entry = this.autoRoiEntry(roi.id);
        const why = !this.hasTimeAxis()
          ? 'One frame only: there is no time axis.'
          : entry?.reason
            ? entry.reason
            : auto
              ? 'No streak passed the quality cut-off.'
              : 'This record has no automatic measurement. Choose Streak to draw one.';
        this.resultsBody.replaceChildren(el('div', { class: 'mk-empty-result' }, [
          el('p', { class: 'mk-empty-title', text: 'No streak found on this line' }),
          el('p', { class: 'mk-help', 'data-value': 'reason', text: why }),
        ]));
      } else {
        // Under 720 px of table width the minor columns go to the row's
        // tooltip and the direction becomes an arrow (style.css).
        const head = [
          ['Speed ± SE', 'Fitted speed ± its standard error'],
          ['Direction', '→ start to end, ← end to start along the line'],
          [this.v.temporal ? 'Start time' : 'Start frame', 'Where the streak starts in the movie'],
          ['Duration', '', true],
          ['Length', 'Distance grown along the path', true],
          ['Quality', '0 to 1: longer, straighter, brighter is higher. Streaks below the cut-off are not measured.', true],
          ['Status', 'Pick a streak to review it.'],
        ];
        const weakRows = el('tbody', { class: 'mk-unmeasured-rows' }, unmeasured);
        weakRows.hidden = !this.showUnmeasured;
        const toggle = el('button', { type: 'button', class: 'mk-unmeasured-toggle',
          text: 'Not measured (' + unmeasured.length + ')', 'aria-expanded': String(this.showUnmeasured) });
        toggle.addEventListener('click', () => {
          this.showUnmeasured = !this.showUnmeasured;
          toggle.setAttribute('aria-expanded', String(this.showUnmeasured));
          weakRows.hidden = !this.showUnmeasured;
        });
        this.resultsBody.replaceChildren(el('div', { class: 'mk-results-wrap' }, [
          el('table', { class: 'mk-results-table', 'aria-label': 'Streaks on ' + this.lineName(roi.id) }, [
            el('thead', {}, [el('tr', {}, head.map(([text, title, minor]) =>
              el('th', { scope: 'col', text, title: title || null, class: minor ? 'mk-col-minor' : null })))]),
            el('tbody', {}, rows),
            unmeasured.length ? el('tbody', {}, [
              el('tr', { class: 'mk-unmeasured' }, [el('td', { colspan: head.length }, [toggle])]),
            ]) : null,
            unmeasured.length ? weakRows : null,
          ]),
        ]));
      }
      const cross = this.crossFor(roi.id);
      if (cross && cross.tracker_rate !== null && cross.kymograph_rate !== null) {
        this.crossLine.hidden = false;
        this.crossLine.textContent = 'Tracker, same comet: ' + fmtRate(cross.tracker_rate, cross.unit) + ' ' +
          cross.unit + ' (kymograph ' + fmtRate(cross.kymograph_rate, cross.unit) + ', difference ' +
          (cross.difference >= 0 ? '+' : '') + fmtSig(cross.difference, 2) + ')';
      } else if (cross && cross.reason) {
        this.crossLine.hidden = false;
        this.crossLine.textContent = 'Tracker comparison: ' + cross.reason;
      } else {
        this.crossLine.hidden = true;
        this.crossLine.textContent = '';
      }
    }

    setAutoStatus(segment, status) {
      if (this.integrity !== 'verified' || !AUTO_STATUSES.has(status)) return;
      const previous = this.autoStatusOf(segment);
      if (previous === status) return;
      this.autoStatus.set(segment.id, status);
      this.recordChange('streak decision',
        () => this.autoStatus.set(segment.id, previous),
        () => this.autoStatus.set(segment.id, status));
      this.markReviewDirty();
      this.renderStreakBar();
      this.renderSummary();
      this.renderResultsTable();
      this.renderRoiList();
      this.drawKymograph();
    }

    redrawAuto(segment) {
      if (!this.canDrawStreak()) {
        if (this.linePrompt) this.redrawAfterAccept = segment;
        this.kymoCanvas.focus({ preventScroll: true });
        return;
      }
      this.setTool('streak');
      this.discardDraft();
      this.redrawing = segment;
      const phase = [...this.classSelect.options].find((option) => option.value === segment.classification);
      if (phase && !phase.disabled && !this.classSelect.disabled) this.classSelect.value = phase.value;
      this.syncDraftVisibility();
      this.syncToolHint();
      this.drawKymograph();
      this.kymoCanvas.focus({ preventScroll: true });
    }

    // Each streak in its direction's colour and line style; a streak that
    // failed its checks, or was rejected, is a thin grey dotted line. Labels:
    // every counted streak while there are few, else the picked streak, the
    // tracked comet and the one under the pointer.
    drawAutoSegments(ctx) {
      const roiId = this.currentRoi().id;
      const segments = this.autoSegmentsFor(roiId);
      const labelled = [];
      this.labelBoxes = [];
      if (!segments.length) {
        this.kymoCanvas.dataset.labels = '';
        return;
      }
      const tracked = this.trackedIds(roiId);
      const countedHere = segments.filter((segment) => this.autoCounts(segment));
      const drawnHere = this.measurements.filter((measurement) => measurement.roi_id === roiId).length;
      const labelAll = countedHere.length + drawnHere < LABEL_ALL_BELOW;
      const labels = [];
      // The tracked comet's pieces last, so no other streak covers them.
      const ordered = segments.filter((segment) => !tracked.has(segment.id))
        .concat(segments.filter((segment) => tracked.has(segment.id)));
      for (const segment of ordered) {
        const a = this.canvasPoint(segment.start);
        const b = this.canvasPoint(segment.end);
        const counted = this.autoCounts(segment);
        const exporting = this.pictureExport === true;
        const picked = !exporting && this.pickedAuto === segment.id && this.redrawing !== segment;
        const hot = this.hoveredAuto === segment.id || (exporting ? this.pickedAuto === segment.id : picked);
        const fading = !exporting && this.redrawing === segment;
        const direction = this.segmentDirection(segment);
        ctx.save();
        ctx.lineCap = 'butt';
        if (picked) this.drawPickBand(ctx, a, b);
        if (fading) ctx.globalAlpha = 0.35;
        if (counted) {
          ctx.setLineDash(DIRECTION_DASH[direction]);
          // A piece of the tracked comet wears a white halo under its rim.
          const strokes = exporting && tracked.has(segment.id) ? [[TRACKED_HALO, hot ? 9.5 : 8]] : [];
          strokes.push([OVERLAY_RIM, hot ? 6.5 : 5], [this.directionColor(direction), hot ? 3.75 : 2.75]);
          for (const [style, width] of strokes) {
            ctx.strokeStyle = style;
            ctx.lineWidth = width;
            ctx.beginPath();
            ctx.moveTo(a.x, a.y);
            ctx.lineTo(b.x, b.y);
            ctx.stroke();
          }
        } else {
          ctx.setLineDash([2, 3]);
          ctx.globalAlpha = fading ? 0.35 : hot ? 1 : 0.8;
          ctx.strokeStyle = NOT_MEASURED_INK;
          ctx.lineWidth = hot ? 2 : 1.25;
          ctx.beginPath();
          ctx.moveTo(a.x, a.y);
          ctx.lineTo(b.x, b.y);
          ctx.stroke();
        }
        ctx.restore();
        if (counted && !fading) this.drawStreakEnd(ctx, a, b);
        if (picked || (counted && !fading && (labelAll || hot || tracked.has(segment.id)))) {
          labels.push({ segment, a, b, hot, picked, dot: !exporting && tracked.has(segment.id) && counted });
        }
      }
      ctx.save();
      ctx.font = sansFont('600 13px');
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      const placed = [];
      for (const { segment, a, b, hot, picked, dot } of labels) {
        const text = fmtRate(segment.rate.value, segment.rate.unit);
        const w = ctx.measureText(text).width + (dot ? 17 : 8);
        const h = 18;
        const midX = (a.x + b.x) / 2;
        const midY = (a.y + b.y) / 2;
        // Beside the line's middle, nudged down past any label already placed.
        let x = midX + 8;
        let y = midY - h / 2;
        if (x + w > this.kymoPlot.left + this.kymoPlot.plotW) x = midX - 8 - w;
        for (let guard = 0; guard < 8; guard++) {
          const hit = placed.find((box) => x < box.x + box.w && x + w > box.x &&
            y < box.y + box.h && y + h > box.y);
          if (!hit) break;
          y = hit.y + hit.h + 2;
        }
        placed.push({ x, y, w, h });
        labelled.push(segment.id);
        ctx.fillStyle = picked ? CANVAS_INK : hot ? 'rgba(0,0,0,.92)' : CANVAS_PLATE;
        ctx.fillRect(x, y, w, h);
        ctx.fillStyle = picked ? MATTE : CANVAS_INK;
        ctx.fillText(text, x + 4, y + h / 2 + 0.5);
        if (dot) {
          ctx.beginPath();
          ctx.arc(x + w - 6, y + h / 2, 2.5, 0, Math.PI * 2);
          ctx.fill();
        }
      }
      ctx.restore();
      this.labelBoxes = placed;
      this.kymoCanvas.dataset.labels = labelled.join(' ');
      this.kymoCanvas.dataset.tracked = segments
        .filter((segment) => tracked.has(segment.id) && this.autoCounts(segment))
        .map((segment) => segment.id).join(' ');
    }

    drawPickBand(ctx, a, b) {
      ctx.save();
      ctx.setLineDash([]);
      ctx.lineCap = 'round';
      ctx.lineWidth = 11;
      ctx.strokeStyle = 'rgba(255,255,255,.65)';
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.stroke();
      ctx.restore();
    }

    // Where a measured streak ends: a short white bar across it, over a dark
    // rim, at its later end (time runs down). The tracking viewer marks a comet
    // disappearance with the same bar, so the two pages read alike.
    drawStreakEnd(ctx, a, b) {
      const [early, late] = a.y <= b.y ? [a, b] : [b, a];
      const dx = late.x - early.x;
      const dy = late.y - early.y;
      const d = Math.hypot(dx, dy);
      if (!(d > 0)) return;
      const nx = -dy / d;
      const ny = dx / d;
      const half = 6;
      this.streakEnds = (this.streakEnds || 0) + 1;
      ctx.save();
      ctx.setLineDash([]);
      ctx.lineCap = 'round';
      for (const [style, width] of [[OVERLAY_RIM, 4.5], [OVERLAY_INK, 2.25]]) {
        ctx.strokeStyle = style;
        ctx.lineWidth = width;
        ctx.beginPath();
        ctx.moveTo(late.x - nx * half, late.y - ny * half);
        ctx.lineTo(late.x + nx * half, late.y + ny * half);
        ctx.stroke();
      }
      ctx.restore();
    }

    // The automatic streak under the pointer, for hover and picking.
    autoAtEvent(event) {
      if (!this.kymoPlot || !this.hasTimeAxis()) return null;
      const rect = this.kymoCanvas.getBoundingClientRect();
      const point = { x: event.clientX - rect.left, y: event.clientY - rect.top };
      let best = null;
      let bestDistance = 8;
      for (const segment of this.autoSegmentsFor(this.currentRoi().id)) {
        const distance = segmentDistance(point, this.canvasPoint(segment.start),
          this.canvasPoint(segment.end));
        if (distance >= 8) continue;
        const measured = this.autoCounts(segment);
        const bestMeasured = best && this.autoCounts(best);
        if (!best || (measured && !bestMeasured) || (measured === bestMeasured && distance < bestDistance)) {
          bestDistance = distance;
          best = segment;
        }
      }
      return best;
    }

    // One streak is picked at a time, automatic or drawn. Picking again keeps
    // it picked; Escape or picking another moves the pick.
    pickStreak(which) {
      const auto = which?.auto ?? null;
      const drawn = which?.drawn ?? null;
      if (this.pickedAuto === auto && this.pickedDrawn === drawn) return;
      this.pickedAuto = auto;
      this.pickedDrawn = drawn;
      const restoreFocus = this.resultsBody.contains(document.activeElement);
      this.renderResultsTable();
      if (restoreFocus) {
        const row = auto ? this.autoRowNodes.get(auto) :
          [...this.resultsBody.querySelectorAll('[data-measurement]')].find((node) => node.dataset.measurement === drawn);
        row?.focus({ preventScroll: true });
      }
      this.renderStreakBar();
      this.drawKymograph();
    }

    pickedSegment() {
      if (!this.pickedAuto) return null;
      return this.autoSegmentsFor(this.currentRoi().id)
        .find((segment) => segment.id === this.pickedAuto) || null;
    }

    pickedMeasurement() {
      if (!this.pickedDrawn) return null;
      return this.measurements.find((measurement) => measurement.id === this.pickedDrawn &&
        measurement.roi_id === this.currentRoi().id) || null;
    }

    buildStreakBar() {
      this.streakName = el('span', { class: 'mk-streak-name', 'data-value': 'picked' });
      this.streakActions = el('div', { class: 'mk-btn-row' });
      this.streakBar = el('div', {
        class: 'mk-streak-bar mk-pick',
        role: 'group',
        'aria-label': 'Picked streak',
        hidden: true,
      }, [this.streakName, this.streakActions]);
      return this.streakBar;
    }

    renderStreakBar() {
      if (!this.streakBar) return;
      const verified = this.integrity === 'verified';
      const button = (text, label, action, key) => {
        const node = el('button', { type: 'button', class: 'mk-row-btn', text, 'aria-label': label });
        node.disabled = !verified;
        if (key) {
          node.dataset.key = key;
          node.title = label + ' (' + key + ')';
          node.setAttribute('aria-keyshortcuts', key);
        }
        node.addEventListener('click', () => {
          action();
          if (!node.isConnected && !this.drawerOpen && document.activeElement === document.body) {
            this.kymoCanvas.focus({ preventScroll: true });
          }
        });
        return node;
      };
      const segment = this.pickedSegment();
      const measurement = segment ? null : this.pickedMeasurement();
      const actions = [];
      let name = '';
      if (segment) {
        const status = this.autoStatusOf(segment);
        name = fmtRate(segment.rate.value, segment.rate.unit) + ' ' + segment.rate.unit + ' · ' +
          CLASSIFICATION_LABELS[segment.classification];
        if (segment.quality.passes) {
          if (status !== 'accepted') {
            actions.push(button('Accept', 'Accept streak ' + segment.id,
              () => this.setAutoStatus(segment, 'accepted'), 'y'));
          }
          if (status !== 'rejected') {
            actions.push(button('Reject', 'Reject streak ' + segment.id,
              () => this.setAutoStatus(segment, 'rejected'), 'x'));
          } else {
            actions.push(button('Restore', 'Restore streak ' + segment.id,
              () => this.setAutoStatus(segment, 'auto')));
          }
          actions.push(button('Redraw', 'Redraw streak ' + segment.id, () => this.redrawAuto(segment), 'r'));
        } else {
          name += ', below the quality cut-off';
        }
      } else if (measurement) {
        const number = this.measurements.indexOf(measurement) + 1;
        const rate = this.handRate(measurement);
        name = 'drawn ' + number + ': ' + fmtRate(rate.value, rate.unit) + ' ' + rate.unit + ', ' +
          CLASSIFICATION_LABELS[measurement.classification];
        actions.push(button('Edit', 'Edit drawn streak ' + number,
          () => this.beginEdit(measurement, true)));
        actions.push(button('Delete', 'Delete drawn streak ' + number,
          () => this.deleteMeasurement(measurement)));
      }
      this.streakBar.hidden = !!this.redrawing || !name || !this.draftBar.hidden || this.tool === 'line';
      this.streakName.textContent = name;
      this.streakName.title = segment
        ? name + ' · ' + this.dirWord(this.segmentDirection(segment))
        : name;
      this.streakActions.replaceChildren(...actions);
      this.streakActions.hidden = !actions.length;
      this.syncLineChip();
    }

    // Under the image: what the colours mean, and the colour-blind switch.
    buildLegend() {
      this.paletteInput = el('input', { type: 'checkbox', 'aria-label': 'Colour-blind safe' });
      this.paletteInput.addEventListener('change', () => {
        this.palette = this.paletteInput.checked ? 'safe' : 'standard';
        this.root.dataset.palette = this.palette;
        this.renderLegend();
        this.renderResultsTable();
        this.drawKymograph();
      });
      this.legendKeys = el('span', { class: 'mk-legend-keys' });
      this.legend = el('div', { class: 'mk-legend' }, [
        this.legendKeys,
        el('label', { class: 'mk-check mk-legend-switch' }, [
          this.paletteInput,
          el('span', { text: 'Colour-blind safe', 'aria-hidden': 'true' }),
        ]),
      ]);
      this.renderLegend();
      return this.legend;
    }

    renderLegend() {
      if (!this.legendKeys) return;
      const key = (direction, word) => el('span', { class: 'mk-key', 'data-dir': direction }, [
        el('span', {
          class: 'mk-key-line',
          'data-dir': direction,
          style: direction === 'none' ? null : 'border-top-color:' + this.directionColor(direction),
          'aria-hidden': 'true',
        }),
        document.createTextNode(word),
      ]);
      // Counts by direction for the open line, beside the colour they draw in.
      const roi = this.currentRoi();
      const counted = this.autoSegmentsFor(roi.id).filter((segment) => this.autoCounts(segment));
      const n = (direction) => (counted.length
        ? ' ' + counted.filter((segment) => this.segmentDirection(segment) === direction).length : '');
      this.legendKeys.replaceChildren(
        key('ab', this.dirWord('ab') + n('ab')),
        key('ba', this.dirWord('ba') + n('ba')),
        key('none', 'not measured'),
        el('span', { class: 'mk-key', 'data-dir': 'end' }, [
          el('span', { class: 'mk-key-end', 'aria-hidden': 'true' }),
          document.createTextNode('streak end'),
        ]),
      );
      this.matteKey?.replaceChildren(
        key('ab', 'Measured'),
        key('none', 'Not measured'),
        key('ba', this.lineOutward(roi.id) ? 'To cell body' : 'Toward start'),
        el('span', { class: 'mk-key', 'data-dir': 'end' }, [
          el('span', { class: 'mk-key-end', 'aria-hidden': 'true' }),
          document.createTextNode('End'),
        ]),
      );
    }

    // The draft end within reach of the pointer, for dragging one end only.
    draftHandleAt(event) {
      if (!this.draft || !this.kymoPlot) return null;
      const rect = this.kymoCanvas.getBoundingClientRect();
      const x = event.clientX - rect.left;
      const y = event.clientY - rect.top;
      let best = null;
      for (const end of ['start', 'end']) {
        const point = this.canvasPoint(this.draft[end]);
        const d = Math.hypot(point.x - x, point.y - y);
        if (d <= 9 && (!best || d < best.d)) best = { end, d };
      }
      return best?.end || null;
    }

    currentRoi() {
      return this.doc.rois[this.selected];
    }

    currentDecoded() {
      return this.v.decoded[this.selected];
    }

    currentReview() {
      return this.reviews.get(this.currentRoi().id);
    }

    // QC flags are document-wide and carry no ROI. A flag has exactly three
    // keys — level, code, message — which validateDocument enforces fail-closed,
    // so a per-ROI filter on flag.roi_id compared undefined against an integer
    // id and never once matched. Attaching a flag to an ROI would mean a fourth
    // key, and that changes kymograph_id for every record that raises it. The
    // per-ROI warnings below are derived from the ROI itself instead.
    roiWarnings(roi) {
      const review = this.reviews.get(roi.id);
      const warnings = [];
      // Only while proposed: an accepted ridge proposal has been reviewed.
      if (roi.source === 'auto_ridge' && review.review_status === 'proposed') {
        warnings.push('needs review');
      }
      // A rejected card already says so in its badge, and its direction no
      // longer matters, so it carries no second line.
      if (review.review_status === 'rejected') return warnings;
      if (review.growth_direction === 'unknown') warnings.push('direction unknown');
      return warnings;
    }

    renderRoiList() {
      // The list is rebuilt, so a reviewer moving through it by keyboard would
      // otherwise be dropped back to the document when a decision changes.
      const active = document.activeElement;
      const refocus = active && this.roiList.contains(active)
        ? [...this.roiList.querySelectorAll('.mk-roi')].indexOf(active)
        : -1;
      this.roiList.replaceChildren();
      // Keyed by ROI id so a table row can point at the button for the ROI its
      // mark actually lives on. Rebuilt with the list, so it cannot go stale.
      this.roiButtons = new Map();
      this.doc.rois.forEach((roi, index) => {
        const review = this.reviews.get(roi.id);
        const warnings = this.roiWarnings(roi);
        const geometry = roiGeometry(roi);
        const button = el('button', {
          type: 'button',
          class: 'mk-roi',
          'aria-current': index === this.selected ? 'true' : 'false',
          'aria-label': this.lineName(roi.id) + ', ' + review.review_status + ', growth ' +
            directionLabel(review.growth_direction) +
            (warnings.length ? ', ' + warnings.join(', ') : ''),
        }, [
          // The radio dot: one ROI is on screen at a time, and the filled dot
          // says which without a coloured outline.
          el('span', { class: 'mk-roi-dot', 'aria-hidden': 'true' }),
          // The rail is too narrow for a real ROI label and ellipsises it. The
          // committed EB3 demo loses "(undersampled)" here — the single fact
          // that makes it unfit as a rate example — so the full string is put
          // on title, and again in the provenance list, which wraps. title
          // alone would be invisible to touch and to the keyboard.
          el('span', { class: 'mk-roi-name', title: roi.label, text: this.lineName(roi.id) }),
          // "proposed" is the default and goes unsaid; a decision shows.
          review.review_status !== 'proposed' ? el('span', {
            class: 'mk-state',
            'data-state': review.review_status,
            text: review.review_status,
          }) : null,
          el('span', { class: 'mk-roi-meta mk-roi-result' }, this.roiResultLines(roi).map(
            (line) => el('span', { class: 'mk-roi-line', text: line }))),
          this.roiWhy(roi),
          // Line geometry (length along it, straight across) is in Details.
          // State each warning so the reviewer can read all applicable findings.
          warnings.length ? el('span', { class: 'mk-roi-warn' }, warnings.flatMap(
            (warning, warningIndex) => [
              warningIndex ? document.createTextNode(' · ') : null,
              el('span', { class: 'mk-roi-meta-part', text: warning }),
            ],
          )) : null,
        ]);
        button.addEventListener('click', () => {
          this.roiChosen = true;
          this.selectRoi(index);
        });
        this.roiButtons.set(roi.id, button);
        this.roiList.appendChild(el('li', {}, [button]));
      });
      if (refocus >= 0) {
        this.roiList.querySelectorAll('.mk-roi')[refocus]?.focus({ preventScroll: true });
      }
      this.syncMarkTarget();
      this.renderRoiSummary();
      this.updateSteps();
    }

    // Why a path's tracked comet has no kymograph speed, in the reason's own
    // words, cut to 14 words with the whole reason on hover.
    roiWhy(roi) {
      const entry = this.autoRoiEntry(roi.id);
      if (!entry || this.pathRejected(roi.id)) return null;
      const cross = this.crossFor(roi.id);
      let reason = null;
      if (cross && cross.kymograph_rate === null) {
        reason = cross.reason || entry.reason || 'no streak follows this track';
        reason = 'Comet: ' + reason;
      } else if (!this.autoSegmentsFor(roi.id).some((segment) => this.autoCounts(segment))) {
        reason = entry.reason || null;
      }
      if (!reason) return null;
      // The reason's first clause, at most ten words; the whole reason on hover.
      const clause = reason.trim().split(/;|\s\(|,\s/)[0];
      const words = clause.split(/\s+/);
      const cut = words.length > 10 || clause.length < reason.trim().length;
      const short = words.slice(0, 10).join(' ') + (cut ? '…' : '');
      return el('span', {
        class: 'mk-roi-meta mk-roi-why',
        'data-value': 'reason',
        title: reason,
        text: short.charAt(0).toUpperCase() + short.slice(1),
      });
    }

    // A path's result in the picker: streak count and median speed, then the
    // tracked and hand-drawn counts on a line of their own, so neither wraps.
    roiResultLines(roi) {
      const counted = this.autoSegmentsFor(roi.id).filter((segment) => this.autoCounts(segment));
      const hand = this.measurements.filter((measurement) => measurement.roi_id === roi.id);
      if (this.pathRejected(roi.id) && this.autoRecord()) return ['not counted'];
      const median = (values) => {
        const sorted = [...values].sort((a, b) => a - b);
        const mid = sorted.length >> 1;
        return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
      };
      if (counted.length) {
        const n = counted.length;
        const tracked = this.trackedIds(roi.id);
        const pieces = counted.filter((segment) => tracked.has(segment.id)).length;
        // Under five streaks their speeds, not a median (MIN_STREAKS_FOR_RATE).
        const speeds = counted.map((segment) => segment.rate.value);
        const more = [
          pieces ? pieces + ' on tracked comets' : null,
          hand.length ? hand.length + ' drawn' : null,
        ].filter(Boolean);
        return [n + (n === 1 ? ' streak · ' : ' streaks · ') +
          (n < MIN_STREAKS_FOR_RATE ? fewRates(speeds, counted[0].rate.unit) : fmtRate(median(speeds), counted[0].rate.unit)) + '\u00a0' +
          counted[0].rate.unit].concat(more.length ? [more.join(' · ')] : []);
      }
      if (hand.length) {
        const rates = hand.map((measurement) => this.handRate(measurement));
        const speeds = rates.map((rate) => rate.value);
        return [hand.length + ' drawn · ' + (hand.length < MIN_STREAKS_FOR_RATE ? fewRates(speeds, rates[0].unit) : fmtRate(median(speeds), rates[0].unit)) +
          '\u00a0' + rates[0].unit];
      }
      return ['no streak'];
    }

    // The ROI that holds the hovered row's mark, when that is not the ROI on
    // screen. Rebuilding the list drops the attribute, so this re-applies it.
    syncMarkTarget() {
      if (!this.roiButtons) return;
      const hovered = this.hoveredMeasurement;
      const targetId = hovered && hovered.roi_id !== this.currentRoi().id
        ? hovered.roi_id
        : null;
      if (this.streakTarget) {
        this.streakTarget.textContent = targetId ? 'Streak on ' + this.lineName(targetId) : '';
      }
      for (const [id, button] of this.roiButtons) {
        if (id === targetId) button.setAttribute('data-marks-target', 'true');
        else button.removeAttribute('data-marks-target');
      }
    }

    // Progress is stated as decisions made and segments marked. Deciding every
    // ROI is not a measured review, and the summary must not imply it is.
    renderRoiSummary() {
      if (!this.roiSummary) return;
      const total = this.doc.rois.length;
      const counts = { accepted: 0, rejected: 0, proposed: 0 };
      for (const roi of this.doc.rois) counts[this.reviews.get(roi.id).review_status]++;
      const decided = counts.accepted + counts.rejected;
      const segments = this.measurements.length;
      const parts = [
        decided + ' of ' + total + ' ROIs decided',
        counts.accepted + ' accepted',
        counts.rejected + ' rejected',
        counts.proposed + ' proposed',
      ];
      this.roiSummary.textContent = decided + ' of ' + total + ' lines reviewed · ' + segments +
        ' drawn';
    }

    renderProvenance() {
      const roi = this.currentRoi();
      const geometry = roiGeometry(roi);
      const axesNames = (codes) => [...codes].map((axis) => ({
        T: 'time', Y: 'row', X: 'column', C: 'channel', Z: 'plane', S: 'sample',
      })[axis] || 'other').join(', ');
      const frames = roi.sampling.frame_indices;
      const sourceFrames = frames.map(
        (frame) => this.doc.source.source_frame_indices[frame],
      );
      const selection = this.doc.params.roi_selection;
      let selectionText = selection.mode;
      if (selection.mode === 'track') {
        selectionText = 'track ' + roi.source_track_id + ' · ' +
          selection.geometry.replaceAll('_', ' ');
      } else if (selection.mode === 'auto') {
        selectionText = 'found along bright ridges · ' +
          selection.n_lines_requested + ' asked for';
      }
      const list = el('dl', {}, [
        // First, because it is the one field the rail clips: the ROI button
        // ellipsises long labels and the EB3 demo loses "(undersampled)" there.
        // This column wraps, so the full string is readable without a pointer.
        el('dt', { text: 'Label' }),
        el('dd', { class: 'mk-roi-label-full', text: roi.label }),
        el('dt', { text: 'Made' }), el('dd', { text: sourceLabel(roi.source) }),
        el('dt', { text: 'Selection' }), el('dd', { text: selectionText }),
        el('dt', { text: 'Review status' }), el('dd', {
          text: this.reviews.get(roi.id).review_status,
        }),
        el('dt', { text: 'Growth direction' }), el('dd', {
          text: directionLabel(this.reviews.get(roi.id).growth_direction),
        }),
        el('dt', { text: 'Direction source' }), el('dd', {
          text: this.reviews.get(roi.id).direction_source.replaceAll('_', ' '),
        }),
        el('dt', { text: 'Channel' }), el('dd', { text: String(this.doc.params.channel) }),
        el('dt', { text: 'Z reduction' }), el('dd', {
          text: this.doc.source.z_reduction === null
            ? 'not recorded'
            : String(this.doc.source.z_reduction).replaceAll('_', ' '),
        }),
        el('dt', { text: 'Axes override' }), el('dd', {
          text: this.doc.source.axes_override === null
            ? 'not supplied'
            : axesNames(this.doc.source.axes_override),
        }),
        el('dt', { text: 'Raw axes' }), el('dd', {
          text: this.doc.source.raw_axes === null
            ? 'not recorded'
            : axesNames(this.doc.source.raw_axes),
        }),
        el('dt', { text: 'Effective axes' }), el('dd', {
          text: this.doc.source.effective_axes === null
            ? 'not recorded'
            : axesNames(this.doc.source.effective_axes),
        }),
        el('dt', { text: 'Axis interpretation' }), el('dd', {
          text: this.doc.source.axis_interpretation_source === null
            ? 'not recorded'
            : this.doc.source.axis_interpretation_source.replaceAll('_', ' '),
        }),
        el('dt', { text: 'Projection' }), el('dd', {
          text: this.doc.projection.method + ' · loaded intensities · sampled loaded frames',
        }),
        el('dt', { text: 'Loaded frames' }), el('dd', {
          text: frames.length + ' sampled (' + frames[0] + '–' + frames[frames.length - 1] + ')' +
            (frames.some((frame, index) => index && frame !== frames[index - 1] + 1)
              ? ' · nonconsecutive'
              : ''),
        }),
        el('dt', { text: 'Source-file frames' }), el('dd', {
          text: sourceFrames[0] + '–' + sourceFrames[sourceFrames.length - 1] +
            ' of 0–' + (this.doc.source.source_n_frames - 1) +
            (sourceFrames.some(
              (frame, index) => index && frame !== sourceFrames[index - 1] + 1,
            ) ? ' · nonconsecutive' : ''),
        }),
        el('dt', { text: 'Band width' }), el('dd', { text: fmt(roi.width_px, 1) + ' px' }),
        el('dt', { text: 'Step' }), el('dd', { text: fmt(roi.step_px, 1) + ' px' }),
        el('dt', { text: 'Length along the line' }), el('dd', {
          text: fmt(geometry.pathPx, 1) + ' px',
        }),
        el('dt', { text: 'Start to end, straight' }), el('dd', {
          text: fmt(geometry.endpointPx, 1) + ' px' +
            (geometry.ratio === null
              ? ' · ratio unavailable'
              : ' · path/straight ' + geometry.ratio.toFixed(3)),
        }),
        el('dt', { text: 'Samples' }), el('dd', {
          text: roi.sampling.shape[0] + ' × ' + roi.sampling.shape[1],
        }),
        el('dt', { text: 'Sampling' }), el('dd', {
          text: roi.sampling.interpolation + ' · ' + roi.sampling.reduce,
        }),
        el('dt', { text: 'Axes' }), el('dd', {
          text: this.distanceUnit(roi) + ' × ' + this.timeUnit(roi),
        }),
        el('dt', { text: 'Pixel size' }), el('dd', {
          text: this.doc.source.pixel_size_um === null
            ? 'unknown (' + this.doc.source.pixel_size_calibration_source.replaceAll('_', ' ') + ')'
            : fmt(this.doc.source.pixel_size_um, 6) + ' µm/px (' +
              this.doc.source.pixel_size_calibration_source.replaceAll('_', ' ') + ')',
        }),
        el('dt', { text: this.frameLabel('Frame interval', roi) }), el('dd', {
          text: this.doc.source.frame_interval_s === null
            ? 'unknown (' + this.doc.source.frame_interval_calibration_source.replaceAll('_', ' ') + ')'
            : fmt(this.doc.source.frame_interval_s, 1) + ' s (' +
              this.doc.source.frame_interval_calibration_source.replaceAll('_', ' ') + ')',
        }),
      ]);
      this.provenance.replaceChildren(
        el('h3', { text: 'Sampling details' }),
        list,
      );
      if (this.doc.qc.flags.length) {
        const flagList = el('ul', { class: 'mk-flag-list' });
        // data-level is presentation only: it is read straight off the flag the
        // record already carries and nothing is written back. A flag has three
        // keys and gains none here, so no kymograph_id changes.
        for (const flag of this.doc.qc.flags) {
          flagList.appendChild(el('li', { 'data-level': flag.level }, [
            el('span', { class: 'mk-flag-level', text: flag.level === 'warn' ? 'Warning' : 'Note' }),
            // Keep codes in data attributes and display the messages.
            el('div', { class: 'mk-flag-body', 'data-code': flag.code }, [
              el('span', { text: flag.message }),
            ]),
          ]));
        }
        // tabindex -1 so the banner's jump can land focus here, not just scroll:
        // a keyboard user following the route has to arrive somewhere.
        this.qcHeading = el('h3', {
          text: 'File notes',
          tabindex: '-1',
        });
        this.provenance.appendChild(this.qcHeading);
        this.provenance.appendChild(flagList);
      }

      // The line's points as "y,x;y,x", to a tenth of a pixel: the form a new
      // line is asked for in, and readable, where the raw list ran to 15 digits.
      const vertexText = roi.vertices_yx.map((p) => fmt(p[0], 1) + ',' + fmt(p[1], 1)).join(';');
      const code = el('code', { text: vertexText });
      const copy = el('button', {
        type: 'button',
        text: 'Copy',
        'aria-label': 'Copy line points, y then x',
      });
      this.vertexCopyButton = copy;
      copy.addEventListener('click', async () => {
        if (this.integrity !== 'verified') return;
        // Clipboard permission prompts settle out of order. The most recently
        // started copy/export owns the one copy-out panel, so an older rejected
        // vertex copy cannot replace a newer Review JSON handoff.
        const operationVersion = ++this.handoffOperationVersion;
        try {
          await navigator.clipboard.writeText(vertexText);
          if (this.destroyed || operationVersion !== this.handoffOperationVersion) return;
          copy.textContent = 'Copied';
        } catch {
          if (this.destroyed || operationVersion !== this.handoffOperationVersion) return;
          this.showHandoff('Line points', vertexText, copy);
        }
      });
      // The raw vertex list is reference material, not part of the review
      // sequence, so it stays collapsed until someone asks for it.
      this.geometry.replaceChildren(
        el('details', { class: 'mk-details' }, [
          el('summary', {
            text: 'Line points (y, x pixels) · ' + geometry.vertices +
              (geometry.vertices === 1 ? ' point' : ' points'),
          }),
          el('div', { class: 'mk-copyline' }, [code, copy]),
        ]),
      );
      this.syncHandoffActions();
    }

    // The endpoint fields open empty: a value there would read as one the
    // reviewer entered. Nothing can be committed or drawn until they define a
    // line (by dragging, by Enter on the plot, or by typing all four fields).
    resetEndpointFields() {
      this.exactEnds.clear();
      for (const input of this.endpointInputs) {
        input.value = '';
        this.setEndpointHint(input, '');
      }
      this.classificationNote.value = '';
    }

    // Escape and Cancel clear a draft from the plot.
    discardDraft() {
      if (!this.endpointsAuthored && !this.redrawing) return false;
      this.redrawing = null;
      const pointerId = this.dragPointerId;
      this.dragging = false;
      this.dragPointerId = null;
      this.dragOrigin = null;
      if (pointerId !== null) {
        try {
          this.kymoCanvas.releasePointerCapture?.(pointerId);
        } catch {
          // Escape may race the browser's own pointer cancellation.
        }
      }
      this.draft = null;
      this.endpointsAuthored = false;
      this.resetEndpointFields();
      this.classSelect.value = 'unclassified';
      this.syncToolHint();
      this.updateEditControls();
      this.renderPreview();
      this.renderKymoReadout();
      this.drawKymograph();
      return true;
    }

    selectRoi(index) {
      if (index < 0 || index >= this.doc.rois.length) return;
      // A pending reject confirmation names the previous ROI's segments.
      this.closeRejectConfirm();
      this.cancelKymoDrag();
      this.redrawing = this.redrawAfterAccept = null;
      this.linePrompt = false;
      this.say('');
      this.pauseMovie();
      this.movieIndex = 0;
      this.movieRaster = null;
      this.selected = index;
      this.syncMovieControls();
      this.showUnmeasured = false;
      this.pickedAuto = this.pickedDrawn = null;
      this.draft = null;
      this.editing = null;
      this.hovered = null;
      this.hoveredMeasurement = null;
      this.endpointsAuthored = false;
      this.cursor = { row: 0, column: 0 };
      this.projectionCursor = null;
      // A moved line belongs to the line it was opened on.
      if (this.tool === 'line') this.setTool('pick');
      // The key's direction words follow the path (away/toward or A/B).
      this.renderLegend();
      const roi = this.currentRoi();
      const contrast = this.contrast[index];
      const decoded = this.currentDecoded();
      let min = Infinity;
      let max = -Infinity;
      for (let i = 0; i < decoded.intensity.length; i++) {
        const value = decoded.intensity[i];
        if (value < min) min = value;
        if (value > max) max = value;
      }
      if (!(max > min)) max = min + 1;
      contrast.min = min;
      contrast.max = max;
      if (contrast.preset === undefined) {
        // Display only: the stored window stays reachable as a preset and the
        // sliders still span the raw range.
        contrast.recordLo = Math.max(min, Math.min(max, contrast.lo));
        contrast.recordHi = Math.max(min, Math.min(max, contrast.hi));
        const stretch = percentileRange(decoded.intensity, min, max, DISPLAY_PERCENTILES);
        contrast.percentileLo = stretch.lo;
        contrast.percentileHi = stretch.hi;
        contrast.preset = 'percentile';
        contrast.lo = stretch.lo;
        contrast.hi = stretch.hi;
      }
      contrast.lo = Math.max(min, Math.min(max, contrast.lo));
      contrast.hi = Math.max(min, Math.min(max, contrast.hi));
      if (!(contrast.hi > contrast.lo)) {
        contrast.lo = min;
        contrast.hi = max;
      }
      this.rangeSelect.value = contrast.preset;
      this.blackInput.value = String(Math.round((contrast.lo - min) / (max - min) * 1000));
      this.whiteInput.value = String(Math.round((contrast.hi - min) / (max - min) * 1000));
      this.invertInput.checked = contrast.invert;
      const review = this.currentReview();
      this.directionSelect.value = review.growth_direction;
      this.populateClassifications();
      const frames = roi.sampling.frame_indices;
      const lastDistance = (decoded.cols - 1) * roi.step_px;
      for (const [input, name] of [[this.startFrame, 'Start frame'], [this.endFrame, 'End frame']]) {
        const label = this.frameLabel(name, roi);
        input.labels[0].firstElementChild.textContent = label;
        input.setAttribute('aria-label', label);
        input.min = String(frames[0]);
        input.max = String(frames[frames.length - 1]);
      }
      this.startDistance.max = String(lastDistance);
      this.endDistance.max = String(lastDistance);
      this.resetEndpointFields();
      this.renderRoiList();
      this.renderProvenance();
      this.renderProjectionGeometry();
      this.renderDecisionState();
      this.updateEditControls();
      this.updateContrast();
      this.draftFromInputs();
      this.renderProjectionReadout();
      this.renderKymoReadout();
      this.updateKymoNotice();
      this.renderTable();
      this.drawProjection();
      this.drawKymograph();
    }

    populateClassifications() {
      const previous = this.classSelect?.value || 'unclassified';
      if (!this.classSelect) return;
      this.classSelect.replaceChildren();
      const directionKnown = this.currentReview().growth_direction !== 'unknown';
      let allowed = ['unclassified'];
      if (directionKnown) {
        if (this.doc.observation.marker_mode === 'comet') {
          allowed = ['unclassified', 'growth'];
        } else if (
          this.doc.observation.marker_mode === 'lattice' ||
          this.doc.observation.marker_mode === 'labelled_tip'
        ) {
          allowed = ['unclassified', 'growth', 'pause', 'shrink'];
        }
      }
      for (const value of allowed) {
        this.classSelect.appendChild(
          makeOption(value, CLASSIFICATION_LABELS[value], value === previous),
        );
      }
      if (!allowed.includes(previous)) this.classSelect.value = 'unclassified';
      this.classSelect.disabled = !directionKnown;
      this.classSelect.title = directionKnown
        ? 'Reviewer classification'
        : 'Set growth direction before assigning a biological phase.';
      if (this.classHint) {
        this.classHint.hidden = directionKnown;
        this.classHint.textContent = directionKnown
          ? ''
          : 'Set a growth direction to choose a phase.';
      }
    }

    distanceUnit(roi) {
      return roi.axes ? roi.axes.distance.unit : (this.v.spatial ? 'µm' : 'px');
    }

    timeUnit(roi) {
      return roi.axes ? roi.axes.time.unit : (this.v.temporal ? 's' : 'frame');
    }

    showsPartOfMovie(roi) {
      // The sampling indices and the source-frame map are strictly increasing.
      // Matching the original movie's frame count therefore covers every frame.
      return roi.sampling.frame_indices.length < this.doc.source.source_n_frames;
    }

    frameLabel(label, roi) {
      return label + (this.showsPartOfMovie(roi) ? ' (of the frames shown)' : '');
    }

    axisValues(roi) {
      const frame = roi.sampling.frame_indices.slice();
      const distancePx = Array.from(
        { length: roi.sampling.shape[1] },
        (_, index) => index * roi.step_px,
      );
      const timeS = this.v.temporal
        ? frame.map((value) => value * this.doc.source.frame_interval_s)
        : null;
      const distanceUm = this.v.spatial
        ? distancePx.map((value) => value * this.doc.source.pixel_size_um)
        : null;
      const timeDisplay = roi.axes
        ? roi.axes.time.values
        : (timeS || frame);
      const distanceDisplay = roi.axes
        ? roi.axes.distance.values
        : (distanceUm || distancePx);
      return { frame, distancePx, timeS, distanceUm, timeDisplay, distanceDisplay };
    }

    // The open line's box plus a margin, widened to the canvas's shape and
    // kept inside the movie, in pixel-edge coordinates (pixel c spans c to
    // c + 1). The margin is a sixth of the box's longer side, at least 24 px
    // and the band's width; the zoom stops at 4 screen pixels per pixel.
    lineView(width, height) {
      const source = this.doc.source;
      const roi = this.currentRoi();
      const ys = roi.vertices_yx.map((p) => p[0]);
      const xs = roi.vertices_yx.map((p) => p[1]);
      let x = Math.min(...xs);
      let y = Math.min(...ys);
      let w = Math.max(...xs) - x + 1;
      let h = Math.max(...ys) - y + 1;
      const margin = Math.max(24, Math.max(w, h) / 6, roi.width_px || 0);
      x -= margin;
      y -= margin;
      w += 2 * margin;
      h += 2 * margin;
      const aspect = width / height;
      const grow = (size, want) => Math.max(size, want);
      const w2 = Math.min(source.width_px, grow(w, Math.max(h * aspect, width / 4)));
      const h2 = Math.min(source.height_px, grow(h, Math.max(w2 / aspect, height / 4)));
      x = Math.min(Math.max(x - (w2 - w) / 2, 0), source.width_px - w2);
      y = Math.min(Math.max(y - (h2 - h) / 2, 0), source.height_px - h2);
      return { x, y, w: w2, h: h2 };
    }

    // Fill as much of a side column as the recorded crop allows. Keep
    // square source pixels, the entire sampling line and a little context.
    // The rest of the source movie is only available as a still projection.
    movieColumnView(width, height, bounds) {
      const { vertices_yx, width_px } = this.currentRoi();
      const xs = vertices_yx.map((p) => p[1]);
      const ys = vertices_yx.map((p) => p[0]);
      const margin = Math.max(4, width_px / 2 + 2);
      const left = Math.max(bounds.x, Math.min(...xs) - margin);
      const right = Math.min(bounds.x + bounds.w, Math.max(...xs) + 1 + margin);
      const top = Math.max(bounds.y, Math.min(...ys) - margin);
      const bottom = Math.min(bounds.y + bounds.h, Math.max(...ys) + 1 + margin);
      const cover = Math.max(width / bounds.w, height / bounds.h);
      const scale = Math.min(cover, width / (right - left), height / (bottom - top));
      const w = Math.min(bounds.w, width / scale);
      const h = Math.min(bounds.h, height / scale);
      const x = Math.max(bounds.x, Math.min((left + right - w) / 2, bounds.x + bounds.w - w));
      const y = Math.max(bounds.y, Math.min((top + bottom - h) / 2, bounds.y + bounds.h - h));
      return { x, y, w, h };
    }

    drawProjection() {
      if (!this.projectionCanvas) return;
      const { ctx, width, height, dpr } = canvasSize(this.projectionCanvas);
      const source = this.doc.source;
      ctx.fillStyle = MATTE;
      ctx.fillRect(0, 0, width, height);
      const movie = this.currentDecoded().movie;
      const row = !this.pictureExport ? this.movieRow() : null;
      const clip = row !== null ? movie : null;
      const frame = clip ? this.sourceFrameForRow(row) : null;
      const strideNote = this.tool === 'pick' && !this.pictureExport && movie?.stride > 1;
      this.movieFrameLabel.hidden = frame === null;
      this.movieStrideLabel.hidden = !strideNote;
      this.movieCaption.hidden = frame === null && !strideNote;
      if (frame !== null) {
        this.movieFrameLabel.textContent = 'Frame ' + frame + this.movieTimeLabel(row);
      }
      if (strideNote) this.movieStrideLabel.textContent = movie.count + ' frames shown';
      this.projectionCanvas.setAttribute('aria-label', frame === null
        ? 'Source movie projection and selected sampling ROI'
        : 'Source movie frame ' + frame + ' and selected sampling ROI');
      if (frame === null) delete this.projectionCanvas.dataset.movieFrame;
      else this.projectionCanvas.dataset.movieFrame = String(frame);
      // The part of the movie on screen, in pixel-edge coordinates. A small
      // picture in a panel layout (the CSS sets --mk-zoom: line) shows the
      // line's box and a margin: the whole movie made the line a short arrow
      // on a mostly empty picture. Moving a line shows the whole movie, so a
      // point can go anywhere.
      const layout = getComputedStyle(this.projectionCanvas).getPropertyValue('--mk-zoom').trim();
      const view = clip ? (layout === 'column' ? this.movieColumnView(width, height, clip.view) : clip.view)
        : (!this.move && (layout === 'line' || layout === 'column')
        ? this.lineView(width, height)
        : { x: 0, y: 0, w: source.width_px, h: source.height_px });
      this.projectionCanvas.dataset.zoom = view.w < source.width_px || view.h < source.height_px ? 'line' : 'movie';
      const scale = Math.min(width / view.w, height / view.h);
      const drawW = source.width_px * scale;
      const drawH = source.height_px * scale;
      const side = (width - view.w * scale) / 2;
      const top = (height - view.h * scale) / 2;
      this.projectionPanel.style.setProperty('--mk-film-side', Math.max(0, side) + 'px');
      this.projectionPanel.style.setProperty('--mk-film-top', Math.max(0, top) + 'px');
      const x0 = side - view.x * scale;
      const y0 = top - view.y * scale;
      ctx.imageSmoothingEnabled = true;
      if (clip) {
        const sx = clip.width / clip.view.w;
        const sy = clip.height / clip.view.h;
        ctx.drawImage(this.movieFrameImage(clip),
          (view.x - clip.view.x) * sx, (view.y - clip.view.y) * sy, view.w * sx, view.h * sy,
          side, top, view.w * scale, view.h * scale);
      } else {
        ctx.drawImage(this.projectionImage, x0, y0, drawW, drawH);
      }
      this.projectionPlot = { x0, y0, drawW, drawH, scale, clip: clip ? view : null };
      // Source coordinates name pixel centres: the sampler interpolates with
      // integer [y, x] at the centre of a pixel. The image above spans pixel
      // edges, so coordinate c is drawn at (c + 0.5) pixels. Without the half
      // pixel the band was drawn up and left of the pixels it sampled, and the
      // readout reported 12.5 over the centre of pixel 12.
      const toX = (value) => x0 + (value + 0.5) * scale;
      const toY = (value) => y0 + (value + 0.5) * scale;

      const roi = this.currentRoi();
      const review = this.currentReview();
      const move = this.move && this.move.roiIndex === this.selected ? this.move : null;
      const points = this.displayedLinePoints();
      if (move?.isNew && points.length < 2) {
        if (points.length) {
          ctx.beginPath();
          ctx.arc(toX(points[0][1]), toY(points[0][0]), 6, 0, Math.PI * 2);
          ctx.fillStyle = OVERLAY_INK;
          ctx.fill();
        }
        return;
      }
      const trace = (target = ctx) => {
        target.beginPath();
        points.forEach((point, index) => {
          const x = toX(point[1]);
          const y = toY(point[0]);
          if (index === 0) target.moveTo(x, y);
          else target.lineTo(x, y);
        });
      };
      const lineInk = roi.mark_name ? '#ffffff' : OVERLAY_INK;

      // Every other line faint, with its letter at its start, so a reader sees
      // where each kymograph lies relative to this one. Clicking one opens it
      // (onProjectionClick).
      this.projectionOthers = [];
      // The open line's letter box, drawn last, is the first one others avoid.
      const placed = [];
      {
        ctx.font = sansFont('bold 14px');
        const w = Math.max(22, ctx.measureText(this.lineLetter(roi.id)).width + 10);
        const x = Math.min(Math.max(toX(points[0][1]), w / 2 + 1), width - w / 2 - 1);
        const y = Math.min(Math.max(toY(points[0][0]), 12), height - 12);
        placed.push([x - w / 2, y - 11, w, 22]);
      }
      ctx.save();
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      if (move && this.lineDraftChanged()) {
        // Where the line was, dashed like the other lines, under where it goes.
        const was = roi.vertices_yx.map((p) => [toX(p[1]), toY(p[0])]);
        ctx.beginPath();
        was.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
        ctx.setLineDash([5, 4]);
        ctx.strokeStyle = 'rgba(255,255,255,.8)';
        ctx.lineWidth = 1.5;
        ctx.stroke();
        ctx.setLineDash([]);
      }
      this.doc.rois.forEach((other, index) => {
        if (index === this.selected) return;
        const pts = other.vertices_yx.map((p) => [toX(p[1]), toY(p[0])]);
        this.projectionOthers.push({ index, pts });
        // Dashed over a dark rim: a white line alone vanished along the bright
        // processes these paths follow. Thinner than the open path and
        // without its band, so it never reads as the one being shown.
        for (const [style, lineWidth, dash] of [['rgba(0,0,0,.7)', 3.5, []], ['rgba(255,255,255,.8)', 1.5, [5, 4]]]) {
          ctx.beginPath();
          pts.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
          ctx.setLineDash(dash);
          ctx.strokeStyle = style;
          ctx.lineWidth = lineWidth;
          ctx.stroke();
        }
        ctx.setLineDash([]);
        // Each other line's letter at its start, as on the open one. Automatic
        // lines all start at the cell-body edge, so a letter that would cover
        // one already placed slides along its own line until it is clear.
        const text = this.lineLetter(other.id);
        ctx.font = sansFont('600 13px');
        const w = ctx.measureText(text).width + 8;
        const boxAt = ([px, py]) => [
          Math.min(Math.max(px - w / 2, 0), width - w),
          Math.min(Math.max(py - 9, 0), height - 18),
        ];
        const clear = ([bx, by]) => placed.every((r) => bx + w + 2 <= r[0] || r[0] + r[2] + 2 <= bx ||
          by + 18 + 2 <= r[1] || r[1] + r[3] + 2 <= by);
        let [bx, by] = boxAt(pts[0]);
        for (let i = 1, walked = 0; !clear([bx, by]) && i < pts.length && walked < 120; i++) {
          const step = Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
          for (let t = 4; t <= step && !clear([bx, by]); t += 4) {
            [bx, by] = boxAt([pts[i - 1][0] + (pts[i][0] - pts[i - 1][0]) * (t / step),
              pts[i - 1][1] + (pts[i][1] - pts[i - 1][1]) * (t / step)]);
          }
          walked += step;
        }
        placed.push([bx, by, w, 18]);
        ctx.fillStyle = 'rgba(0,0,0,.6)';
        ctx.fillRect(bx, by, w, 18);
        ctx.fillStyle = CANVAS_INK_2;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(text, bx + w / 2, by + 9.5);
      });
      ctx.restore();
      this.projectionCanvas.dataset.otherPaths = String(this.projectionOthers.length);

      // The two band edges mark the pixels combined across the ROI width, with
      // nothing painted between them. The centreline shows the arc-length
      // sampling path.
      if (!roi.mark_name || move) this.drawBandEdges(ctx, trace, roi.width_px * scale, width, height, dpr);
      ctx.save();
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      trace();
      ctx.strokeStyle = OVERLAY_RIM;
      ctx.lineWidth = 4;
      ctx.stroke();
      trace();
      ctx.strokeStyle = review.review_status === 'rejected' ? '#ff8178' : lineInk;
      ctx.lineWidth = 2;
      ctx.stroke();

      // The line's letter sits at its start and an arrowhead at its end, as in
      // the reply's overview picture: left to right on the kymograph.
      // An automatic line often ends on the image border, and the image fills
      // the canvas, so the badge is kept whole inside the canvas and a dot
      // marks the true start.
      {
        const letter = this.lineLetter(roi.id);
        const startX = toX(points[0][1]);
        const startY = toY(points[0][0]);
        ctx.font = sansFont('bold 14px');
        const w = Math.max(22, ctx.measureText(letter).width + 10);
        const h = 22;
        const x = Math.min(Math.max(startX, w / 2 + 1), width - w / 2 - 1);
        const y = Math.min(Math.max(startY, h / 2 + 1), height - h / 2 - 1);
        // While the line moves, its points take the letter's place.
        if (!move) {
          ctx.fillStyle = roi.mark_name ? 'rgba(0, 0, 0, 0.66)' : END_MARK_FILL;
          ctx.strokeStyle = END_MARK_INK;
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.rect(x - w / 2, y - h / 2, w, h);
          ctx.fill();
          if (!roi.mark_name) ctx.stroke();
          ctx.fillStyle = roi.mark_name ? lineInk : END_MARK_INK;
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.fillText(letter, x, y + .5);
          ctx.textBaseline = 'alphabetic';
          if (Math.hypot(x - startX, y - startY) > 4) {
            ctx.beginPath();
            ctx.arc(startX, startY, 3, 0, Math.PI * 2);
            ctx.fillStyle = END_MARK_INK;
            ctx.fill();
          }
        }
        // Arrowhead along the last stretch of the line, tip on its end.
        const pts = points.map((p) => [toX(p[1]), toY(p[0])]);
        const tip = pts[pts.length - 1];
        let k = pts.length - 2;
        while (k > 0 && Math.hypot(tip[0] - pts[k][0], tip[1] - pts[k][1]) < 12) k--;
        const from = pts[Math.max(0, k)];
        const run = Math.hypot(tip[0] - from[0], tip[1] - from[1]) || 1;
        const ux = (tip[0] - from[0]) / run;
        const uy = (tip[1] - from[1]) / run;
        const size = 13;
        for (const [style, grow] of [[OVERLAY_RIM, 2], [lineInk, 0]]) {
          const sz = size + grow;
          ctx.beginPath();
          ctx.moveTo(tip[0] + ux * grow, tip[1] + uy * grow);
          ctx.lineTo(tip[0] - ux * sz - uy * sz * .5, tip[1] - uy * sz + ux * sz * .5);
          ctx.lineTo(tip[0] - ux * sz + uy * sz * .5, tip[1] - uy * sz - ux * sz * .5);
          ctx.closePath();
          ctx.fillStyle = style;
          ctx.fill();
        }
        this.projectionArrows = [{ x: tip[0], y: tip[1], ux, uy }];
        this.projectionCanvas.dataset.arrowheads = '1';
        this.projectionCanvas.dataset.letter = letter;
      }

      // The moving line's points: a ring on each, the chosen one filled.
      if (move) {
        move.pts.forEach((p, i) => {
          const x = toX(p[1]);
          const y = toY(p[0]);
          ctx.beginPath();
          ctx.arc(x, y, 6, 0, Math.PI * 2);
          ctx.fillStyle = i === move.active ? OVERLAY_INK : 'rgba(0,0,0,.35)';
          ctx.fill();
          ctx.lineWidth = 4;
          ctx.strokeStyle = OVERLAY_RIM;
          ctx.stroke();
          ctx.lineWidth = 2;
          ctx.strokeStyle = OVERLAY_INK;
          ctx.stroke();
        });
      }

      if (this.projectionCursor) {
        ctx.strokeStyle = '#ffffff';
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.arc(
          toX(this.projectionCursor.x),
          toY(this.projectionCursor.y),
          4,
          0,
          Math.PI * 2,
        );
        ctx.stroke();
      }
      ctx.restore();
    }

    // The band's two edges, each 1 px of white over a dark rim, built by the
    // canvas stroker so a bent ROI gets true parallel curves. On a scratch
    // layer: a stroke as wide as the band, hollowed by a narrower one, gives
    // the white pair; the rim is drawn behind it and hollowed the same way.
    // The narrower strokes are skipped once they would be zero wide, because
    // a lineWidth of 0 is ignored and would leave the wider width in force.
    drawBandEdges(ctx, trace, bandWidth, width, height, dpr) {
      const layer = this.bandLayer || (this.bandLayer = document.createElement('canvas'));
      const pixelWidth = Math.round(width * dpr);
      const pixelHeight = Math.round(height * dpr);
      if (layer.width !== pixelWidth || layer.height !== pixelHeight) {
        layer.width = pixelWidth;
        layer.height = pixelHeight;
      }
      const g = layer.getContext('2d');
      g.setTransform(1, 0, 0, 1, 0, 0);
      g.globalCompositeOperation = 'source-over';
      g.clearRect(0, 0, pixelWidth, pixelHeight);
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.lineJoin = 'round';
      g.lineCap = 'butt';
      const stroke = (lineWidth, style, mode) => {
        if (!(lineWidth > 0)) return;
        g.globalCompositeOperation = mode;
        trace(g);
        g.strokeStyle = style;
        g.lineWidth = lineWidth;
        g.stroke();
      };
      stroke(bandWidth + 1, OVERLAY_INK, 'source-over');
      stroke(bandWidth - 1, '#000', 'destination-out');
      stroke(bandWidth + 4, OVERLAY_RIM, 'destination-over');
      stroke(bandWidth - 4, '#000', 'destination-out');
      g.globalCompositeOperation = 'source-over';
      ctx.drawImage(layer, 0, 0, width, height);
    }

    onProjectionPointer(event) {
      if (!this.projectionPlot) return;
      const move = this.move;
      if (move && move.dragging >= 0 && move.pointerId === event.pointerId) {
        if (move.dragOrigin) {
          if (Math.hypot(event.clientX - move.dragOrigin.x, event.clientY - move.dragOrigin.y) < 3) return;
          move.dragOrigin = null;
        }
        const pt = this.moveSourcePoint(event);
        if (move.firstDragPoint) {
          if (pt[0] === move.pts[0][0] && pt[1] === move.pts[0][1]) return;
          move.firstDragPoint = false;
          move.active = move.dragging = 1;
        }
        move.pts[move.dragging] = pt;
        this.renderMoveBox();
        this.drawProjection();
        return;
      }
      const rect = this.projectionCanvas.getBoundingClientRect();
      const xCanvas = event.clientX - rect.left;
      const yCanvas = event.clientY - rect.top;
      const { x0, y0, scale, clip } = this.projectionPlot;
      // Inverse of toX/toY in drawProjection: pixel centres are integers, and
      // the image covers -0.5 to size - 0.5.
      const x = (xCanvas - x0) / scale - 0.5;
      const y = (yCanvas - y0) / scale - 0.5;
      const { x: left, y: top, w: width, h: height } = clip ??
        { x: 0, y: 0, w: this.doc.source.width_px, h: this.doc.source.height_px };
      if (x < left - 0.5 || y < top - 0.5 || x > left + width - 0.5 || y > top + height - 0.5) {
        this.projectionCursor = null;
      } else {
        this.projectionCursor = { x, y };
      }
      this.renderProjectionReadout();
      this.drawProjection();
    }

    renderProjectionReadout() {
      if (!this.projectionCursor) {
        this.projectionReadout.textContent = '';
        return;
      }
      this.projectionReadout.replaceChildren(
        el('span', { text: 'movie x ' + this.projectionCursor.x.toFixed(1) + ', y ' + this.projectionCursor.y.toFixed(1) + ' px' }),
      );
    }

    applyRangePreset() {
      this.markKymoRead();
      const contrast = this.contrast[this.selected];
      if (!contrast || contrast.min === undefined) return;
      const preset = this.rangeSelect.value;
      contrast.preset = preset;
      if (preset === 'percentile') {
        contrast.lo = contrast.percentileLo;
        contrast.hi = contrast.percentileHi;
      } else if (preset === 'record') {
        contrast.lo = contrast.recordLo;
        contrast.hi = contrast.recordHi;
      } else if (preset === 'full') {
        contrast.lo = contrast.min;
        contrast.hi = contrast.max;
      } else {
        return;
      }
      if (!(contrast.hi > contrast.lo)) {
        contrast.lo = contrast.min;
        contrast.hi = contrast.max;
      }
      const span = contrast.max - contrast.min;
      this.blackInput.value = String(Math.round((contrast.lo - contrast.min) / span * 1000));
      this.whiteInput.value = String(Math.round((contrast.hi - contrast.min) / span * 1000));
      this.updateContrast();
    }

    updateContrast(fromUser) {
      if (fromUser) this.markKymoRead();
      const contrast = this.contrast[this.selected];
      if (!contrast || contrast.min === undefined) return;
      if (fromUser && document.activeElement !== this.invertInput) {
        contrast.preset = 'custom';
        this.rangeSelect.value = 'custom';
      }
      let loNorm = Number(this.blackInput.value) / 1000;
      let hiNorm = Number(this.whiteInput.value) / 1000;
      if (loNorm >= hiNorm) {
        if (document.activeElement === this.blackInput) {
          loNorm = Math.max(0, hiNorm - .001);
          this.blackInput.value = String(Math.round(loNorm * 1000));
        } else {
          hiNorm = Math.min(1, loNorm + .001);
          this.whiteInput.value = String(Math.round(hiNorm * 1000));
        }
      }
      contrast.lo = contrast.min + (contrast.max - contrast.min) * loNorm;
      contrast.hi = contrast.min + (contrast.max - contrast.min) * hiNorm;
      contrast.invert = this.invertInput.checked;
      // Three significant figures: a display setting, not a measurement, and
      // 22.221 carried two digits nobody can see on the image.
      this.blackValue.textContent = fmtSig(contrast.lo, 3);
      this.whiteValue.textContent = fmtSig(contrast.hi, 3);
      this.blackInput.setAttribute('aria-valuetext', this.blackValue.textContent);
      this.whiteInput.setAttribute('aria-valuetext', this.whiteValue.textContent);
      this.drawKymograph();
    }

    makeIntensityCanvas() {
      const decoded = this.currentDecoded();
      const contrast = this.contrast[this.selected];
      const cached = this.intensityCanvases[this.selected];
      if (cached && cached.lo === contrast.lo && cached.hi === contrast.hi &&
          cached.invert === contrast.invert) {
        return cached.canvas;
      }
      const buffer = document.createElement('canvas');
      buffer.width = decoded.cols;
      buffer.height = decoded.rows;
      const context = buffer.getContext('2d', { alpha: false });
      const image = context.createImageData(decoded.cols, decoded.rows);
      const span = contrast.hi - contrast.lo;
      for (let i = 0; i < decoded.intensity.length; i++) {
        let value = (decoded.intensity[i] - contrast.lo) / span;
        value = Math.max(0, Math.min(1, value));
        if (contrast.invert) value = 1 - value;
        const byte = Math.round(value * 255);
        const at = i * 4;
        image.data[at] = byte;
        image.data[at + 1] = byte;
        image.data[at + 2] = byte;
        image.data[at + 3] = 255;
      }
      context.putImageData(image, 0, 0);
      this.intensityCanvases[this.selected] = {
        lo: contrast.lo,
        hi: contrast.hi,
        invert: contrast.invert,
        canvas: buffer,
      };
      return buffer;
    }

    hasTimeAxis() {
      const decoded = this.currentDecoded();
      return !!decoded && decoded.rows > 1;
    }

    // Table order is the reviewer's index, so marks and rows carry the same
    // number even when several ROIs contributed measurements.
    savedMarks() {
      const roiId = this.currentRoi().id;
      return (this.measurementPresentationState().renderedByRoi.get(roiId) || [])
        .map(({ measurement, index }) => ({ measurement, number: index + 1 }));
    }

    // Keep the presentation bounded without hiding work created in this
    // browser session. Original records fill the remaining slots in document
    // order; if a session itself exceeds the cap, its newest authored rows win.
    measurementPresentationState() {
      const cached = this.measurementPresentation;
      if (cached && cached.source === this.measurements &&
          cached.length === this.measurements.length) return cached;

      const small = this.measurements.length <= MAX_RENDERED_MEASUREMENTS;
      const authored = [];
      let authoredCount = 0;
      const originals = [];
      const all = small ? [] : null;
      const roiCounts = new Map();
      const phasedByRoi = new Map();
      let recomputed = 0;
      let unclassified = 0;
      for (let index = 0; index < this.measurements.length; index++) {
        const measurement = this.measurements[index];
        const isBrowserCreated = measurement.browserCreated === true;
        const roiId = measurement.roi_id;
        roiCounts.set(roiId, (roiCounts.get(roiId) || 0) + 1);
        if (measurement.authoritative) recomputed++;
        if (measurement.classification === 'unclassified') {
          unclassified++;
        } else {
          phasedByRoi.set(
            roiId,
            (phasedByRoi.get(roiId) || 0) + 1,
          );
        }
        const needsEntry = small || isBrowserCreated ||
          originals.length < MAX_RENDERED_MEASUREMENTS;
        const entry = needsEntry ? { measurement, index, roiId } : null;
        if (all) all.push(entry);
        if (isBrowserCreated) {
          const slot = authoredCount % MAX_RENDERED_MEASUREMENTS;
          if (authored.length < MAX_RENDERED_MEASUREMENTS) {
            authored.push(entry);
          } else {
            authored[slot] = entry;
          }
          authoredCount++;
        } else if (originals.length < MAX_RENDERED_MEASUREMENTS) {
          originals.push(entry);
        }
      }
      let rendered = all;
      if (!small) {
        const start = authoredCount > MAX_RENDERED_MEASUREMENTS
          ? authoredCount % MAX_RENDERED_MEASUREMENTS
          : 0;
        const pinned = start ? authored.slice(start).concat(authored.slice(0, start)) : authored;
        const originalBudget = MAX_RENDERED_MEASUREMENTS - pinned.length;
        rendered = originals.slice(0, originalBudget).concat(pinned);
      }
      const renderedByRoi = new Map();
      for (const entry of rendered) {
        let entries = renderedByRoi.get(entry.roiId);
        if (!entries) {
          entries = [];
          renderedByRoi.set(entry.roiId, entries);
        }
        entries.push(entry);
      }
      this.measurementPresentation = {
        source: this.measurements,
        length: this.measurements.length,
        rendered,
        renderedByRoi,
        roiCounts,
        phasedByRoi,
        recomputed,
        unclassified,
      };
      return this.measurementPresentation;
    }

    invalidateMeasurementPresentation() {
      this.measurementPresentation = null;
    }

    renderedMeasurements() {
      return this.measurementPresentationState().rendered;
    }

    // A measurement's endpoints are expressed in its own ROI's distance and
    // frame axes, so only this ROI's segments can be drawn here. The rest are
    // still in the table and still in the export; the counts below let the
    // canvas and the table say so out loud, because a table with rows over an
    // unmarked image reads as a viewer that lost the marks.
    markScope() {
      const roiId = this.currentRoi().id;
      const presentation = this.measurementPresentationState();
      const shown = presentation.roiCounts.get(roiId) || 0;
      const renderedShown = presentation.renderedByRoi.get(roiId)?.length || 0;
      const rendered = presentation.rendered;
      const renderedTotal = rendered.length;
      return {
        shown,
        renderedShown,
        renderedTotal,
        elsewhere: this.measurements.length - shown,
        hidden: this.measurements.length - renderedTotal,
      };
    }

    roiLabel(roiId) {
      const roi = this.doc.rois.find((value) => value.id === roiId);
      return roi ? this.lineName(roi.id) : String(roiId);
    }

    markScopeSentence() {
      const { shown, renderedShown, renderedTotal, elsewhere, hidden } = this.markScope();
      if (!this.measurements.length) return '';
      const roiId = this.currentRoi().id;
      const label = this.lineName(this.currentRoi().id);
      const noun = this.pictureExport ? 'segment' : 'streak';
      const count = (value) => value.toLocaleString() + ' ' + noun + (value === 1 ? '' : 's');
      if (hidden) {
        return 'Rendering a bounded set of ' + count(renderedTotal) + ' of ' +
          count(this.measurements.length) + ', including newly added ' + noun + 's; exports retain all. ' +
          count(renderedShown) + ' of ' + count(shown) + ' on ' + label +
          ' are drawn in this bounded presentation.';
      }
      if (!elsewhere) return 'Showing all ' + count(shown) + ' on ' + label + '.';
      // Naming the ROI that holds them is the point: the reviewer needs to know
      // where to go, not just that something is missing from this plot.
      const others = new Set();
      for (const measurement of this.measurements) {
        if (measurement.roi_id !== roiId) others.add(measurement.roi_id);
      }
      const where = others.size === 1
        ? this.roiLabel([...others][0])
        : others.size + ' other ROIs';
      const here = shown === 0
        ? 'No ' + noun + ' is marked on ' + label + '.'
        : 'Showing ' + count(shown) + ' on ' + label + '.';
      return here + ' ' + count(elsewhere) + (elsewhere === 1 ? ' is' : ' are') +
        ' measured on ' + where + ' and cannot be drawn here; the table marks ' +
        (elsewhere === 1 ? 'it' : 'them') + ' not shown.';
    }

    drawKymograph() {
      if (!this.kymoCanvas || !this.currentDecoded()) return;
      const decoded = this.currentDecoded();
      const roi = this.currentRoi();
      const degenerate = !this.hasTimeAxis();
      this.updateKymoLabel();
      if (degenerate) {
        this.drawNoTimeAxis();
        this.renderMovieCursor();
        return;
      }
      this.kymoCanvas.style.height = '';
      const { ctx, width, height } = canvasSize(this.kymoCanvas);
      // Margins hold 13px tick labels and the two axis titles.
      const left = 68;
      const right = 16;
      const top = 16;
      const bottom = 48;
      const availW = Math.max(1, width - left - right);
      const availH = Math.max(1, height - top - bottom);
      ctx.fillStyle = MATTE;
      ctx.fillRect(0, 0, width, height);

      let plotW = availW;
      let plotH = availH;
      let plotLeft = left;
      let plotTop = top;
      // Sample spacing on screen. canvasPoint, dataPoint and the axis ticks put
      // row 0 on the top edge and the last row on the bottom edge, so samples
      // are (rows - 1) intervals apart, not rows.
      const view = this.viewSpan();
      const spanCols = Math.max(1, view.hi - view.lo);
      const spanRows = Math.max(1, decoded.rows - 1);
      if (this.aspect === 'square') {
        const scale = Math.min(availW / spanCols, availH / spanRows);
        plotW = Math.max(1, spanCols * scale);
        plotH = Math.max(1, spanRows * scale);
        plotLeft = left + (availW - plotW) / 2;
        plotTop = top + (availH - plotH) / 2;
      }
      this.kymoPlot = { left: plotLeft, top: plotTop, plotW, plotH };
      const image = this.makeIntensityCanvas();
      const cellW = plotW / spanCols;
      const cellH = plotH / spanRows;
      // Centre each raster cell on its sample coordinate so the pointer readout and
      // recorded endpoints agree with the image. Clip the outer half-cells.
      ctx.save();
      ctx.beginPath();
      ctx.rect(plotLeft, plotTop, plotW, plotH);
      ctx.clip();
      ctx.imageSmoothingEnabled = false;
      ctx.drawImage(
        image, view.lo, 0, view.hi - view.lo + 1, decoded.rows,
        plotLeft - cellW / 2, plotTop - cellH / 2, plotW + cellW, plotH + cellH,
      );
      ctx.restore();
      this.kymoCanvas.dataset.columns = view.lo + '-' + view.hi + ' of ' + decoded.cols;
      this.renderScaleReadout(cellW, cellH);

      ctx.strokeStyle = CANVAS_RULE;
      ctx.lineWidth = 1;
      ctx.strokeRect(plotLeft + .5, plotTop + .5, plotW - 1, plotH - 1);
      ctx.fillStyle = CANVAS_INK;
      ctx.font = sansFont('13px');
      ctx.textAlign = 'center';
      ctx.fillText(
        'distance from the line\u2019s start (' + this.distanceUnit(roi) + ')',
        left + availW / 2,
        height - 9,
      );
      ctx.save();
      const partialMovie = this.showsPartOfMovie(roi);
      ctx.translate(17, partialMovie ? height / 2 : top + availH / 2);
      ctx.rotate(-Math.PI / 2);
      const timeTitle = partialMovie ? 'time since the first frame shown' : 'time';
      ctx.fillText(timeTitle + ' (' + this.timeUnit(roi) + ', downward)', 0, 0);
      ctx.restore();

      const axes = this.axisValues(roi);
      this.drawAxisTicks(ctx, axes, CANVAS_INK_2);
      this.drawMarks(ctx);

      const cursorPoint = this.canvasPoint(this.cursor);
      ctx.strokeStyle = 'rgba(255,255,255,.8)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(cursorPoint.x - 5, cursorPoint.y);
      ctx.lineTo(cursorPoint.x + 5, cursorPoint.y);
      ctx.moveTo(cursorPoint.x, cursorPoint.y - 5);
      ctx.lineTo(cursorPoint.x, cursorPoint.y + 5);
      ctx.stroke();
      this.renderMovieCursor();
      if (!this.pictureExport) this.placeInset();
    }

    // The movie inset sits in the corner of the plot that covers the fewest
    // streaks (top right first on a tie; never bottom right, where host
    // notices sit). Its place goes to CSS as custom properties, so the
    // beside and enlarged arrangements, which set their own edges, win.
    placeInset() {
      const panel = this.projectionPanel;
      const plot = this.kymoPlot;
      if (!panel || !plot || !this.projectionCanvas) return;
      if (getComputedStyle(this.projectionCanvas).getPropertyValue('--mk-inset').trim() !== '1') return;
      const box = panel.getBoundingClientRect();
      const canvas = this.kymoCanvas.getBoundingClientRect();
      const gap = 8;
      const w = box.width + gap;
      const h = box.height + gap;
      const corners = [
        ['tr', plot.left + plot.plotW - w, plot.top],
        ['tl', plot.left, plot.top],
        ['bl', plot.left, plot.top + plot.plotH - h],
      ];
      const segments = this.autoSegmentsFor(this.currentRoi().id).filter((segment) => this.autoCounts(segment));
      const draft = this.activeDraft();
      const marks = this.savedMarks().map(({ measurement }) => measurement);
      const lines = [...segments, ...marks, ...(draft ? [draft] : [])]
        .map((streak) => [this.canvasPoint(streak.start), this.canvasPoint(streak.end)]);
      const right = plot.left + plot.plotW - w;
      const bottom = plot.top + plot.plotH - h;
      for (let y = plot.top + 20; y < bottom; y += 20) {
        corners.push(['tr', right, y], ['tl', plot.left, y]);
      }
      let best = corners[0];
      let bestCost = Infinity;
      for (const corner of corners) {
        const [, x, y] = corner;
        if (canvas.left + x >= innerWidth - 360 && canvas.top + y + gap >= innerHeight - 110) continue;
        // A covered rate label costs most; then each covered stretch of a streak.
        let cost = 0;
        for (const label of this.labelBoxes || []) {
          if (label.x < x + w && label.x + label.w > x && label.y < y + h && label.y + label.h > y) cost += 30;
        }
        for (const [a, b] of lines) {
          for (let i = 0; i <= 24; i++) {
            const px = a.x + (b.x - a.x) * i / 24;
            const py = a.y + (b.y - a.y) * i / 24;
            if (px >= x && px <= x + w && py >= y && py <= y + h) cost++;
          }
        }
        if (cost < bestCost) { bestCost = cost; best = corner; }
        if (!cost) break;
      }
      const [key, x, y] = best;
      panel.dataset.corner = key;
      panel.dataset.streakOverlap = String(bestCost);
      panel.style.setProperty('--mk-inset-top', Math.round(y + gap) + 'px');
      if (key === 'tr') {
        panel.style.setProperty('--mk-inset-right', Math.round(canvas.width - (x + w)) + 'px');
        panel.style.setProperty('--mk-inset-left', 'auto');
      } else {
        panel.style.setProperty('--mk-inset-right', 'auto');
        panel.style.setProperty('--mk-inset-left', Math.round(x + gap) + 'px');
      }
    }

    // Said under the image, where the eye is: the default stretches the grid to
    // the panel, and a stretched grid draws every slope at the wrong angle.
    renderScaleReadout(perSample, perFrame) {
      if (!this.scaleReadout) return;
      const stretch = perFrame / perSample;
      const square = Math.abs(stretch - 1) < .02;
      this.scaleReadout.dataset.stretched = String(!square);
      if (square) {
        this.scaleReadout.textContent = 'Square pixels: on-screen angles are true.';
        return;
      }
      const factor = stretch > 1 ? stretch : 1 / stretch;
      this.scaleReadout.replaceChildren(
        el('strong', {
          text: (stretch > 1 ? 'Stretched ' : 'Compressed ') + fmt(factor, 1) + '× vertically.',
        }),
        document.createTextNode(' Choose Square pixels for true angles.'),
      );
    }

    // One loaded frame has no time axis. A full-height smear of a single
    // intensity row would look like a kymograph that could be measured, so
    // the strip is drawn alone with the reason under it, wrapped to the
    // canvas width, and the canvas is as tall as that text needs.
    drawNoTimeAxis() {
      const decoded = this.currentDecoded();
      const canvas = this.kymoCanvas;
      const left = 16;
      const top = 16;
      const stripH = 26;
      const headFont = sansFont('bold 14px');
      const bodyFont = sansFont('13px');
      const cssWidth = Math.max(120, Math.round(canvas.getBoundingClientRect().width));
      const availW = Math.max(1, cssWidth - 2 * left);
      const measure = canvas.getContext('2d', { alpha: false });
      const wrap = (text, font) => {
        measure.font = font;
        const lines = [];
        let line = '';
        for (const word of text.split(' ')) {
          const next = line ? line + ' ' + word : word;
          if (line && measure.measureText(next).width > availW) {
            lines.push(line);
            line = word;
          } else {
            line = next;
          }
        }
        if (line) lines.push(line);
        return lines;
      };
      const head = wrap('No time axis: this movie has ' + decoded.rows + ' loaded frame.', headFont);
      const body = [
        'The strip above is the single sampled intensity row along the ROI, not a kymograph.',
        'A kymograph needs at least two frames, so no slope, duration, or rate can be measured here.',
        'Re-run mtrack kymograph on a time series to measure growth or shrinkage.',
      ].flatMap((text) => wrap(text, bodyFont));
      const headTop = top + stripH + 26;
      const bodyTop = headTop + (head.length - 1) * 20 + 22;
      const needed = bodyTop + (body.length - 1) * 18 + 20;
      canvas.style.height = Math.max(176, Math.ceil(needed)) + 'px';
      const { ctx, width, height } = canvasSize(canvas);
      ctx.fillStyle = MATTE;
      ctx.fillRect(0, 0, width, height);
      this.kymoPlot = { left, top, plotW: availW, plotH: stripH };
      const image = this.makeIntensityCanvas();
      ctx.imageSmoothingEnabled = false;
      ctx.drawImage(image, left, top, availW, stripH);
      ctx.strokeStyle = CANVAS_RULE;
      ctx.lineWidth = 1;
      ctx.strokeRect(left + .5, top + .5, availW - 1, stripH - 1);
      ctx.fillStyle = CANVAS_INK;
      ctx.textAlign = 'left';
      ctx.font = headFont;
      head.forEach((line, index) => ctx.fillText(line, left, headTop + index * 20));
      ctx.font = bodyFont;
      ctx.fillStyle = CANVAS_INK_2;
      body.forEach((line, index) => ctx.fillText(line, left, bodyTop + index * 18));
      this.scaleReadout.textContent = 'Single loaded frame: the vertical axis carries no time. ' +
        '1 distance sample = ' + fmt(availW / decoded.cols, 1) + ' screen px across.';
    }

    drawAxisTicks(ctx, axes, muted) {
      const plot = this.kymoPlot;
      // Tick labels hang from the plot rect, which the square-pixel mode
      // centres vertically, rather than from the bottom of the canvas.
      const labelY = plot.top + plot.plotH + 17;
      const view = this.viewSpan();
      const distance = axes.distanceDisplay.slice(view.lo, view.hi + 1);
      // Only the plot clock starts at the first row. Measurements use the
      // recorded axes and the frame map back to the original movie.
      const firstTime = axes.timeDisplay[0];
      const time = firstTime ? axes.timeDisplay.map((value) => value - firstTime) : axes.timeDisplay;
      const positionFor = (values, value, span, origin) =>
        origin + (inverseMonotonic(values, value) / Math.max(1, values.length - 1)) * span;
      const distanceTicks = tickValues(distance[0], distance[distance.length - 1], 5);
      const timeTicks = tickValues(time[0], time[time.length - 1], 6);
      const distanceDigits = this.v.spatial ? tickDigits(distanceTicks) : Math.min(1, tickDigits(distanceTicks));
      const timeDigits = this.v.temporal ? Math.min(1, tickDigits(timeTicks)) : tickDigits(timeTicks);

      // Faint gridlines only: the sampled intensities must stay readable.
      ctx.save();
      ctx.strokeStyle = 'rgba(255,255,255,.15)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (const value of distanceTicks) {
        const x = Math.round(positionFor(distance, value, plot.plotW, plot.left)) + .5;
        ctx.moveTo(x, plot.top + 1);
        ctx.lineTo(x, plot.top + plot.plotH - 1);
      }
      for (const value of timeTicks) {
        const y = Math.round(positionFor(time, value, plot.plotH, plot.top)) + .5;
        ctx.moveTo(plot.left + 1, y);
        ctx.lineTo(plot.left + plot.plotW - 1, y);
      }
      ctx.stroke();
      ctx.restore();

      // The bold first and last distances own the two ends of the axis; a
      // tick label that would touch either is left out.
      const startText = fmt(distance[0], 1);
      const endText = fmt(distance[distance.length - 1], 1);
      ctx.font = sansFont('bold 13px');
      const startEdge = plot.left + ctx.measureText(startText).width + 8;
      const endEdge = plot.left + plot.plotW - ctx.measureText(endText).width - 8;
      ctx.fillStyle = muted;
      ctx.strokeStyle = muted;
      ctx.font = sansFont('13px');
      ctx.lineWidth = 1;
      ctx.textAlign = 'center';
      for (const value of distanceTicks) {
        const x = positionFor(distance, value, plot.plotW, plot.left);
        ctx.beginPath();
        ctx.moveTo(Math.round(x) + .5, plot.top + plot.plotH);
        ctx.lineTo(Math.round(x) + .5, plot.top + plot.plotH + 4);
        ctx.stroke();
        const text = tickLabel(value, distanceDigits);
        const half = ctx.measureText(text).width / 2;
        if (x - half < startEdge || x + half > endEdge) continue;
        ctx.fillText(text, x, labelY);
      }
      ctx.textAlign = 'right';
      for (const value of timeTicks) {
        const y = positionFor(time, value, plot.plotH, plot.top);
        ctx.beginPath();
        ctx.moveTo(plot.left - 4, Math.round(y) + .5);
        ctx.lineTo(plot.left, Math.round(y) + .5);
        ctx.stroke();
        if (y - plot.top < 18 || plot.top + plot.plotH - y < 18) continue;
        ctx.fillText(tickLabel(value, timeDigits), plot.left - 7, y + 4.5);
      }

      // The two ends of the distance axis: the line's start (its letter on the
      // projection) on the left, its end (the arrowhead) on the right.
      ctx.fillStyle = END_MARK_INK;
      ctx.font = sansFont('bold 13px');
      ctx.textAlign = 'left';
      ctx.fillText(startText, plot.left, labelY);
      ctx.textAlign = 'right';
      ctx.fillText(endText, plot.left + plot.plotW, labelY);
      ctx.fillStyle = muted;
      ctx.font = sansFont('13px');
      ctx.textAlign = 'right';
      ctx.fillText(fmt(time[0], 1), plot.left - 7, plot.top + 10);
      ctx.fillText(fmt(time[time.length - 1], 1), plot.left - 7, plot.top + plot.plotH + 4);
    }

    // The draft is only real once the reviewer has defined it; the placeholder
    // endpoints must not put a line on the kymograph that nobody drew.
    activeDraft() {
      return this.endpointsAuthored ? this.draft : null;
    }

    // Every point the two overlay panels should try to keep off, sampled along
    // each drawn segment. A bounding box would be far too pessimistic here:
    // these marks are diagonal by construction, so a box around one covers most
    // of the plot and every corner scores the same.
    overlayObstacles(marks) {
      const points = [];
      const trace = (start, end) => {
        const a = this.canvasPoint(start);
        const b = this.canvasPoint(end);
        const steps = 32;
        for (let i = 0; i <= steps; i++) {
          points.push({
            x: a.x + (b.x - a.x) * (i / steps),
            y: a.y + (b.y - a.y) * (i / steps),
          });
        }
      };
      for (const mark of marks) {
        if (mark.measurement.id === this.editing) continue;
        trace(mark.measurement.start, mark.measurement.end);
      }
      const draft = this.activeDraft();
      if (draft) trace(draft.start, draft.end);
      return points;
    }

    // Place the panel in the corner with the least mark coverage. Use `prefer` to break
    // ties.
    overlayRect(width, height, prefer, taken, obstacles) {
      const plot = this.kymoPlot;
      const inset = 6;
      const right = plot.left + plot.plotW - width - inset;
      const bottom = plot.top + plot.plotH - height - inset;
      const corners = {
        'top-left': { x: plot.left + inset, y: plot.top + inset },
        'top-right': { x: right, y: plot.top + inset },
        'bottom-left': { x: plot.left + inset, y: bottom },
        'bottom-right': { x: right, y: bottom },
      };
      let best = null;
      for (const name of prefer) {
        const rect = { x: corners[name].x, y: corners[name].y, w: width, h: height };
        let cost = 0;
        // Padded: a mark that merely grazes the panel edge is still crowded by
        // it, and the number badge sits about 8px off the endpoint.
        const pad = 10;
        for (const point of obstacles) {
          if (point.x >= rect.x - pad && point.x <= rect.x + rect.w + pad &&
            point.y >= rect.y - pad && point.y <= rect.y + rect.h + pad) cost++;
        }
        // Two panels stacked on each other is worse than either on a mark, so
        // this outweighs any obstacle count rather than competing with it.
        for (const other of taken) {
          if (rect.x < other.x + other.w && other.x < rect.x + rect.w &&
            rect.y < other.y + other.h && other.y < rect.y + rect.h) cost += 10000;
        }
        // Strictly less than, so an unbeaten tie keeps the earlier preference.
        if (!best || cost < best.cost) best = { rect, cost };
        if (best.cost === 0) break;
      }
      taken.push(best.rect);
      return best.rect;
    }

    drawMarks(ctx) {
      this.streakEnds = 0;
      const plot = this.kymoPlot;
      const marks = this.savedMarks();
      const draft = this.activeDraft();
      const taken = [];
      const obstacles = this.overlayObstacles(marks);
      const clipPlot = () => {
        ctx.beginPath();
        ctx.rect(plot.left, plot.top, plot.plotW, plot.plotH);
        ctx.clip();
      };
      if (draft) {
        ctx.save();
        clipPlot();
        this.drawAutoSegments(ctx);
        ctx.restore();
        taken.push(...this.labelBoxes);
      }
      this.drawMarkLegend(ctx, marks, taken, obstacles);
      if (this.pictureExport) this.drawMarkScope(ctx, taken, obstacles);
      ctx.save();
      clipPlot();
      if (!draft) this.drawAutoSegments(ctx);
      // The draft goes underneath the saved marks while it is being authored.
      if (draft) {
        const a = this.canvasPoint(draft.start);
        const b = this.canvasPoint(draft.end);
        ctx.setLineDash([7, 3]);
        for (const [style, lineWidth] of [[OVERLAY_RIM, 4], [DRAFT_COLOR, 2]]) {
          ctx.strokeStyle = style;
          ctx.lineWidth = lineWidth;
          ctx.beginPath();
          ctx.moveTo(a.x, a.y);
          ctx.lineTo(b.x, b.y);
          ctx.stroke();
        }
        ctx.setLineDash([]);
        for (const point of [a, b]) {
          ctx.beginPath();
          ctx.arc(point.x, point.y, 4, 0, Math.PI * 2);
          ctx.fillStyle = DRAFT_COLOR;
          ctx.fill();
          ctx.strokeStyle = OVERLAY_RIM;
          ctx.lineWidth = 1.5;
          ctx.stroke();
        }
      }
      for (const mark of marks) {
        if (mark.measurement.id === this.editing) continue;
        if (this.pictureExport) this.drawMark(ctx, mark, this.hovered === mark.measurement.id);
        else this.drawHandStreak(ctx, mark.measurement);
        this.drawStreakEnd(ctx, this.canvasPoint(mark.measurement.start), this.canvasPoint(mark.measurement.end));
      }
      ctx.restore();
      // What a check (or an assistant) can read back: the streak ends drawn.
      this.kymoCanvas.dataset.streakEnds = String(this.streakEnds);
    }

    // The banner names the ROI these marks belong to. Off-ROI segments are
    // deliberately not drawn: their coordinates are in another ROI's axes, so
    // putting them on this canvas would place a line where no measurement was
    // taken — a worse answer than an empty plot with a caption.
    // Canvas text is invisible to a screen reader, so the banner's sentence
    // also goes on the label the reader does get. Set on every draw, including
    // the single-frame path, so a previous ROI's count cannot linger.
    updateKymoLabel() {
      const text = this.markScopeSentence();
      const label = 'Intensity kymograph, distance horizontally and time downward' +
        (text ? '. ' + text : '');
      if (this.kymoCanvas.getAttribute('aria-label') !== label) {
        this.kymoCanvas.setAttribute('aria-label', label);
      }
    }

    drawMarkScope(ctx, taken = [], obstacles = []) {
      const text = this.markScopeSentence();
      if (!text) return;
      const { elsewhere, hidden } = this.markScope();
      const plot = this.kymoPlot;
      ctx.save();
      ctx.font = sansFont('13px');
      ctx.textAlign = 'left';
      const maxW = Math.max(80, plot.plotW - 24);
      const lines = [];
      let line = '';
      for (const word of text.split(' ')) {
        const next = line ? line + ' ' + word : word;
        if (line && ctx.measureText(next).width > maxW) {
          lines.push(line);
          line = word;
        } else {
          line = next;
        }
      }
      if (line) lines.push(line);
      const rowH = 18;
      const width = Math.min(maxW, Math.max(...lines.map((l) => ctx.measureText(l).width))) + 20;
      const height = lines.length * rowH + 10;
      const { x, y } = this.overlayRect(
        width,
        height,
        ['bottom-left', 'bottom-right', 'top-left', 'top-right'],
        taken,
        obstacles,
      );
      ctx.fillStyle = CANVAS_PLATE;
      ctx.fillRect(x, y, width, height);
      ctx.fillStyle = elsewhere || hidden ? CANVAS_WARN : CANVAS_INK;
      lines.forEach((entry, index) => {
        ctx.fillText(entry, x + 10, y + 5 + index * rowH + 13);
      });
      ctx.restore();
    }

    drawHandStreak(ctx, measurement) {
      const a = this.canvasPoint(measurement.start);
      const b = this.canvasPoint(measurement.end);
      const picked = this.pickedDrawn === measurement.id;
      const hot = picked || this.hovered === measurement.id;
      const ink = '#e2e5ea';
      if (picked) this.drawPickBand(ctx, a, b);
      ctx.save();
      for (const [style, width] of [[OVERLAY_RIM, hot ? 6.5 : 5], [ink, hot ? 3.75 : 2.75]]) {
        ctx.strokeStyle = style;
        ctx.lineWidth = width;
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.stroke();
      }
      const rate = this.handRate(measurement);
      const text = fmtRate(rate.value, rate.unit) + ' ' + rate.unit;
      const plot = this.kymoPlot;
      const middle = (a.x + b.x) / 2;
      ctx.font = sansFont('600 13px');
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      const w = ctx.measureText(text).width + 8;
      const h = 18;
      const x = Math.max(plot.left, middle + 8 + w <= plot.left + plot.plotW ? middle + 8 : middle - 8 - w);
      const y = Math.max(plot.top, Math.min(plot.top + plot.plotH - h, (a.y + b.y - h) / 2));
      ctx.fillStyle = picked ? CANVAS_INK : CANVAS_PLATE;
      ctx.fillRect(x, y, w, h);
      ctx.fillStyle = picked ? MATTE : CANVAS_INK;
      ctx.fillText(text, x + 4, y + h / 2 + 0.5);
      this.labelBoxes.push({ x, y, w, h });
      ctx.restore();
    }

    // Keep the saved picture's established colours, endpoint marks and labels.
    drawMark(ctx, mark, highlighted) {
      const a = this.canvasPoint(mark.measurement.start);
      const b = this.canvasPoint(mark.measurement.end);
      // A drawn growth streak takes its direction's colour and dash, as an
      // automatic one does. Shrink, pause and unclassified keep their phase
      // colours: on a hand-marked lattice record the phase is the news.
      const style = this.drawnStyle(mark.measurement);
      const direction = style.direction;
      const moving = style.moving;
      const color = style.color;
      const line = () => {
        ctx.save();
        if (moving) ctx.setLineDash(DIRECTION_DASH[direction]);
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.stroke();
        ctx.restore();
      };
      const quiet = QUIET_CLASSIFICATIONS.has(mark.measurement.classification);
      ctx.save();
      ctx.lineCap = 'round';
      ctx.strokeStyle = 'rgba(8,10,9,.7)';
      ctx.lineWidth = highlighted ? (quiet ? 5 : 7) : (quiet ? 3 : 4.5);
      line();
      ctx.strokeStyle = color;
      ctx.lineWidth = highlighted ? (quiet ? 2.25 : 3.5) : (quiet ? 1.25 : 2);
      line();
      const radius = highlighted ? 4.5 : 3.5;
      for (const point of [a, b]) {
        ctx.beginPath();
        ctx.arc(point.x, point.y, quiet ? radius - 0.75 : radius, 0, Math.PI * 2);
        // Draw quiet-phase endpoints as unfilled rings with a dark under-stroke. The image
        // stays visible at the endpoint, and the under-stroke supports contrast across the
        // raster.
        if (quiet) {
          ctx.strokeStyle = 'rgba(8,10,9,.7)';
          ctx.lineWidth = 3;
          ctx.stroke();
          ctx.strokeStyle = color;
          ctx.lineWidth = 1.25;
          ctx.stroke();
        } else {
          ctx.fillStyle = color;
          ctx.fill();
          ctx.strokeStyle = 'rgba(8,10,9,.85)';
          ctx.lineWidth = 1;
          ctx.stroke();
        }
      }
      const label = String(mark.number);
      ctx.font = sansFont('bold 13px');
      const textW = ctx.measureText(label).width;
      const boxW = textW + 10;
      const boxH = 18;
      const boxX = a.x + 8 + boxW > this.kymoPlot.left + this.kymoPlot.plotW
        ? a.x - 8 - boxW
        : a.x + 8;
      const boxY = Math.min(
        this.kymoPlot.top + this.kymoPlot.plotH - boxH - 1,
        Math.max(this.kymoPlot.top + 1, a.y - boxH / 2),
      );
      ctx.fillStyle = END_MARK_FILL;
      ctx.fillRect(boxX, boxY, boxW, boxH);
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.strokeRect(boxX + .5, boxY + .5, boxW - 1, boxH - 1);
      ctx.fillStyle = color;
      ctx.textAlign = 'center';
      ctx.fillText(label, boxX + boxW / 2, boxY + 13.5);
      ctx.restore();
    }

    drawMarkLegend(ctx, marks, taken = [], obstacles = []) {
      const entries = [];
      for (const value of ['growth', 'shrink', 'pause', 'unclassified']) {
        if (this.pictureExport && marks.some((mark) => mark.measurement.classification === value)) {
          entries.push({
            color: CLASSIFICATION_COLORS[value],
            text: CLASSIFICATION_LABELS[value],
            // The swatch carries the weight the mark is actually drawn at, so
            // the legend cannot promise a heavier line than the plot shows.
            quiet: QUIET_CLASSIFICATIONS.has(value),
          });
        }
      }
      if (this.activeDraft()) {
        // The strip's rate again, here: host notices can cover the strip's
        // right end in a narrow panel.
        const rate = this.previewStats?.querySelector('.mk-preview-rate')?.textContent || '';
        entries.push({
          color: DRAFT_COLOR, text: rate ? 'Draft ' + rate + ', not added' : 'Draft (not added)', dashed: true,
        });
      }
      if (!entries.length) return;
      ctx.save();
      ctx.font = sansFont('13px');
      ctx.textAlign = 'left';
      const rowH = 18;
      const width = Math.max(...entries.map((entry) => ctx.measureText(entry.text).width)) + 46;
      const height = entries.length * rowH + 10;
      const { x, y } = this.overlayRect(
        width,
        height,
        this.pictureExport ? ['top-right', 'top-left', 'bottom-right', 'bottom-left']
          : ['top-left', 'top-right', 'bottom-left'],
        taken,
        obstacles,
      );
      ctx.fillStyle = CANVAS_PLATE;
      ctx.fillRect(x, y, width, height);
      entries.forEach((entry, index) => {
        const lineY = y + 5 + index * rowH + rowH / 2;
        ctx.strokeStyle = entry.color;
        ctx.lineWidth = entry.quiet ? 1.25 : 2.5;
        ctx.setLineDash(entry.dashed ? [4, 3] : []);
        ctx.beginPath();
        ctx.moveTo(x + 9, lineY);
        ctx.lineTo(x + 27, lineY);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = CANVAS_INK;
        ctx.fillText(entry.text, x + 33, lineY + 4.5);
      });
      ctx.restore();
    }

    // The columns drawn: the path's samples inside the movie. A path that
    // runs past the image edge reads zeros there, which drew as a black strip
    // that looked like data. End columns whose centre lies outside the image,
    // or that are zero in every frame, are left out of the picture.
    viewSpan() {
      const decoded = this.currentDecoded();
      const roi = this.currentRoi();
      this.viewSpans ||= new Map();
      const cached = this.viewSpans.get(roi.id);
      const key = roi.id + ':' + this.reviewVersion + ':' + this.measurements.length;
      if (cached && cached.key === key) return cached;
      const { height_px: h, width_px: w } = this.doc.source;
      const eps = 1e-6;
      const half = roi.width_px / 2 + 0.5;
      const cols = decoded.cols;
      // Past the edge: the sample centre lies outside the image, or it lies
      // within half a band of the edge and reads zero in every frame.
      const outside = (column) => {
        const point = roi.coords_yx[column];
        if (!point) return false;
        const [y, x] = point;
        if (y < -eps || y > h - 1 + eps || x < -eps || x > w - 1 + eps) return true;
        const nearEdge = y < half || y > h - 1 - half || x < half || x > w - 1 - half;
        if (!nearEdge) return false;
        for (let row = 0; row < decoded.rows; row++) {
          if (decoded.intensity[row * cols + column] !== 0) return false;
        }
        return true;
      };
      let lo = 0;
      let hi = cols - 1;
      while (lo < hi && outside(lo)) lo++;
      while (hi > lo && outside(hi)) hi--;
      // A stored streak is never cut off: the span widens to hold it.
      const marks = this.autoSegmentsFor(roi.id).map((segment) => [segment.start.column, segment.end.column])
        .concat(this.measurements.filter((measurement) => measurement.roi_id === roi.id)
          .map((measurement) => [measurement.start.column, measurement.end.column]));
      for (const [a, b] of marks) {
        lo = Math.max(0, Math.min(lo, Math.floor(Math.min(a, b))));
        hi = Math.min(cols - 1, Math.max(hi, Math.ceil(Math.max(a, b))));
      }
      if (hi - lo < 1) { lo = 0; hi = cols - 1; }
      const span = { lo, hi, cols, key };
      this.viewSpans.set(roi.id, span);
      return span;
    }

    canvasPoint(point) {
      const decoded = this.currentDecoded();
      const plot = this.kymoPlot;
      const view = this.viewSpan();
      return {
        x: plot.left + ((point.column - view.lo) / Math.max(1, view.hi - view.lo)) * plot.plotW,
        y: plot.top + (point.row / Math.max(1, decoded.rows - 1)) * plot.plotH,
      };
    }

    dataPoint(event) {
      if (!this.kymoPlot) return null;
      const rect = this.kymoCanvas.getBoundingClientRect();
      const x = event.clientX - rect.left;
      const y = event.clientY - rect.top;
      const plot = this.kymoPlot;
      const decoded = this.currentDecoded();
      const view = this.viewSpan();
      const column = Math.max(view.lo, Math.min(
        view.hi,
        view.lo + ((x - plot.left) / plot.plotW) * (view.hi - view.lo),
      ));
      // Fractional, and it must stay fractional. A row does two jobs, and only
      // one of them may be rounded:
      //
      //   * it indexes the intensity raster, where a fraction is meaningless
      //     and the readout rounds it — see rasterRow in renderKymoReadout;
      //   * it IS the time coordinate. The record stores the row, and
      //     kymograph.py derives the frame from it with
      //     np.interp(row, arange(rows), frames). That interpolation is there
      //     precisely because the format admits fractional rows.
      //
      // An earlier revision of this function rounded here, reasoning that no
      // image exists between frame 14 and frame 15. That is true of the raster
      // and false of the record: rounding threw the sub-frame part away before
      // Python ever saw the review, moving the published duration and slope,
      // and Python could not detect it because a whole number is a legal float.
      // Sub-frame precision that the reviewer did not intend is a DISPLAY
      // problem — fmtSig, and the one-frame floor in commitBlocked — not a
      // reason to quantise the measurement itself.
      const row = Math.max(0, Math.min(
        decoded.rows - 1,
        ((y - plot.top) / plot.plotH) * (decoded.rows - 1),
      ));
      return { row, column };
    }

    // Marks answer the pointer so a reviewer can pick one up again; the hover
    // state also drives the matching row highlight in the table.
    markAtEvent(event) {
      if (!this.kymoPlot || !this.hasTimeAxis()) return null;
      const rect = this.kymoCanvas.getBoundingClientRect();
      const point = { x: event.clientX - rect.left, y: event.clientY - rect.top };
      let best = null;
      let bestDistance = 8;
      for (const mark of this.savedMarks()) {
        if (mark.measurement.id === this.editing) continue;
        const distance = segmentDistance(
          point,
          this.canvasPoint(mark.measurement.start),
          this.canvasPoint(mark.measurement.end),
        );
        if (distance < bestDistance) {
          bestDistance = distance;
          best = mark.measurement;
        }
      }
      return best;
    }

    cancelKymoDrag(event) {
      if (!this.dragging) return false;
      if (event?.pointerId !== undefined && event.pointerId !== this.dragPointerId) {
        return false;
      }
      const pointerId = this.dragPointerId;
      const origin = this.dragOrigin;
      this.dragHandle = null;
      this.dragging = false;
      this.dragPointerId = null;
      this.dragOrigin = null;
      if (pointerId !== null) {
        try {
          this.kymoCanvas.releasePointerCapture?.(pointerId);
        } catch {
          // pointercancel/lostpointercapture commonly arrive after release.
        }
      }
      if (origin) {
        this.draft = origin.draft;
        this.endpointsAuthored = origin.endpointsAuthored;
        this.cursor = origin.cursor;
        this.exactEnds = origin.exactEnds;
        if (origin.inputs) {
          this.endpointInputs.forEach((input, index) => {
            input.value = origin.inputs[index];
            this.readEndpointInput(input);
          });
        } else {
          this.inputsFromDraft();
        }
        this.updateEditControls();
        this.renderPreview();
        this.renderKymoReadout();
        this.drawKymograph();
      }
      return true;
    }

    onKymoDown(event) {
      this.markKymoRead();
      if (event.button !== 0 || event.isPrimary === false || this.dragging) return;
      if (this.tool === 'pick') {
        const point = this.canPlayMovie() ? this.dataPoint(event) : null;
        if (point) this.seekMovieRow(point.row);
        const mark = this.markAtEvent(event);
        const segment = mark ? null : this.autoAtEvent(event);
        this.pickStreak(mark ? { drawn: mark.id } : segment ? { auto: segment.id } : null);
        return;
      }
      if (this.tool !== 'streak' || !this.canDrawStreak()) return;
      const handle = this.draftHandleAt(event);
      if (handle) {
        try {
          this.kymoCanvas.setPointerCapture?.(event.pointerId);
        } catch {
          // A synthetic pointer still gets the gesture.
        }
        this.dragOrigin = {
          draft: { start: { ...this.draft.start }, end: { ...this.draft.end } },
          endpointsAuthored: this.endpointsAuthored,
          cursor: { ...this.cursor },
          exactEnds: new Map(this.exactEnds),
          inputs: [
            this.startFrame.value,
            this.startDistance.value,
            this.endFrame.value,
            this.endDistance.value,
          ],
        };
        this.dragging = true;
        this.dragPointerId = event.pointerId;
        this.dragHandle = handle;
        this.endpointsAuthored = true;
        return;
      }
      const point = this.dataPoint(event);
      if (!point) return;
      try {
        this.kymoCanvas.setPointerCapture?.(event.pointerId);
      } catch {
        // A synthetic or already-cancelled pointer still gets a safe gesture.
      }
      this.dragOrigin = {
        draft: this.draft ? {
          start: { ...this.draft.start },
          end: { ...this.draft.end },
        } : null,
        endpointsAuthored: this.endpointsAuthored,
        cursor: { ...this.cursor },
        exactEnds: new Map(this.exactEnds),
        inputs: [
          this.startFrame.value,
          this.startDistance.value,
          this.endFrame.value,
          this.endDistance.value,
        ],
      };
      this.dragging = true;
      this.dragPointerId = event.pointerId;
      this.endpointsAuthored = true;
      this.cursor = point;
      this.draft = { start: { ...point }, end: { ...point } };
      this.inputsFromDraft();
      this.renderKymoReadout();
      this.renderPreview();
      this.updateEditControls();
      this.drawKymograph();
    }

    onKymoMove(event) {
      this.markKymoRead();
      if (this.dragging && event.pointerId !== this.dragPointerId) return;
      if (!this.dragging && event.isPrimary === false) return;
      const point = this.dataPoint(event);
      if (!point) return;
      const hoveredMeasurement = this.dragging ? null : this.markAtEvent(event);
      const hovered = hoveredMeasurement?.id ?? null;
      if (hovered !== this.hovered) {
        this.hovered = hovered;
        this.hoveredMeasurement = hoveredMeasurement;
        this.syncRowHighlight();
      }
      const hoveredAuto = this.dragging ? null : (this.autoAtEvent(event)?.id ?? null);
      if (hoveredAuto !== this.hoveredAuto) this.hoveredAuto = hoveredAuto;
      this.kymoCanvas.style.cursor = this.tool === 'streak' ? 'crosshair' : (hovered || hoveredAuto ? 'pointer' : '');
      this.cursor = point;
      this.kymoHover = true;
      if (this.dragging && this.draft) {
        const handle = this.dragHandle || 'end';
        const moved = { ...point };
        this.draft[handle] = moved;
        this.normalizeDraft();
        // normalizeDraft swaps the ends when the dragged one crosses the
        // other; the handle follows the point under the pointer.
        if (this.dragHandle && this.draft[handle] !== moved) {
          this.dragHandle = handle === 'start' ? 'end' : 'start';
        }
        this.inputsFromDraft();
        this.renderPreview();
      }
      this.renderKymoReadout();
      this.drawKymograph();
    }

    onKymoUp(event) {
      if (!this.dragging || event.pointerId !== this.dragPointerId) return;
      this.dragging = false;
      this.dragPointerId = null;
      this.dragOrigin = null;
      try {
        this.kymoCanvas.releasePointerCapture?.(event.pointerId);
      } catch {
        // Capture may have been released as the pointer ended.
      }
      const point = this.dataPoint(event);
      if (point && this.draft) this.draft[this.dragHandle || 'end'] = { ...point };
      this.dragHandle = null;
      this.normalizeDraft();
      this.inputsFromDraft();
      this.renderPreview();
      this.drawKymograph();
      this.placeDraftCard();
    }

    onKymoKey(event) {
      this.markKymoRead();
      if (this.onPlaybackKey(event)) return;
      if (event.key === 'Enter') {
        if (this.tool !== 'streak') return;
        if (!this.canDrawStreak()) {
          event.preventDefault();
          return;
        }
        if (!event.shiftKey && this.draft && this.draft.start.row !== this.draft.end.row) return;
      }
      const decoded = this.currentDecoded();
      const step = event.shiftKey ? 10 : 1;
      let handled = true;
      if (event.key === 'ArrowLeft') this.cursor.column -= step;
      else if (event.key === 'ArrowRight') this.cursor.column += step;
      else if (event.key === 'ArrowUp') this.cursor.row -= step;
      else if (event.key === 'ArrowDown') this.cursor.row += step;
      else if (event.key === 'Enter') {
        // A draft always exists, because the endpoint fields open on
        // placeholders and rebuild one. Only endpointsAuthored says whether a
        // reviewer put those numbers there, so the first Enter has to start a
        // segment at the cursor rather than extend the placeholder origin.
        if (!this.endpointsAuthored || !this.draft || event.shiftKey) {
          this.draft = { start: { ...this.cursor }, end: { ...this.cursor } };
        } else {
          this.draft.end = { ...this.cursor };
          this.normalizeDraft();
        }
        this.endpointsAuthored = true;
        this.inputsFromDraft();
        this.renderPreview();
        this.updateEditControls();
      } else {
        // Escape is deliberately not handled here. It is bound once on the app
        // root, which this canvas is inside, so the key works the same whether
        // focus is on the plot or in an endpoint field — and handling it in both
        // places would run the same discard twice.
        handled = false;
      }
      if (!handled) return;
      event.preventDefault();
      this.cursor.row = Math.max(0, Math.min(decoded.rows - 1, this.cursor.row));
      this.cursor.column = Math.max(this.viewSpan().lo, Math.min(this.viewSpan().hi, this.cursor.column));
      this.renderKymoReadout(true);
      this.drawKymograph();
    }

    // One key for "undo the thing I just did to the editor": an open edit backs
    // out to the saved row, an unwanted draft goes away. Returns whether it did
    // anything, so the root handler only swallows the key when it acted.
    escape() {
      if (this.closePopover(true) || this.closeExportMenu(true)) return true;
      if (this.closeRejectConfirm(true)) return true;
      if (!this.handoff.hidden) {
        this.closeHandoff();
        return true;
      }
      if (this.tool === 'line') {
        this.endMove();
        return true;
      }
      if (this.root.dataset.movie === 'big') {
        this.setMovieBig(false);
        this.kymoCanvas.focus({ preventScroll: true });
        return true;
      }
      if (this.linePrompt) {
        this.linePrompt = false;
        this.redrawAfterAccept = null;
        this.say('');
        return true;
      }
      if (this.editing !== null || this.endpointsAuthored || this.redrawing) {
        const cardFocused = this.draftBar.contains(document.activeElement);
        const wasRedrawing = !!this.redrawing;
        if (this.editing !== null) this.cancelEdit();
        else this.discardDraft();
        if (wasRedrawing) this.setTool('pick');
        if (cardFocused) this.kymoCanvas.focus({ preventScroll: true });
        return true;
      }
      if (this.drawerOpen) {
        this.closeDrawer();
        this.kymoCanvas.focus({ preventScroll: true });
        return true;
      }
      if (this.tool !== 'pick') {
        this.setTool('pick');
        return true;
      }
      if (this.pickedAuto || this.pickedDrawn) {
        this.pickStreak(null);
        return true;
      }
      return false;
    }

    normalizeDraft() {
      if (!this.draft) return;
      if (this.draft.end.row < this.draft.start.row) {
        const swap = this.draft.start;
        this.draft.start = this.draft.end;
        this.draft.end = swap;
      }
    }

    endpoint(point) {
      const roi = this.currentRoi();
      const axes = this.axisValues(roi);
      return {
        row: point.row,
        column: point.column,
        frame: interpolate(axes.frame, point.row),
        distance_px: interpolate(axes.distancePx, point.column),
      };
    }

    sourceFrame(loadedFrame) {
      return interpolate(this.doc.source.source_frame_indices, loadedFrame);
    }

    sourceInterval() {
      if (!this.v.temporal) return null;
      const { source_frame_indices: frames, frame_interval_s: interval } = this.doc.source;
      // Loading every nth frame multiplies the interval by n.
      return interval / (frames.length > 1 ? frames[1] - frames[0] : 1);
    }

    sourceTime(loadedFrame) {
      return this.v.temporal ? this.sourceFrame(loadedFrame) * this.sourceInterval() : null;
    }

    inputsFromDraft() {
      if (!this.draft) return;
      const start = this.endpoint(this.draft.start);
      const end = this.endpoint(this.draft.end);
      this.showExactEnd(this.startFrame, start.frame);
      this.showExactEnd(this.startDistance, start.distance_px);
      this.showExactEnd(this.endFrame, end.frame);
      this.showExactEnd(this.endDistance, end.distance_px);
    }

    showExactEnd(input, value) {
      const isFrame = input === this.startFrame || input === this.endFrame;
      input.value = fmt(value, isFrame ? 3 : 1);
      this.exactEnds.set(input, { displayed: input.value, value });
      this.setEndpointHint(input, '');
    }

    setEndpointHint(input, message) {
      const hint = this.endpointHints.get(input);
      hint.textContent = message;
      hint.hidden = !message;
      if (message) input.setAttribute('aria-invalid', 'true');
      else input.removeAttribute('aria-invalid');
    }

    readEndpointInput(input) {
      const raw = input.value;
      const exact = this.exactEnds.get(input);
      const value = exact?.displayed === raw ? exact.value : Number(raw);
      const min = Number(input.min);
      const max = Number(input.max);
      const outside = raw !== '' && (value < min || value > max);
      const unit = input === this.startFrame || input === this.endFrame ? ' frames' : ' px';
      this.setEndpointHint(input, outside
        ? 'Use ' + fmt(min, 1) + '–' + fmt(Math.floor(max * 10) / 10, 1) + unit + '.'
        : '');
      // Number('') is zero, but a cleared field is not a coordinate.
      return outside || raw === '' ? NaN : value;
    }

    draftFromInputs() {
      const roi = this.currentRoi();
      const axes = this.axisValues(roi);
      const values = this.endpointInputs.map((input) => this.readEndpointInput(input));
      if (!values.every(Number.isFinite)) {
        this.draft = null;
        this.renderPreview();
        this.drawKymograph();
        return;
      }
      this.draft = {
        start: {
          row: inverseMonotonic(axes.frame, values[0]),
          column: Math.max(0, Math.min(axes.distancePx.length - 1, values[1] / roi.step_px)),
        },
        end: {
          row: inverseMonotonic(axes.frame, values[2]),
          column: Math.max(0, Math.min(axes.distancePx.length - 1, values[3] / roi.step_px)),
        },
      };
      this.normalizeDraft();
      this.renderPreview();
      this.drawKymograph();
    }

    previewFor(spec) {
      const roi = this.doc.rois.find((value) => value.id === spec.roi_id);
      const review = this.reviews.get(spec.roi_id);
      const durationFrames = spec.end.frame - spec.start.frame;
      const displacementPx = spec.end.distance_px - spec.start.distance_px;
      const slope = durationFrames > 0 ? displacementPx / durationFrames : NaN;
      const sign = review.growth_direction === 'start_to_end'
        ? 1
        : review.growth_direction === 'end_to_start' ? -1 : null;
      const out = {
        duration_frames: durationFrames,
        displacement_px: displacementPx,
        slope_px_per_frame: slope,
      };
      if (this.v.temporal) {
        out.duration_s = durationFrames * this.doc.source.frame_interval_s;
      }
      if (this.v.spatial) {
        out.displacement_um = displacementPx * this.doc.source.pixel_size_um;
      }
      if (this.v.spatial && this.v.temporal) {
        out.rate_um_min = slope * this.doc.source.pixel_size_um * 60 /
          this.doc.source.frame_interval_s;
      } else if (this.v.spatial) {
        out.slope_um_per_frame = slope * this.doc.source.pixel_size_um;
      } else if (this.v.temporal) {
        out.rate_px_min = slope * 60 / this.doc.source.frame_interval_s;
      }
      if (sign !== null) {
        out.growth_axis_slope_px_per_frame = slope * sign;
        if (out.rate_um_min !== undefined) out.growth_axis_rate_um_min = out.rate_um_min * sign;
        else if (out.slope_um_per_frame !== undefined) {
          out.growth_axis_slope_um_per_frame = out.slope_um_per_frame * sign;
        } else if (out.rate_px_min !== undefined) {
          out.growth_axis_rate_px_min = out.rate_px_min * sign;
        } else {
          out.growth_axis_rate_px_per_frame = slope * sign;
        }
      }
      return out;
    }

    currentDraftSpec() {
      if (!this.draft) return null;
      const start = this.endpoint(this.draft.start);
      const end = this.endpoint(this.draft.end);
      return {
        id: '',
        roi_id: this.currentRoi().id,
        source: 'reviewer',
        classification: this.classSelect.value || 'unclassified',
        classification_note: this.classificationNote.value.trim(),
        start,
        end,
      };
    }

    // The stats row carries numbers; the note carries what to do about them.
    // Callers append to the note rather than to the whole block, so a follow-up
    // sentence cannot flatten the numbers into a string.
    setPreview(state, stats, note) {
      this.preview.dataset.state = state;
      // Named on the numbers themselves: a rate read off this box is not a
      // result until Python applies the exported review. The strip shows one
      // rate, the growth-axis one when the direction is set; every figure is
      // the tooltip and stays in the text for assistive technology.
      const rate = (label) => stats.find(([name, value]) => name === label && /\d/.test(value));
      const headline = rate('growth-axis rate') || rate('ROI rate');
      const all = stats.map(([label, value]) => label + ' ' + value).join(' · ');
      const before = this.previewStats.querySelector('.mk-preview-rate')?.textContent || '';
      this.previewStats.title = all;
      this.previewStats.replaceChildren(
        ...(stats.length
          ? [el('span', { class: 'mk-preview-kind', text: 'Preview' })]
          : []),
        ...(headline ? [el('strong', { class: 'mk-preview-rate', text: headline[1] })] : []),
        ...stats.map(([label, value]) =>
          el('span', { class: 'mk-sr-only' }, [el('b', { text: label + ' ' }), document.createTextNode(value + '; ')])),
      );
      this.previewNote.textContent = note;
      this.draftRate.textContent = !this.draftBar.hidden && headline ? 'Draft · ' + headline[1] : '';
      this.updateSteps();
      // The kymograph's draft label carries the rate too (drawMarkLegend).
      if ((headline ? headline[1] : '') !== before && this.activeDraft() && !this.drawingKymo) {
        this.drawingKymo = true;
        try { this.drawKymograph(); } finally { this.drawingKymo = false; }
      }
    }

    addPreviewNote(text) {
      if (!this.previewNote) return;
      this.previewNote.textContent = this.previewNote.textContent
        ? this.previewNote.textContent + ' ' + text
        : text;
    }

    // The reviewer has looked at this ROI's kymograph: Step 4 may tick.
    markKymoRead() {
      const id = this.currentRoi().id;
      if (this.kymoReadRois.has(id)) return;
      this.kymoReadRois.add(id);
      this.updateSteps();
    }

    // Replace the empty-state paragraph with the confirmation.
    replacePreviewNote(text) {
      if (!this.previewNote) return;
      this.previewNote.textContent = text;
      this.syncAddReason();
    }

    // Add says why it is off: the preview sentence is its description
    // (aria-describedby) and, while it is disabled, its tooltip. Chromium and
    // WebKit show a disabled button's title on hover.
    setAddBlocked(blocked) {
      this.addMeasurementButton.disabled = blocked;
      this.syncAddReason();
    }

    syncAddReason() {
      const button = this.addMeasurementButton;
      if (!button) return;
      const reason = (this.previewNote?.textContent || '').trim();
      if (button.disabled) {
        button.title = reason || 'Draw a segment on the kymograph first.';
      } else {
        button.removeAttribute('title');
      }
    }

    renderPreview() {
      this.syncDraftVisibility();
      this.renderPreviewState();
      this.placeDraftCard();
      this.syncPrimaryAction();
    }

    // Sets the preview text and whether Add is available. Every return path
    // goes back through renderPreview, which then moves the primary action.
    renderPreviewState() {
      const spec = this.currentDraftSpec();
      const review = this.currentReview();
      if (!this.hasTimeAxis()) {
        this.setPreview('blocked', [], 'One frame only. There is no time axis, so no speed.');
        this.setAddBlocked(true);
        return;
      }
      if (!this.endpointsAuthored) {
        // No rate is previewed here: nothing has been drawn or typed.
        this.setPreview('blocked', [], (review.review_status === 'accepted'
          ? ''
          : 'Accept the path first. ') + 'Drag on the kymograph to draw a streak.');
        this.setAddBlocked(true);
        return;
      }
      if (!spec) {
        this.setPreview('blocked', [], 'Fill all four endpoint fields, or drag on the kymograph.');
        this.setAddBlocked(true);
        return;
      }
      if (!(spec.end.frame > spec.start.frame)) {
        this.setPreview('blocked', [], 'Choose endpoints with different times.');
        this.setAddBlocked(true);
        return;
      }
      if (this.subFrameSpan(spec)) {
        this.setPreview('blocked', [], 'This segment spans less than one frame, so there is no ' +
          'second observation inside it and no rate can be measured from it. Both endpoints fall ' +
          'between the same pair of sampled frames. Extend it to span at least one frame.');
        this.setAddBlocked(true);
        return;
      }
      const p = this.previewFor(spec);
      const stats = [
        ['duration', framesLabel(p.duration_frames) +
          (p.duration_s !== undefined ? ' / ' + p.duration_s.toFixed(1) + ' s' : '')],
        ['displacement', p.displacement_px.toFixed(1) + ' px' +
          (p.displacement_um !== undefined ? ' / ' + fmtSig(p.displacement_um, 3) + ' µm' : '')],
        ['ROI slope', fmtSig(p.slope_px_per_frame, 3) + ' px/frame'],
      ];
      if (p.rate_um_min !== undefined) {
        stats.push(['ROI rate', fmtSig(p.rate_um_min, 3) + ' µm/min']);
      } else if (p.slope_um_per_frame !== undefined) {
        stats.push(['ROI rate', fmtSig(p.slope_um_per_frame, 3) + ' µm/frame']);
      } else if (p.rate_px_min !== undefined) {
        stats.push(['ROI rate', fmtSig(p.rate_px_min, 3) + ' px/min']);
      }
      if (review.growth_direction !== 'unknown') {
        const directed = p.growth_axis_rate_um_min ??
          p.growth_axis_slope_um_per_frame ??
          p.growth_axis_rate_px_min ??
          p.growth_axis_rate_px_per_frame;
        const unit = p.growth_axis_rate_um_min !== undefined ? 'µm/min'
          : p.growth_axis_slope_um_per_frame !== undefined ? 'µm/frame'
            : p.growth_axis_rate_px_min !== undefined ? 'px/min' : 'px/frame';
        stats.push(['growth-axis rate', fmtSig(directed, 3) + ' ' + unit]);
      } else {
        stats.push(['growth-axis rate', 'unavailable until direction is set']);
      }
      const directedSlope = p.growth_axis_slope_px_per_frame;
      const signConflict =
        (spec.classification === 'growth' && directedSlope <= 0) ||
        (spec.classification === 'shrink' && directedSlope >= 0);
      const missingPauseNote = spec.classification === 'pause' && !spec.classification_note;
      const blocked = review.review_status !== 'accepted' ||
        this.integrity !== 'verified' ||
        missingPauseNote ||
        signConflict;
      const notes = [];
      if (review.review_status !== 'accepted') {
        notes.push('Accept the path first.');
      }
      if (this.integrity === 'checking') {
        notes.push('Wait for the file check.');
      } else if (this.integrity === 'failed') {
        notes.push('File digests do not match, so nothing can be added or exported.');
      }
      if (missingPauseNote) {
        notes.push('Record the pause criterion in the phase note.');
      }
      if (signConflict) {
        notes.push('The phase conflicts with the growth-axis slope. Change the direction, ' +
          'endpoints, or phase before adding it.');
      } else if (spec.classification === 'pause') {
        notes.push('Check the measured rate against the pause criterion you recorded.');
      }
      this.setPreview(blocked ? 'blocked' : 'ready', stats, notes.join(' '));
      this.setAddBlocked(blocked);
    }

    renderKymoReadout(announceCursor = false) {
      const decoded = this.currentDecoded();
      const roi = this.currentRoi();
      const point = {
        row: Math.max(0, Math.min(decoded.rows - 1, this.cursor.row)),
        column: Math.max(0, Math.min(decoded.cols - 1, this.cursor.column)),
      };
      const endpoint = this.endpoint(point);
      // rasterRow, not row. This is the one use of a row that may be rounded:
      // it picks a cell out of the intensity array, and there is no cell at
      // 14.024. The same number is also the time coordinate — that use is
      // point.row, which stays fractional and reaches the record and Python
      // unquantised. Keeping the two under one name is how rounding for this
      // line once ended up moving a published growth rate.
      const rasterRow = Math.round(point.row);
      const column = Math.round(point.column);
      const intensity = decoded.intensity[rasterRow * decoded.cols + column];
      const sourceFrame = this.sourceFrame(endpoint.frame);
      const parts = [
        ['frame', fmt(sourceFrame, 3)],
      ];
      if (this.v.temporal) {
        parts.push(['time', fmt(this.sourceTime(endpoint.frame), 1) + ' s']);
      }
      parts.push(['distance', fmt(endpoint.distance_px, 1) + ' px']);
      if (this.v.spatial) {
        parts.push([
          'distance',
          fmt(endpoint.distance_px * this.doc.source.pixel_size_um, 3) + ' µm',
        ]);
      }
      parts.push(['intensity', fmtSig(intensity, 4)]);
      // The status line: time, distance and intensity at one decimal, while
      // the pointer or the keyboard cursor is on the kymograph.
      if (this.statusCursor && (this.kymoHover || announceCursor)) {
        const time = this.v.temporal
          ? this.sourceTime(endpoint.frame).toFixed(1) + ' s'
          : 'frame ' + Number(sourceFrame).toFixed(1);
        const distance = this.v.spatial
          ? (endpoint.distance_px * this.doc.source.pixel_size_um).toFixed(1) + ' µm'
          : endpoint.distance_px.toFixed(1) + ' px';
        this.statusCursor.textContent = time + ' · ' + distance + ' · intensity ' + Number(intensity).toFixed(1);
      }
      this.kymoReadout.replaceChildren(...parts.map(([label, value]) =>
        el('span', {}, [el('strong', { text: label + ' ' }), document.createTextNode(value)])));
      if (announceCursor && this.kymoCursorStatus) {
        this.kymoCursorStatus.textContent = 'Kymograph cursor for ' + this.lineName(roi.id) +
          ': loaded frame ' + fmt(endpoint.frame, 2) + ', source-file frame ' +
          fmt(sourceFrame, 2) + ', distance ' + fmt(endpoint.distance_px, 1) +
          ' pixels, intensity ' + fmt(intensity, 3) + '.';
      }
    }

    // A segment shorter than the sampling period, in rows. Rows index the
    // sampled frames, so a span under 1.0 lies between one adjacent pair of
    // them: there is no second observation inside it, and dividing a
    // displacement by that duration claims to resolve motion faster than the
    // acquisition can see. Measured on the EB3 demo, a three-pixel drag
    // produced "0.246 frames" and a rate of 146 µm/min — an order of magnitude
    // above any microtubule — purely from the denominator.
    //
    // Blocked at commit rather than fixed by rounding the row: rounding would
    // silently move the endpoints the reviewer chose, and those endpoints have
    // to reach Python unquantised (see dataPoint).
    subFrameSpan(spec) {
      if (!spec || !this.hasTimeAxis()) return false;
      return spec.end.row - spec.start.row < 1;
    }

    commitBlocked(spec) {
      if (this.integrity !== 'verified') return true;
      // A measurement the reviewer never drew is not a measurement.
      if (!this.endpointsAuthored) return true;
      if (!spec || !(spec.end.frame > spec.start.frame)) return true;
      if (this.subFrameSpan(spec)) return true;
      const review = this.reviews.get(spec.roi_id);
      if (!review || review.review_status !== 'accepted') return true;
      if (spec.classification === 'pause' && !spec.classification_note) return true;
      if (spec.classification === 'growth' || spec.classification === 'shrink') {
        const slope = this.previewFor(spec).growth_axis_slope_px_per_frame;
        if (slope === undefined) return true;
        if (spec.classification === 'growth' ? slope <= 0 : slope >= 0) return true;
      }
      return false;
    }

    commitMeasurement() {
      const spec = this.currentDraftSpec();
      if (this.commitBlocked(spec)) {
        this.renderPreview();
        return;
      }
      if (this.editing !== null) {
        const target = this.measurements.find((value) => value.id === this.editing);
        if (!target) {
          this.cancelEdit();
          return;
        }
        const previous = { ...target };
        const wasAuthoritative = !!target.authoritative;
        target.classification = spec.classification;
        target.classification_note = spec.classification_note;
        target.start = spec.start;
        target.end = spec.end;
        // Render edited endpoints as a browser preview because their measurements differ
        // from the Python result.
        target.authoritative = null;
        const updated = { ...target };
        this.recordChange('edit streak', () => Object.assign(target, previous), () => Object.assign(target, updated));
        this.invalidateMeasurementPresentation();
        const number = this.measurements.indexOf(target) + 1;
        this.editing = null;
        this.discardDraft();
        this.renderTable();
        this.renderPreview();
        this.addPreviewNote('Streak ' + number + ' updated' + (wasAuthoritative
          ? '. Apply the exported review to save the new rate.'
          : '.'));
        this.syncAddReason();
        this.drawKymograph();
        this.markReviewDirty();
        return;
      }
      // The counter never rewinds: an id can still be held by history.
      let id;
      do {
        id = 'measurement-' + this.nextMeasurement++;
      } while (this.heldMeasurementIds.has(id) || this.measurements.some((measurement) => measurement.id === id));
      spec.id = id;
      spec.authoritative = null;
      spec.browserCreated = true;
      const index = this.measurements.length;
      const original = this.redrawing;
      const originalStatus = original && this.autoStatusOf(original);
      const redo = () => {
        if (original) this.autoStatus.set(original.id, 'rejected');
        this.measurements.splice(index, 0, spec);
      };
      const undo = () => {
        this.measurements.splice(index, 1);
        if (original) this.autoStatus.set(original.id, originalStatus);
      };
      redo();
      this.recordChange(original ? 'redraw streak' : 'add streak', undo, redo);
      this.redrawing = null;
      this.syncToolHint();
      // Clear the draft after committing a measurement so a second click cannot add the
      // same segment again.
      this.draft = null;
      this.endpointsAuthored = false;
      this.resetEndpointFields();
      this.classSelect.value = 'unclassified';
      this.updateEditControls();
      this.invalidateMeasurementPresentation();
      this.renderTable();
      if (original) this.renderRoiList();
      this.renderPreview();
      this.say('Streak ' + this.measurements.length + ' added');
      this.replacePreviewNote('Streak ' + this.measurements.length +
        ' added. Draw or type new endpoints to add another.');
      this.drawKymograph();
      this.markReviewDirty();
    }

    beginEdit(measurement, focusEditor = false) {
      if (this.integrity !== 'verified') return;
      const index = this.doc.rois.findIndex((roi) => roi.id === measurement.roi_id);
      if (index < 0) return;
      if (index !== this.selected) this.selectRoi(index);
      this.setTool('streak');
      if (this.redrawing) this.discardDraft();
      this.editing = measurement.id;
      this.hovered = null;
      this.hoveredMeasurement = null;
      this.draft = {
        start: { row: measurement.start.row, column: measurement.start.column },
        end: { row: measurement.end.row, column: measurement.end.column },
      };
      this.inputsFromDraft();
      this.classSelect.value = measurement.classification;
      if (this.classSelect.value !== measurement.classification) {
        this.classSelect.value = 'unclassified';
      }
      this.classificationNote.value = measurement.classification_note || '';
      this.endpointsAuthored = true;
      this.updateEditControls();
      this.renderTable();
      this.renderPreview();
      this.drawKymograph();
      // Keyboard activation rebuilds (and therefore removes) the focused row.
      // Move the reading cursor to the first endpoint instead of letting focus
      // collapse to <body>, where the user gets no indication that editing
      // opened or how to proceed.
      if (focusEditor) this.classificationNote.focus({ preventScroll: true });
    }

    cancelEdit() {
      if (this.editing === null) return;
      this.editing = null;
      this.discardDraft();
      this.renderTable();
    }

    // The card under the image and the typed ends apply to a streak being
    // drawn or edited; with none, they are hidden.
    syncDraftVisibility() {
      if (!this.draftBar) return;
      const wasHidden = this.draftBar.hidden;
      this.draftBar.hidden = !this.endpointsAuthored || this.tool === 'line';
      if (wasHidden && !this.draftBar.hidden) this.draftCardPositioned = false;
      this.streakBar.hidden = !!this.redrawing || !this.streakName.textContent || !this.draftBar.hidden || this.tool === 'line';
      this.syncLineChip();
    }

    // Anchor once per draft so changing its phase, note, or ends keeps the
    // buttons in place. Put the card across from the stroke and above the
    // area the host can cover at the bottom right.
    placeDraftCard() {
      if (!this.stage || this.draftBar.hidden || this.dragging || !this.kymoPlot) return;
      const stage = this.stage.getBoundingClientRect();
      const canvas = this.kymoCanvas.getBoundingClientRect();
      const start = this.draft ? this.canvasPoint(this.draft.start) : null;
      const end = this.draft ? this.canvasPoint(this.draft.end) : null;
      const width = this.draftBar.offsetWidth;
      const height = this.draftBar.offsetHeight;
      const maxX = Math.max(8, stage.width - width - 8);
      const maxY = Math.max(8, Math.min(stage.height, innerHeight - stage.top - 110) - height - 8);
      if (!this.draftCardPositioned) {
        const left = start && Math.min(start.x, end.x) + canvas.left - stage.left;
        const right = start && Math.max(start.x, end.x) + canvas.left - stage.left;
        this.draftCardX = !start ? 8 : left - 12 - width >= 8 ? left - 12 - width : right + 12;
        this.draftCardY = start ? (start.y + end.y) / 2 + canvas.top - stage.top - height / 2 : 8;
        if (this.draftCardX > maxX) {
          this.draftCardX = Math.max(8, left);
          const above = Math.min(start.y, end.y) + canvas.top - stage.top - height - 12;
          const below = Math.max(start.y, end.y) + canvas.top - stage.top + 12;
          this.draftCardY = above >= 8 ? above : below <= maxY ? below : maxY;
        }
        this.draftCardPositioned = true;
      }
      this.draftBar.style.left = Math.max(8, Math.min(maxX, this.draftCardX)) + 'px';
      this.draftBar.style.top = Math.max(8, Math.min(maxY, this.draftCardY)) + 'px';
    }

    updateEditControls() {
      this.syncDraftVisibility();
      const editing = this.editing === null
        ? null
        : this.measurements.find((value) => value.id === this.editing);
      if (!editing) this.editing = null;
      this.addMeasurementButton.textContent = editing ? 'Save streak' : 'Add streak';
      this.addMeasurementButton.setAttribute(
        'aria-label',
        editing ? 'Save changes to the streak being edited' : 'Add streak',
      );
      // Use one Cancel button for a new draft or an edit to a saved row.
      const draft = !editing && this.endpointsAuthored;
      this.cancelEditButton.hidden = !editing && !draft;
      const cancelLabel = editing
        ? 'Cancel this edit and leave the saved segment unchanged'
        : 'Discard the drawn segment without adding it (Escape)';
      this.cancelEditButton.setAttribute('aria-label', cancelLabel);
      this.cancelEditButton.title = cancelLabel;
      if (!editing) {
        this.editNotice.hidden = true;
        this.editNotice.textContent = '';
        return;
      }
      const number = this.measurements.indexOf(editing) + 1;
      this.editNotice.textContent = 'Editing drawn streak ' + number + '.';
      this.editNotice.hidden = false;
    }

    syncRowHighlight() {
      for (const [id, row] of this.rowNodes) {
        row.classList.toggle('is-marked', id === this.hovered);
      }
      this.syncMarkTarget();
    }

    updateKymoNotice() {
      if (!this.kymoNotice) return;
      if (this.hasTimeAxis()) {
        this.kymoNotice.hidden = true;
        this.kymoNotice.textContent = '';
        this.aspectSelect.disabled = false;
        return;
      }
      this.aspectSelect.disabled = true;
      this.kymoNotice.textContent = 'One frame. No time axis or rate.';
      this.kymoNotice.title = 'A single loaded frame means no time axis: no slope, ' +
        'duration, or rate can be measured. A kymograph needs at least two frames.';
      this.kymoNotice.hidden = false;
    }

    setReviewStatus(status, confirmed = false) {
      if (this.integrity !== 'verified' || this.lineDraftChanged()) return;
      const review = this.currentReview();
      const previousStatus = review.review_status;
      const roiId = this.currentRoi().id;
      const removed = [];
      this.closeRejectConfirm();
      if (status === 'rejected') {
        this.measurements.forEach((measurement, index) => {
          if (measurement.roi_id === roiId) removed.push({ measurement, index });
        });
        if (removed.length && !confirmed) {
          const count = removed.length;
          const streaks = count + (count === 1 ? ' streak' : ' streaks');
          this.rejectConfirmText.textContent = 'Rejecting removes this line’s ' + streaks + '. You can undo this.';
          this.rejectConfirmButton.textContent = 'Reject and remove ' + streaks;
          this.openDrawer('lines');
          this.rejectConfirm.hidden = false;
          this.rejectKeepButton.focus();
          return;
        }
      }
      const redo = () => {
        review.review_status = status;
        if (removed.length) this.measurements = this.measurements.filter((measurement) => measurement.roi_id !== roiId);
      };
      const undo = () => {
        review.review_status = previousStatus;
        if (!removed.length) return;
        const kept = this.measurements;
        const restored = new Array(kept.length + removed.length);
        let keptIndex = 0;
        let removedIndex = 0;
        for (let index = 0; index < restored.length; index++) {
          if (removed[removedIndex]?.index === index) restored[index] = removed[removedIndex++].measurement;
          else restored[index] = kept[keptIndex++];
        }
        this.measurements = restored;
      };
      for (const { measurement } of removed) this.heldMeasurementIds.add(measurement.id);
      redo();
      if (previousStatus !== status || removed.length) this.recordChange('line decision', undo, redo);
      const redraw = this.redrawAfterAccept;
      this.redrawAfterAccept = null;
      this.linePrompt = false;
      if (status === 'rejected') {
        this.cancelEdit();
        this.discardDraft();
      }
      this.say('');
      this.syncTools();
      this.updateEditControls();
      this.renderRoiList();
      this.renderProvenance();
      this.renderDecisionState();
      this.renderTable();
      this.renderPreview();
      // The centreline on the projection is drawn red for a rejected ROI.
      this.drawProjection();
      this.drawKymograph();
      if (previousStatus !== status || removed.length) this.markReviewDirty();
      if (status === 'accepted' && redraw) this.redrawAuto(redraw);
      // The confirm button that had focus is now hidden.
      if (confirmed) this.rejectButton.focus();
    }

    measurementDisplay(measurement) {
      if (measurement.authoritative) {
        const authoritative = measurement.authoritative;
        return {
          preview: {
            duration_frames: authoritative.elapsed_frames,
            duration_s: authoritative.duration_s,
            displacement_px: authoritative.distance_px,
            displacement_um: authoritative.distance_um,
            slope_px_per_frame: authoritative.slope_px_per_frame,
          },
          rate: authoritative.rate,
          growthRate: authoritative.growth_axis_rate,
          state: 'Stored',
        };
      }
      const preview = this.previewFor(measurement);
      let rate;
      let growthRate = null;
      if (preview.rate_um_min !== undefined) {
        rate = { value: preview.rate_um_min, unit: 'µm/min' };
        if (preview.growth_axis_rate_um_min !== undefined) {
          growthRate = { value: preview.growth_axis_rate_um_min, unit: 'µm/min' };
        }
      } else if (preview.slope_um_per_frame !== undefined) {
        rate = { value: preview.slope_um_per_frame, unit: 'µm/frame' };
        if (preview.growth_axis_slope_um_per_frame !== undefined) {
          growthRate = { value: preview.growth_axis_slope_um_per_frame, unit: 'µm/frame' };
        }
      } else if (preview.rate_px_min !== undefined) {
        rate = { value: preview.rate_px_min, unit: 'px/min' };
        if (preview.growth_axis_rate_px_min !== undefined) {
          growthRate = { value: preview.growth_axis_rate_px_min, unit: 'px/min' };
        }
      } else {
        rate = { value: preview.slope_px_per_frame, unit: 'px/frame' };
        if (preview.growth_axis_rate_px_per_frame !== undefined) {
          growthRate = { value: preview.growth_axis_rate_px_per_frame, unit: 'px/frame' };
        }
      }
      return { preview, rate, growthRate, state: 'New' };
    }

    // Counted from state rather than asserted: an export with no segment is a
    // record of ROI decisions, and the summary says so instead of reading as a
    // finished measurement.
    renderTableSummary() {
      if (!this.tableSummary) return;
      const segments = this.measurements.length;
      const accepted = this.doc.rois.filter(
        (roi) => this.reviews.get(roi.id).review_status === 'accepted',
      ).length;
      if (!segments) {
        // The empty state under it says "No drawn streaks"; this line does not repeat it.
        this.tableSummary.textContent = accepted + ' of ' + this.doc.rois.length + ' lines accepted.';
        return;
      }
      const presentation = this.measurementPresentationState();
      const roisWithSegments = presentation.roiCounts.size;
      const recomputed = presentation.recomputed;
      const unclassified = presentation.unclassified;
      this.tableSummary.textContent = segments +
        (segments === 1 ? ' drawn streak on ' : ' drawn streaks on ') + roisWithSegments +
        (roisWithSegments === 1 ? ' path' : ' paths') + ' · ' + recomputed +
        ' stored, ' + (segments - recomputed) + ' new · ' +
        unclassified + ' without a phase.' +
        (segments > MAX_RENDERED_MEASUREMENTS
          ? ' A bounded set of ' + MAX_RENDERED_MEASUREMENTS.toLocaleString() +
            ' is rendered below and on the plot, including newly added segments; ' +
            'the exported review and table include all ' +
            segments.toLocaleString() + '.'
          : '');
    }

    deleteMeasurement(measurement) {
      if (this.integrity !== 'verified') return;
      const index = this.measurements.indexOf(measurement);
      if (index < 0) return;
      const remove = () => this.measurements.splice(index, 1);
      this.heldMeasurementIds.add(measurement.id);
      remove();
      this.recordChange('delete streak', () => this.measurements.splice(index, 0, measurement), remove);
      if (this.editing === measurement.id) this.cancelEdit();
      if (this.pickedDrawn === measurement.id) this.pickedDrawn = null;
      if (this.hovered === measurement.id) {
        this.hovered = null;
        this.hoveredMeasurement = null;
      }
      this.refreshReview();
      (this.drawerOpen && this.drawerTab === 'streaks' ? this.undoButton : this.stripUndo).focus();
    }

    // Store the changed objects and positions so large reviews need no
    // full copy per edit. Actions replay in order, including line decisions.
    recordChange(label, undo, redo, movesLine = false) {
      this.history.length = this.historyPosition;
      this.history.push({ label, undo, redo, movesLine, roi: this.selected });
      this.historyPosition++;
      this.syncTools();
      this.renderUndo();
    }

    stepHistory(step) {
      if (this.integrity !== 'verified') return false;
      const entry = this.history[this.historyPosition - (step < 0 ? 1 : 0)];
      if (!entry) return false;
      this.cancelKymoDrag();
      this.cancelEdit();
      this.discardDraft();
      this.closeRejectConfirm();
      this.linePrompt = false;
      this.redrawAfterAccept = null;
      this.say('');
      this.historyPosition += step;
      if (this.selected !== entry.roi) this.selectRoi(entry.roi);
      if (step < 0) entry.undo();
      else entry.redo();
      if (entry.movesLine) {
        this.syncTools();
        this.renderUndo();
      } else {
        this.refreshReview();
        if (this.drawerOpen && this.drawerTab === 'streaks') {
          (this.rowNodes.values().next().value || this.drawerTabs.get('streaks')).focus();
        } else if (this.tool !== 'line') this.kymoCanvas.focus({ preventScroll: true });
      }
      return true;
    }

    refreshReview() {
      this.invalidateMeasurementPresentation();
      if (!this.pickedMeasurement()) this.pickedDrawn = null;
      this.directionSelect.value = this.currentReview().growth_direction;
      this.populateClassifications();
      this.syncTools();
      this.updateEditControls();
      this.renderRoiList();
      this.renderProvenance();
      this.renderDecisionState();
      this.renderStreakBar();
      this.renderTable();
      this.renderPreview();
      this.drawProjection();
      this.drawKymograph();
      this.markReviewDirty();
    }

    // Eleven columns of numbers legitimately need more width than a 900px window
    // has, so the table scrolls. What it did not do was say so: 297px of columns
    // sat off the right edge with no edge shadow, no hint, and no clue that Edit
    // and Delete were over there. The Action column is now pinned so those two
    // are never the ones that fall off; this marks the wrap so the shadow and
    // the sentence appear only when there is in fact something to scroll to.
    syncTableOverflow() {
      if (!this.tableWrap) return;
      const hidden = this.tableWrap.scrollWidth - this.tableWrap.clientWidth;
      const scrollable = hidden > 1;
      this.tableWrap.dataset.scrollable = scrollable ? 'true' : 'false';
      if (this.tableScrollHint) {
        this.tableScrollHint.hidden = !scrollable;
        this.tableScrollHint.textContent = scrollable
          ? 'This table is wider than the window; scroll it sideways for the remaining ' +
            'columns. Edit and Delete stay pinned to the right.'
          : '';
      }
    }

    renderUndo() {
      if (!this.undoBar) return;
      const last = this.history[this.historyPosition - 1];
      this.undoButton.disabled = this.integrity !== 'verified' || !last;
      this.undoBar.hidden = !last;
      this.undoButton.setAttribute('aria-label', last ? 'Undo the last ' + last.label : 'Undo');
    }

    // Name the ways to draw a segment or what the data cannot support.
    // The steps already state that the ROI needs acceptance.
    buildEmptyState() {
      const blocker = !this.hasTimeAxis()
        ? 'One frame only: no time axis. Needs at least two frames.'
        : null;
      return el('div', { class: 'mk-empty' }, [
        el('p', { class: 'mk-empty-title', text: 'No drawn streaks' }),
        el('p', {
          class: 'mk-empty-body',
          text: 'Drag across the kymograph, or press Enter at each end.',
        }),
        blocker ? el('p', { class: 'mk-empty-blocker', text: blocker }) : null,
      ]);
    }

    renderTable() {
      this.renderResultsTable();
      this.renderSummary();
      if (!this.tableWrap) return;
      this.rowNodes = new Map();
      this.renderTableSummary();
      this.renderUndo();
      this.renderRoiSummary();
      this.updateSteps();
      if (!this.measurements.length) {
        this.tableWrap.replaceChildren(this.buildEmptyState());
        this.syncTableOverflow();
        return;
      }
      const table = el('table', {
        class: 'mk-table',
        'aria-label': 'Kymograph segment measurements',
      });
      table.appendChild(el('thead', {}, [el('tr', {}, [
        el('th', { text: '#' }),
        // The rates lead: they are what a reviewer reads the table for, and
        // past the phase note they started off-screen at 1440 px and below.
        el('th', { class: 'mk-rate-col', text: 'Rate' }),
        el('th', { text: 'Growth-axis rate' }),
        el('th', { class: 'mk-roi-col', text: 'ROI' }),
        // Classed rather than sized by position: nth-child would silently start
        // measuring a different column the day one is inserted before it.
        el('th', { class: 'mk-phase-col', text: 'Phase' }),
        el('th', { text: 'Endpoints (movie frame, px)' }),
        el('th', { text: 'Duration' }),
        el('th', { text: 'Displacement' }),
        el('th', { text: 'ROI slope' }),
        el('th', { text: 'Source state' }),
        el('th', { class: 'mk-action-col', text: 'Action' }),
      ])]));
      const body = el('tbody');
      // The table is the whole review: every segment stays listed whichever ROI
      // is on screen. Only this ROI's segments can be drawn, so the rest say so
      // in the row rather than sitting there looking like marks that went
      // missing.
      const shownRoiId = this.currentRoi().id;
      this.renderedMeasurements().forEach(({ measurement, index: order }) => {
        const roi = this.doc.rois.find((value) => value.id === measurement.roi_id);
        const elsewhere = measurement.roi_id !== shownRoiId;
        const display = this.measurementDisplay(measurement);
        const preview = display.preview;
        const duration = framesLabel(preview.duration_frames) +
          (preview.duration_s !== null && preview.duration_s !== undefined
            ? '\n' + fmt(preview.duration_s, 1) + ' s'
            : '');
        const displacement = fmt(preview.displacement_px, 1) + ' px' +
          (preview.displacement_um !== null && preview.displacement_um !== undefined
            ? '\n' + fmtSig(preview.displacement_um, 3) + ' µm'
            : '');
        const phaseCell = el('td', { class: 'mk-phase-col' }, [
          el('span', {
            class: 'mk-tag',
            'data-class': measurement.classification,
            text: CLASSIFICATION_LABELS[measurement.classification] || measurement.classification,
          }),
          measurement.classification_note
            ? el('span', { text: '\n' + measurement.classification_note })
            : null,
        ]);
        const edit = el('button', {
          type: 'button',
          text: 'Edit',
          'aria-label': 'Edit ' + measurement.id,
          disabled: this.integrity !== 'verified',
        });
        edit.addEventListener('click', (event) => {
          event.stopPropagation();
          this.beginEdit(measurement, true);
        });
        const remove = el('button', {
          type: 'button',
          text: 'Delete',
          class: 'mk-btn-danger',
          'aria-label': 'Delete ' + measurement.id,
          disabled: this.integrity !== 'verified',
        });
        remove.addEventListener('click', (event) => {
          event.stopPropagation();
          this.deleteMeasurement(measurement);
        });
        // Coloured from the per-theme phase tokens in style.css, not from the
        // canvas palette, so the dot holds 3:1 on the page in both themes.
        const swatch = el('span', {
          class: 'mk-swatch',
          'data-class': measurement.classification,
        });
        const rowRoiLabel = roi ? this.lineName(roi.id) : String(measurement.roi_id);
        const row = el('tr', {
          class: 'mk-row' + (this.editing === measurement.id ? ' is-editing' : ''),
          'data-elsewhere': elsewhere ? 'true' : 'false',
          tabindex: '0',
          'aria-label': 'Segment ' + (order + 1) + ', ' + measurement.classification +
            (elsewhere
              ? ', measured on ' + rowRoiLabel + ' and not drawn on the kymograph shown'
              : '') +
            '. Activate to load its endpoints into the editor.',
        }, [
          el('td', {}, [swatch, el('span', { text: String(order + 1) })]),
          el('td', {
            class: 'mk-num mk-rate-col',
            text: display.rate ? fmtRate(display.rate.value, display.rate.unit) + ' ' + display.rate.unit : '—',
          }),
          el('td', {
            class: 'mk-num',
            text: display.growthRate
              ? fmtRate(display.growthRate.value, display.growthRate.unit) + ' ' + display.growthRate.unit
              : 'Direction unknown',
          }),
          el('td', { class: 'mk-roi-col' }, [
            el('span', { text: rowRoiLabel }),
            elsewhere
              ? el('span', { class: 'mk-elsewhere-note', text: '(not shown)' })
              : null,
          ]),
          phaseCell,
          el('td', {}, [el('code', {
            text: '(' + fmt(this.sourceFrame(measurement.start.frame), 1) + ', ' +
              fmt(measurement.start.distance_px, 1) + ')\n(' +
              fmt(this.sourceFrame(measurement.end.frame), 1) + ', ' +
              fmt(measurement.end.distance_px, 1) + ')\nsource frames ' +
              fmt(this.sourceFrame(measurement.start.frame), 1) + '→' +
              fmt(this.sourceFrame(measurement.end.frame), 1) +
              (this.v.temporal ? '\n' + fmt(this.sourceTime(measurement.start.frame), 1) + '–' +
                fmt(this.sourceTime(measurement.end.frame), 1) + ' s' : ''),
          })]),
          el('td', { class: 'mk-num', text: duration }),
          el('td', { class: 'mk-num', text: displacement }),
          el('td', {
            class: 'mk-num',
            text: fmtSig(preview.slope_px_per_frame, 3) + ' px/frame',
          }),
          el('td', {}, [
            el('span', {
              class: 'mk-source-state',
              'data-authority': measurement.authoritative ? 'python' : 'browser',
              text: display.state + '\nROI ' + this.reviews.get(measurement.roi_id).review_status,
            }),
          ]),
          el('td', { class: 'mk-action-col' }, [
            el('div', { class: 'mk-actions-cell' }, [edit, remove]),
          ]),
        ]);
        row.addEventListener('click', () => this.beginEdit(measurement));
        row.addEventListener('keydown', (event) => {
          // Let the native Edit and Delete buttons handle Space and Enter even when those
          // keys bubble up to the row.
          if (event.target !== row) return;
          if (event.key !== 'Enter' && event.key !== ' ') return;
          event.preventDefault();
          this.beginEdit(measurement, true);
        });
        const enter = () => {
          if (this.hovered === measurement.id) return;
          this.hovered = measurement.id;
          this.hoveredMeasurement = measurement;
          this.syncRowHighlight();
          this.drawKymograph();
        };
        const leave = () => {
          if (this.hovered !== measurement.id) return;
          this.hovered = null;
          this.hoveredMeasurement = null;
          this.syncRowHighlight();
          this.drawKymograph();
        };
        row.addEventListener('mouseenter', enter);
        row.addEventListener('mouseleave', leave);
        row.addEventListener('focus', enter);
        row.addEventListener('blur', leave);
        this.rowNodes.set(measurement.id, row);
        body.appendChild(row);
      });
      table.appendChild(body);
      this.tableWrap.replaceChildren(table);
      this.syncRowHighlight();
      this.syncTableOverflow();
    }

    // The first id that two segments share, or null. Export refuses a repeat:
    // Python rejects the whole review when two measurements have one id.
    duplicateMeasurementId() {
      const seen = new Set();
      for (const measurement of this.measurements) {
        if (seen.has(measurement.id)) return measurement.id;
        seen.add(measurement.id);
      }
      return null;
    }

    reviewDocument() {
      // Python verifies the loaded frame against the sampled row. Include
      // the movie coordinates alongside it for anyone reading the file.
      const endpoint = (point) => ({
        row: point.row,
        column: point.column,
        frame: point.frame,
        distance_px: point.distance_px,
        source_frame: this.sourceFrame(point.frame),
        source_time_s: this.sourceTime(point.frame),
      });
      const measurements = this.measurements.map((measurement) => ({
        id: measurement.id,
        roi_id: measurement.roi_id,
        source: 'reviewer',
        classification: measurement.classification,
        classification_note: measurement.classification_note || '',
        start: endpoint(measurement.start),
        end: endpoint(measurement.end),
        preview: this.previewFor(measurement),
      }));
      const review = {
        schema: REVIEW_SCHEMA,
        generated_at: new Date().toISOString(),
        kymograph_id: this.doc.kymograph_id,
        source_sha256: this.doc.source.sha256,
        projection_sha256: this.doc.projection.sha256,
        roi_intensity_digests: this.doc.rois.map((roi) => ({
          roi_id: roi.id,
          intensity_sha256: roi.sampling.intensity_sha256,
        })),
        roi_reviews: this.doc.rois.map((roi) => {
          const review = this.reviews.get(roi.id);
          return {
            roi_id: roi.id,
            review_status: review.review_status,
            growth_direction: review.growth_direction,
            direction_source: review.direction_source,
          };
        }),
        measurements,
        authority: { measurements: 'python_recomputes_from_endpoints' },
      };
      // Present only when the reviewer changed a streak's status, so every
      // other export is unchanged in content.
      const changed = (this.autoRecord()?.segments || [])
        .filter((segment) => this.autoStatusOf(segment) !== segment.status)
        .map((segment) => ({ segment_id: segment.id, status: this.autoStatusOf(segment) }));
      if (changed.length) review.auto_segment_reviews = changed;
      return review;
    }

    csvText() {
      const headers = [
        'measurement_id', 'roi_id', 'review_status', 'classification',
        'classification_note', 'start_row', 'start_column', 'start_frame',
        'start_source_frame', 'start_distance_px', 'end_row', 'end_column', 'end_frame',
        'end_source_frame',
        'end_distance_px', 'duration_frames', 'duration_s', 'displacement_px',
        'displacement_um', 'slope_px_per_frame', 'rate_value', 'rate_unit',
        'growth_axis_rate_value', 'growth_axis_rate_unit', 'source_state',
        'kymograph_id', 'intensity_sha256',
      ];
      const quote = (value) => {
        if (value === null || value === undefined) return '';
        const text = String(value);
        return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
      };
      const spreadsheetText = (value) => (
        typeof value === 'string' && /^[=+\-@\t\r]/u.test(value) ? "'" + value : value
      );
      const rows = [headers];
      for (const measurement of this.measurements) {
        const roi = this.doc.rois.find((value) => value.id === measurement.roi_id);
        const display = this.measurementDisplay(measurement);
        const p = display.preview;
        const startFrame = this.sourceFrame(measurement.start.frame);
        const endFrame = this.sourceFrame(measurement.end.frame);
        rows.push([
          spreadsheetText(measurement.id), measurement.roi_id,
          this.reviews.get(measurement.roi_id).review_status,
          measurement.classification,
          spreadsheetText(measurement.classification_note || ''),
          measurement.start.row, measurement.start.column, startFrame,
          startFrame, measurement.start.distance_px,
          measurement.end.row, measurement.end.column, endFrame,
          endFrame, measurement.end.distance_px,
          p.duration_frames, p.duration_s, p.displacement_px, p.displacement_um,
          p.slope_px_per_frame, display.rate?.value, display.rate?.unit,
          display.growthRate?.value, display.growthRate?.unit, display.state,
          this.doc.kymograph_id, roi?.sampling.intensity_sha256,
        ]);
      }
      return rows.map((row) => row.map(quote).join(',')).join('\r\n') + '\r\n';
    }

    // The calibration lines Python's CSVs open with (io.csv_calibration_preamble).
    csvCalibrationPreamble() {
      const source = this.doc.source;
      const line = (name, value, origin, unit) => {
        const known = (origin === 'metadata' || origin === 'user') && value !== null && value !== undefined;
        const text = known ? Number(Number(value).toPrecision(6)).toString() + ' ' + unit : 'unknown';
        return '# ' + name + ': ' + text + ' (' + (origin || 'assumed') + ')';
      };
      return [
        '# mtrack calibration: skip these 3 lines to read the table (pandas: skiprows=3; R: skip=3)',
        line('pixel_size_um', source.pixel_size_um, source.pixel_size_calibration_source, 'µm'),
        line('frame_interval_s', this.sourceInterval(), source.frame_interval_calibration_source, 's'),
      ];
    }

    // Every streak on the page, automatic and drawn, one row each, under the
    // calibration lines. Rates and statuses are the ones on screen.
    streakCsvText() {
      const headers = [
        'streak_id', 'kind', 'roi_id', 'track_id', 'path_status', 'status', 'counted',
        'direction', 'classification', 'rate_value', 'rate_se', 'rate_unit',
        'start_row', 'start_column', 'start_frame', 'start_source_frame', 'start_distance_px',
        'end_row', 'end_column', 'end_frame', 'end_source_frame', 'end_distance_px',
        'duration_s', 'length_um', 'quality', 'reason', 'note', 'kymograph_id',
      ];
      const quote = (value) => {
        if (value === null || value === undefined) return '';
        const text = String(value);
        return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
      };
      const spreadsheetText = (value) => (
        typeof value === 'string' && /^[=+\-@\t\r]/u.test(value) ? "'" + value : value
      );
      const rows = [headers];
      const roiById = new Map(this.doc.rois.map((roi) => [roi.id, roi]));
      const auto = this.autoRecord();
      for (const segment of auto ? auto.segments : []) {
        const roi = roiById.get(segment.roi_id);
        const span = (a, b) => (a === null || a === undefined || b === null || b === undefined ? null : b - a);
        const length = span(segment.start.distance_um, segment.end.distance_um);
        const startFrame = this.sourceFrame(segment.start.frame);
        const endFrame = this.sourceFrame(segment.end.frame);
        rows.push([
          spreadsheetText(segment.id), 'automatic', segment.roi_id, roi?.source_track_id ?? null,
          this.reviews.get(segment.roi_id).review_status, this.autoStatusOf(segment),
          this.autoCounts(segment), DIRECTION_WORDS[this.segmentDirection(segment)],
          segment.classification, segment.rate.value, segment.rate.se, segment.rate.unit,
          segment.start.row, segment.start.column, startFrame,
          startFrame, segment.start.distance_px,
          segment.end.row, segment.end.column, endFrame,
          endFrame, segment.end.distance_px,
          span(segment.start.time_s, segment.end.time_s),
          length === null ? null : Math.abs(length),
          segment.quality.score,
          segment.quality.reason === null ? null : spreadsheetText(segment.quality.reason),
          null, this.doc.kymograph_id,
        ]);
      }
      const pooledUnit = auto?.pooled.unit;
      const counted = new Set(auto ? this.drawnCounted(pooledUnit, auto.pooled.classification) : []);
      for (const measurement of this.measurements) {
        const roi = roiById.get(measurement.roi_id);
        const display = this.measurementDisplay(measurement);
        const p = display.preview;
        const rate = display.growthRate || display.rate;
        const startFrame = this.sourceFrame(measurement.start.frame);
        const endFrame = this.sourceFrame(measurement.end.frame);
        rows.push([
          spreadsheetText(measurement.id), 'drawn', measurement.roi_id, roi?.source_track_id ?? null,
          this.reviews.get(measurement.roi_id).review_status, 'drawn',
          auto ? counted.has(measurement) : true,
          DIRECTION_WORDS[this.drawnDirection(measurement)], measurement.classification,
          rate ? Math.abs(rate.value) : null, null, rate?.unit,
          measurement.start.row, measurement.start.column, startFrame,
          startFrame, measurement.start.distance_px,
          measurement.end.row, measurement.end.column, endFrame,
          endFrame, measurement.end.distance_px,
          p.duration_s, p.displacement_um === null || p.displacement_um === undefined
            ? null : Math.abs(p.displacement_um),
          null, null, spreadsheetText(measurement.classification_note || ''),
          this.doc.kymograph_id,
        ]);
      }
      return this.csvCalibrationPreamble().concat(rows.map((row) => row.map(quote).join(',')))
        .join('\r\n') + '\r\n';
    }

    // The kymograph as drawn on screen, streaks and labels included.
    deliverPicture(sourceButton) {
      const roi = this.currentRoi();
      const name = this.exportBase() + '.path-' + roi.id + '.png';
      let url = null;
      try {
        this.pictureExport = true;
        this.root.setAttribute('data-picture-export', '');
        this.drawKymograph();
        url = this.kymoCanvas.toDataURL('image/png');
      } catch {
        url = null;
      } finally {
        this.pictureExport = false;
        this.root.removeAttribute('data-picture-export');
        this.drawKymograph();
      }
      if (!url) {
        this.showHandoff('Picture unavailable', 'This page could not render the picture.', sourceButton);
        return;
      }
      const framed = globalThis.top !== globalThis.self;
      if (!framed) {
        const anchor = el('a', { href: url, download: name });
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        return;
      }
      const version = this.showHandoff('Picture', '', sourceButton);
      if (this.handoffVersion !== version) return;
      const textarea = this.handoff.querySelector('textarea');
      const note = this.handoff.querySelector('p');
      if (note) note.textContent = 'Right-click the picture to save it.';
      textarea?.replaceWith(el('img', { src: url, alt: 'Kymograph of ' + this.lineName(roi.id), class: 'mk-handoff-img' }));
    }

    deferDownloadRevoke(url) {
      this.downloadUrls.add(url);
      const timer = globalThis.setTimeout(() => {
        this.downloadTimers.delete(timer);
        if (!this.downloadUrls.delete(url)) return;
        URL.revokeObjectURL(url);
      }, 1000);
      this.downloadTimers.add(timer);
    }

    // <movie stem>.kymograph-<id prefix>: the name every export from this
    // record starts with, and the names the Python commands below quote.
    exportBase() {
      const stem = (this.doc.source.filename || 'movie')
        .replace(/\.[A-Za-z0-9]{1,5}$/u, '')
        .replace(/\.ome$/iu, '')
        .replace(/[^\w.-]+/g, '_') || 'movie';
      return stem + '.kymograph-' + this.doc.kymograph_id.slice(7, 15);
    }

    async deliver(kind, preferDownload) {
      const operationVersion = ++this.handoffOperationVersion;
      const sourceButton = this.exportToggle || this.exportButtons[0];
      if (this.integrity !== 'verified') {
        this.showHandoff(
          'Export unavailable',
          'The artifact cannot export scientific review data until all file digests match.',
          sourceButton,
        );
        return;
      }
      const duplicate = this.duplicateMeasurementId();
      if (duplicate !== null) {
        this.showHandoff(
          'Export unavailable',
          'Two segments have the id ' + duplicate + ', and mtrack refuses a review that ' +
            'repeats an id. Delete one of the two segments, then export again.',
          sourceButton,
        );
        return;
      }
      if (kind === 'png') {
        this.deliverPicture(sourceButton);
        return;
      }
      const isJson = kind === 'json';
      const reviewVersion = this.reviewVersion;
      const text = isJson
        ? JSON.stringify(this.reviewDocument(), null, 2) + '\n'
        : this.streakCsvText();
      // Name the review `<movie stem>.kymograph-<id prefix>.review.json`. The record
      // prefix distinguishes reviews from the same movie. Label the browser CSV as a
      // preview.
      const extension = isJson ? '.review.json' : '.streaks.csv';
      const mime = isJson ? 'application/json' : 'text/csv';
      const base = this.exportBase();
      const framed = globalThis.top !== globalThis.self;
      if (preferDownload && !framed) {
        let url = null;
        let anchor = null;
        try {
          const blob = new Blob([text], { type: mime + ';charset=utf-8' });
          url = URL.createObjectURL(blob);
          anchor = el('a', { href: url, download: base + extension });
          document.body.appendChild(anchor);
          anchor.click();
          anchor.remove();
          this.deferDownloadRevoke(url);
          if (isJson && this.reviewVersion === reviewVersion) this.markReviewSaved();
          return;
        } catch {
          if (anchor?.parentNode) anchor.parentNode.removeChild(anchor);
          if (url !== null) URL.revokeObjectURL(url);
          // The visible handoff below remains usable when downloads are blocked.
        }
      }
      const handoffVersion = this.showHandoff(
        isJson ? 'Marks file' : 'Streaks table',
        text,
        sourceButton,
      );
      try {
        await navigator.clipboard.writeText(text);
        if (this.destroyed) return;
        if (this.handoffOperationVersion === operationVersion &&
            this.handoffVersion === handoffVersion) {
          const message = this.handoff.querySelector('p');
          if (message) message.textContent = 'Copied. The complete text remains below.';
        }
        if (isJson && this.reviewVersion === reviewVersion) this.markReviewSaved('copied');
      } catch {
        // Clipboard access is optional in sandboxed artifacts.
      }
    }

    closeHandoff() {
      const returnFocus = this.handoffReturnFocus;
      this.handoffVersion++;
      this.handoffReturnFocus = null;
      this.handoff.hidden = true;
      this.handoff.replaceChildren();
      if (returnFocus?.isConnected && !returnFocus.disabled) {
        returnFocus.focus({ preventScroll: true });
      }
    }

    showHandoff(title, text, returnFocus = null) {
      const version = ++this.handoffVersion;
      this.handoffReturnFocus = returnFocus instanceof HTMLElement ? returnFocus : null;
      const close = el('button', {
        type: 'button',
        text: 'Close',
        'aria-label': 'Close export copy-out',
      });
      close.addEventListener('click', () => this.closeHandoff());
      this.handoff.replaceChildren(
        el('div', { class: 'mk-handoff-head' }, [
          el('h3', { text: title }),
          close,
        ]),
        el('p', { text: 'Select and copy the complete text below.' }),
        el('textarea', {
          readonly: 'readonly',
          value: text,
          'aria-label': title + ' copy-out text',
        }),
      );
      this.handoff.hidden = false;
      const textarea = this.handoff.querySelector('textarea');
      textarea?.focus();
      textarea?.select();
      return version;
    }

    syncHandoffActions() {
      const reason = this.integrity === 'failed' ? 'File check failed: editing and export are off. Info says why.'
        : this.integrity === 'checking' ? 'Checking the file.' : '';
      const needLine = this.move && !lineHasPath(this.displayedLinePoints());
      const buttons = [...this.exportButtons, this.copyChatButton, ...this.fijiItems];
      if (this.vertexCopyButton) buttons.push(this.vertexCopyButton);
      for (const button of buttons) {
        button.dataset.actionTitle ??= button.title;
        const requiresPath = button === this.copyChatButton || button === this.fijiItems[0];
        const resampled = button === this.fijiItems[0] && this.doc.source.pixel_resample;
        const blocked = reason || (resampled ? FIJI_RESAMPLED : '') ||
          (requiresPath && needLine ? 'Draw a line between two different points first.' : '');
        button.disabled = !!blocked;
        button.title = blocked || button.dataset.actionTitle;
      }
    }

    setIntegrity(problems) {
      this.integrityProblems = problems;
      this.integrity = problems.length ? 'failed' : 'verified';
      this.integrityBadge.dataset.state = this.integrity;
      this.integrityLine.dataset.state = this.integrity;
      // A failure is never folded behind the disclosure.
      if (problems.length) {
        this.alertDetails.open = true;
        this.detailsSection.open = true;
      }
      this.integrityBadge.textContent = problems.length
        ? 'File check failed'
        : 'File checks passed';
      this.alert.dataset.level = problems.length ? 'error' : 'info';
      this.alert.textContent = problems.length
        ? 'Review export is disabled: ' + problems.join('; ') + '.'
        : 'The movie picture, the sampled values and the record are unchanged since mtrack wrote them.';
      // The drawer may be closed: the status line says it too, and stays.
      if (problems.length) this.say('File check failed: editing and export are off. Info says why.', true);
      const reviewBlocked = this.integrity !== 'verified';
      this.directionSelect.disabled = reviewBlocked;
      this.acceptButton.disabled = reviewBlocked;
      this.rejectButton.disabled = reviewBlocked;
      this.syncHandoffActions();
      // Table actions were built while integrity was still checking. Rebuild
      // them so Edit/Delete/Undo unlock only after successful verification.
      this.syncTools();
      if (this.movieRow() !== null) this.drawProjection();
      this.renderDecisionState();
      this.renderTable();
      this.renderPreview();
    }
  }

  function renderFatal(root, error) {
    const fatal = el('div', { class: 'mk-fatal', role: 'alert', tabindex: '-1' }, [
      el('h1', { text: 'Kymograph artifact could not be opened' }),
      el('p', { text: error?.message || String(error) }),
    ]);
    root.replaceChildren(fatal);
    fatal.focus({ preventScroll: true });
  }

  const mountedApps = new WeakMap();
  const mountVersions = new WeakMap();

  function focusBookmark(root) {
    const active = document.activeElement;
    if (!(active instanceof HTMLElement) || !root.contains(active)) return null;
    return {
      id: active.id || null,
      ariaLabel: active.getAttribute('aria-label'),
      tag: active.tagName,
      type: active.getAttribute('type'),
      text: (active.textContent || '').trim(),
    };
  }

  function restoreFocus(root, bookmark) {
    if (!bookmark) return;
    const candidates = [...root.querySelectorAll(
      'button, input, select, textarea, canvas, [tabindex]',
    )].filter((node) => node instanceof HTMLElement && !node.disabled && !node.hidden);
    let target = bookmark.id
      ? candidates.find((node) => node.id === bookmark.id)
      : null;
    if (!target && bookmark.ariaLabel) {
      target = candidates.find(
        (node) => node.getAttribute('aria-label') === bookmark.ariaLabel,
      );
    }
    if (!target && bookmark.text) {
      target = candidates.find((node) =>
        node.tagName === bookmark.tag && node.getAttribute('type') === bookmark.type &&
        (node.textContent || '').trim() === bookmark.text,
      );
    }
    target ||= root.querySelector('.mk-alert, .mk-roi[aria-current="true"], .mk-kymograph');
    target?.focus({ preventScroll: true });
  }

  function replacementAllowed(app, options) {
    if (!app || !app.hasUnsavedReview()) return true;
    if (options?.discardUnsavedReview === true) return true;
    if (options?.confirmDiscardUnsavedReview === true && typeof globalThis.confirm === 'function') {
      try {
        return globalThis.confirm(
          'This kymograph has ' + (app.hasUnsavedLine() ? 'an unsaved line' : 'an unsaved review') +
          '. Replace it and discard those changes?',
        );
      } catch {
        return false;
      }
    }
    return false;
  }

  async function mount(root, documentValue, options) {
    if (!(root instanceof Element)) {
      throw new KymographError('mount(root, document) requires a DOM element.');
    }
    const version = (mountVersions.get(root) || 0) + 1;
    mountVersions.set(root, version);
    const previous = mountedApps.get(root) || null;
    const bookmark = focusBookmark(root);
    let projection = null;
    let app = null;
    try {
      const validated = validateDocument(documentValue);
      // Refuse corrupted movie bytes before they can reach either canvas.
      for (const [i, roi] of validated.doc.rois.entries()) {
        const movie = validated.decoded[i].movie;
        if (movie && 'sha256:' + await sha256(movie.bytes) !== roi.inset_movie.sha256) {
          fail('rois[' + i + '].inset_movie.sha256 does not match the decoded frames.');
        }
      }
      projection = await loadImage(validated.doc.projection.data_url);
      if (mountVersions.get(root) !== version) {
        releaseLoadedImage(projection);
        return null;
      }
      if (!replacementAllowed(previous, options)) {
        releaseLoadedImage(projection);
        previous.reportReplacementIssue(
          previous.hasUnsavedLine()
            ? 'Update paused: this kymograph has an unsaved line. Copy it for chat or discard it.'
            : 'Update paused: this kymograph has an unexported review. Export the review file ' +
              'before replacing it, or explicitly discard the review.',
        );
        return previous;
      }
      if (previous) previous.destroy();
      app = new ReviewApp(root, validated, projection);
      projection = null; // ReviewApp owns and releases the decoded image now.
      app.onDestroy = () => {
        if (mountedApps.get(root) === app) mountedApps.delete(root);
      };
      mountedApps.set(root, app);
      let problems;
      try {
        problems = await verifyIntegrity(validated);
      } finally {
        releaseVerificationBytes(validated);
      }
      if (mountVersions.get(root) !== version || app.destroyed) {
        app.destroy();
        return null;
      }
      app.setIntegrity(problems);
      restoreFocus(root, bookmark);
      return app;
    } catch (error) {
      if (mountVersions.get(root) !== version) {
        if (app) app.destroy();
        else releaseLoadedImage(projection);
        return null;
      }
      if (app) app.destroy();
      else releaseLoadedImage(projection);
      if (previous && !previous.destroyed) {
        previous.reportReplacementIssue(
          'Replacement not loaded; the existing review was kept. ' +
          (error?.message || String(error)),
        );
        return previous;
      }
      renderFatal(root, error);
      return null;
    }
  }

  function destroy(root, options) {
    if (!(root instanceof Element)) {
      throw new KymographError('destroy(root) requires a DOM element.');
    }
    const app = mountedApps.get(root) || null;
    if (app && !replacementAllowed(app, options)) {
      app.reportReplacementIssue(
        app.hasUnsavedLine()
          ? 'Close paused: this kymograph has an unsaved line. Copy it for chat or discard it.'
          : 'Close paused: this kymograph has an unexported review. Export the review file ' +
            'or explicitly discard the review.',
      );
      return false;
    }
    mountVersions.set(root, (mountVersions.get(root) || 0) + 1);
    if (app) app.destroy();
    mountedApps.delete(root);
    root.replaceChildren();
    return true;
  }

  globalThis.MTrackKymograph = Object.freeze({
    mount,
    destroy,
    schemas: Object.freeze({ record: SCHEMA, review: REVIEW_SCHEMA }),
  });
})();
