"""Generated kymograph viewer assets — DO NOT EDIT.

Produced by ``node kymograph-viewer/build.mjs`` from ``kymograph-viewer/src``.
The Python artifact writer inlines these strings and therefore needs no
browser-side package or network access.
"""

BUILD_HASH = 'ebafda39ded515e7'

KYMOGRAPH_JS = '/* mtrack kymograph review viewer.\n\
 *\n\
 * This file is deliberately a classic script. The build copies it unchanged\n\
 * into a Python module so the artifact can run without a network or package\n\
 * manager. Data reaches the DOM only through textContent/value and canvas APIs.\n\
 */\n\
(function () {\n\
  \'use strict\';\n\
\n\
  const SCHEMA = \'mtrack.kymograph.v1\';\n\
  const REVIEW_SCHEMA = \'mtrack.kymograph.review.v1\';\n\
  const MAX_ROIS = 8;\n\
  const MAX_FLOATS_PER_ROI = 8_000_000;\n\
  const MAX_FLOATS = 12_000_000;\n\
  const MAX_TOTAL_BYTES = 48_000_000 + 32 * 1024 * 1024;\n\
  const MAX_PNG_BYTES = 32 * 1024 * 1024;\n\
  const MAX_INSET_MOVIE_BYTES = 2 * 1024 * 1024;\n\
  const INSET_MOVIE_LONG_SIDE_PX = 192;\n\
  const MOVIE_FPS = 12;\n\
  const CHAT_COPIED = \'Copied. Paste it into the chat.\';\n\
  const FIJI_RESAMPLED = \'This movie has rectangular pixels. Draw the line on the original movie in Fiji.\';\n\
  // A compressed PNG can be tiny while its decoded RGBA surface is enormous.\n\
  // Keep one projection under roughly 256 MiB after browser decode.\n\
  const MAX_PROJECTION_PIXELS = 64 * 1024 * 1024;\n\
  // The record contract permits a million measurements. Keep accepting and\n\
  // exporting all of them, but bound synchronous DOM/canvas presentation.\n\
  const MAX_RENDERED_MEASUREMENTS = 2_000;\n\
  const DIGEST_RE = /^sha256:[0-9a-f]{64}$/;\n\
  const HEX = \'0123456789abcdef\';\n\
  const MARKERS = new Set([\'lattice\', \'labelled_tip\', \'comet\', \'unknown\']);\n\
  const ENDS = new Set([\'plus\', \'minus\', \'unknown\']);\n\
  const DIRECTIONS = new Set([\'start_to_end\', \'end_to_start\', \'unknown\']);\n\
  const REVIEW_STATES = new Set([\'proposed\', \'accepted\', \'rejected\']);\n\
  const ROI_SOURCES = new Set([\'manual\', \'track_axis\', \'auto_ridge\']);\n\
  const INTERPOLATIONS = new Set([\'nearest\', \'linear\', \'cubic\']);\n\
  const REDUCERS = new Set([\'mean\', \'max\', \'sum\']);\n\
  const PROJECTIONS = new Set([\'max\', \'mean\', \'std\', \'sum\']);\n\
  const CALIBRATION_SOURCES = new Set([\'metadata\', \'user\', \'assumed\']);\n\
  const AXIS_INTERPRETATION_SOURCES = new Set([\'metadata\', \'user\', \'inferred\']);\n\
  const Z_REDUCTIONS = new Set([\'max\', \'mean\', \'middle\']);\n\
  const SOURCE_KEYS = [\n\
    \'axes_override\',\n\
    \'axis_interpretation_source\',\n\
    \'calibration_source\',\n\
    \'channel\',\n\
    \'dtype\',\n\
    \'effective_axes\',\n\
    \'filename\',\n\
    \'frame_interval_calibration_source\',\n\
    \'frame_interval_s\',\n\
    \'height_px\',\n\
    \'n_frames\',\n\
    \'path\',\n\
    \'pixel_size_calibration_source\',\n\
    \'pixel_size_um\',\n\
    \'raw_axes\',\n\
    \'sha256\',\n\
    \'source_frame_indices\',\n\
    \'source_n_frames\',\n\
    \'width_px\',\n\
    \'z_reduction\',\n\
  ];\n\
  const ROOT_KEYS = [\n\
    \'generated_at\',\n\
    \'kymograph_id\',\n\
    \'measurements\',\n\
    \'mtrack_version\',\n\
    \'observation\',\n\
    \'params\',\n\
    \'projection\',\n\
    \'qc\',\n\
    \'rois\',\n\
    \'schema\',\n\
    \'source\',\n\
    \'summary\',\n\
  ];\n\
  const OBSERVATION_KEYS = [\'end\', \'marker_mode\'];\n\
  const PARAM_KEYS = [\n\
    \'channel\',\n\
    \'execution\',\n\
    \'image_stage\',\n\
    \'interpolation\',\n\
    \'projection\',\n\
    \'reduce\',\n\
    \'roi_mode\',\n\
    \'roi_selection\',\n\
    \'step_px\',\n\
    \'width_px\',\n\
  ];\n\
  const EXECUTION_KEYS = [\n\
    \'dependencies\',\n\
    \'implementation\',\n\
    \'parameter_profile_sha256\',\n\
    \'platform\',\n\
    \'python_version\',\n\
    \'semantic_version\',\n\
    \'source_dirty\',\n\
    \'source_revision\',\n\
    \'source_tree_sha256\',\n\
  ];\n\
  const PROJECTION_KEYS = [\n\
    \'contrast\',\n\
    \'data_url\',\n\
    \'encoding\',\n\
    \'height_px\',\n\
    \'image_stage\',\n\
    \'method\',\n\
    \'sha256\',\n\
    \'width_px\',\n\
  ];\n\
  const CONTRAST_KEYS = [\'hi\', \'invert\', \'lo\'];\n\
  const ROI_KEYS = [\n\
    \'axes\',\n\
    \'coords_yx\',\n\
    \'direction_source\',\n\
    \'growth_direction\',\n\
    \'id\',\n\
    \'label\',\n\
    \'length_px\',\n\
    \'review_status\',\n\
    \'sampling\',\n\
    \'source\',\n\
    \'source_track_id\',\n\
    \'step_px\',\n\
    \'vertices_yx\',\n\
    \'width_px\',\n\
  ];\n\
  const SAMPLING_KEYS = [\n\
    \'byte_count\',\n\
    \'data_base64\',\n\
    \'display\',\n\
    \'dtype\',\n\
    \'frame_indices\',\n\
    \'intensity_sha256\',\n\
    \'interpolation\',\n\
    \'reduce\',\n\
    \'shape\',\n\
  ];\n\
  const DISPLAY_KEYS = [\'hi\', \'invert\', \'lo\'];\n\
  const AXES_KEYS = [\'distance\', \'time\'];\n\
  const AXIS_KEYS = [\'physical\', \'unit\', \'values\'];\n\
  const SUMMARY_KEYS = [\'n_measurements\', \'n_rois\', \'status\'];\n\
  const LINE_SELECTION_KEYS = [\'mode\'];\n\
  const TRACK_SELECTION_KEYS = [\n\
    \'coordinate_fields\',\n\
    \'extend_fraction\',\n\
    \'extend_px\',\n\
    \'geometry\',\n\
    \'include_gap_points\',\n\
    \'mode\',\n\
    \'sample_all_frames\',\n\
    \'source_result_id\',\n\
    \'source_result_path\',\n\
    \'track_ids\',\n\
  ];\n\
  const AUTO_SELECTION_KEYS = [\n\
    \'extend_px\',\n\
    \'min_separation_px\',\n\
    \'mode\',\n\
    \'n_lines_requested\',\n\
    \'ridge\',\n\
    \'straight\',\n\
  ];\n\
  const RIDGE_KEYS = [\n\
    \'black_ridges\',\n\
    \'method\',\n\
    \'min_length_px\',\n\
    \'min_size_px\',\n\
    \'noise_floor_sd\',\n\
    \'sigmas_px\',\n\
    \'simplify_eps_px\',\n\
    \'threshold_spec\',\n\
    \'threshold_value\',\n\
  ];\n\
  const MEASUREMENT_KEYS = [\n\
    \'classification\',\n\
    \'classification_note\',\n\
    \'distance_px\',\n\
    \'distance_um\',\n\
    \'duration_s\',\n\
    \'elapsed_frames\',\n\
    \'end\',\n\
    \'growth_axis_rate\',\n\
    \'growth_axis_slope_px_per_frame\',\n\
    \'growth_axis_speed_um_min\',\n\
    \'id\',\n\
    \'rate\',\n\
    \'roi_id\',\n\
    \'slope_px_per_frame\',\n\
    \'source\',\n\
    \'speed_um_min\',\n\
    \'start\',\n\
  ];\n\
  const ENDPOINT_KEYS = [\n\
    \'column\',\n\
    \'distance_px\',\n\
    \'distance_um\',\n\
    \'frame\',\n\
    \'row\',\n\
    \'time_s\',\n\
  ];\n\
  const RATE_KEYS = [\'unit\', \'value\'];\n\
  // The canvas draws its own text, so it has to name a family, and it must be\n\
  // the family the document is using or the axis labels and the page disagree\n\
  // on a machine that happens to have one of them installed. This string is the\n\
  // same characters as --mt-font in style.css, which --mk-sans aliases; the\n\
  // smoke test reads it back out of a live artifact and fails if they drift.\n\
  // Every canvas label, numbers included, is in this one sans face. No web\n\
  // font can close the gap instead: the artifact ships font-src \'none\' and\n\
  // Chromium blocks even a data: face.\n\
  const SANS_STACK =\n\
    \'system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif\';\n\
  const sansFont = (spec) => spec + \' \' + SANS_STACK;\n\
  const CLASSIFICATION_LABELS = {\n\
    unclassified: \'Unclassified\',\n\
    growth: \'Growth\',\n\
    pause: \'Pause\',\n\
    shrink: \'Shrinkage\',\n\
  };\n\
  // Marks on the kymograph are coloured by reviewer classification. The draft\n\
  // keeps the dashed accent so an uncommitted line never reads as saved.\n\
  //\n\
  // growth and pause are the tracking viewer\'s SEGMENT_COLORS exactly, so those\n\
  // two phases read the same in both viewers. shrink is `#e55a32` here against\n\
  // `#E4572E` there — ΔE 1.61 under normal vision, imperceptible, and worth\n\
  // reconciling but not a divergence anyone can see. `unclassified` has no\n\
  // counterpart at all: SEGMENT_COLORS has no such key, which is exactly how it\n\
  // came to be the one mark nobody ever re-derived. The imagery is always on\n\
  // the black matte whatever the page theme, so the canvas takes the dark\n\
  // values in both. The contrast figures below are against that matte,\n\
  // #090a0c, and the page backgrounds #ffffff and #17191d.\n\
  const CLASSIFICATION_COLORS = {\n\
    unclassified: \'#5e72af\',\n\
    growth: \'#00A878\',\n\
    pause: \'#679FC9\',\n\
    shrink: \'#e55a32\',\n\
  };\n\
  // Pause and unclassified marks use a 1.25 px stroke and a hollow endpoint. Growth and\n\
  // shrink use 2.0 px strokes. Against the #090a0c matte, contrast times stroke width is\n\
  // 12.96 for growth (6.48:1), 11.02 for shrink (5.51:1) and 8.70 for pause (6.96:1).\n\
  //\n\
  // `makeIntensityCanvas` writes an achromatic raster. The marks use chroma to remain\n\
  // visible over bright streaks. On the EB3 kymograph after a 9 px blur, peak chromatic\n\
  // residual in the line\'s midsection is 15 for growth (#00A878), 24 for shrink (#e55a32)\n\
  // and 9 for unclassified (#5e72af), compared to 1 on the bare plot.\n\
  //\n\
  // Unclassified has a contrast ratio of 4.25:1 against the imagery and 4.66:1 and 3.77:1\n\
  // against the two page backgrounds. Its indigo hue near 285 retains chroma under all\n\
  // three colour-vision simulations. Its minimum C* is 36.0, compared with 11.8 for growth\n\
  // and 10.0 for pause.\n\
  const QUIET_CLASSIFICATIONS = new Set([\'pause\', \'unclassified\']);\n\
  // The ROI centreline, sample-band edges and draft segment are white with a dark rim so\n\
  // they remain visible across the greyscale raster. Phase and warning colours keep their\n\
  // own meanings.\n\
  const DRAFT_COLOR = \'#ffffff\';\n\
  // Streak direction along the path, A (first vertex) to B (last). Colour,\n\
  // lightness and line style all carry it, so a reader who cannot tell red from\n\
  // green still reads the direction; the safe palette swaps to blue and orange.\n\
  // The pair is the tracking viewer\'s away and toward (viewer/src/colors.js,\n\
  // DIRECTION_COLORS): light green, dark red.\n\
  const DIRECTION_PALETTES = {\n\
    standard: { ab: \'#5BD88F\', ba: \'#D5333A\' },\n\
    safe: { ab: \'#56B4E9\', ba: \'#E69F00\' },\n\
  };\n\
  const DIRECTION_DASH = { ab: [], ba: [9, 5] };\n\
  const DIRECTION_WORDS = { ab: \'start to end\', ba: \'end to start\' };\n\
  const NOT_MEASURED_INK = \'#9aa1ab\';\n\
  // With this many streaks on one path the speed labels collide: only the\n\
  // picked streak and the tracked comet keep a label.\n\
  const LABEL_ALL_BELOW = 15;\n\
  const OVERLAY_INK = \'#ffffff\';\n\
  const OVERLAY_RIM = \'rgba(0, 0, 0, .8)\';\n\
  // The halo under each piece of the tracked comet.\n\
  const TRACKED_HALO = \'rgba(255, 255, 255, .9)\';\n\
  // Canvas chrome. The imagery sits on the black matte (--mt-matte) whatever\n\
  // the page theme, so none of these follow data-theme. Text is white or\n\
  // light grey on a 60%-black plate and never smaller than 13px.\n\
  const MATTE = \'#090a0c\';\n\
  const CANVAS_INK = \'#ffffff\';\n\
  const CANVAS_INK_2 = \'#c3c8d0\';\n\
  const CANVAS_RULE = \'rgba(255, 255, 255, .38)\';\n\
  const CANVAS_PLATE = \'rgba(0, 0, 0, .6)\';\n\
  const CANVAS_WARN = \'#f0c36a\';\n\
  // The A and B end markers keep the colours they have always had.\n\
  const END_MARK_INK = \'#eaf2ed\';\n\
  const END_MARK_FILL = \'rgba(8,10,9,.82)\';\n\
  // The review sequence, in the order the page is laid out. Each entry names\n\
  // the control the strip jumps to, so the numbered steps and the page cannot\n\
  // drift apart. `hint` opens the status sentence under the strip while the\n\
  // step is the current one.\n\
  const STEP_DEFS = [\n\
    { label: \'Choose ROI\', target: \'roi\', hint: \'Choose the ROI to review\' },\n\
    {\n\
      label: \'Check path\',\n\
      target: \'projection\',\n\
      hint: \'Compare the centreline and band with the projection\',\n\
    },\n\
    {\n\
      label: \'Decide ROI\',\n\
      target: \'direction\',\n\
      hint: \'Accept or reject this ROI and set its growth direction\',\n\
    },\n\
    {\n\
      label: \'Read kymograph\',\n\
      target: \'kymograph\',\n\
      hint: \'Read the sampled intensity; adjust the display range if it helps\',\n\
    },\n\
    {\n\
      label: \'Draw segment\',\n\
      target: \'endpoints\',\n\
      hint: \'Drag across the kymograph or type the four endpoint fields\',\n\
    },\n\
    { label: \'Set phase\', target: \'classification\', hint: \'Choose a phase for each segment\' },\n\
    // Not "export": the artifact is inlined into a classic script, and the\n\
    // builder rejects a line that begins with an import or export keyword.\n\
    {\n\
      label: \'Export review\',\n\
      target: \'exportReview\',\n\
      hint: \'Export the review JSON, then apply it in Python\',\n\
    },\n\
  ];\n\
  const STEP_STATE_WORDS = {\n\
    done: \'done\',\n\
    now: \'current step\',\n\
    todo: \'not started\',\n\
    blocked: \'unavailable\',\n\
  };\n\
  // The display window is derived here rather than trusted from the record, so\n\
  // a record whose stored window is the raw min/max still opens on a stretch.\n\
  // The preset control reaches the record window and the full raw range.\n\
  const DISPLAY_PERCENTILES = [0.01, 0.995];\n\
\n\
  class KymographError extends Error {\n\
    constructor(message) {\n\
      super(message);\n\
      this.name = \'KymographError\';\n\
    }\n\
  }\n\
\n\
  function fail(message) {\n\
    throw new KymographError(message);\n\
  }\n\
\n\
  function isPlainObject(value) {\n\
    if (!value || typeof value !== \'object\' || Array.isArray(value)) return false;\n\
    const proto = Object.getPrototypeOf(value);\n\
    return proto === Object.prototype || proto === null;\n\
  }\n\
\n\
  function object(value, path) {\n\
    if (!isPlainObject(value)) fail(path + \' must be an object.\');\n\
    return value;\n\
  }\n\
\n\
  function exactKeys(value, path, required, optional = []) {\n\
    object(value, path);\n\
    const actual = Object.keys(value).sort();\n\
    const extra = optional.filter((key) => Object.hasOwn(value, key));\n\
    const expected = extra.length ? [...required, ...extra].sort() : required;\n\
    if (\n\
      actual.length !== expected.length ||\n\
      actual.some((key, index) => key !== expected[index])\n\
    ) {\n\
      fail(path + \' must contain exactly \' + expected.join(\', \') + \'.\');\n\
    }\n\
    return value;\n\
  }\n\
\n\
  function array(value, path, min, max) {\n\
    if (!Array.isArray(value)) fail(path + \' must be an array.\');\n\
    if (value.length < min || value.length > max) {\n\
      fail(path + \' must contain \' + min + \'–\' + max + \' items.\');\n\
    }\n\
    return value;\n\
  }\n\
\n\
  function string(value, path, maxLength, allowEmpty) {\n\
    if (typeof value !== \'string\') fail(path + \' must be a string.\');\n\
    if ((!allowEmpty && !value.length) || value.length > maxLength) {\n\
      fail(path + \' has an invalid length.\');\n\
    }\n\
    return value;\n\
  }\n\
\n\
  function isoTimestamp(value, path) {\n\
    string(value, path, 64, false);\n\
    const match = /^(\\d{4})-(\\d{2})-(\\d{2})T(\\d{2}):(\\d{2}):(\\d{2})(?:\\.\\d+)?(?:Z|\\+00(?::?00)?)$/u.exec(value);\n\
    if (!match) fail(path + \' must be a timezone-aware UTC ISO timestamp.\');\n\
    const [year, month, day, hour, minute, second] = match.slice(1, 7).map(Number);\n\
    const daysInMonth = month >= 1 && month <= 12\n\
      ? new Date(Date.UTC(year, month, 0)).getUTCDate()\n\
      : 0;\n\
    if (\n\
      year < 1 || day < 1 || day > daysInMonth || hour > 23 || minute > 59 ||\n\
      second > 59 || !Number.isFinite(Date.parse(value))\n\
    ) {\n\
      fail(path + \' must be a valid timezone-aware UTC ISO timestamp.\');\n\
    }\n\
    return value;\n\
  }\n\
\n\
  function finite(value, path, min, max) {\n\
    if (typeof value !== \'number\' || !Number.isFinite(value) || value < min || value > max) {\n\
      fail(path + \' must be a finite number from \' + min + \' to \' + max + \'.\');\n\
    }\n\
    return value;\n\
  }\n\
\n\
  function integer(value, path, min, max) {\n\
    if (!Number.isSafeInteger(value) || value < min || value > max) {\n\
      fail(path + \' must be a safe integer from \' + min + \' to \' + max + \'.\');\n\
    }\n\
    return value;\n\
  }\n\
\n\
  function enumValue(value, path, allowed) {\n\
    if (!allowed.has(value)) fail(path + \' has unsupported value "\' + String(value) + \'".\');\n\
    return value;\n\
  }\n\
\n\
  function digest(value, path) {\n\
    string(value, path, 71, false);\n\
    if (!DIGEST_RE.test(value)) fail(path + \' must be sha256 followed by 64 lowercase hex digits.\');\n\
    return value;\n\
  }\n\
\n\
  function optionalCalibration(value, path) {\n\
    if (value === null) return null;\n\
    return finite(value, path, Number.MIN_VALUE, 1e9);\n\
  }\n\
\n\
  function calibrationSource(value, path, allowNull) {\n\
    if (allowNull && value === null) return null;\n\
    return enumValue(value, path, CALIBRATION_SOURCES);\n\
  }\n\
\n\
  function optionalSourceAxes(value, path) {\n\
    if (value === null) return null;\n\
    const yCount = typeof value === \'string\'\n\
      ? [...value].filter(axis => axis === \'Y\').length : 0;\n\
    const xCount = typeof value === \'string\'\n\
      ? [...value].filter(axis => axis === \'X\').length : 0;\n\
    const repeated = typeof value === \'string\' && [...new Set(value)].some(\n\
      axis => axis !== \'Q\' && value.indexOf(axis) !== value.lastIndexOf(axis),\n\
    );\n\
    if (\n\
      typeof value !== \'string\' || value.length > 64 || !/^[A-Z]+$/u.test(value) ||\n\
      yCount !== 1 || xCount !== 1 || repeated\n\
    ) {\n\
      fail(\n\
        path + \' must be null or at most 64 uppercase ASCII axis letters \' +\n\
        \'containing exactly one Y and one X; only Q may repeat.\',\n\
      );\n\
    }\n\
    return value;\n\
  }\n\
\n\
  function validateSource(source) {\n\
    exactKeys(source, \'source\', SOURCE_KEYS, [\'pixel_resample\']);\n\
    if (source.filename !== null) string(source.filename, \'source.filename\', 2048, false);\n\
    if (source.path !== null) string(source.path, \'source.path\', 16384, false);\n\
    if (source.sha256 !== null) digest(source.sha256, \'source.sha256\');\n\
    integer(source.n_frames, \'source.n_frames\', 1, 10_000_000);\n\
    integer(source.source_n_frames, \'source.source_n_frames\', source.n_frames, 10_000_000);\n\
    const sourceFrames = array(\n\
      source.source_frame_indices,\n\
      \'source.source_frame_indices\',\n\
      source.n_frames,\n\
      source.n_frames,\n\
    );\n\
    for (let index = 0; index < sourceFrames.length; index++) {\n\
      integer(\n\
        sourceFrames[index],\n\
        \'source.source_frame_indices[\' + index + \']\',\n\
        0,\n\
        source.source_n_frames - 1,\n\
      );\n\
      if (index && sourceFrames[index] <= sourceFrames[index - 1]) {\n\
        fail(\'source.source_frame_indices must be strictly increasing.\');\n\
      }\n\
    }\n\
    integer(source.height_px, \'source.height_px\', 1, 100_000);\n\
    integer(source.width_px, \'source.width_px\', 1, 100_000);\n\
    if (Object.hasOwn(source, \'pixel_resample\')) {\n\
      const path = \'source.pixel_resample\';\n\
      const resample = exactKeys(source.pixel_resample, path, [\'axis\', \'factor\', \'method\', \'source_shape_yx\']);\n\
      const [height, width] = array(resample.source_shape_yx, path + \'.source_shape_yx\', 2, 2)\n\
        .map((value) => integer(value, path + \' source size\', 1, 100_000));\n\
      const axis = enumValue(resample.axis, path + \'.axis\', new Set([\'X\', \'Y\']));\n\
      const factor = finite(resample.factor, path + \'.factor\', 1, Number.MAX_VALUE);\n\
      const alongY = axis === \'Y\';\n\
      const original = alongY ? height : width;\n\
      const loaded = alongY ? source.height_px : source.width_px;\n\
      const fixed = alongY ? width === source.width_px : height === source.height_px;\n\
      if (factor <= 1 || resample.method !== \'linear interpolation along \' + axis || !fixed ||\n\
          Math.floor((original - 1) * factor + 1e-9) + 1 !== loaded) {\n\
        fail(path + \' disagrees with the loaded image size or interpolation.\');\n\
      }\n\
    }\n\
    string(source.dtype, \'source.dtype\', 128, false);\n\
    integer(source.channel, \'source.channel\', 0, 100_000);\n\
    if (source.z_reduction !== null) {\n\
      if (typeof source.z_reduction === \'number\') {\n\
        integer(source.z_reduction, \'source.z_reduction\', 0, Number.MAX_SAFE_INTEGER);\n\
      } else {\n\
        enumValue(source.z_reduction, \'source.z_reduction\', Z_REDUCTIONS);\n\
      }\n\
    }\n\
    const axes = optionalSourceAxes(source.axes_override, \'source.axes_override\');\n\
    const rawAxes = optionalSourceAxes(source.raw_axes, \'source.raw_axes\');\n\
    const effectiveAxes = optionalSourceAxes(source.effective_axes, \'source.effective_axes\');\n\
    const axisSource = source.axis_interpretation_source;\n\
    if (axisSource !== null) {\n\
      enumValue(axisSource, \'source.axis_interpretation_source\', AXIS_INTERPRETATION_SOURCES);\n\
      if (effectiveAxes === null) {\n\
        fail(\'source.axis_interpretation_source requires source.effective_axes.\');\n\
      }\n\
    }\n\
    if (axes !== null) {\n\
      if (effectiveAxes !== null && effectiveAxes !== axes) {\n\
        fail(\'source.effective_axes must equal source.axes_override when an override was used.\');\n\
      }\n\
      if (axisSource !== null && axisSource !== \'user\') {\n\
        fail(\'source.axis_interpretation_source must be user when an axes override was used.\');\n\
      }\n\
      if (source.channel !== 0 && !axes.includes(\'C\')) {\n\
        fail(\'source.channel must be 0 when source.axes_override has no C axis.\');\n\
      }\n\
      if (\n\
        source.z_reduction !== null &&\n\
        source.z_reduction !== \'max\' &&\n\
        !axes.includes(\'Z\')\n\
      ) {\n\
        fail(\n\
          \'source.z_reduction must be null or "max" when \' +\n\
          \'source.axes_override has no Z axis.\',\n\
        );\n\
      }\n\
    }\n\
    void rawAxes;\n\
    optionalCalibration(source.pixel_size_um, \'source.pixel_size_um\');\n\
    optionalCalibration(source.frame_interval_s, \'source.frame_interval_s\');\n\
    calibrationSource(source.calibration_source, \'source.calibration_source\', false);\n\
    calibrationSource(\n\
      source.pixel_size_calibration_source,\n\
      \'source.pixel_size_calibration_source\',\n\
      false,\n\
    );\n\
    calibrationSource(\n\
      source.frame_interval_calibration_source,\n\
      \'source.frame_interval_calibration_source\',\n\
      false,\n\
    );\n\
  }\n\
\n\
  function validateRoiSelection(selection, roiMode) {\n\
    object(selection, \'params.roi_selection\');\n\
    if (selection.mode !== roiMode) fail(\'params.roi_selection.mode must match params.roi_mode.\');\n\
    if (roiMode === \'line\') {\n\
      exactKeys(selection, \'params.roi_selection\', LINE_SELECTION_KEYS);\n\
      return;\n\
    }\n\
    if (roiMode === \'track\') {\n\
      exactKeys(selection, \'params.roi_selection\', TRACK_SELECTION_KEYS);\n\
      digest(selection.source_result_id, \'params.roi_selection.source_result_id\');\n\
      if (selection.source_result_path !== null) {\n\
        string(selection.source_result_path, \'params.roi_selection.source_result_path\', 16384, false);\n\
      }\n\
      array(selection.track_ids, \'params.roi_selection.track_ids\', 1, 8)\n\
        .forEach((value, index) => integer(value, \'params.roi_selection.track_ids[\' + index + \']\', 0, 1e9));\n\
      enumValue(\n\
        selection.geometry,\n\
        \'params.roi_selection.geometry\',\n\
        new Set([\'principal_axis\', \'smoothed_track_path\', \'track_shape\']),\n\
      );\n\
      const fields = array(selection.coordinate_fields, \'params.roi_selection.coordinate_fields\', 2, 2);\n\
      if (fields[0] !== \'y_px\' || fields[1] !== \'x_px\') {\n\
        fail(\'params.roi_selection.coordinate_fields must be ["y_px","x_px"].\');\n\
      }\n\
      if (typeof selection.include_gap_points !== \'boolean\') {\n\
        fail(\'params.roi_selection.include_gap_points must be boolean.\');\n\
      }\n\
      if (selection.extend_px !== null) {\n\
        finite(selection.extend_px, \'params.roi_selection.extend_px\', 0, 1e6);\n\
      }\n\
      finite(selection.extend_fraction, \'params.roi_selection.extend_fraction\', 0, 100);\n\
      if (typeof selection.sample_all_frames !== \'boolean\') {\n\
        fail(\'params.roi_selection.sample_all_frames must be boolean.\');\n\
      }\n\
      return;\n\
    }\n\
    exactKeys(selection, \'params.roi_selection\', AUTO_SELECTION_KEYS);\n\
    const ridge = exactKeys(\n\
      selection.ridge,\n\
      \'params.roi_selection.ridge\',\n\
      RIDGE_KEYS,\n\
    );\n\
    integer(selection.n_lines_requested, \'params.roi_selection.n_lines_requested\', 1, MAX_ROIS);\n\
    finite(selection.extend_px, \'params.roi_selection.extend_px\', 0, 1e6);\n\
    if (typeof selection.straight !== \'boolean\') fail(\'params.roi_selection.straight must be boolean.\');\n\
    finite(selection.min_separation_px, \'params.roi_selection.min_separation_px\', 0, 1e6);\n\
    enumValue(ridge.method, \'params.roi_selection.ridge.method\', new Set([\'sato\', \'frangi\', \'meijering\']));\n\
    array(ridge.sigmas_px, \'params.roi_selection.ridge.sigmas_px\', 1, 128)\n\
      .forEach((value, index) => finite(value, \'params.roi_selection.ridge.sigmas_px[\' + index + \']\', Number.MIN_VALUE, 1e6));\n\
    if (ridge.black_ridges !== false) fail(\'params.roi_selection.ridge.black_ridges must be false.\');\n\
    finite(ridge.threshold_value, \'params.roi_selection.ridge.threshold_value\', -1e30, 1e30);\n\
    if (\n\
      ridge.threshold_spec !== null &&\n\
      typeof ridge.threshold_spec !== \'string\' &&\n\
      typeof ridge.threshold_spec !== \'number\'\n\
    ) {\n\
      fail(\'params.roi_selection.ridge.threshold_spec must be null, string, or number.\');\n\
    }\n\
    if (typeof ridge.threshold_spec === \'number\') {\n\
      finite(ridge.threshold_spec, \'params.roi_selection.ridge.threshold_spec\', -1e30, 1e30);\n\
    } else if (typeof ridge.threshold_spec === \'string\') {\n\
      string(ridge.threshold_spec, \'params.roi_selection.ridge.threshold_spec\', 512, true);\n\
    }\n\
    finite(ridge.noise_floor_sd, \'params.roi_selection.ridge.noise_floor_sd\', 0, 1e30);\n\
    finite(ridge.min_length_px, \'params.roi_selection.ridge.min_length_px\', 0, 1e9);\n\
    integer(ridge.min_size_px, \'params.roi_selection.ridge.min_size_px\', 1, 1e9);\n\
    finite(ridge.simplify_eps_px, \'params.roi_selection.ridge.simplify_eps_px\', 0, 1e9);\n\
  }\n\
\n\
  function validateParams(params) {\n\
    exactKeys(\n\
      params,\n\
      \'params\',\n\
      Object.hasOwn(params, \'execution\')\n\
        ? PARAM_KEYS\n\
        : PARAM_KEYS.filter(key => key !== \'execution\'),\n\
    );\n\
    const roiMode = enumValue(params.roi_mode, \'params.roi_mode\', new Set([\'line\', \'track\', \'auto\']));\n\
    enumValue(params.projection, \'params.projection\', PROJECTIONS);\n\
    finite(params.width_px, \'params.width_px\', Number.MIN_VALUE, 100_000);\n\
    finite(params.step_px, \'params.step_px\', Number.MIN_VALUE, 100_000);\n\
    enumValue(params.interpolation, \'params.interpolation\', INTERPOLATIONS);\n\
    enumValue(params.reduce, \'params.reduce\', REDUCERS);\n\
    if (params.image_stage !== \'loaded\') fail(\'params.image_stage must be "loaded".\');\n\
    integer(params.channel, \'params.channel\', 0, 100_000);\n\
    if (Object.hasOwn(params, \'execution\')) {\n\
      const execution = exactKeys(params.execution, \'params.execution\', EXECUTION_KEYS);\n\
      string(execution.semantic_version, \'params.execution.semantic_version\', 64, true);\n\
      if (execution.source_revision !== null) {\n\
        string(execution.source_revision, \'params.execution.source_revision\', 40, true);\n\
        if (!/^[a-f0-9]{40}$/u.test(execution.source_revision)) {\n\
          fail(\'params.execution.source_revision must be a 40-character Git hash or null.\');\n\
        }\n\
      }\n\
      if (execution.source_dirty !== null && typeof execution.source_dirty !== \'boolean\') {\n\
        fail(\'params.execution.source_dirty must be boolean or null.\');\n\
      }\n\
      for (const key of [\'source_tree_sha256\', \'parameter_profile_sha256\']) {\n\
        string(execution[key], \'params.execution.\' + key, 64, true);\n\
        if (!/^[a-f0-9]{64}$/u.test(execution[key])) {\n\
          fail(\'params.execution.\' + key + \' must be a SHA-256 hex digest.\');\n\
        }\n\
      }\n\
      for (const key of [\'python_version\', \'platform\', \'implementation\']) {\n\
        string(execution[key], \'params.execution.\' + key, 4096, true);\n\
      }\n\
      const dependencies = object(execution.dependencies, \'params.execution.dependencies\');\n\
      if (Object.keys(dependencies).length === 0) {\n\
        fail(\'params.execution.dependencies must be non-empty.\');\n\
      }\n\
      for (const [name, version] of Object.entries(dependencies)) {\n\
        string(name, \'params.execution dependency name\', 256, true);\n\
        if (version !== null) string(version, \'params.execution.dependencies.\' + name, 256, true);\n\
      }\n\
    }\n\
    validateRoiSelection(params.roi_selection, roiMode);\n\
  }\n\
\n\
  function strictBase64(value, path, maxBytes) {\n\
    string(value, path, Math.ceil(maxBytes / 3) * 4 + 8, true);\n\
    // Linear checks only. The former single pattern repeated a group with `*`\n\
    // across the whole payload, and V8 recursed once per group: a valid\n\
    // 1500 × 1589 ROI (2.4M floats, 12.7 MB of base64, inside the contract\'s\n\
    // 8M-per-ROI limit) failed to open with "Maximum call stack size exceeded".\n\
    // Same rule: whole quartets of the base64 alphabet, with \'=\' only as one\n\
    // or two trailing padding characters.\n\
    const pad = value.indexOf(\'=\');\n\
    if (\n\
      value.length % 4 !== 0 ||\n\
      /[^A-Za-z0-9+/=]/.test(value) ||\n\
      (pad >= 0 && (pad < value.length - 2 || /[^=]/.test(value.slice(pad)) ||\n\
        (\'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/\'.indexOf(value[pad - 1]) &\n\
          (value.length - pad === 2 ? 15 : 3))))\n\
    ) {\n\
      fail(path + \' is not canonical base64.\');\n\
    }\n\
    let binary;\n\
    try {\n\
      binary = atob(value);\n\
    } catch {\n\
      fail(path + \' could not be decoded.\');\n\
    }\n\
    if (binary.length > maxBytes) fail(path + \' exceeds the decoded byte limit.\');\n\
    const bytes = new Uint8Array(binary.length);\n\
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);\n\
    return bytes;\n\
  }\n\
\n\
  function validateProjection(projection, source) {\n\
    exactKeys(projection, \'projection\', PROJECTION_KEYS);\n\
    enumValue(projection.method, \'projection.method\', PROJECTIONS);\n\
    if (projection.image_stage !== \'loaded\') fail(\'projection.image_stage must be "loaded".\');\n\
    integer(projection.width_px, \'projection.width_px\', 1, 100_000);\n\
    integer(projection.height_px, \'projection.height_px\', 1, 100_000);\n\
    if (projection.width_px * projection.height_px > MAX_PROJECTION_PIXELS) {\n\
      fail(\n\
        \'projection dimensions exceed the decoded-pixel limit of \' +\n\
        MAX_PROJECTION_PIXELS + \' pixels.\',\n\
      );\n\
    }\n\
    if (projection.width_px !== source.width_px || projection.height_px !== source.height_px) {\n\
      fail(\'projection dimensions must match source dimensions.\');\n\
    }\n\
    if (projection.encoding !== \'png\') fail(\'projection.encoding must be "png".\');\n\
    digest(projection.sha256, \'projection.sha256\');\n\
    string(projection.data_url, \'projection.data_url\', Math.ceil(MAX_PNG_BYTES / 3) * 4 + 64, false);\n\
    const prefix = \'data:image/png;base64,\';\n\
    if (!projection.data_url.startsWith(prefix)) {\n\
      fail(\'projection.data_url must be a base64 PNG data URL.\');\n\
    }\n\
    const bytes = strictBase64(\n\
      projection.data_url.slice(prefix.length),\n\
      \'projection.data_url\',\n\
      MAX_PNG_BYTES,\n\
    );\n\
    if (\n\
      bytes.length < 24 ||\n\
      bytes[0] !== 137 || bytes[1] !== 80 || bytes[2] !== 78 || bytes[3] !== 71 ||\n\
      bytes[4] !== 13 || bytes[5] !== 10 || bytes[6] !== 26 || bytes[7] !== 10\n\
    ) {\n\
      fail(\'projection.data_url does not contain a PNG file.\');\n\
    }\n\
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);\n\
    if (\n\
      view.getUint32(16, false) !== projection.width_px ||\n\
      view.getUint32(20, false) !== projection.height_px\n\
    ) {\n\
      fail(\'projection PNG dimensions do not match projection metadata.\');\n\
    }\n\
    const contrast = exactKeys(\n\
      projection.contrast,\n\
      \'projection.contrast\',\n\
      CONTRAST_KEYS,\n\
    );\n\
    finite(contrast.lo, \'projection.contrast.lo\', -1e30, 1e30);\n\
    finite(contrast.hi, \'projection.contrast.hi\', -1e30, 1e30);\n\
    if (!(contrast.hi > contrast.lo)) fail(\'projection.contrast.hi must be greater than lo.\');\n\
    if (typeof contrast.invert !== \'boolean\') fail(\'projection.contrast.invert must be boolean.\');\n\
    return bytes;\n\
  }\n\
\n\
  function pointList(value, path, min, max, source) {\n\
    const points = array(value, path, min, max);\n\
    for (let index = 0; index < points.length; index++) {\n\
      const point = array(points[index], path + \'[\' + index + \']\', 2, 2);\n\
      finite(point[0], path + \'[\' + index + \'][0]\', 0, source.height_px - 1);\n\
      finite(point[1], path + \'[\' + index + \'][1]\', 0, source.width_px - 1);\n\
    }\n\
    return points;\n\
  }\n\
\n\
  function validateAxes(axes, shape, roi, source) {\n\
    if (axes === undefined) fail(\'roi.axes is required.\');\n\
    exactKeys(axes, \'roi.axes\', AXES_KEYS);\n\
    const distance = exactKeys(\n\
      axes.distance,\n\
      \'roi.axes.distance\',\n\
      AXIS_KEYS,\n\
    );\n\
    const time = exactKeys(axes.time, \'roi.axes.time\', AXIS_KEYS);\n\
    enumValue(distance.unit, \'roi.axes.distance.unit\', new Set([\'µm\', \'px\']));\n\
    enumValue(time.unit, \'roi.axes.time.unit\', new Set([\'s\', \'frame\']));\n\
    if (typeof distance.physical !== \'boolean\' || typeof time.physical !== \'boolean\') {\n\
      fail(\'roi.axes physical fields must be boolean.\');\n\
    }\n\
    if (distance.physical !== (distance.unit === \'µm\')) {\n\
      fail(\'roi.axes.distance physical flag and unit disagree.\');\n\
    }\n\
    if (time.physical !== (time.unit === \'s\')) {\n\
      fail(\'roi.axes.time physical flag and unit disagree.\');\n\
    }\n\
    const dv = array(distance.values, \'roi.axes.distance.values\', shape[1], shape[1]);\n\
    const tv = array(time.values, \'roi.axes.time.values\', shape[0], shape[0]);\n\
    for (let i = 0; i < dv.length; i++) {\n\
      finite(dv[i], \'roi.axes.distance.values[\' + i + \']\', -1e30, 1e30);\n\
      if (i === 0 && Math.abs(dv[i]) > 1e-9) fail(\'roi.axes.distance.values must start at 0.\');\n\
      if (i && !(dv[i] > dv[i - 1])) fail(\'roi.axes.distance.values must be strictly increasing.\');\n\
    }\n\
    for (let i = 0; i < tv.length; i++) {\n\
      finite(tv[i], \'roi.axes.time.values[\' + i + \']\', -1e30, 1e30);\n\
      if (i && !(tv[i] > tv[i - 1])) fail(\'roi.axes.time.values must be strictly increasing.\');\n\
    }\n\
    const spatial = physicalAxis(source.pixel_size_um, source.pixel_size_calibration_source);\n\
    const temporal = physicalAxis(source.frame_interval_s, source.frame_interval_calibration_source);\n\
    if (distance.physical && !spatial) fail(\'Physical distance axis requires calibrated source.pixel_size_um.\');\n\
    if (time.physical && !temporal) fail(\'Physical time axis requires calibrated source.frame_interval_s.\');\n\
    for (let i = 0; i < dv.length; i++) {\n\
      const expected = i * roi.step_px * (distance.physical ? source.pixel_size_um : 1);\n\
      const tolerance = Math.max(1e-7, Math.abs(expected) * 1e-6);\n\
      if (Math.abs(dv[i] - expected) > tolerance) {\n\
        fail(\'roi.axes.distance.values disagree with roi.step_px and calibration.\');\n\
      }\n\
    }\n\
    for (let i = 0; i < tv.length; i++) {\n\
      const expected = roi.sampling.frame_indices[i] * (time.physical ? source.frame_interval_s : 1);\n\
      const tolerance = Math.max(1e-7, Math.abs(expected) * 1e-6);\n\
      if (Math.abs(tv[i] - expected) > tolerance) {\n\
        fail(\'roi.axes.time.values disagree with frame_indices and calibration.\');\n\
      }\n\
    }\n\
    return axes;\n\
  }\n\
\n\
  function validateInsetMovie(roi, path, source, remainingBytes) {\n\
    const movie = exactKeys(roi.inset_movie, path, [\n\
      \'bounds_yx\', \'data_base64\', \'height_px\', \'row_stride\', \'sha256\', \'width_px\',\n\
    ]);\n\
    const [top, left, bottom, right] = array(movie.bounds_yx, path + \'.bounds_yx\', 4, 4)\n\
      .map((value) => integer(value, path + \'.bounds_yx edge\', 0, 100_000));\n\
    const h = bottom - top;\n\
    const w = right - left;\n\
    if (h <= 0 || w <= 0 || bottom > source.height_px || right > source.width_px ||\n\
        roi.vertices_yx.some(([y, x]) => y + 0.5 < top || y + 0.5 >= bottom || x + 0.5 < left || x + 0.5 >= right)) {\n\
      fail(path + \'.bounds_yx must contain the line inside the source image.\');\n\
    }\n\
    const longSide = Math.max(h, w);\n\
    const limit = Math.min(longSide, INSET_MOVIE_LONG_SIDE_PX);\n\
    const displaySize = (size) => Math.max(1, Math.round(size * limit / longSide));\n\
    if (movie.height_px !== displaySize(h) || movie.width_px !== displaySize(w)) {\n\
      fail(path + \' dimensions disagree with its crop.\');\n\
    }\n\
    const last = roi.sampling.shape[0] - 1;\n\
    const stride = integer(movie.row_stride, path + \'.row_stride\', 1, Math.max(1, last));\n\
    const count = Math.ceil(last / stride) + 1;\n\
    const length = count * movie.height_px * movie.width_px;\n\
    if (length > remainingBytes) fail(path + \' exceeds the record’s decoded byte limit.\');\n\
    digest(movie.sha256, path + \'.sha256\');\n\
    const bytes = strictBase64(movie.data_base64, path + \'.data_base64\', length);\n\
    if (bytes.byteLength !== length) fail(path + \'.data_base64 length disagrees with its dimensions and stride.\');\n\
    return {\n\
      bytes, count, stride, last,\n\
      width: movie.width_px, height: movie.height_px, view: { x: left, y: top, w, h },\n\
    };\n\
  }\n\
\n\
  function validateRoi(roi, index, source, seenIds, remainingInsetBytes) {\n\
    const path = \'rois[\' + index + \']\';\n\
    exactKeys(roi, path, ROI_KEYS, [\'inset_movie\', \'mark_name\']);\n\
    integer(roi.id, path + \'.id\', 0, 1e9);\n\
    if (seenIds.has(roi.id)) fail(\'ROI ids must be unique.\');\n\
    seenIds.add(roi.id);\n\
    string(roi.label, path + \'.label\', 1024, false);\n\
    enumValue(roi.source, path + \'.source\', ROI_SOURCES);\n\
    if (Object.hasOwn(roi, \'mark_name\')) {\n\
      const name = string(roi.mark_name, path + \'.mark_name\', 64, false);\n\
      if (/[\\s·\\p{Cc}\\p{Cf}\\p{Cs}]/u.test(name) || roi.source !== \'manual\') {\n\
        fail(path + \'.mark_name must be a single mark name on a manual line.\');\n\
      }\n\
    }\n\
    enumValue(roi.review_status, path + \'.review_status\', REVIEW_STATES);\n\
    if (roi.source_track_id !== null) {\n\
      integer(roi.source_track_id, path + \'.source_track_id\', 0, 1e9);\n\
    }\n\
    pointList(roi.vertices_yx, path + \'.vertices_yx\', 2, 100_000, source);\n\
    const sampling = exactKeys(\n\
      roi.sampling,\n\
      path + \'.sampling\',\n\
      SAMPLING_KEYS,\n\
    );\n\
    const shape = array(sampling.shape, path + \'.sampling.shape\', 2, 2);\n\
    const rows = integer(shape[0], path + \'.sampling.shape[0]\', 1, source.n_frames);\n\
    const cols = integer(\n\
      shape[1],\n\
      path + \'.sampling.shape[1]\',\n\
      2,\n\
      MAX_FLOATS_PER_ROI,\n\
    );\n\
    if (rows * cols > MAX_FLOATS_PER_ROI) {\n\
      fail(path + \'.sampling.shape exceeds the per-ROI sample limit.\');\n\
    }\n\
    pointList(roi.coords_yx, path + \'.coords_yx\', cols, cols, source);\n\
    finite(roi.width_px, path + \'.width_px\', Number.MIN_VALUE, 100_000);\n\
    finite(roi.step_px, path + \'.step_px\', Number.MIN_VALUE, 100_000);\n\
    finite(roi.length_px, path + \'.length_px\', 0, 1e10);\n\
    const expectedLength = (cols - 1) * roi.step_px;\n\
    if (Math.abs(roi.length_px - expectedLength) > Math.max(1e-12, expectedLength * 1e-12)) {\n\
      fail(path + \'.length_px does not match sampling shape and step_px.\');\n\
    }\n\
    enumValue(roi.growth_direction, path + \'.growth_direction\', DIRECTIONS);\n\
    enumValue(\n\
      roi.direction_source,\n\
      path + \'.direction_source\',\n\
      new Set([\'track_motion\', \'reviewer\', \'unknown\']),\n\
    );\n\
    const frames = array(sampling.frame_indices, path + \'.sampling.frame_indices\', rows, rows);\n\
    for (let i = 0; i < frames.length; i++) {\n\
      integer(frames[i], path + \'.sampling.frame_indices[\' + i + \']\', 0, source.n_frames - 1);\n\
      if (i && frames[i] <= frames[i - 1]) {\n\
        fail(path + \'.sampling.frame_indices must be strictly increasing.\');\n\
      }\n\
    }\n\
    enumValue(sampling.interpolation, path + \'.sampling.interpolation\', INTERPOLATIONS);\n\
    enumValue(sampling.reduce, path + \'.sampling.reduce\', REDUCERS);\n\
    if (sampling.dtype !== \'float32-le\') fail(path + \'.sampling.dtype must be "float32-le".\');\n\
    const expectedBytes = rows * cols * 4;\n\
    integer(\n\
      sampling.byte_count,\n\
      path + \'.sampling.byte_count\',\n\
      4,\n\
      MAX_FLOATS_PER_ROI * 4,\n\
    );\n\
    if (sampling.byte_count !== expectedBytes) fail(path + \'.sampling.byte_count does not match shape.\');\n\
    digest(sampling.intensity_sha256, path + \'.sampling.intensity_sha256\');\n\
    const bytes = strictBase64(\n\
      sampling.data_base64,\n\
      path + \'.sampling.data_base64\',\n\
      expectedBytes,\n\
    );\n\
    if (bytes.byteLength !== expectedBytes) {\n\
      fail(path + \'.sampling.data_base64 byte size does not match shape.\');\n\
    }\n\
    const display = exactKeys(\n\
      sampling.display,\n\
      path + \'.sampling.display\',\n\
      DISPLAY_KEYS,\n\
    );\n\
    finite(display.lo, path + \'.sampling.display.lo\', -1e30, 1e30);\n\
    finite(display.hi, path + \'.sampling.display.hi\', -1e30, 1e30);\n\
    if (!(display.hi > display.lo)) fail(path + \'.sampling.display.hi must be greater than lo.\');\n\
    if (typeof display.invert !== \'boolean\') fail(path + \'.sampling.display.invert must be boolean.\');\n\
    const floatBytes = bytes.slice();\n\
    const intensity = new Float32Array(rows * cols);\n\
    const view = new DataView(floatBytes.buffer, floatBytes.byteOffset, floatBytes.byteLength);\n\
    for (let i = 0; i < intensity.length; i++) {\n\
      const value = view.getFloat32(i * 4, true);\n\
      if (!Number.isFinite(value)) fail(path + \'.sampling contains NaN or Infinity.\');\n\
      intensity[i] = value;\n\
    }\n\
    validateAxes(roi.axes, [rows, cols], roi, source);\n\
    const movie = Object.hasOwn(roi, \'inset_movie\')\n\
      ? validateInsetMovie(roi, path + \'.inset_movie\', source, remainingInsetBytes) : null;\n\
    return { bytes: floatBytes, intensity, rows, cols, movie };\n\
  }\n\
\n\
  function validateExistingMeasurement(measurement, index, doc, roiById) {\n\
    const path = \'measurements[\' + index + \']\';\n\
    exactKeys(measurement, path, MEASUREMENT_KEYS);\n\
    string(measurement.id, path + \'.id\', 1024, false);\n\
    integer(measurement.roi_id, path + \'.roi_id\', 0, 1e9);\n\
    const roi = roiById.get(measurement.roi_id);\n\
    if (!roi) fail(path + \' references an unknown ROI.\');\n\
    if (roi.review_status !== \'accepted\') fail(path + \' references an ROI that is not accepted.\');\n\
    if (measurement.source !== \'python\') fail(path + \'.source must be "python".\');\n\
    enumValue(\n\
      measurement.classification,\n\
      path + \'.classification\',\n\
      new Set([\'unclassified\', \'growth\', \'pause\', \'shrink\']),\n\
    );\n\
    if (roi.growth_direction === \'unknown\' && measurement.classification !== \'unclassified\') {\n\
      fail(path + \' must remain unclassified while ROI direction is unknown.\');\n\
    }\n\
    if (\n\
      doc.observation.marker_mode === \'comet\' &&\n\
      (measurement.classification === \'pause\' || measurement.classification === \'shrink\')\n\
    ) {\n\
      fail(path + \' makes a phase claim that comet pixels do not support.\');\n\
    }\n\
    if (doc.observation.marker_mode === \'unknown\' && measurement.classification !== \'unclassified\') {\n\
      fail(path + \' must remain unclassified when marker mode is unknown.\');\n\
    }\n\
    const classificationNote = measurement.classification_note === undefined\n\
      ? \'\'\n\
      : string(measurement.classification_note, path + \'.classification_note\', 2000, true);\n\
    if (measurement.classification === \'pause\' && !classificationNote.trim()) {\n\
      fail(path + \'.classification_note is required for a pause classification.\');\n\
    }\n\
    const shape = roi.sampling.shape;\n\
    const endpoints = {};\n\
    const closeValue = (actual, expected, fieldPath) => {\n\
      if (expected === null) {\n\
        if (actual !== null) fail(fieldPath + \' must be null.\');\n\
        return;\n\
      }\n\
      finite(actual, fieldPath, -1e30, 1e30);\n\
      if (Math.abs(actual - expected) > Math.max(1e-9, Math.abs(expected) * 1e-9)) {\n\
        fail(fieldPath + \' contains stale endpoint arithmetic.\');\n\
      }\n\
    };\n\
    for (const name of [\'start\', \'end\']) {\n\
      const endpointPath = path + \'.\' + name;\n\
      const endpoint = exactKeys(measurement[name], endpointPath, ENDPOINT_KEYS);\n\
      const row = finite(endpoint.row, path + \'.\' + name + \'.row\', 0, shape[0] - 1);\n\
      const column = finite(endpoint.column, path + \'.\' + name + \'.column\', 0, shape[1] - 1);\n\
      const expectedFrame = interpolate(roi.sampling.frame_indices, row);\n\
      const expectedDistance = column * roi.step_px;\n\
      finite(endpoint.frame, path + \'.\' + name + \'.frame\', 0, doc.source.n_frames - 1);\n\
      finite(endpoint.distance_px, path + \'.\' + name + \'.distance_px\', 0, roi.length_px + roi.step_px);\n\
      if (Math.abs(endpoint.frame - expectedFrame) > 1e-6) {\n\
        fail(path + \'.\' + name + \'.frame disagrees with its row.\');\n\
      }\n\
      if (Math.abs(endpoint.distance_px - expectedDistance) > 1e-6) {\n\
        fail(path + \'.\' + name + \'.distance_px disagrees with its column.\');\n\
      }\n\
      closeValue(\n\
        endpoint.distance_um,\n\
        doc.source.pixel_size_um === null\n\
          ? null\n\
          : expectedDistance * doc.source.pixel_size_um,\n\
        endpointPath + \'.distance_um\',\n\
      );\n\
      closeValue(\n\
        endpoint.time_s,\n\
        doc.source.frame_interval_s === null\n\
          ? null\n\
          : expectedFrame * doc.source.frame_interval_s,\n\
        endpointPath + \'.time_s\',\n\
      );\n\
      endpoints[name] = { row, column, frame: expectedFrame, distance_px: expectedDistance };\n\
    }\n\
    if (!(endpoints.end.frame > endpoints.start.frame)) {\n\
      fail(path + \' must end later in time than it starts.\');\n\
    }\n\
    const elapsed = endpoints.end.frame - endpoints.start.frame;\n\
    const displacement = endpoints.end.distance_px - endpoints.start.distance_px;\n\
    const slope = displacement / elapsed;\n\
    const pixelSize = doc.source.pixel_size_um;\n\
    const frameInterval = doc.source.frame_interval_s;\n\
    const expectedDurationS = frameInterval === null ? null : elapsed * frameInterval;\n\
    const expectedDistanceUm = pixelSize === null ? null : displacement * pixelSize;\n\
    const expectedSpeed = pixelSize === null || frameInterval === null\n\
      ? null\n\
      : slope * pixelSize * 60 / frameInterval;\n\
    const rate = pixelSize !== null && frameInterval !== null\n\
      ? { value: expectedSpeed, unit: \'µm/min\' }\n\
      : pixelSize !== null\n\
        ? { value: slope * pixelSize, unit: \'µm/frame\' }\n\
        : frameInterval !== null\n\
          ? { value: slope * 60 / frameInterval, unit: \'px/min\' }\n\
          : { value: slope, unit: \'px/frame\' };\n\
    const growthSign = roi.growth_direction === \'start_to_end\'\n\
      ? 1\n\
      : roi.growth_direction === \'end_to_start\' ? -1 : null;\n\
    const expectedGrowthSlope = growthSign === null ? null : slope * growthSign;\n\
    const expectedGrowthRate = growthSign === null\n\
      ? null\n\
      : { value: rate.value * growthSign, unit: rate.unit };\n\
    if (\n\
      (measurement.classification === \'growth\' && !(expectedGrowthSlope > 0)) ||\n\
      (measurement.classification === \'shrink\' && !(expectedGrowthSlope < 0))\n\
    ) {\n\
      fail(path + \' classification contradicts its growth-axis slope.\');\n\
    }\n\
    finite(measurement.elapsed_frames, path + \'.elapsed_frames\', Number.MIN_VALUE, 1e10);\n\
    finite(measurement.distance_px, path + \'.distance_px\', -1e10, 1e10);\n\
    finite(measurement.slope_px_per_frame, path + \'.slope_px_per_frame\', -1e10, 1e10);\n\
    if (\n\
      Math.abs(measurement.elapsed_frames - elapsed) > 1e-6 ||\n\
      Math.abs(measurement.distance_px - displacement) > 1e-6 ||\n\
      Math.abs(measurement.slope_px_per_frame - slope) > 1e-6\n\
    ) {\n\
      fail(path + \' contains stale endpoint arithmetic.\');\n\
    }\n\
    const close = (actual, expected, field) =>\n\
      closeValue(actual, expected, path + \'.\' + field);\n\
    close(measurement.duration_s, expectedDurationS, \'duration_s\');\n\
    close(measurement.distance_um, expectedDistanceUm, \'distance_um\');\n\
    close(measurement.speed_um_min, expectedSpeed, \'speed_um_min\');\n\
    close(\n\
      measurement.growth_axis_slope_px_per_frame,\n\
      expectedGrowthSlope,\n\
      \'growth_axis_slope_px_per_frame\',\n\
    );\n\
    close(\n\
      measurement.growth_axis_speed_um_min,\n\
      growthSign === null || expectedSpeed === null ? null : expectedSpeed * growthSign,\n\
      \'growth_axis_speed_um_min\',\n\
    );\n\
    const validateRate = (actual, expected, field) => {\n\
      if (expected === null) {\n\
        if (actual !== null) fail(path + \'.\' + field + \' must be null.\');\n\
        return;\n\
      }\n\
      exactKeys(actual, path + \'.\' + field, RATE_KEYS);\n\
      if (actual.unit !== expected.unit) fail(path + \'.\' + field + \'.unit is invalid.\');\n\
      close(actual.value, expected.value, field + \'.value\');\n\
    };\n\
    validateRate(measurement.rate, rate, \'rate\');\n\
    validateRate(measurement.growth_axis_rate, expectedGrowthRate, \'growth_axis_rate\');\n\
    return {\n\
      id: measurement.id,\n\
      roi_id: measurement.roi_id,\n\
      source: \'reviewer\',\n\
      classification: measurement.classification,\n\
      classification_note: classificationNote,\n\
      start: endpoints.start,\n\
      end: endpoints.end,\n\
      authoritative: measurement,\n\
    };\n\
  }\n\
\n\
  // Automatic streak measurements (auto_measurements). Optional: older records\n\
  // have none. Checked for shape only; Python owns the arithmetic.\n\
  const AUTO_STATUSES = new Set([\'auto\', \'accepted\', \'rejected\']);\n\
  // QC codes shown on the first screen, in a biologist\'s words.\n\
  const FIRST_SCREEN_QC = {\n\
    single_frame_no_time_axis: \'One frame only: no time axis, so no speed.\',\n\
    no_calibration: \'Not fully calibrated: speeds are in pixels or frames.\',\n\
    // A requested track with no path says why in its own sentence.\n\
    track_path_refused: null,\n\
  };\n\
  function validateAutoMeasurements(auto, doc) {\n\
    object(auto, \'auto_measurements\');\n\
    string(auto.method, \'auto_measurements.method\', 128, false);\n\
    const roiIds = new Set(doc.rois.map((roi) => roi.id));\n\
    if (Object.hasOwn(auto, \'lines\')) {\n\
      const lines = array(auto.lines, \'auto_measurements.lines\', 0, MAX_ROIS);\n\
      for (const [index, roi] of doc.rois.entries()) {\n\
        if (roi.mark_name !== undefined &&\n\
            (lines[index]?.roi_id !== roi.id || lines[index]?.letter !== roi.mark_name)) {\n\
          fail(\'auto_measurements.lines must preserve each mark_name.\');\n\
        }\n\
      }\n\
    }\n\
    const ids = new Set();\n\
    array(auto.segments, \'auto_measurements.segments\', 0, 400).forEach((segment, index) => {\n\
      const path = \'auto_measurements.segments[\' + index + \']\';\n\
      object(segment, path);\n\
      string(segment.id, path + \'.id\', 128, false);\n\
      if (ids.has(segment.id)) fail(path + \'.id is duplicated.\');\n\
      ids.add(segment.id);\n\
      if (!roiIds.has(segment.roi_id)) fail(path + \'.roi_id names no ROI.\');\n\
      enumValue(segment.status, path + \'.status\', AUTO_STATUSES);\n\
      for (const end of [\'start\', \'end\']) {\n\
        object(segment[end], path + \'.\' + end);\n\
        finite(segment[end].row, path + \'.\' + end + \'.row\');\n\
        finite(segment[end].column, path + \'.\' + end + \'.column\');\n\
      }\n\
      object(segment.rate, path + \'.rate\');\n\
      finite(segment.rate.value, path + \'.rate.value\');\n\
      string(segment.rate.unit, path + \'.rate.unit\', 16, false);\n\
      object(segment.quality, path + \'.quality\');\n\
      if (typeof segment.quality.passes !== \'boolean\') fail(path + \'.quality.passes must be boolean.\');\n\
    });\n\
    array(auto.rois, \'auto_measurements.rois\', 0, MAX_ROIS);\n\
    object(auto.pooled, \'auto_measurements.pooled\');\n\
    return auto;\n\
  }\n\
\n\
  function validateDocument(documentValue) {\n\
    const hasAuto = isPlainObject(documentValue) &&\n\
      Object.prototype.hasOwnProperty.call(documentValue, \'auto_measurements\');\n\
    const doc = exactKeys(\n\
      documentValue,\n\
      \'document\',\n\
      hasAuto ? [...ROOT_KEYS, \'auto_measurements\'].sort() : ROOT_KEYS,\n\
    );\n\
    if (doc.schema !== SCHEMA) fail(\'document.schema must be "\' + SCHEMA + \'".\');\n\
    string(doc.mtrack_version, \'document.mtrack_version\', 128, false);\n\
    isoTimestamp(doc.generated_at, \'document.generated_at\');\n\
    digest(doc.kymograph_id, \'document.kymograph_id\');\n\
    validateSource(doc.source);\n\
    exactKeys(doc.observation, \'observation\', OBSERVATION_KEYS);\n\
    enumValue(doc.observation.marker_mode, \'observation.marker_mode\', MARKERS);\n\
    enumValue(doc.observation.end, \'observation.end\', ENDS);\n\
    validateParams(doc.params);\n\
    if (doc.params.execution && doc.params.execution.semantic_version !== doc.mtrack_version) {\n\
      fail(\'params.execution.semantic_version must match document.mtrack_version.\');\n\
    }\n\
    if (doc.params.channel !== doc.source.channel) {\n\
      fail(\'params.channel must match source.channel.\');\n\
    }\n\
    for (const [valueKey, sourceKey] of [\n\
      [\'pixel_size_um\', \'pixel_size_calibration_source\'],\n\
      [\'frame_interval_s\', \'frame_interval_calibration_source\'],\n\
    ]) {\n\
      const assumed = doc.source[sourceKey] === \'assumed\';\n\
      if ((doc.source[valueKey] === null) !== assumed) {\n\
        fail(\'source.\' + valueKey + \' must be null exactly when \' + sourceKey + \' is assumed.\');\n\
      }\n\
    }\n\
    const axisSources = [\n\
      doc.source.pixel_size_calibration_source,\n\
      doc.source.frame_interval_calibration_source,\n\
    ];\n\
    const expectedAggregate = axisSources.includes(\'assumed\')\n\
      ? \'assumed\'\n\
      : axisSources.includes(\'user\') ? \'user\' : \'metadata\';\n\
    if (doc.source.calibration_source !== expectedAggregate) {\n\
      fail(\'source.calibration_source disagrees with per-axis provenance.\');\n\
    }\n\
    const projectionBytes = validateProjection(doc.projection, doc.source);\n\
    if (doc.projection.method !== doc.params.projection) {\n\
      fail(\'projection.method must match params.projection.\');\n\
    }\n\
    const rois = array(doc.rois, \'rois\', 1, MAX_ROIS);\n\
    const decoded = [];\n\
    const seenIds = new Set();\n\
    let totalBytes = projectionBytes.byteLength;\n\
    let totalFloats = 0;\n\
    let remainingInsetBytes = MAX_INSET_MOVIE_BYTES;\n\
    for (let i = 0; i < rois.length; i++) {\n\
      const value = validateRoi(rois[i], i, doc.source, seenIds, remainingInsetBytes);\n\
      totalBytes += value.bytes.byteLength;\n\
      totalFloats += value.intensity.length;\n\
      remainingInsetBytes -= value.movie?.bytes.byteLength ?? 0;\n\
      if (totalFloats > MAX_FLOATS) fail(\'All ROI arrays together exceed 12,000,000 samples.\');\n\
      if (totalBytes > MAX_TOTAL_BYTES) fail(\'Decoded image data exceeds the artifact memory budget.\');\n\
      decoded.push(value);\n\
    }\n\
    const expectedRoiSource = { line: \'manual\', track: \'track_axis\', auto: \'auto_ridge\' }[\n\
      doc.params.roi_mode\n\
    ];\n\
    for (let i = 0; i < rois.length; i++) {\n\
      const roi = rois[i];\n\
      if (roi.source !== expectedRoiSource) {\n\
        fail(\'rois[\' + i + \'].source does not match params.roi_mode.\');\n\
      }\n\
      if (roi.source === \'track_axis\' && roi.source_track_id === null) {\n\
        fail(\'Track-derived ROIs require source_track_id.\');\n\
      }\n\
      if (roi.source !== \'track_axis\' && roi.source_track_id !== null) {\n\
        fail(\'Only track-derived ROIs may have source_track_id.\');\n\
      }\n\
      if (roi.direction_source === \'track_motion\' && roi.source !== \'track_axis\') {\n\
        fail(\'Only track-derived ROIs may use track_motion direction provenance.\');\n\
      }\n\
      if (roi.growth_direction === \'unknown\' && roi.direction_source !== \'unknown\') {\n\
        fail(\'Unknown ROI direction requires unknown direction provenance.\');\n\
      }\n\
      if (roi.growth_direction !== \'unknown\' && roi.direction_source === \'unknown\') {\n\
        fail(\'Known ROI direction requires direction provenance.\');\n\
      }\n\
      if (roi.sampling.interpolation !== doc.params.interpolation) {\n\
        fail(\'ROI sampling interpolation must match params.interpolation.\');\n\
      }\n\
      if (roi.sampling.reduce !== doc.params.reduce) {\n\
        fail(\'ROI sampling reducer must match params.reduce.\');\n\
      }\n\
      if (roi.width_px !== doc.params.width_px || roi.step_px !== doc.params.step_px) {\n\
        fail(\'ROI width and step must match params.\');\n\
      }\n\
    }\n\
    if (doc.params.roi_mode === \'track\') {\n\
      const allFrames = rois.every((roi) =>\n\
        roi.sampling.frame_indices.length === doc.source.n_frames &&\n\
        roi.sampling.frame_indices.every((frame, index) => frame === index));\n\
      if (doc.params.roi_selection.sample_all_frames !== allFrames) {\n\
        fail(\'params.roi_selection.sample_all_frames disagrees with sampled frame indices.\');\n\
      }\n\
      const sourceTrackIds = rois.map((roi) => roi.source_track_id);\n\
      if (\n\
        new Set(sourceTrackIds).size !== sourceTrackIds.length ||\n\
        (sourceTrackIds.length !== doc.params.roi_selection.track_ids.length &&\n\
          !(doc.params.roi_selection.geometry === \'track_shape\' && sourceTrackIds.length > 0)) ||\n\
        sourceTrackIds.some((id) => !doc.params.roi_selection.track_ids.includes(id))\n\
      ) {\n\
        fail(\'Track selection ids must match ROI source_track_id values exactly.\');\n\
      }\n\
    }\n\
    const measurementValues = array(doc.measurements, \'measurements\', 0, 1_000_000);\n\
    const roiById = new Map(rois.map((roi) => [roi.id, roi]));\n\
    const initialMeasurements = [];\n\
    const measurementIds = new Set();\n\
    for (let i = 0; i < measurementValues.length; i++) {\n\
      const parsed = validateExistingMeasurement(measurementValues[i], i, doc, roiById);\n\
      if (measurementIds.has(parsed.id)) fail(\'Measurement ids must be unique.\');\n\
      measurementIds.add(parsed.id);\n\
      initialMeasurements.push(parsed);\n\
    }\n\
    exactKeys(doc.summary, \'summary\', SUMMARY_KEYS);\n\
    enumValue(doc.summary.status, \'summary.status\', new Set([\'image_only\', \'measured\']));\n\
    integer(doc.summary.n_rois, \'summary.n_rois\', 0, MAX_ROIS);\n\
    integer(doc.summary.n_measurements, \'summary.n_measurements\', 0, 1_000_000);\n\
    if (doc.summary.n_rois !== rois.length) fail(\'summary.n_rois must equal rois.length.\');\n\
    if (doc.summary.n_measurements !== doc.measurements.length) {\n\
      fail(\'summary.n_measurements must equal measurements.length.\');\n\
    }\n\
    if ((doc.measurements.length > 0) !== (doc.summary.status === \'measured\')) {\n\
      fail(\'summary.status must be measured exactly when measurements are present.\');\n\
    }\n\
    object(doc.qc, \'qc\');\n\
    if (\n\
      Object.keys(doc.qc).sort().join(\',\') !==\n\
      \'flags,physical_rate_calibrated,review_complete\'\n\
    ) {\n\
      fail(\'qc must contain exactly physical_rate_calibrated, review_complete, and flags.\');\n\
    }\n\
    if (typeof doc.qc.physical_rate_calibrated !== \'boolean\') {\n\
      fail(\'qc.physical_rate_calibrated must be boolean.\');\n\
    }\n\
    if (typeof doc.qc.review_complete !== \'boolean\') fail(\'qc.review_complete must be boolean.\');\n\
    const flags = array(doc.qc.flags, \'qc.flags\', 0, 10_000);\n\
    flags.forEach((flag, index) => {\n\
      object(flag, \'qc.flags[\' + index + \']\');\n\
      enumValue(flag.level, \'qc.flags[\' + index + \'].level\', new Set([\'info\', \'warn\', \'error\']));\n\
      string(flag.code, \'qc.flags[\' + index + \'].code\', 256, false);\n\
      string(flag.message, \'qc.flags[\' + index + \'].message\', 4096, false);\n\
    });\n\
    const spatial = physicalAxis(doc.source.pixel_size_um, doc.source.pixel_size_calibration_source);\n\
    const temporal = physicalAxis(doc.source.frame_interval_s, doc.source.frame_interval_calibration_source);\n\
    if (doc.qc.physical_rate_calibrated !== (spatial && temporal)) {\n\
      fail(\'qc.physical_rate_calibrated disagrees with per-axis calibration provenance.\');\n\
    }\n\
    const expected = expectedQc(doc, spatial, temporal);\n\
    const flagsMatch = flags.length === expected.flags.length &&\n\
      flags.every((flag, index) => {\n\
        const wanted = expected.flags[index];\n\
        const legacyCalibration = wanted.code === \'no_calibration\' &&\n\
          flag.message === wanted.message.replace(\' are not given.\', \' are null.\');\n\
        return flag.level === wanted.level &&\n\
          flag.code === wanted.code &&\n\
          (flag.message === wanted.message || legacyCalibration) &&\n\
          Object.keys(flag).length === 3;\n\
      });\n\
    if (doc.qc.review_complete !== expected.review_complete || !flagsMatch) {\n\
      fail(\n\
        \'qc must exactly match the warnings derived from calibration, ROI review state, \' +\n\
        \'growth direction, and marker mode.\',\n\
      );\n\
    }\n\
    doc.qc.flags = expected.flags;\n\
    if (hasAuto) validateAutoMeasurements(doc.auto_measurements, doc);\n\
    return { doc, projectionBytes, decoded, spatial, temporal, initialMeasurements };\n\
  }\n\
\n\
  function physicalAxis(value, source) {\n\
    return typeof value === \'number\' && Number.isFinite(value) && value > 0 &&\n\
      (source === \'metadata\' || source === \'user\');\n\
  }\n\
\n\
  function expectedQc(doc, spatial, temporal) {\n\
    const flags = [];\n\
    // Mirrors kymograph._refused_track_ids: requested tracks with no ROI.\n\
    const selection = doc.params.roi_selection;\n\
    if (selection.mode === \'track\' && selection.geometry === \'track_shape\') {\n\
      const drawn = new Set(doc.rois.map((roi) => roi.source_track_id));\n\
      selection.track_ids.filter((id) => !drawn.has(id)).forEach((id) => {\n\
        flags.push({ level: \'warn\', code: \'track_path_refused\',\n\
          message: \'Track \' + id + \' has no kymograph: its points do not follow one smooth path. Draw a line along its microtubule by hand instead.\' });\n\
      });\n\
    }\n\
    // Mirrors the Python derivation, including flag order. Every ROI samples\n\
    // the same frame array, so the smallest row count is the record\'s\n\
    // time-sample count; fewer than two rows means there is no time axis.\n\
    const timeSamples = doc.rois.reduce(\n\
      (fewest, roi) => Math.min(fewest, roi.sampling.shape[0]),\n\
      doc.rois.length ? Infinity : 2,\n\
    );\n\
    if (timeSamples < 2) {\n\
      flags.push({\n\
        level: \'warn\',\n\
        code: \'single_frame_no_time_axis\',\n\
        message:\n\
          \'Only one frame was sampled, so this record has no time axis: the sampled image \' +\n\
          \'is one intensity row, not a kymograph, and no slope, duration or rate can be \' +\n\
          \'measured from it. Sample at least two frames.\',\n\
      });\n\
    }\n\
    const missing = [];\n\
    if (!spatial) missing.push(\'pixel size\');\n\
    if (!temporal) missing.push(\'frame interval\');\n\
    if (missing.length) {\n\
      flags.push({\n\
        level: \'warn\',\n\
        code: \'no_calibration\',\n\
        message:\n\
          \'Physical values that require \' + missing.join(\' and \') +\n\
          \' are not given. Pixel and frame measurements remain available.\',\n\
      });\n\
    }\n\
    if (doc.rois.some((roi) => roi.review_status === \'proposed\')) {\n\
      flags.push({\n\
        level: \'warn\',\n\
        code: \'roi_requires_review\',\n\
        message:\n\
          \'At least one ROI is a proposal. Review its path and direction \' +\n\
          \'against the projection before measuring a slope.\',\n\
      });\n\
    }\n\
    if (doc.rois.some((roi) => roi.growth_direction === \'unknown\')) {\n\
      flags.push({\n\
        level: \'warn\',\n\
        code: \'unknown_growth_direction\',\n\
        message:\n\
          \'At least one ROI has unknown growth direction. Its signed \' +\n\
          \'slope is along the drawn ROI only.\',\n\
      });\n\
    }\n\
    if (doc.observation.marker_mode === \'unknown\') {\n\
      flags.push({\n\
        level: \'warn\',\n\
        code: \'unknown_marker_mode\',\n\
        message:\n\
          \'Marker mode is unknown. Measurements remain unclassified \' +\n\
          \'until the marker is identified.\',\n\
      });\n\
    }\n\
    if (doc.observation.marker_mode === \'comet\') {\n\
      flags.push({\n\
        level: \'warn\',\n\
        code: \'comet_marks_growth_only\',\n\
        message:\n\
          \'An EB comet marks growth. Its disappearance can reflect pause, \' +\n\
          \'shrinkage, missed detection, focal-plane motion, bleaching, or \' +\n\
          \'leaving the ROI; comet pixels do not distinguish these causes.\',\n\
      });\n\
    }\n\
    return {\n\
      physical_rate_calibrated: spatial && temporal,\n\
      review_complete: doc.rois.every((roi) => roi.review_status !== \'proposed\'),\n\
      flags,\n\
    };\n\
  }\n\
\n\
  function bytesHex(bytes) {\n\
    let out = \'\';\n\
    for (let i = 0; i < bytes.length; i++) {\n\
      out += HEX[bytes[i] >>> 4] + HEX[bytes[i] & 15];\n\
    }\n\
    return out;\n\
  }\n\
\n\
  async function sha256(bytes) {\n\
    // Chromium can leave SubtleCrypto\'s file-origin service pending after\n\
    // several self-contained artifacts are opened in one process. These\n\
    // payloads are small, so use the deterministic local implementation for\n\
    // file:// artifacts and reserve the native API for ordinary web origins.\n\
    if (globalThis.location?.protocol !== \'file:\' && globalThis.crypto?.subtle) {\n\
      let timeout;\n\
      try {\n\
        const result = await Promise.race([\n\
          globalThis.crypto.subtle.digest(\'SHA-256\', bytes),\n\
          new Promise((resolveTimeout) => {\n\
            timeout = globalThis.setTimeout(() => resolveTimeout(null), 5_000);\n\
          }),\n\
        ]);\n\
        if (result !== null) return bytesHex(new Uint8Array(result));\n\
      } catch {\n\
        // Opaque and file origins differ across hosts. The deterministic\n\
        // fallback below verifies the same bytes when SubtleCrypto rejects.\n\
      } finally {\n\
        if (timeout !== undefined) globalThis.clearTimeout(timeout);\n\
      }\n\
    }\n\
    return sha256Fallback(bytes);\n\
  }\n\
\n\
  // Small SHA-256 fallback for opaque sandbox origins where SubtleCrypto is\n\
  // absent, rejects, or stalls. It verifies the same bytes and does not relax\n\
  // artifact integrity.\n\
  function sha256Fallback(input) {\n\
    const K = [\n\
      0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1,\n\
      0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3,\n\
      0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,\n\
      0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,\n\
      0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147,\n\
      0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,\n\
      0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,\n\
      0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,\n\
      0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a,\n\
      0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,\n\
      0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,\n\
    ];\n\
    const bitLength = input.length * 8;\n\
    const paddedLength = Math.ceil((input.length + 9) / 64) * 64;\n\
    const data = new Uint8Array(paddedLength);\n\
    data.set(input);\n\
    data[input.length] = 0x80;\n\
    const dv = new DataView(data.buffer);\n\
    const hi = Math.floor(bitLength / 0x100000000);\n\
    const lo = bitLength >>> 0;\n\
    dv.setUint32(paddedLength - 8, hi, false);\n\
    dv.setUint32(paddedLength - 4, lo, false);\n\
    const h = new Uint32Array([\n\
      0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,\n\
      0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,\n\
    ]);\n\
    const w = new Uint32Array(64);\n\
    const rotr = (x, n) => (x >>> n) | (x << (32 - n));\n\
    for (let offset = 0; offset < data.length; offset += 64) {\n\
      for (let i = 0; i < 16; i++) w[i] = dv.getUint32(offset + i * 4, false);\n\
      for (let i = 16; i < 64; i++) {\n\
        const a = w[i - 15];\n\
        const b = w[i - 2];\n\
        const s0 = rotr(a, 7) ^ rotr(a, 18) ^ (a >>> 3);\n\
        const s1 = rotr(b, 17) ^ rotr(b, 19) ^ (b >>> 10);\n\
        w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;\n\
      }\n\
      let a = h[0], b = h[1], c = h[2], d = h[3];\n\
      let e = h[4], f = h[5], g = h[6], hh = h[7];\n\
      for (let i = 0; i < 64; i++) {\n\
        const s1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);\n\
        const ch = (e & f) ^ (~e & g);\n\
        const t1 = (hh + s1 + ch + K[i] + w[i]) >>> 0;\n\
        const s0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);\n\
        const maj = (a & b) ^ (a & c) ^ (b & c);\n\
        const t2 = (s0 + maj) >>> 0;\n\
        hh = g; g = f; f = e; e = (d + t1) >>> 0;\n\
        d = c; c = b; b = a; a = (t1 + t2) >>> 0;\n\
      }\n\
      h[0] = (h[0] + a) >>> 0; h[1] = (h[1] + b) >>> 0;\n\
      h[2] = (h[2] + c) >>> 0; h[3] = (h[3] + d) >>> 0;\n\
      h[4] = (h[4] + e) >>> 0; h[5] = (h[5] + f) >>> 0;\n\
      h[6] = (h[6] + g) >>> 0; h[7] = (h[7] + hh) >>> 0;\n\
    }\n\
    const out = new Uint8Array(32);\n\
    const ov = new DataView(out.buffer);\n\
    for (let i = 0; i < 8; i++) ov.setUint32(i * 4, h[i], false);\n\
    return bytesHex(out);\n\
  }\n\
\n\
  function identityView(doc) {\n\
    const rois = doc.rois.map((roi) => {\n\
      const out = {};\n\
      for (const key of Object.keys(roi)) {\n\
        if (key === \'label\' || key === \'axes\') continue;\n\
        if (key === \'sampling\') {\n\
          const sampling = {};\n\
          for (const sampleKey of Object.keys(roi.sampling)) {\n\
            if (sampleKey === \'data_base64\' || sampleKey === \'display\') continue;\n\
            sampling[sampleKey] = roi.sampling[sampleKey];\n\
          }\n\
          out.sampling = sampling;\n\
        } else if (key === \'inset_movie\') {\n\
          const { data_base64: _pixels, ...movie } = roi.inset_movie;\n\
          out.inset_movie = movie;\n\
        } else {\n\
          out[key] = roi[key];\n\
        }\n\
      }\n\
      return out;\n\
    });\n\
    const projection = {};\n\
    for (const key of Object.keys(doc.projection)) {\n\
      if (key === \'data_url\' || key === \'contrast\') continue;\n\
      projection[key] = doc.projection[key];\n\
    }\n\
    const params = { ...doc.params };\n\
    delete params.execution;\n\
    const view = {\n\
      schema: doc.schema,\n\
      mtrack_version: doc.mtrack_version,\n\
      source: doc.source,\n\
      observation: doc.observation,\n\
      params,\n\
      projection,\n\
      rois,\n\
      measurements: doc.measurements,\n\
    };\n\
    // Part of the identity only when present, so older records keep theirs.\n\
    if (doc.auto_measurements !== undefined) view.auto_measurements = doc.auto_measurements;\n\
    return view;\n\
  }\n\
\n\
  function canonicalNumbers(value) {\n\
    if (value === null || typeof value === \'string\' || typeof value === \'boolean\') return value;\n\
    if (typeof value === \'number\') {\n\
      if (!Number.isFinite(value)) fail(\'Identity input contains NaN or Infinity.\');\n\
      if (Number.isInteger(value) && !Number.isSafeInteger(value)) {\n\
        fail(\'Identity input contains an unsafe integer.\');\n\
      }\n\
      const bytes = new Uint8Array(8);\n\
      new DataView(bytes.buffer).setFloat64(0, value, false);\n\
      return \'f64:\' + bytesHex(bytes);\n\
    }\n\
    if (Array.isArray(value)) return value.map(canonicalNumbers);\n\
    const out = {};\n\
    for (const key of Object.keys(value).sort()) out[key] = canonicalNumbers(value[key]);\n\
    return out;\n\
  }\n\
\n\
  async function verifyIntegrity(validated) {\n\
    const failures = [];\n\
    const projectionHash = \'sha256:\' + await sha256(validated.projectionBytes);\n\
    if (projectionHash !== validated.doc.projection.sha256) {\n\
      failures.push(\'the movie picture has changed\');\n\
    }\n\
    for (let i = 0; i < validated.doc.rois.length; i++) {\n\
      const actual = \'sha256:\' + await sha256(validated.decoded[i].bytes);\n\
      if (actual !== validated.doc.rois[i].sampling.intensity_sha256) {\n\
        failures.push(\'the sampled values of \' + validated.doc.rois[i].id + \' have changed\');\n\
      }\n\
    }\n\
    const identityJson = JSON.stringify(canonicalNumbers(identityView(validated.doc)));\n\
    const identityHash = \'sha256:\' + await sha256(new TextEncoder().encode(identityJson));\n\
    if (identityHash !== validated.doc.kymograph_id) {\n\
      failures.push(\'the record has changed\');\n\
    }\n\
    return failures;\n\
  }\n\
\n\
  // The raw byte arrays exist only so integrity can hash the exact payload.\n\
  // Keeping them after verification duplicates every Float32 ROI buffer for the\n\
  // rest of the review session (up to 48 MB at the contract limit).\n\
  function releaseVerificationBytes(validated) {\n\
    if (!validated) return;\n\
    validated.projectionBytes = null;\n\
    for (const decoded of validated.decoded || []) decoded.bytes = null;\n\
  }\n\
\n\
  function el(tag, attrs, children) {\n\
    const node = document.createElement(tag);\n\
    if (attrs) {\n\
      for (const [key, value] of Object.entries(attrs)) {\n\
        if (value === null || value === undefined) continue;\n\
        if (key === \'class\') node.className = value;\n\
        else if (key === \'text\') node.textContent = String(value);\n\
        else if (key === \'value\') node.value = String(value);\n\
        else if (key === \'checked\') node.checked = !!value;\n\
        else if (key === \'disabled\') node.disabled = !!value;\n\
        else if (key === \'selected\') node.selected = !!value;\n\
        else node.setAttribute(key, String(value));\n\
      }\n\
    }\n\
    if (children) {\n\
      for (const child of children) if (child) node.appendChild(child);\n\
    }\n\
    return node;\n\
  }\n\
\n\
  function fmt(value, digits) {\n\
    return Number.isFinite(value) ? value.toFixed(digits).replace(/\\.?0+$/, \'\') : \'—\';\n\
  }\n\
\n\
  // Significant figures, not decimal places, for anything derived from where a\n\
  // reviewer put two endpoints.\n\
  //\n\
  // fmt() takes decimal places, which is right for a count or a coordinate and\n\
  // wrong for a rate: it printed 1.05443 µm/min directly above 1.815 µm/min,\n\
  // five and four figures of a quantity where a one-pixel endpoint slip is\n\
  // already about 11% of the displacement. Every figure after the third was\n\
  // noise the reviewer had no way to identify as noise.\n\
  //\n\
  // Deliberately does NOT strip trailing zeros the way fmt() does: 1.50 and 1.5\n\
  // say different things about how well the value is known, and the zero is the\n\
  // one carrying that.\n\
  //\n\
  // Match the rounding rule in viewer/src/util.js. Both finiteness checks\n\
  // reject non-numbers without coercion. The kymograph build uses a classic\n\
  // script, and the tracking viewer build flattens ES modules.\n\
  // viewer/fmtsig-twins-check.mjs checks both implementations.\n\
  function fmtSig(value, sig = 3) {\n\
    if (!Number.isFinite(value)) return \'—\';\n\
    if (value === 0) return \'0\';\n\
    const magnitude = Math.abs(value);\n\
    if (magnitude < 1e-3 || magnitude >= 1e6) return value.toExponential(sig - 1);\n\
    const digits = Math.max(0, sig - 1 - Math.floor(Math.log10(magnitude)));\n\
    return value.toFixed(Math.min(digits, 6));\n\
  }\n\
\n\
  // Fewer streaks than this give no median (the reply\'s MIN_STREAKS_FOR_RATE):\n\
  // comets in one cell differ, so a median of 1-4 is not a rate.\n\
  const MIN_STREAKS_FOR_RATE = 5;\n\
\n\
  // A speed per minute to one decimal, as the reply prints it (8.3, not 8.27);\n\
  // a speed per frame keeps three significant figures (0.62 px/frame).\n\
  function fmtRate(value, unit) {\n\
    return Number.isFinite(value) && /\\/min$/.test(unit || \'\') ? value.toFixed(1) : fmtSig(value);\n\
  }\n\
\n\
  // "19.7", "11.0, 12.2 and 14.5", four as their range: the speeds of a few streaks.\n\
  function fewRates(values, unit) {\n\
    const sorted = [...values].sort((a, b) => a - b).map((value) => fmtRate(value, unit));\n\
    if (sorted.length > 3) return sorted[0] === sorted[sorted.length - 1] ? sorted[0] : sorted[0] + \'–\' + sorted[sorted.length - 1];\n\
    return sorted.length === 1 ? sorted[0] : sorted.slice(0, -1).join(\', \') + \' and \' + sorted[sorted.length - 1];\n\
  }\n\
\n\
  // Significant figures, like every other derived quantity: a duration is the\n\
  // difference of two endpoints the reviewer placed, not a count of anything\n\
  // exact, because the rows those endpoints sit on are fractional by design.\n\
  function framesLabel(value) {\n\
    return fmtSig(value, 3) + (Math.abs(value - 1) < 1e-9 ? \' frame\' : \' frames\');\n\
  }\n\
\n\
  function sourceLabel(source) {\n\
    if (source === \'track_axis\') return \'track axis\';\n\
    if (source === \'auto_ridge\') return \'auto proposal\';\n\
    return \'manual\';\n\
  }\n\
\n\
  function markerLabel(marker) {\n\
    if (marker === \'labelled_tip\') return \'labelled tip\';\n\
    return marker;\n\
  }\n\
\n\
  // A line\'s start is where its letter sits on the projection and the left\n\
  // edge of the kymograph; its end carries the arrowhead.\n\
  function directionLabel(direction) {\n\
    if (direction === \'start_to_end\') return \'start to end\';\n\
    if (direction === \'end_to_start\') return \'end to start\';\n\
    return \'unknown\';\n\
  }\n\
\n\
  // "A" to "Z", then "AA": a line\'s letter by its place in the list, for a\n\
  // record that does not name one.\n\
  function letterAt(index) {\n\
    let text = \'\';\n\
    let n = Math.max(0, index);\n\
    do {\n\
      text = String.fromCharCode(65 + (n % 26)) + text;\n\
      n = Math.floor(n / 26) - 1;\n\
    } while (n >= 0);\n\
    return text;\n\
  }\n\
\n\
  // Copied mark text is read by an AI agent, so a field taken from the record\n\
  // must stay on its line: control\n\
  // characters, DEL, NEL and the Unicode line and paragraph separators become\n\
  // a space, runs of spaces become one, and the ends are trimmed.\n\
  const LINE_BREAKERS = /[\\u0000-\\u001f\\u007f\\u0085\\u2028\\u2029]/g;\n\
  function oneLine(value) {\n\
    return String(value ?? \'\').replace(LINE_BREAKERS, \' \').replace(/ {2,}/g, \' \').trim();\n\
  }\n\
\n\
  // Arc length is what the kymograph samples; the straight start-to-end distance is what\n\
  // a reviewer measures off the projection by eye. Their ratio says how much\n\
  // the ROI bends, which is the difference between the two numbers.\n\
  function roiGeometry(roi) {\n\
    const vertices = roi.vertices_yx;\n\
    const first = vertices[0];\n\
    const last = vertices[vertices.length - 1];\n\
    const endpointPx = Math.hypot(last[0] - first[0], last[1] - first[1]);\n\
    return {\n\
      vertices: vertices.length,\n\
      pathPx: roi.length_px,\n\
      endpointPx,\n\
      ratio: endpointPx > 0 ? roi.length_px / endpointPx : null,\n\
    };\n\
  }\n\
\n\
  function sameLinePoints(a, b) {\n\
    return a.length === b.length && a.every((point, i) => point[0] === b[i][0] && point[1] === b[i][1]);\n\
  }\n\
\n\
  function lineHasPath(points) {\n\
    return points.length >= 2 && points.some((point) => point[0] !== points[0][0] || point[1] !== points[0][1]);\n\
  }\n\
\n\
  function physicalLabel(validated) {\n\
    if (validated.spatial && validated.temporal) return \'space + time calibrated\';\n\
    if (validated.spatial) return \'space calibrated; time in frames\';\n\
    if (validated.temporal) return \'time calibrated; distance in pixels\';\n\
    return \'pixel/frame units\';\n\
  }\n\
\n\
  // A heading for a section that belongs to a numbered step. The number is\n\
  // part of the heading text, in tertiary ink, so the sentence "accept this\n\
  // ROI in step 3" points at something on the page.\n\
  function stepHeading(tag, step, text) {\n\
    return el(tag, {}, [\n\
      el(\'span\', { class: \'mk-step-ref\', text: step + \' · \' }),\n\
      document.createTextNode(text),\n\
    ]);\n\
  }\n\
\n\
  function makeOption(value, label, selected) {\n\
    return el(\'option\', { value, text: label, selected });\n\
  }\n\
\n\
  function control(label, input, extraClass) {\n\
    return el(\'label\', { class: \'mk-control\' + (extraClass ? \' \' + extraClass : \'\') }, [\n\
      el(\'span\', { text: label }),\n\
      input,\n\
    ]);\n\
  }\n\
\n\
  // The live intensity sits on the label line rather than below the track, so\n\
  // the number a reviewer is chasing stays next to the word that names it.\n\
  function sliderControl(label, input, valueNode) {\n\
    return el(\'label\', { class: \'mk-control mk-slider\' }, [\n\
      el(\'span\', { class: \'mk-slider-head\' }, [\n\
        el(\'span\', { text: label }),\n\
        valueNode,\n\
      ]),\n\
      input,\n\
    ]);\n\
  }\n\
\n\
  function interpolate(values, position) {\n\
    const lo = Math.max(0, Math.min(values.length - 1, Math.floor(position)));\n\
    const hi = Math.max(0, Math.min(values.length - 1, Math.ceil(position)));\n\
    if (lo === hi) return values[lo];\n\
    const f = position - lo;\n\
    return values[lo] * (1 - f) + values[hi] * f;\n\
  }\n\
\n\
  function inverseMonotonic(values, target) {\n\
    if (target <= values[0]) return 0;\n\
    const last = values.length - 1;\n\
    if (target >= values[last]) return last;\n\
    let lo = 0;\n\
    let hi = last;\n\
    while (hi - lo > 1) {\n\
      const mid = (lo + hi) >> 1;\n\
      if (values[mid] <= target) lo = mid;\n\
      else hi = mid;\n\
    }\n\
    const span = values[hi] - values[lo];\n\
    return span > 0 ? lo + (target - values[lo]) / span : lo;\n\
  }\n\
\n\
  // A 4096-bin histogram keeps the percentile stretch linear in the sample\n\
  // count; sorting several million floats on every load would not.\n\
  function percentileRange(intensity, min, max, fractions) {\n\
    if (!(max > min) || intensity.length === 0) return { lo: min, hi: max };\n\
    const bins = 4096;\n\
    const counts = new Int32Array(bins);\n\
    const scale = bins / (max - min);\n\
    for (let i = 0; i < intensity.length; i++) {\n\
      let bin = Math.floor((intensity[i] - min) * scale);\n\
      if (bin < 0) bin = 0;\n\
      else if (bin >= bins) bin = bins - 1;\n\
      counts[bin]++;\n\
    }\n\
    const edge = (fraction, upper) => {\n\
      const wanted = fraction * intensity.length;\n\
      let seen = 0;\n\
      for (let bin = 0; bin < bins; bin++) {\n\
        seen += counts[bin];\n\
        if (seen >= wanted) return min + ((bin + (upper ? 1 : 0)) / bins) * (max - min);\n\
      }\n\
      return max;\n\
    };\n\
    const lo = edge(fractions[0], false);\n\
    const hi = edge(fractions[1], true);\n\
    return hi > lo ? { lo, hi } : { lo: min, hi: max };\n\
  }\n\
\n\
  function tickValues(lo, hi, target) {\n\
    if (!Number.isFinite(lo) || !Number.isFinite(hi) || !(hi > lo)) return [];\n\
    const rough = (hi - lo) / Math.max(1, target);\n\
    const magnitude = Math.pow(10, Math.floor(Math.log10(rough)));\n\
    const normalized = rough / magnitude;\n\
    const step = magnitude * (\n\
      normalized <= 1 ? 1 : normalized <= 2 ? 2 : normalized <= 2.5 ? 2.5 : normalized <= 5 ? 5 : 10\n\
    );\n\
    const values = [];\n\
    const first = Math.ceil(lo / step - 1e-9) * step;\n\
    for (let value = first; value <= hi + step * 1e-9 && values.length < 40; value += step) {\n\
      values.push(Math.abs(value) < step * 1e-9 ? 0 : value);\n\
    }\n\
    return values;\n\
  }\n\
\n\
  // fmt() strips trailing zeros, which would turn a tick at 20 into "2". Axis\n\
  // labels only drop zeros that follow a decimal point.\n\
  function tickLabel(value, digits) {\n\
    const text = value.toFixed(digits);\n\
    return digits > 0 ? text.replace(/\\.?0+$/, \'\') : text;\n\
  }\n\
\n\
  function tickDigits(values) {\n\
    if (values.length < 2) return 2;\n\
    const step = Math.abs(values[1] - values[0]);\n\
    if (!(step > 0)) return 2;\n\
    return Math.max(0, Math.min(6, Math.ceil(-Math.log10(step)) + 1));\n\
  }\n\
\n\
  function segmentDistance(point, a, b) {\n\
    const dx = b.x - a.x;\n\
    const dy = b.y - a.y;\n\
    const lengthSq = dx * dx + dy * dy;\n\
    if (!(lengthSq > 0)) return Math.hypot(point.x - a.x, point.y - a.y);\n\
    let t = ((point.x - a.x) * dx + (point.y - a.y) * dy) / lengthSq;\n\
    t = Math.max(0, Math.min(1, t));\n\
    return Math.hypot(point.x - (a.x + t * dx), point.y - (a.y + t * dy));\n\
  }\n\
\n\
  function canvasSize(canvas) {\n\
    const rect = canvas.getBoundingClientRect();\n\
    const dpr = Math.min(2, globalThis.devicePixelRatio || 1);\n\
    const width = Math.max(120, Math.round(rect.width));\n\
    const height = Math.max(120, Math.round(rect.height));\n\
    const bw = Math.round(width * dpr);\n\
    const bh = Math.round(height * dpr);\n\
    if (canvas.width !== bw || canvas.height !== bh) {\n\
      canvas.width = bw;\n\
      canvas.height = bh;\n\
    }\n\
    const ctx = canvas.getContext(\'2d\', { alpha: false });\n\
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);\n\
    return { ctx, width, height, dpr };\n\
  }\n\
\n\
  function loadImage(dataUrl) {\n\
    return new Promise((resolve, reject) => {\n\
      const image = new Image();\n\
      image.onload = () => {\n\
        image.onload = null;\n\
        image.onerror = null;\n\
        resolve(image);\n\
      };\n\
      image.onerror = () => {\n\
        releaseLoadedImage(image);\n\
        reject(new KymographError(\'The projection PNG could not be decoded.\'));\n\
      };\n\
      image.src = dataUrl;\n\
    });\n\
  }\n\
\n\
  function releaseLoadedImage(image) {\n\
    if (!image) return;\n\
    image.onload = null;\n\
    image.onerror = null;\n\
    try { image.removeAttribute(\'src\'); } catch { /* best effort */ }\n\
    try { image.src = \'\'; } catch { /* best effort */ }\n\
  }\n\
\n\
  class ReviewApp {\n\
    constructor(root, validated, projectionImage) {\n\
      this.root = root;\n\
      this.v = validated;\n\
      this.doc = validated.doc;\n\
      this.projectionImage = projectionImage;\n\
      this.destroyed = false;\n\
      this.reviewDirty = false;\n\
      this.lineHandoff = null;\n\
      this.reviewHandedOff = null;\n\
      this.reviewVersion = 0;\n\
      this.handoffVersion = 0;\n\
      this.handoffOperationVersion = 0;\n\
      this.actionVersion = 0;\n\
      this.handoffReturnFocus = null;\n\
      this.onDestroy = null;\n\
      this.selected = 0;\n\
      this.movieIndex = 0;\n\
      this.movieTimer = null;\n\
      this.movieRaster = null;\n\
      this.integrity = \'checking\';\n\
      this.integrityProblems = [];\n\
      this.reviews = new Map();\n\
      // validateDocument already produced app-owned measurement and endpoint\n\
      // objects. Cloning them again allocated three more objects per record —\n\
      // three million avoidable allocations at the valid contract maximum.\n\
      // Transfer that array into the app and drop the validation handoff so a\n\
      // later filter/delete cannot leave a second full editable set retained.\n\
      this.measurements = validated.initialMeasurements;\n\
      validated.initialMeasurements = null;\n\
      this.measurementPresentation = null;\n\
      this.nextMeasurement = this.measurements.length + 1;\n\
      this.heldMeasurementIds = new Set();\n\
      this.draft = null;\n\
      this.dragging = false;\n\
      this.dragPointerId = null;\n\
      this.dragOrigin = null;\n\
      this.editing = null;\n\
      this.hovered = null;\n\
      this.hoveredMeasurement = null;\n\
      this.rowNodes = new Map();\n\
      this.downloadUrls = new Set();\n\
      this.downloadTimers = new Set();\n\
      this.history = [];\n\
      this.historyPosition = 0;\n\
      this.redrawing = null;\n\
      this.linePrompt = false;\n\
      this.aspect = \'fit\';\n\
      // The endpoint fields open empty. Until the reviewer actually defines a\n\
      // line, there is no measurement to commit or draw.\n\
      this.endpointsAuthored = false;\n\
      // ROIs whose kymograph the reviewer has touched (hovered, focused, drawn\n\
      // on, or changed the display of). Step 4 ticks only for these.\n\
      this.kymoReadRois = new Set();\n\
      this.cursor = { row: 0, column: 0 };\n\
      this.projectionCursor = null;\n\
      this.dprMedia = null;\n\
      this.dprHandler = () => {\n\
        if (this.destroyed) return;\n\
        this.armDprWatch();\n\
        this.drawProjection();\n\
        this.drawKymograph();\n\
      };\n\
      this.contrast = [];\n\
      // One derived RGBA raster per ROI. Foreground cursor/mark redraws reuse\n\
      // it; a contrast change replaces only that ROI\'s entry.\n\
      this.intensityCanvases = new Array(this.doc.rois.length).fill(null);\n\
      this.kymoPlot = null;\n\
      this.projectionPlot = null;\n\
      for (let i = 0; i < this.doc.rois.length; i++) {\n\
        const roi = this.doc.rois[i];\n\
        this.reviews.set(roi.id, {\n\
          review_status: roi.review_status,\n\
          growth_direction: roi.growth_direction,\n\
          direction_source: roi.direction_source,\n\
        });\n\
        this.contrast.push({\n\
          lo: roi.sampling.display.lo,\n\
          hi: roi.sampling.display.hi,\n\
          invert: roi.sampling.display.invert,\n\
        });\n\
      }\n\
      // ROI 1 is preselected so the page opens on a picture. With more than\n\
      // one ROI that is not the reviewer\'s choice, and counting step 1 done\n\
      // put "Step 2 of 7" over the "Step 1" section. Choosing an ROI, or\n\
      // deciding or measuring on one, completes the step.\n\
      this.roiChosen = false;\n\
      this.tool = \'pick\';\n\
      this.autoStatus = new Map();\n\
      for (const segment of this.doc.auto_measurements?.segments || []) {\n\
        this.autoStatus.set(segment.id, segment.status);\n\
      }\n\
      // Open on the path with the most measured streaks (the first of a\n\
      // tie): a results page that opens on an empty or thin path has little\n\
      // to show.\n\
      const measuredOn = new Map();\n\
      for (const segment of this.doc.auto_measurements?.segments || []) {\n\
        if (segment.quality.passes && segment.status !== \'rejected\') {\n\
          measuredOn.set(segment.roi_id, (measuredOn.get(segment.roi_id) || 0) + 1);\n\
        }\n\
      }\n\
      let most = -1;\n\
      let mostCount = 0;\n\
      this.doc.rois.forEach((roi, index) => {\n\
        const count = roi.review_status === \'rejected\' ? 0 : measuredOn.get(roi.id) || 0;\n\
        if (count > mostCount) { most = index; mostCount = count; }\n\
      });\n\
      if (most > 0) this.selected = most;\n\
      this.hoveredAuto = null;\n\
      this.dragHandle = null;\n\
      this.build();\n\
      this.selectRoi(this.selected);\n\
      this.resizeHandler = () => {\n\
        this.drawProjection();\n\
        this.drawKymograph();\n\
        this.syncTableOverflow();\n\
      };\n\
      this.blurHandler = () => this.cancelKymoDrag();\n\
      globalThis.addEventListener(\'resize\', this.resizeHandler);\n\
      globalThis.addEventListener(\'blur\', this.blurHandler);\n\
      this.armDprWatch();\n\
      // Bound on the root rather than the canvas so both routes back reach a\n\
      // reviewer wherever their focus is — typically an endpoint field or the\n\
      // table, not the plot.\n\
      this.keyHandler = (event) => {\n\
        if (event.isComposing) return;\n\
        if (event.key === \'Escape\') {\n\
          if (this.escape()) event.preventDefault();\n\
          return;\n\
        }\n\
        if (event.defaultPrevented) return;\n\
        const target = event.target;\n\
        if (event.key === \'Enter\' && !event.repeat && !this.draftBar.hidden &&\n\
            !this.addMeasurementButton.disabled && !event.shiftKey &&\n\
            (target === this.classificationNote || target === this.kymoCanvas)) {\n\
          event.preventDefault();\n\
          this.finishDraft();\n\
          return;\n\
        }\n\
        if (target.closest?.(\'input, select, textarea, [contenteditable]\')) return;\n\
        const undoChord = (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === \'z\';\n\
        if (undoChord) {\n\
          if (this.stepHistory(event.shiftKey ? 1 : -1)) event.preventDefault();\n\
          return;\n\
        }\n\
        if (event.altKey || event.ctrlKey || event.metaKey || event.repeat) return;\n\
        const key = event.key.toLowerCase();\n\
        if (key === \'c\') {\n\
          if (this.copyChatButton.disabled) return;\n\
          event.preventDefault();\n\
          this.copyForChat();\n\
          return;\n\
        }\n\
        if (key === \'delete\' && this.tool === \'pick\') {\n\
          const measurement = this.pickedMeasurement();\n\
          if (measurement) {\n\
            event.preventDefault();\n\
            this.deleteMeasurement(measurement);\n\
          }\n\
          return;\n\
        }\n\
        if (![\'y\', \'x\', \'r\'].includes(key)) return;\n\
        const streakAction = this.streakActions.querySelector(\'[data-key="\' + key + \'"]\');\n\
        const lineAction = key === \'r\' ? null : key === \'y\' ? this.chipAccept : this.chipReject;\n\
        const visible = (button) => button && !button.disabled && button.getClientRects().length > 0;\n\
        const action = this.linePrompt || !visible(streakAction) ? lineAction : streakAction;\n\
        if (visible(action)) {\n\
          event.preventDefault();\n\
          action.click();\n\
        }\n\
      };\n\
      this.root.addEventListener(\'keydown\', this.keyHandler);\n\
      this.playbackKeys = (event) => {\n\
        if (this.root.contains(event.target) ||\n\
            (event.target === document.body && this.root.id === \'mtrack-kymograph-root\')) {\n\
          this.onPlaybackKey(event);\n\
        }\n\
      };\n\
      document.addEventListener(\'keydown\', this.playbackKeys);\n\
      this.onCopyReplyAction = (event) => {\n\
        if (!this.root.contains(event.target) && !(event.type === \'keydown\' &&\n\
            event.target === document.body && this.root.id === \'mtrack-kymograph-root\')) return;\n\
        if ([\'Shift\', \'Control\', \'Meta\', \'Alt\'].includes(event.key)) return;\n\
        this.actionVersion++;\n\
        if (this.statusSay.textContent === CHAT_COPIED) this.say(\'\');\n\
      };\n\
      document.addEventListener(\'keydown\', this.onCopyReplyAction, true);\n\
      this.root.addEventListener(\'pointerdown\', this.onCopyReplyAction, true);\n\
      this.closeOutside = (event) => {\n\
        if (this.openPopover && !this.openPopover.panel.contains(event.target) &&\n\
            !this.openPopover.button.contains(event.target)) this.closePopover();\n\
      };\n\
      document.addEventListener(\'pointerdown\', this.closeOutside);\n\
      this.beforeUnloadHandler = (event) => {\n\
        if (!this.hasUnsavedReview()) return;\n\
        event.preventDefault();\n\
        event.returnValue = \'\';\n\
      };\n\
      globalThis.addEventListener(\'beforeunload\', this.beforeUnloadHandler);\n\
      // The toggle\'s label follows the theme however it changes: the toggle\n\
      // itself, a host page setting data-theme, or the system setting under\n\
      // data-theme="auto".\n\
      this.themeHandler = () => this.syncThemeButton();\n\
      this.themeObserver = typeof MutationObserver === \'function\'\n\
        ? new MutationObserver(this.themeHandler)\n\
        : null;\n\
      this.themeObserver?.observe(document.documentElement, {\n\
        attributes: true,\n\
        attributeFilter: [\'data-theme\'],\n\
      });\n\
      this.themeMedia = globalThis.matchMedia?.(\'(prefers-color-scheme: dark)\') || null;\n\
      this.themeMedia?.addEventListener?.(\'change\', this.themeHandler);\n\
      this.syncReviewSaveState();\n\
    }\n\
\n\
    hasUnsavedReview() {\n\
      return this.reviewDirty || this.hasUnsavedLine();\n\
    }\n\
\n\
    hasUnsavedLine() {\n\
      const move = this.move;\n\
      if (!this.lineDraftChanged() || !move.pts.length) return false;\n\
      const saved = this.lineHandoff;\n\
      return !saved || saved.roiIndex !== move.roiIndex || saved.isNew !== move.isNew ||\n\
        !sameLinePoints(saved.pts, move.pts);\n\
    }\n\
\n\
    markReviewDirty() {\n\
      this.reviewVersion++;\n\
      this.reviewDirty = true;\n\
      this.syncReviewSaveState();\n\
    }\n\
\n\
    // Use `how` to distinguish a download from a clipboard copy in the review status.\n\
    markReviewSaved(how = \'exported\') {\n\
      this.reviewDirty = false;\n\
      this.reviewHandedOff = how;\n\
      this.syncReviewSaveState();\n\
    }\n\
\n\
    syncReviewSaveState() {\n\
      this.root.dataset.unsavedReview = String(this.hasUnsavedReview());\n\
      this.syncPrimaryAction();\n\
      if (!this.saveStateBadge) return;\n\
      this.saveStateBadge.dataset.state = this.reviewDirty ? \'dirty\' : \'saved\';\n\
      // The line\'s glyph: warn while there is work nobody has exported, ok\n\
      // once it has been handed off, a neutral dot before anything changed.\n\
      this.saveStateLine.dataset.state = this.reviewDirty\n\
        ? \'warn\'\n\
        : this.reviewHandedOff ? \'ok\' : \'neutral\';\n\
      this.saveStateBadge.textContent = this.reviewDirty\n\
        ? \'Review not exported\'\n\
        : this.reviewHandedOff === \'copied\'\n\
          ? \'Review copied\'\n\
          : this.reviewHandedOff === \'exported\' ? \'Review exported\' : \'Nothing to export yet\';\n\
    }\n\
\n\
    reportReplacementIssue(message) {\n\
      if (!this.alert) return;\n\
      this.alert.dataset.level = \'error\';\n\
      this.alert.textContent = message;\n\
      // A closed disclosure would fold the message and refuse the focus.\n\
      if (this.alertDetails) this.alertDetails.open = true;\n\
      this.detailsSection.open = true;\n\
      this.openDrawer(\'info\');\n\
      this.alert.focus({ preventScroll: true });\n\
    }\n\
\n\
    // CSS dimensions do not necessarily change when a window crosses from a\n\
    // standard-density display to a Retina display. Re-arm after every change\n\
    // so the next transition is observed too; canvasSize() then rebuilds both\n\
    // backing stores at the current DPR without changing their CSS geometry.\n\
    armDprWatch() {\n\
      if (this.destroyed || !globalThis.matchMedia) return;\n\
      this.dprMedia?.removeEventListener?.(\'change\', this.dprHandler);\n\
      this.dprMedia = globalThis.matchMedia(\n\
        \'(resolution: \' + (globalThis.devicePixelRatio || 1) + \'dppx)\',\n\
      );\n\
      this.dprMedia.addEventListener?.(\'change\', this.dprHandler);\n\
    }\n\
\n\
    destroy() {\n\
      if (this.destroyed) return;\n\
      this.destroyed = true;\n\
      clearInterval(this.movieTimer);\n\
      this.movieRaster = null;\n\
      this.stageObserver?.disconnect();\n\
      clearTimeout(this.sayTimer);\n\
      globalThis.removeEventListener(\'resize\', this.resizeHandler);\n\
      globalThis.removeEventListener(\'blur\', this.blurHandler);\n\
      globalThis.removeEventListener(\'beforeunload\', this.beforeUnloadHandler);\n\
      this.root.removeEventListener(\'keydown\', this.keyHandler);\n\
      document.removeEventListener(\'keydown\', this.playbackKeys);\n\
      document.removeEventListener(\'keydown\', this.onCopyReplyAction, true);\n\
      this.root.removeEventListener(\'pointerdown\', this.onCopyReplyAction, true);\n\
      document.removeEventListener(\'pointerdown\', this.closeOutside);\n\
      for (const timer of this.copyTimers?.values() || []) clearTimeout(timer);\n\
      this.dprMedia?.removeEventListener?.(\'change\', this.dprHandler);\n\
      this.dprMedia = null;\n\
      this.themeObserver?.disconnect();\n\
      this.themeObserver = null;\n\
      this.themeMedia?.removeEventListener?.(\'change\', this.themeHandler);\n\
      this.themeMedia = null;\n\
      for (const timer of this.downloadTimers) globalThis.clearTimeout(timer);\n\
      this.downloadTimers.clear();\n\
      for (const url of this.downloadUrls) URL.revokeObjectURL(url);\n\
      this.downloadUrls.clear();\n\
      if (this.dragPointerId !== null) {\n\
        try {\n\
          this.kymoCanvas?.releasePointerCapture?.(this.dragPointerId);\n\
        } catch {\n\
          // Capture may already have been released by the browser teardown.\n\
        }\n\
      }\n\
      this.dragging = false;\n\
      this.dragPointerId = null;\n\
      this.dragOrigin = null;\n\
      releaseLoadedImage(this.projectionImage);\n\
      this.projectionImage = null;\n\
      this.intensityCanvases = [];\n\
      this.bandLayer = null;\n\
      if (typeof this.onDestroy === \'function\') this.onDestroy();\n\
    }\n\
\n\
    build() {\n\
      this.root.replaceChildren();\n\
      this.root.className = \'mk-app mk-pnl\';\n\
\n\
      this.integrityBadge = el(\'div\', {\n\
        class: \'mk-integrity\',\n\
        text: \'Checking file integrity\',\n\
        \'data-state\': \'checking\',\n\
        role: \'status\',\n\
        \'aria-live\': \'polite\',\n\
      });\n\
      this.saveStateBadge = el(\'div\', {\n\
        class: \'mk-save-state\',\n\
        text: \'Nothing to export yet\',\n\
        \'data-state\': \'saved\',\n\
        role: \'status\',\n\
        \'aria-live\': \'polite\',\n\
      });\n\
      this.saveStateLine = el(\'div\', {\n\
        class: \'mk-status-line mk-save-line\',\n\
        \'data-state\': \'neutral\',\n\
      }, [\n\
        el(\'span\', { class: \'mk-glyph\', \'aria-hidden\': \'true\' }),\n\
        this.saveStateBadge,\n\
      ]);\n\
      this.themeButton = el(\'button\', { type: \'button\', class: \'mk-theme-toggle\' });\n\
      this.themeButton.addEventListener(\'click\', () => this.toggleTheme());\n\
      this.syncThemeButton();\n\
      // The movie\'s name without ".ome.tif", as every page shows it; the full\n\
      // file name is on hover.\n\
      const fileName = this.doc.source.filename;\n\
      const sourceName = fileName\n\
        ? fileName.replace(/(\\.ome)?\\.[^.]+$/i, \'\') || fileName\n\
        : \'in-memory movie\';\n\
      const endLabel = this.doc.observation.end === \'unknown\'\n\
        ? \'observed end unknown\'\n\
        : this.doc.observation.end + \' end observed\';\n\
      const facts = [\n\
        markerLabel(this.doc.observation.marker_mode) + \' marker\',\n\
        endLabel,\n\
        physicalLabel(this.v),\n\
      ];\n\
      // The shared mtrack header: product and page above, the subject (the\n\
      // movie file) as the title, the theme button on the title\'s row, and\n\
      // the facts that qualify every number below at full width under them.\n\
      // Details holds the page label so the kymograph stays visible at panel size.\n\
      // The panel\'s title row: the movie\'s name on one line (cut with an\n\
      // ellipsis, the full name on hover), the answer beside it (a click\n\
      // opens the Streaks tab), then Export and the "⋯" menu. The host puts\n\
      // its own button over the top-right 100 x 40 px, so the row keeps that\n\
      // corner empty (.mk-header-row).\n\
      this.summaryChip = el(\'button\', {\n\
        type: \'button\',\n\
        class: \'mk-summary-chip\',\n\
        title: \'Open the streaks table\',\n\
      });\n\
      this.summaryChip.addEventListener(\'click\', () => this.openDrawer(\'streaks\'));\n\
      const header = el(\'header\', { class: \'mk-header\' }, [\n\
        el(\'div\', { class: \'mk-header-row\' }, [\n\
          el(\'h1\', { class: \'mk-title\', title: fileName || sourceName, text: sourceName }),\n\
          this.summaryChip,\n\
          el(\'div\', { class: \'mk-header-actions\' }, [\n\
            this.buildExportMenu(), this.buildHelp(),\n\
          ]),\n\
        ]),\n\
      ]);\n\
      this.factsLine = facts.join(\' · \');\n\
      this.alert = el(\'p\', {\n\
        class: \'mk-alert\',\n\
        text: \'The browser is checking the projection, sampled intensities, and document identity.\',\n\
        role: \'status\',\n\
        \'aria-live\': \'polite\',\n\
        tabindex: \'-1\',\n\
      });\n\
      // The hash sentence sits behind a disclosure while the digests match. A\n\
      // failure opens it and hides the summary, so the reason is never folded.\n\
      this.alertDetails = el(\'details\', { class: \'mk-integrity-more\' }, [\n\
        el(\'summary\', { text: \'More\' }),\n\
        this.alert,\n\
      ]);\n\
      this.integrityLine = el(\'div\', {\n\
        class: \'mk-status-line mk-integrity-line\',\n\
        \'data-state\': \'checking\',\n\
      }, [\n\
        el(\'span\', { class: \'mk-glyph\', \'aria-hidden\': \'true\' }),\n\
        this.integrityBadge,\n\
        this.alertDetails,\n\
      ]);\n\
      this.qcBanner = this.buildQcBanner();\n\
      const status = el(\'div\', { class: \'mk-status\' }, [\n\
        this.integrityLine,\n\
        this.saveStateLine,\n\
      ]);\n\
      this.summary = el(\'p\', { class: \'mk-summary\' });\n\
      // Flags that change what a reader can do with the number stay on the\n\
      // first screen; the rest live in Details with the full messages.\n\
      const shown = this.doc.qc.flags.filter((flag) => Object.hasOwn(FIRST_SCREEN_QC, flag.code));\n\
      this.qcAlert = shown.length ? el(\'ul\', {\n\
        class: \'mk-qc-alert\',\n\
        \'aria-label\': \'Warnings that change the numbers\',\n\
      }, shown.map((flag) => el(\'li\', { \'data-code\': flag.code }, [\n\
        el(\'span\', { class: \'mk-glyph\', \'aria-hidden\': \'true\' }),\n\
        el(\'span\', { text: FIRST_SCREEN_QC[flag.code] ?? flag.message, title: flag.message }),\n\
      ]))) : null;\n\
      this.sidebar = this.buildSidebar();\n\
      const kymoCard = this.buildKymographCard();\n\
      this.buildMeasureCard();\n\
      this.resultsTable = this.buildResultsTable();\n\
      this.decideCard = this.buildDecideCard();\n\
      this.measurementsCard = this.buildMeasurementsCard();\n\
      this.context = this.buildContextCard();\n\
      this.projectionPanel = this.buildProjectionPanel();\n\
      this.context.querySelector(\'summary\').after(status);\n\
      this.context.append(this.summary, this.kymoCounts, this.buildFooter());\n\
\n\
      // ---- The panel: the same rows as the tracks viewer ----\n\
      // Title / tool strip / status line / the pictures / playback / drawer tabs. The\n\
      // page never scrolls; the pictures take what the rows leave. Under\n\
      // 560 px of height the strip is a rail at the pictures\' left (CSS).\n\
      const icon = (name, node) => { node.dataset.icon = name; return node; };\n\
      icon(\'chat\', this.copyChatButton);\n\
      icon(\'fiji\', this.fijiButton);\n\
      this.displayButton = icon(\'layers\', el(\'button\', {\n\
        type: \'button\',\n\
        class: \'mk-display-toggle\',\n\
        text: \'Layers\',\n\
        title: \'Contrast, pixel shape and colours\',\n\
        \'aria-expanded\': \'false\',\n\
      }));\n\
      // In the short panel the drawer has no tab row of its own: this rail\n\
      // button opens it, as on the tracks viewer.\n\
      this.railDrawerButton = icon(\'results\', el(\'button\', {\n\
        type: \'button\',\n\
        class: \'mk-rail-drawer\',\n\
        text: \'Streaks\',\n\
        title: \'Streaks, lines and info\',\n\
        \'aria-expanded\': \'false\',\n\
      }));\n\
      this.railDrawerButton.addEventListener(\'click\', () => this.toggleDrawer(this.drawerTab || \'streaks\'));\n\
      for (const button of [this.displayButton, this.fijiButton, this.copyChatButton, this.railDrawerButton]) {\n\
        const label = button.textContent;\n\
        button.setAttribute(\'aria-label\', label);\n\
        button.replaceChildren(el(\'span\', {\n\
          class: \'mk-tool-label\', text: label,\n\
        }));\n\
      }\n\
      const toolButton = (name, label, title, onClick) => {\n\
        const button = icon(name, el(\'button\', {\n\
          type: \'button\', title, \'aria-label\': label,\n\
        }, [el(\'span\', { class: \'mk-tool-label\', text: label })]));\n\
        button.addEventListener(\'click\', onClick);\n\
        return button;\n\
      };\n\
      this.toolButtons = new Map([\n\
        [\'pick\', toolButton(\'pick\', \'Pick\', \'Pick a streak\', () => this.setTool(\'pick\'))],\n\
        [\'streak\', toolButton(\'streak\', \'Streak\', \'Draw a streak on the kymograph\', () => this.setTool(\'streak\'))],\n\
        [\'line\', toolButton(\'line\', \'Line\', \'Move the line on the movie or draw a new one\', () => this.setTool(\'line\'))],\n\
      ]);\n\
      this.stripUndo = toolButton(\'undo\', \'Undo\', \'Undo the last change (Cmd or Ctrl + Z)\', () => this.stepHistory(-1));\n\
      this.movieTransport = this.buildMovieTransport();\n\
      this.syncTools();\n\
      const strip = el(\'div\', { class: \'mk-toolstrip\', role: \'toolbar\', \'aria-label\': \'Tools\' }, [\n\
        el(\'div\', { class: \'mk-tgroup\' }, [...this.toolButtons.values(), this.stripUndo]),\n\
        el(\'div\', { class: \'mk-tgroup mk-tright\' }, [\n\
          this.displayButton, this.fijiButton, this.copyChatButton, this.railDrawerButton,\n\
        ]),\n\
      ]);\n\
      kymoCard.querySelector(\'.mk-line-actions\')?.remove();\n\
\n\
      // The status line: the cursor\'s place on the kymograph (or the movie),\n\
      // then the reply to the last action, then the line\'s name as a hint.\n\
      this.statusCursor = el(\'span\', { class: \'mk-st-cursor\', \'data-part\': \'cursor\' });\n\
      this.statusSay = el(\'span\', { class: \'mk-st-say\', role: \'status\', \'aria-live\': \'polite\' });\n\
      this.kymoReadout.classList.add(\'mk-sr-only\');\n\
      this.streakTarget = el(\'span\', { class: \'mk-st-draft\', role: \'status\' });\n\
      this.draftRate = el(\'span\', { class: \'mk-st-draft\', \'data-part\': \'draft-rate\', role: \'status\' });\n\
      this.chipAccept = el(\'button\', { type: \'button\', text: \'Accept\', \'aria-label\': \'Accept proposed line\', title: \'Accept line (y)\' });\n\
      this.chipReject = el(\'button\', { type: \'button\', text: \'Reject\', \'aria-label\': \'Reject proposed line\', title: \'Reject line (x)\' });\n\
      const decide = (status) => {\n\
        this.setReviewStatus(status);\n\
        if (this.rejectConfirm.hidden) this.kymoCanvas.focus({ preventScroll: true });\n\
      };\n\
      this.chipAccept.addEventListener(\'click\', () => decide(\'accepted\'));\n\
      this.chipReject.addEventListener(\'click\', () => decide(\'rejected\'));\n\
      this.chipName = el(\'strong\', { class: \'mk-chip-name\' });\n\
      this.chipCompact = el(\'button\', { type: \'button\', class: \'mk-compact-decision\', hidden: true });\n\
      this.chipCompact.addEventListener(\'click\', () => {\n\
        this.openDrawer(\'lines\');\n\
        this.acceptButton.focus({ preventScroll: true });\n\
      });\n\
      this.lineChip = el(\'div\', { class: \'mk-line-chip\', role: \'group\', \'aria-label\': \'Proposed line\', hidden: true },\n\
        [this.chipName, this.chipAccept, this.chipReject, this.chipCompact]);\n\
      this.lineSwitches = el(\'div\', { class: \'mk-line-switches\', role: \'group\', \'aria-label\': \'Choose line\' });\n\
      this.lineSwitches.hidden = this.doc.rois.length < 2;\n\
      this.lineSwitchButtons = this.doc.rois.map((roi, index) => {\n\
        const button = el(\'button\', {\n\
          type: \'button\', text: this.lineLetter(roi.id), \'aria-label\': this.lineName(roi.id),\n\
        });\n\
        button.addEventListener(\'click\', () => {\n\
          if (this.selected !== index) this.selectRoi(index);\n\
        });\n\
        return button;\n\
      });\n\
      this.lineSwitches.append(...this.lineSwitchButtons);\n\
      this.statusLine = el(\'div\', { class: \'mk-statusline\' }, [\n\
        this.statusSay,\n\
        this.kymoNotice,\n\
        this.draftRate,\n\
        this.streakTarget,\n\
        this.lineSwitches,\n\
        this.lineChip,\n\
        this.streakBar,\n\
        el(\'div\', { class: \'mk-st-hint\' }, [this.kymoTitle, this.kymoHelp]),\n\
        this.statusCursor,\n\
        this.projectionReadout,\n\
      ]);\n\
\n\
\n\
      // Fit the movie beside or above the kymograph where there is room.\n\
      // A smaller stage uses a corner inset.\n\
      const contrastRow = this.blackInput.closest(\'.mk-toolbar\');\n\
      kymoCard.replaceChildren(\n\
        this.lineMarkNode,\n\
        this.kymoDesc,\n\
        this.kymoCanvas.closest(\'.mk-kymo-wrap\'),\n\
        this.kymoReadout,\n\
        this.kymoCursorStatus,\n\
      );\n\
      this.matteKey = el(\'div\', { class: \'mk-matte-key\', role: \'group\', \'aria-label\': \'Streak key\' });\n\
      kymoCard.append(this.matteKey);\n\
      this.stage = el(\'div\', { class: \'mk-stage\' }, [kymoCard, this.projectionPanel, this.draftBar]);\n\
\n\
      this.drawerEl = this.buildDrawer({\n\
        streaks: [this.resultsTable, this.measurementsCard],\n\
        lines: [this.decideCard, this.measureSection, this.sidebar],\n\
        info: [this.buildMethodSection(), this.context],\n\
      });\n\
\n\
      this.root.append(header);\n\
      if (this.qcAlert) this.root.append(this.qcAlert);\n\
      this.root.append(strip, this.statusLine, this.handoff,\n\
        this.stage, this.movieTransport, this.drawerEl, this.buildFijiMenu(), this.helpPopover,\n\
        this.buildLayers(contrastRow));\n\
      this.syncHandoffActions();\n\
      // Redraw both pictures at their new sizes, once per frame.\n\
      if (typeof globalThis.ResizeObserver === \'function\') {\n\
        let queued = false;\n\
        this.stageObserver = new globalThis.ResizeObserver(() => {\n\
          if (queued || this.destroyed) return;\n\
          queued = true;\n\
          requestAnimationFrame(() => {\n\
            queued = false;\n\
            if (this.destroyed) return;\n\
            this.drawProjection();\n\
            this.drawKymograph();\n\
            this.placeDraftCard();\n\
          });\n\
        });\n\
        this.stageObserver.observe(this.stage);\n\
        this.stageObserver.observe(this.projectionCanvas);\n\
      }\n\
      this.renderSummary();\n\
    }\n\
\n\
    // The drawer: closed by default; the tab row is its handle. One open\n\
    // pane at a time; a click on the open tab closes it.\n\
    buildDrawer(panes) {\n\
      const names = { streaks: \'Streaks\', lines: \'Lines\', info: \'Info\' };\n\
      this.drawerTabs = new Map();\n\
      this.drawerPanes = new Map();\n\
      this.drawerOpen = false;\n\
      this.drawerTab = null;\n\
      const tabs = el(\'div\', { class: \'mk-tabs\', role: \'tablist\', \'aria-label\': \'Drawer\' });\n\
      const host = el(\'div\', { class: \'mk-pane-host\' });\n\
      for (const [key, children] of Object.entries(panes)) {\n\
        const tab = el(\'button\', {\n\
          type: \'button\',\n\
          class: \'mk-tab\',\n\
          role: \'tab\',\n\
          id: \'mk-tab-\' + key,\n\
          \'aria-selected\': \'false\',\n\
          \'aria-controls\': \'mk-pane-\' + key,\n\
          \'data-tab\': key,\n\
          text: names[key],\n\
        });\n\
        tab.addEventListener(\'click\', () => this.toggleDrawer(key));\n\
        const pane = el(\'div\', {\n\
          class: \'mk-pane\',\n\
          role: \'tabpanel\',\n\
          id: \'mk-pane-\' + key,\n\
          \'aria-labelledby\': \'mk-tab-\' + key,\n\
          \'data-pane\': key,\n\
          hidden: \'hidden\',\n\
        }, children.filter(Boolean));\n\
        tabs.appendChild(tab);\n\
        host.appendChild(pane);\n\
        this.drawerTabs.set(key, tab);\n\
        this.drawerPanes.set(key, pane);\n\
      }\n\
      this.drawerToggle = el(\'button\', {\n\
        type: \'button\',\n\
        class: \'mk-drawer-toggle\',\n\
        text: \'▴\',\n\
        \'aria-label\': \'Open the drawer\',\n\
        \'aria-expanded\': \'false\',\n\
      });\n\
      this.drawerToggle.addEventListener(\'click\', () => {\n\
        if (this.drawerOpen) this.closeDrawer();\n\
        else this.openDrawer(this.drawerTab || \'streaks\');\n\
      });\n\
      return el(\'div\', { class: \'mk-drawer\' }, [\n\
        el(\'div\', { class: \'mk-tabbar\' }, [tabs, this.drawerToggle]),\n\
        host,\n\
      ]);\n\
    }\n\
\n\
    toggleDrawer(key) {\n\
      if (this.drawerOpen && this.drawerTab === key) this.closeDrawer();\n\
      else this.openDrawer(key);\n\
    }\n\
\n\
    openDrawer(key) {\n\
      if (!this.drawerPanes?.has(key)) return;\n\
      this.drawerOpen = true;\n\
      this.drawerTab = key;\n\
      this.syncDrawer();\n\
    }\n\
\n\
    closeDrawer() {\n\
      if (!this.drawerOpen) return false;\n\
      this.drawerOpen = false;\n\
      this.syncDrawer();\n\
      return true;\n\
    }\n\
\n\
    syncDrawer() {\n\
      const open = this.drawerOpen;\n\
      this.root.classList.toggle(\'mk-drawer-open\', open);\n\
      for (const [name, tab] of this.drawerTabs) {\n\
        const shown = open && name === this.drawerTab;\n\
        tab.setAttribute(\'aria-selected\', String(name === this.drawerTab));\n\
        this.drawerPanes.get(name).hidden = !shown;\n\
      }\n\
      this.drawerToggle.textContent = open ? \'▾\' : \'▴\';\n\
      this.drawerToggle.setAttribute(\'aria-label\', open ? \'Close the drawer\' : \'Open the drawer\');\n\
      this.drawerToggle.setAttribute(\'aria-expanded\', String(open));\n\
      this.displayButton.setAttribute(\'aria-expanded\', String(open && this.drawerTab === \'display\'));\n\
      this.railDrawerButton.setAttribute(\'aria-expanded\', String(open));\n\
      this.drawProjection();\n\
      this.drawKymograph();\n\
      if (open) this.syncTableOverflow();\n\
    }\n\
\n\
    // A reply in the status line. A failure stays; anything else clears\n\
    // after a few seconds, so the line goes back to the cursor and the hint.\n\
    say(text, keep = false) {\n\
      if (!this.statusSay) return;\n\
      clearTimeout(this.sayTimer);\n\
      if (!this.linePrompt) this.statusLine.classList.remove(\'mk-line-prompt\');\n\
      this.statusSay.textContent = text;\n\
      this.statusSay.title = text;\n\
      this.statusLine.classList.toggle(\'mk-status-priority\', !!text);\n\
      this.syncLineChip();\n\
      if (!keep && text) {\n\
        this.sayTimer = setTimeout(() => {\n\
          if (!this.destroyed && this.statusSay.textContent === text) this.say(\'\');\n\
        }, 4000);\n\
      }\n\
    }\n\
\n\
    // Keep the kymograph and its frame cursor visible under an enlarged movie.\n\
    setMovieBig(big) {\n\
      this.root.dataset.movie = big ? \'big\' : \'\';\n\
      if (this.movieToggle) {\n\
        const label = big ? \'Shrink movie\' : \'Enlarge movie\';\n\
        this.movieToggle.dataset.icon = big ? \'shrink\' : \'enlarge\';\n\
        this.movieToggle.setAttribute(\'aria-label\', label);\n\
        this.movieToggle.title = label;\n\
        this.movieToggle.setAttribute(\'aria-pressed\', String(!!big));\n\
      }\n\
      this.drawProjection();\n\
      this.drawKymograph();\n\
    }\n\
\n\
    canPlayMovie() {\n\
      const movie = this.currentDecoded()?.movie;\n\
      return movie?.count > 1 && this.integrity === \'verified\' && this.tool === \'pick\';\n\
    }\n\
\n\
    buildMovieTransport() {\n\
      this.playMovieButton = el(\'button\', { type: \'button\', class: \'mk-play-movie\' });\n\
      this.playMovieButton.addEventListener(\'click\', () => this.toggleMovie());\n\
      this.movieCounter = el(\'span\', { class: \'mk-movie-counter\' });\n\
      this.movieCounterWidth = el(\'span\', { class: \'mk-movie-counter-width\', \'aria-hidden\': \'true\' });\n\
      const counter = this.movieCounterButton = el(\'button\', {\n\
        type: \'button\', class: \'mk-movie-counter-btn\', \'aria-label\': \'Frame: click to type one\',\n\
        title: \'Click to type a movie frame. Fiji counts from 1.\',\n\
      }, [this.movieCounter, this.movieCounterWidth]);\n\
      const entry = this.movieEntry = el(\'input\', {\n\
        type: \'text\', inputmode: \'numeric\', autocomplete: \'off\',\n\
        \'aria-label\': \'Go to a frame number, then press Enter\',\n\
      });\n\
      const message = el(\'span\', { class: \'mk-movie-entry-msg\', role: \'status\', hidden: true });\n\
      const edit = this.movieEdit = el(\'span\', { class: \'mk-movie-edit\', hidden: true }, [entry, message]);\n\
      const clearError = () => {\n\
        entry.removeAttribute(\'aria-invalid\');\n\
        message.hidden = true;\n\
      };\n\
      const close = () => {\n\
        edit.hidden = true;\n\
        counter.hidden = false;\n\
        clearError();\n\
      };\n\
      counter.addEventListener(\'click\', () => {\n\
        const movie = this.currentDecoded().movie;\n\
        entry.value = String(this.sourceFrameForRow(this.movieRowAt(this.movieIndex, movie)));\n\
        counter.hidden = true;\n\
        edit.hidden = false;\n\
        entry.focus();\n\
        entry.select();\n\
      });\n\
      entry.addEventListener(\'blur\', close);\n\
      entry.addEventListener(\'input\', clearError);\n\
      entry.addEventListener(\'keydown\', (event) => {\n\
        if (event.key !== \'Enter\' && event.key !== \'Escape\') return;\n\
        event.preventDefault();\n\
        event.stopPropagation();\n\
        if (event.key === \'Enter\') {\n\
          const input = entry.value.trim();\n\
          const frame = Number(input);\n\
          if (!/^\\d+$/.test(input) || !Number.isSafeInteger(frame)) {\n\
            entry.setAttribute(\'aria-invalid\', \'true\');\n\
            message.textContent = \'Type a movie frame number.\';\n\
            message.hidden = false;\n\
            return;\n\
          }\n\
          const movie = this.currentDecoded().movie;\n\
          const distance = (index) => Math.abs(this.sourceFrameForRow(this.movieRowAt(index, movie)) - frame);\n\
          let nearest = 0;\n\
          for (let i = 1; i < movie.count; i++) {\n\
            if (distance(i) < distance(nearest)) nearest = i;\n\
          }\n\
          this.seekMovieIndex(nearest);\n\
        }\n\
        close();\n\
        counter.focus({ preventScroll: true });\n\
      });\n\
      this.movieSlider = el(\'input\', {\n\
        type: \'range\', class: \'mk-movie-slider\', min: \'0\', max: \'0\', step: \'1\', value: \'0\',\n\
        \'aria-label\': \'Frame\',\n\
      });\n\
      this.movieSlider.addEventListener(\'input\', () => this.seekMovieIndex(Number(this.movieSlider.value)));\n\
      return el(\'div\', { class: \'mk-movie-transport\', role: \'group\', \'aria-label\': \'Frames\' }, [\n\
        this.playMovieButton, counter, edit, this.movieSlider,\n\
      ]);\n\
    }\n\
\n\
    syncMovieControls() {\n\
      const movie = this.currentDecoded()?.movie;\n\
      const playing = this.movieTimer !== null;\n\
      const action = playing ? \'Pause\' : \'Play\';\n\
      const enabled = this.canPlayMovie();\n\
      this.movieTransport.hidden = !(movie?.count > 1);\n\
      this.playMovieButton.disabled = this.movieSlider.disabled = this.movieCounterButton.disabled = !enabled;\n\
      if (!enabled && !this.movieEdit.hidden) this.movieEntry.blur();\n\
      this.playMovieButton.textContent = playing ? \'❙❙\' : \'▶\';\n\
      this.playMovieButton.setAttribute(\'aria-label\', action + \' movie\');\n\
      this.playMovieButton.title = action + \' movie (Space)\';\n\
      if (movie?.count > 1) {\n\
        this.movieSlider.max = String(movie.count - 1);\n\
        const last = this.sourceFrameForRow(movie.last);\n\
        this.movieCounterWidth.replaceChildren(el(\'b\', { text: String(last) }),\n\
          \' / \' + last + this.movieTimeLabel(movie.last));\n\
        this.syncMoviePosition();\n\
      }\n\
    }\n\
\n\
    movieTimeLabel(row) {\n\
      const time = this.sourceTime(this.currentRoi().sampling.frame_indices[row]);\n\
      return time === null ? \'\' : \' · \' + time.toFixed(1) + \'\\u00a0s\';\n\
    }\n\
\n\
    syncMoviePosition() {\n\
      const movie = this.currentDecoded().movie;\n\
      const index = this.movieIndex;\n\
      const row = this.movieRowAt(index, movie);\n\
      const frame = this.sourceFrameForRow(row);\n\
      const context = this.movieTimeLabel(row);\n\
      this.movieCounter.replaceChildren(el(\'b\', { text: String(frame) }),\n\
        \' / \' + this.sourceFrameForRow(movie.last) + context);\n\
      this.movieSlider.value = String(index);\n\
      this.movieSlider.style.setProperty(\'--fill\', (100 * index / (movie.count - 1)) + \'%\');\n\
      this.movieSlider.setAttribute(\'aria-valuetext\', \'Frame \' + frame + context);\n\
    }\n\
\n\
    pauseMovie() {\n\
      if (this.movieTimer === null) return;\n\
      clearInterval(this.movieTimer);\n\
      this.movieTimer = null;\n\
      this.syncMovieControls();\n\
      this.renderMovieCursor();\n\
    }\n\
\n\
    toggleMovie() {\n\
      if (!this.canPlayMovie()) return;\n\
      if (this.movieTimer !== null) {\n\
        this.pauseMovie();\n\
        return;\n\
      }\n\
      const last = this.currentDecoded().movie.count - 1;\n\
      this.movieTimer = setInterval(() => {\n\
        this.showMovieFrame(this.movieIndex + 1);\n\
        if (this.movieIndex === last) this.pauseMovie();\n\
      }, 1000 / MOVIE_FPS);\n\
      this.syncMovieControls();\n\
      this.showMovieFrame(this.movieIndex >= last ? 0 : this.movieIndex);\n\
    }\n\
\n\
    onPlaybackKey(event) {\n\
      const sliderFocused = event.target === this.movieSlider;\n\
      if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey ||\n\
          !this.canPlayMovie() ||\n\
          (!sliderFocused && event.target?.closest?.(\'input, select, textarea, [contenteditable]\'))) return false;\n\
      if (event.key === \' \') {\n\
        if (event.target !== this.movieToggle &&\n\
            event.target?.closest?.(\'button, a, summary, [role="tab"], [role="dialog"], [tabindex]:not(canvas)\')) return false;\n\
        event.preventDefault();\n\
        if (!event.repeat) this.toggleMovie();\n\
        return true;\n\
      }\n\
      const index = this.movieIndex;\n\
      const step = event.shiftKey ? 10 : 1;\n\
      let next;\n\
      switch (event.key) {\n\
        case \'Home\': next = 0; break;\n\
        case \'End\': next = this.currentDecoded().movie.count - 1; break;\n\
        case \'ArrowLeft\':\n\
        case \',\': next = index - step; break;\n\
        case \'ArrowRight\':\n\
        case \'.\': next = index + step; break;\n\
        case \'<\': next = index - 1; break;\n\
        case \'>\': next = index + 1; break;\n\
        default: return false;\n\
      }\n\
      event.preventDefault();\n\
      this.seekMovieIndex(next);\n\
      return true;\n\
    }\n\
\n\
    seekMovieIndex(index) {\n\
      if (!this.canPlayMovie()) return;\n\
      this.pauseMovie();\n\
      this.showMovieFrame(index);\n\
      const frame = this.kymoCanvas.dataset.movieFrame;\n\
      if (this.kymoCursorStatus) this.kymoCursorStatus.textContent = \'Movie frame \' + frame;\n\
    }\n\
\n\
    showMovieFrame(index) {\n\
      const movie = this.currentDecoded().movie;\n\
      this.movieIndex = Math.max(0, Math.min(index, movie.count - 1));\n\
      this.syncMoviePosition();\n\
      this.drawProjection();\n\
      this.renderMovieCursor();\n\
    }\n\
\n\
    seekMovieRow(row) {\n\
      const { stride, count, last } = this.currentDecoded().movie;\n\
      const index = Math.min(count - 1, Math.round(row / stride));\n\
      const nearest = Math.abs(last - row) < Math.abs(index * stride - row) ? count - 1 : index;\n\
      this.seekMovieIndex(nearest);\n\
    }\n\
\n\
    movieRowAt(index, movie) {\n\
      return Math.min(index * movie.stride, movie.last);\n\
    }\n\
\n\
    movieRow() {\n\
      const movie = this.currentDecoded()?.movie;\n\
      return movie && this.integrity === \'verified\' && this.tool === \'pick\'\n\
        ? this.movieRowAt(this.movieIndex, movie) : null;\n\
    }\n\
\n\
    renderMovieCursor() {\n\
      const row = this.movieRow();\n\
      const plot = this.kymoPlot;\n\
      const shown = row !== null && plot !== null && !this.pictureExport;\n\
      this.movieSweep.hidden = !shown;\n\
      if (!shown) {\n\
        delete this.kymoCanvas.dataset.movieFrame;\n\
        delete this.kymoCanvas.dataset.movieRow;\n\
        return;\n\
      }\n\
      const { y } = this.canvasPoint({ row, column: this.viewSpan().lo });\n\
      const bottom = plot.top + plot.plotH;\n\
      Object.assign(this.movieSweep.style, {\n\
        left: plot.left + \'px\', top: Math.min(y, bottom - 1) + \'px\',\n\
        width: plot.plotW + \'px\', height: Math.max(1, bottom - y) + \'px\',\n\
      });\n\
      this.movieSweep.toggleAttribute(\'data-playing\', this.movieTimer !== null);\n\
      this.kymoCanvas.dataset.movieRow = String(row);\n\
      this.kymoCanvas.dataset.movieFrame = String(this.sourceFrameForRow(row));\n\
    }\n\
\n\
    sourceFrameForRow(row) {\n\
      return this.sourceFrame(this.currentRoi().sampling.frame_indices[row]);\n\
    }\n\
\n\
    movieFrameImage(movie) {\n\
      if (!this.movieRaster) {\n\
        const canvas = document.createElement(\'canvas\');\n\
        canvas.width = movie.width;\n\
        canvas.height = movie.height;\n\
        const context = canvas.getContext(\'2d\', { alpha: false });\n\
        this.movieRaster = { canvas, context, image: context.createImageData(movie.width, movie.height), index: -1 };\n\
      }\n\
      const raster = this.movieRaster;\n\
      if (raster.index !== this.movieIndex) {\n\
        const size = movie.width * movie.height;\n\
        const start = size * this.movieIndex;\n\
        for (let i = 0; i < size; i++) {\n\
          const gray = movie.bytes[start + i];\n\
          const at = i * 4;\n\
          raster.image.data[at] = gray;\n\
          raster.image.data[at + 1] = gray;\n\
          raster.image.data[at + 2] = gray;\n\
          raster.image.data[at + 3] = 255;\n\
        }\n\
        raster.context.putImageData(raster.image, 0, 0);\n\
        raster.index = this.movieIndex;\n\
      }\n\
      return raster.canvas;\n\
    }\n\
\n\
    // One Export button, three plain choices. A host that blocks downloads\n\
    // gets the copy-out panel instead (deliver).\n\
    buildExportMenu() {\n\
      this.exportToggle = el(\'button\', {\n\
        type: \'button\',\n\
        class: \'mk-btn-quiet mk-export-toggle\',\n\
        text: \'File\',\n\
        \'aria-expanded\': \'false\',\n\
      });\n\
      const choice = (text, kind, title) => {\n\
        const button = el(\'button\', { type: \'button\', class: \'mk-export-choice\', text, title, disabled: \'disabled\' });\n\
        button.addEventListener(\'click\', () => {\n\
          this.closeExportMenu(true);\n\
          this.deliver(kind, true);\n\
        });\n\
        return button;\n\
      };\n\
      const marks = choice(\'Marks file\', \'json\', \'Your accept, reject and drawn streaks, to apply later\');\n\
      const csv = choice(\'Streaks table\', \'csv\', \'Every streak with its speed, direction and status\');\n\
      const png = choice(\'Picture\', \'png\', \'Save the kymograph and its streaks\');\n\
      this.exportButtons = [marks, csv, png];\n\
      this.exportMenu = el(\'div\', {\n\
        class: \'mk-export-menu\',\n\
        role: \'group\',\n\
        \'aria-label\': \'Export choices\',\n\
        hidden: \'hidden\',\n\
      }, [csv, png, marks]);\n\
      this.exportToggle.addEventListener(\'click\', () => {\n\
        if (this.exportMenu.hidden) {\n\
          this.openExportMenu();\n\
        } else {\n\
          this.closeExportMenu();\n\
        }\n\
      });\n\
      this.exportMenu.addEventListener(\'keydown\', (event) => {\n\
        if (event.key === \'Escape\') {\n\
          event.stopPropagation();\n\
          this.closeExportMenu(true);\n\
        }\n\
      });\n\
      return el(\'div\', { class: \'mk-export\' }, [this.exportToggle, this.exportMenu]);\n\
    }\n\
\n\
    openExportMenu() {\n\
      this.closePopover();\n\
      this.exportMenu.hidden = false;\n\
      this.exportToggle.setAttribute(\'aria-expanded\', \'true\');\n\
      this.exportMenu.querySelector(\'button:not(:disabled)\')?.focus();\n\
    }\n\
\n\
    closeExportMenu(returnFocus = false) {\n\
      if (!this.exportMenu || this.exportMenu.hidden) return false;\n\
      this.exportMenu.hidden = true;\n\
      this.exportToggle.setAttribute(\'aria-expanded\', \'false\');\n\
      if (returnFocus) this.exportToggle.focus();\n\
      return true;\n\
    }\n\
\n\
    buildHelp() {\n\
      const button = el(\'button\', {\n\
        type: \'button\', class: \'mk-btn-quiet mk-help-toggle\', text: \'?\', title: \'Help\', \'aria-label\': \'Help\',\n\
      });\n\
      const row = (key, words) => el(\'li\', {}, [\n\
        el(\'kbd\', { text: key }), document.createTextNode(\' \' + words),\n\
      ]);\n\
      this.helpPopover = el(\'div\', {\n\
        class: \'mk-popover mk-help-popover\', role: \'dialog\', \'aria-label\': \'Help\', hidden: true, tabindex: \'-1\',\n\
      }, [\n\
        el(\'h2\', { text: \'Keyboard shortcuts\' }),\n\
        el(\'ul\', {}, [\n\
          ...(this.v.decoded.some(({ movie }) => movie?.count > 1) ? [\n\
            row(\'Space\', \'Play or pause the movie\'),\n\
            row(\'← → , .\', \'Step movie frames\'),\n\
            row(\'Home End\', \'First or last movie frame\'),\n\
            row(\'← / →\', \'Step through movie frames with Pick\'),\n\
          ] : []),\n\
          row(\'c\', \'Copy for chat\'),\n\
          row(\'y / x\', \'Accept or reject the picked streak or named line\'),\n\
          row(\'r\', \'Redraw the picked streak\'),\n\
          row(\'Delete\', \'Delete the picked drawn streak\'),\n\
          row(\'⌘Z / Ctrl+Z\', \'Undo\'),\n\
          row(\'⇧⌘Z / Shift+Ctrl+Z\', \'Redo\'),\n\
          row(\'Enter\', \'Add a draft streak\'),\n\
          row(\'Esc\', \'Close or cancel\'),\n\
        ]),\n\
      ]);\n\
      this.bindPopover(button, this.helpPopover, \'dialog\');\n\
      return button;\n\
    }\n\
\n\
    buildLayers(contrast) {\n\
      const panel = el(\'div\', {\n\
        class: \'mk-popover mk-layers-popover\', role: \'dialog\', \'aria-label\': \'Layers\', hidden: true,\n\
      }, [contrast, this.scaleReadout, this.legend, this.themeButton]);\n\
      this.bindPopover(this.displayButton, panel, \'dialog\');\n\
      return panel;\n\
    }\n\
\n\
    // The identity line every mtrack page ends with, in the gallery\'s form.\n\
    // Every field is one the record already carries.\n\
    buildFooter() {\n\
      const doc = this.doc;\n\
      return el(\'footer\', { class: \'mk-footer\' }, [\n\
        // The record\'s schema name and id stay in the exported files.\n\
        el(\'span\', { text: \'mtrack \' + doc.mtrack_version }),\n\
        el(\'span\', { text: \'made \' + doc.generated_at.replace(\'T\', \' \').replace(/Z$/, \' UTC\') }),\n\
        el(\'span\', { text: \'works offline\' }),\n\
      ]);\n\
    }\n\
\n\
    // data-theme lives on <html>. Python writes "light" unless asked otherwise;\n\
    // "auto" follows the operating system and is the only value that does.\n\
    currentTheme() {\n\
      const theme = document.documentElement.getAttribute(\'data-theme\');\n\
      if (theme === \'dark\') return \'dark\';\n\
      if (theme === \'auto\' && globalThis.matchMedia?.(\'(prefers-color-scheme: dark)\').matches) {\n\
        return \'dark\';\n\
      }\n\
      return \'light\';\n\
    }\n\
\n\
    toggleTheme() {\n\
      const next = this.currentTheme() === \'dark\' ? \'light\' : \'dark\';\n\
      document.documentElement.setAttribute(\'data-theme\', next);\n\
      this.syncThemeButton();\n\
    }\n\
\n\
    // The label names what the button does, not the theme on screen. The\n\
    // visible words are the whole accessible name: "Switch to dark theme"\n\
    // did not start with "Dark theme", so a voice command saying what is on\n\
    // the button matched only by luck.\n\
    syncThemeButton() {\n\
      if (!this.themeButton) return;\n\
      const dark = this.currentTheme() === \'dark\';\n\
      this.themeButton.textContent = dark ? \'Light theme\' : \'Dark theme\';\n\
      this.themeButton.removeAttribute(\'aria-label\');\n\
    }\n\
\n\
    // Show record-level QC codes before the measurements. The provenance card carries\n\
    // their complete messages.\n\
    buildQcBanner() {\n\
      const flags = this.doc.qc.flags;\n\
      if (!flags.length) return null;\n\
      const counts = new Map();\n\
      for (const flag of flags) counts.set(flag.level, (counts.get(flag.level) || 0) + 1);\n\
      // Order is warn first: the level that changes the values leads.\n\
      const summary = [\'warn\', \'info\']\n\
        .filter((level) => counts.has(level))\n\
        .map((level) => counts.get(level) + (level === \'warn\' ? \' warnings\' : \' for reference\'))\n\
        .concat(\n\
          [...counts.keys()]\n\
            .filter((level) => level !== \'warn\' && level !== \'info\')\n\
            .map((level) => counts.get(level) + (level === \'warn\' ? \' warnings\' : \' for reference\')),\n\
        )\n\
        .join(\' · \');\n\
      // Show counts here and full flag messages in provenance.\n\
      const jump = el(\'button\', {\n\
        type: \'button\',\n\
        class: \'mk-qc-jump\',\n\
        text: \'Full messages\',\n\
      });\n\
      jump.addEventListener(\'click\', () => this.goToStep(\'provenance\'));\n\
      return el(\'section\', {\n\
        class: \'mk-qc\',\n\
        \'data-worst\': counts.has(\'warn\') ? \'warn\' : \'info\',\n\
        \'aria-label\': \'Notes from the source file\',\n\
      }, [\n\
        el(\'p\', { class: \'mk-status-line mk-qc-line\' }, [\n\
          el(\'span\', { class: \'mk-glyph\', \'aria-hidden\': \'true\' }),\n\
          el(\'span\', { class: \'mk-qc-body\' }, [\n\
            el(\'span\', {\n\
              class: \'mk-qc-count\',\n\
              text: \'Source record: \' + flags.length +\n\
                (flags.length === 1 ? \' note\' : \' notes\') +\n\
                \' (\' + summary + \')\',\n\
            }),\n\
          ]),\n\
        ]),\n\
        el(\'details\', { class: \'mk-qc-more\' }, [\n\
          el(\'summary\', { text: \'What these levels mean\' }),\n\
          el(\'p\', {\n\
            class: \'mk-qc-note\',\n\
            text: \'Warnings change the reported values. Other notes explain how the file was made.\',\n\
          }),\n\
          jump,\n\
        ]),\n\
      ]);\n\
    }\n\
\n\
    // The strip is built once and then updated in place. Rebuilding it on every\n\
    // pointer move during a drag would churn focus and the accessibility tree.\n\
    //\n\
    // One row of numbered circles. Only a blocked step shows its note, under\n\
    // its label; the current step\'s note goes into the one status sentence\n\
    // under the row. Every note stays on the button\'s title and aria-label.\n\
    buildSteps() {\n\
      const list = el(\'ol\', { class: \'mk-step-list\' });\n\
      this.stepNodes = STEP_DEFS.map((def, index) => {\n\
        const note = el(\'span\', { class: \'mk-step-note\' });\n\
        const circle = el(\'span\', {\n\
          class: \'mk-step-index\',\n\
          \'aria-hidden\': \'true\',\n\
          text: String(index + 1),\n\
        });\n\
        const button = el(\'button\', { type: \'button\', class: \'mk-step\', \'data-state\': \'todo\' }, [\n\
          circle,\n\
          el(\'span\', { class: \'mk-step-body\' }, [\n\
            el(\'span\', { class: \'mk-step-label\', text: def.label }),\n\
            note,\n\
          ]),\n\
        ]);\n\
        button.addEventListener(\'click\', () => this.goToStep(def.target));\n\
        const item = el(\'li\', {}, [button]);\n\
        list.appendChild(item);\n\
        return { def, button, note, circle, item };\n\
      });\n\
      // Not live: the sentence follows every drag move, and the step buttons\n\
      // already carry the same state in their accessible names.\n\
      this.stepStatus = el(\'p\', { class: \'mk-step-status\' });\n\
      this.stepScroller = el(\'div\', { class: \'mk-steps-scroll\' }, [list]);\n\
      this.currentStepIndex = -1;\n\
      return el(\'nav\', { class: \'mk-steps\', \'aria-label\': \'Kymograph review sequence\' }, [\n\
        this.stepScroller,\n\
        this.stepStatus,\n\
      ]);\n\
    }\n\
\n\
    // The strip is a shortcut, not a wizard: every step stays reachable, and\n\
    // pressing one moves focus to the control that does the work.\n\
    goToStep(target) {\n\
      const targets = {\n\
        roi: this.roiList.querySelector(\'.mk-roi[aria-current="true"]\') ||\n\
          this.roiList.querySelector(\'.mk-roi\'),\n\
        projection: this.projectionCanvas,\n\
        direction: this.directionSelect,\n\
        kymograph: this.kymoCanvas,\n\
        endpoints: this.startFrame,\n\
        classification: this.classSelect,\n\
        exportReview: this.exportButtons?.[0],\n\
        // Not a review step: the QC banner\'s route to the full flag text. The\n\
        // section is rebuilt on every ROI change, so it is read at call time.\n\
        provenance: this.qcHeading || this.provenance,\n\
      };\n\
      const node = targets[target];\n\
      if (!node) return;\n\
      if (target === \'provenance\') this.openDrawer(\'info\');\n\
      if (target === \'provenance\' && this.detailsSection) this.detailsSection.open = true;\n\
      // Set `scroll-margin` on each jump target so `scrollIntoView` leaves space around it\n\
      // without changing layout.\n\
      node.style.scrollMarginTop = \'16px\';\n\
      node.style.scrollMarginBottom = \'96px\';\n\
      // block: \'nearest\' with no behavior option means an instant jump, which\n\
      // is what a reduced-motion preference asks for anyway.\n\
      node.scrollIntoView({ block: \'nearest\', inline: \'nearest\' });\n\
      if (!node.disabled) node.focus({ preventScroll: true });\n\
    }\n\
\n\
    // Each step reports done/blocked from state the page already holds. The\n\
    // first step that is neither becomes the current one, so the strip cannot\n\
    // claim progress the record does not show.\n\
    updateSteps() {\n\
      if (!this.stepNodes) return;\n\
      const roi = this.currentRoi();\n\
      const review = this.currentReview();\n\
      const decided = this.doc.rois.filter(\n\
        (value) => this.reviews.get(value.id).review_status !== \'proposed\',\n\
      ).length;\n\
      const total = this.doc.rois.length;\n\
      const geometry = roiGeometry(roi);\n\
      const decoded = this.currentDecoded();\n\
      const timeAxis = this.hasTimeAxis();\n\
      const presentation = this.measurementPresentationState();\n\
      const roiSegments = presentation.roiCounts.get(roi.id) || 0;\n\
      const phased = presentation.phasedByRoi.get(roi.id) || 0;\n\
      const directionKnown = review.growth_direction !== \'unknown\';\n\
      const phaseAvailable = directionKnown && this.doc.observation.marker_mode !== \'unknown\';\n\
      // A blocked step names what unblocks it. "no segment on this ROI" in the\n\
      // warning colour described the result of the block, not its cause.\n\
      const drawBlocker = !timeAxis\n\
        ? \'one frame: no time axis\'\n\
        : review.review_status === \'rejected\'\n\
          ? \'ROI rejected\'\n\
          : review.review_status !== \'accepted\' ? \'accept the ROI first\' : null;\n\
      const roiChosen = this.roiChosen || total === 1 || decided > 0 ||\n\
        this.measurements.length > 0;\n\
      const states = [\n\
        {\n\
          done: roiChosen,\n\
          blocked: false,\n\
          // Count first: the label is free text and the clamp cuts its end.\n\
          note: decided + \' of \' + total + \' decided · \' + this.lineName(roi.id),\n\
        },\n\
        {\n\
          done: review.review_status !== \'proposed\',\n\
          blocked: false,\n\
          // No-break spaces keep each number with its unit when the note wraps.\n\
          note: \'along\\u00a0\' + fmt(geometry.pathPx, 1) + \'\\u00a0px, straight\\u00a0\' +\n\
            fmt(geometry.endpointPx, 1) + \'\\u00a0px\',\n\
        },\n\
        {\n\
          done: review.review_status === \'accepted\' && directionKnown,\n\
          blocked: review.review_status === \'rejected\',\n\
          note: review.review_status === \'rejected\'\n\
            ? \'rejected: nothing to measure\'\n\
            : review.review_status + \' · direction \' + directionLabel(review.growth_direction),\n\
          reason: \'This ROI is rejected, so nothing on it can be measured.\',\n\
        },\n\
        {\n\
          // Reading is done once the reviewer has touched the kymograph (or\n\
          // already has segments on it); accepting the ROI alone is not.\n\
          done: review.review_status === \'accepted\' && timeAxis &&\n\
            (this.kymoReadRois.has(roi.id) || roiSegments > 0),\n\
          blocked: !timeAxis,\n\
          note: timeAxis\n\
            ? decoded.rows + \'\\u00a0frames × \' + decoded.cols + \'\\u00a0samples\'\n\
            : \'one frame: no time axis\',\n\
          reason: \'One loaded frame: the kymograph has no time axis.\',\n\
        },\n\
        {\n\
          done: roiSegments > 0,\n\
          blocked: drawBlocker !== null,\n\
          note: drawBlocker && !roiSegments\n\
            ? drawBlocker\n\
            : roiSegments\n\
              ? roiSegments + (roiSegments === 1 ? \' segment\' : \' segments\') +\n\
                \' on this ROI\'\n\
              : \'no segment on this ROI\',\n\
          reason: !timeAxis\n\
            ? \'Drawing needs a time axis, and this movie has one loaded frame.\'\n\
            : review.review_status === \'rejected\'\n\
              ? \'Drawing is closed on a rejected ROI.\'\n\
              : \'Drawing opens when you accept the ROI in Step 3.\',\n\
        },\n\
        {\n\
          done: roiSegments > 0 && phased === roiSegments,\n\
          blocked: !phaseAvailable,\n\
          note: !phaseAvailable\n\
            ? (directionKnown ? \'marker mode unknown\' : \'set a growth direction first\')\n\
            : roiSegments\n\
              ? phased + \' of \' + roiSegments + \' segments have a phase\'\n\
              : \'no segment yet\',\n\
          reason: directionKnown\n\
            ? \'Only unclassified is available while the marker mode is unknown.\'\n\
            : \'Phases open when you set a growth direction.\',\n\
        },\n\
        {\n\
          done: false,\n\
          blocked: this.integrity !== \'verified\',\n\
          note: this.integrity === \'checking\'\n\
            ? \'blocked: checking file integrity\'\n\
            : this.integrity === \'failed\'\n\
              ? \'blocked: digests do not match\'\n\
              : decided + \' of \' + total + \' ROI decisions · \' + this.measurements.length +\n\
                (this.measurements.length === 1 ? \' segment\' : \' segments\'),\n\
          reason: this.integrity === \'failed\'\n\
            ? \'Export is off because the file digests do not match.\'\n\
            : \'Export opens when the file integrity checks finish.\',\n\
        },\n\
      ];\n\
      let currentAssigned = false;\n\
      let current = -1;\n\
      let previousDone = false;\n\
      states.forEach((state, index) => {\n\
        const node = this.stepNodes[index];\n\
        // A tick means this step and every step before it is done, so the strip\n\
        // never shows a later step ticked while an earlier one is current.\n\
        const earned = state.done && (index === 0 || previousDone);\n\
        let name = state.blocked ? \'blocked\' : earned ? \'done\' : \'todo\';\n\
        if (!currentAssigned && !state.blocked && !earned) {\n\
          name = \'now\';\n\
          currentAssigned = true;\n\
          current = index;\n\
        }\n\
        node.button.dataset.state = name;\n\
        node.circle.textContent = name === \'done\' ? \'\\u2713\' : String(index + 1);\n\
        node.item.dataset.afterDone = String(previousDone);\n\
        previousDone = name === \'done\';\n\
        node.note.textContent = state.note;\n\
        // Notes wrap to two lines; step 1\'s carries the free-text ROI label and\n\
        // can still be clamped. Set unconditionally rather than on a measured\n\
        // overflow: the measurement would have to be redone on every resize,\n\
        // and a title that is sometimes absent is worse than one that is\n\
        // sometimes redundant. The aria-label below already carries the same\n\
        // text for readers who never see a tooltip.\n\
        node.note.title = state.note;\n\
        if (name === \'now\') node.button.setAttribute(\'aria-current\', \'step\');\n\
        else node.button.removeAttribute(\'aria-current\');\n\
        node.button.setAttribute(\n\
          \'aria-label\',\n\
          \'Step \' + (index + 1) + \', \' + node.def.label + \', \' +\n\
            STEP_STATE_WORDS[name] + \': \' + state.note + \'.\',\n\
        );\n\
      });\n\
      this.renderStepStatus(current, states);\n\
    }\n\
\n\
    // One sentence for the current step, then at most one for what is\n\
    // holding a later step back: the first blocked step after the current\n\
    // one, or the first blocked step at all when none is current.\n\
    renderStepStatus(current, states) {\n\
      if (!this.stepStatus) return;\n\
      const blocked = states.findIndex((state, index) => state.blocked && index > current);\n\
      const reason = blocked >= 0 ? \' \' + states[blocked].reason : \'\';\n\
      if (current < 0) {\n\
        this.stepStatus.replaceChildren(\n\
          el(\'strong\', { text: \'No step is open.\' }),\n\
          document.createTextNode(reason),\n\
        );\n\
      } else {\n\
        const def = STEP_DEFS[current];\n\
        this.stepStatus.replaceChildren(\n\
          el(\'strong\', {\n\
            text: \'Step \' + (current + 1) + \' of \' + STEP_DEFS.length + \' · \' + def.label + \'.\',\n\
          }),\n\
          document.createTextNode(\' \' + def.hint + \'.\' + reason),\n\
        );\n\
      }\n\
      // When the row scrolls sideways in a narrow pane, keep the current step\n\
      // on screen. Measured only when the current step changes.\n\
      if (current === this.currentStepIndex) return;\n\
      this.currentStepIndex = current;\n\
      const scroller = this.stepScroller;\n\
      if (current < 0 || !scroller || scroller.scrollWidth <= scroller.clientWidth + 1) return;\n\
      const box = scroller.getBoundingClientRect();\n\
      const item = this.stepNodes[current].item.getBoundingClientRect();\n\
      scroller.scrollLeft += item.left - box.left - (box.width - item.width) / 2;\n\
    }\n\
\n\
    buildSidebar() {\n\
      // A list of buttons, not a list of listitems: role="listitem" on the\n\
      // button would replace its button role, and the control would stop\n\
      // announcing that it can be pressed.\n\
      this.roiList = el(\'ul\', { class: \'mk-rois\', role: \'list\', \'aria-label\': \'Kymograph ROIs\' });\n\
      this.roiSummary = el(\'p\', {\n\
        class: \'mk-rois-summary\',\n\
        role: \'status\',\n\
        \'aria-live\': \'polite\',\n\
      });\n\
      this.roiHead = el(\'h2\', { class: \'mk-side-head\', text: this.linesHeading() });\n\
      const sidebar = el(\'aside\', { class: \'mk-sidebar\', \'aria-label\': \'Lines\' }, [\n\
        this.roiHead,\n\
        this.roiList,\n\
        this.roiSummary,\n\
      ]);\n\
      this.renderRoiList();\n\
      return sidebar;\n\
    }\n\
\n\
    // Open the measurement column beside the ROI list on wide screens and after the\n\
    // projection on narrow screens.\n\
    buildDecideCard() {\n\
      this.decideRoiName = el(\'p\', { class: \'mk-decide-roi\' });\n\
      this.decideRoiName.className = \'mk-sr-only\';\n\
      return el(\'section\', { class: \'mk-card mk-decide-card\', \'aria-label\': \'Line\' }, [\n\
        this.decideRoiName,\n\
        this.buildReviewControls(),\n\
      ]);\n\
    }\n\
\n\
    buildContextCard() {\n\
      this.provenance = el(\'div\', { class: \'mk-side-section\' });\n\
      this.geometry = el(\'div\', { class: \'mk-side-section\' });\n\
      // Length along the line and straight across: reference, so it lives here.\n\
      this.projectionGeometry = el(\'p\', { class: \'mk-help mk-geometry\' });\n\
      this.detailsSection = el(\'details\', { class: \'mk-card mk-context mk-closed-section\' }, [\n\
        el(\'summary\', { text: \'Details\' }),\n\
        el(\'p\', { class: \'mk-kicker\', text: \'mtrack · Kymographs\' }),\n\
        el(\'p\', { class: \'mk-help\', text: \'Source, sampling and checks for the selected line.\' }),\n\
        el(\'p\', { class: \'mk-help mk-facts\', text: this.factsLine || \'\' }),\n\
        this.qcBanner,\n\
        this.provenance,\n\
        this.geometry,\n\
        this.projectionGeometry,\n\
      ]);\n\
      return this.detailsSection;\n\
    }\n\
\n\
    // Closed by default. Written for a biologist reading a number, not for\n\
    // someone auditing the code.\n\
    buildMethodSection() {\n\
      const p = (text) => el(\'p\', { class: \'mk-help\', text });\n\
      return el(\'section\', { class: \'mk-side-section mk-method\' }, [\n\
        el(\'h3\', { text: \'How rates are computed\' }),\n\
        p(\'A kymograph stacks the intensity along one path, frame after frame. \' +\n\
          \'Time runs down, distance along the path runs across.\'),\n\
        p(\'A growing tip marked by EB comets draws a bright diagonal streak. \' +\n\
          \'Its slope is the growth speed: distance moved divided by time taken.\'),\n\
        p(\'mtrack finds each streak itself. It removes the still background, \' +\n\
          \'locates the brightest point in every frame, links points into streaks, \' +\n\
          \'and fits a straight line to each one, ignoring stray points.\'),\n\
        p(\'Each speed comes with an uncertainty from the fit. Short, faint or \' +\n\
          \'ragged streaks fail a quality cut-off and are not measured.\'),\n\
        p(\'The summary gives the median speed of the streaks that pass, with the \' +\n\
          \'middle half of the values (quartiles) as spread. Under 5 streaks it \' +\n\
          \'lists their speeds instead: too few for a rate.\'),\n\
        p(\'For a path that follows a tracked comet, the tracker\\u2019s speed for that comet \' +\n\
          \'is shown beside it. The two methods are independent, so a large gap is worth a look.\'),\n\
        p(\'Comets mark growth only. They cannot show pauses or shrinkage.\'),\n\
        p(\'Speeds are shown to three significant figures: a one-pixel shift at an \' +\n\
          \'end already moves the third figure.\'),\n\
        p(\'Streaks you draw or edit are exact on this page. Apply the exported review \' +\n\
          \'to store them in the record.\'),\n\
      ]);\n\
    }\n\
\n\
    buildProjectionPanel() {\n\
      this.projectionDesc = el(\'p\', {\n\
        id: \'mk-projection-description\',\n\
        class: \'mk-help\',\n\
        text: \'The movie projection with this line and its sampled band. The letter marks the \' +\n\
          \'line\\u2019s start, the arrowhead its end: left to right on the kymograph. \' +\n\
          \'Other lines are dashed; click one to open it.\',\n\
      });\n\
      this.projectionDesc.className = \'mk-sr-only\';\n\
      this.projectionCanvas = el(\'canvas\', {\n\
        class: \'mk-projection\',\n\
        tabindex: \'0\',\n\
        role: \'img\',\n\
        \'aria-label\': \'Source movie projection and selected sampling ROI\',\n\
        \'aria-describedby\': \'mk-projection-description\',\n\
      });\n\
      this.movieFrameLabel = el(\'span\', { hidden: true });\n\
      this.movieStrideLabel = el(\'span\', { hidden: true });\n\
      this.movieCaption = el(\'div\', { class: \'mk-movie-caption\', hidden: true }, [\n\
        this.movieFrameLabel, this.movieStrideLabel,\n\
      ]);\n\
      // The panel\'s CSS sizes the picture (beside the kymograph, an inset in\n\
      // its corner, or enlarged); the drawing keeps the movie\'s shape.\n\
      const source = this.doc.source;\n\
      this.projectionReadout = el(\'div\', { class: \'mk-readout\' });\n\
      this.projectionCanvas.addEventListener(\'pointermove\', (event) => this.onProjectionPointer(event));\n\
      // Moving a line: drag a point, or press on the line to add a bend there.\n\
      this.projectionCanvas.addEventListener(\'pointerdown\', (event) => this.onMovePointerDown(event));\n\
      this.projectionCanvas.addEventListener(\'pointerup\', (event) => this.finishLineDrag(event));\n\
      this.projectionCanvas.addEventListener(\'pointercancel\', (event) => this.finishLineDrag(event, true));\n\
      this.projectionCanvas.addEventListener(\'lostpointercapture\', (event) => this.finishLineDrag(event, true));\n\
      this.projectionCanvas.addEventListener(\'keydown\', (event) => this.onMoveKey(event));\n\
      this.moveBox = el(\'div\', { class: \'mk-move\', hidden: true });\n\
      // A click on another path\'s faint line opens that path\'s kymograph.\n\
      this.projectionCanvas.addEventListener(\'click\', (event) => {\n\
        if (this.move) return;\n\
        // The small inset in the kymograph\'s corner: a click enlarges it.\n\
        if (this.root.dataset.movie !== \'big\' &&\n\
          getComputedStyle(this.projectionCanvas).getPropertyValue(\'--mk-inset\').trim() === \'1\') {\n\
          this.setMovieBig(true);\n\
          return;\n\
        }\n\
        const rect = this.projectionCanvas.getBoundingClientRect();\n\
        const p = { x: event.clientX - rect.left, y: event.clientY - rect.top };\n\
        let best = null;\n\
        let bestD = 8;\n\
        for (const other of this.projectionOthers || []) {\n\
          for (let i = 1; i < other.pts.length; i++) {\n\
            const d = segmentDistance(p, { x: other.pts[i - 1][0], y: other.pts[i - 1][1] },\n\
              { x: other.pts[i][0], y: other.pts[i][1] });\n\
            if (d < bestD) { bestD = d; best = other.index; }\n\
          }\n\
        }\n\
        if (best !== null) this.selectRoi(best);\n\
      });\n\
      this.projectionCanvas.addEventListener(\'pointerleave\', () => {\n\
        this.projectionCursor = null;\n\
        this.renderProjectionReadout();\n\
        this.drawProjection();\n\
      });\n\
      this.projectionGeometry ||= el(\'p\', { class: \'mk-help mk-geometry\' });\n\
      return el(\'section\', { class: \'mk-panel mk-movie-panel\' }, [\n\
        el(\'h2\', { class: \'mk-panel-head\' }, [\n\
          el(\'span\', { text: \'Line on movie\' }),\n\
          el(\'span\', {\n\
            class: \'mk-panel-meta\',\n\
            \'data-value\': \'size\',\n\
            text: source.width_px + \' × \' + source.height_px + \' px\',\n\
          }),\n\
        ]),\n\
        this.projectionDesc,\n\
        el(\'div\', { class: \'mk-movie-bar\' }, [this.moveBox]),\n\
        el(\'div\', { class: \'mk-canvas-wrap\' }, [this.projectionCanvas, this.movieCaption, this.buildMovieToggle()]),\n\
        this.projectionReadout,\n\
      ]);\n\
    }\n\
\n\
    buildMovieToggle() {\n\
      this.movieToggle = el(\'button\', {\n\
        type: \'button\',\n\
        class: \'mk-movie-toggle\',\n\
        \'data-icon\': \'enlarge\',\n\
        \'aria-label\': \'Enlarge movie\',\n\
        \'aria-pressed\': \'false\',\n\
        title: \'Enlarge movie\',\n\
      });\n\
      this.movieToggle.addEventListener(\'click\', () => this.setMovieBig(this.root.dataset.movie !== \'big\'));\n\
      return this.movieToggle;\n\
    }\n\
\n\
    // Move a line: the person drags its points on the movie and the page hands\n\
    // back the mt_kymograph arguments that draw it there. The page computes\n\
    // nothing about the movie; it only reports the points, in source pixels.\n\
    startMove() {\n\
      const roi = this.currentRoi();\n\
      // The shown line\'s own points, not rounded: before any drag the moved\n\
      // line\'s copy says what Copy for chat says. A dragged point snaps to a\n\
      // pixel centre (moveSourcePoint); an arrow key moves a point by one.\n\
      const pts = roi.vertices_yx.map((point) => point.slice());\n\
      this.move = { roiIndex: this.selected, pts, start: roi.vertices_yx, active: 0, dragging: -1 };\n\
      this.renderMoveBox();\n\
      this.drawProjection();\n\
      this.projectionCanvas.focus({ preventScroll: true });\n\
    }\n\
\n\
    startNewLine() {\n\
      this.move = { roiIndex: this.selected, pts: [], start: [], active: 0, dragging: -1, isNew: true };\n\
      this.say(\'\');\n\
      this.renderMoveBox();\n\
      this.drawProjection();\n\
      this.projectionCanvas.focus({ preventScroll: true });\n\
    }\n\
\n\
    endMove() {\n\
      this.setTool(\'pick\');\n\
      this.kymoCanvas.focus({ preventScroll: true });\n\
    }\n\
\n\
    resetMove() {\n\
      if (!this.move) return;\n\
      const before = this.moveState();\n\
      this.move.pts = this.move.start.map((p) => p.slice());\n\
      this.move.active = 0;\n\
      this.recordLineMove(before);\n\
      this.renderMoveBox();\n\
      this.drawProjection();\n\
      this.projectionCanvas.focus({ preventScroll: true });\n\
    }\n\
\n\
    // A new bend halfway between the chosen point and the next one.\n\
    addBend() {\n\
      const move = this.move;\n\
      if (!move || move.pts.length < 2) return;\n\
      const before = this.moveState();\n\
      const i = Math.min(move.active, move.pts.length - 2);\n\
      const a = move.pts[i];\n\
      const b = move.pts[i + 1];\n\
      move.pts.splice(i + 1, 0, [Math.round((a[0] + b[0]) / 2), Math.round((a[1] + b[1]) / 2)]);\n\
      move.active = i + 1;\n\
      this.recordLineMove(before);\n\
      this.renderMoveBox();\n\
      this.drawProjection();\n\
    }\n\
\n\
    // ---- hand-off: a line as an mtrack mark and as an ImageJ macro ----\n\
\n\
    // The movie\'s file name as a mark names it: no folder, one line, never\n\
    // " · " (the separator). Replacing " · " can make a new one from " · · ",\n\
    // so it repeats until none is left.\n\
    markMovieName() {\n\
      let name = oneLine(String(this.doc.source.filename || \'\').split(/[\\\\/]/).pop());\n\
      while (name.includes(\' · \')) name = name.replace(/ · /g, \' - \');\n\
      return name && name !== \'.\' && name !== \'..\' ? name : \'unnamed movie\';\n\
    }\n\
\n\
    // The tracking result the lines came from, as the 12 characters a mark carries.\n\
    markResultPrefix() {\n\
      const id = this.doc.params?.roi_selection?.source_result_id;\n\
      const hex = typeof id === \'string\' ? id.replace(/^sha256:/, \'\') : \'\';\n\
      return /^[0-9a-f]{64}$/.test(hex) ? hex.slice(0, 12) : null;\n\
    }\n\
\n\
    // One mark block, as read by Python\'s marks.parse_text:\n\
    //   mtrack mark A · movie.ome.tif · result 3f9a2c1e7b0d\n\
    //   all frames · line x 120.0, y 88.0 to x 240.0, y 150.0 px (135.1 px, 19.9 µm) · track 57\n\
    //   note: ...\n\
    // Points are [y, x] in source pixels, origin at the centre of the top-left\n\
    // pixel; the text puts x first, to one decimal, as Fiji reads them.\n\
    lineMarkText(points, { id, roi = null, note = \'\' }) {\n\
      const one = (value) => Number(value).toFixed(1);\n\
      const header = [\'mtrack mark \' + id, this.markMovieName()];\n\
      const result = this.markResultPrefix();\n\
      if (result) header.push(\'result \' + result);\n\
      let px = 0;\n\
      for (let i = 1; i < points.length; i++) {\n\
        px += Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]);\n\
      }\n\
      const umPerPx = this.doc.source.pixel_size_um;\n\
      const length = one(px) + \' px\' +\n\
        (Number.isFinite(umPerPx) && umPerPx > 0 ? \', \' + one(px * umPerPx) + \' µm\' : \'\');\n\
      const detail = [\'all frames\',\n\
        \'line \' + points.map((p) => \'x \' + one(p[1]) + \', y \' + one(p[0])).join(\' to \') + \' px (\' + length + \')\'];\n\
      if (roi && Number.isInteger(roi.source_track_id)) detail.push(\'track \' + roi.source_track_id);\n\
      const block = [header.join(\' · \'), detail.join(\' · \')];\n\
      const words = oneLine(note).replace(/\\s+/g, \' \');\n\
      if (words) block.push(\'note: \' + words);\n\
      return block.join(\'\\n\');\n\
    }\n\
\n\
    currentLineMark() {\n\
      const roi = this.currentRoi();\n\
      return this.lineMarkText(roi.vertices_yx, { id: this.lineLetter(roi.id), roi });\n\
    }\n\
\n\
    chatRequest(sentence, lines) {\n\
      return sentence + \'\\n\\n```text\\nFor the assistant\\n\' + lines.join(\'\\n\') + \'\\n```\';\n\
    }\n\
\n\
    chatText() {\n\
      const line = \'line \' + this.lineLetter(this.currentRoi().id);\n\
      const movie = this.markMovieName();\n\
      const streak = this.pickedSegment() || this.pickedMeasurement();\n\
      const mark = this.currentLineMark();\n\
      if (!streak) return this.chatRequest(\'Look at the kymograph along \' + line + \' of \' + movie + \'.\', [mark]);\n\
      const rate = streak.rate || this.handRate(streak);\n\
      const rateText = fmtRate(rate.value, rate.unit) + \' \' + rate.unit;\n\
      const temporal = this.v.temporal;\n\
      const time = (point) => this.sourceTime(point.frame);\n\
      const span = (value) => fmt(value(streak.start), 1) + \'–\' + fmt(value(streak.end), 1);\n\
      const frames = span((point) => this.sourceFrame(point.frame));\n\
      const end = (point) => {\n\
        const distance = this.v.spatial ? point.distance_px * this.doc.source.pixel_size_um : point.distance_px;\n\
        return fmt(distance, 1) + \' \' + (this.v.spatial ? \'µm\' : \'px\') + \', \' +\n\
          (temporal ? fmt(time(point), 1) + \' s\' : \'frame \' + fmt(this.sourceFrame(point.frame), 1));\n\
      };\n\
      return this.chatRequest(\'Look at this streak on \' + line +\n\
        \' of \' + movie + \': \' + rateText + \', \' + (temporal ? span(time) + \' s\' : \'frames \' + frames) + \'.\', [\n\
        \'Streak ID: \' + oneLine(streak.id),\n\
        \'Rate: \' + rateText,\n\
        \'Phase: \' + CLASSIFICATION_LABELS[streak.classification],\n\
        \'Start: \' + end(streak.start),\n\
        \'End: \' + end(streak.end),\n\
        ...(temporal ? [\'Movie frames: \' + frames] : []),\n\
        \'\',\n\
        mark,\n\
      ]);\n\
    }\n\
\n\
    copyForChat() {\n\
      if (this.copyChatButton.disabled) return;\n\
      const move = this.tool === \'line\' ? this.moveRequest() : null;\n\
      if (this.tool === \'line\' && !move) return;\n\
      return this.copyText(move || this.chatText(), this.copyChatButton,\n\
        \'Copy for chat\', CHAT_COPIED, !!move);\n\
    }\n\
\n\
    fijiRequest() {\n\
      return this.chatRequest(\'Make a kymograph from the line I drew in Fiji for \' + this.markMovieName() + \'.\', [\n\
        \'I will attach the line as a .roi or RoiSet.zip file from Fiji’s ROI Manager.\',\n\
        \'Use mt_kymograph with mode "line" and pass the attached file as roi_file.\',\n\
      ]);\n\
    }\n\
\n\
    // Fiji line vertices share our pixel-centre coordinates. The macro uses\n\
    // validated numbers and a generated line letter, with no free-text fields.\n\
    currentLineMacro() {\n\
      if (this.doc.source.pixel_resample) return \'\';\n\
      const roi = this.currentRoi();\n\
      const points = this.displayedLinePoints();\n\
      if (!lineHasPath(points)) return \'\';\n\
      const { width_px: width, height_px: height } = this.doc.source;\n\
      const name = this.lineLetter(roi.id);\n\
      const letter = /^[A-Z]{1,3}$|^m[0-9]{1,6}$/.test(name) ? name : letterAt(this.selected);\n\
      const one = (value) => Number(value).toFixed(1);\n\
      const xs = points.map((p) => one(p[1]));\n\
      const ys = points.map((p) => one(p[0]));\n\
      const draw = points.length === 2\n\
        ? \'makeLine(\' + xs[0] + \', \' + ys[0] + \', \' + xs[1] + \', \' + ys[1] + \');\'\n\
        : \'makeSelection("polyline", newArray(\' + xs.join(\', \') + \'), newArray(\' + ys.join(\', \') + \'));\';\n\
      return [\n\
        \'// mtrack kymograph line \' + letter,\n\
        \'// In Fiji: Plugins > New > Macro, paste, Run.\',\n\
        \'if (nImages == 0) exit("Open the movie in Fiji first.");\',\n\
        // Older records carry no pixel resampling metadata. Keep Fiji\'s aspect\n\
        // check for those records and for the image the person actually opens.\n\
        \'getPixelSize(unit, pixelWidth, pixelHeight, voxelDepth);\',\n\
        \'if (abs(pixelWidth - pixelHeight) > 0.001 * maxOf(pixelWidth, pixelHeight)) \' +\n\
          \'exit("This movie has rectangular pixels. Draw the line in Fiji on the movie itself.");\',\n\
        \'if (getWidth() != \' + width + \' || getHeight() != \' + height + \') exit("This image is not the movie the marks were drawn on: that movie is \' +\n\
          width + \' x \' + height + \' pixels.");\',\n\
        \'run("Line Width...", "line=\' + roi.width_px + \'");\',\n\
        draw,\n\
        \'roiManager("Add");\',\n\
        \'roiManager("Select", roiManager("count") - 1);\',\n\
        \'roiManager("Rename", "\' + letter + \'");\',\n\
        \'RoiManager.setPosition(0);\',\n\
      ].join(\'\\n\');\n\
    }\n\
\n\
    buildFijiMenu() {\n\
      const item = (text, title, content, reply, copiesLine = false) => {\n\
        const button = el(\'button\', { type: \'button\', role: \'menuitem\', text, title });\n\
        button.addEventListener(\'click\', () => {\n\
          this.closePopover(true);\n\
          this.copyText(content(), this.fijiButton, text, reply, copiesLine);\n\
        });\n\
        return button;\n\
      };\n\
      this.fijiItems = [\n\
        item(\'Copy for ImageJ\', \'Copy a macro that adds this line to the ROI Manager\',\n\
          () => this.currentLineMacro(), \'Copied. In Fiji, open Plugins › New › Macro.\', true),\n\
        item(\'Copy request: a line from Fiji\', \'Ask the assistant to make a kymograph from a line you saved in Fiji\',\n\
          () => this.fijiRequest(), CHAT_COPIED),\n\
      ];\n\
      const blockedNote = this.doc.source.pixel_resample\n\
        ? el(\'p\', { class: \'mk-help mk-fiji-note\', text: FIJI_RESAMPLED }) : null;\n\
      const menu = el(\'div\', { class: \'mk-popover mk-fiji-menu\', role: \'menu\', \'aria-label\': \'Fiji\', hidden: true },\n\
        [this.fijiItems[0], blockedNote, this.fijiItems[1]]);\n\
      this.bindPopover(this.fijiButton, menu, \'menu\');\n\
      return menu;\n\
    }\n\
\n\
    bindPopover(button, panel, role) {\n\
      button.setAttribute(\'aria-expanded\', \'false\');\n\
      button.setAttribute(\'aria-haspopup\', role);\n\
      button.addEventListener(\'click\', () => {\n\
        if (this.openPopover?.panel === panel) {\n\
          this.closePopover(true);\n\
          return;\n\
        }\n\
        this.closePopover();\n\
        this.closeExportMenu();\n\
        panel.hidden = false;\n\
        button.setAttribute(\'aria-expanded\', \'true\');\n\
        this.openPopover = { button, panel };\n\
        const anchor = button.getBoundingClientRect();\n\
        const short = innerHeight < 560;\n\
        const left = short ? anchor.right + 6 : anchor.right - panel.offsetWidth;\n\
        const top = short ? Math.min(anchor.top, innerHeight - panel.offsetHeight - 8) : anchor.bottom + 5;\n\
        panel.style.left = Math.max(8, Math.min(left, innerWidth - panel.offsetWidth - 8)) + \'px\';\n\
        panel.style.top = Math.max(40, top) + \'px\';\n\
        (panel.querySelector(\'button:not(:disabled), select, input\') || panel).focus({ preventScroll: true });\n\
      });\n\
      if (role === \'menu\') panel.addEventListener(\'keydown\', (event) => {\n\
        if (event.key !== \'ArrowUp\' && event.key !== \'ArrowDown\') return;\n\
        const items = [...panel.querySelectorAll(\'[role="menuitem"]:not(:disabled)\')];\n\
        if (!items.length) return;\n\
        const next = items.indexOf(document.activeElement) + (event.key === \'ArrowDown\' ? 1 : -1);\n\
        items[(next + items.length) % items.length]?.focus();\n\
        event.preventDefault();\n\
      });\n\
    }\n\
\n\
    closePopover(returnFocus = false) {\n\
      if (!this.openPopover) return false;\n\
      const { button, panel } = this.openPopover;\n\
      this.openPopover = null;\n\
      panel.hidden = true;\n\
      button.setAttribute(\'aria-expanded\', \'false\');\n\
      if (returnFocus) button.focus({ preventScroll: true });\n\
      return true;\n\
    }\n\
\n\
    // Copy, say so on the button for a moment, or open the copy-out panel with\n\
    // the text when the host refuses the clipboard.\n\
    async copyText(text, button, title, reply, copiesLine = false) {\n\
      if (!text || this.integrity !== \'verified\') return;\n\
      const draft = copiesLine && this.hasUnsavedLine() ? this.moveState() : null;\n\
      const lineSaved = () => {\n\
        if (!draft) return;\n\
        this.lineHandoff = draft;\n\
        this.syncReviewSaveState();\n\
      };\n\
      const operationVersion = ++this.handoffOperationVersion;\n\
      const actionVersion = this.actionVersion;\n\
      try {\n\
        if (!globalThis.navigator?.clipboard?.writeText) throw new Error(\'no clipboard\');\n\
        // A frame whose policy refuses the clipboard goes straight to the panel.\n\
        const policy = document.permissionsPolicy || document.featurePolicy;\n\
        if (policy?.allowsFeature && !policy.allowsFeature(\'clipboard-write\')) throw new Error(\'clipboard refused\');\n\
        await navigator.clipboard.writeText(text);\n\
        if (this.destroyed || operationVersion !== this.handoffOperationVersion) return;\n\
        lineSaved();\n\
        const labelNode = button.querySelector(\'.mk-tool-label\') || button;\n\
        const label = button.dataset.label || labelNode.textContent;\n\
        button.dataset.label = label;\n\
        labelNode.textContent = \'Copied\';\n\
        if (reply !== CHAT_COPIED || actionVersion === this.actionVersion) this.say(reply);\n\
        this.copyTimers ||= new Map();\n\
        clearTimeout(this.copyTimers.get(button));\n\
        this.copyTimers.set(button, setTimeout(() => {\n\
          if (!this.destroyed) labelNode.textContent = label;\n\
        }, 1600));\n\
      } catch {\n\
        if (this.destroyed || operationVersion !== this.handoffOperationVersion) return;\n\
        this.showHandoff(title, text, button);\n\
        if (draft) {\n\
          this.handoff.querySelector(\'textarea\')?.addEventListener(\'copy\', (event) => {\n\
            const field = event.currentTarget;\n\
            if (event.isTrusted && field.selectionStart === 0 && field.selectionEnd === text.length) lineSaved();\n\
          });\n\
        }\n\
      }\n\
    }\n\
\n\
    displayedLinePoints() {\n\
      return this.move?.roiIndex === this.selected ? this.move.pts : this.currentRoi().vertices_yx;\n\
    }\n\
\n\
    moveMark() {\n\
      const move = this.move;\n\
      const points = this.displayedLinePoints();\n\
      if (!move || !lineHasPath(points)) return \'\';\n\
      const letter = this.lineLetter(this.currentRoi().id);\n\
      return this.lineMarkText(points, move.isNew ? {\n\
        id: letter + \'-new\',\n\
        note: \'make a kymograph along this new path, with the same settings as line \' + letter,\n\
      } : {\n\
        id: letter + \'-moved\',\n\
        note: \'redraw kymograph line \' + letter + \' along this path, with the same settings\',\n\
      });\n\
    }\n\
\n\
    moveRequest() {\n\
      const mark = this.moveMark();\n\
      if (!mark) return \'\';\n\
      const line = \'line \' + this.lineLetter(this.currentRoi().id);\n\
      const movie = this.markMovieName();\n\
      const sentence = this.move.isNew\n\
        ? \'Make a kymograph along this new line in \' + movie + \'.\'\n\
        : \'Redraw kymograph \' + line + \' of \' + movie + \' along this path.\';\n\
      return this.chatRequest(sentence, [mark]);\n\
    }\n\
\n\
    renderMoveBox() {\n\
      if (!this.moveBox) return;\n\
      this.syncReviewSaveState();\n\
      this.syncHandoffActions();\n\
      const move = this.move;\n\
      this.moveBox.hidden = !move;\n\
      this.projectionCanvas.toggleAttribute(\'data-moving\', !!move);\n\
      if (!move) {\n\
        this.moveBox.replaceChildren();\n\
        return;\n\
      }\n\
      this.projectionCanvas.dataset.moving = String(move.pts.length);\n\
      const mark = this.moveMark();\n\
      const ready = !!mark;\n\
      const label = move.isNew ? \'Copy new line\' : \'Copy moved line\';\n\
      const copy = el(\'button\', {\n\
        type: \'button\', text: label, disabled: this.copyChatButton.disabled,\n\
        title: this.copyChatButton.disabled ? this.copyChatButton.title : null,\n\
        \'aria-label\': move.isNew ? \'Copy the new line for the chat\' : \'Copy the moved line for the chat\',\n\
      });\n\
      copy.addEventListener(\'click\', () => this.copyText(this.moveRequest(), copy,\n\
        move.isNew ? \'New line\' : \'Moved line\', CHAT_COPIED, true));\n\
      const button = (label, action, disabled = false) => {\n\
        const node = el(\'button\', { type: \'button\', class: \'mk-btn-quiet\', text: label, disabled });\n\
        node.addEventListener(\'click\', action);\n\
        return node;\n\
      };\n\
      this.syncToolHint();\n\
      this.moveBox.replaceChildren(\n\
        el(\'code\', { text: mark, class: \'mk-sr-only\' }),\n\
        el(\'div\', { class: \'mk-btn-row\' }, [\n\
          copy,\n\
          button(move.isNew ? \'Move line\' : \'New line\', () => {\n\
            if (move.isNew) this.startMove();\n\
            else this.startNewLine();\n\
          }),\n\
          button(\'Add bend\', () => this.addBend(), !ready),\n\
          button(\'Reset\', () => this.resetMove()),\n\
          button(\'Done\', () => this.endMove()),\n\
        ]),\n\
      );\n\
    }\n\
\n\
    // Canvas position of a source pixel, as drawProjection draws it.\n\
    moveCanvasPoint(p) {\n\
      const { x0, y0, scale } = this.projectionPlot;\n\
      return { x: x0 + (p[1] + 0.5) * scale, y: y0 + (p[0] + 0.5) * scale };\n\
    }\n\
\n\
    moveSourcePoint(event) {\n\
      const rect = this.projectionCanvas.getBoundingClientRect();\n\
      const { x0, y0, scale } = this.projectionPlot;\n\
      const source = this.doc.source;\n\
      const x = (event.clientX - rect.left - x0) / scale - 0.5;\n\
      const y = (event.clientY - rect.top - y0) / scale - 0.5;\n\
      return [\n\
        Math.min(Math.max(Math.round(y), 0), source.height_px - 1),\n\
        Math.min(Math.max(Math.round(x), 0), source.width_px - 1),\n\
      ];\n\
    }\n\
\n\
    onMovePointerDown(event) {\n\
      const move = this.move;\n\
      if (!move || !this.projectionPlot || event.button !== 0 ||\n\
          event.isPrimary === false || move.pointerId !== undefined) return;\n\
      const rect = this.projectionCanvas.getBoundingClientRect();\n\
      const p = { x: event.clientX - rect.left, y: event.clientY - rect.top };\n\
      const at = move.isNew && move.pts.length < 2 ? [] : move.pts.map((q) => this.moveCanvasPoint(q));\n\
      const before = this.moveState();\n\
      let hit = -1;\n\
      let hitD = 12;\n\
      at.forEach((q, i) => {\n\
        const d = Math.hypot(q.x - p.x, q.y - p.y);\n\
        if (d < hitD) { hitD = d; hit = i; }\n\
      });\n\
      move.dragOrigin = hit < 0 ? null : { x: event.clientX, y: event.clientY };\n\
      if (hit < 0) {\n\
        let seg = -1;\n\
        let segD = 8;\n\
        for (let i = 1; i < at.length; i++) {\n\
          const d = segmentDistance(p, at[i - 1], at[i]);\n\
          if (d < segD) { segD = d; seg = i; }\n\
        }\n\
        if (seg < 0) {\n\
          if (!move.isNew) return;\n\
          hit = move.pts.length;\n\
          move.pts.push(this.moveSourcePoint(event));\n\
          move.firstDragPoint = hit === 0;\n\
        } else {\n\
          move.pts.splice(seg, 0, this.moveSourcePoint(event));\n\
          hit = seg;\n\
        }\n\
      }\n\
      move.active = hit;\n\
      move.dragging = hit;\n\
      move.pointerId = event.pointerId;\n\
      move.before = before;\n\
      this.projectionCanvas.focus({ preventScroll: true });\n\
      this.projectionCanvas.setPointerCapture?.(event.pointerId);\n\
      event.preventDefault();\n\
      this.renderMoveBox();\n\
      this.drawProjection();\n\
    }\n\
\n\
    finishLineDrag(event, cancelled = false) {\n\
      const move = this.move;\n\
      if (!move || move.pointerId !== event.pointerId) return;\n\
      if (!cancelled) this.onProjectionPointer(event);\n\
      move.dragging = -1;\n\
      move.dragOrigin = null;\n\
      move.pointerId = undefined;\n\
      move.firstDragPoint = false;\n\
      const before = move.before;\n\
      move.before = null;\n\
      if (cancelled) this.restoreLineMove(before);\n\
      else this.recordLineMove(before);\n\
    }\n\
\n\
    moveState() {\n\
      const { roiIndex, pts, start, active, isNew } = this.move;\n\
      return { roiIndex, pts: pts.map((point) => point.slice()), start, active, isNew };\n\
    }\n\
\n\
    restoreLineMove(state) {\n\
      if (this.tool !== \'line\') this.setTool(\'line\');\n\
      this.move = { ...state, pts: state.pts.map((point) => point.slice()), dragging: -1 };\n\
      this.renderMoveBox();\n\
      this.syncToolHint();\n\
      this.drawProjection();\n\
      this.projectionCanvas.focus({ preventScroll: true });\n\
    }\n\
\n\
    recordLineMove(before) {\n\
      const after = this.moveState();\n\
      if (sameLinePoints(before.pts, after.pts)) return;\n\
      this.recordChange(\'line move\', () => this.restoreLineMove(before), () => this.restoreLineMove(after), true);\n\
    }\n\
\n\
    onMoveKey(event) {\n\
      const move = this.move;\n\
      if (!move || !move.pts.length) return;\n\
      const steps = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] };\n\
      const source = this.doc.source;\n\
      if (event.key === \'Enter\') {\n\
        move.active = (move.active + 1) % move.pts.length;\n\
      } else if (steps[event.key]) {\n\
        const before = this.moveState();\n\
        const k = event.shiftKey ? 10 : 1;\n\
        const p = move.pts[move.active];\n\
        p[0] = Math.min(Math.max(p[0] + steps[event.key][0] * k, 0), source.height_px - 1);\n\
        p[1] = Math.min(Math.max(p[1] + steps[event.key][1] * k, 0), source.width_px - 1);\n\
        this.recordLineMove(before);\n\
      } else {\n\
        return;\n\
      }\n\
      event.preventDefault();\n\
      this.renderMoveBox();\n\
      this.drawProjection();\n\
    }\n\
\n\
    // Path length is what the kymograph\'s distance axis measures. The straight\n\
    // start-to-end distance is what the projection shows. A ratio above 1 is the amount\n\
    // by which the two disagree, which a bent ROI has to declare.\n\
    renderProjectionGeometry() {\n\
      if (!this.projectionGeometry) return;\n\
      const roi = this.currentRoi();\n\
      const geometry = roiGeometry(roi);\n\
      const pixelSize = this.v.spatial ? this.doc.source.pixel_size_um : null;\n\
      // One decimal of a pixel and three figures of a micrometre: the ROI is\n\
      // placed by hand, so 65.867 µm claimed precision the line never had.\n\
      const withUm = (value) => fmt(value, 1) + \' px\' +\n\
        (pixelSize === null ? \'\' : \' (\' + fmtSig(value * pixelSize, 3) + \' µm)\');\n\
      const parts = [\n\
        \'along the line \' + withUm(geometry.pathPx),\n\
        \'start to end straight \' + withUm(geometry.endpointPx),\n\
        geometry.ratio === null\n\
          ? \'path/straight unavailable: start and end coincide\'\n\
          : \'path/straight \' + geometry.ratio.toFixed(3),\n\
        geometry.vertices + (geometry.vertices === 1 ? \' vertex\' : \' vertices\'),\n\
      ];\n\
      this.projectionGeometry.textContent = parts.join(\' · \') +\n\
        (geometry.ratio !== null && geometry.ratio > 1.02\n\
          ? \'. The line bends, so kymograph distance runs along it, not straight from start to end.\'\n\
          : \'\');\n\
    }\n\
\n\
    buildKymographCard() {\n\
      this.rangeSelect = el(\'select\', { \'aria-label\': \'Kymograph display range preset\' }, [\n\
        makeOption(\'percentile\', \'Percentile 1–99.5%\', true),\n\
        makeOption(\'record\', \'Record display range\', false),\n\
        makeOption(\'full\', \'Full data range\', false),\n\
        makeOption(\'custom\', \'Custom (sliders)\', false),\n\
      ]);\n\
      this.rangeSelect.addEventListener(\'change\', () => this.applyRangePreset());\n\
      this.blackInput = el(\'input\', {\n\
        type: \'range\', min: \'0\', max: \'1000\', step: \'1\',\n\
        \'aria-label\': \'Kymograph black point\',\n\
      });\n\
      this.whiteInput = el(\'input\', {\n\
        type: \'range\', min: \'0\', max: \'1000\', step: \'1\',\n\
        \'aria-label\': \'Kymograph white point\',\n\
      });\n\
      this.invertInput = el(\'input\', { type: \'checkbox\' });\n\
      this.blackValue = el(\'span\', { class: \'mk-small\' });\n\
      this.whiteValue = el(\'span\', { class: \'mk-small\' });\n\
      const blackWrap = sliderControl(\'Black point\', this.blackInput, this.blackValue);\n\
      const whiteWrap = sliderControl(\'White point\', this.whiteInput, this.whiteValue);\n\
      const invertWrap = control(\'Invert display\', this.invertInput, \'mk-check\');\n\
      for (const input of [this.blackInput, this.whiteInput, this.invertInput]) {\n\
        input.addEventListener(\'input\', () => this.updateContrast(true));\n\
      }\n\
      this.aspectSelect = el(\'select\', { \'aria-label\': \'Kymograph pixel aspect\' }, [\n\
        makeOption(\'fit\', \'Stretch to panel\', true),\n\
        makeOption(\'square\', \'Square pixels\', false),\n\
      ]);\n\
      this.aspectSelect.addEventListener(\'change\', () => {\n\
        this.aspect = this.aspectSelect.value;\n\
        this.markKymoRead();\n\
        this.drawKymograph();\n\
      });\n\
      this.scaleReadout = el(\'div\', {\n\
        class: \'mk-scale\',\n\
        role: \'status\',\n\
        \'aria-live\': \'polite\',\n\
      });\n\
      this.kymoNotice = el(\'p\', { class: \'mk-notice\', hidden: \'hidden\', role: \'status\' });\n\
\n\
      this.kymoDesc = el(\'p\', {\n\
        id: \'mk-kymograph-description\',\n\
        class: \'mk-sr-only\',\n\
        text: \'Distance runs from the line\\u2019s start, left to right; time runs down. With Streak, drag to \' +\n\
          \'draw a streak, or use the arrow keys and Enter at each end.\',\n\
      });\n\
      this.kymoTitle = el(\'h2\', { class: \'mk-kymo-title\' });\n\
      this.kymoCounts = el(\'p\', { class: \'mk-line-counts\', \'data-part\': \'line-counts\', hidden: true });\n\
      this.kymoHelp = el(\'p\', {\n\
        class: \'mk-help\',\n\
      });\n\
      this.kymoCanvas = el(\'canvas\', {\n\
        class: \'mk-kymograph\',\n\
        tabindex: \'0\',\n\
        role: \'img\',\n\
        \'aria-label\': \'Intensity kymograph, distance horizontally and time downward\',\n\
        \'aria-describedby\': \'mk-kymograph-description\',\n\
      });\n\
      this.movieSweep = el(\'div\', { class: \'mk-movie-sweep\', hidden: true, \'aria-hidden\': \'true\' });\n\
      this.kymoCanvas.addEventListener(\'pointerdown\', (event) => this.onKymoDown(event));\n\
      this.kymoCanvas.addEventListener(\'pointermove\', (event) => this.onKymoMove(event));\n\
      this.kymoCanvas.addEventListener(\'pointerup\', (event) => this.onKymoUp(event));\n\
      this.kymoCanvas.addEventListener(\'pointercancel\', (event) => this.cancelKymoDrag(event));\n\
      this.kymoCanvas.addEventListener(\n\
        \'lostpointercapture\',\n\
        (event) => this.cancelKymoDrag(event),\n\
      );\n\
      this.kymoCanvas.addEventListener(\'pointerleave\', () => {\n\
        this.kymoHover = false;\n\
        if (this.statusCursor) this.statusCursor.textContent = \'\';\n\
        if (!this.dragging && this.hoveredAuto) {\n\
          this.hoveredAuto = null;\n\
          this.drawKymograph();\n\
        }\n\
        if (this.dragging || this.hovered === null) return;\n\
        this.hovered = null;\n\
        this.hoveredMeasurement = null;\n\
        this.syncRowHighlight();\n\
        this.drawKymograph();\n\
      });\n\
      this.kymoCanvas.addEventListener(\'keydown\', (event) => this.onKymoKey(event));\n\
      this.kymoCanvas.addEventListener(\'focus\', () => this.markKymoRead());\n\
      // Pointer motion can update this dozens of times a second. Making the\n\
      // visible readout live flooded assistive technology with coordinates;\n\
      // the dedicated hidden status below is updated only by keyboard moves.\n\
      this.kymoReadout = el(\'div\', { class: \'mk-readout\' });\n\
      this.kymoCursorStatus = el(\'div\', {\n\
        class: \'mk-sr-only\',\n\
        role: \'status\',\n\
        \'aria-live\': \'polite\',\n\
        \'aria-atomic\': \'true\',\n\
      });\n\
\n\
      this.draftBar = el(\'div\', {\n\
        class: \'mk-draft-bar\',\n\
        role: \'group\',\n\
        \'aria-label\': \'Streak draft\',\n\
        hidden: true,\n\
      });\n\
\n\
      // The two hand-offs for the shown line, above the picture so they are on\n\
      // the first screen at every panel size: a mark for the chat, a macro for\n\
      // ImageJ. Each is a copy; where the clipboard is refused the text opens\n\
      // in the copy-out panel to copy by hand.\n\
      this.copyChatButton = el(\'button\', {\n\
        type: \'button\',\n\
        class: \'mk-btn-primary mk-copy-chat\',\n\
        text: \'Copy for chat\',\n\
        title: \'Copy the picked streak or shown line for chat (c)\',\n\
        \'aria-keyshortcuts\': \'C\',\n\
      });\n\
      this.copyChatButton.addEventListener(\'click\', () => this.copyForChat());\n\
      this.fijiButton = el(\'button\', {\n\
        type: \'button\',\n\
        class: \'mk-copy-imagej\',\n\
        text: \'Fiji\',\n\
        title: \'Send this line to Fiji or bring a line back\',\n\
      });\n\
      // The mark as page text too, for a host\'s own pointing tool, which reads\n\
      // element text and not canvas pixels.\n\
      this.lineMarkNode = el(\'p\', { class: \'mk-sr-only\', \'data-v\': \'\', \'data-mark\': \'line\' });\n\
      this.kymoCard = el(\'section\', { class: \'mk-card mk-kymo-card\' }, [\n\
        el(\'div\', { class: \'mk-card-head mk-kymo-head\' }, [\n\
          this.kymoTitle,\n\
          el(\'div\', { class: \'mk-line-actions\', role: \'group\', \'aria-label\': \'Hand off this line\' }, [\n\
            this.copyChatButton,\n\
            this.fijiButton,\n\
          ]),\n\
          this.kymoCounts,\n\
          this.lineMarkNode,\n\
          this.kymoDesc,\n\
          this.kymoHelp,\n\
        ]),\n\
        // Two groups, so a narrow pane wraps the contrast pair and the view\n\
        // options as units instead of leaving one control on a row alone.\n\
        el(\'div\', { class: \'mk-toolbar mk-control-row\', role: \'group\', \'aria-label\': \'Contrast\' }, [\n\
          el(\'span\', { class: \'mk-control-label\', text: \'Contrast\' }),\n\
          el(\'div\', { class: \'mk-toolbar-group\' }, [blackWrap, whiteWrap]),\n\
          el(\'div\', { class: \'mk-toolbar-group\' }, [\n\
            this.rangeSelect,\n\
            this.aspectSelect,\n\
            invertWrap,\n\
          ]),\n\
        ]),\n\
        this.kymoNotice,\n\
        el(\'div\', { class: \'mk-kymo-wrap\' }, [\n\
          el(\'div\', { class: \'mk-canvas-wrap\' }, [this.kymoCanvas, this.movieSweep]),\n\
        ]),\n\
        this.buildLegend(),\n\
        this.scaleReadout,\n\
        this.kymoReadout,\n\
        this.kymoCursorStatus,\n\
        this.draftBar,\n\
      ]);\n\
      return this.kymoCard;\n\
    }\n\
\n\
    // Step 5 sits inside the kymograph card, between the image and the draft\n\
    // strip, so the page reads 4, 5, 6 top to bottom.\n\
    buildMeasureCard() {\n\
      const section = el(\'section\', { class: \'mk-panel mk-step5\' }, [\n\
        this.buildDraftControls(),\n\
      ]);\n\
      this.measureSection = section;\n\
      this.kymoCard.insertBefore(section, this.draftBar);\n\
      return section;\n\
    }\n\
\n\
    buildReviewControls() {\n\
      this.directionSelect = el(\'select\', {\n\
        \'aria-label\': \'Growth direction for selected ROI\',\n\
        disabled: \'disabled\',\n\
      }, [\n\
        makeOption(\'unknown\', \'Unknown\', false),\n\
        makeOption(\'start_to_end\', \'Start to end\', false),\n\
        makeOption(\'end_to_start\', \'End to start\', false),\n\
      ]);\n\
      this.directionSelect.addEventListener(\'change\', () => {\n\
        // The app is visible while its asynchronous file hashes are running.\n\
        // Scripted events can still reach disabled controls, so guard the\n\
        // mutation as well as disabling its UI until verification succeeds.\n\
        if (this.integrity !== \'verified\') {\n\
          this.directionSelect.value = this.currentReview().growth_direction;\n\
          return;\n\
        }\n\
        const roi = this.currentRoi();\n\
        const review = this.reviews.get(roi.id);\n\
        const previous = { ...review };\n\
        const affected = this.measurements.filter((measurement) => measurement.roi_id === roi.id);\n\
        const priorMarks = affected.map((measurement) => ({ ...measurement }));\n\
        this.roiChosen = true;\n\
        review.growth_direction = this.directionSelect.value;\n\
        review.direction_source = review.growth_direction === \'unknown\' ? \'unknown\' : \'reviewer\';\n\
        let downgraded = 0;\n\
        for (const measurement of affected) {\n\
          measurement.authoritative = null;\n\
          if (review.growth_direction === \'unknown\') {\n\
            if (measurement.classification !== \'unclassified\') downgraded++;\n\
            measurement.classification = \'unclassified\';\n\
          } else if (\n\
            measurement.classification === \'growth\' ||\n\
            measurement.classification === \'shrink\'\n\
          ) {\n\
            const slope = this.previewFor(measurement).growth_axis_slope_px_per_frame;\n\
            const conflicts = measurement.classification === \'growth\' ? slope <= 0 : slope >= 0;\n\
            if (conflicts) {\n\
              measurement.classification = \'unclassified\';\n\
              downgraded++;\n\
            }\n\
          }\n\
        }\n\
        const updated = { ...review };\n\
        const updatedMarks = affected.map((measurement) => ({ ...measurement }));\n\
        const apply = (state, marks) => {\n\
          Object.assign(review, state);\n\
          affected.forEach((measurement, index) => Object.assign(measurement, marks[index]));\n\
        };\n\
        this.recordChange(\'line direction\', () => apply(previous, priorMarks), () => apply(updated, updatedMarks));\n\
        if (review.growth_direction === \'unknown\') this.classSelect.value = \'unclassified\';\n\
        // Direction review can downgrade classifications and always replaces\n\
        // Python authority for this ROI, both of which feed the cached table\n\
        // summary even though the visible record set itself is unchanged.\n\
        this.invalidateMeasurementPresentation();\n\
        this.populateClassifications();\n\
        this.renderRoiList();\n\
        this.renderProvenance();\n\
        this.renderPreview();\n\
        if (downgraded) {\n\
          this.addPreviewNote(downgraded +\n\
            (downgraded === 1 ? \' existing phase was\' : \' existing phases were\') +\n\
            \' cleared to unclassified because the direction changed.\');\n\
        }\n\
        this.renderDecisionState();\n\
        this.renderTable();\n\
        this.drawProjection();\n\
        this.drawKymograph();\n\
        this.markReviewDirty();\n\
      });\n\
      this.acceptButton = el(\'button\', {\n\
        type: \'button\', text: \'Accept line\', disabled: \'disabled\',\n\
      });\n\
      this.rejectButton = el(\'button\', {\n\
        type: \'button\',\n\
        text: \'Reject line\',\n\
        class: \'mk-btn-danger\',\n\
        disabled: \'disabled\',\n\
      });\n\
      this.acceptButton.addEventListener(\'click\', () => this.setReviewStatus(\'accepted\'));\n\
      this.rejectButton.addEventListener(\'click\', () => this.setReviewStatus(\'rejected\'));\n\
      // Rejecting an ROI that holds segments asks first, on the page. It used\n\
      // to ask through window.confirm(), which an artifact host that sandboxes\n\
      // the page without allow-modals ignores: Chromium logs "Ignored call to\n\
      // \'confirm()\'" and returns false, so Reject silently did nothing.\n\
      this.rejectConfirmText = el(\'p\', { class: \'mk-reject-confirm-text\' });\n\
      this.rejectConfirmButton = el(\'button\', { type: \'button\', class: \'mk-btn-danger\' });\n\
      this.rejectKeepButton = el(\'button\', { type: \'button\', text: \'Keep line\' });\n\
      this.rejectConfirmButton.addEventListener(\'click\', () => {\n\
        this.setReviewStatus(\'rejected\', true);\n\
      });\n\
      this.rejectKeepButton.addEventListener(\'click\', () => this.closeRejectConfirm(true));\n\
      this.rejectConfirm = el(\'div\', {\n\
        class: \'mk-reject-confirm\',\n\
        role: \'group\',\n\
        \'aria-label\': \'Confirm rejecting this ROI\',\n\
        hidden: \'hidden\',\n\
      }, [\n\
        this.rejectConfirmText,\n\
        el(\'div\', { class: \'mk-btn-row\' }, [this.rejectConfirmButton, this.rejectKeepButton]),\n\
      ]);\n\
      this.decisionState = el(\'p\', {\n\
        class: \'mk-decision-state\',\n\
        role: \'status\',\n\
        \'aria-live\': \'polite\',\n\
      });\n\
      return el(\'div\', { class: \'mk-review-controls\' }, [\n\
        el(\'div\', { class: \'mk-decide-row mk-control-row\' }, [\n\
          el(\'span\', { class: \'mk-control-label\', text: \'Line\' }),\n\
          control(\'Growth direction\', this.directionSelect),\n\
          el(\'div\', { class: \'mk-btn-row\' }, [this.acceptButton, this.rejectButton]),\n\
        ]),\n\
        this.rejectConfirm,\n\
        this.decisionState,\n\
      ]);\n\
    }\n\
\n\
    // Returns whether a confirmation was open, so Escape can report that it\n\
    // acted. Focus goes back to Reject only when the reviewer chose to keep.\n\
    closeRejectConfirm(returnFocus = false) {\n\
      if (!this.rejectConfirm || this.rejectConfirm.hidden) return false;\n\
      this.rejectConfirm.hidden = true;\n\
      if (returnFocus && !this.rejectButton.disabled) this.rejectButton.focus();\n\
      return true;\n\
    }\n\
\n\
    // The decision line says what the current ROI state permits, so a reviewer\n\
    // does not have to infer it from a disabled button further down the page.\n\
    renderDecisionState() {\n\
      if (!this.decisionState) return;\n\
      const review = this.currentReview();\n\
      const status = review.review_status;\n\
      // A dot for a neutral state, ✓ for ok, ✕ for a failure. A proposal, a\n\
      // rejection, and an accepted ROI still waiting for its direction are\n\
      // decisions in progress, not warnings.\n\
      let tone = \'neutral\';\n\
      let text;\n\
      if (this.integrity === \'checking\') {\n\
        text = \'Checking the file. Editing unlocks when it passes.\';\n\
      } else if (this.integrity === \'failed\') {\n\
        tone = \'bad\';\n\
        text = \'File check failed. Editing and export are off.\';\n\
      } else if (status === \'rejected\') {\n\
        text = \'Rejected. Its drawn streaks were removed.\';\n\
      } else if (status === \'proposed\') {\n\
        text = \'Accept the line to draw streaks on it.\';\n\
      } else if (review.growth_direction === \'unknown\') {\n\
        text = \'Accepted. Set a growth direction to give streaks a phase.\';\n\
      } else {\n\
        tone = \'ok\';\n\
        text = \'Accepted, growth \' + directionLabel(review.growth_direction) + \'.\';\n\
      }\n\
      this.decisionState.dataset.tone = tone;\n\
      this.decisionState.textContent = text;\n\
      if (this.decideRoiName) {\n\
        this.decideRoiName.textContent = this.lineName(this.currentRoi().id);\n\
      }\n\
      this.acceptButton.dataset.active = String(status === \'accepted\');\n\
      this.rejectButton.dataset.active = String(status === \'rejected\');\n\
      this.chipName.textContent = \'Line \' + this.lineLetter(this.currentRoi().id) + \' (proposed)\';\n\
      this.chipCompact.textContent = this.chipName.textContent;\n\
      this.chipCompact.title = \'Review \' + this.chipName.textContent;\n\
      this.syncLineChip();\n\
      this.lineSwitchButtons.forEach((button, index) => {\n\
        button.setAttribute(\'aria-pressed\', String(this.selected === index));\n\
      });\n\
      this.chipAccept.disabled = this.chipReject.disabled = this.integrity !== \'verified\';\n\
      this.syncToolHint();\n\
      this.syncPrimaryAction();\n\
    }\n\
\n\
    syncLineChip() {\n\
      if (!this.lineChip) return;\n\
      const changed = this.lineDraftChanged();\n\
      this.lineChip.hidden = changed || this.currentReview().review_status !== \'proposed\';\n\
      this.acceptButton.hidden = this.rejectButton.hidden = changed;\n\
      if (changed) this.closeRejectConfirm();\n\
      const compact = !this.linePrompt && !this.streakBar.hidden;\n\
      this.chipCompact.hidden = !compact;\n\
      this.chipName.hidden = this.chipAccept.hidden = this.chipReject.hidden = compact;\n\
    }\n\
\n\
    // One primary button at a time, on the next thing to do: Accept while the\n\
    // ROI on screen waits for a decision, Add while a drawn segment can be\n\
    // added, and Export once every ROI has a decision and the review holds\n\
    // changes nobody has exported. The three conditions cannot hold together.\n\
    syncPrimaryAction() {\n\
      if (!this.acceptButton || !this.addMeasurementButton || !this.exportButtons) return;\n\
      const verified = this.integrity === \'verified\';\n\
      const proposed = this.currentReview().review_status === \'proposed\';\n\
      const allDecided = this.doc.rois.every(\n\
        (roi) => this.reviews.get(roi.id).review_status !== \'proposed\',\n\
      );\n\
      const addReady = !this.addMeasurementButton.disabled;\n\
      this.acceptButton.classList.toggle(\'mk-btn-primary\', verified && proposed);\n\
      this.addMeasurementButton.classList.toggle(\'mk-btn-primary\', addReady);\n\
      this.exportButtons[0].classList.toggle(\n\
        \'mk-btn-primary\',\n\
        verified && allDecided && !addReady && this.reviewDirty,\n\
      );\n\
    }\n\
\n\
    buildDraftControls() {\n\
      this.startFrame = el(\'input\', {\n\
        type: \'number\',\n\
        step: \'any\',\n\
        title: \'Frames may be fractional; time is interpolated.\',\n\
        placeholder: \'frame\',\n\
      });\n\
      this.startDistance = el(\'input\', {\n\
        type: \'number\', min: \'0\', step: \'any\', placeholder: \'px\',\n\
        \'aria-label\': \'Start distance in pixels\',\n\
      });\n\
      this.endFrame = el(\'input\', {\n\
        type: \'number\',\n\
        step: \'any\',\n\
        title: \'Frames may be fractional; time is interpolated.\',\n\
        placeholder: \'frame\',\n\
      });\n\
      this.endDistance = el(\'input\', {\n\
        type: \'number\', min: \'0\', step: \'any\', placeholder: \'px\',\n\
        \'aria-label\': \'End distance in pixels\',\n\
      });\n\
      this.classSelect = el(\'select\', { \'aria-label\': \'Segment phase\' });\n\
      // A disabled select shows no tooltip, so the reason it is disabled is\n\
      // written under it as well as in its title.\n\
      this.classHint = el(\'p\', { class: \'mk-help\', id: \'mk-phase-hint\' });\n\
      this.classSelect.setAttribute(\'aria-describedby\', \'mk-phase-hint\');\n\
      this.classificationNote = el(\'input\', {\n\
        type: \'text\',\n\
        maxlength: \'2000\',\n\
        placeholder: \'Note\',\n\
        title: \'A note on this streak; a pause needs its threshold here\',\n\
        \'aria-label\': \'Note\',\n\
      });\n\
      // Typing an endpoint authors the measurement; changing its label does\n\
      // not. The fields open empty, with a placeholder naming the unit.\n\
      this.endpointInputs = [this.startFrame, this.startDistance, this.endFrame, this.endDistance];\n\
      this.exactEnds = new Map();\n\
      this.endpointHints = new Map();\n\
      for (const input of this.endpointInputs) {\n\
        input.addEventListener(\'input\', () => {\n\
          this.exactEnds.delete(input);\n\
          if (this.tool !== \'streak\') this.setTool(\'streak\');\n\
          this.endpointsAuthored = true;\n\
          this.draftFromInputs();\n\
          this.updateEditControls();\n\
        });\n\
        input.addEventListener(\'change\', () => {\n\
          if (input.value !== \'\' && !this.exactEnds.has(input) && input.getAttribute(\'aria-invalid\') !== \'true\') {\n\
            this.showExactEnd(input, Number(input.value));\n\
          }\n\
        });\n\
      }\n\
      for (const input of [this.classSelect, this.classificationNote]) {\n\
        input.addEventListener(\'input\', () => this.renderPreview());\n\
      }\n\
      const add = el(\'button\', {\n\
        type: \'button\',\n\
        text: \'Add streak\',\n\
        class: \'mk-btn-primary\',\n\
      });\n\
      add.addEventListener(\'click\', () => this.finishDraft());\n\
      this.addMeasurementButton = add;\n\
      const cancel = el(\'button\', { type: \'button\', class: \'mk-draft-cancel\', text: \'Discard\' });\n\
      cancel.addEventListener(\'click\', () => {\n\
        if (this.editing !== null) this.cancelEdit();\n\
        else this.discardDraft();\n\
        this.kymoCanvas.focus({ preventScroll: true });\n\
      });\n\
      this.cancelEditButton = cancel;\n\
      this.editNotice = el(\'p\', { class: \'mk-edit-notice\', hidden: \'hidden\', role: \'status\' });\n\
      this.previewStats = el(\'div\', { class: \'mk-preview-stats\' });\n\
      // Add\'s description: while Add is off, this sentence is the reason.\n\
      this.previewNote = el(\'p\', { class: \'mk-preview-note\', id: \'mk-preview-note\' });\n\
      add.setAttribute(\'aria-describedby\', \'mk-preview-note\');\n\
      this.preview = el(\'div\', {\n\
        class: \'mk-preview\',\n\
        role: \'status\',\n\
        \'aria-live\': \'polite\',\n\
      }, [this.previewStats, this.previewNote]);\n\
      this.draftBar.replaceChildren(\n\
        el(\'div\', { class: \'mk-draft-actions\' }, [add, cancel]),\n\
        this.classSelect,\n\
        this.classificationNote,\n\
        this.preview,\n\
        this.editNotice,\n\
        this.classHint,\n\
      );\n\
      this.endpointsDetails = el(\'details\', { class: \'mk-endpoints-details\' }, [\n\
        el(\'summary\', { text: \'Exact ends\' }),\n\
      ]);\n\
      const measure = el(\'div\', { class: \'mk-measure\' }, [this.endpointsDetails]);\n\
      const endpointControl = (label, input, index) => {\n\
        const hint = el(\'span\', { id: \'mk-endpoint-range-\' + index, hidden: true });\n\
        this.endpointHints.set(input, hint);\n\
        input.setAttribute(\'aria-describedby\', hint.id);\n\
        const field = control(label, input);\n\
        field.append(hint);\n\
        return field;\n\
      };\n\
      this.endpointsDetails.appendChild(\n\
        el(\'fieldset\', { class: \'mk-fieldset mk-endpoints\' }, [\n\
          el(\'legend\', { class: \'mk-sr-only\', text: \'Streak ends\' }),\n\
          el(\'div\', { class: \'mk-form-row\' }, [\n\
            endpointControl(\'Start frame\', this.startFrame, 0),\n\
            endpointControl(\'Start (px along)\', this.startDistance, 1),\n\
            endpointControl(\'End frame\', this.endFrame, 2),\n\
            endpointControl(\'End (px along)\', this.endDistance, 3),\n\
          ]),\n\
        ]),\n\
      );\n\
      return measure;\n\
    }\n\
\n\
    buildMeasurementsCard() {\n\
      this.tableSummary = el(\'p\', {\n\
        class: \'mk-table-summary\',\n\
        role: \'status\',\n\
        \'aria-live\': \'polite\',\n\
      });\n\
      this.tableWrap = el(\'div\', { class: \'mk-table-wrap\' });\n\
      this.tableScrollHint = el(\'p\', {\n\
        class: \'mk-table-hint\',\n\
        role: \'status\',\n\
        \'aria-live\': \'polite\',\n\
        hidden: \'hidden\',\n\
      });\n\
      // The way back from a delete. Lives beside the table rather than in a\n\
      // toast: a toast that expires turns an undo into a race, and the row it\n\
      // would restore may hold Python-recomputed values the reviewer never\n\
      // authored and cannot re-author.\n\
      this.undoButton = el(\'button\', {\n\
        type: \'button\',\n\
        class: \'mk-undo-button\',\n\
        text: \'Undo\',\n\
      });\n\
      this.undoButton.addEventListener(\'click\', () => this.stepHistory(-1));\n\
      this.undoBar = el(\'div\', {\n\
        class: \'mk-undo\',\n\
        role: \'status\',\n\
        \'aria-live\': \'polite\',\n\
        hidden: \'hidden\',\n\
      }, [this.undoButton]);\n\
      this.handoff = el(\'div\', {\n\
        class: \'mk-handoff\',\n\
        hidden: \'hidden\',\n\
        role: \'region\',\n\
        \'aria-label\': \'Export copy-out\',\n\
      });\n\
      // The commands name the files this page writes. The record\'s own path\n\
      // is the one name the page cannot know: Python wrote it, and nothing in\n\
      // the record says where.\n\
      const base = this.exportBase();\n\
      const reviewName = base + \'.review.json\';\n\
      const reviewedName = base + \'.reviewed.json\';\n\
      const csvName = base + \'.measurements.csv\';\n\
      const card = el(\'section\', { class: \'mk-card mk-export-card\' }, [\n\
        el(\'div\', { class: \'mk-card-head\' }, [\n\
          el(\'h2\', { text: \'Drawn streaks\' }),\n\
        ]),\n\
        this.tableSummary,\n\
        this.undoBar,\n\
        this.tableWrap,\n\
        this.tableScrollHint,\n\
        el(\'details\', { class: \'mk-actions mk-closed-section mk-keep-edits\' }, [\n\
          el(\'summary\', { text: \'Keep your edits\' }),\n\
          el(\'div\', { class: \'mk-apply-note\', role: \'note\' }, [\n\
            el(\'p\', {}, [\n\
              document.createTextNode(\'Export the marks file, then apply it:\'),\n\
            ]),\n\
            el(\'ul\', {}, [\n\
              // One argument per line, as the docs print it: the names are\n\
              // long, and wrapped mid-name they split "--csv" from its file.\n\
              el(\'li\', {}, [\n\
                document.createTextNode(\'command line:\'),\n\
                el(\'pre\', { class: \'mk-command\' }, [el(\'code\', {\n\
                  text: \'mtrack kymograph-apply-review RECORD.json \\\\\\n  \' + reviewName +\n\
                    \' \\\\\\n  --output \' + reviewedName + \' \\\\\\n  --csv \' + csvName,\n\
                })]),\n\
              ]),\n\
              // The chat instruction identifies the exported file.\n\
              el(\'li\', {}, [\n\
                document.createTextNode(\'in the chat: ask the assistant to apply \'),\n\
                el(\'code\', { text: reviewName }),\n\
                document.createTextNode(\' to this kymograph\'),\n\
              ]),\n\
            ]),\n\
            el(\'p\', { text: \'RECORD.json is the record this page came from.\' }),\n\
          ]),\n\
        ]),\n\
        this.handoff,\n\
      ]);\n\
      this.renderTable();\n\
      return card;\n\
    }\n\
\n\
    setTool(tool) {\n\
      if (this.tool === tool) return;\n\
      this.pauseMovie();\n\
      this.cancelKymoDrag();\n\
      if (tool !== \'streak\' && (this.endpointsAuthored || this.redrawing)) {\n\
        if (this.editing !== null) this.cancelEdit();\n\
        else this.discardDraft();\n\
      }\n\
      if (this.tool === \'line\') {\n\
        this.move = null;\n\
        this.renderMoveBox();\n\
      }\n\
      this.tool = tool;\n\
      this.linePrompt = false;\n\
      this.redrawAfterAccept = null;\n\
      this.say(this.integrity === \'failed\' ? \'File check failed. See Info.\' : \'\', true);\n\
      this.syncTools();\n\
      this.syncToolHint();\n\
      this.syncDraftVisibility();\n\
      if (tool === \'line\') {\n\
        this.closeDrawer();\n\
        this.startMove();\n\
      } else {\n\
        this.setMovieBig(false);\n\
      }\n\
    }\n\
\n\
    syncTools() {\n\
      this.root.dataset.tool = this.tool;\n\
      for (const [tool, button] of this.toolButtons) {\n\
        button.dataset.tool = tool;\n\
        button.setAttribute(\'aria-pressed\', String(tool === this.tool));\n\
      }\n\
      this.stripUndo.disabled = this.integrity !== \'verified\' || this.historyPosition === 0;\n\
      this.syncMovieControls();\n\
      this.renderMovieCursor();\n\
    }\n\
\n\
    lineDraftChanged() {\n\
      const move = this.move;\n\
      return !!move && (move.isNew || !sameLinePoints(move.pts, move.start));\n\
    }\n\
\n\
    syncToolHint() {\n\
      const move = this.move;\n\
      const moved = this.lineDraftChanged() && !move.isNew;\n\
      this.syncLineChip();\n\
      this.root.toggleAttribute(\'data-new-line\', this.tool === \'line\' && !!move?.isNew);\n\
      this.statusLine.classList.toggle(\'mk-line-moved\', moved);\n\
      this.kymoHelp.textContent = this.tool === \'line\'\n\
        ? move?.isNew\n\
          ? move.pts.length === 0 ? \'Click the start, then the end\' :\n\
            move.pts.length === 1 ? \'Click the end of the line\' : \'Copy the new line for chat\'\n\
          : moved ? \'Line moved. Copy for chat asks for a new kymograph along it.\' : \'Drag a point on the movie\'\n\
        : this.tool === \'streak\' ? this.redrawing ? \'Drag to redraw the streak\' : \'Drag to draw a streak\'\n\
          : this.hasTimeAxis() ? \'Click a streak\' : \'\';\n\
      this.kymoHelp.title = this.tool === \'line\' && !moved\n\
        ? \'Drag a point or use arrows. Enter picks the next point. Click the line to add a bend.\'\n\
        : this.kymoHelp.textContent;\n\
      this.kymoTitle.hidden = this.tool === \'line\';\n\
    }\n\
\n\
    canDrawStreak() {\n\
      if (this.integrity !== \'verified\' || !this.hasTimeAxis()) return false;\n\
      const status = this.currentReview().review_status;\n\
      if (status === \'accepted\') return true;\n\
      if (status === \'proposed\') {\n\
        this.linePrompt = true;\n\
        this.statusLine.classList.add(\'mk-line-prompt\');\n\
        this.say(\'Line \' + this.lineLetter(this.currentRoi().id) + \' is proposed: Accept (y) or Reject (x)\', true);\n\
      } else {\n\
        this.say(\'Accept the line in Lines to draw on it.\');\n\
      }\n\
      return false;\n\
    }\n\
\n\
    finishDraft() {\n\
      this.commitMeasurement();\n\
      if (this.draftBar.hidden) {\n\
        const next = this.drawerOpen && this.drawerTab === \'lines\' && this.endpointsDetails.open\n\
          ? this.startFrame : this.kymoCanvas;\n\
        next.focus({ preventScroll: true });\n\
      }\n\
    }\n\
\n\
    autoRecord() {\n\
      return this.doc.auto_measurements || null;\n\
    }\n\
\n\
    autoStatusOf(segment) {\n\
      return this.autoStatus.get(segment.id) || segment.status;\n\
    }\n\
\n\
    // Every automatic segment on one path, earliest first.\n\
    autoSegmentsFor(roiId) {\n\
      const auto = this.autoRecord();\n\
      if (!auto) return [];\n\
      return auto.segments\n\
        .filter((segment) => segment.roi_id === roiId)\n\
        .sort((a, b) => a.start.row - b.start.row || a.start.column - b.start.column);\n\
    }\n\
\n\
    // A segment counts when it passes the quality cut-off, nobody rejected it,\n\
    // and its path is not rejected (Python\'s pooling drops those too).\n\
    autoCounts(segment) {\n\
      return segment.quality.passes && this.autoStatusOf(segment) !== \'rejected\' &&\n\
        !this.pathRejected(segment.roi_id);\n\
    }\n\
\n\
    pathRejected(roiId) {\n\
      return this.reviews.get(roiId)?.review_status === \'rejected\';\n\
    }\n\
\n\
    // Along the line: a positive slope moves from its start toward its end.\n\
    segmentDirection(segment) {\n\
      return segment.slope_px_per_frame >= 0 ? \'ab\' : \'ba\';\n\
    }\n\
\n\
    // A drawn streak\'s direction, from its ends (time always runs down).\n\
    drawnDirection(measurement) {\n\
      const dc = measurement.end.column - measurement.start.column;\n\
      const dr = measurement.end.row - measurement.start.row;\n\
      return dc * (dr >= 0 ? 1 : -1) >= 0 ? \'ab\' : \'ba\';\n\
    }\n\
\n\
    // A drawn growth streak takes its direction\'s colour and dash; other\n\
    // phases keep their phase colour, solid. Canvas and table share this.\n\
    drawnStyle(measurement) {\n\
      const direction = this.drawnDirection(measurement);\n\
      const moving = measurement.classification === \'growth\';\n\
      return {\n\
        direction,\n\
        moving,\n\
        dir: moving ? direction : \'phase\',\n\
        color: moving ? this.directionColor(direction)\n\
          : CLASSIFICATION_COLORS[measurement.classification] || CLASSIFICATION_COLORS.unclassified,\n\
      };\n\
    }\n\
\n\
    // The words for a line\'s two directions: away from and toward the cell\n\
    // body on a line the record says runs outward (auto_measurements.lines),\n\
    // otherwise start to end and end to start.\n\
    dirWord(direction, roiId = this.currentRoi().id) {\n\
      return this.lineOutward(roiId)\n\
        ? (direction === \'ab\' ? \'away from the cell body\' : \'toward the cell body\')\n\
        : DIRECTION_WORDS[direction];\n\
    }\n\
\n\
    lineEntry(roiId) {\n\
      const lines = this.autoRecord()?.lines;\n\
      return Array.isArray(lines) ? lines.find((entry) => entry && entry.roi_id === roiId) || null : null;\n\
    }\n\
\n\
    lineOutward(roiId) {\n\
      return this.lineEntry(roiId)?.outward === true;\n\
    }\n\
\n\
    // A line\'s name is its letter, as in the reply and its overview picture;\n\
    // a record without lines[i].letter gets letters by line order.\n\
    lineLetter(roiId) {\n\
      const mark = this.doc.rois.find((roi) => roi.id === roiId)?.mark_name;\n\
      if (mark !== undefined) return mark;\n\
      const letter = this.lineEntry(roiId)?.letter;\n\
      if (typeof letter === \'string\' && /^[A-Z]{1,3}$/.test(letter)) return letter;\n\
      return letterAt(this.doc.rois.findIndex((roi) => roi.id === roiId));\n\
    }\n\
\n\
    lineName(roiId) {\n\
      return \'Line \' + this.lineLetter(roiId);\n\
    }\n\
\n\
    // How the lines were made, said once: the heading of the list.\n\
    linesHeading() {\n\
      const rois = this.doc.rois;\n\
      const method = (roi) => this.lineEntry(roi.id)?.method;\n\
      if (rois.every((roi) => roi.source === \'track_axis\' || method(roi) === \'track\')) {\n\
        const ids = [...new Set(rois.map((roi) => roi.source_track_id).filter(Number.isInteger))];\n\
        if (ids.length) return (ids.length === 1 ? \'Along track \' : \'Along tracks \') + ids.join(\', \');\n\
      }\n\
      if (rois.every((roi) => roi.source === \'auto_ridge\' ||\n\
        [\'comet_traffic\', \'image_ridge\'].includes(method(roi)))) return \'Lines found by mtrack\';\n\
      if (rois.every((roi) => roi.source === \'manual\' || method(roi) === \'given\')) return \'Lines\';\n\
      return \'Lines\';\n\
    }\n\
\n\
    // One short row per line, in the reply\'s words: streaks found, measured\n\
    // and not measured with why. The legend carries the counts by direction.\n\
    lineCountsText(roi) {\n\
      const entry = (this.autoRecord()?.rois || []).find((value) => value && value.roi_id === roi.id);\n\
      const counted = this.autoSegmentsFor(roi.id).filter((segment) => this.autoCounts(segment));\n\
      if (!entry || !Number.isInteger(entry.n_found)) {\n\
        return { text: counted.length ? counted.length + \' measured\' : \'\', title: \'\' };\n\
      }\n\
      const SHORT = { faint: \'too faint\', uncertain: \'speed uncertain\', short: \'too short\', scatter: \'too ragged\',\n\
        still: \'barely moving\', alias: \'ambiguous\', slope: \'no clear slope\', rejected: \'rejected\' };\n\
      const groups = Array.isArray(entry.left_out) ? entry.left_out.filter((g) => g && g.n > 0) : [];\n\
      const why = (g) => (typeof g.reason === \'string\' && g.reason && g.reason.split(\' \').length <= 3\n\
        ? g.reason : SHORT[g.code] || \'other\');\n\
      const keep = groups.length > 4 ? 3 : 4;\n\
      const shown = groups.slice(0, keep).map((g) => g.n + \' \' + why(g));\n\
      const rest = groups.slice(keep).reduce((sum, g) => sum + g.n, 0);\n\
      if (rest) shown.push(rest + \' other\');\n\
      // The reasons are a separate part: a narrow panel moves them to the\n\
      // tooltip so the row stays one line above the kymograph.\n\
      return {\n\
        text: entry.n_found + \' found, \' + counted.length + \' measured\' +\n\
          (entry.n_left_out ? \', \' + entry.n_left_out + \' not measured\' : \'\'),\n\
        why: entry.n_left_out && shown.length ? \': \' + shown.join(\', \') : \'\',\n\
        title: groups.map((g) => g.n + \' \' + g.reason).join(\'; \'),\n\
      };\n\
    }\n\
\n\
    directionColor(direction) {\n\
      return DIRECTION_PALETTES[this.palette === \'safe\' ? \'safe\' : \'standard\'][direction];\n\
    }\n\
\n\
    // Drawn streaks that join the headline: on an accepted path, growth when\n\
    // the record pools growth, in the pooled unit.\n\
    drawnCounted(unit, classification) {\n\
      return this.measurements.filter((measurement) =>\n\
        this.reviews.get(measurement.roi_id)?.review_status === \'accepted\' &&\n\
        (classification !== \'growth\' || measurement.classification === \'growth\') &&\n\
        (!unit || this.handRate(measurement).unit === unit));\n\
    }\n\
\n\
    // The streak ids on a path\'s tracked comet: every piece listed in\n\
    // params.seeded_segment_ids, and the cross-checked streaks an older\n\
    // record names. Each is labelled, highlighted and counted in the path list.\n\
    trackedIds(roiId) {\n\
      const ids = new Set(this.autoRoiEntry(roiId)?.cross_check?.segment_ids || []);\n\
      const seeded = this.autoRecord()?.params?.seeded_segment_ids;\n\
      if (Array.isArray(seeded) && seeded.length) {\n\
        const wanted = new Set(seeded);\n\
        for (const segment of this.autoSegmentsFor(roiId)) {\n\
          if (wanted.has(segment.id)) ids.add(segment.id);\n\
        }\n\
      }\n\
      return ids;\n\
    }\n\
\n\
    autoRoiEntry(roiId) {\n\
      return this.autoRecord()?.rois?.find((entry) => entry.roi_id === roiId) || null;\n\
    }\n\
\n\
    // Pooled over the counted segments with the reviewer\'s current decisions.\n\
    // Quartiles interpolate linearly, as numpy.percentile does by default.\n\
    pooledAuto() {\n\
      const auto = this.autoRecord();\n\
      if (!auto) return null;\n\
      const counted = auto.segments.filter((segment) => this.autoCounts(segment));\n\
      const unitName = auto.pooled.unit || (auto.segments[0]?.rate.unit ?? \'\');\n\
      const drawn = this.drawnCounted(unitName, auto.pooled.classification);\n\
      const values = counted.map((segment) => segment.rate.value)\n\
        .concat(drawn.map((measurement) => this.handRate(measurement).value))\n\
        .sort((a, b) => a - b);\n\
      const directions = { ab: 0, ba: 0 };\n\
      for (const segment of counted) directions[this.segmentDirection(segment)]++;\n\
      for (const measurement of drawn) directions[this.drawnDirection(measurement)]++;\n\
      const quantile = (q) => {\n\
        if (!values.length) return null;\n\
        const position = (values.length - 1) * q;\n\
        const lo = Math.floor(position);\n\
        const hi = Math.ceil(position);\n\
        return values[lo] + (values[hi] - values[lo]) * (position - lo);\n\
      };\n\
      const rois = new Set(counted.map((segment) => segment.roi_id));\n\
      return {\n\
        n: values.length,\n\
        values,\n\
        nAuto: counted.length,\n\
        nDrawn: drawn.length,\n\
        directions,\n\
        nRois: rois.size,\n\
        median: quantile(0.5),\n\
        q1: quantile(0.25),\n\
        q3: quantile(0.75),\n\
        unit: unitName,\n\
        classification: auto.pooled.classification,\n\
        cross: this.pooledCross(),\n\
      };\n\
    }\n\
\n\
    // A comparison stands only while every streak matched to the track is\n\
    // unrejected; Python drops it on apply in the same case.\n\
    crossFor(roiId) {\n\
      const cross = this.autoRoiEntry(roiId)?.cross_check || null;\n\
      if (!cross) return null;\n\
      if (this.pathRejected(roiId)) {\n\
        return { ...cross, kymograph_rate: null, tracker_rate: null, difference: null,\n\
          reason: \'path rejected in review\' };\n\
      }\n\
      const byId = new Map((this.autoRecord()?.segments || []).map((segment) => [segment.id, segment]));\n\
      const broken = (cross.segment_ids || []).some((id) => {\n\
        const segment = byId.get(id);\n\
        return segment && this.autoStatusOf(segment) === \'rejected\';\n\
      });\n\
      if (!broken) return cross;\n\
      return { ...cross, kymograph_rate: null, tracker_rate: null, difference: null,\n\
        reason: \'a matched streak was rejected\' };\n\
    }\n\
\n\
    // Both sides from the same comets: the pairs whose kymograph and tracker\n\
    // rates both stand. pooled.cross_check in the record, recomputed so a\n\
    // reviewer\'s decisions move it as Python\'s apply would.\n\
    pooledCross() {\n\
      const tracked = this.doc.rois.filter((roi) => this.autoRoiEntry(roi.id)?.cross_check);\n\
      const pairs = tracked\n\
        .map((roi) => this.crossFor(roi.id))\n\
        .filter((cross) => cross && cross.tracker_rate !== null && cross.kymograph_rate !== null &&\n\
          cross.difference !== null);\n\
      const median = (list) => {\n\
        const values = [...list].sort((a, b) => a - b);\n\
        const mid = values.length >> 1;\n\
        if (!values.length) return null;\n\
        return values.length % 2 ? values[mid] : (values[mid - 1] + values[mid]) / 2;\n\
      };\n\
      return {\n\
        n_tracked: tracked.length,\n\
        n_pairs: pairs.length,\n\
        median_difference: median(pairs.map((cross) => cross.difference)),\n\
      };\n\
    }\n\
\n\
    handRate(measurement) {\n\
      const shown = this.measurementDisplay(measurement);\n\
      const rate = shown.growthRate || shown.rate;\n\
      return { value: Math.abs(rate.value), unit: rate.unit };\n\
    }\n\
\n\
    // One line: paths, the pooled result, the direction split, and the\n\
    // cross-check over the same comets only. The pooled median and a tracker\n\
    // median from a different set of comets are never put side by side.\n\
    renderSummary() {\n\
      if (!this.summary) return;\n\
      const n = this.doc.rois.length;\n\
      const strong = (text) => el(\'strong\', { \'data-value\': \'summary\', text });\n\
      const text = (value) => document.createTextNode(value);\n\
      const parts = [text(n + (n === 1 ? \' line\' : \' lines\'))];\n\
      const pooled = this.pooledAuto();\n\
      const hand = this.measurements;\n\
      const median = (list) => {\n\
        const values = [...list].sort((a, b) => a - b);\n\
        const mid = values.length >> 1;\n\
        return values.length % 2 ? values[mid] : (values[mid - 1] + values[mid]) / 2;\n\
      };\n\
      if (pooled) {\n\
        parts.push(el(\'span\', { \'data-part\': \'count\' }, [\n\
          text(pooled.n + (pooled.n === 1 ? \' streak\' : \' streaks\') + \' measured\'),\n\
          pooled.nDrawn ? text(\' (\' + pooled.nAuto + \' automatic, \' + pooled.nDrawn + \' drawn)\') : null,\n\
        ]));\n\
        if (pooled.n && pooled.n < MIN_STREAKS_FOR_RATE) {\n\
          parts.push(el(\'span\', { \'data-part\': \'few\' }, [\n\
            strong(fewRates(pooled.values, pooled.unit) + \' \' + pooled.unit),\n\
            text(\', too few for a rate\'),\n\
          ]));\n\
        } else if (pooled.n) {\n\
          parts.push(el(\'span\', { \'data-part\': \'median\' }, [\n\
            text(\'median \'),\n\
            strong(fmtRate(pooled.median, pooled.unit) + \' \' + pooled.unit),\n\
            text(\', IQR \' + fmtRate(pooled.q1, pooled.unit) + \'–\' + fmtRate(pooled.q3, pooled.unit)),\n\
          ]));\n\
          // Direction counts are per line (the legend): start to end means\n\
          // away from the cell body on one path and toward it on another, so\n\
          // a pooled pair would add unlike things.\n\
        }\n\
        const cross = pooled.cross;\n\
        if (cross.n_pairs >= 3) {\n\
          const d = cross.median_difference;\n\
          parts.push(el(\'span\', { \'data-part\': \'cross\' }, [\n\
            text(cross.n_pairs + \' comets measured both ways differ by a median of \'),\n\
            // One decimal and its sign, as the command-line reply prints it.\n\
            strong((Math.abs(d).toFixed(1) === \'0.0\' ? \'\' : d > 0 ? \'+\' : \'-\') +\n\
              Math.abs(d).toFixed(1) + \' \' + pooled.unit),\n\
          ]));\n\
        }\n\
      } else if (hand.length) {\n\
        const rates = hand.map((measurement) => this.handRate(measurement));\n\
        const few = hand.length < MIN_STREAKS_FOR_RATE;\n\
        parts.push(el(\'span\', { \'data-part\': \'count\' }, [\n\
          text(hand.length + (hand.length === 1 ? \' drawn streak measured, \' : \' drawn streaks measured, \') + (few ? \'\' : \'median \')),\n\
          strong((few ? fewRates(rates.map((rate) => rate.value), rates[0].unit)\n\
            : fmtRate(median(rates.map((rate) => rate.value)), rates[0].unit)) + \' \' + rates[0].unit),\n\
          few ? text(\', too few for a rate\') : null,\n\
        ]));\n\
      } else {\n\
        parts.push(text(\'no streaks measured\'));\n\
      }\n\
      if (this.summaryChip) {\n\
        const roiId = this.currentRoi().id;\n\
        const measured = this.autoSegmentsFor(roiId).filter((segment) => this.autoCounts(segment));\n\
        const drawn = this.measurementPresentationState().roiCounts.get(roiId) || 0;\n\
        const count = measured.length + (measured.length === 1 ? \' streak\' : \' streaks\');\n\
        let chip = measured.length ? count : \'No streaks measured\';\n\
        if (measured.length >= MIN_STREAKS_FOR_RATE) {\n\
          chip = \'Median \' + fmtRate(median(measured.map((segment) => segment.rate.value)), measured[0].rate.unit) +\n\
            \' \' + measured[0].rate.unit + \' · \' + count;\n\
        }\n\
        if (drawn) chip = (measured.length ? chip : \'0 measured\') + \' · + \' + drawn + \' drawn\';\n\
        this.summaryChip.textContent = chip;\n\
        this.summaryChip.title = chip + \' — open Streaks\';\n\
      }\n\
      this.summary.replaceChildren(...parts.flatMap((part, index) => (\n\
        index ? [el(\'span\', { class: \'mk-sep\', \'aria-hidden\': \'true\', text: \' · \' }), part] : [part]\n\
      )));\n\
    }\n\
\n\
    buildResultsTable() {\n\
      this.resultsBody = el(\'div\', { class: \'mk-results-body\' });\n\
      this.crossLine = el(\'p\', { class: \'mk-cross\', \'data-value\': \'cross\' });\n\
      return el(\'section\', { class: \'mk-card mk-results\', \'aria-label\': \'Streaks on this line\' }, [\n\
        this.buildStreakBar(),\n\
        this.resultsBody,\n\
        this.crossLine,\n\
      ]);\n\
    }\n\
\n\
    segmentDuration(segment) {\n\
      if (segment.start.time_s !== null && segment.start.time_s !== undefined &&\n\
        segment.end.time_s !== null && segment.end.time_s !== undefined) {\n\
        return fmt(segment.end.time_s - segment.start.time_s, 1) + \' s\';\n\
      }\n\
      return fmtSig(segment.elapsed_frames) + \' frames\';\n\
    }\n\
\n\
    segmentLength(segment) {\n\
      if (segment.start.distance_um !== null && segment.start.distance_um !== undefined &&\n\
        segment.end.distance_um !== null && segment.end.distance_um !== undefined) {\n\
        return fmtSig(Math.abs(segment.end.distance_um - segment.start.distance_um)) + \' µm\';\n\
      }\n\
      return fmt(Math.abs(segment.distance_px), 1) + \' px\';\n\
    }\n\
\n\
    renderResultsTable() {\n\
      if (!this.resultsBody) return;\n\
      const roi = this.currentRoi();\n\
      if (this.pickedAuto && !this.autoSegmentsFor(roi.id).some((segment) => segment.id === this.pickedAuto)) {\n\
        this.pickedAuto = null;\n\
      }\n\
      if (this.pickedDrawn && !this.measurements.some((measurement) =>\n\
        measurement.id === this.pickedDrawn && measurement.roi_id === roi.id)) {\n\
        this.pickedDrawn = null;\n\
      }\n\
      this.renderStreakBar();\n\
      if (this.kymoTitle) {\n\
        this.kymoTitle.title = this.lineName(roi.id);\n\
        this.kymoTitle.textContent = this.lineName(roi.id);\n\
        if (this.lineMarkNode) this.lineMarkNode.textContent = this.currentLineMark();\n\
        const counts = this.lineCountsText(roi);\n\
        this.kymoCounts.replaceChildren(\n\
          document.createTextNode(counts.text),\n\
          ...(counts.why ? [el(\'span\', { class: \'mk-counts-why\', text: counts.why })] : []),\n\
        );\n\
        this.kymoCounts.title = counts.title;\n\
        this.kymoCounts.hidden = !counts.text;\n\
      }\n\
      const auto = this.autoRecord();\n\
      const segments = this.autoSegmentsFor(roi.id);\n\
      const hand = this.savedMarks();\n\
      const rows = [];\n\
      const unmeasured = [];\n\
      const startCell = (point) => {\n\
        const frame = fmt(this.sourceFrame(point.frame), 1);\n\
        return el(\'td\', {\n\
          class: \'mk-num\', \'data-value\': \'start\',\n\
          text: this.v.temporal ? fmt(this.sourceTime(point.frame), 1) + \' s\' : frame,\n\
          title: \'Movie frame \' + frame,\n\
        });\n\
      };\n\
      this.autoRowNodes = new Map();\n\
      const tracked = this.trackedIds(roi.id);\n\
      segments.forEach((segment) => {\n\
        const status = this.autoStatusOf(segment);\n\
        const quality = segment.quality;\n\
        const counted = this.autoCounts(segment);\n\
        const unit = segment.rate.unit;\n\
        const direction = this.segmentDirection(segment);\n\
        const words = this.dirWord(direction);\n\
        const row = el(\'tr\', {\n\
          \'data-status\': quality.passes ? status : \'weak\',\n\
          \'data-segment\': segment.id,\n\
          \'data-tracked\': tracked.has(segment.id) ? \'true\' : null,\n\
          \'data-picked\': this.pickedAuto === segment.id ? \'true\' : \'false\',\n\
          tabindex: \'0\',\n\
          // A narrow table drops these columns; the row keeps them on hover.\n\
          title: words + \' · \' + this.segmentDuration(segment) + \' · \' + this.segmentLength(segment) +\n\
            \' · quality \' + quality.score.toFixed(2),\n\
        }, [\n\
          el(\'td\', { class: \'mk-num\', \'data-value\': \'speed\' }, [\n\
            el(\'strong\', { text: fmtRate(segment.rate.value, segment.rate.unit) }),\n\
            document.createTextNode(\' ± \' + fmtSig(segment.rate.se, 2) + \' \' + unit),\n\
          ]),\n\
          el(\'td\', { class: \'mk-dir-cell\', \'data-value\': \'direction\', \'data-dir\': direction }, [\n\
            el(\'span\', { \'aria-label\': words, title: words, text: direction === \'ab\' ? \'→\' : \'←\' }),\n\
          ]),\n\
          startCell(segment.start),\n\
          el(\'td\', { class: \'mk-num mk-col-minor\', \'data-value\': \'duration\', text: this.segmentDuration(segment) }),\n\
          el(\'td\', { class: \'mk-num mk-col-minor\', \'data-value\': \'length\', text: this.segmentLength(segment) }),\n\
          el(\'td\', {\n\
            class: \'mk-num mk-col-minor\',\n\
            \'data-value\': \'quality\',\n\
            text: quality.score.toFixed(2),\n\
            title: quality.rows + \' rows · SNR \' + fmtSig(quality.snr, 2) + \' · fit RMS \' +\n\
              fmt(quality.rms_px, 1) + \' px\' +\n\
              (quality.passes ? \'\' : \' · below quality cut-off\'),\n\
          }),\n\
          el(\'td\', {}, [el(\'span\', {\n\
            class: \'mk-state\',\n\
            \'data-state\': quality.passes ? status : \'weak\',\n\
            text: quality.passes ? (status === \'auto\' ? \'Measured\' : status === \'accepted\' ? \'Accepted\' : \'Rejected\')\n\
              : \'Not measured\',\n\
          }), tracked.has(segment.id) ? document.createTextNode(\' \') : null,\n\
          tracked.has(segment.id) ? el(\'span\', {\n\
            class: \'mk-state\',\n\
            \'data-state\': \'tracked\',\n\
            title: \'A piece of the comet the tracker followed on this path\',\n\
            text: \'tracked\',\n\
          }) : null]),\n\
        ]);\n\
        if (!counted) row.classList.add(\'mk-row-dim\');\n\
        const pick = () => this.pickStreak({ auto: segment.id });\n\
        row.addEventListener(\'click\', pick);\n\
        row.addEventListener(\'keydown\', (event) => {\n\
          if (event.key === \'Enter\' || event.key === \' \') { event.preventDefault(); pick(); }\n\
        });\n\
        row.addEventListener(\'pointerenter\', () => { this.hoveredAuto = segment.id; this.drawKymograph(); });\n\
        row.addEventListener(\'pointerleave\', () => { this.hoveredAuto = null; this.drawKymograph(); });\n\
        this.autoRowNodes.set(segment.id, row);\n\
        (counted ? rows : unmeasured).push(row);\n\
      });\n\
      hand.forEach(({ measurement, number }) => {\n\
        const shown = this.measurementDisplay(measurement);\n\
        const rate = shown.growthRate || shown.rate;\n\
        const preview = shown.preview;\n\
        const duration = preview.duration_s !== undefined && preview.duration_s !== null\n\
          ? fmt(preview.duration_s, 1) + \' s\'\n\
          : fmtSig(preview.duration_frames) + \' frames\';\n\
        const length = preview.displacement_um !== undefined && preview.displacement_um !== null\n\
          ? fmtSig(Math.abs(preview.displacement_um)) + \' µm\'\n\
          : fmt(Math.abs(preview.displacement_px), 1) + \' px\';\n\
        const direction = this.drawnDirection(measurement);\n\
        const words = this.dirWord(direction, measurement.roi_id);\n\
        const row = el(\'tr\', {\n\
          \'data-status\': \'hand\',\n\
          \'data-measurement\': measurement.id,\n\
          \'data-picked\': this.pickedDrawn === measurement.id ? \'true\' : \'false\',\n\
          tabindex: \'0\',\n\
          title: words + \' · \' + duration + \' · \' + length,\n\
        }, [\n\
          el(\'td\', { class: \'mk-num\', \'data-value\': \'speed\' }, [\n\
            el(\'strong\', { text: fmtRate(Math.abs(rate.value), rate.unit) }),\n\
            document.createTextNode(\' \' + rate.unit),\n\
          ]),\n\
          el(\'td\', { class: \'mk-dir-cell\', \'data-value\': \'direction\', \'data-dir\': direction }, [\n\
            el(\'span\', { \'aria-label\': words, title: words, text: direction === \'ab\' ? \'→\' : \'←\' }),\n\
          ]),\n\
          startCell(measurement.start),\n\
          el(\'td\', { class: \'mk-num mk-col-minor\', \'data-value\': \'duration\', text: duration }),\n\
          el(\'td\', { class: \'mk-num mk-col-minor\', \'data-value\': \'length\', text: length }),\n\
          el(\'td\', { class: \'mk-num mk-col-minor\', text: \'—\' }),\n\
          el(\'td\', {}, [el(\'span\', {\n\
            class: \'mk-state\',\n\
            \'data-state\': \'hand\',\n\
            text: \'drawn \' + number,\n\
          })]),\n\
        ]);\n\
        const pickDrawn = () => this.pickStreak({ drawn: measurement.id });\n\
        row.addEventListener(\'click\', pickDrawn);\n\
        row.addEventListener(\'keydown\', (event) => {\n\
          if (event.key === \'Enter\' || event.key === \' \') { event.preventDefault(); pickDrawn(); }\n\
        });\n\
        row.addEventListener(\'pointerenter\', () => {\n\
          this.hovered = measurement.id;\n\
          this.hoveredMeasurement = measurement;\n\
          this.drawKymograph();\n\
        });\n\
        row.addEventListener(\'pointerleave\', () => {\n\
          this.hovered = null;\n\
          this.hoveredMeasurement = null;\n\
          this.drawKymograph();\n\
        });\n\
        rows.push(row);\n\
      });\n\
      if (!rows.length && !unmeasured.length) {\n\
        const entry = this.autoRoiEntry(roi.id);\n\
        const why = !this.hasTimeAxis()\n\
          ? \'One frame only: there is no time axis.\'\n\
          : entry?.reason\n\
            ? entry.reason\n\
            : auto\n\
              ? \'No streak passed the quality cut-off.\'\n\
              : \'This record has no automatic measurement. Choose Streak to draw one.\';\n\
        this.resultsBody.replaceChildren(el(\'div\', { class: \'mk-empty-result\' }, [\n\
          el(\'p\', { class: \'mk-empty-title\', text: \'No streak found on this line\' }),\n\
          el(\'p\', { class: \'mk-help\', \'data-value\': \'reason\', text: why }),\n\
        ]));\n\
      } else {\n\
        // Under 720 px of table width the minor columns go to the row\'s\n\
        // tooltip and the direction becomes an arrow (style.css).\n\
        const head = [\n\
          [\'Speed ± SE\', \'Fitted speed ± its standard error\'],\n\
          [\'Direction\', \'→ start to end, ← end to start along the line\'],\n\
          [this.v.temporal ? \'Start time\' : \'Start frame\', \'Where the streak starts in the movie\'],\n\
          [\'Duration\', \'\', true],\n\
          [\'Length\', \'Distance grown along the path\', true],\n\
          [\'Quality\', \'0 to 1: longer, straighter, brighter is higher. Streaks below the cut-off are not measured.\', true],\n\
          [\'Status\', \'Pick a streak to review it.\'],\n\
        ];\n\
        const weakRows = el(\'tbody\', { class: \'mk-unmeasured-rows\' }, unmeasured);\n\
        weakRows.hidden = !this.showUnmeasured;\n\
        const toggle = el(\'button\', { type: \'button\', class: \'mk-unmeasured-toggle\',\n\
          text: \'Not measured (\' + unmeasured.length + \')\', \'aria-expanded\': String(this.showUnmeasured) });\n\
        toggle.addEventListener(\'click\', () => {\n\
          this.showUnmeasured = !this.showUnmeasured;\n\
          toggle.setAttribute(\'aria-expanded\', String(this.showUnmeasured));\n\
          weakRows.hidden = !this.showUnmeasured;\n\
        });\n\
        this.resultsBody.replaceChildren(el(\'div\', { class: \'mk-results-wrap\' }, [\n\
          el(\'table\', { class: \'mk-results-table\', \'aria-label\': \'Streaks on \' + this.lineName(roi.id) }, [\n\
            el(\'thead\', {}, [el(\'tr\', {}, head.map(([text, title, minor]) =>\n\
              el(\'th\', { scope: \'col\', text, title: title || null, class: minor ? \'mk-col-minor\' : null })))]),\n\
            el(\'tbody\', {}, rows),\n\
            unmeasured.length ? el(\'tbody\', {}, [\n\
              el(\'tr\', { class: \'mk-unmeasured\' }, [el(\'td\', { colspan: head.length }, [toggle])]),\n\
            ]) : null,\n\
            unmeasured.length ? weakRows : null,\n\
          ]),\n\
        ]));\n\
      }\n\
      const cross = this.crossFor(roi.id);\n\
      if (cross && cross.tracker_rate !== null && cross.kymograph_rate !== null) {\n\
        this.crossLine.hidden = false;\n\
        this.crossLine.textContent = \'Tracker, same comet: \' + fmtRate(cross.tracker_rate, cross.unit) + \' \' +\n\
          cross.unit + \' (kymograph \' + fmtRate(cross.kymograph_rate, cross.unit) + \', difference \' +\n\
          (cross.difference >= 0 ? \'+\' : \'\') + fmtSig(cross.difference, 2) + \')\';\n\
      } else if (cross && cross.reason) {\n\
        this.crossLine.hidden = false;\n\
        this.crossLine.textContent = \'Tracker comparison: \' + cross.reason;\n\
      } else {\n\
        this.crossLine.hidden = true;\n\
        this.crossLine.textContent = \'\';\n\
      }\n\
    }\n\
\n\
    setAutoStatus(segment, status) {\n\
      if (this.integrity !== \'verified\' || !AUTO_STATUSES.has(status)) return;\n\
      const previous = this.autoStatusOf(segment);\n\
      if (previous === status) return;\n\
      this.autoStatus.set(segment.id, status);\n\
      this.recordChange(\'streak decision\',\n\
        () => this.autoStatus.set(segment.id, previous),\n\
        () => this.autoStatus.set(segment.id, status));\n\
      this.markReviewDirty();\n\
      this.renderStreakBar();\n\
      this.renderSummary();\n\
      this.renderResultsTable();\n\
      this.renderRoiList();\n\
      this.drawKymograph();\n\
    }\n\
\n\
    redrawAuto(segment) {\n\
      if (!this.canDrawStreak()) {\n\
        if (this.linePrompt) this.redrawAfterAccept = segment;\n\
        this.kymoCanvas.focus({ preventScroll: true });\n\
        return;\n\
      }\n\
      this.setTool(\'streak\');\n\
      this.discardDraft();\n\
      this.redrawing = segment;\n\
      const phase = [...this.classSelect.options].find((option) => option.value === segment.classification);\n\
      if (phase && !phase.disabled && !this.classSelect.disabled) this.classSelect.value = phase.value;\n\
      this.syncDraftVisibility();\n\
      this.syncToolHint();\n\
      this.drawKymograph();\n\
      this.kymoCanvas.focus({ preventScroll: true });\n\
    }\n\
\n\
    // Each streak in its direction\'s colour and line style; a streak that\n\
    // failed its checks, or was rejected, is a thin grey dotted line. Labels:\n\
    // every counted streak while there are few, else the picked streak, the\n\
    // tracked comet and the one under the pointer.\n\
    drawAutoSegments(ctx) {\n\
      const roiId = this.currentRoi().id;\n\
      const segments = this.autoSegmentsFor(roiId);\n\
      const labelled = [];\n\
      this.labelBoxes = [];\n\
      if (!segments.length) {\n\
        this.kymoCanvas.dataset.labels = \'\';\n\
        return;\n\
      }\n\
      const tracked = this.trackedIds(roiId);\n\
      const countedHere = segments.filter((segment) => this.autoCounts(segment));\n\
      const drawnHere = this.measurements.filter((measurement) => measurement.roi_id === roiId).length;\n\
      const labelAll = countedHere.length + drawnHere < LABEL_ALL_BELOW;\n\
      const labels = [];\n\
      // The tracked comet\'s pieces last, so no other streak covers them.\n\
      const ordered = segments.filter((segment) => !tracked.has(segment.id))\n\
        .concat(segments.filter((segment) => tracked.has(segment.id)));\n\
      for (const segment of ordered) {\n\
        const a = this.canvasPoint(segment.start);\n\
        const b = this.canvasPoint(segment.end);\n\
        const counted = this.autoCounts(segment);\n\
        const exporting = this.pictureExport === true;\n\
        const picked = !exporting && this.pickedAuto === segment.id && this.redrawing !== segment;\n\
        const hot = this.hoveredAuto === segment.id || (exporting ? this.pickedAuto === segment.id : picked);\n\
        const fading = !exporting && this.redrawing === segment;\n\
        const direction = this.segmentDirection(segment);\n\
        ctx.save();\n\
        ctx.lineCap = \'butt\';\n\
        if (picked) this.drawPickBand(ctx, a, b);\n\
        if (fading) ctx.globalAlpha = 0.35;\n\
        if (counted) {\n\
          ctx.setLineDash(DIRECTION_DASH[direction]);\n\
          // A piece of the tracked comet wears a white halo under its rim.\n\
          const strokes = exporting && tracked.has(segment.id) ? [[TRACKED_HALO, hot ? 9.5 : 8]] : [];\n\
          strokes.push([OVERLAY_RIM, hot ? 6.5 : 5], [this.directionColor(direction), hot ? 3.75 : 2.75]);\n\
          for (const [style, width] of strokes) {\n\
            ctx.strokeStyle = style;\n\
            ctx.lineWidth = width;\n\
            ctx.beginPath();\n\
            ctx.moveTo(a.x, a.y);\n\
            ctx.lineTo(b.x, b.y);\n\
            ctx.stroke();\n\
          }\n\
        } else {\n\
          ctx.setLineDash([2, 3]);\n\
          ctx.globalAlpha = fading ? 0.35 : hot ? 1 : 0.8;\n\
          ctx.strokeStyle = NOT_MEASURED_INK;\n\
          ctx.lineWidth = hot ? 2 : 1.25;\n\
          ctx.beginPath();\n\
          ctx.moveTo(a.x, a.y);\n\
          ctx.lineTo(b.x, b.y);\n\
          ctx.stroke();\n\
        }\n\
        ctx.restore();\n\
        if (counted && !fading) this.drawStreakEnd(ctx, a, b);\n\
        if (picked || (counted && !fading && (labelAll || hot || tracked.has(segment.id)))) {\n\
          labels.push({ segment, a, b, hot, picked, dot: !exporting && tracked.has(segment.id) && counted });\n\
        }\n\
      }\n\
      ctx.save();\n\
      ctx.font = sansFont(\'600 13px\');\n\
      ctx.textAlign = \'left\';\n\
      ctx.textBaseline = \'middle\';\n\
      const placed = [];\n\
      for (const { segment, a, b, hot, picked, dot } of labels) {\n\
        const text = fmtRate(segment.rate.value, segment.rate.unit);\n\
        const w = ctx.measureText(text).width + (dot ? 17 : 8);\n\
        const h = 18;\n\
        const midX = (a.x + b.x) / 2;\n\
        const midY = (a.y + b.y) / 2;\n\
        // Beside the line\'s middle, nudged down past any label already placed.\n\
        let x = midX + 8;\n\
        let y = midY - h / 2;\n\
        if (x + w > this.kymoPlot.left + this.kymoPlot.plotW) x = midX - 8 - w;\n\
        for (let guard = 0; guard < 8; guard++) {\n\
          const hit = placed.find((box) => x < box.x + box.w && x + w > box.x &&\n\
            y < box.y + box.h && y + h > box.y);\n\
          if (!hit) break;\n\
          y = hit.y + hit.h + 2;\n\
        }\n\
        placed.push({ x, y, w, h });\n\
        labelled.push(segment.id);\n\
        ctx.fillStyle = picked ? CANVAS_INK : hot ? \'rgba(0,0,0,.92)\' : CANVAS_PLATE;\n\
        ctx.fillRect(x, y, w, h);\n\
        ctx.fillStyle = picked ? MATTE : CANVAS_INK;\n\
        ctx.fillText(text, x + 4, y + h / 2 + 0.5);\n\
        if (dot) {\n\
          ctx.beginPath();\n\
          ctx.arc(x + w - 6, y + h / 2, 2.5, 0, Math.PI * 2);\n\
          ctx.fill();\n\
        }\n\
      }\n\
      ctx.restore();\n\
      this.labelBoxes = placed;\n\
      this.kymoCanvas.dataset.labels = labelled.join(\' \');\n\
      this.kymoCanvas.dataset.tracked = segments\n\
        .filter((segment) => tracked.has(segment.id) && this.autoCounts(segment))\n\
        .map((segment) => segment.id).join(\' \');\n\
    }\n\
\n\
    drawPickBand(ctx, a, b) {\n\
      ctx.save();\n\
      ctx.setLineDash([]);\n\
      ctx.lineCap = \'round\';\n\
      ctx.lineWidth = 11;\n\
      ctx.strokeStyle = \'rgba(255,255,255,.65)\';\n\
      ctx.beginPath();\n\
      ctx.moveTo(a.x, a.y);\n\
      ctx.lineTo(b.x, b.y);\n\
      ctx.stroke();\n\
      ctx.restore();\n\
    }\n\
\n\
    // Where a measured streak ends: a short white bar across it, over a dark\n\
    // rim, at its later end (time runs down). The tracking viewer marks a comet\n\
    // disappearance with the same bar, so the two pages read alike.\n\
    drawStreakEnd(ctx, a, b) {\n\
      const [early, late] = a.y <= b.y ? [a, b] : [b, a];\n\
      const dx = late.x - early.x;\n\
      const dy = late.y - early.y;\n\
      const d = Math.hypot(dx, dy);\n\
      if (!(d > 0)) return;\n\
      const nx = -dy / d;\n\
      const ny = dx / d;\n\
      const half = 6;\n\
      this.streakEnds = (this.streakEnds || 0) + 1;\n\
      ctx.save();\n\
      ctx.setLineDash([]);\n\
      ctx.lineCap = \'round\';\n\
      for (const [style, width] of [[OVERLAY_RIM, 4.5], [OVERLAY_INK, 2.25]]) {\n\
        ctx.strokeStyle = style;\n\
        ctx.lineWidth = width;\n\
        ctx.beginPath();\n\
        ctx.moveTo(late.x - nx * half, late.y - ny * half);\n\
        ctx.lineTo(late.x + nx * half, late.y + ny * half);\n\
        ctx.stroke();\n\
      }\n\
      ctx.restore();\n\
    }\n\
\n\
    // The automatic streak under the pointer, for hover and picking.\n\
    autoAtEvent(event) {\n\
      if (!this.kymoPlot || !this.hasTimeAxis()) return null;\n\
      const rect = this.kymoCanvas.getBoundingClientRect();\n\
      const point = { x: event.clientX - rect.left, y: event.clientY - rect.top };\n\
      let best = null;\n\
      let bestDistance = 8;\n\
      for (const segment of this.autoSegmentsFor(this.currentRoi().id)) {\n\
        const distance = segmentDistance(point, this.canvasPoint(segment.start),\n\
          this.canvasPoint(segment.end));\n\
        if (distance >= 8) continue;\n\
        const measured = this.autoCounts(segment);\n\
        const bestMeasured = best && this.autoCounts(best);\n\
        if (!best || (measured && !bestMeasured) || (measured === bestMeasured && distance < bestDistance)) {\n\
          bestDistance = distance;\n\
          best = segment;\n\
        }\n\
      }\n\
      return best;\n\
    }\n\
\n\
    // One streak is picked at a time, automatic or drawn. Picking again keeps\n\
    // it picked; Escape or picking another moves the pick.\n\
    pickStreak(which) {\n\
      const auto = which?.auto ?? null;\n\
      const drawn = which?.drawn ?? null;\n\
      if (this.pickedAuto === auto && this.pickedDrawn === drawn) return;\n\
      this.pickedAuto = auto;\n\
      this.pickedDrawn = drawn;\n\
      const restoreFocus = this.resultsBody.contains(document.activeElement);\n\
      this.renderResultsTable();\n\
      if (restoreFocus) {\n\
        const row = auto ? this.autoRowNodes.get(auto) :\n\
          [...this.resultsBody.querySelectorAll(\'[data-measurement]\')].find((node) => node.dataset.measurement === drawn);\n\
        row?.focus({ preventScroll: true });\n\
      }\n\
      this.renderStreakBar();\n\
      this.drawKymograph();\n\
    }\n\
\n\
    pickedSegment() {\n\
      if (!this.pickedAuto) return null;\n\
      return this.autoSegmentsFor(this.currentRoi().id)\n\
        .find((segment) => segment.id === this.pickedAuto) || null;\n\
    }\n\
\n\
    pickedMeasurement() {\n\
      if (!this.pickedDrawn) return null;\n\
      return this.measurements.find((measurement) => measurement.id === this.pickedDrawn &&\n\
        measurement.roi_id === this.currentRoi().id) || null;\n\
    }\n\
\n\
    buildStreakBar() {\n\
      this.streakName = el(\'span\', { class: \'mk-streak-name\', \'data-value\': \'picked\' });\n\
      this.streakActions = el(\'div\', { class: \'mk-btn-row\' });\n\
      this.streakBar = el(\'div\', {\n\
        class: \'mk-streak-bar mk-pick\',\n\
        role: \'group\',\n\
        \'aria-label\': \'Picked streak\',\n\
        hidden: true,\n\
      }, [this.streakName, this.streakActions]);\n\
      return this.streakBar;\n\
    }\n\
\n\
    renderStreakBar() {\n\
      if (!this.streakBar) return;\n\
      const verified = this.integrity === \'verified\';\n\
      const button = (text, label, action, key) => {\n\
        const node = el(\'button\', { type: \'button\', class: \'mk-row-btn\', text, \'aria-label\': label });\n\
        node.disabled = !verified;\n\
        if (key) {\n\
          node.dataset.key = key;\n\
          node.title = label + \' (\' + key + \')\';\n\
          node.setAttribute(\'aria-keyshortcuts\', key);\n\
        }\n\
        node.addEventListener(\'click\', () => {\n\
          action();\n\
          if (!node.isConnected && !this.drawerOpen && document.activeElement === document.body) {\n\
            this.kymoCanvas.focus({ preventScroll: true });\n\
          }\n\
        });\n\
        return node;\n\
      };\n\
      const segment = this.pickedSegment();\n\
      const measurement = segment ? null : this.pickedMeasurement();\n\
      const actions = [];\n\
      let name = \'\';\n\
      if (segment) {\n\
        const status = this.autoStatusOf(segment);\n\
        name = fmtRate(segment.rate.value, segment.rate.unit) + \' \' + segment.rate.unit + \' · \' +\n\
          CLASSIFICATION_LABELS[segment.classification];\n\
        if (segment.quality.passes) {\n\
          if (status !== \'accepted\') {\n\
            actions.push(button(\'Accept\', \'Accept streak \' + segment.id,\n\
              () => this.setAutoStatus(segment, \'accepted\'), \'y\'));\n\
          }\n\
          if (status !== \'rejected\') {\n\
            actions.push(button(\'Reject\', \'Reject streak \' + segment.id,\n\
              () => this.setAutoStatus(segment, \'rejected\'), \'x\'));\n\
          } else {\n\
            actions.push(button(\'Restore\', \'Restore streak \' + segment.id,\n\
              () => this.setAutoStatus(segment, \'auto\')));\n\
          }\n\
          actions.push(button(\'Redraw\', \'Redraw streak \' + segment.id, () => this.redrawAuto(segment), \'r\'));\n\
        } else {\n\
          name += \', below the quality cut-off\';\n\
        }\n\
      } else if (measurement) {\n\
        const number = this.measurements.indexOf(measurement) + 1;\n\
        const rate = this.handRate(measurement);\n\
        name = \'drawn \' + number + \': \' + fmtRate(rate.value, rate.unit) + \' \' + rate.unit + \', \' +\n\
          CLASSIFICATION_LABELS[measurement.classification];\n\
        actions.push(button(\'Edit\', \'Edit drawn streak \' + number,\n\
          () => this.beginEdit(measurement, true)));\n\
        actions.push(button(\'Delete\', \'Delete drawn streak \' + number,\n\
          () => this.deleteMeasurement(measurement)));\n\
      }\n\
      this.streakBar.hidden = !!this.redrawing || !name || !this.draftBar.hidden || this.tool === \'line\';\n\
      this.streakName.textContent = name;\n\
      this.streakName.title = segment\n\
        ? name + \' · \' + this.dirWord(this.segmentDirection(segment))\n\
        : name;\n\
      this.streakActions.replaceChildren(...actions);\n\
      this.streakActions.hidden = !actions.length;\n\
      this.syncLineChip();\n\
    }\n\
\n\
    // Under the image: what the colours mean, and the colour-blind switch.\n\
    buildLegend() {\n\
      this.paletteInput = el(\'input\', { type: \'checkbox\', \'aria-label\': \'Colour-blind safe\' });\n\
      this.paletteInput.addEventListener(\'change\', () => {\n\
        this.palette = this.paletteInput.checked ? \'safe\' : \'standard\';\n\
        this.root.dataset.palette = this.palette;\n\
        this.renderLegend();\n\
        this.renderResultsTable();\n\
        this.drawKymograph();\n\
      });\n\
      this.legendKeys = el(\'span\', { class: \'mk-legend-keys\' });\n\
      this.legend = el(\'div\', { class: \'mk-legend\' }, [\n\
        this.legendKeys,\n\
        el(\'label\', { class: \'mk-check mk-legend-switch\' }, [\n\
          this.paletteInput,\n\
          el(\'span\', { text: \'Colour-blind safe\', \'aria-hidden\': \'true\' }),\n\
        ]),\n\
      ]);\n\
      this.renderLegend();\n\
      return this.legend;\n\
    }\n\
\n\
    renderLegend() {\n\
      if (!this.legendKeys) return;\n\
      const key = (direction, word) => el(\'span\', { class: \'mk-key\', \'data-dir\': direction }, [\n\
        el(\'span\', {\n\
          class: \'mk-key-line\',\n\
          \'data-dir\': direction,\n\
          style: direction === \'none\' ? null : \'border-top-color:\' + this.directionColor(direction),\n\
          \'aria-hidden\': \'true\',\n\
        }),\n\
        document.createTextNode(word),\n\
      ]);\n\
      // Counts by direction for the open line, beside the colour they draw in.\n\
      const roi = this.currentRoi();\n\
      const counted = this.autoSegmentsFor(roi.id).filter((segment) => this.autoCounts(segment));\n\
      const n = (direction) => (counted.length\n\
        ? \' \' + counted.filter((segment) => this.segmentDirection(segment) === direction).length : \'\');\n\
      this.legendKeys.replaceChildren(\n\
        key(\'ab\', this.dirWord(\'ab\') + n(\'ab\')),\n\
        key(\'ba\', this.dirWord(\'ba\') + n(\'ba\')),\n\
        key(\'none\', \'not measured\'),\n\
        el(\'span\', { class: \'mk-key\', \'data-dir\': \'end\' }, [\n\
          el(\'span\', { class: \'mk-key-end\', \'aria-hidden\': \'true\' }),\n\
          document.createTextNode(\'streak end\'),\n\
        ]),\n\
      );\n\
      this.matteKey?.replaceChildren(\n\
        key(\'ab\', \'Measured\'),\n\
        key(\'none\', \'Not measured\'),\n\
        key(\'ba\', this.lineOutward(roi.id) ? \'To cell body\' : \'Toward start\'),\n\
        el(\'span\', { class: \'mk-key\', \'data-dir\': \'end\' }, [\n\
          el(\'span\', { class: \'mk-key-end\', \'aria-hidden\': \'true\' }),\n\
          document.createTextNode(\'End\'),\n\
        ]),\n\
      );\n\
    }\n\
\n\
    // The draft end within reach of the pointer, for dragging one end only.\n\
    draftHandleAt(event) {\n\
      if (!this.draft || !this.kymoPlot) return null;\n\
      const rect = this.kymoCanvas.getBoundingClientRect();\n\
      const x = event.clientX - rect.left;\n\
      const y = event.clientY - rect.top;\n\
      let best = null;\n\
      for (const end of [\'start\', \'end\']) {\n\
        const point = this.canvasPoint(this.draft[end]);\n\
        const d = Math.hypot(point.x - x, point.y - y);\n\
        if (d <= 9 && (!best || d < best.d)) best = { end, d };\n\
      }\n\
      return best?.end || null;\n\
    }\n\
\n\
    currentRoi() {\n\
      return this.doc.rois[this.selected];\n\
    }\n\
\n\
    currentDecoded() {\n\
      return this.v.decoded[this.selected];\n\
    }\n\
\n\
    currentReview() {\n\
      return this.reviews.get(this.currentRoi().id);\n\
    }\n\
\n\
    // QC flags are document-wide and carry no ROI. A flag has exactly three\n\
    // keys — level, code, message — which validateDocument enforces fail-closed,\n\
    // so a per-ROI filter on flag.roi_id compared undefined against an integer\n\
    // id and never once matched. Attaching a flag to an ROI would mean a fourth\n\
    // key, and that changes kymograph_id for every record that raises it. The\n\
    // per-ROI warnings below are derived from the ROI itself instead.\n\
    roiWarnings(roi) {\n\
      const review = this.reviews.get(roi.id);\n\
      const warnings = [];\n\
      // Only while proposed: an accepted ridge proposal has been reviewed.\n\
      if (roi.source === \'auto_ridge\' && review.review_status === \'proposed\') {\n\
        warnings.push(\'needs review\');\n\
      }\n\
      // A rejected card already says so in its badge, and its direction no\n\
      // longer matters, so it carries no second line.\n\
      if (review.review_status === \'rejected\') return warnings;\n\
      if (review.growth_direction === \'unknown\') warnings.push(\'direction unknown\');\n\
      return warnings;\n\
    }\n\
\n\
    renderRoiList() {\n\
      // The list is rebuilt, so a reviewer moving through it by keyboard would\n\
      // otherwise be dropped back to the document when a decision changes.\n\
      const active = document.activeElement;\n\
      const refocus = active && this.roiList.contains(active)\n\
        ? [...this.roiList.querySelectorAll(\'.mk-roi\')].indexOf(active)\n\
        : -1;\n\
      this.roiList.replaceChildren();\n\
      // Keyed by ROI id so a table row can point at the button for the ROI its\n\
      // mark actually lives on. Rebuilt with the list, so it cannot go stale.\n\
      this.roiButtons = new Map();\n\
      this.doc.rois.forEach((roi, index) => {\n\
        const review = this.reviews.get(roi.id);\n\
        const warnings = this.roiWarnings(roi);\n\
        const geometry = roiGeometry(roi);\n\
        const button = el(\'button\', {\n\
          type: \'button\',\n\
          class: \'mk-roi\',\n\
          \'aria-current\': index === this.selected ? \'true\' : \'false\',\n\
          \'aria-label\': this.lineName(roi.id) + \', \' + review.review_status + \', growth \' +\n\
            directionLabel(review.growth_direction) +\n\
            (warnings.length ? \', \' + warnings.join(\', \') : \'\'),\n\
        }, [\n\
          // The radio dot: one ROI is on screen at a time, and the filled dot\n\
          // says which without a coloured outline.\n\
          el(\'span\', { class: \'mk-roi-dot\', \'aria-hidden\': \'true\' }),\n\
          // The rail is too narrow for a real ROI label and ellipsises it. The\n\
          // committed EB3 demo loses "(undersampled)" here — the single fact\n\
          // that makes it unfit as a rate example — so the full string is put\n\
          // on title, and again in the provenance list, which wraps. title\n\
          // alone would be invisible to touch and to the keyboard.\n\
          el(\'span\', { class: \'mk-roi-name\', title: roi.label, text: this.lineName(roi.id) }),\n\
          // "proposed" is the default and goes unsaid; a decision shows.\n\
          review.review_status !== \'proposed\' ? el(\'span\', {\n\
            class: \'mk-state\',\n\
            \'data-state\': review.review_status,\n\
            text: review.review_status,\n\
          }) : null,\n\
          el(\'span\', { class: \'mk-roi-meta mk-roi-result\' }, this.roiResultLines(roi).map(\n\
            (line) => el(\'span\', { class: \'mk-roi-line\', text: line }))),\n\
          this.roiWhy(roi),\n\
          // Line geometry (length along it, straight across) is in Details.\n\
          // State each warning so the reviewer can read all applicable findings.\n\
          warnings.length ? el(\'span\', { class: \'mk-roi-warn\' }, warnings.flatMap(\n\
            (warning, warningIndex) => [\n\
              warningIndex ? document.createTextNode(\' · \') : null,\n\
              el(\'span\', { class: \'mk-roi-meta-part\', text: warning }),\n\
            ],\n\
          )) : null,\n\
        ]);\n\
        button.addEventListener(\'click\', () => {\n\
          this.roiChosen = true;\n\
          this.selectRoi(index);\n\
        });\n\
        this.roiButtons.set(roi.id, button);\n\
        this.roiList.appendChild(el(\'li\', {}, [button]));\n\
      });\n\
      if (refocus >= 0) {\n\
        this.roiList.querySelectorAll(\'.mk-roi\')[refocus]?.focus({ preventScroll: true });\n\
      }\n\
      this.syncMarkTarget();\n\
      this.renderRoiSummary();\n\
      this.updateSteps();\n\
    }\n\
\n\
    // Why a path\'s tracked comet has no kymograph speed, in the reason\'s own\n\
    // words, cut to 14 words with the whole reason on hover.\n\
    roiWhy(roi) {\n\
      const entry = this.autoRoiEntry(roi.id);\n\
      if (!entry || this.pathRejected(roi.id)) return null;\n\
      const cross = this.crossFor(roi.id);\n\
      let reason = null;\n\
      if (cross && cross.kymograph_rate === null) {\n\
        reason = cross.reason || entry.reason || \'no streak follows this track\';\n\
        reason = \'Comet: \' + reason;\n\
      } else if (!this.autoSegmentsFor(roi.id).some((segment) => this.autoCounts(segment))) {\n\
        reason = entry.reason || null;\n\
      }\n\
      if (!reason) return null;\n\
      // The reason\'s first clause, at most ten words; the whole reason on hover.\n\
      const clause = reason.trim().split(/;|\\s\\(|,\\s/)[0];\n\
      const words = clause.split(/\\s+/);\n\
      const cut = words.length > 10 || clause.length < reason.trim().length;\n\
      const short = words.slice(0, 10).join(\' \') + (cut ? \'…\' : \'\');\n\
      return el(\'span\', {\n\
        class: \'mk-roi-meta mk-roi-why\',\n\
        \'data-value\': \'reason\',\n\
        title: reason,\n\
        text: short.charAt(0).toUpperCase() + short.slice(1),\n\
      });\n\
    }\n\
\n\
    // A path\'s result in the picker: streak count and median speed, then the\n\
    // tracked and hand-drawn counts on a line of their own, so neither wraps.\n\
    roiResultLines(roi) {\n\
      const counted = this.autoSegmentsFor(roi.id).filter((segment) => this.autoCounts(segment));\n\
      const hand = this.measurements.filter((measurement) => measurement.roi_id === roi.id);\n\
      if (this.pathRejected(roi.id) && this.autoRecord()) return [\'not counted\'];\n\
      const median = (values) => {\n\
        const sorted = [...values].sort((a, b) => a - b);\n\
        const mid = sorted.length >> 1;\n\
        return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;\n\
      };\n\
      if (counted.length) {\n\
        const n = counted.length;\n\
        const tracked = this.trackedIds(roi.id);\n\
        const pieces = counted.filter((segment) => tracked.has(segment.id)).length;\n\
        // Under five streaks their speeds, not a median (MIN_STREAKS_FOR_RATE).\n\
        const speeds = counted.map((segment) => segment.rate.value);\n\
        const more = [\n\
          pieces ? pieces + \' on tracked comets\' : null,\n\
          hand.length ? hand.length + \' drawn\' : null,\n\
        ].filter(Boolean);\n\
        return [n + (n === 1 ? \' streak · \' : \' streaks · \') +\n\
          (n < MIN_STREAKS_FOR_RATE ? fewRates(speeds, counted[0].rate.unit) : fmtRate(median(speeds), counted[0].rate.unit)) + \'\\u00a0\' +\n\
          counted[0].rate.unit].concat(more.length ? [more.join(\' · \')] : []);\n\
      }\n\
      if (hand.length) {\n\
        const rates = hand.map((measurement) => this.handRate(measurement));\n\
        const speeds = rates.map((rate) => rate.value);\n\
        return [hand.length + \' drawn · \' + (hand.length < MIN_STREAKS_FOR_RATE ? fewRates(speeds, rates[0].unit) : fmtRate(median(speeds), rates[0].unit)) +\n\
          \'\\u00a0\' + rates[0].unit];\n\
      }\n\
      return [\'no streak\'];\n\
    }\n\
\n\
    // The ROI that holds the hovered row\'s mark, when that is not the ROI on\n\
    // screen. Rebuilding the list drops the attribute, so this re-applies it.\n\
    syncMarkTarget() {\n\
      if (!this.roiButtons) return;\n\
      const hovered = this.hoveredMeasurement;\n\
      const targetId = hovered && hovered.roi_id !== this.currentRoi().id\n\
        ? hovered.roi_id\n\
        : null;\n\
      if (this.streakTarget) {\n\
        this.streakTarget.textContent = targetId ? \'Streak on \' + this.lineName(targetId) : \'\';\n\
      }\n\
      for (const [id, button] of this.roiButtons) {\n\
        if (id === targetId) button.setAttribute(\'data-marks-target\', \'true\');\n\
        else button.removeAttribute(\'data-marks-target\');\n\
      }\n\
    }\n\
\n\
    // Progress is stated as decisions made and segments marked. Deciding every\n\
    // ROI is not a measured review, and the summary must not imply it is.\n\
    renderRoiSummary() {\n\
      if (!this.roiSummary) return;\n\
      const total = this.doc.rois.length;\n\
      const counts = { accepted: 0, rejected: 0, proposed: 0 };\n\
      for (const roi of this.doc.rois) counts[this.reviews.get(roi.id).review_status]++;\n\
      const decided = counts.accepted + counts.rejected;\n\
      const segments = this.measurements.length;\n\
      const parts = [\n\
        decided + \' of \' + total + \' ROIs decided\',\n\
        counts.accepted + \' accepted\',\n\
        counts.rejected + \' rejected\',\n\
        counts.proposed + \' proposed\',\n\
      ];\n\
      this.roiSummary.textContent = decided + \' of \' + total + \' lines reviewed · \' + segments +\n\
        \' drawn\';\n\
    }\n\
\n\
    renderProvenance() {\n\
      const roi = this.currentRoi();\n\
      const geometry = roiGeometry(roi);\n\
      const axesNames = (codes) => [...codes].map((axis) => ({\n\
        T: \'time\', Y: \'row\', X: \'column\', C: \'channel\', Z: \'plane\', S: \'sample\',\n\
      })[axis] || \'other\').join(\', \');\n\
      const frames = roi.sampling.frame_indices;\n\
      const sourceFrames = frames.map(\n\
        (frame) => this.doc.source.source_frame_indices[frame],\n\
      );\n\
      const selection = this.doc.params.roi_selection;\n\
      let selectionText = selection.mode;\n\
      if (selection.mode === \'track\') {\n\
        selectionText = \'track \' + roi.source_track_id + \' · \' +\n\
          selection.geometry.replaceAll(\'_\', \' \');\n\
      } else if (selection.mode === \'auto\') {\n\
        selectionText = \'found along bright ridges · \' +\n\
          selection.n_lines_requested + \' asked for\';\n\
      }\n\
      const list = el(\'dl\', {}, [\n\
        // First, because it is the one field the rail clips: the ROI button\n\
        // ellipsises long labels and the EB3 demo loses "(undersampled)" there.\n\
        // This column wraps, so the full string is readable without a pointer.\n\
        el(\'dt\', { text: \'Label\' }),\n\
        el(\'dd\', { class: \'mk-roi-label-full\', text: roi.label }),\n\
        el(\'dt\', { text: \'Made\' }), el(\'dd\', { text: sourceLabel(roi.source) }),\n\
        el(\'dt\', { text: \'Selection\' }), el(\'dd\', { text: selectionText }),\n\
        el(\'dt\', { text: \'Review status\' }), el(\'dd\', {\n\
          text: this.reviews.get(roi.id).review_status,\n\
        }),\n\
        el(\'dt\', { text: \'Growth direction\' }), el(\'dd\', {\n\
          text: directionLabel(this.reviews.get(roi.id).growth_direction),\n\
        }),\n\
        el(\'dt\', { text: \'Direction source\' }), el(\'dd\', {\n\
          text: this.reviews.get(roi.id).direction_source.replaceAll(\'_\', \' \'),\n\
        }),\n\
        el(\'dt\', { text: \'Channel\' }), el(\'dd\', { text: String(this.doc.params.channel) }),\n\
        el(\'dt\', { text: \'Z reduction\' }), el(\'dd\', {\n\
          text: this.doc.source.z_reduction === null\n\
            ? \'not recorded\'\n\
            : String(this.doc.source.z_reduction).replaceAll(\'_\', \' \'),\n\
        }),\n\
        el(\'dt\', { text: \'Axes override\' }), el(\'dd\', {\n\
          text: this.doc.source.axes_override === null\n\
            ? \'not supplied\'\n\
            : axesNames(this.doc.source.axes_override),\n\
        }),\n\
        el(\'dt\', { text: \'Raw axes\' }), el(\'dd\', {\n\
          text: this.doc.source.raw_axes === null\n\
            ? \'not recorded\'\n\
            : axesNames(this.doc.source.raw_axes),\n\
        }),\n\
        el(\'dt\', { text: \'Effective axes\' }), el(\'dd\', {\n\
          text: this.doc.source.effective_axes === null\n\
            ? \'not recorded\'\n\
            : axesNames(this.doc.source.effective_axes),\n\
        }),\n\
        el(\'dt\', { text: \'Axis interpretation\' }), el(\'dd\', {\n\
          text: this.doc.source.axis_interpretation_source === null\n\
            ? \'not recorded\'\n\
            : this.doc.source.axis_interpretation_source.replaceAll(\'_\', \' \'),\n\
        }),\n\
        el(\'dt\', { text: \'Projection\' }), el(\'dd\', {\n\
          text: this.doc.projection.method + \' · loaded intensities · sampled loaded frames\',\n\
        }),\n\
        el(\'dt\', { text: \'Loaded frames\' }), el(\'dd\', {\n\
          text: frames.length + \' sampled (\' + frames[0] + \'–\' + frames[frames.length - 1] + \')\' +\n\
            (frames.some((frame, index) => index && frame !== frames[index - 1] + 1)\n\
              ? \' · nonconsecutive\'\n\
              : \'\'),\n\
        }),\n\
        el(\'dt\', { text: \'Source-file frames\' }), el(\'dd\', {\n\
          text: sourceFrames[0] + \'–\' + sourceFrames[sourceFrames.length - 1] +\n\
            \' of 0–\' + (this.doc.source.source_n_frames - 1) +\n\
            (sourceFrames.some(\n\
              (frame, index) => index && frame !== sourceFrames[index - 1] + 1,\n\
            ) ? \' · nonconsecutive\' : \'\'),\n\
        }),\n\
        el(\'dt\', { text: \'Band width\' }), el(\'dd\', { text: fmt(roi.width_px, 1) + \' px\' }),\n\
        el(\'dt\', { text: \'Step\' }), el(\'dd\', { text: fmt(roi.step_px, 1) + \' px\' }),\n\
        el(\'dt\', { text: \'Length along the line\' }), el(\'dd\', {\n\
          text: fmt(geometry.pathPx, 1) + \' px\',\n\
        }),\n\
        el(\'dt\', { text: \'Start to end, straight\' }), el(\'dd\', {\n\
          text: fmt(geometry.endpointPx, 1) + \' px\' +\n\
            (geometry.ratio === null\n\
              ? \' · ratio unavailable\'\n\
              : \' · path/straight \' + geometry.ratio.toFixed(3)),\n\
        }),\n\
        el(\'dt\', { text: \'Samples\' }), el(\'dd\', {\n\
          text: roi.sampling.shape[0] + \' × \' + roi.sampling.shape[1],\n\
        }),\n\
        el(\'dt\', { text: \'Sampling\' }), el(\'dd\', {\n\
          text: roi.sampling.interpolation + \' · \' + roi.sampling.reduce,\n\
        }),\n\
        el(\'dt\', { text: \'Axes\' }), el(\'dd\', {\n\
          text: this.distanceUnit(roi) + \' × \' + this.timeUnit(roi),\n\
        }),\n\
        el(\'dt\', { text: \'Pixel size\' }), el(\'dd\', {\n\
          text: this.doc.source.pixel_size_um === null\n\
            ? \'unknown (\' + this.doc.source.pixel_size_calibration_source.replaceAll(\'_\', \' \') + \')\'\n\
            : fmt(this.doc.source.pixel_size_um, 6) + \' µm/px (\' +\n\
              this.doc.source.pixel_size_calibration_source.replaceAll(\'_\', \' \') + \')\',\n\
        }),\n\
        el(\'dt\', { text: this.frameLabel(\'Frame interval\', roi) }), el(\'dd\', {\n\
          text: this.doc.source.frame_interval_s === null\n\
            ? \'unknown (\' + this.doc.source.frame_interval_calibration_source.replaceAll(\'_\', \' \') + \')\'\n\
            : fmt(this.doc.source.frame_interval_s, 1) + \' s (\' +\n\
              this.doc.source.frame_interval_calibration_source.replaceAll(\'_\', \' \') + \')\',\n\
        }),\n\
      ]);\n\
      this.provenance.replaceChildren(\n\
        el(\'h3\', { text: \'Sampling details\' }),\n\
        list,\n\
      );\n\
      if (this.doc.qc.flags.length) {\n\
        const flagList = el(\'ul\', { class: \'mk-flag-list\' });\n\
        // data-level is presentation only: it is read straight off the flag the\n\
        // record already carries and nothing is written back. A flag has three\n\
        // keys and gains none here, so no kymograph_id changes.\n\
        for (const flag of this.doc.qc.flags) {\n\
          flagList.appendChild(el(\'li\', { \'data-level\': flag.level }, [\n\
            el(\'span\', { class: \'mk-flag-level\', text: flag.level === \'warn\' ? \'Warning\' : \'Note\' }),\n\
            // Keep codes in data attributes and display the messages.\n\
            el(\'div\', { class: \'mk-flag-body\', \'data-code\': flag.code }, [\n\
              el(\'span\', { text: flag.message }),\n\
            ]),\n\
          ]));\n\
        }\n\
        // tabindex -1 so the banner\'s jump can land focus here, not just scroll:\n\
        // a keyboard user following the route has to arrive somewhere.\n\
        this.qcHeading = el(\'h3\', {\n\
          text: \'File notes\',\n\
          tabindex: \'-1\',\n\
        });\n\
        this.provenance.appendChild(this.qcHeading);\n\
        this.provenance.appendChild(flagList);\n\
      }\n\
\n\
      // The line\'s points as "y,x;y,x", to a tenth of a pixel: the form a new\n\
      // line is asked for in, and readable, where the raw list ran to 15 digits.\n\
      const vertexText = roi.vertices_yx.map((p) => fmt(p[0], 1) + \',\' + fmt(p[1], 1)).join(\';\');\n\
      const code = el(\'code\', { text: vertexText });\n\
      const copy = el(\'button\', {\n\
        type: \'button\',\n\
        text: \'Copy\',\n\
        \'aria-label\': \'Copy line points, y then x\',\n\
      });\n\
      this.vertexCopyButton = copy;\n\
      copy.addEventListener(\'click\', async () => {\n\
        if (this.integrity !== \'verified\') return;\n\
        // Clipboard permission prompts settle out of order. The most recently\n\
        // started copy/export owns the one copy-out panel, so an older rejected\n\
        // vertex copy cannot replace a newer Review JSON handoff.\n\
        const operationVersion = ++this.handoffOperationVersion;\n\
        try {\n\
          await navigator.clipboard.writeText(vertexText);\n\
          if (this.destroyed || operationVersion !== this.handoffOperationVersion) return;\n\
          copy.textContent = \'Copied\';\n\
        } catch {\n\
          if (this.destroyed || operationVersion !== this.handoffOperationVersion) return;\n\
          this.showHandoff(\'Line points\', vertexText, copy);\n\
        }\n\
      });\n\
      // The raw vertex list is reference material, not part of the review\n\
      // sequence, so it stays collapsed until someone asks for it.\n\
      this.geometry.replaceChildren(\n\
        el(\'details\', { class: \'mk-details\' }, [\n\
          el(\'summary\', {\n\
            text: \'Line points (y, x pixels) · \' + geometry.vertices +\n\
              (geometry.vertices === 1 ? \' point\' : \' points\'),\n\
          }),\n\
          el(\'div\', { class: \'mk-copyline\' }, [code, copy]),\n\
        ]),\n\
      );\n\
      this.syncHandoffActions();\n\
    }\n\
\n\
    // The endpoint fields open empty: a value there would read as one the\n\
    // reviewer entered. Nothing can be committed or drawn until they define a\n\
    // line (by dragging, by Enter on the plot, or by typing all four fields).\n\
    resetEndpointFields() {\n\
      this.exactEnds.clear();\n\
      for (const input of this.endpointInputs) {\n\
        input.value = \'\';\n\
        this.setEndpointHint(input, \'\');\n\
      }\n\
      this.classificationNote.value = \'\';\n\
    }\n\
\n\
    // Escape and Cancel clear a draft from the plot.\n\
    discardDraft() {\n\
      if (!this.endpointsAuthored && !this.redrawing) return false;\n\
      this.redrawing = null;\n\
      const pointerId = this.dragPointerId;\n\
      this.dragging = false;\n\
      this.dragPointerId = null;\n\
      this.dragOrigin = null;\n\
      if (pointerId !== null) {\n\
        try {\n\
          this.kymoCanvas.releasePointerCapture?.(pointerId);\n\
        } catch {\n\
          // Escape may race the browser\'s own pointer cancellation.\n\
        }\n\
      }\n\
      this.draft = null;\n\
      this.endpointsAuthored = false;\n\
      this.resetEndpointFields();\n\
      this.classSelect.value = \'unclassified\';\n\
      this.syncToolHint();\n\
      this.updateEditControls();\n\
      this.renderPreview();\n\
      this.renderKymoReadout();\n\
      this.drawKymograph();\n\
      return true;\n\
    }\n\
\n\
    selectRoi(index) {\n\
      if (index < 0 || index >= this.doc.rois.length) return;\n\
      // A pending reject confirmation names the previous ROI\'s segments.\n\
      this.closeRejectConfirm();\n\
      this.cancelKymoDrag();\n\
      this.redrawing = this.redrawAfterAccept = null;\n\
      this.linePrompt = false;\n\
      this.say(\'\');\n\
      this.pauseMovie();\n\
      this.movieIndex = 0;\n\
      this.movieRaster = null;\n\
      this.selected = index;\n\
      this.syncMovieControls();\n\
      this.showUnmeasured = false;\n\
      this.pickedAuto = this.pickedDrawn = null;\n\
      this.draft = null;\n\
      this.editing = null;\n\
      this.hovered = null;\n\
      this.hoveredMeasurement = null;\n\
      this.endpointsAuthored = false;\n\
      this.cursor = { row: 0, column: 0 };\n\
      this.projectionCursor = null;\n\
      // A moved line belongs to the line it was opened on.\n\
      if (this.tool === \'line\') this.setTool(\'pick\');\n\
      // The key\'s direction words follow the path (away/toward or A/B).\n\
      this.renderLegend();\n\
      const roi = this.currentRoi();\n\
      const contrast = this.contrast[index];\n\
      const decoded = this.currentDecoded();\n\
      let min = Infinity;\n\
      let max = -Infinity;\n\
      for (let i = 0; i < decoded.intensity.length; i++) {\n\
        const value = decoded.intensity[i];\n\
        if (value < min) min = value;\n\
        if (value > max) max = value;\n\
      }\n\
      if (!(max > min)) max = min + 1;\n\
      contrast.min = min;\n\
      contrast.max = max;\n\
      if (contrast.preset === undefined) {\n\
        // Display only: the stored window stays reachable as a preset and the\n\
        // sliders still span the raw range.\n\
        contrast.recordLo = Math.max(min, Math.min(max, contrast.lo));\n\
        contrast.recordHi = Math.max(min, Math.min(max, contrast.hi));\n\
        const stretch = percentileRange(decoded.intensity, min, max, DISPLAY_PERCENTILES);\n\
        contrast.percentileLo = stretch.lo;\n\
        contrast.percentileHi = stretch.hi;\n\
        contrast.preset = \'percentile\';\n\
        contrast.lo = stretch.lo;\n\
        contrast.hi = stretch.hi;\n\
      }\n\
      contrast.lo = Math.max(min, Math.min(max, contrast.lo));\n\
      contrast.hi = Math.max(min, Math.min(max, contrast.hi));\n\
      if (!(contrast.hi > contrast.lo)) {\n\
        contrast.lo = min;\n\
        contrast.hi = max;\n\
      }\n\
      this.rangeSelect.value = contrast.preset;\n\
      this.blackInput.value = String(Math.round((contrast.lo - min) / (max - min) * 1000));\n\
      this.whiteInput.value = String(Math.round((contrast.hi - min) / (max - min) * 1000));\n\
      this.invertInput.checked = contrast.invert;\n\
      const review = this.currentReview();\n\
      this.directionSelect.value = review.growth_direction;\n\
      this.populateClassifications();\n\
      const frames = roi.sampling.frame_indices;\n\
      const lastDistance = (decoded.cols - 1) * roi.step_px;\n\
      for (const [input, name] of [[this.startFrame, \'Start frame\'], [this.endFrame, \'End frame\']]) {\n\
        const label = this.frameLabel(name, roi);\n\
        input.labels[0].firstElementChild.textContent = label;\n\
        input.setAttribute(\'aria-label\', label);\n\
        input.min = String(frames[0]);\n\
        input.max = String(frames[frames.length - 1]);\n\
      }\n\
      this.startDistance.max = String(lastDistance);\n\
      this.endDistance.max = String(lastDistance);\n\
      this.resetEndpointFields();\n\
      this.renderRoiList();\n\
      this.renderProvenance();\n\
      this.renderProjectionGeometry();\n\
      this.renderDecisionState();\n\
      this.updateEditControls();\n\
      this.updateContrast();\n\
      this.draftFromInputs();\n\
      this.renderProjectionReadout();\n\
      this.renderKymoReadout();\n\
      this.updateKymoNotice();\n\
      this.renderTable();\n\
      this.drawProjection();\n\
      this.drawKymograph();\n\
    }\n\
\n\
    populateClassifications() {\n\
      const previous = this.classSelect?.value || \'unclassified\';\n\
      if (!this.classSelect) return;\n\
      this.classSelect.replaceChildren();\n\
      const directionKnown = this.currentReview().growth_direction !== \'unknown\';\n\
      let allowed = [\'unclassified\'];\n\
      if (directionKnown) {\n\
        if (this.doc.observation.marker_mode === \'comet\') {\n\
          allowed = [\'unclassified\', \'growth\'];\n\
        } else if (\n\
          this.doc.observation.marker_mode === \'lattice\' ||\n\
          this.doc.observation.marker_mode === \'labelled_tip\'\n\
        ) {\n\
          allowed = [\'unclassified\', \'growth\', \'pause\', \'shrink\'];\n\
        }\n\
      }\n\
      for (const value of allowed) {\n\
        this.classSelect.appendChild(\n\
          makeOption(value, CLASSIFICATION_LABELS[value], value === previous),\n\
        );\n\
      }\n\
      if (!allowed.includes(previous)) this.classSelect.value = \'unclassified\';\n\
      this.classSelect.disabled = !directionKnown;\n\
      this.classSelect.title = directionKnown\n\
        ? \'Reviewer classification\'\n\
        : \'Set growth direction before assigning a biological phase.\';\n\
      if (this.classHint) {\n\
        this.classHint.hidden = directionKnown;\n\
        this.classHint.textContent = directionKnown\n\
          ? \'\'\n\
          : \'Set a growth direction to choose a phase.\';\n\
      }\n\
    }\n\
\n\
    distanceUnit(roi) {\n\
      return roi.axes ? roi.axes.distance.unit : (this.v.spatial ? \'µm\' : \'px\');\n\
    }\n\
\n\
    timeUnit(roi) {\n\
      return roi.axes ? roi.axes.time.unit : (this.v.temporal ? \'s\' : \'frame\');\n\
    }\n\
\n\
    showsPartOfMovie(roi) {\n\
      // The sampling indices and the source-frame map are strictly increasing.\n\
      // Matching the original movie\'s frame count therefore covers every frame.\n\
      return roi.sampling.frame_indices.length < this.doc.source.source_n_frames;\n\
    }\n\
\n\
    frameLabel(label, roi) {\n\
      return label + (this.showsPartOfMovie(roi) ? \' (of the frames shown)\' : \'\');\n\
    }\n\
\n\
    axisValues(roi) {\n\
      const frame = roi.sampling.frame_indices.slice();\n\
      const distancePx = Array.from(\n\
        { length: roi.sampling.shape[1] },\n\
        (_, index) => index * roi.step_px,\n\
      );\n\
      const timeS = this.v.temporal\n\
        ? frame.map((value) => value * this.doc.source.frame_interval_s)\n\
        : null;\n\
      const distanceUm = this.v.spatial\n\
        ? distancePx.map((value) => value * this.doc.source.pixel_size_um)\n\
        : null;\n\
      const timeDisplay = roi.axes\n\
        ? roi.axes.time.values\n\
        : (timeS || frame);\n\
      const distanceDisplay = roi.axes\n\
        ? roi.axes.distance.values\n\
        : (distanceUm || distancePx);\n\
      return { frame, distancePx, timeS, distanceUm, timeDisplay, distanceDisplay };\n\
    }\n\
\n\
    // The open line\'s box plus a margin, widened to the canvas\'s shape and\n\
    // kept inside the movie, in pixel-edge coordinates (pixel c spans c to\n\
    // c + 1). The margin is a sixth of the box\'s longer side, at least 24 px\n\
    // and the band\'s width; the zoom stops at 4 screen pixels per pixel.\n\
    lineView(width, height) {\n\
      const source = this.doc.source;\n\
      const roi = this.currentRoi();\n\
      const ys = roi.vertices_yx.map((p) => p[0]);\n\
      const xs = roi.vertices_yx.map((p) => p[1]);\n\
      let x = Math.min(...xs);\n\
      let y = Math.min(...ys);\n\
      let w = Math.max(...xs) - x + 1;\n\
      let h = Math.max(...ys) - y + 1;\n\
      const margin = Math.max(24, Math.max(w, h) / 6, roi.width_px || 0);\n\
      x -= margin;\n\
      y -= margin;\n\
      w += 2 * margin;\n\
      h += 2 * margin;\n\
      const aspect = width / height;\n\
      const grow = (size, want) => Math.max(size, want);\n\
      const w2 = Math.min(source.width_px, grow(w, Math.max(h * aspect, width / 4)));\n\
      const h2 = Math.min(source.height_px, grow(h, Math.max(w2 / aspect, height / 4)));\n\
      x = Math.min(Math.max(x - (w2 - w) / 2, 0), source.width_px - w2);\n\
      y = Math.min(Math.max(y - (h2 - h) / 2, 0), source.height_px - h2);\n\
      return { x, y, w: w2, h: h2 };\n\
    }\n\
\n\
    // Fill as much of a side column as the recorded crop allows. Keep\n\
    // square source pixels, the entire sampling line and a little context.\n\
    // The rest of the source movie is only available as a still projection.\n\
    movieColumnView(width, height, bounds) {\n\
      const { vertices_yx, width_px } = this.currentRoi();\n\
      const xs = vertices_yx.map((p) => p[1]);\n\
      const ys = vertices_yx.map((p) => p[0]);\n\
      const margin = Math.max(4, width_px / 2 + 2);\n\
      const left = Math.max(bounds.x, Math.min(...xs) - margin);\n\
      const right = Math.min(bounds.x + bounds.w, Math.max(...xs) + 1 + margin);\n\
      const top = Math.max(bounds.y, Math.min(...ys) - margin);\n\
      const bottom = Math.min(bounds.y + bounds.h, Math.max(...ys) + 1 + margin);\n\
      const cover = Math.max(width / bounds.w, height / bounds.h);\n\
      const scale = Math.min(cover, width / (right - left), height / (bottom - top));\n\
      const w = Math.min(bounds.w, width / scale);\n\
      const h = Math.min(bounds.h, height / scale);\n\
      const x = Math.max(bounds.x, Math.min((left + right - w) / 2, bounds.x + bounds.w - w));\n\
      const y = Math.max(bounds.y, Math.min((top + bottom - h) / 2, bounds.y + bounds.h - h));\n\
      return { x, y, w, h };\n\
    }\n\
\n\
    drawProjection() {\n\
      if (!this.projectionCanvas) return;\n\
      const { ctx, width, height, dpr } = canvasSize(this.projectionCanvas);\n\
      const source = this.doc.source;\n\
      ctx.fillStyle = MATTE;\n\
      ctx.fillRect(0, 0, width, height);\n\
      const movie = this.currentDecoded().movie;\n\
      const row = !this.pictureExport ? this.movieRow() : null;\n\
      const clip = row !== null ? movie : null;\n\
      const frame = clip ? this.sourceFrameForRow(row) : null;\n\
      const strideNote = this.tool === \'pick\' && !this.pictureExport && movie?.stride > 1;\n\
      this.movieFrameLabel.hidden = frame === null;\n\
      this.movieStrideLabel.hidden = !strideNote;\n\
      this.movieCaption.hidden = frame === null && !strideNote;\n\
      if (frame !== null) {\n\
        this.movieFrameLabel.textContent = \'Frame \' + frame + this.movieTimeLabel(row);\n\
      }\n\
      if (strideNote) this.movieStrideLabel.textContent = movie.count + \' frames shown\';\n\
      this.projectionCanvas.setAttribute(\'aria-label\', frame === null\n\
        ? \'Source movie projection and selected sampling ROI\'\n\
        : \'Source movie frame \' + frame + \' and selected sampling ROI\');\n\
      if (frame === null) delete this.projectionCanvas.dataset.movieFrame;\n\
      else this.projectionCanvas.dataset.movieFrame = String(frame);\n\
      // The part of the movie on screen, in pixel-edge coordinates. A small\n\
      // picture in a panel layout (the CSS sets --mk-zoom: line) shows the\n\
      // line\'s box and a margin: the whole movie made the line a short arrow\n\
      // on a mostly empty picture. Moving a line shows the whole movie, so a\n\
      // point can go anywhere.\n\
      const layout = getComputedStyle(this.projectionCanvas).getPropertyValue(\'--mk-zoom\').trim();\n\
      const view = clip ? (layout === \'column\' ? this.movieColumnView(width, height, clip.view) : clip.view)\n\
        : (!this.move && (layout === \'line\' || layout === \'column\')\n\
        ? this.lineView(width, height)\n\
        : { x: 0, y: 0, w: source.width_px, h: source.height_px });\n\
      this.projectionCanvas.dataset.zoom = view.w < source.width_px || view.h < source.height_px ? \'line\' : \'movie\';\n\
      const scale = Math.min(width / view.w, height / view.h);\n\
      const drawW = source.width_px * scale;\n\
      const drawH = source.height_px * scale;\n\
      const side = (width - view.w * scale) / 2;\n\
      const top = (height - view.h * scale) / 2;\n\
      this.projectionPanel.style.setProperty(\'--mk-film-side\', Math.max(0, side) + \'px\');\n\
      this.projectionPanel.style.setProperty(\'--mk-film-top\', Math.max(0, top) + \'px\');\n\
      const x0 = side - view.x * scale;\n\
      const y0 = top - view.y * scale;\n\
      ctx.imageSmoothingEnabled = true;\n\
      if (clip) {\n\
        const sx = clip.width / clip.view.w;\n\
        const sy = clip.height / clip.view.h;\n\
        ctx.drawImage(this.movieFrameImage(clip),\n\
          (view.x - clip.view.x) * sx, (view.y - clip.view.y) * sy, view.w * sx, view.h * sy,\n\
          side, top, view.w * scale, view.h * scale);\n\
      } else {\n\
        ctx.drawImage(this.projectionImage, x0, y0, drawW, drawH);\n\
      }\n\
      this.projectionPlot = { x0, y0, drawW, drawH, scale, clip: clip ? view : null };\n\
      // Source coordinates name pixel centres: the sampler interpolates with\n\
      // integer [y, x] at the centre of a pixel. The image above spans pixel\n\
      // edges, so coordinate c is drawn at (c + 0.5) pixels. Without the half\n\
      // pixel the band was drawn up and left of the pixels it sampled, and the\n\
      // readout reported 12.5 over the centre of pixel 12.\n\
      const toX = (value) => x0 + (value + 0.5) * scale;\n\
      const toY = (value) => y0 + (value + 0.5) * scale;\n\
\n\
      const roi = this.currentRoi();\n\
      const review = this.currentReview();\n\
      const move = this.move && this.move.roiIndex === this.selected ? this.move : null;\n\
      const points = this.displayedLinePoints();\n\
      if (move?.isNew && points.length < 2) {\n\
        if (points.length) {\n\
          ctx.beginPath();\n\
          ctx.arc(toX(points[0][1]), toY(points[0][0]), 6, 0, Math.PI * 2);\n\
          ctx.fillStyle = OVERLAY_INK;\n\
          ctx.fill();\n\
        }\n\
        return;\n\
      }\n\
      const trace = (target = ctx) => {\n\
        target.beginPath();\n\
        points.forEach((point, index) => {\n\
          const x = toX(point[1]);\n\
          const y = toY(point[0]);\n\
          if (index === 0) target.moveTo(x, y);\n\
          else target.lineTo(x, y);\n\
        });\n\
      };\n\
      const lineInk = roi.mark_name ? \'#ffffff\' : OVERLAY_INK;\n\
\n\
      // Every other line faint, with its letter at its start, so a reader sees\n\
      // where each kymograph lies relative to this one. Clicking one opens it\n\
      // (onProjectionClick).\n\
      this.projectionOthers = [];\n\
      // The open line\'s letter box, drawn last, is the first one others avoid.\n\
      const placed = [];\n\
      {\n\
        ctx.font = sansFont(\'bold 14px\');\n\
        const w = Math.max(22, ctx.measureText(this.lineLetter(roi.id)).width + 10);\n\
        const x = Math.min(Math.max(toX(points[0][1]), w / 2 + 1), width - w / 2 - 1);\n\
        const y = Math.min(Math.max(toY(points[0][0]), 12), height - 12);\n\
        placed.push([x - w / 2, y - 11, w, 22]);\n\
      }\n\
      ctx.save();\n\
      ctx.lineJoin = \'round\';\n\
      ctx.lineCap = \'round\';\n\
      if (move && this.lineDraftChanged()) {\n\
        // Where the line was, dashed like the other lines, under where it goes.\n\
        const was = roi.vertices_yx.map((p) => [toX(p[1]), toY(p[0])]);\n\
        ctx.beginPath();\n\
        was.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));\n\
        ctx.setLineDash([5, 4]);\n\
        ctx.strokeStyle = \'rgba(255,255,255,.8)\';\n\
        ctx.lineWidth = 1.5;\n\
        ctx.stroke();\n\
        ctx.setLineDash([]);\n\
      }\n\
      this.doc.rois.forEach((other, index) => {\n\
        if (index === this.selected) return;\n\
        const pts = other.vertices_yx.map((p) => [toX(p[1]), toY(p[0])]);\n\
        this.projectionOthers.push({ index, pts });\n\
        // Dashed over a dark rim: a white line alone vanished along the bright\n\
        // processes these paths follow. Thinner than the open path and\n\
        // without its band, so it never reads as the one being shown.\n\
        for (const [style, lineWidth, dash] of [[\'rgba(0,0,0,.7)\', 3.5, []], [\'rgba(255,255,255,.8)\', 1.5, [5, 4]]]) {\n\
          ctx.beginPath();\n\
          pts.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));\n\
          ctx.setLineDash(dash);\n\
          ctx.strokeStyle = style;\n\
          ctx.lineWidth = lineWidth;\n\
          ctx.stroke();\n\
        }\n\
        ctx.setLineDash([]);\n\
        // Each other line\'s letter at its start, as on the open one. Automatic\n\
        // lines all start at the cell-body edge, so a letter that would cover\n\
        // one already placed slides along its own line until it is clear.\n\
        const text = this.lineLetter(other.id);\n\
        ctx.font = sansFont(\'600 13px\');\n\
        const w = ctx.measureText(text).width + 8;\n\
        const boxAt = ([px, py]) => [\n\
          Math.min(Math.max(px - w / 2, 0), width - w),\n\
          Math.min(Math.max(py - 9, 0), height - 18),\n\
        ];\n\
        const clear = ([bx, by]) => placed.every((r) => bx + w + 2 <= r[0] || r[0] + r[2] + 2 <= bx ||\n\
          by + 18 + 2 <= r[1] || r[1] + r[3] + 2 <= by);\n\
        let [bx, by] = boxAt(pts[0]);\n\
        for (let i = 1, walked = 0; !clear([bx, by]) && i < pts.length && walked < 120; i++) {\n\
          const step = Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);\n\
          for (let t = 4; t <= step && !clear([bx, by]); t += 4) {\n\
            [bx, by] = boxAt([pts[i - 1][0] + (pts[i][0] - pts[i - 1][0]) * (t / step),\n\
              pts[i - 1][1] + (pts[i][1] - pts[i - 1][1]) * (t / step)]);\n\
          }\n\
          walked += step;\n\
        }\n\
        placed.push([bx, by, w, 18]);\n\
        ctx.fillStyle = \'rgba(0,0,0,.6)\';\n\
        ctx.fillRect(bx, by, w, 18);\n\
        ctx.fillStyle = CANVAS_INK_2;\n\
        ctx.textAlign = \'center\';\n\
        ctx.textBaseline = \'middle\';\n\
        ctx.fillText(text, bx + w / 2, by + 9.5);\n\
      });\n\
      ctx.restore();\n\
      this.projectionCanvas.dataset.otherPaths = String(this.projectionOthers.length);\n\
\n\
      // The two band edges mark the pixels combined across the ROI width, with\n\
      // nothing painted between them. The centreline shows the arc-length\n\
      // sampling path.\n\
      if (!roi.mark_name || move) this.drawBandEdges(ctx, trace, roi.width_px * scale, width, height, dpr);\n\
      ctx.save();\n\
      ctx.lineJoin = \'round\';\n\
      ctx.lineCap = \'round\';\n\
      trace();\n\
      ctx.strokeStyle = OVERLAY_RIM;\n\
      ctx.lineWidth = 4;\n\
      ctx.stroke();\n\
      trace();\n\
      ctx.strokeStyle = review.review_status === \'rejected\' ? \'#ff8178\' : lineInk;\n\
      ctx.lineWidth = 2;\n\
      ctx.stroke();\n\
\n\
      // The line\'s letter sits at its start and an arrowhead at its end, as in\n\
      // the reply\'s overview picture: left to right on the kymograph.\n\
      // An automatic line often ends on the image border, and the image fills\n\
      // the canvas, so the badge is kept whole inside the canvas and a dot\n\
      // marks the true start.\n\
      {\n\
        const letter = this.lineLetter(roi.id);\n\
        const startX = toX(points[0][1]);\n\
        const startY = toY(points[0][0]);\n\
        ctx.font = sansFont(\'bold 14px\');\n\
        const w = Math.max(22, ctx.measureText(letter).width + 10);\n\
        const h = 22;\n\
        const x = Math.min(Math.max(startX, w / 2 + 1), width - w / 2 - 1);\n\
        const y = Math.min(Math.max(startY, h / 2 + 1), height - h / 2 - 1);\n\
        // While the line moves, its points take the letter\'s place.\n\
        if (!move) {\n\
          ctx.fillStyle = roi.mark_name ? \'rgba(0, 0, 0, 0.66)\' : END_MARK_FILL;\n\
          ctx.strokeStyle = END_MARK_INK;\n\
          ctx.lineWidth = 1;\n\
          ctx.beginPath();\n\
          ctx.rect(x - w / 2, y - h / 2, w, h);\n\
          ctx.fill();\n\
          if (!roi.mark_name) ctx.stroke();\n\
          ctx.fillStyle = roi.mark_name ? lineInk : END_MARK_INK;\n\
          ctx.textAlign = \'center\';\n\
          ctx.textBaseline = \'middle\';\n\
          ctx.fillText(letter, x, y + .5);\n\
          ctx.textBaseline = \'alphabetic\';\n\
          if (Math.hypot(x - startX, y - startY) > 4) {\n\
            ctx.beginPath();\n\
            ctx.arc(startX, startY, 3, 0, Math.PI * 2);\n\
            ctx.fillStyle = END_MARK_INK;\n\
            ctx.fill();\n\
          }\n\
        }\n\
        // Arrowhead along the last stretch of the line, tip on its end.\n\
        const pts = points.map((p) => [toX(p[1]), toY(p[0])]);\n\
        const tip = pts[pts.length - 1];\n\
        let k = pts.length - 2;\n\
        while (k > 0 && Math.hypot(tip[0] - pts[k][0], tip[1] - pts[k][1]) < 12) k--;\n\
        const from = pts[Math.max(0, k)];\n\
        const run = Math.hypot(tip[0] - from[0], tip[1] - from[1]) || 1;\n\
        const ux = (tip[0] - from[0]) / run;\n\
        const uy = (tip[1] - from[1]) / run;\n\
        const size = 13;\n\
        for (const [style, grow] of [[OVERLAY_RIM, 2], [lineInk, 0]]) {\n\
          const sz = size + grow;\n\
          ctx.beginPath();\n\
          ctx.moveTo(tip[0] + ux * grow, tip[1] + uy * grow);\n\
          ctx.lineTo(tip[0] - ux * sz - uy * sz * .5, tip[1] - uy * sz + ux * sz * .5);\n\
          ctx.lineTo(tip[0] - ux * sz + uy * sz * .5, tip[1] - uy * sz - ux * sz * .5);\n\
          ctx.closePath();\n\
          ctx.fillStyle = style;\n\
          ctx.fill();\n\
        }\n\
        this.projectionArrows = [{ x: tip[0], y: tip[1], ux, uy }];\n\
        this.projectionCanvas.dataset.arrowheads = \'1\';\n\
        this.projectionCanvas.dataset.letter = letter;\n\
      }\n\
\n\
      // The moving line\'s points: a ring on each, the chosen one filled.\n\
      if (move) {\n\
        move.pts.forEach((p, i) => {\n\
          const x = toX(p[1]);\n\
          const y = toY(p[0]);\n\
          ctx.beginPath();\n\
          ctx.arc(x, y, 6, 0, Math.PI * 2);\n\
          ctx.fillStyle = i === move.active ? OVERLAY_INK : \'rgba(0,0,0,.35)\';\n\
          ctx.fill();\n\
          ctx.lineWidth = 4;\n\
          ctx.strokeStyle = OVERLAY_RIM;\n\
          ctx.stroke();\n\
          ctx.lineWidth = 2;\n\
          ctx.strokeStyle = OVERLAY_INK;\n\
          ctx.stroke();\n\
        });\n\
      }\n\
\n\
      if (this.projectionCursor) {\n\
        ctx.strokeStyle = \'#ffffff\';\n\
        ctx.lineWidth = 1;\n\
        ctx.beginPath();\n\
        ctx.arc(\n\
          toX(this.projectionCursor.x),\n\
          toY(this.projectionCursor.y),\n\
          4,\n\
          0,\n\
          Math.PI * 2,\n\
        );\n\
        ctx.stroke();\n\
      }\n\
      ctx.restore();\n\
    }\n\
\n\
    // The band\'s two edges, each 1 px of white over a dark rim, built by the\n\
    // canvas stroker so a bent ROI gets true parallel curves. On a scratch\n\
    // layer: a stroke as wide as the band, hollowed by a narrower one, gives\n\
    // the white pair; the rim is drawn behind it and hollowed the same way.\n\
    // The narrower strokes are skipped once they would be zero wide, because\n\
    // a lineWidth of 0 is ignored and would leave the wider width in force.\n\
    drawBandEdges(ctx, trace, bandWidth, width, height, dpr) {\n\
      const layer = this.bandLayer || (this.bandLayer = document.createElement(\'canvas\'));\n\
      const pixelWidth = Math.round(width * dpr);\n\
      const pixelHeight = Math.round(height * dpr);\n\
      if (layer.width !== pixelWidth || layer.height !== pixelHeight) {\n\
        layer.width = pixelWidth;\n\
        layer.height = pixelHeight;\n\
      }\n\
      const g = layer.getContext(\'2d\');\n\
      g.setTransform(1, 0, 0, 1, 0, 0);\n\
      g.globalCompositeOperation = \'source-over\';\n\
      g.clearRect(0, 0, pixelWidth, pixelHeight);\n\
      g.setTransform(dpr, 0, 0, dpr, 0, 0);\n\
      g.lineJoin = \'round\';\n\
      g.lineCap = \'butt\';\n\
      const stroke = (lineWidth, style, mode) => {\n\
        if (!(lineWidth > 0)) return;\n\
        g.globalCompositeOperation = mode;\n\
        trace(g);\n\
        g.strokeStyle = style;\n\
        g.lineWidth = lineWidth;\n\
        g.stroke();\n\
      };\n\
      stroke(bandWidth + 1, OVERLAY_INK, \'source-over\');\n\
      stroke(bandWidth - 1, \'#000\', \'destination-out\');\n\
      stroke(bandWidth + 4, OVERLAY_RIM, \'destination-over\');\n\
      stroke(bandWidth - 4, \'#000\', \'destination-out\');\n\
      g.globalCompositeOperation = \'source-over\';\n\
      ctx.drawImage(layer, 0, 0, width, height);\n\
    }\n\
\n\
    onProjectionPointer(event) {\n\
      if (!this.projectionPlot) return;\n\
      const move = this.move;\n\
      if (move && move.dragging >= 0 && move.pointerId === event.pointerId) {\n\
        if (move.dragOrigin) {\n\
          if (Math.hypot(event.clientX - move.dragOrigin.x, event.clientY - move.dragOrigin.y) < 3) return;\n\
          move.dragOrigin = null;\n\
        }\n\
        const pt = this.moveSourcePoint(event);\n\
        if (move.firstDragPoint) {\n\
          if (pt[0] === move.pts[0][0] && pt[1] === move.pts[0][1]) return;\n\
          move.firstDragPoint = false;\n\
          move.active = move.dragging = 1;\n\
        }\n\
        move.pts[move.dragging] = pt;\n\
        this.renderMoveBox();\n\
        this.drawProjection();\n\
        return;\n\
      }\n\
      const rect = this.projectionCanvas.getBoundingClientRect();\n\
      const xCanvas = event.clientX - rect.left;\n\
      const yCanvas = event.clientY - rect.top;\n\
      const { x0, y0, scale, clip } = this.projectionPlot;\n\
      // Inverse of toX/toY in drawProjection: pixel centres are integers, and\n\
      // the image covers -0.5 to size - 0.5.\n\
      const x = (xCanvas - x0) / scale - 0.5;\n\
      const y = (yCanvas - y0) / scale - 0.5;\n\
      const { x: left, y: top, w: width, h: height } = clip ??\n\
        { x: 0, y: 0, w: this.doc.source.width_px, h: this.doc.source.height_px };\n\
      if (x < left - 0.5 || y < top - 0.5 || x > left + width - 0.5 || y > top + height - 0.5) {\n\
        this.projectionCursor = null;\n\
      } else {\n\
        this.projectionCursor = { x, y };\n\
      }\n\
      this.renderProjectionReadout();\n\
      this.drawProjection();\n\
    }\n\
\n\
    renderProjectionReadout() {\n\
      if (!this.projectionCursor) {\n\
        this.projectionReadout.textContent = \'\';\n\
        return;\n\
      }\n\
      this.projectionReadout.replaceChildren(\n\
        el(\'span\', { text: \'movie x \' + this.projectionCursor.x.toFixed(1) + \', y \' + this.projectionCursor.y.toFixed(1) + \' px\' }),\n\
      );\n\
    }\n\
\n\
    applyRangePreset() {\n\
      this.markKymoRead();\n\
      const contrast = this.contrast[this.selected];\n\
      if (!contrast || contrast.min === undefined) return;\n\
      const preset = this.rangeSelect.value;\n\
      contrast.preset = preset;\n\
      if (preset === \'percentile\') {\n\
        contrast.lo = contrast.percentileLo;\n\
        contrast.hi = contrast.percentileHi;\n\
      } else if (preset === \'record\') {\n\
        contrast.lo = contrast.recordLo;\n\
        contrast.hi = contrast.recordHi;\n\
      } else if (preset === \'full\') {\n\
        contrast.lo = contrast.min;\n\
        contrast.hi = contrast.max;\n\
      } else {\n\
        return;\n\
      }\n\
      if (!(contrast.hi > contrast.lo)) {\n\
        contrast.lo = contrast.min;\n\
        contrast.hi = contrast.max;\n\
      }\n\
      const span = contrast.max - contrast.min;\n\
      this.blackInput.value = String(Math.round((contrast.lo - contrast.min) / span * 1000));\n\
      this.whiteInput.value = String(Math.round((contrast.hi - contrast.min) / span * 1000));\n\
      this.updateContrast();\n\
    }\n\
\n\
    updateContrast(fromUser) {\n\
      if (fromUser) this.markKymoRead();\n\
      const contrast = this.contrast[this.selected];\n\
      if (!contrast || contrast.min === undefined) return;\n\
      if (fromUser && document.activeElement !== this.invertInput) {\n\
        contrast.preset = \'custom\';\n\
        this.rangeSelect.value = \'custom\';\n\
      }\n\
      let loNorm = Number(this.blackInput.value) / 1000;\n\
      let hiNorm = Number(this.whiteInput.value) / 1000;\n\
      if (loNorm >= hiNorm) {\n\
        if (document.activeElement === this.blackInput) {\n\
          loNorm = Math.max(0, hiNorm - .001);\n\
          this.blackInput.value = String(Math.round(loNorm * 1000));\n\
        } else {\n\
          hiNorm = Math.min(1, loNorm + .001);\n\
          this.whiteInput.value = String(Math.round(hiNorm * 1000));\n\
        }\n\
      }\n\
      contrast.lo = contrast.min + (contrast.max - contrast.min) * loNorm;\n\
      contrast.hi = contrast.min + (contrast.max - contrast.min) * hiNorm;\n\
      contrast.invert = this.invertInput.checked;\n\
      // Three significant figures: a display setting, not a measurement, and\n\
      // 22.221 carried two digits nobody can see on the image.\n\
      this.blackValue.textContent = fmtSig(contrast.lo, 3);\n\
      this.whiteValue.textContent = fmtSig(contrast.hi, 3);\n\
      this.blackInput.setAttribute(\'aria-valuetext\', this.blackValue.textContent);\n\
      this.whiteInput.setAttribute(\'aria-valuetext\', this.whiteValue.textContent);\n\
      this.drawKymograph();\n\
    }\n\
\n\
    makeIntensityCanvas() {\n\
      const decoded = this.currentDecoded();\n\
      const contrast = this.contrast[this.selected];\n\
      const cached = this.intensityCanvases[this.selected];\n\
      if (cached && cached.lo === contrast.lo && cached.hi === contrast.hi &&\n\
          cached.invert === contrast.invert) {\n\
        return cached.canvas;\n\
      }\n\
      const buffer = document.createElement(\'canvas\');\n\
      buffer.width = decoded.cols;\n\
      buffer.height = decoded.rows;\n\
      const context = buffer.getContext(\'2d\', { alpha: false });\n\
      const image = context.createImageData(decoded.cols, decoded.rows);\n\
      const span = contrast.hi - contrast.lo;\n\
      for (let i = 0; i < decoded.intensity.length; i++) {\n\
        let value = (decoded.intensity[i] - contrast.lo) / span;\n\
        value = Math.max(0, Math.min(1, value));\n\
        if (contrast.invert) value = 1 - value;\n\
        const byte = Math.round(value * 255);\n\
        const at = i * 4;\n\
        image.data[at] = byte;\n\
        image.data[at + 1] = byte;\n\
        image.data[at + 2] = byte;\n\
        image.data[at + 3] = 255;\n\
      }\n\
      context.putImageData(image, 0, 0);\n\
      this.intensityCanvases[this.selected] = {\n\
        lo: contrast.lo,\n\
        hi: contrast.hi,\n\
        invert: contrast.invert,\n\
        canvas: buffer,\n\
      };\n\
      return buffer;\n\
    }\n\
\n\
    hasTimeAxis() {\n\
      const decoded = this.currentDecoded();\n\
      return !!decoded && decoded.rows > 1;\n\
    }\n\
\n\
    // Table order is the reviewer\'s index, so marks and rows carry the same\n\
    // number even when several ROIs contributed measurements.\n\
    savedMarks() {\n\
      const roiId = this.currentRoi().id;\n\
      return (this.measurementPresentationState().renderedByRoi.get(roiId) || [])\n\
        .map(({ measurement, index }) => ({ measurement, number: index + 1 }));\n\
    }\n\
\n\
    // Keep the presentation bounded without hiding work created in this\n\
    // browser session. Original records fill the remaining slots in document\n\
    // order; if a session itself exceeds the cap, its newest authored rows win.\n\
    measurementPresentationState() {\n\
      const cached = this.measurementPresentation;\n\
      if (cached && cached.source === this.measurements &&\n\
          cached.length === this.measurements.length) return cached;\n\
\n\
      const small = this.measurements.length <= MAX_RENDERED_MEASUREMENTS;\n\
      const authored = [];\n\
      let authoredCount = 0;\n\
      const originals = [];\n\
      const all = small ? [] : null;\n\
      const roiCounts = new Map();\n\
      const phasedByRoi = new Map();\n\
      let recomputed = 0;\n\
      let unclassified = 0;\n\
      for (let index = 0; index < this.measurements.length; index++) {\n\
        const measurement = this.measurements[index];\n\
        const isBrowserCreated = measurement.browserCreated === true;\n\
        const roiId = measurement.roi_id;\n\
        roiCounts.set(roiId, (roiCounts.get(roiId) || 0) + 1);\n\
        if (measurement.authoritative) recomputed++;\n\
        if (measurement.classification === \'unclassified\') {\n\
          unclassified++;\n\
        } else {\n\
          phasedByRoi.set(\n\
            roiId,\n\
            (phasedByRoi.get(roiId) || 0) + 1,\n\
          );\n\
        }\n\
        const needsEntry = small || isBrowserCreated ||\n\
          originals.length < MAX_RENDERED_MEASUREMENTS;\n\
        const entry = needsEntry ? { measurement, index, roiId } : null;\n\
        if (all) all.push(entry);\n\
        if (isBrowserCreated) {\n\
          const slot = authoredCount % MAX_RENDERED_MEASUREMENTS;\n\
          if (authored.length < MAX_RENDERED_MEASUREMENTS) {\n\
            authored.push(entry);\n\
          } else {\n\
            authored[slot] = entry;\n\
          }\n\
          authoredCount++;\n\
        } else if (originals.length < MAX_RENDERED_MEASUREMENTS) {\n\
          originals.push(entry);\n\
        }\n\
      }\n\
      let rendered = all;\n\
      if (!small) {\n\
        const start = authoredCount > MAX_RENDERED_MEASUREMENTS\n\
          ? authoredCount % MAX_RENDERED_MEASUREMENTS\n\
          : 0;\n\
        const pinned = start ? authored.slice(start).concat(authored.slice(0, start)) : authored;\n\
        const originalBudget = MAX_RENDERED_MEASUREMENTS - pinned.length;\n\
        rendered = originals.slice(0, originalBudget).concat(pinned);\n\
      }\n\
      const renderedByRoi = new Map();\n\
      for (const entry of rendered) {\n\
        let entries = renderedByRoi.get(entry.roiId);\n\
        if (!entries) {\n\
          entries = [];\n\
          renderedByRoi.set(entry.roiId, entries);\n\
        }\n\
        entries.push(entry);\n\
      }\n\
      this.measurementPresentation = {\n\
        source: this.measurements,\n\
        length: this.measurements.length,\n\
        rendered,\n\
        renderedByRoi,\n\
        roiCounts,\n\
        phasedByRoi,\n\
        recomputed,\n\
        unclassified,\n\
      };\n\
      return this.measurementPresentation;\n\
    }\n\
\n\
    invalidateMeasurementPresentation() {\n\
      this.measurementPresentation = null;\n\
    }\n\
\n\
    renderedMeasurements() {\n\
      return this.measurementPresentationState().rendered;\n\
    }\n\
\n\
    // A measurement\'s endpoints are expressed in its own ROI\'s distance and\n\
    // frame axes, so only this ROI\'s segments can be drawn here. The rest are\n\
    // still in the table and still in the export; the counts below let the\n\
    // canvas and the table say so out loud, because a table with rows over an\n\
    // unmarked image reads as a viewer that lost the marks.\n\
    markScope() {\n\
      const roiId = this.currentRoi().id;\n\
      const presentation = this.measurementPresentationState();\n\
      const shown = presentation.roiCounts.get(roiId) || 0;\n\
      const renderedShown = presentation.renderedByRoi.get(roiId)?.length || 0;\n\
      const rendered = presentation.rendered;\n\
      const renderedTotal = rendered.length;\n\
      return {\n\
        shown,\n\
        renderedShown,\n\
        renderedTotal,\n\
        elsewhere: this.measurements.length - shown,\n\
        hidden: this.measurements.length - renderedTotal,\n\
      };\n\
    }\n\
\n\
    roiLabel(roiId) {\n\
      const roi = this.doc.rois.find((value) => value.id === roiId);\n\
      return roi ? this.lineName(roi.id) : String(roiId);\n\
    }\n\
\n\
    markScopeSentence() {\n\
      const { shown, renderedShown, renderedTotal, elsewhere, hidden } = this.markScope();\n\
      if (!this.measurements.length) return \'\';\n\
      const roiId = this.currentRoi().id;\n\
      const label = this.lineName(this.currentRoi().id);\n\
      const noun = this.pictureExport ? \'segment\' : \'streak\';\n\
      const count = (value) => value.toLocaleString() + \' \' + noun + (value === 1 ? \'\' : \'s\');\n\
      if (hidden) {\n\
        return \'Rendering a bounded set of \' + count(renderedTotal) + \' of \' +\n\
          count(this.measurements.length) + \', including newly added \' + noun + \'s; exports retain all. \' +\n\
          count(renderedShown) + \' of \' + count(shown) + \' on \' + label +\n\
          \' are drawn in this bounded presentation.\';\n\
      }\n\
      if (!elsewhere) return \'Showing all \' + count(shown) + \' on \' + label + \'.\';\n\
      // Naming the ROI that holds them is the point: the reviewer needs to know\n\
      // where to go, not just that something is missing from this plot.\n\
      const others = new Set();\n\
      for (const measurement of this.measurements) {\n\
        if (measurement.roi_id !== roiId) others.add(measurement.roi_id);\n\
      }\n\
      const where = others.size === 1\n\
        ? this.roiLabel([...others][0])\n\
        : others.size + \' other ROIs\';\n\
      const here = shown === 0\n\
        ? \'No \' + noun + \' is marked on \' + label + \'.\'\n\
        : \'Showing \' + count(shown) + \' on \' + label + \'.\';\n\
      return here + \' \' + count(elsewhere) + (elsewhere === 1 ? \' is\' : \' are\') +\n\
        \' measured on \' + where + \' and cannot be drawn here; the table marks \' +\n\
        (elsewhere === 1 ? \'it\' : \'them\') + \' not shown.\';\n\
    }\n\
\n\
    drawKymograph() {\n\
      if (!this.kymoCanvas || !this.currentDecoded()) return;\n\
      const decoded = this.currentDecoded();\n\
      const roi = this.currentRoi();\n\
      const degenerate = !this.hasTimeAxis();\n\
      this.updateKymoLabel();\n\
      if (degenerate) {\n\
        this.drawNoTimeAxis();\n\
        this.renderMovieCursor();\n\
        return;\n\
      }\n\
      this.kymoCanvas.style.height = \'\';\n\
      const { ctx, width, height } = canvasSize(this.kymoCanvas);\n\
      // Margins hold 13px tick labels and the two axis titles.\n\
      const left = 68;\n\
      const right = 16;\n\
      const top = 16;\n\
      const bottom = 48;\n\
      const availW = Math.max(1, width - left - right);\n\
      const availH = Math.max(1, height - top - bottom);\n\
      ctx.fillStyle = MATTE;\n\
      ctx.fillRect(0, 0, width, height);\n\
\n\
      let plotW = availW;\n\
      let plotH = availH;\n\
      let plotLeft = left;\n\
      let plotTop = top;\n\
      // Sample spacing on screen. canvasPoint, dataPoint and the axis ticks put\n\
      // row 0 on the top edge and the last row on the bottom edge, so samples\n\
      // are (rows - 1) intervals apart, not rows.\n\
      const view = this.viewSpan();\n\
      const spanCols = Math.max(1, view.hi - view.lo);\n\
      const spanRows = Math.max(1, decoded.rows - 1);\n\
      if (this.aspect === \'square\') {\n\
        const scale = Math.min(availW / spanCols, availH / spanRows);\n\
        plotW = Math.max(1, spanCols * scale);\n\
        plotH = Math.max(1, spanRows * scale);\n\
        plotLeft = left + (availW - plotW) / 2;\n\
        plotTop = top + (availH - plotH) / 2;\n\
      }\n\
      this.kymoPlot = { left: plotLeft, top: plotTop, plotW, plotH };\n\
      const image = this.makeIntensityCanvas();\n\
      const cellW = plotW / spanCols;\n\
      const cellH = plotH / spanRows;\n\
      // Centre each raster cell on its sample coordinate so the pointer readout and\n\
      // recorded endpoints agree with the image. Clip the outer half-cells.\n\
      ctx.save();\n\
      ctx.beginPath();\n\
      ctx.rect(plotLeft, plotTop, plotW, plotH);\n\
      ctx.clip();\n\
      ctx.imageSmoothingEnabled = false;\n\
      ctx.drawImage(\n\
        image, view.lo, 0, view.hi - view.lo + 1, decoded.rows,\n\
        plotLeft - cellW / 2, plotTop - cellH / 2, plotW + cellW, plotH + cellH,\n\
      );\n\
      ctx.restore();\n\
      this.kymoCanvas.dataset.columns = view.lo + \'-\' + view.hi + \' of \' + decoded.cols;\n\
      this.renderScaleReadout(cellW, cellH);\n\
\n\
      ctx.strokeStyle = CANVAS_RULE;\n\
      ctx.lineWidth = 1;\n\
      ctx.strokeRect(plotLeft + .5, plotTop + .5, plotW - 1, plotH - 1);\n\
      ctx.fillStyle = CANVAS_INK;\n\
      ctx.font = sansFont(\'13px\');\n\
      ctx.textAlign = \'center\';\n\
      ctx.fillText(\n\
        \'distance from the line\\u2019s start (\' + this.distanceUnit(roi) + \')\',\n\
        left + availW / 2,\n\
        height - 9,\n\
      );\n\
      ctx.save();\n\
      const partialMovie = this.showsPartOfMovie(roi);\n\
      ctx.translate(17, partialMovie ? height / 2 : top + availH / 2);\n\
      ctx.rotate(-Math.PI / 2);\n\
      const timeTitle = partialMovie ? \'time since the first frame shown\' : \'time\';\n\
      ctx.fillText(timeTitle + \' (\' + this.timeUnit(roi) + \', downward)\', 0, 0);\n\
      ctx.restore();\n\
\n\
      const axes = this.axisValues(roi);\n\
      this.drawAxisTicks(ctx, axes, CANVAS_INK_2);\n\
      this.drawMarks(ctx);\n\
\n\
      const cursorPoint = this.canvasPoint(this.cursor);\n\
      ctx.strokeStyle = \'rgba(255,255,255,.8)\';\n\
      ctx.lineWidth = 1;\n\
      ctx.beginPath();\n\
      ctx.moveTo(cursorPoint.x - 5, cursorPoint.y);\n\
      ctx.lineTo(cursorPoint.x + 5, cursorPoint.y);\n\
      ctx.moveTo(cursorPoint.x, cursorPoint.y - 5);\n\
      ctx.lineTo(cursorPoint.x, cursorPoint.y + 5);\n\
      ctx.stroke();\n\
      this.renderMovieCursor();\n\
      if (!this.pictureExport) this.placeInset();\n\
    }\n\
\n\
    // The movie inset sits in the corner of the plot that covers the fewest\n\
    // streaks (top right first on a tie; never bottom right, where host\n\
    // notices sit). Its place goes to CSS as custom properties, so the\n\
    // beside and enlarged arrangements, which set their own edges, win.\n\
    placeInset() {\n\
      const panel = this.projectionPanel;\n\
      const plot = this.kymoPlot;\n\
      if (!panel || !plot || !this.projectionCanvas) return;\n\
      if (getComputedStyle(this.projectionCanvas).getPropertyValue(\'--mk-inset\').trim() !== \'1\') return;\n\
      const box = panel.getBoundingClientRect();\n\
      const canvas = this.kymoCanvas.getBoundingClientRect();\n\
      const gap = 8;\n\
      const w = box.width + gap;\n\
      const h = box.height + gap;\n\
      const corners = [\n\
        [\'tr\', plot.left + plot.plotW - w, plot.top],\n\
        [\'tl\', plot.left, plot.top],\n\
        [\'bl\', plot.left, plot.top + plot.plotH - h],\n\
      ];\n\
      const segments = this.autoSegmentsFor(this.currentRoi().id).filter((segment) => this.autoCounts(segment));\n\
      const draft = this.activeDraft();\n\
      const marks = this.savedMarks().map(({ measurement }) => measurement);\n\
      const lines = [...segments, ...marks, ...(draft ? [draft] : [])]\n\
        .map((streak) => [this.canvasPoint(streak.start), this.canvasPoint(streak.end)]);\n\
      const right = plot.left + plot.plotW - w;\n\
      const bottom = plot.top + plot.plotH - h;\n\
      for (let y = plot.top + 20; y < bottom; y += 20) {\n\
        corners.push([\'tr\', right, y], [\'tl\', plot.left, y]);\n\
      }\n\
      let best = corners[0];\n\
      let bestCost = Infinity;\n\
      for (const corner of corners) {\n\
        const [, x, y] = corner;\n\
        if (canvas.left + x >= innerWidth - 360 && canvas.top + y + gap >= innerHeight - 110) continue;\n\
        // A covered rate label costs most; then each covered stretch of a streak.\n\
        let cost = 0;\n\
        for (const label of this.labelBoxes || []) {\n\
          if (label.x < x + w && label.x + label.w > x && label.y < y + h && label.y + label.h > y) cost += 30;\n\
        }\n\
        for (const [a, b] of lines) {\n\
          for (let i = 0; i <= 24; i++) {\n\
            const px = a.x + (b.x - a.x) * i / 24;\n\
            const py = a.y + (b.y - a.y) * i / 24;\n\
            if (px >= x && px <= x + w && py >= y && py <= y + h) cost++;\n\
          }\n\
        }\n\
        if (cost < bestCost) { bestCost = cost; best = corner; }\n\
        if (!cost) break;\n\
      }\n\
      const [key, x, y] = best;\n\
      panel.dataset.corner = key;\n\
      panel.dataset.streakOverlap = String(bestCost);\n\
      panel.style.setProperty(\'--mk-inset-top\', Math.round(y + gap) + \'px\');\n\
      if (key === \'tr\') {\n\
        panel.style.setProperty(\'--mk-inset-right\', Math.round(canvas.width - (x + w)) + \'px\');\n\
        panel.style.setProperty(\'--mk-inset-left\', \'auto\');\n\
      } else {\n\
        panel.style.setProperty(\'--mk-inset-right\', \'auto\');\n\
        panel.style.setProperty(\'--mk-inset-left\', Math.round(x + gap) + \'px\');\n\
      }\n\
    }\n\
\n\
    // Said under the image, where the eye is: the default stretches the grid to\n\
    // the panel, and a stretched grid draws every slope at the wrong angle.\n\
    renderScaleReadout(perSample, perFrame) {\n\
      if (!this.scaleReadout) return;\n\
      const stretch = perFrame / perSample;\n\
      const square = Math.abs(stretch - 1) < .02;\n\
      this.scaleReadout.dataset.stretched = String(!square);\n\
      if (square) {\n\
        this.scaleReadout.textContent = \'Square pixels: on-screen angles are true.\';\n\
        return;\n\
      }\n\
      const factor = stretch > 1 ? stretch : 1 / stretch;\n\
      this.scaleReadout.replaceChildren(\n\
        el(\'strong\', {\n\
          text: (stretch > 1 ? \'Stretched \' : \'Compressed \') + fmt(factor, 1) + \'× vertically.\',\n\
        }),\n\
        document.createTextNode(\' Choose Square pixels for true angles.\'),\n\
      );\n\
    }\n\
\n\
    // One loaded frame has no time axis. A full-height smear of a single\n\
    // intensity row would look like a kymograph that could be measured, so\n\
    // the strip is drawn alone with the reason under it, wrapped to the\n\
    // canvas width, and the canvas is as tall as that text needs.\n\
    drawNoTimeAxis() {\n\
      const decoded = this.currentDecoded();\n\
      const canvas = this.kymoCanvas;\n\
      const left = 16;\n\
      const top = 16;\n\
      const stripH = 26;\n\
      const headFont = sansFont(\'bold 14px\');\n\
      const bodyFont = sansFont(\'13px\');\n\
      const cssWidth = Math.max(120, Math.round(canvas.getBoundingClientRect().width));\n\
      const availW = Math.max(1, cssWidth - 2 * left);\n\
      const measure = canvas.getContext(\'2d\', { alpha: false });\n\
      const wrap = (text, font) => {\n\
        measure.font = font;\n\
        const lines = [];\n\
        let line = \'\';\n\
        for (const word of text.split(\' \')) {\n\
          const next = line ? line + \' \' + word : word;\n\
          if (line && measure.measureText(next).width > availW) {\n\
            lines.push(line);\n\
            line = word;\n\
          } else {\n\
            line = next;\n\
          }\n\
        }\n\
        if (line) lines.push(line);\n\
        return lines;\n\
      };\n\
      const head = wrap(\'No time axis: this movie has \' + decoded.rows + \' loaded frame.\', headFont);\n\
      const body = [\n\
        \'The strip above is the single sampled intensity row along the ROI, not a kymograph.\',\n\
        \'A kymograph needs at least two frames, so no slope, duration, or rate can be measured here.\',\n\
        \'Re-run mtrack kymograph on a time series to measure growth or shrinkage.\',\n\
      ].flatMap((text) => wrap(text, bodyFont));\n\
      const headTop = top + stripH + 26;\n\
      const bodyTop = headTop + (head.length - 1) * 20 + 22;\n\
      const needed = bodyTop + (body.length - 1) * 18 + 20;\n\
      canvas.style.height = Math.max(176, Math.ceil(needed)) + \'px\';\n\
      const { ctx, width, height } = canvasSize(canvas);\n\
      ctx.fillStyle = MATTE;\n\
      ctx.fillRect(0, 0, width, height);\n\
      this.kymoPlot = { left, top, plotW: availW, plotH: stripH };\n\
      const image = this.makeIntensityCanvas();\n\
      ctx.imageSmoothingEnabled = false;\n\
      ctx.drawImage(image, left, top, availW, stripH);\n\
      ctx.strokeStyle = CANVAS_RULE;\n\
      ctx.lineWidth = 1;\n\
      ctx.strokeRect(left + .5, top + .5, availW - 1, stripH - 1);\n\
      ctx.fillStyle = CANVAS_INK;\n\
      ctx.textAlign = \'left\';\n\
      ctx.font = headFont;\n\
      head.forEach((line, index) => ctx.fillText(line, left, headTop + index * 20));\n\
      ctx.font = bodyFont;\n\
      ctx.fillStyle = CANVAS_INK_2;\n\
      body.forEach((line, index) => ctx.fillText(line, left, bodyTop + index * 18));\n\
      this.scaleReadout.textContent = \'Single loaded frame: the vertical axis carries no time. \' +\n\
        \'1 distance sample = \' + fmt(availW / decoded.cols, 1) + \' screen px across.\';\n\
    }\n\
\n\
    drawAxisTicks(ctx, axes, muted) {\n\
      const plot = this.kymoPlot;\n\
      // Tick labels hang from the plot rect, which the square-pixel mode\n\
      // centres vertically, rather than from the bottom of the canvas.\n\
      const labelY = plot.top + plot.plotH + 17;\n\
      const view = this.viewSpan();\n\
      const distance = axes.distanceDisplay.slice(view.lo, view.hi + 1);\n\
      // Only the plot clock starts at the first row. Measurements use the\n\
      // recorded axes and the frame map back to the original movie.\n\
      const firstTime = axes.timeDisplay[0];\n\
      const time = firstTime ? axes.timeDisplay.map((value) => value - firstTime) : axes.timeDisplay;\n\
      const positionFor = (values, value, span, origin) =>\n\
        origin + (inverseMonotonic(values, value) / Math.max(1, values.length - 1)) * span;\n\
      const distanceTicks = tickValues(distance[0], distance[distance.length - 1], 5);\n\
      const timeTicks = tickValues(time[0], time[time.length - 1], 6);\n\
      const distanceDigits = this.v.spatial ? tickDigits(distanceTicks) : Math.min(1, tickDigits(distanceTicks));\n\
      const timeDigits = this.v.temporal ? Math.min(1, tickDigits(timeTicks)) : tickDigits(timeTicks);\n\
\n\
      // Faint gridlines only: the sampled intensities must stay readable.\n\
      ctx.save();\n\
      ctx.strokeStyle = \'rgba(255,255,255,.15)\';\n\
      ctx.lineWidth = 1;\n\
      ctx.beginPath();\n\
      for (const value of distanceTicks) {\n\
        const x = Math.round(positionFor(distance, value, plot.plotW, plot.left)) + .5;\n\
        ctx.moveTo(x, plot.top + 1);\n\
        ctx.lineTo(x, plot.top + plot.plotH - 1);\n\
      }\n\
      for (const value of timeTicks) {\n\
        const y = Math.round(positionFor(time, value, plot.plotH, plot.top)) + .5;\n\
        ctx.moveTo(plot.left + 1, y);\n\
        ctx.lineTo(plot.left + plot.plotW - 1, y);\n\
      }\n\
      ctx.stroke();\n\
      ctx.restore();\n\
\n\
      // The bold first and last distances own the two ends of the axis; a\n\
      // tick label that would touch either is left out.\n\
      const startText = fmt(distance[0], 1);\n\
      const endText = fmt(distance[distance.length - 1], 1);\n\
      ctx.font = sansFont(\'bold 13px\');\n\
      const startEdge = plot.left + ctx.measureText(startText).width + 8;\n\
      const endEdge = plot.left + plot.plotW - ctx.measureText(endText).width - 8;\n\
      ctx.fillStyle = muted;\n\
      ctx.strokeStyle = muted;\n\
      ctx.font = sansFont(\'13px\');\n\
      ctx.lineWidth = 1;\n\
      ctx.textAlign = \'center\';\n\
      for (const value of distanceTicks) {\n\
        const x = positionFor(distance, value, plot.plotW, plot.left);\n\
        ctx.beginPath();\n\
        ctx.moveTo(Math.round(x) + .5, plot.top + plot.plotH);\n\
        ctx.lineTo(Math.round(x) + .5, plot.top + plot.plotH + 4);\n\
        ctx.stroke();\n\
        const text = tickLabel(value, distanceDigits);\n\
        const half = ctx.measureText(text).width / 2;\n\
        if (x - half < startEdge || x + half > endEdge) continue;\n\
        ctx.fillText(text, x, labelY);\n\
      }\n\
      ctx.textAlign = \'right\';\n\
      for (const value of timeTicks) {\n\
        const y = positionFor(time, value, plot.plotH, plot.top);\n\
        ctx.beginPath();\n\
        ctx.moveTo(plot.left - 4, Math.round(y) + .5);\n\
        ctx.lineTo(plot.left, Math.round(y) + .5);\n\
        ctx.stroke();\n\
        if (y - plot.top < 18 || plot.top + plot.plotH - y < 18) continue;\n\
        ctx.fillText(tickLabel(value, timeDigits), plot.left - 7, y + 4.5);\n\
      }\n\
\n\
      // The two ends of the distance axis: the line\'s start (its letter on the\n\
      // projection) on the left, its end (the arrowhead) on the right.\n\
      ctx.fillStyle = END_MARK_INK;\n\
      ctx.font = sansFont(\'bold 13px\');\n\
      ctx.textAlign = \'left\';\n\
      ctx.fillText(startText, plot.left, labelY);\n\
      ctx.textAlign = \'right\';\n\
      ctx.fillText(endText, plot.left + plot.plotW, labelY);\n\
      ctx.fillStyle = muted;\n\
      ctx.font = sansFont(\'13px\');\n\
      ctx.textAlign = \'right\';\n\
      ctx.fillText(fmt(time[0], 1), plot.left - 7, plot.top + 10);\n\
      ctx.fillText(fmt(time[time.length - 1], 1), plot.left - 7, plot.top + plot.plotH + 4);\n\
    }\n\
\n\
    // The draft is only real once the reviewer has defined it; the placeholder\n\
    // endpoints must not put a line on the kymograph that nobody drew.\n\
    activeDraft() {\n\
      return this.endpointsAuthored ? this.draft : null;\n\
    }\n\
\n\
    // Every point the two overlay panels should try to keep off, sampled along\n\
    // each drawn segment. A bounding box would be far too pessimistic here:\n\
    // these marks are diagonal by construction, so a box around one covers most\n\
    // of the plot and every corner scores the same.\n\
    overlayObstacles(marks) {\n\
      const points = [];\n\
      const trace = (start, end) => {\n\
        const a = this.canvasPoint(start);\n\
        const b = this.canvasPoint(end);\n\
        const steps = 32;\n\
        for (let i = 0; i <= steps; i++) {\n\
          points.push({\n\
            x: a.x + (b.x - a.x) * (i / steps),\n\
            y: a.y + (b.y - a.y) * (i / steps),\n\
          });\n\
        }\n\
      };\n\
      for (const mark of marks) {\n\
        if (mark.measurement.id === this.editing) continue;\n\
        trace(mark.measurement.start, mark.measurement.end);\n\
      }\n\
      const draft = this.activeDraft();\n\
      if (draft) trace(draft.start, draft.end);\n\
      return points;\n\
    }\n\
\n\
    // Place the panel in the corner with the least mark coverage. Use `prefer` to break\n\
    // ties.\n\
    overlayRect(width, height, prefer, taken, obstacles) {\n\
      const plot = this.kymoPlot;\n\
      const inset = 6;\n\
      const right = plot.left + plot.plotW - width - inset;\n\
      const bottom = plot.top + plot.plotH - height - inset;\n\
      const corners = {\n\
        \'top-left\': { x: plot.left + inset, y: plot.top + inset },\n\
        \'top-right\': { x: right, y: plot.top + inset },\n\
        \'bottom-left\': { x: plot.left + inset, y: bottom },\n\
        \'bottom-right\': { x: right, y: bottom },\n\
      };\n\
      let best = null;\n\
      for (const name of prefer) {\n\
        const rect = { x: corners[name].x, y: corners[name].y, w: width, h: height };\n\
        let cost = 0;\n\
        // Padded: a mark that merely grazes the panel edge is still crowded by\n\
        // it, and the number badge sits about 8px off the endpoint.\n\
        const pad = 10;\n\
        for (const point of obstacles) {\n\
          if (point.x >= rect.x - pad && point.x <= rect.x + rect.w + pad &&\n\
            point.y >= rect.y - pad && point.y <= rect.y + rect.h + pad) cost++;\n\
        }\n\
        // Two panels stacked on each other is worse than either on a mark, so\n\
        // this outweighs any obstacle count rather than competing with it.\n\
        for (const other of taken) {\n\
          if (rect.x < other.x + other.w && other.x < rect.x + rect.w &&\n\
            rect.y < other.y + other.h && other.y < rect.y + rect.h) cost += 10000;\n\
        }\n\
        // Strictly less than, so an unbeaten tie keeps the earlier preference.\n\
        if (!best || cost < best.cost) best = { rect, cost };\n\
        if (best.cost === 0) break;\n\
      }\n\
      taken.push(best.rect);\n\
      return best.rect;\n\
    }\n\
\n\
    drawMarks(ctx) {\n\
      this.streakEnds = 0;\n\
      const plot = this.kymoPlot;\n\
      const marks = this.savedMarks();\n\
      const draft = this.activeDraft();\n\
      const taken = [];\n\
      const obstacles = this.overlayObstacles(marks);\n\
      const clipPlot = () => {\n\
        ctx.beginPath();\n\
        ctx.rect(plot.left, plot.top, plot.plotW, plot.plotH);\n\
        ctx.clip();\n\
      };\n\
      if (draft) {\n\
        ctx.save();\n\
        clipPlot();\n\
        this.drawAutoSegments(ctx);\n\
        ctx.restore();\n\
        taken.push(...this.labelBoxes);\n\
      }\n\
      this.drawMarkLegend(ctx, marks, taken, obstacles);\n\
      if (this.pictureExport) this.drawMarkScope(ctx, taken, obstacles);\n\
      ctx.save();\n\
      clipPlot();\n\
      if (!draft) this.drawAutoSegments(ctx);\n\
      // The draft goes underneath the saved marks while it is being authored.\n\
      if (draft) {\n\
        const a = this.canvasPoint(draft.start);\n\
        const b = this.canvasPoint(draft.end);\n\
        ctx.setLineDash([7, 3]);\n\
        for (const [style, lineWidth] of [[OVERLAY_RIM, 4], [DRAFT_COLOR, 2]]) {\n\
          ctx.strokeStyle = style;\n\
          ctx.lineWidth = lineWidth;\n\
          ctx.beginPath();\n\
          ctx.moveTo(a.x, a.y);\n\
          ctx.lineTo(b.x, b.y);\n\
          ctx.stroke();\n\
        }\n\
        ctx.setLineDash([]);\n\
        for (const point of [a, b]) {\n\
          ctx.beginPath();\n\
          ctx.arc(point.x, point.y, 4, 0, Math.PI * 2);\n\
          ctx.fillStyle = DRAFT_COLOR;\n\
          ctx.fill();\n\
          ctx.strokeStyle = OVERLAY_RIM;\n\
          ctx.lineWidth = 1.5;\n\
          ctx.stroke();\n\
        }\n\
      }\n\
      for (const mark of marks) {\n\
        if (mark.measurement.id === this.editing) continue;\n\
        if (this.pictureExport) this.drawMark(ctx, mark, this.hovered === mark.measurement.id);\n\
        else this.drawHandStreak(ctx, mark.measurement);\n\
        this.drawStreakEnd(ctx, this.canvasPoint(mark.measurement.start), this.canvasPoint(mark.measurement.end));\n\
      }\n\
      ctx.restore();\n\
      // What a check (or an assistant) can read back: the streak ends drawn.\n\
      this.kymoCanvas.dataset.streakEnds = String(this.streakEnds);\n\
    }\n\
\n\
    // The banner names the ROI these marks belong to. Off-ROI segments are\n\
    // deliberately not drawn: their coordinates are in another ROI\'s axes, so\n\
    // putting them on this canvas would place a line where no measurement was\n\
    // taken — a worse answer than an empty plot with a caption.\n\
    // Canvas text is invisible to a screen reader, so the banner\'s sentence\n\
    // also goes on the label the reader does get. Set on every draw, including\n\
    // the single-frame path, so a previous ROI\'s count cannot linger.\n\
    updateKymoLabel() {\n\
      const text = this.markScopeSentence();\n\
      const label = \'Intensity kymograph, distance horizontally and time downward\' +\n\
        (text ? \'. \' + text : \'\');\n\
      if (this.kymoCanvas.getAttribute(\'aria-label\') !== label) {\n\
        this.kymoCanvas.setAttribute(\'aria-label\', label);\n\
      }\n\
    }\n\
\n\
    drawMarkScope(ctx, taken = [], obstacles = []) {\n\
      const text = this.markScopeSentence();\n\
      if (!text) return;\n\
      const { elsewhere, hidden } = this.markScope();\n\
      const plot = this.kymoPlot;\n\
      ctx.save();\n\
      ctx.font = sansFont(\'13px\');\n\
      ctx.textAlign = \'left\';\n\
      const maxW = Math.max(80, plot.plotW - 24);\n\
      const lines = [];\n\
      let line = \'\';\n\
      for (const word of text.split(\' \')) {\n\
        const next = line ? line + \' \' + word : word;\n\
        if (line && ctx.measureText(next).width > maxW) {\n\
          lines.push(line);\n\
          line = word;\n\
        } else {\n\
          line = next;\n\
        }\n\
      }\n\
      if (line) lines.push(line);\n\
      const rowH = 18;\n\
      const width = Math.min(maxW, Math.max(...lines.map((l) => ctx.measureText(l).width))) + 20;\n\
      const height = lines.length * rowH + 10;\n\
      const { x, y } = this.overlayRect(\n\
        width,\n\
        height,\n\
        [\'bottom-left\', \'bottom-right\', \'top-left\', \'top-right\'],\n\
        taken,\n\
        obstacles,\n\
      );\n\
      ctx.fillStyle = CANVAS_PLATE;\n\
      ctx.fillRect(x, y, width, height);\n\
      ctx.fillStyle = elsewhere || hidden ? CANVAS_WARN : CANVAS_INK;\n\
      lines.forEach((entry, index) => {\n\
        ctx.fillText(entry, x + 10, y + 5 + index * rowH + 13);\n\
      });\n\
      ctx.restore();\n\
    }\n\
\n\
    drawHandStreak(ctx, measurement) {\n\
      const a = this.canvasPoint(measurement.start);\n\
      const b = this.canvasPoint(measurement.end);\n\
      const picked = this.pickedDrawn === measurement.id;\n\
      const hot = picked || this.hovered === measurement.id;\n\
      const ink = \'#e2e5ea\';\n\
      if (picked) this.drawPickBand(ctx, a, b);\n\
      ctx.save();\n\
      for (const [style, width] of [[OVERLAY_RIM, hot ? 6.5 : 5], [ink, hot ? 3.75 : 2.75]]) {\n\
        ctx.strokeStyle = style;\n\
        ctx.lineWidth = width;\n\
        ctx.beginPath();\n\
        ctx.moveTo(a.x, a.y);\n\
        ctx.lineTo(b.x, b.y);\n\
        ctx.stroke();\n\
      }\n\
      const rate = this.handRate(measurement);\n\
      const text = fmtRate(rate.value, rate.unit) + \' \' + rate.unit;\n\
      const plot = this.kymoPlot;\n\
      const middle = (a.x + b.x) / 2;\n\
      ctx.font = sansFont(\'600 13px\');\n\
      ctx.textAlign = \'left\';\n\
      ctx.textBaseline = \'middle\';\n\
      const w = ctx.measureText(text).width + 8;\n\
      const h = 18;\n\
      const x = Math.max(plot.left, middle + 8 + w <= plot.left + plot.plotW ? middle + 8 : middle - 8 - w);\n\
      const y = Math.max(plot.top, Math.min(plot.top + plot.plotH - h, (a.y + b.y - h) / 2));\n\
      ctx.fillStyle = picked ? CANVAS_INK : CANVAS_PLATE;\n\
      ctx.fillRect(x, y, w, h);\n\
      ctx.fillStyle = picked ? MATTE : CANVAS_INK;\n\
      ctx.fillText(text, x + 4, y + h / 2 + 0.5);\n\
      this.labelBoxes.push({ x, y, w, h });\n\
      ctx.restore();\n\
    }\n\
\n\
    // Keep the saved picture\'s established colours, endpoint marks and labels.\n\
    drawMark(ctx, mark, highlighted) {\n\
      const a = this.canvasPoint(mark.measurement.start);\n\
      const b = this.canvasPoint(mark.measurement.end);\n\
      // A drawn growth streak takes its direction\'s colour and dash, as an\n\
      // automatic one does. Shrink, pause and unclassified keep their phase\n\
      // colours: on a hand-marked lattice record the phase is the news.\n\
      const style = this.drawnStyle(mark.measurement);\n\
      const direction = style.direction;\n\
      const moving = style.moving;\n\
      const color = style.color;\n\
      const line = () => {\n\
        ctx.save();\n\
        if (moving) ctx.setLineDash(DIRECTION_DASH[direction]);\n\
        ctx.beginPath();\n\
        ctx.moveTo(a.x, a.y);\n\
        ctx.lineTo(b.x, b.y);\n\
        ctx.stroke();\n\
        ctx.restore();\n\
      };\n\
      const quiet = QUIET_CLASSIFICATIONS.has(mark.measurement.classification);\n\
      ctx.save();\n\
      ctx.lineCap = \'round\';\n\
      ctx.strokeStyle = \'rgba(8,10,9,.7)\';\n\
      ctx.lineWidth = highlighted ? (quiet ? 5 : 7) : (quiet ? 3 : 4.5);\n\
      line();\n\
      ctx.strokeStyle = color;\n\
      ctx.lineWidth = highlighted ? (quiet ? 2.25 : 3.5) : (quiet ? 1.25 : 2);\n\
      line();\n\
      const radius = highlighted ? 4.5 : 3.5;\n\
      for (const point of [a, b]) {\n\
        ctx.beginPath();\n\
        ctx.arc(point.x, point.y, quiet ? radius - 0.75 : radius, 0, Math.PI * 2);\n\
        // Draw quiet-phase endpoints as unfilled rings with a dark under-stroke. The image\n\
        // stays visible at the endpoint, and the under-stroke supports contrast across the\n\
        // raster.\n\
        if (quiet) {\n\
          ctx.strokeStyle = \'rgba(8,10,9,.7)\';\n\
          ctx.lineWidth = 3;\n\
          ctx.stroke();\n\
          ctx.strokeStyle = color;\n\
          ctx.lineWidth = 1.25;\n\
          ctx.stroke();\n\
        } else {\n\
          ctx.fillStyle = color;\n\
          ctx.fill();\n\
          ctx.strokeStyle = \'rgba(8,10,9,.85)\';\n\
          ctx.lineWidth = 1;\n\
          ctx.stroke();\n\
        }\n\
      }\n\
      const label = String(mark.number);\n\
      ctx.font = sansFont(\'bold 13px\');\n\
      const textW = ctx.measureText(label).width;\n\
      const boxW = textW + 10;\n\
      const boxH = 18;\n\
      const boxX = a.x + 8 + boxW > this.kymoPlot.left + this.kymoPlot.plotW\n\
        ? a.x - 8 - boxW\n\
        : a.x + 8;\n\
      const boxY = Math.min(\n\
        this.kymoPlot.top + this.kymoPlot.plotH - boxH - 1,\n\
        Math.max(this.kymoPlot.top + 1, a.y - boxH / 2),\n\
      );\n\
      ctx.fillStyle = END_MARK_FILL;\n\
      ctx.fillRect(boxX, boxY, boxW, boxH);\n\
      ctx.strokeStyle = color;\n\
      ctx.lineWidth = 1;\n\
      ctx.strokeRect(boxX + .5, boxY + .5, boxW - 1, boxH - 1);\n\
      ctx.fillStyle = color;\n\
      ctx.textAlign = \'center\';\n\
      ctx.fillText(label, boxX + boxW / 2, boxY + 13.5);\n\
      ctx.restore();\n\
    }\n\
\n\
    drawMarkLegend(ctx, marks, taken = [], obstacles = []) {\n\
      const entries = [];\n\
      for (const value of [\'growth\', \'shrink\', \'pause\', \'unclassified\']) {\n\
        if (this.pictureExport && marks.some((mark) => mark.measurement.classification === value)) {\n\
          entries.push({\n\
            color: CLASSIFICATION_COLORS[value],\n\
            text: CLASSIFICATION_LABELS[value],\n\
            // The swatch carries the weight the mark is actually drawn at, so\n\
            // the legend cannot promise a heavier line than the plot shows.\n\
            quiet: QUIET_CLASSIFICATIONS.has(value),\n\
          });\n\
        }\n\
      }\n\
      if (this.activeDraft()) {\n\
        // The strip\'s rate again, here: host notices can cover the strip\'s\n\
        // right end in a narrow panel.\n\
        const rate = this.previewStats?.querySelector(\'.mk-preview-rate\')?.textContent || \'\';\n\
        entries.push({\n\
          color: DRAFT_COLOR, text: rate ? \'Draft \' + rate + \', not added\' : \'Draft (not added)\', dashed: true,\n\
        });\n\
      }\n\
      if (!entries.length) return;\n\
      ctx.save();\n\
      ctx.font = sansFont(\'13px\');\n\
      ctx.textAlign = \'left\';\n\
      const rowH = 18;\n\
      const width = Math.max(...entries.map((entry) => ctx.measureText(entry.text).width)) + 46;\n\
      const height = entries.length * rowH + 10;\n\
      const { x, y } = this.overlayRect(\n\
        width,\n\
        height,\n\
        this.pictureExport ? [\'top-right\', \'top-left\', \'bottom-right\', \'bottom-left\']\n\
          : [\'top-left\', \'top-right\', \'bottom-left\'],\n\
        taken,\n\
        obstacles,\n\
      );\n\
      ctx.fillStyle = CANVAS_PLATE;\n\
      ctx.fillRect(x, y, width, height);\n\
      entries.forEach((entry, index) => {\n\
        const lineY = y + 5 + index * rowH + rowH / 2;\n\
        ctx.strokeStyle = entry.color;\n\
        ctx.lineWidth = entry.quiet ? 1.25 : 2.5;\n\
        ctx.setLineDash(entry.dashed ? [4, 3] : []);\n\
        ctx.beginPath();\n\
        ctx.moveTo(x + 9, lineY);\n\
        ctx.lineTo(x + 27, lineY);\n\
        ctx.stroke();\n\
        ctx.setLineDash([]);\n\
        ctx.fillStyle = CANVAS_INK;\n\
        ctx.fillText(entry.text, x + 33, lineY + 4.5);\n\
      });\n\
      ctx.restore();\n\
    }\n\
\n\
    // The columns drawn: the path\'s samples inside the movie. A path that\n\
    // runs past the image edge reads zeros there, which drew as a black strip\n\
    // that looked like data. End columns whose centre lies outside the image,\n\
    // or that are zero in every frame, are left out of the picture.\n\
    viewSpan() {\n\
      const decoded = this.currentDecoded();\n\
      const roi = this.currentRoi();\n\
      this.viewSpans ||= new Map();\n\
      const cached = this.viewSpans.get(roi.id);\n\
      const key = roi.id + \':\' + this.reviewVersion + \':\' + this.measurements.length;\n\
      if (cached && cached.key === key) return cached;\n\
      const { height_px: h, width_px: w } = this.doc.source;\n\
      const eps = 1e-6;\n\
      const half = roi.width_px / 2 + 0.5;\n\
      const cols = decoded.cols;\n\
      // Past the edge: the sample centre lies outside the image, or it lies\n\
      // within half a band of the edge and reads zero in every frame.\n\
      const outside = (column) => {\n\
        const point = roi.coords_yx[column];\n\
        if (!point) return false;\n\
        const [y, x] = point;\n\
        if (y < -eps || y > h - 1 + eps || x < -eps || x > w - 1 + eps) return true;\n\
        const nearEdge = y < half || y > h - 1 - half || x < half || x > w - 1 - half;\n\
        if (!nearEdge) return false;\n\
        for (let row = 0; row < decoded.rows; row++) {\n\
          if (decoded.intensity[row * cols + column] !== 0) return false;\n\
        }\n\
        return true;\n\
      };\n\
      let lo = 0;\n\
      let hi = cols - 1;\n\
      while (lo < hi && outside(lo)) lo++;\n\
      while (hi > lo && outside(hi)) hi--;\n\
      // A stored streak is never cut off: the span widens to hold it.\n\
      const marks = this.autoSegmentsFor(roi.id).map((segment) => [segment.start.column, segment.end.column])\n\
        .concat(this.measurements.filter((measurement) => measurement.roi_id === roi.id)\n\
          .map((measurement) => [measurement.start.column, measurement.end.column]));\n\
      for (const [a, b] of marks) {\n\
        lo = Math.max(0, Math.min(lo, Math.floor(Math.min(a, b))));\n\
        hi = Math.min(cols - 1, Math.max(hi, Math.ceil(Math.max(a, b))));\n\
      }\n\
      if (hi - lo < 1) { lo = 0; hi = cols - 1; }\n\
      const span = { lo, hi, cols, key };\n\
      this.viewSpans.set(roi.id, span);\n\
      return span;\n\
    }\n\
\n\
    canvasPoint(point) {\n\
      const decoded = this.currentDecoded();\n\
      const plot = this.kymoPlot;\n\
      const view = this.viewSpan();\n\
      return {\n\
        x: plot.left + ((point.column - view.lo) / Math.max(1, view.hi - view.lo)) * plot.plotW,\n\
        y: plot.top + (point.row / Math.max(1, decoded.rows - 1)) * plot.plotH,\n\
      };\n\
    }\n\
\n\
    dataPoint(event) {\n\
      if (!this.kymoPlot) return null;\n\
      const rect = this.kymoCanvas.getBoundingClientRect();\n\
      const x = event.clientX - rect.left;\n\
      const y = event.clientY - rect.top;\n\
      const plot = this.kymoPlot;\n\
      const decoded = this.currentDecoded();\n\
      const view = this.viewSpan();\n\
      const column = Math.max(view.lo, Math.min(\n\
        view.hi,\n\
        view.lo + ((x - plot.left) / plot.plotW) * (view.hi - view.lo),\n\
      ));\n\
      // Fractional, and it must stay fractional. A row does two jobs, and only\n\
      // one of them may be rounded:\n\
      //\n\
      //   * it indexes the intensity raster, where a fraction is meaningless\n\
      //     and the readout rounds it — see rasterRow in renderKymoReadout;\n\
      //   * it IS the time coordinate. The record stores the row, and\n\
      //     kymograph.py derives the frame from it with\n\
      //     np.interp(row, arange(rows), frames). That interpolation is there\n\
      //     precisely because the format admits fractional rows.\n\
      //\n\
      // An earlier revision of this function rounded here, reasoning that no\n\
      // image exists between frame 14 and frame 15. That is true of the raster\n\
      // and false of the record: rounding threw the sub-frame part away before\n\
      // Python ever saw the review, moving the published duration and slope,\n\
      // and Python could not detect it because a whole number is a legal float.\n\
      // Sub-frame precision that the reviewer did not intend is a DISPLAY\n\
      // problem — fmtSig, and the one-frame floor in commitBlocked — not a\n\
      // reason to quantise the measurement itself.\n\
      const row = Math.max(0, Math.min(\n\
        decoded.rows - 1,\n\
        ((y - plot.top) / plot.plotH) * (decoded.rows - 1),\n\
      ));\n\
      return { row, column };\n\
    }\n\
\n\
    // Marks answer the pointer so a reviewer can pick one up again; the hover\n\
    // state also drives the matching row highlight in the table.\n\
    markAtEvent(event) {\n\
      if (!this.kymoPlot || !this.hasTimeAxis()) return null;\n\
      const rect = this.kymoCanvas.getBoundingClientRect();\n\
      const point = { x: event.clientX - rect.left, y: event.clientY - rect.top };\n\
      let best = null;\n\
      let bestDistance = 8;\n\
      for (const mark of this.savedMarks()) {\n\
        if (mark.measurement.id === this.editing) continue;\n\
        const distance = segmentDistance(\n\
          point,\n\
          this.canvasPoint(mark.measurement.start),\n\
          this.canvasPoint(mark.measurement.end),\n\
        );\n\
        if (distance < bestDistance) {\n\
          bestDistance = distance;\n\
          best = mark.measurement;\n\
        }\n\
      }\n\
      return best;\n\
    }\n\
\n\
    cancelKymoDrag(event) {\n\
      if (!this.dragging) return false;\n\
      if (event?.pointerId !== undefined && event.pointerId !== this.dragPointerId) {\n\
        return false;\n\
      }\n\
      const pointerId = this.dragPointerId;\n\
      const origin = this.dragOrigin;\n\
      this.dragHandle = null;\n\
      this.dragging = false;\n\
      this.dragPointerId = null;\n\
      this.dragOrigin = null;\n\
      if (pointerId !== null) {\n\
        try {\n\
          this.kymoCanvas.releasePointerCapture?.(pointerId);\n\
        } catch {\n\
          // pointercancel/lostpointercapture commonly arrive after release.\n\
        }\n\
      }\n\
      if (origin) {\n\
        this.draft = origin.draft;\n\
        this.endpointsAuthored = origin.endpointsAuthored;\n\
        this.cursor = origin.cursor;\n\
        this.exactEnds = origin.exactEnds;\n\
        if (origin.inputs) {\n\
          this.endpointInputs.forEach((input, index) => {\n\
            input.value = origin.inputs[index];\n\
            this.readEndpointInput(input);\n\
          });\n\
        } else {\n\
          this.inputsFromDraft();\n\
        }\n\
        this.updateEditControls();\n\
        this.renderPreview();\n\
        this.renderKymoReadout();\n\
        this.drawKymograph();\n\
      }\n\
      return true;\n\
    }\n\
\n\
    onKymoDown(event) {\n\
      this.markKymoRead();\n\
      if (event.button !== 0 || event.isPrimary === false || this.dragging) return;\n\
      if (this.tool === \'pick\') {\n\
        const point = this.canPlayMovie() ? this.dataPoint(event) : null;\n\
        if (point) this.seekMovieRow(point.row);\n\
        const mark = this.markAtEvent(event);\n\
        const segment = mark ? null : this.autoAtEvent(event);\n\
        this.pickStreak(mark ? { drawn: mark.id } : segment ? { auto: segment.id } : null);\n\
        return;\n\
      }\n\
      if (this.tool !== \'streak\' || !this.canDrawStreak()) return;\n\
      const handle = this.draftHandleAt(event);\n\
      if (handle) {\n\
        try {\n\
          this.kymoCanvas.setPointerCapture?.(event.pointerId);\n\
        } catch {\n\
          // A synthetic pointer still gets the gesture.\n\
        }\n\
        this.dragOrigin = {\n\
          draft: { start: { ...this.draft.start }, end: { ...this.draft.end } },\n\
          endpointsAuthored: this.endpointsAuthored,\n\
          cursor: { ...this.cursor },\n\
          exactEnds: new Map(this.exactEnds),\n\
          inputs: [\n\
            this.startFrame.value,\n\
            this.startDistance.value,\n\
            this.endFrame.value,\n\
            this.endDistance.value,\n\
          ],\n\
        };\n\
        this.dragging = true;\n\
        this.dragPointerId = event.pointerId;\n\
        this.dragHandle = handle;\n\
        this.endpointsAuthored = true;\n\
        return;\n\
      }\n\
      const point = this.dataPoint(event);\n\
      if (!point) return;\n\
      try {\n\
        this.kymoCanvas.setPointerCapture?.(event.pointerId);\n\
      } catch {\n\
        // A synthetic or already-cancelled pointer still gets a safe gesture.\n\
      }\n\
      this.dragOrigin = {\n\
        draft: this.draft ? {\n\
          start: { ...this.draft.start },\n\
          end: { ...this.draft.end },\n\
        } : null,\n\
        endpointsAuthored: this.endpointsAuthored,\n\
        cursor: { ...this.cursor },\n\
        exactEnds: new Map(this.exactEnds),\n\
        inputs: [\n\
          this.startFrame.value,\n\
          this.startDistance.value,\n\
          this.endFrame.value,\n\
          this.endDistance.value,\n\
        ],\n\
      };\n\
      this.dragging = true;\n\
      this.dragPointerId = event.pointerId;\n\
      this.endpointsAuthored = true;\n\
      this.cursor = point;\n\
      this.draft = { start: { ...point }, end: { ...point } };\n\
      this.inputsFromDraft();\n\
      this.renderKymoReadout();\n\
      this.renderPreview();\n\
      this.updateEditControls();\n\
      this.drawKymograph();\n\
    }\n\
\n\
    onKymoMove(event) {\n\
      this.markKymoRead();\n\
      if (this.dragging && event.pointerId !== this.dragPointerId) return;\n\
      if (!this.dragging && event.isPrimary === false) return;\n\
      const point = this.dataPoint(event);\n\
      if (!point) return;\n\
      const hoveredMeasurement = this.dragging ? null : this.markAtEvent(event);\n\
      const hovered = hoveredMeasurement?.id ?? null;\n\
      if (hovered !== this.hovered) {\n\
        this.hovered = hovered;\n\
        this.hoveredMeasurement = hoveredMeasurement;\n\
        this.syncRowHighlight();\n\
      }\n\
      const hoveredAuto = this.dragging ? null : (this.autoAtEvent(event)?.id ?? null);\n\
      if (hoveredAuto !== this.hoveredAuto) this.hoveredAuto = hoveredAuto;\n\
      this.kymoCanvas.style.cursor = this.tool === \'streak\' ? \'crosshair\' : (hovered || hoveredAuto ? \'pointer\' : \'\');\n\
      this.cursor = point;\n\
      this.kymoHover = true;\n\
      if (this.dragging && this.draft) {\n\
        const handle = this.dragHandle || \'end\';\n\
        const moved = { ...point };\n\
        this.draft[handle] = moved;\n\
        this.normalizeDraft();\n\
        // normalizeDraft swaps the ends when the dragged one crosses the\n\
        // other; the handle follows the point under the pointer.\n\
        if (this.dragHandle && this.draft[handle] !== moved) {\n\
          this.dragHandle = handle === \'start\' ? \'end\' : \'start\';\n\
        }\n\
        this.inputsFromDraft();\n\
        this.renderPreview();\n\
      }\n\
      this.renderKymoReadout();\n\
      this.drawKymograph();\n\
    }\n\
\n\
    onKymoUp(event) {\n\
      if (!this.dragging || event.pointerId !== this.dragPointerId) return;\n\
      this.dragging = false;\n\
      this.dragPointerId = null;\n\
      this.dragOrigin = null;\n\
      try {\n\
        this.kymoCanvas.releasePointerCapture?.(event.pointerId);\n\
      } catch {\n\
        // Capture may have been released as the pointer ended.\n\
      }\n\
      const point = this.dataPoint(event);\n\
      if (point && this.draft) this.draft[this.dragHandle || \'end\'] = { ...point };\n\
      this.dragHandle = null;\n\
      this.normalizeDraft();\n\
      this.inputsFromDraft();\n\
      this.renderPreview();\n\
      this.drawKymograph();\n\
      this.placeDraftCard();\n\
    }\n\
\n\
    onKymoKey(event) {\n\
      this.markKymoRead();\n\
      if (this.onPlaybackKey(event)) return;\n\
      if (event.key === \'Enter\') {\n\
        if (this.tool !== \'streak\') return;\n\
        if (!this.canDrawStreak()) {\n\
          event.preventDefault();\n\
          return;\n\
        }\n\
        if (!event.shiftKey && this.draft && this.draft.start.row !== this.draft.end.row) return;\n\
      }\n\
      const decoded = this.currentDecoded();\n\
      const step = event.shiftKey ? 10 : 1;\n\
      let handled = true;\n\
      if (event.key === \'ArrowLeft\') this.cursor.column -= step;\n\
      else if (event.key === \'ArrowRight\') this.cursor.column += step;\n\
      else if (event.key === \'ArrowUp\') this.cursor.row -= step;\n\
      else if (event.key === \'ArrowDown\') this.cursor.row += step;\n\
      else if (event.key === \'Enter\') {\n\
        // A draft always exists, because the endpoint fields open on\n\
        // placeholders and rebuild one. Only endpointsAuthored says whether a\n\
        // reviewer put those numbers there, so the first Enter has to start a\n\
        // segment at the cursor rather than extend the placeholder origin.\n\
        if (!this.endpointsAuthored || !this.draft || event.shiftKey) {\n\
          this.draft = { start: { ...this.cursor }, end: { ...this.cursor } };\n\
        } else {\n\
          this.draft.end = { ...this.cursor };\n\
          this.normalizeDraft();\n\
        }\n\
        this.endpointsAuthored = true;\n\
        this.inputsFromDraft();\n\
        this.renderPreview();\n\
        this.updateEditControls();\n\
      } else {\n\
        // Escape is deliberately not handled here. It is bound once on the app\n\
        // root, which this canvas is inside, so the key works the same whether\n\
        // focus is on the plot or in an endpoint field — and handling it in both\n\
        // places would run the same discard twice.\n\
        handled = false;\n\
      }\n\
      if (!handled) return;\n\
      event.preventDefault();\n\
      this.cursor.row = Math.max(0, Math.min(decoded.rows - 1, this.cursor.row));\n\
      this.cursor.column = Math.max(this.viewSpan().lo, Math.min(this.viewSpan().hi, this.cursor.column));\n\
      this.renderKymoReadout(true);\n\
      this.drawKymograph();\n\
    }\n\
\n\
    // One key for "undo the thing I just did to the editor": an open edit backs\n\
    // out to the saved row, an unwanted draft goes away. Returns whether it did\n\
    // anything, so the root handler only swallows the key when it acted.\n\
    escape() {\n\
      if (this.closePopover(true) || this.closeExportMenu(true)) return true;\n\
      if (this.closeRejectConfirm(true)) return true;\n\
      if (!this.handoff.hidden) {\n\
        this.closeHandoff();\n\
        return true;\n\
      }\n\
      if (this.tool === \'line\') {\n\
        this.endMove();\n\
        return true;\n\
      }\n\
      if (this.root.dataset.movie === \'big\') {\n\
        this.setMovieBig(false);\n\
        this.kymoCanvas.focus({ preventScroll: true });\n\
        return true;\n\
      }\n\
      if (this.linePrompt) {\n\
        this.linePrompt = false;\n\
        this.redrawAfterAccept = null;\n\
        this.say(\'\');\n\
        return true;\n\
      }\n\
      if (this.editing !== null || this.endpointsAuthored || this.redrawing) {\n\
        const cardFocused = this.draftBar.contains(document.activeElement);\n\
        const wasRedrawing = !!this.redrawing;\n\
        if (this.editing !== null) this.cancelEdit();\n\
        else this.discardDraft();\n\
        if (wasRedrawing) this.setTool(\'pick\');\n\
        if (cardFocused) this.kymoCanvas.focus({ preventScroll: true });\n\
        return true;\n\
      }\n\
      if (this.drawerOpen) {\n\
        this.closeDrawer();\n\
        this.kymoCanvas.focus({ preventScroll: true });\n\
        return true;\n\
      }\n\
      if (this.tool !== \'pick\') {\n\
        this.setTool(\'pick\');\n\
        return true;\n\
      }\n\
      if (this.pickedAuto || this.pickedDrawn) {\n\
        this.pickStreak(null);\n\
        return true;\n\
      }\n\
      return false;\n\
    }\n\
\n\
    normalizeDraft() {\n\
      if (!this.draft) return;\n\
      if (this.draft.end.row < this.draft.start.row) {\n\
        const swap = this.draft.start;\n\
        this.draft.start = this.draft.end;\n\
        this.draft.end = swap;\n\
      }\n\
    }\n\
\n\
    endpoint(point) {\n\
      const roi = this.currentRoi();\n\
      const axes = this.axisValues(roi);\n\
      return {\n\
        row: point.row,\n\
        column: point.column,\n\
        frame: interpolate(axes.frame, point.row),\n\
        distance_px: interpolate(axes.distancePx, point.column),\n\
      };\n\
    }\n\
\n\
    sourceFrame(loadedFrame) {\n\
      return interpolate(this.doc.source.source_frame_indices, loadedFrame);\n\
    }\n\
\n\
    sourceInterval() {\n\
      if (!this.v.temporal) return null;\n\
      const { source_frame_indices: frames, frame_interval_s: interval } = this.doc.source;\n\
      // Loading every nth frame multiplies the interval by n.\n\
      return interval / (frames.length > 1 ? frames[1] - frames[0] : 1);\n\
    }\n\
\n\
    sourceTime(loadedFrame) {\n\
      return this.v.temporal ? this.sourceFrame(loadedFrame) * this.sourceInterval() : null;\n\
    }\n\
\n\
    inputsFromDraft() {\n\
      if (!this.draft) return;\n\
      const start = this.endpoint(this.draft.start);\n\
      const end = this.endpoint(this.draft.end);\n\
      this.showExactEnd(this.startFrame, start.frame);\n\
      this.showExactEnd(this.startDistance, start.distance_px);\n\
      this.showExactEnd(this.endFrame, end.frame);\n\
      this.showExactEnd(this.endDistance, end.distance_px);\n\
    }\n\
\n\
    showExactEnd(input, value) {\n\
      const isFrame = input === this.startFrame || input === this.endFrame;\n\
      input.value = fmt(value, isFrame ? 3 : 1);\n\
      this.exactEnds.set(input, { displayed: input.value, value });\n\
      this.setEndpointHint(input, \'\');\n\
    }\n\
\n\
    setEndpointHint(input, message) {\n\
      const hint = this.endpointHints.get(input);\n\
      hint.textContent = message;\n\
      hint.hidden = !message;\n\
      if (message) input.setAttribute(\'aria-invalid\', \'true\');\n\
      else input.removeAttribute(\'aria-invalid\');\n\
    }\n\
\n\
    readEndpointInput(input) {\n\
      const raw = input.value;\n\
      const exact = this.exactEnds.get(input);\n\
      const value = exact?.displayed === raw ? exact.value : Number(raw);\n\
      const min = Number(input.min);\n\
      const max = Number(input.max);\n\
      const outside = raw !== \'\' && (value < min || value > max);\n\
      const unit = input === this.startFrame || input === this.endFrame ? \' frames\' : \' px\';\n\
      this.setEndpointHint(input, outside\n\
        ? \'Use \' + fmt(min, 1) + \'–\' + fmt(Math.floor(max * 10) / 10, 1) + unit + \'.\'\n\
        : \'\');\n\
      // Number(\'\') is zero, but a cleared field is not a coordinate.\n\
      return outside || raw === \'\' ? NaN : value;\n\
    }\n\
\n\
    draftFromInputs() {\n\
      const roi = this.currentRoi();\n\
      const axes = this.axisValues(roi);\n\
      const values = this.endpointInputs.map((input) => this.readEndpointInput(input));\n\
      if (!values.every(Number.isFinite)) {\n\
        this.draft = null;\n\
        this.renderPreview();\n\
        this.drawKymograph();\n\
        return;\n\
      }\n\
      this.draft = {\n\
        start: {\n\
          row: inverseMonotonic(axes.frame, values[0]),\n\
          column: Math.max(0, Math.min(axes.distancePx.length - 1, values[1] / roi.step_px)),\n\
        },\n\
        end: {\n\
          row: inverseMonotonic(axes.frame, values[2]),\n\
          column: Math.max(0, Math.min(axes.distancePx.length - 1, values[3] / roi.step_px)),\n\
        },\n\
      };\n\
      this.normalizeDraft();\n\
      this.renderPreview();\n\
      this.drawKymograph();\n\
    }\n\
\n\
    previewFor(spec) {\n\
      const roi = this.doc.rois.find((value) => value.id === spec.roi_id);\n\
      const review = this.reviews.get(spec.roi_id);\n\
      const durationFrames = spec.end.frame - spec.start.frame;\n\
      const displacementPx = spec.end.distance_px - spec.start.distance_px;\n\
      const slope = durationFrames > 0 ? displacementPx / durationFrames : NaN;\n\
      const sign = review.growth_direction === \'start_to_end\'\n\
        ? 1\n\
        : review.growth_direction === \'end_to_start\' ? -1 : null;\n\
      const out = {\n\
        duration_frames: durationFrames,\n\
        displacement_px: displacementPx,\n\
        slope_px_per_frame: slope,\n\
      };\n\
      if (this.v.temporal) {\n\
        out.duration_s = durationFrames * this.doc.source.frame_interval_s;\n\
      }\n\
      if (this.v.spatial) {\n\
        out.displacement_um = displacementPx * this.doc.source.pixel_size_um;\n\
      }\n\
      if (this.v.spatial && this.v.temporal) {\n\
        out.rate_um_min = slope * this.doc.source.pixel_size_um * 60 /\n\
          this.doc.source.frame_interval_s;\n\
      } else if (this.v.spatial) {\n\
        out.slope_um_per_frame = slope * this.doc.source.pixel_size_um;\n\
      } else if (this.v.temporal) {\n\
        out.rate_px_min = slope * 60 / this.doc.source.frame_interval_s;\n\
      }\n\
      if (sign !== null) {\n\
        out.growth_axis_slope_px_per_frame = slope * sign;\n\
        if (out.rate_um_min !== undefined) out.growth_axis_rate_um_min = out.rate_um_min * sign;\n\
        else if (out.slope_um_per_frame !== undefined) {\n\
          out.growth_axis_slope_um_per_frame = out.slope_um_per_frame * sign;\n\
        } else if (out.rate_px_min !== undefined) {\n\
          out.growth_axis_rate_px_min = out.rate_px_min * sign;\n\
        } else {\n\
          out.growth_axis_rate_px_per_frame = slope * sign;\n\
        }\n\
      }\n\
      return out;\n\
    }\n\
\n\
    currentDraftSpec() {\n\
      if (!this.draft) return null;\n\
      const start = this.endpoint(this.draft.start);\n\
      const end = this.endpoint(this.draft.end);\n\
      return {\n\
        id: \'\',\n\
        roi_id: this.currentRoi().id,\n\
        source: \'reviewer\',\n\
        classification: this.classSelect.value || \'unclassified\',\n\
        classification_note: this.classificationNote.value.trim(),\n\
        start,\n\
        end,\n\
      };\n\
    }\n\
\n\
    // The stats row carries numbers; the note carries what to do about them.\n\
    // Callers append to the note rather than to the whole block, so a follow-up\n\
    // sentence cannot flatten the numbers into a string.\n\
    setPreview(state, stats, note) {\n\
      this.preview.dataset.state = state;\n\
      // Named on the numbers themselves: a rate read off this box is not a\n\
      // result until Python applies the exported review. The strip shows one\n\
      // rate, the growth-axis one when the direction is set; every figure is\n\
      // the tooltip and stays in the text for assistive technology.\n\
      const rate = (label) => stats.find(([name, value]) => name === label && /\\d/.test(value));\n\
      const headline = rate(\'growth-axis rate\') || rate(\'ROI rate\');\n\
      const all = stats.map(([label, value]) => label + \' \' + value).join(\' · \');\n\
      const before = this.previewStats.querySelector(\'.mk-preview-rate\')?.textContent || \'\';\n\
      this.previewStats.title = all;\n\
      this.previewStats.replaceChildren(\n\
        ...(stats.length\n\
          ? [el(\'span\', { class: \'mk-preview-kind\', text: \'Preview\' })]\n\
          : []),\n\
        ...(headline ? [el(\'strong\', { class: \'mk-preview-rate\', text: headline[1] })] : []),\n\
        ...stats.map(([label, value]) =>\n\
          el(\'span\', { class: \'mk-sr-only\' }, [el(\'b\', { text: label + \' \' }), document.createTextNode(value + \'; \')])),\n\
      );\n\
      this.previewNote.textContent = note;\n\
      this.draftRate.textContent = !this.draftBar.hidden && headline ? \'Draft · \' + headline[1] : \'\';\n\
      this.updateSteps();\n\
      // The kymograph\'s draft label carries the rate too (drawMarkLegend).\n\
      if ((headline ? headline[1] : \'\') !== before && this.activeDraft() && !this.drawingKymo) {\n\
        this.drawingKymo = true;\n\
        try { this.drawKymograph(); } finally { this.drawingKymo = false; }\n\
      }\n\
    }\n\
\n\
    addPreviewNote(text) {\n\
      if (!this.previewNote) return;\n\
      this.previewNote.textContent = this.previewNote.textContent\n\
        ? this.previewNote.textContent + \' \' + text\n\
        : text;\n\
    }\n\
\n\
    // The reviewer has looked at this ROI\'s kymograph: Step 4 may tick.\n\
    markKymoRead() {\n\
      const id = this.currentRoi().id;\n\
      if (this.kymoReadRois.has(id)) return;\n\
      this.kymoReadRois.add(id);\n\
      this.updateSteps();\n\
    }\n\
\n\
    // Replace the empty-state paragraph with the confirmation.\n\
    replacePreviewNote(text) {\n\
      if (!this.previewNote) return;\n\
      this.previewNote.textContent = text;\n\
      this.syncAddReason();\n\
    }\n\
\n\
    // Add says why it is off: the preview sentence is its description\n\
    // (aria-describedby) and, while it is disabled, its tooltip. Chromium and\n\
    // WebKit show a disabled button\'s title on hover.\n\
    setAddBlocked(blocked) {\n\
      this.addMeasurementButton.disabled = blocked;\n\
      this.syncAddReason();\n\
    }\n\
\n\
    syncAddReason() {\n\
      const button = this.addMeasurementButton;\n\
      if (!button) return;\n\
      const reason = (this.previewNote?.textContent || \'\').trim();\n\
      if (button.disabled) {\n\
        button.title = reason || \'Draw a segment on the kymograph first.\';\n\
      } else {\n\
        button.removeAttribute(\'title\');\n\
      }\n\
    }\n\
\n\
    renderPreview() {\n\
      this.syncDraftVisibility();\n\
      this.renderPreviewState();\n\
      this.placeDraftCard();\n\
      this.syncPrimaryAction();\n\
    }\n\
\n\
    // Sets the preview text and whether Add is available. Every return path\n\
    // goes back through renderPreview, which then moves the primary action.\n\
    renderPreviewState() {\n\
      const spec = this.currentDraftSpec();\n\
      const review = this.currentReview();\n\
      if (!this.hasTimeAxis()) {\n\
        this.setPreview(\'blocked\', [], \'One frame only. There is no time axis, so no speed.\');\n\
        this.setAddBlocked(true);\n\
        return;\n\
      }\n\
      if (!this.endpointsAuthored) {\n\
        // No rate is previewed here: nothing has been drawn or typed.\n\
        this.setPreview(\'blocked\', [], (review.review_status === \'accepted\'\n\
          ? \'\'\n\
          : \'Accept the path first. \') + \'Drag on the kymograph to draw a streak.\');\n\
        this.setAddBlocked(true);\n\
        return;\n\
      }\n\
      if (!spec) {\n\
        this.setPreview(\'blocked\', [], \'Fill all four endpoint fields, or drag on the kymograph.\');\n\
        this.setAddBlocked(true);\n\
        return;\n\
      }\n\
      if (!(spec.end.frame > spec.start.frame)) {\n\
        this.setPreview(\'blocked\', [], \'Choose endpoints with different times.\');\n\
        this.setAddBlocked(true);\n\
        return;\n\
      }\n\
      if (this.subFrameSpan(spec)) {\n\
        this.setPreview(\'blocked\', [], \'This segment spans less than one frame, so there is no \' +\n\
          \'second observation inside it and no rate can be measured from it. Both endpoints fall \' +\n\
          \'between the same pair of sampled frames. Extend it to span at least one frame.\');\n\
        this.setAddBlocked(true);\n\
        return;\n\
      }\n\
      const p = this.previewFor(spec);\n\
      const stats = [\n\
        [\'duration\', framesLabel(p.duration_frames) +\n\
          (p.duration_s !== undefined ? \' / \' + p.duration_s.toFixed(1) + \' s\' : \'\')],\n\
        [\'displacement\', p.displacement_px.toFixed(1) + \' px\' +\n\
          (p.displacement_um !== undefined ? \' / \' + fmtSig(p.displacement_um, 3) + \' µm\' : \'\')],\n\
        [\'ROI slope\', fmtSig(p.slope_px_per_frame, 3) + \' px/frame\'],\n\
      ];\n\
      if (p.rate_um_min !== undefined) {\n\
        stats.push([\'ROI rate\', fmtSig(p.rate_um_min, 3) + \' µm/min\']);\n\
      } else if (p.slope_um_per_frame !== undefined) {\n\
        stats.push([\'ROI rate\', fmtSig(p.slope_um_per_frame, 3) + \' µm/frame\']);\n\
      } else if (p.rate_px_min !== undefined) {\n\
        stats.push([\'ROI rate\', fmtSig(p.rate_px_min, 3) + \' px/min\']);\n\
      }\n\
      if (review.growth_direction !== \'unknown\') {\n\
        const directed = p.growth_axis_rate_um_min ??\n\
          p.growth_axis_slope_um_per_frame ??\n\
          p.growth_axis_rate_px_min ??\n\
          p.growth_axis_rate_px_per_frame;\n\
        const unit = p.growth_axis_rate_um_min !== undefined ? \'µm/min\'\n\
          : p.growth_axis_slope_um_per_frame !== undefined ? \'µm/frame\'\n\
            : p.growth_axis_rate_px_min !== undefined ? \'px/min\' : \'px/frame\';\n\
        stats.push([\'growth-axis rate\', fmtSig(directed, 3) + \' \' + unit]);\n\
      } else {\n\
        stats.push([\'growth-axis rate\', \'unavailable until direction is set\']);\n\
      }\n\
      const directedSlope = p.growth_axis_slope_px_per_frame;\n\
      const signConflict =\n\
        (spec.classification === \'growth\' && directedSlope <= 0) ||\n\
        (spec.classification === \'shrink\' && directedSlope >= 0);\n\
      const missingPauseNote = spec.classification === \'pause\' && !spec.classification_note;\n\
      const blocked = review.review_status !== \'accepted\' ||\n\
        this.integrity !== \'verified\' ||\n\
        missingPauseNote ||\n\
        signConflict;\n\
      const notes = [];\n\
      if (review.review_status !== \'accepted\') {\n\
        notes.push(\'Accept the path first.\');\n\
      }\n\
      if (this.integrity === \'checking\') {\n\
        notes.push(\'Wait for the file check.\');\n\
      } else if (this.integrity === \'failed\') {\n\
        notes.push(\'File digests do not match, so nothing can be added or exported.\');\n\
      }\n\
      if (missingPauseNote) {\n\
        notes.push(\'Record the pause criterion in the phase note.\');\n\
      }\n\
      if (signConflict) {\n\
        notes.push(\'The phase conflicts with the growth-axis slope. Change the direction, \' +\n\
          \'endpoints, or phase before adding it.\');\n\
      } else if (spec.classification === \'pause\') {\n\
        notes.push(\'Check the measured rate against the pause criterion you recorded.\');\n\
      }\n\
      this.setPreview(blocked ? \'blocked\' : \'ready\', stats, notes.join(\' \'));\n\
      this.setAddBlocked(blocked);\n\
    }\n\
\n\
    renderKymoReadout(announceCursor = false) {\n\
      const decoded = this.currentDecoded();\n\
      const roi = this.currentRoi();\n\
      const point = {\n\
        row: Math.max(0, Math.min(decoded.rows - 1, this.cursor.row)),\n\
        column: Math.max(0, Math.min(decoded.cols - 1, this.cursor.column)),\n\
      };\n\
      const endpoint = this.endpoint(point);\n\
      // rasterRow, not row. This is the one use of a row that may be rounded:\n\
      // it picks a cell out of the intensity array, and there is no cell at\n\
      // 14.024. The same number is also the time coordinate — that use is\n\
      // point.row, which stays fractional and reaches the record and Python\n\
      // unquantised. Keeping the two under one name is how rounding for this\n\
      // line once ended up moving a published growth rate.\n\
      const rasterRow = Math.round(point.row);\n\
      const column = Math.round(point.column);\n\
      const intensity = decoded.intensity[rasterRow * decoded.cols + column];\n\
      const sourceFrame = this.sourceFrame(endpoint.frame);\n\
      const parts = [\n\
        [\'frame\', fmt(sourceFrame, 3)],\n\
      ];\n\
      if (this.v.temporal) {\n\
        parts.push([\'time\', fmt(this.sourceTime(endpoint.frame), 1) + \' s\']);\n\
      }\n\
      parts.push([\'distance\', fmt(endpoint.distance_px, 1) + \' px\']);\n\
      if (this.v.spatial) {\n\
        parts.push([\n\
          \'distance\',\n\
          fmt(endpoint.distance_px * this.doc.source.pixel_size_um, 3) + \' µm\',\n\
        ]);\n\
      }\n\
      parts.push([\'intensity\', fmtSig(intensity, 4)]);\n\
      // The status line: time, distance and intensity at one decimal, while\n\
      // the pointer or the keyboard cursor is on the kymograph.\n\
      if (this.statusCursor && (this.kymoHover || announceCursor)) {\n\
        const time = this.v.temporal\n\
          ? this.sourceTime(endpoint.frame).toFixed(1) + \' s\'\n\
          : \'frame \' + Number(sourceFrame).toFixed(1);\n\
        const distance = this.v.spatial\n\
          ? (endpoint.distance_px * this.doc.source.pixel_size_um).toFixed(1) + \' µm\'\n\
          : endpoint.distance_px.toFixed(1) + \' px\';\n\
        this.statusCursor.textContent = time + \' · \' + distance + \' · intensity \' + Number(intensity).toFixed(1);\n\
      }\n\
      this.kymoReadout.replaceChildren(...parts.map(([label, value]) =>\n\
        el(\'span\', {}, [el(\'strong\', { text: label + \' \' }), document.createTextNode(value)])));\n\
      if (announceCursor && this.kymoCursorStatus) {\n\
        this.kymoCursorStatus.textContent = \'Kymograph cursor for \' + this.lineName(roi.id) +\n\
          \': loaded frame \' + fmt(endpoint.frame, 2) + \', source-file frame \' +\n\
          fmt(sourceFrame, 2) + \', distance \' + fmt(endpoint.distance_px, 1) +\n\
          \' pixels, intensity \' + fmt(intensity, 3) + \'.\';\n\
      }\n\
    }\n\
\n\
    // A segment shorter than the sampling period, in rows. Rows index the\n\
    // sampled frames, so a span under 1.0 lies between one adjacent pair of\n\
    // them: there is no second observation inside it, and dividing a\n\
    // displacement by that duration claims to resolve motion faster than the\n\
    // acquisition can see. Measured on the EB3 demo, a three-pixel drag\n\
    // produced "0.246 frames" and a rate of 146 µm/min — an order of magnitude\n\
    // above any microtubule — purely from the denominator.\n\
    //\n\
    // Blocked at commit rather than fixed by rounding the row: rounding would\n\
    // silently move the endpoints the reviewer chose, and those endpoints have\n\
    // to reach Python unquantised (see dataPoint).\n\
    subFrameSpan(spec) {\n\
      if (!spec || !this.hasTimeAxis()) return false;\n\
      return spec.end.row - spec.start.row < 1;\n\
    }\n\
\n\
    commitBlocked(spec) {\n\
      if (this.integrity !== \'verified\') return true;\n\
      // A measurement the reviewer never drew is not a measurement.\n\
      if (!this.endpointsAuthored) return true;\n\
      if (!spec || !(spec.end.frame > spec.start.frame)) return true;\n\
      if (this.subFrameSpan(spec)) return true;\n\
      const review = this.reviews.get(spec.roi_id);\n\
      if (!review || review.review_status !== \'accepted\') return true;\n\
      if (spec.classification === \'pause\' && !spec.classification_note) return true;\n\
      if (spec.classification === \'growth\' || spec.classification === \'shrink\') {\n\
        const slope = this.previewFor(spec).growth_axis_slope_px_per_frame;\n\
        if (slope === undefined) return true;\n\
        if (spec.classification === \'growth\' ? slope <= 0 : slope >= 0) return true;\n\
      }\n\
      return false;\n\
    }\n\
\n\
    commitMeasurement() {\n\
      const spec = this.currentDraftSpec();\n\
      if (this.commitBlocked(spec)) {\n\
        this.renderPreview();\n\
        return;\n\
      }\n\
      if (this.editing !== null) {\n\
        const target = this.measurements.find((value) => value.id === this.editing);\n\
        if (!target) {\n\
          this.cancelEdit();\n\
          return;\n\
        }\n\
        const previous = { ...target };\n\
        const wasAuthoritative = !!target.authoritative;\n\
        target.classification = spec.classification;\n\
        target.classification_note = spec.classification_note;\n\
        target.start = spec.start;\n\
        target.end = spec.end;\n\
        // Render edited endpoints as a browser preview because their measurements differ\n\
        // from the Python result.\n\
        target.authoritative = null;\n\
        const updated = { ...target };\n\
        this.recordChange(\'edit streak\', () => Object.assign(target, previous), () => Object.assign(target, updated));\n\
        this.invalidateMeasurementPresentation();\n\
        const number = this.measurements.indexOf(target) + 1;\n\
        this.editing = null;\n\
        this.discardDraft();\n\
        this.renderTable();\n\
        this.renderPreview();\n\
        this.addPreviewNote(\'Streak \' + number + \' updated\' + (wasAuthoritative\n\
          ? \'. Apply the exported review to save the new rate.\'\n\
          : \'.\'));\n\
        this.syncAddReason();\n\
        this.drawKymograph();\n\
        this.markReviewDirty();\n\
        return;\n\
      }\n\
      // The counter never rewinds: an id can still be held by history.\n\
      let id;\n\
      do {\n\
        id = \'measurement-\' + this.nextMeasurement++;\n\
      } while (this.heldMeasurementIds.has(id) || this.measurements.some((measurement) => measurement.id === id));\n\
      spec.id = id;\n\
      spec.authoritative = null;\n\
      spec.browserCreated = true;\n\
      const index = this.measurements.length;\n\
      const original = this.redrawing;\n\
      const originalStatus = original && this.autoStatusOf(original);\n\
      const redo = () => {\n\
        if (original) this.autoStatus.set(original.id, \'rejected\');\n\
        this.measurements.splice(index, 0, spec);\n\
      };\n\
      const undo = () => {\n\
        this.measurements.splice(index, 1);\n\
        if (original) this.autoStatus.set(original.id, originalStatus);\n\
      };\n\
      redo();\n\
      this.recordChange(original ? \'redraw streak\' : \'add streak\', undo, redo);\n\
      this.redrawing = null;\n\
      this.syncToolHint();\n\
      // Clear the draft after committing a measurement so a second click cannot add the\n\
      // same segment again.\n\
      this.draft = null;\n\
      this.endpointsAuthored = false;\n\
      this.resetEndpointFields();\n\
      this.classSelect.value = \'unclassified\';\n\
      this.updateEditControls();\n\
      this.invalidateMeasurementPresentation();\n\
      this.renderTable();\n\
      if (original) this.renderRoiList();\n\
      this.renderPreview();\n\
      this.say(\'Streak \' + this.measurements.length + \' added\');\n\
      this.replacePreviewNote(\'Streak \' + this.measurements.length +\n\
        \' added. Draw or type new endpoints to add another.\');\n\
      this.drawKymograph();\n\
      this.markReviewDirty();\n\
    }\n\
\n\
    beginEdit(measurement, focusEditor = false) {\n\
      if (this.integrity !== \'verified\') return;\n\
      const index = this.doc.rois.findIndex((roi) => roi.id === measurement.roi_id);\n\
      if (index < 0) return;\n\
      if (index !== this.selected) this.selectRoi(index);\n\
      this.setTool(\'streak\');\n\
      if (this.redrawing) this.discardDraft();\n\
      this.editing = measurement.id;\n\
      this.hovered = null;\n\
      this.hoveredMeasurement = null;\n\
      this.draft = {\n\
        start: { row: measurement.start.row, column: measurement.start.column },\n\
        end: { row: measurement.end.row, column: measurement.end.column },\n\
      };\n\
      this.inputsFromDraft();\n\
      this.classSelect.value = measurement.classification;\n\
      if (this.classSelect.value !== measurement.classification) {\n\
        this.classSelect.value = \'unclassified\';\n\
      }\n\
      this.classificationNote.value = measurement.classification_note || \'\';\n\
      this.endpointsAuthored = true;\n\
      this.updateEditControls();\n\
      this.renderTable();\n\
      this.renderPreview();\n\
      this.drawKymograph();\n\
      // Keyboard activation rebuilds (and therefore removes) the focused row.\n\
      // Move the reading cursor to the first endpoint instead of letting focus\n\
      // collapse to <body>, where the user gets no indication that editing\n\
      // opened or how to proceed.\n\
      if (focusEditor) this.classificationNote.focus({ preventScroll: true });\n\
    }\n\
\n\
    cancelEdit() {\n\
      if (this.editing === null) return;\n\
      this.editing = null;\n\
      this.discardDraft();\n\
      this.renderTable();\n\
    }\n\
\n\
    // The card under the image and the typed ends apply to a streak being\n\
    // drawn or edited; with none, they are hidden.\n\
    syncDraftVisibility() {\n\
      if (!this.draftBar) return;\n\
      const wasHidden = this.draftBar.hidden;\n\
      this.draftBar.hidden = !this.endpointsAuthored || this.tool === \'line\';\n\
      if (wasHidden && !this.draftBar.hidden) this.draftCardPositioned = false;\n\
      this.streakBar.hidden = !!this.redrawing || !this.streakName.textContent || !this.draftBar.hidden || this.tool === \'line\';\n\
      this.syncLineChip();\n\
    }\n\
\n\
    // Anchor once per draft so changing its phase, note, or ends keeps the\n\
    // buttons in place. Put the card across from the stroke and above the\n\
    // area the host can cover at the bottom right.\n\
    placeDraftCard() {\n\
      if (!this.stage || this.draftBar.hidden || this.dragging || !this.kymoPlot) return;\n\
      const stage = this.stage.getBoundingClientRect();\n\
      const canvas = this.kymoCanvas.getBoundingClientRect();\n\
      const start = this.draft ? this.canvasPoint(this.draft.start) : null;\n\
      const end = this.draft ? this.canvasPoint(this.draft.end) : null;\n\
      const width = this.draftBar.offsetWidth;\n\
      const height = this.draftBar.offsetHeight;\n\
      const maxX = Math.max(8, stage.width - width - 8);\n\
      const maxY = Math.max(8, Math.min(stage.height, innerHeight - stage.top - 110) - height - 8);\n\
      if (!this.draftCardPositioned) {\n\
        const left = start && Math.min(start.x, end.x) + canvas.left - stage.left;\n\
        const right = start && Math.max(start.x, end.x) + canvas.left - stage.left;\n\
        this.draftCardX = !start ? 8 : left - 12 - width >= 8 ? left - 12 - width : right + 12;\n\
        this.draftCardY = start ? (start.y + end.y) / 2 + canvas.top - stage.top - height / 2 : 8;\n\
        if (this.draftCardX > maxX) {\n\
          this.draftCardX = Math.max(8, left);\n\
          const above = Math.min(start.y, end.y) + canvas.top - stage.top - height - 12;\n\
          const below = Math.max(start.y, end.y) + canvas.top - stage.top + 12;\n\
          this.draftCardY = above >= 8 ? above : below <= maxY ? below : maxY;\n\
        }\n\
        this.draftCardPositioned = true;\n\
      }\n\
      this.draftBar.style.left = Math.max(8, Math.min(maxX, this.draftCardX)) + \'px\';\n\
      this.draftBar.style.top = Math.max(8, Math.min(maxY, this.draftCardY)) + \'px\';\n\
    }\n\
\n\
    updateEditControls() {\n\
      this.syncDraftVisibility();\n\
      const editing = this.editing === null\n\
        ? null\n\
        : this.measurements.find((value) => value.id === this.editing);\n\
      if (!editing) this.editing = null;\n\
      this.addMeasurementButton.textContent = editing ? \'Save streak\' : \'Add streak\';\n\
      this.addMeasurementButton.setAttribute(\n\
        \'aria-label\',\n\
        editing ? \'Save changes to the streak being edited\' : \'Add streak\',\n\
      );\n\
      // Use one Cancel button for a new draft or an edit to a saved row.\n\
      const draft = !editing && this.endpointsAuthored;\n\
      this.cancelEditButton.hidden = !editing && !draft;\n\
      const cancelLabel = editing\n\
        ? \'Cancel this edit and leave the saved segment unchanged\'\n\
        : \'Discard the drawn segment without adding it (Escape)\';\n\
      this.cancelEditButton.setAttribute(\'aria-label\', cancelLabel);\n\
      this.cancelEditButton.title = cancelLabel;\n\
      if (!editing) {\n\
        this.editNotice.hidden = true;\n\
        this.editNotice.textContent = \'\';\n\
        return;\n\
      }\n\
      const number = this.measurements.indexOf(editing) + 1;\n\
      this.editNotice.textContent = \'Editing drawn streak \' + number + \'.\';\n\
      this.editNotice.hidden = false;\n\
    }\n\
\n\
    syncRowHighlight() {\n\
      for (const [id, row] of this.rowNodes) {\n\
        row.classList.toggle(\'is-marked\', id === this.hovered);\n\
      }\n\
      this.syncMarkTarget();\n\
    }\n\
\n\
    updateKymoNotice() {\n\
      if (!this.kymoNotice) return;\n\
      if (this.hasTimeAxis()) {\n\
        this.kymoNotice.hidden = true;\n\
        this.kymoNotice.textContent = \'\';\n\
        this.aspectSelect.disabled = false;\n\
        return;\n\
      }\n\
      this.aspectSelect.disabled = true;\n\
      this.kymoNotice.textContent = \'One frame. No time axis or rate.\';\n\
      this.kymoNotice.title = \'A single loaded frame means no time axis: no slope, \' +\n\
        \'duration, or rate can be measured. A kymograph needs at least two frames.\';\n\
      this.kymoNotice.hidden = false;\n\
    }\n\
\n\
    setReviewStatus(status, confirmed = false) {\n\
      if (this.integrity !== \'verified\' || this.lineDraftChanged()) return;\n\
      const review = this.currentReview();\n\
      const previousStatus = review.review_status;\n\
      const roiId = this.currentRoi().id;\n\
      const removed = [];\n\
      this.closeRejectConfirm();\n\
      if (status === \'rejected\') {\n\
        this.measurements.forEach((measurement, index) => {\n\
          if (measurement.roi_id === roiId) removed.push({ measurement, index });\n\
        });\n\
        if (removed.length && !confirmed) {\n\
          const count = removed.length;\n\
          const streaks = count + (count === 1 ? \' streak\' : \' streaks\');\n\
          this.rejectConfirmText.textContent = \'Rejecting removes this line’s \' + streaks + \'. You can undo this.\';\n\
          this.rejectConfirmButton.textContent = \'Reject and remove \' + streaks;\n\
          this.openDrawer(\'lines\');\n\
          this.rejectConfirm.hidden = false;\n\
          this.rejectKeepButton.focus();\n\
          return;\n\
        }\n\
      }\n\
      const redo = () => {\n\
        review.review_status = status;\n\
        if (removed.length) this.measurements = this.measurements.filter((measurement) => measurement.roi_id !== roiId);\n\
      };\n\
      const undo = () => {\n\
        review.review_status = previousStatus;\n\
        if (!removed.length) return;\n\
        const kept = this.measurements;\n\
        const restored = new Array(kept.length + removed.length);\n\
        let keptIndex = 0;\n\
        let removedIndex = 0;\n\
        for (let index = 0; index < restored.length; index++) {\n\
          if (removed[removedIndex]?.index === index) restored[index] = removed[removedIndex++].measurement;\n\
          else restored[index] = kept[keptIndex++];\n\
        }\n\
        this.measurements = restored;\n\
      };\n\
      for (const { measurement } of removed) this.heldMeasurementIds.add(measurement.id);\n\
      redo();\n\
      if (previousStatus !== status || removed.length) this.recordChange(\'line decision\', undo, redo);\n\
      const redraw = this.redrawAfterAccept;\n\
      this.redrawAfterAccept = null;\n\
      this.linePrompt = false;\n\
      if (status === \'rejected\') {\n\
        this.cancelEdit();\n\
        this.discardDraft();\n\
      }\n\
      this.say(\'\');\n\
      this.syncTools();\n\
      this.updateEditControls();\n\
      this.renderRoiList();\n\
      this.renderProvenance();\n\
      this.renderDecisionState();\n\
      this.renderTable();\n\
      this.renderPreview();\n\
      // The centreline on the projection is drawn red for a rejected ROI.\n\
      this.drawProjection();\n\
      this.drawKymograph();\n\
      if (previousStatus !== status || removed.length) this.markReviewDirty();\n\
      if (status === \'accepted\' && redraw) this.redrawAuto(redraw);\n\
      // The confirm button that had focus is now hidden.\n\
      if (confirmed) this.rejectButton.focus();\n\
    }\n\
\n\
    measurementDisplay(measurement) {\n\
      if (measurement.authoritative) {\n\
        const authoritative = measurement.authoritative;\n\
        return {\n\
          preview: {\n\
            duration_frames: authoritative.elapsed_frames,\n\
            duration_s: authoritative.duration_s,\n\
            displacement_px: authoritative.distance_px,\n\
            displacement_um: authoritative.distance_um,\n\
            slope_px_per_frame: authoritative.slope_px_per_frame,\n\
          },\n\
          rate: authoritative.rate,\n\
          growthRate: authoritative.growth_axis_rate,\n\
          state: \'Stored\',\n\
        };\n\
      }\n\
      const preview = this.previewFor(measurement);\n\
      let rate;\n\
      let growthRate = null;\n\
      if (preview.rate_um_min !== undefined) {\n\
        rate = { value: preview.rate_um_min, unit: \'µm/min\' };\n\
        if (preview.growth_axis_rate_um_min !== undefined) {\n\
          growthRate = { value: preview.growth_axis_rate_um_min, unit: \'µm/min\' };\n\
        }\n\
      } else if (preview.slope_um_per_frame !== undefined) {\n\
        rate = { value: preview.slope_um_per_frame, unit: \'µm/frame\' };\n\
        if (preview.growth_axis_slope_um_per_frame !== undefined) {\n\
          growthRate = { value: preview.growth_axis_slope_um_per_frame, unit: \'µm/frame\' };\n\
        }\n\
      } else if (preview.rate_px_min !== undefined) {\n\
        rate = { value: preview.rate_px_min, unit: \'px/min\' };\n\
        if (preview.growth_axis_rate_px_min !== undefined) {\n\
          growthRate = { value: preview.growth_axis_rate_px_min, unit: \'px/min\' };\n\
        }\n\
      } else {\n\
        rate = { value: preview.slope_px_per_frame, unit: \'px/frame\' };\n\
        if (preview.growth_axis_rate_px_per_frame !== undefined) {\n\
          growthRate = { value: preview.growth_axis_rate_px_per_frame, unit: \'px/frame\' };\n\
        }\n\
      }\n\
      return { preview, rate, growthRate, state: \'New\' };\n\
    }\n\
\n\
    // Counted from state rather than asserted: an export with no segment is a\n\
    // record of ROI decisions, and the summary says so instead of reading as a\n\
    // finished measurement.\n\
    renderTableSummary() {\n\
      if (!this.tableSummary) return;\n\
      const segments = this.measurements.length;\n\
      const accepted = this.doc.rois.filter(\n\
        (roi) => this.reviews.get(roi.id).review_status === \'accepted\',\n\
      ).length;\n\
      if (!segments) {\n\
        // The empty state under it says "No drawn streaks"; this line does not repeat it.\n\
        this.tableSummary.textContent = accepted + \' of \' + this.doc.rois.length + \' lines accepted.\';\n\
        return;\n\
      }\n\
      const presentation = this.measurementPresentationState();\n\
      const roisWithSegments = presentation.roiCounts.size;\n\
      const recomputed = presentation.recomputed;\n\
      const unclassified = presentation.unclassified;\n\
      this.tableSummary.textContent = segments +\n\
        (segments === 1 ? \' drawn streak on \' : \' drawn streaks on \') + roisWithSegments +\n\
        (roisWithSegments === 1 ? \' path\' : \' paths\') + \' · \' + recomputed +\n\
        \' stored, \' + (segments - recomputed) + \' new · \' +\n\
        unclassified + \' without a phase.\' +\n\
        (segments > MAX_RENDERED_MEASUREMENTS\n\
          ? \' A bounded set of \' + MAX_RENDERED_MEASUREMENTS.toLocaleString() +\n\
            \' is rendered below and on the plot, including newly added segments; \' +\n\
            \'the exported review and table include all \' +\n\
            segments.toLocaleString() + \'.\'\n\
          : \'\');\n\
    }\n\
\n\
    deleteMeasurement(measurement) {\n\
      if (this.integrity !== \'verified\') return;\n\
      const index = this.measurements.indexOf(measurement);\n\
      if (index < 0) return;\n\
      const remove = () => this.measurements.splice(index, 1);\n\
      this.heldMeasurementIds.add(measurement.id);\n\
      remove();\n\
      this.recordChange(\'delete streak\', () => this.measurements.splice(index, 0, measurement), remove);\n\
      if (this.editing === measurement.id) this.cancelEdit();\n\
      if (this.pickedDrawn === measurement.id) this.pickedDrawn = null;\n\
      if (this.hovered === measurement.id) {\n\
        this.hovered = null;\n\
        this.hoveredMeasurement = null;\n\
      }\n\
      this.refreshReview();\n\
      (this.drawerOpen && this.drawerTab === \'streaks\' ? this.undoButton : this.stripUndo).focus();\n\
    }\n\
\n\
    // Store the changed objects and positions so large reviews need no\n\
    // full copy per edit. Actions replay in order, including line decisions.\n\
    recordChange(label, undo, redo, movesLine = false) {\n\
      this.history.length = this.historyPosition;\n\
      this.history.push({ label, undo, redo, movesLine, roi: this.selected });\n\
      this.historyPosition++;\n\
      this.syncTools();\n\
      this.renderUndo();\n\
    }\n\
\n\
    stepHistory(step) {\n\
      if (this.integrity !== \'verified\') return false;\n\
      const entry = this.history[this.historyPosition - (step < 0 ? 1 : 0)];\n\
      if (!entry) return false;\n\
      this.cancelKymoDrag();\n\
      this.cancelEdit();\n\
      this.discardDraft();\n\
      this.closeRejectConfirm();\n\
      this.linePrompt = false;\n\
      this.redrawAfterAccept = null;\n\
      this.say(\'\');\n\
      this.historyPosition += step;\n\
      if (this.selected !== entry.roi) this.selectRoi(entry.roi);\n\
      if (step < 0) entry.undo();\n\
      else entry.redo();\n\
      if (entry.movesLine) {\n\
        this.syncTools();\n\
        this.renderUndo();\n\
      } else {\n\
        this.refreshReview();\n\
        if (this.drawerOpen && this.drawerTab === \'streaks\') {\n\
          (this.rowNodes.values().next().value || this.drawerTabs.get(\'streaks\')).focus();\n\
        } else if (this.tool !== \'line\') this.kymoCanvas.focus({ preventScroll: true });\n\
      }\n\
      return true;\n\
    }\n\
\n\
    refreshReview() {\n\
      this.invalidateMeasurementPresentation();\n\
      if (!this.pickedMeasurement()) this.pickedDrawn = null;\n\
      this.directionSelect.value = this.currentReview().growth_direction;\n\
      this.populateClassifications();\n\
      this.syncTools();\n\
      this.updateEditControls();\n\
      this.renderRoiList();\n\
      this.renderProvenance();\n\
      this.renderDecisionState();\n\
      this.renderStreakBar();\n\
      this.renderTable();\n\
      this.renderPreview();\n\
      this.drawProjection();\n\
      this.drawKymograph();\n\
      this.markReviewDirty();\n\
    }\n\
\n\
    // Eleven columns of numbers legitimately need more width than a 900px window\n\
    // has, so the table scrolls. What it did not do was say so: 297px of columns\n\
    // sat off the right edge with no edge shadow, no hint, and no clue that Edit\n\
    // and Delete were over there. The Action column is now pinned so those two\n\
    // are never the ones that fall off; this marks the wrap so the shadow and\n\
    // the sentence appear only when there is in fact something to scroll to.\n\
    syncTableOverflow() {\n\
      if (!this.tableWrap) return;\n\
      const hidden = this.tableWrap.scrollWidth - this.tableWrap.clientWidth;\n\
      const scrollable = hidden > 1;\n\
      this.tableWrap.dataset.scrollable = scrollable ? \'true\' : \'false\';\n\
      if (this.tableScrollHint) {\n\
        this.tableScrollHint.hidden = !scrollable;\n\
        this.tableScrollHint.textContent = scrollable\n\
          ? \'This table is wider than the window; scroll it sideways for the remaining \' +\n\
            \'columns. Edit and Delete stay pinned to the right.\'\n\
          : \'\';\n\
      }\n\
    }\n\
\n\
    renderUndo() {\n\
      if (!this.undoBar) return;\n\
      const last = this.history[this.historyPosition - 1];\n\
      this.undoButton.disabled = this.integrity !== \'verified\' || !last;\n\
      this.undoBar.hidden = !last;\n\
      this.undoButton.setAttribute(\'aria-label\', last ? \'Undo the last \' + last.label : \'Undo\');\n\
    }\n\
\n\
    // Name the ways to draw a segment or what the data cannot support.\n\
    // The steps already state that the ROI needs acceptance.\n\
    buildEmptyState() {\n\
      const blocker = !this.hasTimeAxis()\n\
        ? \'One frame only: no time axis. Needs at least two frames.\'\n\
        : null;\n\
      return el(\'div\', { class: \'mk-empty\' }, [\n\
        el(\'p\', { class: \'mk-empty-title\', text: \'No drawn streaks\' }),\n\
        el(\'p\', {\n\
          class: \'mk-empty-body\',\n\
          text: \'Drag across the kymograph, or press Enter at each end.\',\n\
        }),\n\
        blocker ? el(\'p\', { class: \'mk-empty-blocker\', text: blocker }) : null,\n\
      ]);\n\
    }\n\
\n\
    renderTable() {\n\
      this.renderResultsTable();\n\
      this.renderSummary();\n\
      if (!this.tableWrap) return;\n\
      this.rowNodes = new Map();\n\
      this.renderTableSummary();\n\
      this.renderUndo();\n\
      this.renderRoiSummary();\n\
      this.updateSteps();\n\
      if (!this.measurements.length) {\n\
        this.tableWrap.replaceChildren(this.buildEmptyState());\n\
        this.syncTableOverflow();\n\
        return;\n\
      }\n\
      const table = el(\'table\', {\n\
        class: \'mk-table\',\n\
        \'aria-label\': \'Kymograph segment measurements\',\n\
      });\n\
      table.appendChild(el(\'thead\', {}, [el(\'tr\', {}, [\n\
        el(\'th\', { text: \'#\' }),\n\
        // The rates lead: they are what a reviewer reads the table for, and\n\
        // past the phase note they started off-screen at 1440 px and below.\n\
        el(\'th\', { class: \'mk-rate-col\', text: \'Rate\' }),\n\
        el(\'th\', { text: \'Growth-axis rate\' }),\n\
        el(\'th\', { class: \'mk-roi-col\', text: \'ROI\' }),\n\
        // Classed rather than sized by position: nth-child would silently start\n\
        // measuring a different column the day one is inserted before it.\n\
        el(\'th\', { class: \'mk-phase-col\', text: \'Phase\' }),\n\
        el(\'th\', { text: \'Endpoints (movie frame, px)\' }),\n\
        el(\'th\', { text: \'Duration\' }),\n\
        el(\'th\', { text: \'Displacement\' }),\n\
        el(\'th\', { text: \'ROI slope\' }),\n\
        el(\'th\', { text: \'Source state\' }),\n\
        el(\'th\', { class: \'mk-action-col\', text: \'Action\' }),\n\
      ])]));\n\
      const body = el(\'tbody\');\n\
      // The table is the whole review: every segment stays listed whichever ROI\n\
      // is on screen. Only this ROI\'s segments can be drawn, so the rest say so\n\
      // in the row rather than sitting there looking like marks that went\n\
      // missing.\n\
      const shownRoiId = this.currentRoi().id;\n\
      this.renderedMeasurements().forEach(({ measurement, index: order }) => {\n\
        const roi = this.doc.rois.find((value) => value.id === measurement.roi_id);\n\
        const elsewhere = measurement.roi_id !== shownRoiId;\n\
        const display = this.measurementDisplay(measurement);\n\
        const preview = display.preview;\n\
        const duration = framesLabel(preview.duration_frames) +\n\
          (preview.duration_s !== null && preview.duration_s !== undefined\n\
            ? \'\\n\' + fmt(preview.duration_s, 1) + \' s\'\n\
            : \'\');\n\
        const displacement = fmt(preview.displacement_px, 1) + \' px\' +\n\
          (preview.displacement_um !== null && preview.displacement_um !== undefined\n\
            ? \'\\n\' + fmtSig(preview.displacement_um, 3) + \' µm\'\n\
            : \'\');\n\
        const phaseCell = el(\'td\', { class: \'mk-phase-col\' }, [\n\
          el(\'span\', {\n\
            class: \'mk-tag\',\n\
            \'data-class\': measurement.classification,\n\
            text: CLASSIFICATION_LABELS[measurement.classification] || measurement.classification,\n\
          }),\n\
          measurement.classification_note\n\
            ? el(\'span\', { text: \'\\n\' + measurement.classification_note })\n\
            : null,\n\
        ]);\n\
        const edit = el(\'button\', {\n\
          type: \'button\',\n\
          text: \'Edit\',\n\
          \'aria-label\': \'Edit \' + measurement.id,\n\
          disabled: this.integrity !== \'verified\',\n\
        });\n\
        edit.addEventListener(\'click\', (event) => {\n\
          event.stopPropagation();\n\
          this.beginEdit(measurement, true);\n\
        });\n\
        const remove = el(\'button\', {\n\
          type: \'button\',\n\
          text: \'Delete\',\n\
          class: \'mk-btn-danger\',\n\
          \'aria-label\': \'Delete \' + measurement.id,\n\
          disabled: this.integrity !== \'verified\',\n\
        });\n\
        remove.addEventListener(\'click\', (event) => {\n\
          event.stopPropagation();\n\
          this.deleteMeasurement(measurement);\n\
        });\n\
        // Coloured from the per-theme phase tokens in style.css, not from the\n\
        // canvas palette, so the dot holds 3:1 on the page in both themes.\n\
        const swatch = el(\'span\', {\n\
          class: \'mk-swatch\',\n\
          \'data-class\': measurement.classification,\n\
        });\n\
        const rowRoiLabel = roi ? this.lineName(roi.id) : String(measurement.roi_id);\n\
        const row = el(\'tr\', {\n\
          class: \'mk-row\' + (this.editing === measurement.id ? \' is-editing\' : \'\'),\n\
          \'data-elsewhere\': elsewhere ? \'true\' : \'false\',\n\
          tabindex: \'0\',\n\
          \'aria-label\': \'Segment \' + (order + 1) + \', \' + measurement.classification +\n\
            (elsewhere\n\
              ? \', measured on \' + rowRoiLabel + \' and not drawn on the kymograph shown\'\n\
              : \'\') +\n\
            \'. Activate to load its endpoints into the editor.\',\n\
        }, [\n\
          el(\'td\', {}, [swatch, el(\'span\', { text: String(order + 1) })]),\n\
          el(\'td\', {\n\
            class: \'mk-num mk-rate-col\',\n\
            text: display.rate ? fmtRate(display.rate.value, display.rate.unit) + \' \' + display.rate.unit : \'—\',\n\
          }),\n\
          el(\'td\', {\n\
            class: \'mk-num\',\n\
            text: display.growthRate\n\
              ? fmtRate(display.growthRate.value, display.growthRate.unit) + \' \' + display.growthRate.unit\n\
              : \'Direction unknown\',\n\
          }),\n\
          el(\'td\', { class: \'mk-roi-col\' }, [\n\
            el(\'span\', { text: rowRoiLabel }),\n\
            elsewhere\n\
              ? el(\'span\', { class: \'mk-elsewhere-note\', text: \'(not shown)\' })\n\
              : null,\n\
          ]),\n\
          phaseCell,\n\
          el(\'td\', {}, [el(\'code\', {\n\
            text: \'(\' + fmt(this.sourceFrame(measurement.start.frame), 1) + \', \' +\n\
              fmt(measurement.start.distance_px, 1) + \')\\n(\' +\n\
              fmt(this.sourceFrame(measurement.end.frame), 1) + \', \' +\n\
              fmt(measurement.end.distance_px, 1) + \')\\nsource frames \' +\n\
              fmt(this.sourceFrame(measurement.start.frame), 1) + \'→\' +\n\
              fmt(this.sourceFrame(measurement.end.frame), 1) +\n\
              (this.v.temporal ? \'\\n\' + fmt(this.sourceTime(measurement.start.frame), 1) + \'–\' +\n\
                fmt(this.sourceTime(measurement.end.frame), 1) + \' s\' : \'\'),\n\
          })]),\n\
          el(\'td\', { class: \'mk-num\', text: duration }),\n\
          el(\'td\', { class: \'mk-num\', text: displacement }),\n\
          el(\'td\', {\n\
            class: \'mk-num\',\n\
            text: fmtSig(preview.slope_px_per_frame, 3) + \' px/frame\',\n\
          }),\n\
          el(\'td\', {}, [\n\
            el(\'span\', {\n\
              class: \'mk-source-state\',\n\
              \'data-authority\': measurement.authoritative ? \'python\' : \'browser\',\n\
              text: display.state + \'\\nROI \' + this.reviews.get(measurement.roi_id).review_status,\n\
            }),\n\
          ]),\n\
          el(\'td\', { class: \'mk-action-col\' }, [\n\
            el(\'div\', { class: \'mk-actions-cell\' }, [edit, remove]),\n\
          ]),\n\
        ]);\n\
        row.addEventListener(\'click\', () => this.beginEdit(measurement));\n\
        row.addEventListener(\'keydown\', (event) => {\n\
          // Let the native Edit and Delete buttons handle Space and Enter even when those\n\
          // keys bubble up to the row.\n\
          if (event.target !== row) return;\n\
          if (event.key !== \'Enter\' && event.key !== \' \') return;\n\
          event.preventDefault();\n\
          this.beginEdit(measurement, true);\n\
        });\n\
        const enter = () => {\n\
          if (this.hovered === measurement.id) return;\n\
          this.hovered = measurement.id;\n\
          this.hoveredMeasurement = measurement;\n\
          this.syncRowHighlight();\n\
          this.drawKymograph();\n\
        };\n\
        const leave = () => {\n\
          if (this.hovered !== measurement.id) return;\n\
          this.hovered = null;\n\
          this.hoveredMeasurement = null;\n\
          this.syncRowHighlight();\n\
          this.drawKymograph();\n\
        };\n\
        row.addEventListener(\'mouseenter\', enter);\n\
        row.addEventListener(\'mouseleave\', leave);\n\
        row.addEventListener(\'focus\', enter);\n\
        row.addEventListener(\'blur\', leave);\n\
        this.rowNodes.set(measurement.id, row);\n\
        body.appendChild(row);\n\
      });\n\
      table.appendChild(body);\n\
      this.tableWrap.replaceChildren(table);\n\
      this.syncRowHighlight();\n\
      this.syncTableOverflow();\n\
    }\n\
\n\
    // The first id that two segments share, or null. Export refuses a repeat:\n\
    // Python rejects the whole review when two measurements have one id.\n\
    duplicateMeasurementId() {\n\
      const seen = new Set();\n\
      for (const measurement of this.measurements) {\n\
        if (seen.has(measurement.id)) return measurement.id;\n\
        seen.add(measurement.id);\n\
      }\n\
      return null;\n\
    }\n\
\n\
    reviewDocument() {\n\
      // Python verifies the loaded frame against the sampled row. Include\n\
      // the movie coordinates alongside it for anyone reading the file.\n\
      const endpoint = (point) => ({\n\
        row: point.row,\n\
        column: point.column,\n\
        frame: point.frame,\n\
        distance_px: point.distance_px,\n\
        source_frame: this.sourceFrame(point.frame),\n\
        source_time_s: this.sourceTime(point.frame),\n\
      });\n\
      const measurements = this.measurements.map((measurement) => ({\n\
        id: measurement.id,\n\
        roi_id: measurement.roi_id,\n\
        source: \'reviewer\',\n\
        classification: measurement.classification,\n\
        classification_note: measurement.classification_note || \'\',\n\
        start: endpoint(measurement.start),\n\
        end: endpoint(measurement.end),\n\
        preview: this.previewFor(measurement),\n\
      }));\n\
      const review = {\n\
        schema: REVIEW_SCHEMA,\n\
        generated_at: new Date().toISOString(),\n\
        kymograph_id: this.doc.kymograph_id,\n\
        source_sha256: this.doc.source.sha256,\n\
        projection_sha256: this.doc.projection.sha256,\n\
        roi_intensity_digests: this.doc.rois.map((roi) => ({\n\
          roi_id: roi.id,\n\
          intensity_sha256: roi.sampling.intensity_sha256,\n\
        })),\n\
        roi_reviews: this.doc.rois.map((roi) => {\n\
          const review = this.reviews.get(roi.id);\n\
          return {\n\
            roi_id: roi.id,\n\
            review_status: review.review_status,\n\
            growth_direction: review.growth_direction,\n\
            direction_source: review.direction_source,\n\
          };\n\
        }),\n\
        measurements,\n\
        authority: { measurements: \'python_recomputes_from_endpoints\' },\n\
      };\n\
      // Present only when the reviewer changed a streak\'s status, so every\n\
      // other export is unchanged in content.\n\
      const changed = (this.autoRecord()?.segments || [])\n\
        .filter((segment) => this.autoStatusOf(segment) !== segment.status)\n\
        .map((segment) => ({ segment_id: segment.id, status: this.autoStatusOf(segment) }));\n\
      if (changed.length) review.auto_segment_reviews = changed;\n\
      return review;\n\
    }\n\
\n\
    csvText() {\n\
      const headers = [\n\
        \'measurement_id\', \'roi_id\', \'review_status\', \'classification\',\n\
        \'classification_note\', \'start_row\', \'start_column\', \'start_frame\',\n\
        \'start_source_frame\', \'start_distance_px\', \'end_row\', \'end_column\', \'end_frame\',\n\
        \'end_source_frame\',\n\
        \'end_distance_px\', \'duration_frames\', \'duration_s\', \'displacement_px\',\n\
        \'displacement_um\', \'slope_px_per_frame\', \'rate_value\', \'rate_unit\',\n\
        \'growth_axis_rate_value\', \'growth_axis_rate_unit\', \'source_state\',\n\
        \'kymograph_id\', \'intensity_sha256\',\n\
      ];\n\
      const quote = (value) => {\n\
        if (value === null || value === undefined) return \'\';\n\
        const text = String(value);\n\
        return /[",\\r\\n]/.test(text) ? \'"\' + text.replaceAll(\'"\', \'""\') + \'"\' : text;\n\
      };\n\
      const spreadsheetText = (value) => (\n\
        typeof value === \'string\' && /^[=+\\-@\\t\\r]/u.test(value) ? "\'" + value : value\n\
      );\n\
      const rows = [headers];\n\
      for (const measurement of this.measurements) {\n\
        const roi = this.doc.rois.find((value) => value.id === measurement.roi_id);\n\
        const display = this.measurementDisplay(measurement);\n\
        const p = display.preview;\n\
        const startFrame = this.sourceFrame(measurement.start.frame);\n\
        const endFrame = this.sourceFrame(measurement.end.frame);\n\
        rows.push([\n\
          spreadsheetText(measurement.id), measurement.roi_id,\n\
          this.reviews.get(measurement.roi_id).review_status,\n\
          measurement.classification,\n\
          spreadsheetText(measurement.classification_note || \'\'),\n\
          measurement.start.row, measurement.start.column, startFrame,\n\
          startFrame, measurement.start.distance_px,\n\
          measurement.end.row, measurement.end.column, endFrame,\n\
          endFrame, measurement.end.distance_px,\n\
          p.duration_frames, p.duration_s, p.displacement_px, p.displacement_um,\n\
          p.slope_px_per_frame, display.rate?.value, display.rate?.unit,\n\
          display.growthRate?.value, display.growthRate?.unit, display.state,\n\
          this.doc.kymograph_id, roi?.sampling.intensity_sha256,\n\
        ]);\n\
      }\n\
      return rows.map((row) => row.map(quote).join(\',\')).join(\'\\r\\n\') + \'\\r\\n\';\n\
    }\n\
\n\
    // The calibration lines Python\'s CSVs open with (io.csv_calibration_preamble).\n\
    csvCalibrationPreamble() {\n\
      const source = this.doc.source;\n\
      const line = (name, value, origin, unit) => {\n\
        const known = (origin === \'metadata\' || origin === \'user\') && value !== null && value !== undefined;\n\
        const text = known ? Number(Number(value).toPrecision(6)).toString() + \' \' + unit : \'unknown\';\n\
        return \'# \' + name + \': \' + text + \' (\' + (origin || \'assumed\') + \')\';\n\
      };\n\
      return [\n\
        \'# mtrack calibration: skip these 3 lines to read the table (pandas: skiprows=3; R: skip=3)\',\n\
        line(\'pixel_size_um\', source.pixel_size_um, source.pixel_size_calibration_source, \'µm\'),\n\
        line(\'frame_interval_s\', this.sourceInterval(), source.frame_interval_calibration_source, \'s\'),\n\
      ];\n\
    }\n\
\n\
    // Every streak on the page, automatic and drawn, one row each, under the\n\
    // calibration lines. Rates and statuses are the ones on screen.\n\
    streakCsvText() {\n\
      const headers = [\n\
        \'streak_id\', \'kind\', \'roi_id\', \'track_id\', \'path_status\', \'status\', \'counted\',\n\
        \'direction\', \'classification\', \'rate_value\', \'rate_se\', \'rate_unit\',\n\
        \'start_row\', \'start_column\', \'start_frame\', \'start_source_frame\', \'start_distance_px\',\n\
        \'end_row\', \'end_column\', \'end_frame\', \'end_source_frame\', \'end_distance_px\',\n\
        \'duration_s\', \'length_um\', \'quality\', \'reason\', \'note\', \'kymograph_id\',\n\
      ];\n\
      const quote = (value) => {\n\
        if (value === null || value === undefined) return \'\';\n\
        const text = String(value);\n\
        return /[",\\r\\n]/.test(text) ? \'"\' + text.replaceAll(\'"\', \'""\') + \'"\' : text;\n\
      };\n\
      const spreadsheetText = (value) => (\n\
        typeof value === \'string\' && /^[=+\\-@\\t\\r]/u.test(value) ? "\'" + value : value\n\
      );\n\
      const rows = [headers];\n\
      const roiById = new Map(this.doc.rois.map((roi) => [roi.id, roi]));\n\
      const auto = this.autoRecord();\n\
      for (const segment of auto ? auto.segments : []) {\n\
        const roi = roiById.get(segment.roi_id);\n\
        const span = (a, b) => (a === null || a === undefined || b === null || b === undefined ? null : b - a);\n\
        const length = span(segment.start.distance_um, segment.end.distance_um);\n\
        const startFrame = this.sourceFrame(segment.start.frame);\n\
        const endFrame = this.sourceFrame(segment.end.frame);\n\
        rows.push([\n\
          spreadsheetText(segment.id), \'automatic\', segment.roi_id, roi?.source_track_id ?? null,\n\
          this.reviews.get(segment.roi_id).review_status, this.autoStatusOf(segment),\n\
          this.autoCounts(segment), DIRECTION_WORDS[this.segmentDirection(segment)],\n\
          segment.classification, segment.rate.value, segment.rate.se, segment.rate.unit,\n\
          segment.start.row, segment.start.column, startFrame,\n\
          startFrame, segment.start.distance_px,\n\
          segment.end.row, segment.end.column, endFrame,\n\
          endFrame, segment.end.distance_px,\n\
          span(segment.start.time_s, segment.end.time_s),\n\
          length === null ? null : Math.abs(length),\n\
          segment.quality.score,\n\
          segment.quality.reason === null ? null : spreadsheetText(segment.quality.reason),\n\
          null, this.doc.kymograph_id,\n\
        ]);\n\
      }\n\
      const pooledUnit = auto?.pooled.unit;\n\
      const counted = new Set(auto ? this.drawnCounted(pooledUnit, auto.pooled.classification) : []);\n\
      for (const measurement of this.measurements) {\n\
        const roi = roiById.get(measurement.roi_id);\n\
        const display = this.measurementDisplay(measurement);\n\
        const p = display.preview;\n\
        const rate = display.growthRate || display.rate;\n\
        const startFrame = this.sourceFrame(measurement.start.frame);\n\
        const endFrame = this.sourceFrame(measurement.end.frame);\n\
        rows.push([\n\
          spreadsheetText(measurement.id), \'drawn\', measurement.roi_id, roi?.source_track_id ?? null,\n\
          this.reviews.get(measurement.roi_id).review_status, \'drawn\',\n\
          auto ? counted.has(measurement) : true,\n\
          DIRECTION_WORDS[this.drawnDirection(measurement)], measurement.classification,\n\
          rate ? Math.abs(rate.value) : null, null, rate?.unit,\n\
          measurement.start.row, measurement.start.column, startFrame,\n\
          startFrame, measurement.start.distance_px,\n\
          measurement.end.row, measurement.end.column, endFrame,\n\
          endFrame, measurement.end.distance_px,\n\
          p.duration_s, p.displacement_um === null || p.displacement_um === undefined\n\
            ? null : Math.abs(p.displacement_um),\n\
          null, null, spreadsheetText(measurement.classification_note || \'\'),\n\
          this.doc.kymograph_id,\n\
        ]);\n\
      }\n\
      return this.csvCalibrationPreamble().concat(rows.map((row) => row.map(quote).join(\',\')))\n\
        .join(\'\\r\\n\') + \'\\r\\n\';\n\
    }\n\
\n\
    // The kymograph as drawn on screen, streaks and labels included.\n\
    deliverPicture(sourceButton) {\n\
      const roi = this.currentRoi();\n\
      const name = this.exportBase() + \'.path-\' + roi.id + \'.png\';\n\
      let url = null;\n\
      try {\n\
        this.pictureExport = true;\n\
        this.root.setAttribute(\'data-picture-export\', \'\');\n\
        this.drawKymograph();\n\
        url = this.kymoCanvas.toDataURL(\'image/png\');\n\
      } catch {\n\
        url = null;\n\
      } finally {\n\
        this.pictureExport = false;\n\
        this.root.removeAttribute(\'data-picture-export\');\n\
        this.drawKymograph();\n\
      }\n\
      if (!url) {\n\
        this.showHandoff(\'Picture unavailable\', \'This page could not render the picture.\', sourceButton);\n\
        return;\n\
      }\n\
      const framed = globalThis.top !== globalThis.self;\n\
      if (!framed) {\n\
        const anchor = el(\'a\', { href: url, download: name });\n\
        document.body.appendChild(anchor);\n\
        anchor.click();\n\
        anchor.remove();\n\
        return;\n\
      }\n\
      const version = this.showHandoff(\'Picture\', \'\', sourceButton);\n\
      if (this.handoffVersion !== version) return;\n\
      const textarea = this.handoff.querySelector(\'textarea\');\n\
      const note = this.handoff.querySelector(\'p\');\n\
      if (note) note.textContent = \'Right-click the picture to save it.\';\n\
      textarea?.replaceWith(el(\'img\', { src: url, alt: \'Kymograph of \' + this.lineName(roi.id), class: \'mk-handoff-img\' }));\n\
    }\n\
\n\
    deferDownloadRevoke(url) {\n\
      this.downloadUrls.add(url);\n\
      const timer = globalThis.setTimeout(() => {\n\
        this.downloadTimers.delete(timer);\n\
        if (!this.downloadUrls.delete(url)) return;\n\
        URL.revokeObjectURL(url);\n\
      }, 1000);\n\
      this.downloadTimers.add(timer);\n\
    }\n\
\n\
    // <movie stem>.kymograph-<id prefix>: the name every export from this\n\
    // record starts with, and the names the Python commands below quote.\n\
    exportBase() {\n\
      const stem = (this.doc.source.filename || \'movie\')\n\
        .replace(/\\.[A-Za-z0-9]{1,5}$/u, \'\')\n\
        .replace(/\\.ome$/iu, \'\')\n\
        .replace(/[^\\w.-]+/g, \'_\') || \'movie\';\n\
      return stem + \'.kymograph-\' + this.doc.kymograph_id.slice(7, 15);\n\
    }\n\
\n\
    async deliver(kind, preferDownload) {\n\
      const operationVersion = ++this.handoffOperationVersion;\n\
      const sourceButton = this.exportToggle || this.exportButtons[0];\n\
      if (this.integrity !== \'verified\') {\n\
        this.showHandoff(\n\
          \'Export unavailable\',\n\
          \'The artifact cannot export scientific review data until all file digests match.\',\n\
          sourceButton,\n\
        );\n\
        return;\n\
      }\n\
      const duplicate = this.duplicateMeasurementId();\n\
      if (duplicate !== null) {\n\
        this.showHandoff(\n\
          \'Export unavailable\',\n\
          \'Two segments have the id \' + duplicate + \', and mtrack refuses a review that \' +\n\
            \'repeats an id. Delete one of the two segments, then export again.\',\n\
          sourceButton,\n\
        );\n\
        return;\n\
      }\n\
      if (kind === \'png\') {\n\
        this.deliverPicture(sourceButton);\n\
        return;\n\
      }\n\
      const isJson = kind === \'json\';\n\
      const reviewVersion = this.reviewVersion;\n\
      const text = isJson\n\
        ? JSON.stringify(this.reviewDocument(), null, 2) + \'\\n\'\n\
        : this.streakCsvText();\n\
      // Name the review `<movie stem>.kymograph-<id prefix>.review.json`. The record\n\
      // prefix distinguishes reviews from the same movie. Label the browser CSV as a\n\
      // preview.\n\
      const extension = isJson ? \'.review.json\' : \'.streaks.csv\';\n\
      const mime = isJson ? \'application/json\' : \'text/csv\';\n\
      const base = this.exportBase();\n\
      const framed = globalThis.top !== globalThis.self;\n\
      if (preferDownload && !framed) {\n\
        let url = null;\n\
        let anchor = null;\n\
        try {\n\
          const blob = new Blob([text], { type: mime + \';charset=utf-8\' });\n\
          url = URL.createObjectURL(blob);\n\
          anchor = el(\'a\', { href: url, download: base + extension });\n\
          document.body.appendChild(anchor);\n\
          anchor.click();\n\
          anchor.remove();\n\
          this.deferDownloadRevoke(url);\n\
          if (isJson && this.reviewVersion === reviewVersion) this.markReviewSaved();\n\
          return;\n\
        } catch {\n\
          if (anchor?.parentNode) anchor.parentNode.removeChild(anchor);\n\
          if (url !== null) URL.revokeObjectURL(url);\n\
          // The visible handoff below remains usable when downloads are blocked.\n\
        }\n\
      }\n\
      const handoffVersion = this.showHandoff(\n\
        isJson ? \'Marks file\' : \'Streaks table\',\n\
        text,\n\
        sourceButton,\n\
      );\n\
      try {\n\
        await navigator.clipboard.writeText(text);\n\
        if (this.destroyed) return;\n\
        if (this.handoffOperationVersion === operationVersion &&\n\
            this.handoffVersion === handoffVersion) {\n\
          const message = this.handoff.querySelector(\'p\');\n\
          if (message) message.textContent = \'Copied. The complete text remains below.\';\n\
        }\n\
        if (isJson && this.reviewVersion === reviewVersion) this.markReviewSaved(\'copied\');\n\
      } catch {\n\
        // Clipboard access is optional in sandboxed artifacts.\n\
      }\n\
    }\n\
\n\
    closeHandoff() {\n\
      const returnFocus = this.handoffReturnFocus;\n\
      this.handoffVersion++;\n\
      this.handoffReturnFocus = null;\n\
      this.handoff.hidden = true;\n\
      this.handoff.replaceChildren();\n\
      if (returnFocus?.isConnected && !returnFocus.disabled) {\n\
        returnFocus.focus({ preventScroll: true });\n\
      }\n\
    }\n\
\n\
    showHandoff(title, text, returnFocus = null) {\n\
      const version = ++this.handoffVersion;\n\
      this.handoffReturnFocus = returnFocus instanceof HTMLElement ? returnFocus : null;\n\
      const close = el(\'button\', {\n\
        type: \'button\',\n\
        text: \'Close\',\n\
        \'aria-label\': \'Close export copy-out\',\n\
      });\n\
      close.addEventListener(\'click\', () => this.closeHandoff());\n\
      this.handoff.replaceChildren(\n\
        el(\'div\', { class: \'mk-handoff-head\' }, [\n\
          el(\'h3\', { text: title }),\n\
          close,\n\
        ]),\n\
        el(\'p\', { text: \'Select and copy the complete text below.\' }),\n\
        el(\'textarea\', {\n\
          readonly: \'readonly\',\n\
          value: text,\n\
          \'aria-label\': title + \' copy-out text\',\n\
        }),\n\
      );\n\
      this.handoff.hidden = false;\n\
      const textarea = this.handoff.querySelector(\'textarea\');\n\
      textarea?.focus();\n\
      textarea?.select();\n\
      return version;\n\
    }\n\
\n\
    syncHandoffActions() {\n\
      const reason = this.integrity === \'failed\' ? \'File check failed: editing and export are off. Info says why.\'\n\
        : this.integrity === \'checking\' ? \'Checking the file.\' : \'\';\n\
      const needLine = this.move && !lineHasPath(this.displayedLinePoints());\n\
      const buttons = [...this.exportButtons, this.copyChatButton, ...this.fijiItems];\n\
      if (this.vertexCopyButton) buttons.push(this.vertexCopyButton);\n\
      for (const button of buttons) {\n\
        button.dataset.actionTitle ??= button.title;\n\
        const requiresPath = button === this.copyChatButton || button === this.fijiItems[0];\n\
        const resampled = button === this.fijiItems[0] && this.doc.source.pixel_resample;\n\
        const blocked = reason || (resampled ? FIJI_RESAMPLED : \'\') ||\n\
          (requiresPath && needLine ? \'Draw a line between two different points first.\' : \'\');\n\
        button.disabled = !!blocked;\n\
        button.title = blocked || button.dataset.actionTitle;\n\
      }\n\
    }\n\
\n\
    setIntegrity(problems) {\n\
      this.integrityProblems = problems;\n\
      this.integrity = problems.length ? \'failed\' : \'verified\';\n\
      this.integrityBadge.dataset.state = this.integrity;\n\
      this.integrityLine.dataset.state = this.integrity;\n\
      // A failure is never folded behind the disclosure.\n\
      if (problems.length) {\n\
        this.alertDetails.open = true;\n\
        this.detailsSection.open = true;\n\
      }\n\
      this.integrityBadge.textContent = problems.length\n\
        ? \'File check failed\'\n\
        : \'File checks passed\';\n\
      this.alert.dataset.level = problems.length ? \'error\' : \'info\';\n\
      this.alert.textContent = problems.length\n\
        ? \'Review export is disabled: \' + problems.join(\'; \') + \'.\'\n\
        : \'The movie picture, the sampled values and the record are unchanged since mtrack wrote them.\';\n\
      // The drawer may be closed: the status line says it too, and stays.\n\
      if (problems.length) this.say(\'File check failed: editing and export are off. Info says why.\', true);\n\
      const reviewBlocked = this.integrity !== \'verified\';\n\
      this.directionSelect.disabled = reviewBlocked;\n\
      this.acceptButton.disabled = reviewBlocked;\n\
      this.rejectButton.disabled = reviewBlocked;\n\
      this.syncHandoffActions();\n\
      // Table actions were built while integrity was still checking. Rebuild\n\
      // them so Edit/Delete/Undo unlock only after successful verification.\n\
      this.syncTools();\n\
      if (this.movieRow() !== null) this.drawProjection();\n\
      this.renderDecisionState();\n\
      this.renderTable();\n\
      this.renderPreview();\n\
    }\n\
  }\n\
\n\
  function renderFatal(root, error) {\n\
    const fatal = el(\'div\', { class: \'mk-fatal\', role: \'alert\', tabindex: \'-1\' }, [\n\
      el(\'h1\', { text: \'Kymograph artifact could not be opened\' }),\n\
      el(\'p\', { text: error?.message || String(error) }),\n\
    ]);\n\
    root.replaceChildren(fatal);\n\
    fatal.focus({ preventScroll: true });\n\
  }\n\
\n\
  const mountedApps = new WeakMap();\n\
  const mountVersions = new WeakMap();\n\
\n\
  function focusBookmark(root) {\n\
    const active = document.activeElement;\n\
    if (!(active instanceof HTMLElement) || !root.contains(active)) return null;\n\
    return {\n\
      id: active.id || null,\n\
      ariaLabel: active.getAttribute(\'aria-label\'),\n\
      tag: active.tagName,\n\
      type: active.getAttribute(\'type\'),\n\
      text: (active.textContent || \'\').trim(),\n\
    };\n\
  }\n\
\n\
  function restoreFocus(root, bookmark) {\n\
    if (!bookmark) return;\n\
    const candidates = [...root.querySelectorAll(\n\
      \'button, input, select, textarea, canvas, [tabindex]\',\n\
    )].filter((node) => node instanceof HTMLElement && !node.disabled && !node.hidden);\n\
    let target = bookmark.id\n\
      ? candidates.find((node) => node.id === bookmark.id)\n\
      : null;\n\
    if (!target && bookmark.ariaLabel) {\n\
      target = candidates.find(\n\
        (node) => node.getAttribute(\'aria-label\') === bookmark.ariaLabel,\n\
      );\n\
    }\n\
    if (!target && bookmark.text) {\n\
      target = candidates.find((node) =>\n\
        node.tagName === bookmark.tag && node.getAttribute(\'type\') === bookmark.type &&\n\
        (node.textContent || \'\').trim() === bookmark.text,\n\
      );\n\
    }\n\
    target ||= root.querySelector(\'.mk-alert, .mk-roi[aria-current="true"], .mk-kymograph\');\n\
    target?.focus({ preventScroll: true });\n\
  }\n\
\n\
  function replacementAllowed(app, options) {\n\
    if (!app || !app.hasUnsavedReview()) return true;\n\
    if (options?.discardUnsavedReview === true) return true;\n\
    if (options?.confirmDiscardUnsavedReview === true && typeof globalThis.confirm === \'function\') {\n\
      try {\n\
        return globalThis.confirm(\n\
          \'This kymograph has \' + (app.hasUnsavedLine() ? \'an unsaved line\' : \'an unsaved review\') +\n\
          \'. Replace it and discard those changes?\',\n\
        );\n\
      } catch {\n\
        return false;\n\
      }\n\
    }\n\
    return false;\n\
  }\n\
\n\
  async function mount(root, documentValue, options) {\n\
    if (!(root instanceof Element)) {\n\
      throw new KymographError(\'mount(root, document) requires a DOM element.\');\n\
    }\n\
    const version = (mountVersions.get(root) || 0) + 1;\n\
    mountVersions.set(root, version);\n\
    const previous = mountedApps.get(root) || null;\n\
    const bookmark = focusBookmark(root);\n\
    let projection = null;\n\
    let app = null;\n\
    try {\n\
      const validated = validateDocument(documentValue);\n\
      // Refuse corrupted movie bytes before they can reach either canvas.\n\
      for (const [i, roi] of validated.doc.rois.entries()) {\n\
        const movie = validated.decoded[i].movie;\n\
        if (movie && \'sha256:\' + await sha256(movie.bytes) !== roi.inset_movie.sha256) {\n\
          fail(\'rois[\' + i + \'].inset_movie.sha256 does not match the decoded frames.\');\n\
        }\n\
      }\n\
      projection = await loadImage(validated.doc.projection.data_url);\n\
      if (mountVersions.get(root) !== version) {\n\
        releaseLoadedImage(projection);\n\
        return null;\n\
      }\n\
      if (!replacementAllowed(previous, options)) {\n\
        releaseLoadedImage(projection);\n\
        previous.reportReplacementIssue(\n\
          previous.hasUnsavedLine()\n\
            ? \'Update paused: this kymograph has an unsaved line. Copy it for chat or discard it.\'\n\
            : \'Update paused: this kymograph has an unexported review. Export the review file \' +\n\
              \'before replacing it, or explicitly discard the review.\',\n\
        );\n\
        return previous;\n\
      }\n\
      if (previous) previous.destroy();\n\
      app = new ReviewApp(root, validated, projection);\n\
      projection = null; // ReviewApp owns and releases the decoded image now.\n\
      app.onDestroy = () => {\n\
        if (mountedApps.get(root) === app) mountedApps.delete(root);\n\
      };\n\
      mountedApps.set(root, app);\n\
      let problems;\n\
      try {\n\
        problems = await verifyIntegrity(validated);\n\
      } finally {\n\
        releaseVerificationBytes(validated);\n\
      }\n\
      if (mountVersions.get(root) !== version || app.destroyed) {\n\
        app.destroy();\n\
        return null;\n\
      }\n\
      app.setIntegrity(problems);\n\
      restoreFocus(root, bookmark);\n\
      return app;\n\
    } catch (error) {\n\
      if (mountVersions.get(root) !== version) {\n\
        if (app) app.destroy();\n\
        else releaseLoadedImage(projection);\n\
        return null;\n\
      }\n\
      if (app) app.destroy();\n\
      else releaseLoadedImage(projection);\n\
      if (previous && !previous.destroyed) {\n\
        previous.reportReplacementIssue(\n\
          \'Replacement not loaded; the existing review was kept. \' +\n\
          (error?.message || String(error)),\n\
        );\n\
        return previous;\n\
      }\n\
      renderFatal(root, error);\n\
      return null;\n\
    }\n\
  }\n\
\n\
  function destroy(root, options) {\n\
    if (!(root instanceof Element)) {\n\
      throw new KymographError(\'destroy(root) requires a DOM element.\');\n\
    }\n\
    const app = mountedApps.get(root) || null;\n\
    if (app && !replacementAllowed(app, options)) {\n\
      app.reportReplacementIssue(\n\
        app.hasUnsavedLine()\n\
          ? \'Close paused: this kymograph has an unsaved line. Copy it for chat or discard it.\'\n\
          : \'Close paused: this kymograph has an unexported review. Export the review file \' +\n\
            \'or explicitly discard the review.\',\n\
      );\n\
      return false;\n\
    }\n\
    mountVersions.set(root, (mountVersions.get(root) || 0) + 1);\n\
    if (app) app.destroy();\n\
    mountedApps.delete(root);\n\
    root.replaceChildren();\n\
    return true;\n\
  }\n\
\n\
  globalThis.MTrackKymograph = Object.freeze({\n\
    mount,\n\
    destroy,\n\
    schemas: Object.freeze({ record: SCHEMA, review: REVIEW_SCHEMA }),\n\
  });\n\
})();\n\
'

KYMOGRAPH_CSS = '/* Interface colour tokens shared by the four offline pages. */\n\
:root, :root[data-theme="light"] {\n\
  color-scheme: light;\n\
  --mt-bg: #ffffff;            /* page */\n\
  --mt-surface: #f5f6f8;       /* toolbars, table head, wells */\n\
  --mt-surface-2: #eceef2;     /* hover and selected fill */\n\
  --mt-matte: #090a0c;         /* behind imagery, every theme */\n\
  --mt-ink: #14171c;           /* text and the one primary fill */\n\
  --mt-ink-2: #454b55;         /* secondary text */\n\
  --mt-ink-3: #626975;         /* tertiary text; 4.5:1 or better on all three surfaces */\n\
  --mt-on-ink: #ffffff;\n\
  --mt-line: #e2e5ea;          /* hairlines and card borders */\n\
  --mt-line-control: #8a92a0;  /* input, checkbox, radio boundaries; 3:1 on bg */\n\
  --mt-ok: #17754a;    --mt-ok-bg: #e7f4ec;\n\
  --mt-warn: #7d5200;  --mt-warn-bg: #fff3d1;\n\
  --mt-bad: #b3261e;   --mt-bad-bg: #fdecea;\n\
  --mt-focus: #1f6feb;\n\
  --mt-shadow-thumb: 0 1px 2px rgba(20, 23, 28, .14);\n\
  --mt-shadow-pop: 0 8px 28px rgba(20, 23, 28, .16);\n\
\n\
  --mt-font: system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;\n\
  --mt-mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;\n\
  --mt-t-title: 22px;    /* page title, 650, line-height 1.25, letter-spacing -0.01em */\n\
  --mt-t-section: 18px;  /* section heading, 650, 1.3 */\n\
  --mt-t-sub: 16px;      /* sub-heading and card title, 600, 1.35 */\n\
  --mt-t-body: 15px;     /* prose, 400, 1.5 */\n\
  --mt-t-ui: 14px;       /* controls and table cells, 1.4 */\n\
  --mt-t-meta: 13px;     /* units, column heads, badges: the floor */\n\
\n\
  --mt-s1: 4px; --mt-s2: 8px; --mt-s3: 12px; --mt-s4: 16px; --mt-s5: 24px; --mt-s6: 32px;\n\
  --mt-r-control: 8px; --mt-r-card: 12px; --mt-r-stage: 10px; --mt-r-pill: 999px;\n\
  --mt-h-control: 36px;  /* 32px is allowed only in the on-stage toolbar */\n\
}\n\
/* Dark applies to the screen only. A page printed from the dark theme came\n\
   out grey on white (title 2.71:1), so print keeps the light tokens. */\n\
@media screen {\n\
  :root[data-theme="dark"] {\n\
    color-scheme: dark;\n\
    --mt-bg: #17191d;\n\
    --mt-surface: #1f2227;\n\
    --mt-surface-2: #2b2f36;\n\
    --mt-ink: #eef0f3;\n\
    --mt-ink-2: #c3c8d0;\n\
    --mt-ink-3: #9aa1ad;\n\
    --mt-on-ink: #14171c;\n\
    --mt-line: #2f333a;\n\
    --mt-line-control: #737b88;\n\
    --mt-ok: #6bd29a;    --mt-ok-bg: #16301f;\n\
    --mt-warn: #f0c36a;  --mt-warn-bg: #3a2d10;\n\
    --mt-bad: #ff9a90;   --mt-bad-bg: #43201c;\n\
    --mt-focus: #6ea8ff;\n\
    --mt-shadow-thumb: 0 1px 2px rgba(0, 0, 0, .5);\n\
    --mt-shadow-pop: 0 8px 28px rgba(0, 0, 0, .55);\n\
  }\n\
}\n\
@media screen and (prefers-color-scheme: dark) {\n\
  :root[data-theme="auto"] {\n\
    color-scheme: dark;\n\
    --mt-bg: #17191d;\n\
    --mt-surface: #1f2227;\n\
    --mt-surface-2: #2b2f36;\n\
    --mt-ink: #eef0f3;\n\
    --mt-ink-2: #c3c8d0;\n\
    --mt-ink-3: #9aa1ad;\n\
    --mt-on-ink: #14171c;\n\
    --mt-line: #2f333a;\n\
    --mt-line-control: #737b88;\n\
    --mt-ok: #6bd29a;    --mt-ok-bg: #16301f;\n\
    --mt-warn: #f0c36a;  --mt-warn-bg: #3a2d10;\n\
    --mt-bad: #ff9a90;   --mt-bad-bg: #43201c;\n\
    --mt-focus: #6ea8ff;\n\
    --mt-shadow-thumb: 0 1px 2px rgba(0, 0, 0, .5);\n\
    --mt-shadow-pop: 0 8px 28px rgba(0, 0, 0, .55);\n\
  }\n\
}\n\
\n\
/* mtrack kymograph review — page aliases and layout.\n\
 *\n\
 * The chrome has no hue. Colour is spent on data and status only: the phase\n\
 * of a segment, QC severity, review decisions, and the imagery itself, which\n\
 * sits on the black matte in both themes.\n\
 *\n\
 * The page\'s own colour tokens (--mk-phase-*, --mk-tag-*) are literal hex.\n\
 * viewer/palette-check.mjs reads them from the light, dark and auto rules\n\
 * below and requires the auto rule to repeat the dark one. The matte it reads\n\
 * from MATTE in app.js.\n\
 *\n\
 * The phase hues are shared with the tracking viewer\'s SEGMENT_COLORS so one\n\
 * phase reads the same in both. The table\'s phase words use --mk-tag-*, the\n\
 * same hues shifted in lightness so each holds 4.5:1 on every row fill; the\n\
 * phase is shown as coloured text with a dot, never as a filled chip.\n\
 *\n\
 * No rule uses text-transform. Several strings on this page are read back out\n\
 * of innerText by the smoke test and by screen readers, and a CSS-only case\n\
 * change would silently rewrite them.\n\
 *\n\
 * Typography is a system stack, and it has to be. The artifact ships a\n\
 * `font-src \'none\'` policy, which Chromium enforces against a `data:` face as\n\
 * hard as against a CDN, so a bundled @font-face is not an option. `--mk-sans`\n\
 * and `--mk-mono` are the single source for both the document and the canvas:\n\
 * app.js sets ctx.font from the same two strings, and the smoke test asserts\n\
 * the canvas and the document agree.\n\
 */\n\
:root, :root[data-theme="light"] {\n\
  --mk-bg: var(--mt-bg);\n\
  --mk-text: var(--mt-ink);\n\
  --mk-muted: var(--mt-ink-2);\n\
  --mk-border: var(--mt-line);\n\
  --mk-border-firm: var(--mt-line-control);\n\
  --mk-accent: var(--mt-ink);\n\
  --mk-warn: var(--mt-warn);\n\
  --mk-warn-soft: var(--mt-warn-bg);\n\
  --mk-bad: var(--mt-bad);\n\
  --mk-bad-soft: var(--mt-bad-bg);\n\
  --mk-focus: var(--mt-focus);\n\
  --mk-phase-growth: #008660;\n\
  --mk-phase-pause: #39719c;\n\
  --mk-phase-shrink: #c94d28;\n\
  /* The row dot for an unclassified segment: the canvas mark colour in light,\n\
     where it holds 4.02:1 on the darkest row fill (--mt-surface-2). */\n\
  --mk-phase-unclassified: #5e72af;\n\
  /* Phase-tag text uses the --mk-phase-* hues with adjusted OKLab lightness\n\
     for 4.6:1 contrast on --mt-bg, --mt-surface and --mt-surface-2. */\n\
  --mk-tag-growth: #007a55;\n\
  --mk-tag-pause: #376f9a;\n\
  --mk-tag-shrink: #bc411a;\n\
  --mk-sans: var(--mt-font);\n\
  --mk-mono: var(--mt-mono);\n\
  --mk-wide: 1560px;\n\
  --mk-gutter: 24px;\n\
  font-family: var(--mk-sans);\n\
}\n\
@media screen {\n\
  :root[data-theme="dark"] {\n\
    --mk-phase-growth: #00A878;\n\
    --mk-phase-pause: #679FC9;\n\
    --mk-phase-shrink: #e55a32;\n\
    /* #5e72af, lightened in OKLab to hold 3:1 on --mt-surface-2 (was 2.88:1). */\n\
    --mk-phase-unclassified: #657ab7;\n\
    --mk-tag-growth: #0fac7c;\n\
    --mk-tag-pause: #679FC9;\n\
    --mk-tag-shrink: #f86c44;\n\
  }\n\
}\n\
@media screen and (prefers-color-scheme: dark) {\n\
  :root[data-theme="auto"] {\n\
    --mk-phase-growth: #00A878;\n\
    --mk-phase-pause: #679FC9;\n\
    --mk-phase-shrink: #e55a32;\n\
    --mk-phase-unclassified: #657ab7;\n\
    --mk-tag-growth: #0fac7c;\n\
    --mk-tag-pause: #679FC9;\n\
    --mk-tag-shrink: #f86c44;\n\
  }\n\
}\n\
\n\
* {\n\
  box-sizing: border-box;\n\
}\n\
\n\
.mk-app .mk-sr-only {\n\
  position: absolute;\n\
  width: 1px;\n\
  height: 1px;\n\
  padding: 0;\n\
  margin: -1px;\n\
  overflow: hidden;\n\
  clip: rect(0, 0, 0, 0);\n\
  white-space: nowrap;\n\
  border: 0;\n\
}\n\
\n\
body {\n\
  margin: 0;\n\
  background: var(--mt-bg);\n\
  color: var(--mt-ink);\n\
}\n\
\n\
.mk-app {\n\
  min-width: 0;\n\
  padding: 20px var(--mk-gutter) 40px;\n\
  background: var(--mt-bg);\n\
  color: var(--mt-ink);\n\
  font-size: var(--mt-t-body);\n\
  line-height: 1.5;\n\
}\n\
\n\
.mk-app h1,\n\
.mk-app h2,\n\
.mk-app h3,\n\
.mk-app p {\n\
  margin: 0;\n\
}\n\
\n\
.mk-app code {\n\
  font-family: var(--mk-mono);\n\
  font-size: var(--mt-t-ui);\n\
}\n\
\n\
/* --- controls --- */\n\
\n\
.mk-app button,\n\
.mk-app select,\n\
.mk-app input,\n\
.mk-app textarea {\n\
  font: inherit;\n\
  color: inherit;\n\
}\n\
\n\
.mk-app button,\n\
.mk-app select,\n\
.mk-app input {\n\
  min-height: var(--mt-h-control);\n\
  border: 1px solid var(--mk-border-firm);\n\
  border-radius: var(--mt-r-control);\n\
  background: var(--mt-bg);\n\
  color: var(--mt-ink);\n\
  font-size: var(--mt-t-ui);\n\
}\n\
\n\
.mk-app button {\n\
  padding: 0 14px;\n\
  cursor: pointer;\n\
  font-weight: 500;\n\
  line-height: 1.25;\n\
  transition: background-color 120ms ease-out;\n\
}\n\
\n\
.mk-app button:hover:not(:disabled) {\n\
  background: var(--mt-surface);\n\
}\n\
\n\
.mk-app button:disabled {\n\
  cursor: not-allowed;\n\
  border-color: var(--mt-line);\n\
  background: var(--mt-bg);\n\
  color: var(--mt-ink-3);\n\
}\n\
\n\
.mk-app button:focus-visible,\n\
.mk-app select:focus-visible,\n\
.mk-app input:focus-visible,\n\
.mk-app textarea:focus-visible,\n\
.mk-app summary:focus-visible,\n\
.mk-app canvas:focus-visible,\n\
.mk-app [tabindex]:focus-visible {\n\
  outline: 2px solid var(--mt-focus);\n\
  outline-offset: 2px;\n\
}\n\
\n\
.mk-app select {\n\
  padding: 0 10px;\n\
}\n\
\n\
.mk-app select:disabled,\n\
.mk-app input:disabled {\n\
  cursor: not-allowed;\n\
  border-color: var(--mt-line);\n\
  color: var(--mt-ink-3);\n\
}\n\
\n\
.mk-app input[type="number"],\n\
.mk-app input[type="text"] {\n\
  padding: 0 10px;\n\
}\n\
\n\
.mk-app input::placeholder {\n\
  color: var(--mt-ink-3);\n\
}\n\
\n\
/* Native ranges with the ink accent: Chromium paints the filled part of the\n\
   track and the thumb in the accent colour over a grey track. */\n\
.mk-app input[type="range"] {\n\
  min-height: 24px;\n\
  padding: 0;\n\
  border: 0;\n\
  background: none;\n\
  accent-color: var(--mt-ink);\n\
}\n\
\n\
.mk-app input[type="checkbox"] {\n\
  width: 18px;\n\
  height: 18px;\n\
  min-height: 0;\n\
  margin: 0;\n\
  padding: 0;\n\
  border: 0;\n\
  accent-color: var(--mt-ink);\n\
}\n\
\n\
.mk-app button.mk-btn-primary:not(:disabled) {\n\
  border-color: var(--mt-ink);\n\
  background: var(--mt-ink);\n\
  color: var(--mt-on-ink);\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-app button.mk-btn-primary:hover:not(:disabled) {\n\
  border-color: var(--mt-ink-2);\n\
  background: var(--mt-ink-2);\n\
}\n\
\n\
.mk-app button.mk-btn-quiet {\n\
  border-color: transparent;\n\
  background: transparent;\n\
  color: var(--mt-ink-2);\n\
}\n\
\n\
.mk-app button.mk-btn-quiet:hover:not(:disabled) {\n\
  background: var(--mt-surface);\n\
}\n\
\n\
.mk-app button.mk-btn-danger:not(:disabled) {\n\
  color: var(--mt-bad);\n\
}\n\
\n\
/* Accept and Reject report the decision they hold, as a toggle chip: a fill,\n\
   a weight, and a leading check, never a tint alone. */\n\
.mk-app button[data-active="true"] {\n\
  border-color: var(--mt-line-control);\n\
  background: var(--mt-surface-2);\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-app button[data-active="true"]::before {\n\
  content: "\\2713\\00a0";\n\
}\n\
\n\
/* --- header --- */\n\
\n\
.mk-header,\n\
.mk-status,\n\
.mk-steps,\n\
.mk-layout,\n\
.mk-footer {\n\
  max-width: var(--mk-wide);\n\
  margin-left: auto;\n\
  margin-right: auto;\n\
}\n\
\n\
/* The shared mtrack header: product and page in one quiet line, the subject\n\
   as the title with the theme button on its row, then the facts at full\n\
   width. */\n\
.mk-kicker {\n\
  color: var(--mt-ink-3);\n\
  font-size: var(--mt-t-meta);\n\
}\n\
\n\
.mk-header-row {\n\
  display: flex;\n\
  gap: 8px 24px;\n\
  align-items: flex-start;\n\
  justify-content: space-between;\n\
  margin-top: 2px;\n\
}\n\
\n\
.mk-title {\n\
  min-width: 0;\n\
  font-size: var(--mt-t-title);\n\
  font-weight: 650;\n\
  line-height: 1.25;\n\
  letter-spacing: -.01em;\n\
  overflow-wrap: anywhere;\n\
}\n\
\n\
.mk-header-actions {\n\
  display: flex;\n\
  flex: 0 0 auto;\n\
  gap: 8px;\n\
  align-items: center;\n\
  margin-top: -4px;\n\
}\n\
\n\
.mk-facts {\n\
  margin-top: 6px;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-ui);\n\
  line-height: 1.45;\n\
  overflow-wrap: anywhere;\n\
}\n\
\n\
/* --- status lines --- */\n\
\n\
.mk-status {\n\
  display: grid;\n\
  gap: 6px;\n\
  margin-top: 20px;\n\
}\n\
\n\
.mk-status-line {\n\
  display: grid;\n\
  grid-template-columns: 1.1em auto minmax(0, 1fr);\n\
  gap: 4px 10px;\n\
  align-items: baseline;\n\
  font-size: var(--mt-t-body);\n\
}\n\
\n\
/* Status glyphs, shared by every mtrack page: ✓ ok, ▲ warn, ✕ bad, and a\n\
   10 px dot only for a neutral state. */\n\
.mk-glyph {\n\
  display: inline-block;\n\
  flex: 0 0 auto;\n\
  width: 1.1em;\n\
  font-weight: 700;\n\
  text-align: center;\n\
}\n\
\n\
.mk-glyph::before,\n\
.mk-integrity-line .mk-glyph::before {\n\
  content: "";\n\
  display: inline-block;\n\
  width: 10px;\n\
  height: 10px;\n\
  border-radius: 50%;\n\
  background: var(--mt-ink-3);\n\
}\n\
\n\
.mk-integrity-line[data-state="verified"] .mk-glyph::before,\n\
.mk-save-line[data-state="ok"] .mk-glyph::before {\n\
  content: "\\2713";\n\
  width: auto;\n\
  height: auto;\n\
  border-radius: 0;\n\
  background: none;\n\
  color: var(--mt-ok);\n\
}\n\
\n\
.mk-integrity-line[data-state="failed"] .mk-glyph::before {\n\
  content: "\\2715";\n\
  width: auto;\n\
  height: auto;\n\
  border-radius: 0;\n\
  background: none;\n\
  color: var(--mt-bad);\n\
}\n\
\n\
.mk-save-line[data-state="warn"] .mk-glyph::before {\n\
  content: "\\25B2";\n\
  width: auto;\n\
  height: auto;\n\
  border-radius: 0;\n\
  background: none;\n\
  color: var(--mt-warn);\n\
  font-size: var(--mt-t-meta);\n\
  vertical-align: 1px;\n\
}\n\
\n\
.mk-save-state {\n\
  color: var(--mt-ink-2);\n\
}\n\
\n\
.mk-save-state[data-state="dirty"] {\n\
  color: var(--mt-ink);\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-integrity {\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-integrity-line[data-state="failed"] {\n\
  padding: 10px 12px;\n\
  border-radius: var(--mt-r-control);\n\
  background: var(--mt-bad-bg);\n\
}\n\
\n\
.mk-integrity-line[data-state="failed"] .mk-integrity-more > summary,\n\
.mk-integrity-more:has(.mk-alert[data-level="error"]) > summary {\n\
  display: none;\n\
}\n\
\n\
.mk-integrity-more {\n\
  min-width: 0;\n\
}\n\
\n\
.mk-integrity-line[data-state="failed"] .mk-integrity-more {\n\
  grid-column: 2 / -1;\n\
}\n\
\n\
.mk-alert {\n\
  margin-top: 4px;\n\
  max-width: 80ch;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-body);\n\
}\n\
\n\
.mk-alert[data-level="error"] {\n\
  color: var(--mt-ink);\n\
  font-weight: 600;\n\
}\n\
\n\
/* Disclosure: a summary with a chevron and no box. */\n\
.mk-app details > summary {\n\
  display: inline-flex;\n\
  align-items: center;\n\
  min-height: 24px;\n\
  gap: 6px;\n\
  cursor: pointer;\n\
  color: var(--mt-ink);\n\
  font-size: var(--mt-t-ui);\n\
  font-weight: 600;\n\
  list-style: none;\n\
}\n\
\n\
.mk-app details > summary::-webkit-details-marker {\n\
  display: none;\n\
}\n\
\n\
.mk-app details > summary::before {\n\
  content: "";\n\
  width: 7px;\n\
  height: 7px;\n\
  margin: 0 3px 2px 1px;\n\
  border-right: 1.5px solid currentColor;\n\
  border-bottom: 1.5px solid currentColor;\n\
  transform: rotate(-45deg);\n\
  transition: transform 120ms ease-out;\n\
}\n\
\n\
.mk-app details[open] > summary::before {\n\
  margin-bottom: 4px;\n\
  transform: rotate(45deg);\n\
}\n\
\n\
\n\
/* --- document-level QC flags --- */\n\
\n\
/* Flags qualify the whole record, so they are stated before the instrument.\n\
   Codes only: the messages themselves live once, in provenance. */\n\
.mk-qc {\n\
  font-size: var(--mt-t-body);\n\
}\n\
\n\
.mk-qc-line {\n\
  grid-template-columns: 1.1em minmax(0, 1fr);\n\
}\n\
\n\
.mk-qc-body {\n\
  display: flex;\n\
  flex-wrap: wrap;\n\
  gap: 6px 8px;\n\
  align-items: baseline;\n\
}\n\
\n\
.mk-qc[data-worst="warn"] .mk-glyph::before {\n\
  content: "\\25B2";\n\
  width: auto;\n\
  height: auto;\n\
  border-radius: 0;\n\
  background: none;\n\
  font-size: var(--mt-t-meta);\n\
  vertical-align: 1px;\n\
  color: var(--mt-warn);\n\
}\n\
\n\
.mk-qc-count {\n\
  margin-right: 2px;\n\
}\n\
\n\
.mk-qc-more {\n\
  margin: 4px 0 0 calc(1.1em + 10px);\n\
}\n\
\n\
.mk-qc-note {\n\
  margin: 6px 0 10px;\n\
  max-width: 80ch;\n\
  color: var(--mt-ink-2);\n\
}\n\
\n\
/* The jump lands focus on this heading, so it has to show where it landed. */\n\
.mk-side-section h3:focus-visible {\n\
  outline: 2px solid var(--mt-focus);\n\
  outline-offset: 3px;\n\
}\n\
\n\
/* --- review sequence: one row of numbered circles --- */\n\
\n\
.mk-steps {\n\
  margin-top: 28px;\n\
  padding-top: 24px;\n\
  border-top: 1px solid var(--mt-line);\n\
}\n\
\n\
.mk-steps-scroll {\n\
  overflow-x: auto;\n\
  overscroll-behavior-x: contain;\n\
  padding: 4px 2px 6px;\n\
}\n\
\n\
.mk-step-list {\n\
  display: grid;\n\
  grid-template-columns: repeat(7, minmax(88px, 1fr));\n\
  margin: 0;\n\
  padding: 0;\n\
  list-style: none;\n\
}\n\
\n\
.mk-step-list li {\n\
  position: relative;\n\
  display: flex;\n\
  min-width: 0;\n\
}\n\
\n\
/* The hairline joining a circle to the one before it. */\n\
.mk-step-list li + li::before {\n\
  content: "";\n\
  position: absolute;\n\
  top: 14px;\n\
  left: calc(-50% + 20px);\n\
  right: calc(50% + 20px);\n\
  height: 1px;\n\
  background: var(--mt-line-control);\n\
}\n\
\n\
.mk-step-list li[data-after-done="true"]::before {\n\
  background: var(--mt-ink);\n\
}\n\
\n\
.mk-app .mk-step {\n\
  display: flex;\n\
  flex-direction: column;\n\
  align-items: center;\n\
  gap: 6px;\n\
  width: 100%;\n\
  min-height: 0;\n\
  padding: 0 4px 2px;\n\
  border: 0;\n\
  border-radius: var(--mt-r-control);\n\
  background: transparent;\n\
  color: var(--mt-ink-2);\n\
  text-align: center;\n\
}\n\
\n\
.mk-app .mk-step:hover:not(:disabled) {\n\
  background: transparent;\n\
}\n\
\n\
.mk-app .mk-step:hover .mk-step-label {\n\
  color: var(--mt-ink);\n\
  text-decoration: underline;\n\
  text-underline-offset: 3px;\n\
}\n\
\n\
.mk-step-index {\n\
  display: grid;\n\
  width: 28px;\n\
  height: 28px;\n\
  flex: 0 0 auto;\n\
  place-items: center;\n\
  border: 1.5px solid var(--mt-line-control);\n\
  border-radius: 50%;\n\
  background: var(--mt-bg);\n\
  color: var(--mt-ink-3);\n\
  font-size: var(--mt-t-ui);\n\
  font-weight: 650;\n\
  font-variant-numeric: tabular-nums;\n\
}\n\
\n\
.mk-step-body {\n\
  display: grid;\n\
  gap: 2px;\n\
  min-width: 0;\n\
}\n\
\n\
.mk-step-label {\n\
  font-size: var(--mt-t-ui);\n\
  font-weight: 500;\n\
  line-height: 1.3;\n\
  overflow-wrap: break-word;\n\
}\n\
\n\
/* Each step\'s note is its accessible description and its title, never shown\n\
   under the label: the current step\'s note, and the reason a later step is\n\
   blocked, go into the one status line under the row. */\n\
.mk-step-note {\n\
  display: none;\n\
  font-size: var(--mt-t-meta);\n\
  line-height: 1.3;\n\
  overflow-wrap: break-word;\n\
}\n\
\n\
.mk-app .mk-step[data-state="done"] .mk-step-index {\n\
  border-color: var(--mt-ink);\n\
  color: var(--mt-ink);\n\
}\n\
\n\
.mk-app .mk-step[data-state="done"] .mk-step-label {\n\
  color: var(--mt-ink);\n\
}\n\
\n\
.mk-app .mk-step[data-state="now"] .mk-step-index {\n\
  border-color: var(--mt-ink);\n\
  background: var(--mt-ink);\n\
  color: var(--mt-on-ink);\n\
}\n\
\n\
.mk-app .mk-step[data-state="now"] .mk-step-label {\n\
  color: var(--mt-ink);\n\
  font-weight: 650;\n\
}\n\
\n\
.mk-step-status {\n\
  margin-top: 14px;\n\
  max-width: 90ch;\n\
  color: var(--mt-ink);\n\
  font-size: var(--mt-t-body);\n\
}\n\
\n\
.mk-step-status strong {\n\
  font-weight: 650;\n\
}\n\
\n\
/* --- layout --- */\n\
\n\
.mk-layout {\n\
  display: grid;\n\
  grid-template-columns: minmax(300px, 380px) minmax(0, 1fr);\n\
  align-items: start;\n\
  gap: 32px 48px;\n\
  margin-top: 28px;\n\
}\n\
\n\
/* DOM order is rail, measurement column, reference. The reference block is\n\
   placed back under the rail on wide screens and falls to the end of the page\n\
   when the layout collapses, so a narrow pane reaches the kymograph without\n\
   scrolling past fifteen rows of provenance. */\n\
.mk-sidebar {\n\
  grid-column: 1;\n\
  grid-row: 1;\n\
}\n\
\n\
.mk-main {\n\
  display: grid;\n\
  grid-column: 2;\n\
  grid-row: 1 / span 2;\n\
  min-width: 0;\n\
  gap: 32px;\n\
}\n\
\n\
.mk-context {\n\
  grid-column: 1;\n\
  grid-row: 2;\n\
}\n\
\n\
/* A section is a heading and its content under a hairline. .mk-card keeps\n\
   its name because other code and tests find sections by it; it draws no box. */\n\
.mk-card {\n\
  min-width: 0;\n\
  padding-top: 20px;\n\
  border-top: 1px solid var(--mt-line);\n\
}\n\
\n\
.mk-card-head {\n\
  margin-bottom: 16px;\n\
}\n\
\n\
.mk-card-head h2,\n\
.mk-card-head h3 {\n\
  font-size: var(--mt-t-section);\n\
  font-weight: 650;\n\
  line-height: 1.3;\n\
}\n\
\n\
.mk-card-head p {\n\
  margin-top: 4px;\n\
  max-width: 80ch;\n\
  color: var(--mt-ink-2);\n\
}\n\
\n\
.mk-step-ref {\n\
  color: var(--mt-ink-3);\n\
  font-weight: 600;\n\
}\n\
\n\
/* A panel is a sub-section: a hairline rule and a sub-heading. */\n\
.mk-panel {\n\
  margin-top: 24px;\n\
  padding-top: 20px;\n\
  border-top: 1px solid var(--mt-line);\n\
}\n\
\n\
.mk-panel-head {\n\
  display: flex;\n\
  flex-wrap: wrap;\n\
  gap: 4px 12px;\n\
  align-items: baseline;\n\
  justify-content: space-between;\n\
  margin-bottom: 10px;\n\
  font-size: var(--mt-t-sub);\n\
  font-weight: 600;\n\
  line-height: 1.35;\n\
}\n\
\n\
.mk-panel-meta {\n\
  color: var(--mt-ink-3);\n\
  font-size: var(--mt-t-ui);\n\
  font-weight: 500;\n\
  font-variant-numeric: tabular-nums;\n\
}\n\
\n\
/* --- ROI list: one choice of N, as cards with a radio dot --- */\n\
\n\
/* A real list of real buttons: the li carries the list semantics so the button\n\
   keeps its own role instead of being overwritten by role="listitem". */\n\
.mk-rois {\n\
  display: grid;\n\
  gap: 8px;\n\
  max-height: 52vh;\n\
  overflow: auto;\n\
  margin: 0;\n\
  padding: 2px;\n\
  list-style: none;\n\
}\n\
\n\
.mk-rois li {\n\
  display: flex;\n\
  min-width: 0;\n\
}\n\
\n\
.mk-app .mk-roi {\n\
  display: grid;\n\
  grid-template-columns: 18px minmax(0, 1fr) auto;\n\
  gap: 3px 12px;\n\
  align-items: start;\n\
  align-content: start;\n\
  width: 100%;\n\
  min-height: 0;\n\
  padding: 12px 14px;\n\
  border-color: var(--mt-line);\n\
  border-radius: var(--mt-r-card);\n\
  background: var(--mt-bg);\n\
  text-align: left;\n\
  font-weight: 400;\n\
}\n\
\n\
.mk-app .mk-roi:hover:not(:disabled) {\n\
  background: var(--mt-surface);\n\
}\n\
\n\
.mk-app .mk-roi[aria-current="true"],\n\
.mk-app .mk-roi[aria-current="true"]:hover {\n\
  border-color: var(--mt-line);\n\
  background: var(--mt-surface-2);\n\
}\n\
\n\
.mk-roi-dot {\n\
  grid-row: 1;\n\
  width: 18px;\n\
  height: 18px;\n\
  margin-top: 2px;\n\
  border: 1.5px solid var(--mt-line-control);\n\
  border-radius: 50%;\n\
  background: var(--mt-bg);\n\
}\n\
\n\
.mk-roi[aria-current="true"] .mk-roi-dot {\n\
  border-color: var(--mt-ink);\n\
  background: var(--mt-ink);\n\
  box-shadow: inset 0 0 0 3px var(--mt-surface-2);\n\
}\n\
\n\
/* Wraps to two lines rather than ellipsising at one. The committed EB3 demo is\n\
   labelled "EB3 UI ROI — 10 s cadence (undersampled)", and the last words are\n\
   the single fact that makes the example unfit as a rate. title and the\n\
   provenance list remain the recovery for anything longer. */\n\
.mk-roi-name {\n\
  display: -webkit-box;\n\
  overflow: hidden;\n\
  -webkit-box-orient: vertical;\n\
  -webkit-line-clamp: 2;\n\
  color: var(--mt-ink);\n\
  font-size: var(--mt-t-sub);\n\
  font-weight: 600;\n\
  line-height: 1.35;\n\
  overflow-wrap: anywhere;\n\
}\n\
\n\
.mk-roi[aria-current="true"] .mk-roi-name {\n\
  font-weight: 650;\n\
}\n\
\n\
.mk-roi-meta {\n\
  grid-column: 2 / -1;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-ui);\n\
  font-variant-numeric: tabular-nums;\n\
}\n\
\n\
.mk-small,\n\
.mk-help {\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-body);\n\
}\n\
\n\
/* Each "path 90 px" piece stays whole. Wrapping inside one split a number from\n\
   its unit in every card at 650-768px. */\n\
.mk-roi-meta-part {\n\
  white-space: nowrap;\n\
}\n\
\n\
.mk-roi-warn {\n\
  grid-column: 2 / -1;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-ui);\n\
  overflow-wrap: break-word;\n\
}\n\
\n\
.mk-rois-summary {\n\
  margin-top: 10px;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-body);\n\
}\n\
\n\
/* Review state as a badge: a pill with the status fill, no border. */\n\
.mk-state {\n\
  align-self: start;\n\
  padding: 1px 10px;\n\
  border-radius: var(--mt-r-pill);\n\
  background: var(--mt-surface);\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-ui);\n\
  font-weight: 600;\n\
  line-height: 1.5;\n\
  white-space: nowrap;\n\
}\n\
\n\
.mk-roi[aria-current="true"] .mk-state[data-state="proposed"] {\n\
  background: var(--mt-bg);\n\
}\n\
\n\
.mk-state[data-state="accepted"] {\n\
  background: var(--mt-ok-bg);\n\
  color: var(--mt-ok);\n\
}\n\
\n\
.mk-state[data-state="rejected"] {\n\
  background: var(--mt-bad-bg);\n\
  color: var(--mt-bad);\n\
}\n\
\n\
/* Hovering a row whose mark is on another ROI points at the ROI that holds it,\n\
   so the affordance says where to go instead of leaving the canvas blank. */\n\
.mk-app .mk-roi[data-marks-target="true"] {\n\
  background: var(--mt-surface);\n\
  font-weight: 600;\n\
}\n\
\n\
/* --- reference column --- */\n\
\n\
.mk-side-section + .mk-side-section {\n\
  margin-top: 20px;\n\
}\n\
\n\
.mk-side-section h3 {\n\
  margin: 0 0 10px;\n\
  font-size: var(--mt-t-sub);\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-side-section h3:not(:first-child) {\n\
  margin-top: 24px;\n\
}\n\
\n\
/* The term column is capped rather than max-content: a long term wraps instead\n\
   of starving the value column at the rail\'s narrowest width. */\n\
.mk-side-section dl {\n\
  display: grid;\n\
  grid-template-columns: minmax(0, 11em) minmax(0, 1fr);\n\
  gap: 6px 16px;\n\
  margin: 0;\n\
  font-size: var(--mt-t-ui);\n\
  font-variant-numeric: tabular-nums;\n\
}\n\
\n\
.mk-side-section dt {\n\
  color: var(--mt-ink-2);\n\
}\n\
\n\
/* break-word, not anywhere: ordinary prose keeps its words whole and only a\n\
   token too long for the column is broken. */\n\
.mk-side-section dd {\n\
  min-width: 0;\n\
  margin: 0;\n\
  overflow-wrap: break-word;\n\
}\n\
\n\
/* The QC flag messages are one plain list: a glyph for the level (▲ warn, a\n\
   dot for info), the level word, the code, then the message. No fill. mtrack\n\
   builds 16 warn and 3 info flags and has no producer for `error`, so only\n\
   those two levels get a treatment and the base rule is the neutral\n\
   fallback. */\n\
.mk-flag-list {\n\
  display: grid;\n\
  gap: 8px;\n\
  margin: 0;\n\
  padding: 0;\n\
  list-style: none;\n\
  font-size: var(--mt-t-body);\n\
}\n\
\n\
.mk-flag-list li {\n\
  display: grid;\n\
  grid-template-columns: 1.1em auto minmax(0, 1fr);\n\
  gap: 0 8px;\n\
  align-items: baseline;\n\
}\n\
\n\
.mk-flag-list li::before {\n\
  content: "";\n\
  justify-self: center;\n\
  width: 10px;\n\
  height: 10px;\n\
  border-radius: 50%;\n\
  background: var(--mt-ink-3);\n\
}\n\
\n\
.mk-flag-list li[data-level="warn"]::before {\n\
  content: "\\25B2";\n\
  width: auto;\n\
  height: auto;\n\
  border-radius: 0;\n\
  background: none;\n\
  color: var(--mt-warn);\n\
  font-size: var(--mt-t-meta);\n\
}\n\
\n\
/* The level is named as well as coloured. Colour alone cannot carry severity\n\
   for a reader who does not see it, and the word is what a screen reader\n\
   announces first. */\n\
.mk-flag-level {\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-ui);\n\
  font-weight: 700;\n\
}\n\
\n\
.mk-flag-list li[data-level="warn"] .mk-flag-level {\n\
  color: var(--mt-warn);\n\
}\n\
\n\
.mk-flag-body {\n\
  display: grid;\n\
  gap: 2px;\n\
  min-width: 0;\n\
  overflow-wrap: break-word;\n\
}\n\
\n\
/* Reference material that is not part of the review sequence collapses, so the\n\
   working images are not pushed down the page by a vertex blob. */\n\
.mk-details[open] > summary {\n\
  margin-bottom: 10px;\n\
}\n\
\n\
.mk-copyline {\n\
  display: flex;\n\
  gap: 8px;\n\
  align-items: flex-start;\n\
}\n\
\n\
.mk-copyline code {\n\
  display: block;\n\
  flex: 1 1 auto;\n\
  min-width: 0;\n\
  max-height: 96px;\n\
  overflow: auto;\n\
  padding: 8px 10px;\n\
  border-radius: var(--mt-r-control);\n\
  background: var(--mt-surface);\n\
  font: var(--mt-t-meta)/1.45 var(--mk-mono);\n\
  white-space: pre-wrap;\n\
  word-break: break-all;\n\
}\n\
\n\
.mk-details .mk-help {\n\
  margin-top: 8px;\n\
}\n\
\n\
/* Move line: the request for the assistant, under the movie. */\n\
.mk-move {\n\
  display: grid;\n\
  gap: 8px;\n\
  margin-top: 10px;\n\
}\n\
\n\
.mk-move .mk-help {\n\
  margin: 0;\n\
}\n\
\n\
.mk-move code {\n\
  display: block;\n\
  padding: 8px 10px;\n\
  border-radius: var(--mt-r-control);\n\
  background: var(--mt-surface);\n\
  font: var(--mt-t-meta)/1.45 var(--mk-mono);\n\
  white-space: pre-wrap;\n\
  overflow-wrap: anywhere;\n\
}\n\
\n\
.mk-move .mk-btn-row {\n\
  gap: 4px;\n\
}\n\
\n\
.mk-move > button {\n\
  justify-self: start;\n\
}\n\
\n\
.mk-app .mk-move .mk-btn-row button {\n\
  flex: 0 0 auto;\n\
  padding: 0 9px;\n\
}\n\
\n\
/* --- imagery: the stage --- */\n\
\n\
.mk-canvas-wrap {\n\
  position: relative;\n\
  min-width: 0;\n\
  overflow: hidden;\n\
  border-radius: var(--mt-r-stage);\n\
  background: var(--mt-matte);\n\
}\n\
\n\
.mk-canvas-wrap canvas {\n\
  display: block;\n\
  width: 100%;\n\
  border: 0;\n\
  background: var(--mt-matte);\n\
  touch-action: none;\n\
}\n\
\n\
.mk-projection {\n\
  height: clamp(240px, 32vw, 320px);\n\
}\n\
\n\
/* The height leaves room under the canvas for the draft strip, so a drawn\n\
   segment, its preview and Add fit on one screen. At 1280 x 720 the canvas was\n\
   666 px and Add sat about 500 px below its bottom edge; it is 490 px now. On\n\
   a window 900 px or taller nothing changes. 340 px keeps it taller than the\n\
   projection (at most 320 px). */\n\
.mk-kymograph {\n\
  height: clamp(340px, min(52vw, calc(100vh - 230px)), 760px);\n\
  cursor: crosshair;\n\
  image-rendering: pixelated;\n\
}\n\
\n\
/* Readouts are words with tabular numbers, in the sans face. */\n\
.mk-readout {\n\
  display: flex;\n\
  flex-wrap: wrap;\n\
  gap: 2px 14px;\n\
  margin-top: 8px;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-ui);\n\
  font-variant-numeric: tabular-nums;\n\
  line-height: 1.45;\n\
}\n\
\n\
.mk-readout strong {\n\
  color: var(--mt-ink-3);\n\
  font-weight: 500;\n\
}\n\
\n\
.mk-readout > span {\n\
  color: var(--mt-ink);\n\
  white-space: nowrap;\n\
}\n\
\n\
.mk-geometry {\n\
  margin-top: 10px;\n\
  color: var(--mt-ink);\n\
  font-size: var(--mt-t-ui);\n\
  font-variant-numeric: tabular-nums;\n\
}\n\
\n\
.mk-panel > .mk-help {\n\
  margin-bottom: 12px;\n\
}\n\
\n\
/* --- toolbars and forms --- */\n\
\n\
.mk-toolbar,\n\
.mk-form-row {\n\
  display: flex;\n\
  flex-wrap: wrap;\n\
  gap: 12px 16px;\n\
  align-items: end;\n\
}\n\
\n\
.mk-toolbar {\n\
  gap: 12px 32px;\n\
  margin-bottom: 14px;\n\
}\n\
\n\
.mk-toolbar-group {\n\
  display: flex;\n\
  flex: 1 1 auto;\n\
  flex-wrap: wrap;\n\
  gap: 12px 16px;\n\
  align-items: end;\n\
}\n\
\n\
.mk-toolbar-group:first-child {\n\
  flex: 1 1 300px;\n\
  max-width: 480px;\n\
}\n\
\n\
.mk-control {\n\
  display: grid;\n\
  gap: 4px;\n\
  min-width: 112px;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-ui);\n\
}\n\
\n\
.mk-control > span:first-child {\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-control input,\n\
.mk-control select {\n\
  width: 100%;\n\
  color: var(--mt-ink);\n\
}\n\
\n\
.mk-control.mk-check {\n\
  display: flex;\n\
  min-width: auto;\n\
  min-height: var(--mt-h-control);\n\
  flex-direction: row-reverse;\n\
  justify-content: flex-end;\n\
  align-items: center;\n\
  gap: 8px;\n\
  color: var(--mt-ink);\n\
  font-size: var(--mt-t-ui);\n\
}\n\
\n\
.mk-control.mk-check > span:first-child {\n\
  font-weight: 500;\n\
}\n\
\n\
.mk-control.mk-check input {\n\
  width: 18px;\n\
}\n\
\n\
.mk-slider {\n\
  min-width: 130px;\n\
  flex: 1 1 140px;\n\
  max-width: 240px;\n\
}\n\
\n\
.mk-slider-head {\n\
  display: flex;\n\
  gap: 8px;\n\
  align-items: baseline;\n\
  justify-content: space-between;\n\
}\n\
\n\
.mk-slider-head .mk-small {\n\
  color: var(--mt-ink);\n\
  font-size: var(--mt-t-ui);\n\
  font-weight: 500;\n\
  font-variant-numeric: tabular-nums;\n\
}\n\
\n\
.mk-btn-row {\n\
  display: flex;\n\
  flex-wrap: wrap;\n\
  gap: 8px;\n\
}\n\
\n\
.mk-btn-row button {\n\
  flex: 1 1 auto;\n\
}\n\
\n\
.mk-review-controls {\n\
  max-width: 80ch;\n\
}\n\
\n\
/* Step 3 on one row: the direction, then Accept and Reject beside it. */\n\
.mk-decide-row {\n\
  display: flex;\n\
  flex-wrap: wrap;\n\
  gap: 12px 16px;\n\
  align-items: end;\n\
}\n\
\n\
.mk-decide-row .mk-control {\n\
  flex: 0 1 260px;\n\
}\n\
\n\
.mk-decide-row .mk-btn-row {\n\
  flex: 0 1 auto;\n\
}\n\
\n\
.mk-reject-confirm {\n\
  margin-top: 12px;\n\
  padding: 12px 14px;\n\
  border-radius: var(--mt-r-control);\n\
  background: var(--mt-bad-bg);\n\
}\n\
\n\
.mk-reject-confirm[hidden] {\n\
  display: none;\n\
}\n\
\n\
.mk-reject-confirm-text {\n\
  margin-bottom: 10px;\n\
  font-size: var(--mt-t-body);\n\
}\n\
\n\
/* A status line: a dot in the status colour, then the sentence in ink. */\n\
.mk-decision-state {\n\
  position: relative;\n\
  margin-top: 12px;\n\
  padding-left: 18px;\n\
  color: var(--mt-ink);\n\
  font-size: var(--mt-t-body);\n\
}\n\
\n\
.mk-decision-state::before {\n\
  content: "";\n\
  position: absolute;\n\
  top: .5em;\n\
  left: 0;\n\
  width: 10px;\n\
  height: 10px;\n\
  border-radius: 50%;\n\
  background: var(--mt-ink-3);\n\
}\n\
\n\
.mk-decision-state[data-tone="ok"]::before,\n\
.mk-decision-state[data-tone="warn"]::before,\n\
.mk-decision-state[data-tone="bad"]::before {\n\
  top: 0;\n\
  left: -1px;\n\
  width: auto;\n\
  height: auto;\n\
  border-radius: 0;\n\
  background: none;\n\
  font-weight: 700;\n\
}\n\
\n\
.mk-decision-state[data-tone="ok"]::before {\n\
  content: "\\2713";\n\
  color: var(--mt-ok);\n\
}\n\
\n\
.mk-decision-state[data-tone="warn"]::before {\n\
  content: "\\25B2";\n\
  color: var(--mt-warn);\n\
  font-size: var(--mt-t-meta);\n\
  top: .3em;\n\
}\n\
\n\
.mk-decision-state[data-tone="bad"]::before {\n\
  content: "\\2715";\n\
  color: var(--mt-bad);\n\
}\n\
\n\
.mk-decision-state:empty {\n\
  display: none;\n\
}\n\
\n\
/* --- segment authoring --- */\n\
\n\
.mk-fieldset {\n\
  min-width: 0;\n\
  margin: 0 0 16px;\n\
  padding: 0;\n\
  border: 0;\n\
}\n\
\n\
.mk-fieldset legend {\n\
  margin-bottom: 8px;\n\
  padding: 0;\n\
  color: var(--mt-ink);\n\
  font-size: var(--mt-t-ui);\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-endpoints .mk-control {\n\
  flex: 1 1 128px;\n\
  min-width: 112px;\n\
}\n\
\n\
.mk-endpoints .mk-control input {\n\
  font-variant-numeric: tabular-nums;\n\
}\n\
\n\
.mk-measure-actions {\n\
  display: flex;\n\
  flex-wrap: wrap;\n\
  gap: 8px;\n\
  align-items: center;\n\
}\n\
\n\
.mk-draft-bar {\n\
  position: absolute;\n\
  z-index: 3;\n\
  display: grid;\n\
  grid-template-columns: auto minmax(0, 1fr);\n\
  align-content: start;\n\
  gap: 6px;\n\
  width: 248px;\n\
  max-width: calc(100% - 16px);\n\
  height: 120px;\n\
  padding: 8px;\n\
  border: 1px solid var(--mt-line);\n\
  border-radius: var(--mt-r-control);\n\
  background: var(--mt-bg);\n\
  box-shadow: var(--mt-shadow-pop);\n\
}\n\
\n\
.mk-app .mk-draft-bar[hidden] { display: none; }\n\
\n\
.mk-draft-bar > select,\n\
.mk-draft-bar > input[type="text"],\n\
.mk-draft-bar button {\n\
  min-height: 30px;\n\
  padding: 0 8px;\n\
  font-size: var(--mt-t-meta);\n\
}\n\
\n\
.mk-draft-bar > input[type="text"] { min-width: 0; }\n\
.mk-draft-bar > .mk-draft-actions {\n\
  grid-column: 1 / -1;\n\
  display: grid;\n\
  grid-template-columns: 1fr 1fr;\n\
  gap: 6px;\n\
}\n\
.mk-draft-bar > .mk-preview {\n\
  grid-column: 1 / -1;\n\
  min-width: 0;\n\
  max-height: 34px;\n\
  overflow: auto;\n\
  overscroll-behavior: contain;\n\
}\n\
.mk-app .mk-draft-bar .mk-preview-kind,\n\
.mk-app .mk-draft-bar > .mk-edit-notice,\n\
.mk-app .mk-draft-bar > .mk-help { position: absolute; clip-path: inset(50%); }\n\
.mk-draft-bar .mk-preview:has(.mk-preview-note:not(:empty)) .mk-preview-stats { position: absolute; clip-path: inset(50%); }\n\
.mk-app .mk-draft-bar .mk-preview-note { font-size: var(--mt-t-meta); line-height: 1.25; }\n\
\n\
.mk-preview-stats {\n\
  display: flex;\n\
  gap: 8px;\n\
  align-items: center;\n\
  font-size: var(--mt-t-ui);\n\
  font-variant-numeric: tabular-nums;\n\
  white-space: nowrap;\n\
}\n\
\n\
.mk-preview-rate {\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-preview-stats b {\n\
  color: var(--mt-ink-2);\n\
  font-weight: 500;\n\
}\n\
\n\
.mk-app .mk-preview-kind {\n\
  flex: 0 0 auto;\n\
  padding: 1px 10px;\n\
  border-radius: var(--mt-r-pill);\n\
  background: var(--mt-surface);\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-meta);\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-preview-note {\n\
  flex: 1 1 200px;\n\
  min-width: 0;\n\
  max-width: 80ch;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-ui);\n\
}\n\
\n\
.mk-preview[data-state="ready"] .mk-preview-note {\n\
  color: var(--mt-ink);\n\
}\n\
\n\
.mk-preview[data-state="blocked"] .mk-preview-stats:not(:empty) + .mk-preview-note {\n\
  position: relative;\n\
  padding: 4px 10px 4px 28px;\n\
  border-radius: var(--mt-r-control);\n\
  background: var(--mt-warn-bg);\n\
  color: var(--mt-ink);\n\
}\n\
\n\
.mk-preview[data-state="blocked"] .mk-preview-stats:not(:empty) + .mk-preview-note::before {\n\
  content: "\\25B2";\n\
  position: absolute;\n\
  left: 10px;\n\
  top: 6px;\n\
  color: var(--mt-warn);\n\
  font-size: var(--mt-t-meta);\n\
}\n\
\n\
.mk-preview-stats:empty,\n\
.mk-preview-note:empty {\n\
  display: none;\n\
}\n\
\n\
.mk-measure .mk-help {\n\
  margin-top: 12px;\n\
  max-width: 80ch;\n\
}\n\
\n\
/* --- measurements table --- */\n\
\n\
.mk-table-summary {\n\
  margin-bottom: 12px;\n\
  max-width: 80ch;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-body);\n\
}\n\
\n\
.mk-table-wrap {\n\
  min-width: 0;\n\
  overflow: auto;\n\
}\n\
\n\
/* Set from JS only when the wrap can actually scroll, so the edge never claims\n\
   there is more to the right when there is not. */\n\
.mk-table-wrap[data-scrollable="true"] {\n\
  border-right: 1px solid var(--mt-line);\n\
}\n\
\n\
.mk-table-hint {\n\
  margin-top: 8px;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-body);\n\
}\n\
\n\
/* --- the way back from a delete --- */\n\
\n\
.mk-undo {\n\
  display: flex;\n\
  align-items: center;\n\
  flex-wrap: wrap;\n\
  gap: 8px 12px;\n\
  margin-bottom: 12px;\n\
  padding: 8px 8px 8px 14px;\n\
  border-radius: var(--mt-r-control);\n\
  background: var(--mt-surface);\n\
}\n\
\n\
.mk-undo[hidden] {\n\
  display: none;\n\
}\n\
\n\
.mk-undo-note {\n\
  flex: 1 1 220px;\n\
  font-size: var(--mt-t-body);\n\
}\n\
\n\
.mk-table {\n\
  width: 100%;\n\
  min-width: 900px;\n\
  border-collapse: collapse;\n\
  font-size: var(--mt-t-ui);\n\
  font-variant-numeric: tabular-nums;\n\
}\n\
\n\
.mk-table th,\n\
.mk-table td {\n\
  padding: 8px 10px;\n\
  border-bottom: 1px solid var(--mt-line);\n\
  text-align: left;\n\
  vertical-align: top;\n\
  white-space: pre-line;\n\
}\n\
\n\
.mk-table th {\n\
  position: sticky;\n\
  top: 0;\n\
  background: var(--mt-surface);\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-meta);\n\
  font-weight: 600;\n\
  white-space: nowrap;\n\
  z-index: 1;\n\
}\n\
\n\
.mk-table th.mk-num-head {\n\
  text-align: right;\n\
}\n\
\n\
/* 180px gives the phase note four or five words a line; without a floor the\n\
   auto layout handed it about 97px and seven lines for one sentence. */\n\
.mk-table .mk-phase-col {\n\
  min-width: 180px;\n\
}\n\
\n\
/* The dot and the row number are one label. */\n\
.mk-table td:first-child {\n\
  white-space: nowrap;\n\
}\n\
\n\
.mk-table .mk-roi-col {\n\
  min-width: 96px;\n\
}\n\
\n\
/* Edit and Delete are pinned, so what scrolls away is a number a reviewer can\n\
   scroll back to rather than the only way to fix a mistake. The background\n\
   has to be opaque and follow the row state, which is what --mk-row-bg\n\
   carries. */\n\
.mk-table .mk-action-col {\n\
  position: sticky;\n\
  right: 0;\n\
  background: var(--mk-row-bg, var(--mt-bg));\n\
  box-shadow: inset 1px 0 0 var(--mt-line);\n\
}\n\
\n\
.mk-table th.mk-action-col {\n\
  background: var(--mt-surface);\n\
  z-index: 2;\n\
}\n\
\n\
.mk-table td code {\n\
  font-family: var(--mk-mono);\n\
  font-size: var(--mt-t-meta);\n\
}\n\
\n\
/* pre, not nowrap: these cells hold a pixel line and a physical-unit line. */\n\
.mk-table .mk-num {\n\
  text-align: right;\n\
  white-space: pre;\n\
}\n\
\n\
.mk-table .mk-actions-cell {\n\
  display: flex;\n\
  gap: 6px;\n\
}\n\
\n\
.mk-table .mk-actions-cell button {\n\
  min-height: 32px;\n\
  padding: 0 10px;\n\
  font-size: var(--mt-t-meta);\n\
}\n\
\n\
/* Phase as coloured words in the --mk-tag-* text variants, which hold 4.6:1\n\
   on every row fill. The hue is never a fill (see the note at the top of this\n\
   file). */\n\
.mk-tag {\n\
  display: inline-block;\n\
  font-weight: 650;\n\
  white-space: nowrap;\n\
}\n\
\n\
.mk-tag[data-class="growth"] {\n\
  color: var(--mk-tag-growth);\n\
}\n\
\n\
.mk-tag[data-class="pause"] {\n\
  color: var(--mk-tag-pause);\n\
}\n\
\n\
.mk-tag[data-class="shrink"] {\n\
  color: var(--mk-tag-shrink);\n\
}\n\
\n\
.mk-tag[data-class="unclassified"] {\n\
  color: var(--mt-ink-2);\n\
}\n\
\n\
.mk-source-state {\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-meta);\n\
}\n\
\n\
.mk-source-state[data-authority="python"] {\n\
  color: var(--mt-ok);\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-empty {\n\
  max-width: 80ch;\n\
  padding: 4px 0;\n\
  font-size: var(--mt-t-body);\n\
}\n\
\n\
.mk-empty-title {\n\
  margin-bottom: 4px;\n\
  font-size: var(--mt-t-sub);\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-empty-body {\n\
  margin-bottom: 8px;\n\
  color: var(--mt-ink-2);\n\
}\n\
\n\
.mk-empty-routes {\n\
  display: grid;\n\
  gap: 4px;\n\
  margin: 0;\n\
  padding-left: 20px;\n\
}\n\
\n\
/* A record that cannot be measured at all says so here, as a plain warning\n\
   line. A prerequisite is not repeated: the status line under the steps\n\
   names it. */\n\
.mk-empty-blocker {\n\
  position: relative;\n\
  margin-top: 12px;\n\
  padding-left: 20px;\n\
}\n\
\n\
.mk-empty-blocker::before {\n\
  content: "\\25B2";\n\
  position: absolute;\n\
  left: 0;\n\
  top: .35em;\n\
  color: var(--mt-warn);\n\
  font-size: var(--mt-t-meta);\n\
}\n\
\n\
.mk-actions {\n\
  display: grid;\n\
  gap: 14px;\n\
  margin-top: 24px;\n\
  padding-top: 20px;\n\
  border-top: 1px solid var(--mt-line);\n\
}\n\
\n\
.mk-export-group {\n\
  display: flex;\n\
  flex-wrap: wrap;\n\
  gap: 8px;\n\
  align-items: center;\n\
}\n\
\n\
/* The group label says what the two buttons beside it are for: one pair is the\n\
   handoff Python applies, the other is a preview that is not the result. */\n\
.mk-export-group > span {\n\
  min-width: 112px;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-ui);\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-actions .mk-help {\n\
  max-width: 80ch;\n\
}\n\
\n\
.mk-apply-note {\n\
  max-width: 80ch;\n\
  font-size: var(--mt-t-body);\n\
}\n\
\n\
.mk-apply-note p {\n\
  margin-bottom: 6px;\n\
}\n\
\n\
.mk-apply-note ul {\n\
  display: grid;\n\
  gap: 4px;\n\
  margin: 0;\n\
  padding-left: 20px;\n\
  color: var(--mt-ink-2);\n\
}\n\
\n\
.mk-apply-note code {\n\
  color: var(--mt-ink);\n\
  overflow-wrap: anywhere;\n\
}\n\
\n\
.mk-apply-note .mk-command {\n\
  margin: 4px 0 2px;\n\
  padding: 8px 12px;\n\
  border-radius: var(--mt-r-control);\n\
  background: var(--mt-surface);\n\
  white-space: pre-wrap;\n\
  overflow-wrap: anywhere;\n\
}\n\
\n\
.mk-handoff {\n\
  margin-top: 16px;\n\
  padding: 14px;\n\
  border-radius: var(--mt-r-card);\n\
  background: var(--mt-surface);\n\
}\n\
\n\
.mk-handoff[hidden] {\n\
  display: none;\n\
}\n\
\n\
.mk-handoff h3 {\n\
  font-size: var(--mt-t-sub);\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-handoff-head {\n\
  display: flex;\n\
  align-items: center;\n\
  justify-content: space-between;\n\
  gap: 12px;\n\
  margin-bottom: 6px;\n\
}\n\
\n\
.mk-handoff p {\n\
  margin-bottom: 8px;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-body);\n\
}\n\
\n\
.mk-handoff textarea {\n\
  width: 100%;\n\
  min-height: 160px;\n\
  resize: vertical;\n\
  padding: 10px;\n\
  border: 1px solid var(--mk-border-firm);\n\
  border-radius: var(--mt-r-control);\n\
  background: var(--mt-bg);\n\
  font: var(--mt-t-meta)/1.45 var(--mk-mono);\n\
}\n\
\n\
/* The fatal page replaces .mk-app rather than sitting inside it, so it states\n\
   its own family and rhythm. */\n\
.mk-fatal {\n\
  max-width: 760px;\n\
  margin: 28px auto;\n\
  padding: 16px 18px;\n\
  border-radius: var(--mt-r-card);\n\
  background: var(--mt-bad-bg);\n\
  color: var(--mt-ink);\n\
  font-family: var(--mk-sans);\n\
  font-size: var(--mt-t-body);\n\
  line-height: 1.5;\n\
}\n\
\n\
.mk-fatal h1 {\n\
  margin: 0 0 6px;\n\
  font-size: var(--mt-t-section);\n\
  font-weight: 650;\n\
}\n\
\n\
.mk-fatal p {\n\
  margin: 0;\n\
  white-space: pre-wrap;\n\
}\n\
\n\
/* --- measurement overlay --- */\n\
\n\
.mk-scale {\n\
  margin-top: 8px;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-ui);\n\
}\n\
\n\
/* The stretch sits right under the image; when the grid is stretched it is\n\
   read at full strength, because it changes how every slope looks. */\n\
.mk-scale[data-stretched="true"] {\n\
  color: var(--mt-ink);\n\
}\n\
\n\
.mk-scale strong {\n\
  font-weight: 650;\n\
}\n\
\n\
.mk-notice {\n\
  margin-bottom: 12px;\n\
  padding: 10px 12px;\n\
  border-radius: var(--mt-r-control);\n\
  background: var(--mk-warn-soft);\n\
  color: var(--mk-warn);\n\
  font-size: var(--mt-t-body);\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-edit-notice {\n\
  margin-bottom: 16px;\n\
  padding: 10px 12px;\n\
  border-radius: var(--mt-r-control);\n\
  background: var(--mt-surface-2);\n\
  font-size: var(--mt-t-body);\n\
}\n\
\n\
/* The 10px phase dot that ties a row to its line on the canvas. Its hue is\n\
   the per-theme phase token rather than the canvas colour (light pause on\n\
   white was 2.85:1), so it holds 3:1 on every row fill in both themes. */\n\
.mk-swatch {\n\
  display: inline-block;\n\
  width: 10px;\n\
  height: 10px;\n\
  margin-right: 8px;\n\
  border-radius: 50%;\n\
  background: var(--mk-phase-unclassified);\n\
  vertical-align: 0;\n\
}\n\
\n\
.mk-swatch[data-class="growth"] {\n\
  background: var(--mk-phase-growth);\n\
}\n\
\n\
.mk-swatch[data-class="pause"] {\n\
  background: var(--mk-phase-pause);\n\
}\n\
\n\
.mk-swatch[data-class="shrink"] {\n\
  background: var(--mk-phase-shrink);\n\
}\n\
\n\
/* Each row state sets --mk-row-bg as well as background, because the pinned\n\
   Action cell has to paint the same colour over the columns sliding under it. */\n\
.mk-table tbody tr.mk-row {\n\
  --mk-row-bg: var(--mt-bg);\n\
  cursor: pointer;\n\
}\n\
\n\
.mk-table tbody tr.mk-row:hover {\n\
  --mk-row-bg: var(--mt-surface);\n\
  background: var(--mk-row-bg);\n\
}\n\
\n\
.mk-table tbody tr.mk-row.is-marked,\n\
.mk-table tbody tr.mk-row.is-editing {\n\
  --mk-row-bg: var(--mt-surface-2);\n\
  background: var(--mk-row-bg);\n\
}\n\
\n\
.mk-table tbody tr.mk-row.is-editing td:first-child {\n\
  font-weight: 650;\n\
}\n\
\n\
.mk-table tbody tr.mk-row:focus-visible {\n\
  outline: 2px solid var(--mt-focus);\n\
  outline-offset: -2px;\n\
}\n\
\n\
/* --- segments measured on another ROI --- */\n\
\n\
/* A measurement\'s endpoints are in its own ROI\'s axes, so it cannot be drawn on\n\
   this ROI\'s kymograph. The row stays, in secondary text, and says so. */\n\
.mk-table tbody tr.mk-row[data-elsewhere="true"] {\n\
  color: var(--mt-ink-2);\n\
}\n\
\n\
/* The dot is the row\'s link to a coloured line on the canvas. With no line to\n\
   link to it is drawn hollow. */\n\
.mk-table tbody tr[data-elsewhere="true"] .mk-swatch {\n\
  background: none;\n\
  box-shadow: inset 0 0 0 1.5px var(--mt-ink-3);\n\
}\n\
\n\
.mk-elsewhere-note {\n\
  display: block;\n\
  color: var(--mt-ink-3);\n\
  font-size: var(--mt-t-meta);\n\
  font-weight: 600;\n\
  white-space: nowrap;\n\
}\n\
\n\
/* --- narrow layouts --- */\n\
\n\
@media (max-width: 1000px) {\n\
  .mk-layout {\n\
    grid-template-columns: minmax(0, 1fr);\n\
    gap: 32px;\n\
  }\n\
\n\
  .mk-sidebar,\n\
  .mk-main,\n\
  .mk-context {\n\
    grid-column: 1;\n\
    grid-row: auto;\n\
  }\n\
\n\
  .mk-rois {\n\
    grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));\n\
    max-height: none;\n\
  }\n\
}\n\
\n\
@media (max-width: 700px) {\n\
  .mk-app {\n\
    --mk-gutter: 16px;\n\
    padding-top: 16px;\n\
  }\n\
\n\
  .mk-projection {\n\
    height: 220px;\n\
  }\n\
\n\
  .mk-kymograph {\n\
    height: 420px;\n\
  }\n\
}\n\
\n\
/* Below 560 px the row is circles only; the status line under it names the\n\
   current step, and each circle keeps its full name as its accessible name. */\n\
@media (max-width: 560px) {\n\
  .mk-step-list {\n\
    grid-template-columns: repeat(7, minmax(36px, 1fr));\n\
  }\n\
\n\
  .mk-step-label {\n\
    display: none;\n\
  }\n\
\n\
  .mk-app .mk-step {\n\
    padding: 4px 0;\n\
  }\n\
\n\
  .mk-step-list li + li::before {\n\
    top: 18px;\n\
  }\n\
}\n\
\n\
@media (max-width: 480px) {\n\
  .mk-toolbar,\n\
  .mk-toolbar-group,\n\
  .mk-form-row {\n\
    align-items: stretch;\n\
    flex-direction: column;\n\
  }\n\
\n\
  .mk-toolbar-group,\n\
  .mk-toolbar-group:first-child {\n\
    flex: 0 0 auto;\n\
    max-width: none;\n\
  }\n\
\n\
  .mk-control,\n\
  .mk-slider {\n\
    width: 100%;\n\
    max-width: none;\n\
  }\n\
\n\
  /* The column toolbar turns the slider\'s 160px flex-basis into a height. */\n\
  .mk-toolbar .mk-slider {\n\
    flex: 0 0 auto;\n\
  }\n\
\n\
  .mk-endpoints .mk-control {\n\
    flex: 1 1 auto;\n\
  }\n\
\n\
  .mk-export-group > span {\n\
    flex: 1 1 100%;\n\
  }\n\
\n\
  .mk-export-group button {\n\
    flex: 1 1 200px;\n\
  }\n\
\n\
  .mk-projection {\n\
    height: 200px;\n\
  }\n\
\n\
  /* At 390px the kymograph still has to be the tallest thing on the page. */\n\
  .mk-kymograph {\n\
    height: 400px;\n\
  }\n\
}\n\
\n\
@media (prefers-reduced-motion: reduce) {\n\
  *,\n\
  *::before,\n\
  *::after {\n\
    scroll-behavior: auto !important;\n\
    transition: none !important;\n\
    animation: none !important;\n\
  }\n\
}\n\
\n\
/* --- method disclosure and the identity footer --- */\n\
\n\
.mk-method {\n\
  margin-top: 20px;\n\
}\n\
\n\
.mk-method .mk-help {\n\
  margin-top: 8px;\n\
  max-width: 80ch;\n\
}\n\
\n\
/* The identity line every mtrack page ends with, in the gallery\'s form. */\n\
.mk-footer {\n\
  display: flex;\n\
  flex-wrap: wrap;\n\
  gap: 4px 16px;\n\
  margin-top: 40px;\n\
  padding-top: 16px;\n\
  border-top: 1px solid var(--mt-line);\n\
  color: var(--mt-ink-3);\n\
  font-size: var(--mt-t-meta);\n\
}\n\
\n\
.mk-footer span {\n\
  overflow-wrap: anywhere;\n\
}\n\
\n\
/* Inside the closed Details section the identity line is the last row. */\n\
.mk-context .mk-footer {\n\
  margin-top: 20px;\n\
}\n\
\n\
.mk-summary,\n\
.mk-context,\n\
.mk-method {\n\
  max-width: var(--mk-wide);\n\
  margin-left: auto;\n\
  margin-right: auto;\n\
}\n\
\n\
.mk-summary {\n\
  margin-top: 12px;\n\
  font-size: var(--mt-t-sub);\n\
  line-height: 1.45;\n\
  color: var(--mt-ink);\n\
}\n\
\n\
.mk-summary strong {\n\
  font-weight: 650;\n\
  font-variant-numeric: tabular-nums;\n\
}\n\
\n\
.mk-summary .mk-sep {\n\
  color: var(--mt-ink-3);\n\
}\n\
\n\
.mk-layout {\n\
  grid-template-columns: minmax(170px, 210px) minmax(0, 1fr) minmax(220px, 300px);\n\
  grid-template-areas: "side main movie";\n\
  gap: 24px 28px;\n\
  margin-top: 16px;\n\
}\n\
\n\
.mk-sidebar {\n\
  grid-area: side;\n\
  min-width: 0;\n\
}\n\
\n\
.mk-main {\n\
  grid-area: main;\n\
  gap: 20px;\n\
}\n\
\n\
.mk-movie {\n\
  grid-area: movie;\n\
  min-width: 0;\n\
}\n\
\n\
.mk-side-head,\n\
.mk-app .mk-panel-head {\n\
  margin-bottom: 8px;\n\
  font-size: var(--mt-t-meta);\n\
  font-weight: 650;\n\
  letter-spacing: .02em;\n\
  color: var(--mt-ink-2);\n\
}\n\
\n\
.mk-app .mk-movie-panel .mk-panel-head {\n\
  display: flex;\n\
  justify-content: space-between;\n\
  gap: 8px;\n\
}\n\
\n\
.mk-rois {\n\
  max-height: none;\n\
  gap: 6px;\n\
}\n\
\n\
.mk-app .mk-roi {\n\
  padding: 8px 10px;\n\
  gap: 2px 8px;\n\
}\n\
\n\
.mk-roi-result {\n\
  grid-column: 2 / -1;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-ui);\n\
  font-variant-numeric: tabular-nums;\n\
}\n\
\n\
/* The count and speed, then the tracked and drawn counts, each on its own line. */\n\
.mk-roi-line {\n\
  display: block;\n\
}\n\
\n\
.mk-kymo-card,\n\
.mk-results {\n\
  padding-top: 0;\n\
  border-top: 0;\n\
}\n\
\n\
.mk-kymo-card {\n\
  container: mk-kymo / inline-size;\n\
}\n\
\n\
/* A kymograph in a side panel (up to 719 px wide, Edit\'s full width at\n\
   660 x 725 included) keeps its count row to one line; the reasons streaks\n\
   were not measured stay in the row\'s tooltip. */\n\
@container mk-kymo (max-width: 719px) {\n\
  .mk-counts-why {\n\
    display: none;\n\
  }\n\
}\n\
\n\
.mk-kymo-head {\n\
  display: flex;\n\
  flex-wrap: wrap;\n\
  gap: 6px 12px;\n\
  align-items: center;\n\
  margin-bottom: 8px;\n\
}\n\
\n\
.mk-kymo-head > .mk-kymo-title {\n\
  flex: 1 1 auto;\n\
  min-width: 0;\n\
}\n\
\n\
.mk-kymo-head > p {\n\
  flex: 1 0 100%;\n\
  margin-top: 0;\n\
}\n\
\n\
/* Copy for chat and Copy for ImageJ: the line\'s two hand-offs. */\n\
.mk-line-actions {\n\
  display: flex;\n\
  flex: 0 0 auto;\n\
  flex-wrap: wrap;\n\
  gap: 8px;\n\
}\n\
\n\
.mk-app .mk-kymo-title {\n\
  font-size: var(--mt-t-sub);\n\
  font-weight: 650;\n\
}\n\
\n\
.mk-results-table td,\n\
.mk-results-table th {\n\
  white-space: nowrap;\n\
}\n\
\n\
.mk-results-table .mk-num {\n\
  font-variant-numeric: tabular-nums;\n\
}\n\
\n\
.mk-results-table tr.mk-row-dim td {\n\
  color: var(--mt-ink-3);\n\
}\n\
\n\
.mk-results-table tr[data-status="rejected"] td:first-child {\n\
  text-decoration: line-through;\n\
}\n\
\n\
.mk-row-actions {\n\
  display: flex;\n\
  gap: 6px;\n\
}\n\
\n\
.mk-app button.mk-row-btn {\n\
  min-height: 28px;\n\
  padding: 2px 10px;\n\
  font-size: var(--mt-t-meta);\n\
}\n\
\n\
.mk-state[data-state="auto"] {\n\
  background: var(--mt-surface-2);\n\
  color: var(--mt-ink-2);\n\
}\n\
\n\
.mk-state[data-state="weak"] {\n\
  background: transparent;\n\
  color: var(--mt-ink-3);\n\
}\n\
\n\
.mk-state[data-state="hand"] {\n\
  background: var(--mt-surface);\n\
  color: var(--mt-ink);\n\
}\n\
\n\
/* A piece of the tracked comet: outlined, beside its status. */\n\
.mk-state[data-state="tracked"] {\n\
  background: transparent;\n\
  color: var(--mt-ink);\n\
}\n\
\n\
.mk-cross {\n\
  margin-top: 8px;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-ui);\n\
  font-variant-numeric: tabular-nums;\n\
}\n\
\n\
.mk-empty-result {\n\
  padding: 16px;\n\
  border: 1px dashed var(--mt-line-control);\n\
  border-radius: var(--mt-r-card);\n\
}\n\
\n\
.mk-empty-title {\n\
  font-weight: 650;\n\
}\n\
\n\
.mk-closed-section {\n\
  margin-top: 24px;\n\
}\n\
\n\
.mk-closed-section > .mk-help,\n\
.mk-closed-section > p {\n\
  max-width: 72ch;\n\
  margin-top: 8px;\n\
}\n\
\n\
.mk-app .mk-status {\n\
  margin-top: 24px;\n\
  font-size: var(--mt-t-meta);\n\
}\n\
\n\
/* The panel the app opens in is about 832 px wide: paths across the top,\n\
   kymograph and movie side by side under them. */\n\
@media (max-width: 1100px) {\n\
  .mk-layout {\n\
    grid-template-columns: minmax(0, 1fr) minmax(180px, 230px);\n\
    grid-template-areas:\n\
      "side side"\n\
      "main movie";\n\
    gap: 16px 20px;\n\
  }\n\
\n\
  /* 230 px: in Edit a card\'s radio takes 26 px, and "10 streaks ·\n\
     17.3 µm/min" still fits on one line beside it. */\n\
  .mk-rois {\n\
    grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));\n\
  }\n\
}\n\
\n\
@media (max-width: 640px) {\n\
  .mk-layout {\n\
    grid-template-columns: minmax(0, 1fr);\n\
    grid-template-areas:\n\
      "side"\n\
      "main"\n\
      "movie";\n\
  }\n\
}\n\
\n\
/* A host side panel (860 px wide or less): tighter rows above the kymograph,\n\
   so at 660 x 725 the kymograph and the line picture both fit the first\n\
   screen. */\n\
@media (max-width: 860px) {\n\
  .mk-app .mk-summary {\n\
    margin-top: 6px;\n\
  }\n\
\n\
  .mk-app .mk-layout {\n\
    row-gap: 8px;\n\
    margin-top: 10px;\n\
  }\n\
\n\
  /* 12 px less above the kymograph: on a record whose line card has three\n\
     lines its bottom edge met the panel\'s at 660 x 725. */\n\
  .mk-app .mk-kymo-head {\n\
    row-gap: 4px;\n\
    margin-bottom: 6px;\n\
  }\n\
}\n\
\n\
.mk-results-wrap {\n\
  min-width: 0;\n\
  overflow-x: auto;\n\
}\n\
\n\
.mk-results-body {\n\
  container: mk-results / inline-size;\n\
}\n\
\n\
/* A narrow table keeps speed, direction and status. Duration, length and\n\
   quality move to the row\'s tooltip, and the direction words become an arrow\n\
   along the line (the words stay for screen readers and in the tooltip), so\n\
   no column hides past the edge of a panel. */\n\
.mk-app .mk-results-table {\n\
  min-width: 0;\n\
  width: auto;\n\
  border-collapse: collapse;\n\
  font-size: var(--mt-t-ui);\n\
  font-variant-numeric: tabular-nums;\n\
}\n\
\n\
.mk-app .mk-results-table th,\n\
.mk-app .mk-results-table td {\n\
  border-bottom: 1px solid var(--mt-line);\n\
}\n\
\n\
.mk-app .mk-results-table th {\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-meta);\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-app .mk-results-table th,\n\
.mk-app .mk-results-table td,\n\
.mk-app .mk-results-table .mk-num {\n\
  padding: 7px 16px 7px 0;\n\
  text-align: left;\n\
  vertical-align: middle;\n\
  background: transparent;\n\
}\n\
\n\
.mk-app .mk-results-table th:last-child,\n\
.mk-app .mk-results-table td:last-child {\n\
  padding-right: 0;\n\
}\n\
\n\
.mk-app .mk-results-table th {\n\
  background: transparent;\n\
  position: static;\n\
}\n\
\n\
.mk-app .mk-results-table tbody tr:hover td {\n\
  background: var(--mt-surface);\n\
}\n\
\n\
@container mk-results (max-width: 719px) {\n\
  .mk-app .mk-results-table .mk-col-minor {\n\
    display: none;\n\
  }\n\
\n\
  .mk-app .mk-results-table th,\n\
  .mk-app .mk-results-table td,\n\
  .mk-app .mk-results-table .mk-num {\n\
    padding-right: 8px;\n\
  }\n\
\n\
  .mk-app .mk-results-table th:last-child,\n\
  .mk-app .mk-results-table td:last-child {\n\
    white-space: normal;\n\
  }\n\
\n\
}\n\
\n\
@container mk-results (max-width: 360px) {\n\
  .mk-app .mk-results-table th,\n\
  .mk-app .mk-results-table td { white-space: normal; }\n\
}\n\
\n\
.mk-app .mk-movie-panel {\n\
  margin-top: 0;\n\
  padding-top: 0;\n\
  border-top: 0;\n\
}\n\
\n\
/* A fill identifies the selected line. */\n\
.mk-app .mk-roi {\n\
  grid-template-columns: minmax(0, 1fr) auto;\n\
}\n\
\n\
.mk-app .mk-roi-dot {\n\
  display: none;\n\
}\n\
\n\
.mk-app .mk-roi-result,\n\
.mk-app .mk-roi-warn {\n\
  grid-column: 1 / -1;\n\
}\n\
\n\
.mk-app .mk-roi .mk-roi-name {\n\
  grid-column: 1;\n\
}\n\
\n\
.mk-qc-alert {\n\
  max-width: var(--mk-wide);\n\
  margin: 8px auto 0;\n\
  padding: 0;\n\
  list-style: none;\n\
  color: var(--mt-warn);\n\
  font-size: var(--mt-t-ui);\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-qc-alert li {\n\
  display: flex;\n\
  gap: 8px;\n\
  align-items: baseline;\n\
}\n\
\n\
.mk-qc-alert .mk-glyph::before {\n\
  content: "\\25B2";\n\
  font-size: var(--mt-t-meta);\n\
}\n\
\n\
.mk-app .mk-kymo-unit {\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-ui);\n\
  font-weight: 400;\n\
}\n\
\n\
/* One row per path: streaks found, measured by direction, left out and why. */\n\
.mk-app .mk-line-counts {\n\
  margin: 2px 0 0;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-ui);\n\
  font-variant-numeric: tabular-nums;\n\
}\n\
.mk-app .mk-line-counts[hidden] { display: none; }\n\
\n\
/* ---- direction colours, legend, picking, export menu, edit rows ---- */\n\
\n\
/* Legend under the image: a line sample per key, in the key\'s colour and dash. */\n\
.mk-legend {\n\
  display: flex;\n\
  flex-wrap: wrap;\n\
  gap: 6px 18px;\n\
  align-items: center;\n\
  justify-content: space-between;\n\
  margin-top: 8px;\n\
  font-size: var(--mt-t-ui);\n\
  color: var(--mt-ink-2);\n\
}\n\
\n\
.mk-legend-keys {\n\
  display: flex;\n\
  flex-wrap: wrap;\n\
  gap: 6px 16px;\n\
  align-items: center;\n\
}\n\
\n\
.mk-key {\n\
  display: inline-flex;\n\
  gap: 6px;\n\
  align-items: center;\n\
  white-space: nowrap;\n\
}\n\
\n\
.mk-key-line {\n\
  display: inline-block;\n\
  flex: 0 0 auto;\n\
  width: 22px;\n\
  height: 0;\n\
  border-top: 3px solid currentColor;\n\
  vertical-align: middle;\n\
}\n\
\n\
.mk-key-line[data-dir="ba"] {\n\
  border-top-style: dashed;\n\
}\n\
\n\
.mk-key-line[data-dir="none"] {\n\
  border-top: 2px dotted #8a92a0;\n\
}\n\
\n\
/* A streak\'s end as the plot draws it: a white bar over a dark rim, on black. */\n\
.mk-key-end {\n\
  position: relative;\n\
  flex: 0 0 auto;\n\
  width: 18px;\n\
  height: 18px;\n\
  border-radius: 3px;\n\
  background: #090a0c;\n\
}\n\
.mk-key-end::after {\n\
  content: \'\';\n\
  position: absolute;\n\
  left: 3px;\n\
  top: 7px;\n\
  width: 12px;\n\
  height: 3px;\n\
  border-radius: 2px;\n\
  background: #ffffff;\n\
  box-shadow: 0 0 0 1px rgba(0, 0, 0, .8);\n\
}\n\
\n\
.mk-legend-switch {\n\
  display: inline-flex;\n\
  gap: 6px;\n\
  align-items: center;\n\
  font-size: var(--mt-t-ui);\n\
  color: var(--mt-ink);\n\
  cursor: pointer;\n\
}\n\
\n\
.mk-app .mk-results-table td.mk-dir-cell {\n\
  white-space: nowrap;\n\
}\n\
\n\
.mk-dir-cell .mk-key-line {\n\
  margin-right: 6px;\n\
}\n\
\n\
.mk-app .mk-results-table tbody tr {\n\
  cursor: pointer;\n\
}\n\
\n\
.mk-app .mk-results-table tbody tr[data-picked="true"] td {\n\
  background: var(--mt-surface-2);\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-roi-why {\n\
  grid-column: 1 / -1;\n\
  font-size: var(--mt-t-ui);\n\
  overflow-wrap: anywhere;\n\
}\n\
\n\
/* Line review and contrast controls. */\n\
.mk-control-row {\n\
  display: flex;\n\
  flex-wrap: wrap;\n\
  gap: 8px 12px;\n\
  align-items: center;\n\
}\n\
\n\
.mk-control-label {\n\
  min-width: 64px;\n\
  font-size: var(--mt-t-ui);\n\
  font-weight: 650;\n\
  color: var(--mt-ink);\n\
}\n\
\n\
.mk-streak-bar {\n\
  margin-bottom: 8px;\n\
  padding: 8px 0;\n\
  border-bottom: 1px solid var(--mt-line);\n\
}\n\
\n\
.mk-streak-bar .mk-help {\n\
  margin: 0;\n\
  font-size: var(--mt-t-ui);\n\
}\n\
\n\
.mk-streak-name {\n\
  font-size: var(--mt-t-ui);\n\
  font-weight: 600;\n\
  font-variant-numeric: tabular-nums;\n\
}\n\
\n\
.mk-app .mk-draft-bar[hidden] {\n\
  display: none;\n\
}\n\
\n\
/* One Export button; its three choices open under it. */\n\
.mk-export {\n\
  position: relative;\n\
}\n\
\n\
/* The host puts its own button over the page\'s top-right 100 x 40 px. The\n\
   header row ends 100 px from the window\'s right edge at every width: the\n\
   padding is what the page gutter (or the centring margin) leaves of it. */\n\
.mk-app .mk-header-row {\n\
  padding-right: max(0px, calc(100px - max(var(--mk-gutter), (100vw - var(--mk-wide)) / 2)));\n\
}\n\
\n\
.mk-app button.mk-help-toggle {\n\
  min-width: 30px;\n\
  padding-left: 8px;\n\
  padding-right: 8px;\n\
  font-size: var(--mt-t-sub);\n\
  font-weight: 650;\n\
}\n\
\n\
.mk-export-menu {\n\
  position: absolute;\n\
  z-index: 20;\n\
  top: calc(100% + 6px);\n\
  right: 0;\n\
  display: flex;\n\
  flex-direction: column;\n\
  gap: 4px;\n\
  min-width: 160px;\n\
  padding: 6px;\n\
  border: 1px solid var(--mt-line);\n\
  border-radius: var(--mt-r-control);\n\
  background: var(--mt-bg);\n\
  box-shadow: var(--mt-shadow-pop);\n\
}\n\
\n\
.mk-export-menu[hidden] {\n\
  display: none;\n\
}\n\
\n\
.mk-popover {\n\
  position: fixed;\n\
  z-index: 21;\n\
  display: grid;\n\
  gap: 4px;\n\
  max-width: calc(100vw - 16px);\n\
  max-height: calc(100dvh - 52px);\n\
  overflow: auto;\n\
  padding: 6px;\n\
  border: 1px solid var(--mt-line);\n\
  border-radius: var(--mt-r-control);\n\
  background: var(--mt-bg);\n\
  box-shadow: var(--mt-shadow-pop);\n\
}\n\
\n\
.mk-popover[hidden] { display: none; }\n\
.mk-app .mk-fiji-menu button { justify-content: flex-start; text-align: left; }\n\
.mk-app .mk-fiji-menu .mk-fiji-note { margin: 0 8px 4px; max-width: 260px; }\n\
\n\
.mk-app button.mk-export-choice {\n\
  justify-content: flex-start;\n\
  width: 100%;\n\
  text-align: left;\n\
}\n\
\n\
.mk-handoff-img {\n\
  display: block;\n\
  max-width: 100%;\n\
  margin-top: 8px;\n\
}\n\
\n\
.mk-endpoints-details > summary {\n\
  cursor: pointer;\n\
  font-size: var(--mt-t-ui);\n\
  font-weight: 600;\n\
}\n\
\n\
.mk-toolbar-group > select {\n\
  align-self: end;\n\
}\n\
\n\
.mk-key-line[data-dir="phase"] {\n\
  border-top-style: solid;\n\
}\n\
\n\
/* ───────────────────── the panel ─────────────────────\n\
   The kymograph page as a side panel, with the tracks viewer\'s rows: title\n\
   36 / tool strip 40 / status line 26 / the\n\
   pictures (all the rest) / playback 36 / the drawer\'s tabs 32.\n\
   Under 560 px of height the strip is a 44 px rail at the pictures\' left,\n\
   the title shares its row with the status line, and the drawer is a sheet\n\
   over the pictures\' right side. The host draws its own button over the\n\
   top-right 100 x 40 px; nothing of ours is there. */\n\
html:has(> body > .mk-app.mk-pnl), body:has(> .mk-app.mk-pnl) { height: 100%; overflow: hidden; }\n\
.mk-app.mk-pnl {\n\
  --mk-gutter: 12px;\n\
  position: relative;\n\
  display: grid;\n\
  grid-template-columns: minmax(0, 1fr);\n\
  grid-template-rows: auto auto auto auto auto minmax(0, 1fr) auto auto;\n\
  grid-template-areas: "title" "warn" "tools" "status" "handoff" "stage" "slider" "drawer";\n\
  height: 100vh;\n\
  height: 100dvh;\n\
  min-height: 0;\n\
  padding: 0;\n\
  overflow: hidden;\n\
  font-size: var(--mt-t-ui);\n\
}\n\
\n\
/* Standalone publication demos reserve a row below the viewer for source credit. */\n\
html:has(> body > #mtrack-publication-attribution),\n\
body:has(> #mtrack-publication-attribution) {\n\
  height: auto;\n\
  overflow: visible;\n\
}\n\
body:has(> #mtrack-publication-attribution) {\n\
  display: grid;\n\
  grid-template-rows: minmax(429px, 1fr) auto;\n\
  min-height: 100dvh;\n\
}\n\
body:has(> #mtrack-publication-attribution) > .mk-app.mk-pnl {\n\
  height: 100%;\n\
}\n\
\n\
.mk-pnl > .mk-header { grid-area: title; }\n\
.mk-pnl > .mk-qc-alert { grid-area: warn; }\n\
.mk-pnl > .mk-toolstrip { grid-area: tools; }\n\
.mk-pnl > .mk-statusline { grid-area: status; }\n\
.mk-pnl > .mk-handoff { grid-area: handoff; }\n\
.mk-pnl > .mk-stage { grid-area: stage; }\n\
.mk-pnl > .mk-movie-transport { grid-area: slider; }\n\
.mk-pnl > .mk-drawer { grid-area: drawer; }\n\
.mk-app.mk-pnl .mk-header,\n\
.mk-app.mk-pnl .mk-status { max-width: none; margin: 0; }\n\
\n\
/* Icons: one stroked path each, drawn in the button\'s text colour. */\n\
.mk-pnl [data-icon]::before {\n\
  content: \'\';\n\
  flex: none;\n\
  width: 18px;\n\
  height: 18px;\n\
  background: currentColor;\n\
  -webkit-mask: var(--mk-icon) center / 18px 18px no-repeat;\n\
  mask: var(--mk-icon) center / 18px 18px no-repeat;\n\
}\n\
.mk-pnl [data-icon="enlarge"] { --mk-icon: url("data:image/svg+xml,%3Csvg%20xmlns=\'http://www.w3.org/2000/svg\'%20viewBox=\'0%200%2018%2018\'%3E%3Cpath%20d=\'M3%207V3h4m4%200h4v4m0%204v4h-4m-4%200H3v-4\'%20fill=\'none\'%20stroke=\'black\'%20stroke-width=\'1.6\'%20stroke-linecap=\'round\'%20stroke-linejoin=\'round\'/%3E%3C/svg%3E"); }\n\
.mk-pnl [data-icon="shrink"] { --mk-icon: url("data:image/svg+xml,%3Csvg%20xmlns=\'http://www.w3.org/2000/svg\'%20viewBox=\'0%200%2018%2018\'%3E%3Cpath%20d=\'M3%207h4V3m4%200v4h4m0%204h-4v4m-4%200v-4H3\'%20fill=\'none\'%20stroke=\'black\'%20stroke-width=\'1.6\'%20stroke-linecap=\'round\'%20stroke-linejoin=\'round\'/%3E%3C/svg%3E"); }\n\
.mk-pnl [data-icon="pick"] { --mk-icon: url("data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2018%2018%22%3E%3Cpath%20d%3D%22M4%202.5l10%207-5%20.7-2.5%204.8z%22%20fill%3D%22none%22%20stroke%3D%22black%22%20stroke-width%3D%221.6%22%20stroke-linecap%3D%22round%22%20stroke-linejoin%3D%22round%22%2F%3E%3C%2Fsvg%3E"); }\n\
.mk-pnl [data-icon="streak"] { --mk-icon: url("data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2018%2018%22%3E%3Cpath%20d%3D%22M3%2014l3-6%203%203%205-7M3%2016h12%22%20fill%3D%22none%22%20stroke%3D%22black%22%20stroke-width%3D%221.6%22%20stroke-linecap%3D%22round%22%20stroke-linejoin%3D%22round%22%2F%3E%3C%2Fsvg%3E"); }\n\
.mk-pnl [data-icon="line"] { --mk-icon: url("data:image/svg+xml,%3Csvg%20xmlns=%22http://www.w3.org/2000/svg%22%20viewBox=%220%200%2018%2018%22%3E%3Cpath%20d=%22M3%2014l12-10M2%2013v2h2m10-12h2v2%22%20fill=%22none%22%20stroke=%22black%22%20stroke-width=%221.6%22/%3E%3C/svg%3E"); }\n\
.mk-pnl [data-icon="undo"] { --mk-icon: url("data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2018%2018%22%3E%3Cpath%20d%3D%22M7%204L3%208l4%204M3%208h8a4%204%200%20010%208H8%22%20fill%3D%22none%22%20stroke%3D%22black%22%20stroke-width%3D%221.6%22%20stroke-linecap%3D%22round%22%20stroke-linejoin%3D%22round%22%2F%3E%3C%2Fsvg%3E"); }\n\
.mk-pnl [data-icon="layers"] { --mk-icon: url("data:image/svg+xml,%3Csvg%20xmlns=\'http://www.w3.org/2000/svg\'%20viewBox=\'0%200%2018%2018\'%3E%3Cpath%20d=\'M9%202.5%2016%206l-7%203.5L2%206zM2%209.5%209%2013l7-3.5M2%2013l7%203.5%207-3.5\'%20fill=\'none\'%20stroke=\'black\'%20stroke-width=\'1.6\'%20stroke-linecap=\'round\'%20stroke-linejoin=\'round\'/%3E%3C/svg%3E"); }\n\
.mk-pnl [data-icon="fiji"] { --mk-icon: url("data:image/svg+xml,%3Csvg%20xmlns=\'http://www.w3.org/2000/svg\'%20viewBox=\'0%200%2018%2018\'%3E%3Cpath%20d=\'M6%206h9v9H6zM12%206V3H3v9h3\'%20fill=\'none\'%20stroke=\'black\'%20stroke-width=\'1.6\'%20stroke-linecap=\'round\'%20stroke-linejoin=\'round\'/%3E%3C/svg%3E"); }\n\
.mk-pnl [data-icon="results"] { --mk-icon: url("data:image/svg+xml,%3Csvg%20xmlns=\'http://www.w3.org/2000/svg\'%20viewBox=\'0%200%2018%2018\'%3E%3Cpath%20d=\'M2.5%203.5h13v11h-13zM2.5%207.5h13M2.5%2011h13M7%207.5v7\'%20fill=\'none\'%20stroke=\'black\'%20stroke-width=\'1.6\'%20stroke-linecap=\'round\'%20stroke-linejoin=\'round\'/%3E%3C/svg%3E"); }\n\
.mk-pnl [data-icon="chat"] { --mk-icon: url("data:image/svg+xml,%3Csvg%20xmlns=\'http://www.w3.org/2000/svg\'%20viewBox=\'0%200%2018%2018\'%3E%3Cpath%20d=\'M3%203.5h12v8.5H8l-3.5%203v-3H3z\'%20fill=\'none\'%20stroke=\'black\'%20stroke-width=\'1.6\'%20stroke-linecap=\'round\'%20stroke-linejoin=\'round\'/%3E%3C/svg%3E"); }\n\
\n\
/* ── title row ── */\n\
.mk-app.mk-pnl .mk-header-row {\n\
  display: flex;\n\
  align-items: center;\n\
  justify-content: flex-start;\n\
  gap: var(--mt-s2);\n\
  height: 36px;\n\
  margin: 0;\n\
  padding: 0 100px 0 var(--mk-gutter);\n\
  min-width: 0;\n\
}\n\
.mk-app.mk-pnl .mk-title {\n\
  flex: 0 1 auto;\n\
  min-width: 0;\n\
  font-size: var(--mt-t-body);\n\
  font-weight: 600;\n\
  line-height: 36px;\n\
  letter-spacing: 0;\n\
  white-space: nowrap;\n\
  overflow: hidden;\n\
  text-overflow: ellipsis;\n\
  overflow-wrap: normal;\n\
}\n\
.mk-app.mk-pnl button.mk-summary-chip {\n\
  flex: 0 0 auto;\n\
  max-width: min(100% - 90px, 24rem);\n\
  min-width: 0;\n\
  height: 28px;\n\
  min-height: 28px;\n\
  padding: 0 var(--mt-s2);\n\
  border: none;\n\
  background: transparent;\n\
  color: var(--mt-ink);\n\
  font-size: var(--mt-t-ui);\n\
  font-weight: 600;\n\
  font-variant-numeric: tabular-nums;\n\
  white-space: nowrap;\n\
  overflow: hidden;\n\
  text-overflow: ellipsis;\n\
}\n\
.mk-app.mk-pnl button.mk-summary-chip:hover { background: var(--mt-surface); }\n\
.mk-app.mk-pnl .mk-header-actions { flex: none; gap: 2px; margin: 0 0 0 auto; }\n\
.mk-app.mk-pnl .mk-header-actions button { min-height: 28px; height: 28px; padding: 0 var(--mt-s2); }\n\
\n\
/* ── warning line: one 24 px line; each warning\'s whole text is its tooltip ── */\n\
.mk-app.mk-pnl > .mk-qc-alert {\n\
  display: flex;\n\
  gap: var(--mt-s3);\n\
  height: 24px;\n\
  margin: 0 var(--mk-gutter) var(--mt-s1);\n\
  padding: 0 var(--mt-s2);\n\
  overflow: hidden;\n\
  white-space: nowrap;\n\
  font-size: var(--mt-t-meta);\n\
  line-height: 24px;\n\
}\n\
.mk-app.mk-pnl > .mk-qc-alert li { flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; }\n\
\n\
/* ── tools and handoffs ── */\n\
.mk-pnl > .mk-toolstrip {\n\
  display: flex;\n\
  align-items: center;\n\
  gap: var(--mt-s2);\n\
  height: 40px;\n\
  min-width: 0;\n\
  padding: 0 var(--mt-s2);\n\
  background: var(--mt-surface);\n\
  border-top: 1px solid var(--mt-line);\n\
  border-bottom: 1px solid var(--mt-line);\n\
}\n\
.mk-pnl .mk-tgroup { display: flex; align-items: center; gap: 2px; min-width: 0; }\n\
.mk-pnl .mk-tgroup.mk-tright { margin-left: auto; gap: var(--mt-s1); }\n\
.mk-app.mk-pnl .mk-toolstrip button {\n\
  display: inline-flex;\n\
  align-items: center;\n\
  justify-content: center;\n\
  gap: 6px;\n\
  height: 32px;\n\
  min-height: 32px;\n\
  padding: 0 10px;\n\
  font-size: var(--mt-t-ui);\n\
  white-space: nowrap;\n\
}\n\
.mk-app.mk-pnl .mk-toolstrip button:not(.mk-btn-primary) {\n\
  border-color: transparent;\n\
  background: transparent;\n\
  color: var(--mt-ink);\n\
}\n\
.mk-app.mk-pnl .mk-toolstrip button:not(.mk-btn-primary):hover:not(:disabled) { background: var(--mt-surface-2); }\n\
.mk-app.mk-pnl .mk-toolstrip button[data-tool][aria-pressed="true"],\n\
.mk-app.mk-pnl .mk-toolstrip button[aria-expanded="true"] {\n\
  background: var(--mt-surface-2);\n\
  color: var(--mt-ink);\n\
  font-weight: 600;\n\
}\n\
@media (max-width: 619px), (max-height: 559px) {\n\
  .mk-app.mk-pnl .mk-toolstrip .mk-tright .mk-tool-label { display: none; }\n\
}\n\
.mk-app.mk-pnl .mk-toolstrip button[data-icon="undo"] > .mk-tool-label { display: none; }\n\
@media (min-width: 620px) and (min-height: 560px) {\n\
  .mk-app.mk-pnl .mk-toolstrip button.mk-copy-chat::before { display: none; }\n\
}\n\
.mk-app.mk-pnl .mk-toolstrip button.mk-rail-drawer { display: none; }\n\
\n\
/* ── status line: the cursor, the reply to the last action, the hint ── */\n\
.mk-pnl > .mk-statusline {\n\
  display: flex;\n\
  align-items: center;\n\
  gap: var(--mt-s3);\n\
  height: 26px;\n\
  min-width: 0;\n\
  padding: 0 var(--mk-gutter);\n\
  overflow: hidden;\n\
  white-space: nowrap;\n\
  font-size: var(--mt-t-meta);\n\
  line-height: 24px;\n\
  color: var(--mt-ink-2);\n\
  font-variant-numeric: tabular-nums;\n\
  background: var(--mt-bg);\n\
  border-bottom: 1px solid var(--mt-line);\n\
}\n\
.mk-pnl .mk-st-cursor { flex: none; color: var(--mt-ink); }\n\
.mk-pnl .mk-st-cursor, .mk-pnl .mk-statusline > .mk-readout { order: -1; }\n\
.mk-pnl .mk-st-cursor:empty,\n\
.mk-pnl .mk-st-say:empty { display: none; }\n\
.mk-app.mk-pnl .mk-statusline > .mk-readout {\n\
  flex: none;\n\
  display: flex;\n\
  gap: var(--mt-s2);\n\
  margin: 0;\n\
  padding: 0;\n\
  font-size: var(--mt-t-meta);\n\
  color: var(--mt-ink);\n\
}\n\
.mk-app.mk-pnl .mk-statusline > .mk-readout:empty { display: none; }\n\
.mk-pnl .mk-st-say { flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; color: var(--mt-ink); font-weight: 600; }\n\
.mk-app.mk-pnl .mk-statusline > .mk-notice {\n\
  flex: 0 1 auto;\n\
  min-width: 0;\n\
  margin: 0;\n\
  padding: 0 4px;\n\
  border: none;\n\
  background: var(--mk-warn-soft);\n\
  font-size: var(--mt-t-meta);\n\
  overflow: hidden;\n\
  text-overflow: ellipsis;\n\
}\n\
.mk-app.mk-pnl .mk-statusline > .mk-notice[hidden] { display: none; }\n\
.mk-pnl[data-tool="line"] > .mk-statusline:has(> .mk-notice:not([hidden])) {\n\
  height: auto;\n\
  min-height: 26px;\n\
  flex-wrap: wrap;\n\
  row-gap: 0;\n\
}\n\
.mk-pnl .mk-st-hint { flex: 1 1 auto; min-width: 0; display: flex; gap: var(--mt-s2); overflow: hidden; }\n\
.mk-app.mk-pnl .mk-st-hint > * {\n\
  flex: 0 1 auto;\n\
  min-width: 0;\n\
  margin: 0;\n\
  font-size: var(--mt-t-meta);\n\
  line-height: 24px;\n\
  white-space: nowrap;\n\
  overflow: hidden;\n\
  text-overflow: ellipsis;\n\
}\n\
.mk-app.mk-pnl .mk-st-hint > .mk-kymo-title { font-weight: 600; color: var(--mt-ink); }\n\
.mk-app.mk-pnl .mk-st-hint > .mk-kymo-title * { font-size: inherit; }\n\
.mk-app.mk-pnl .mk-st-hint > [hidden] { display: none; }\n\
\n\
/* Keep decisions together and give them space before cursor coordinates. */\n\
.mk-pnl .mk-statusline .mk-pick,\n\
.mk-pnl .mk-line-chip {\n\
  display: flex;\n\
  align-items: center;\n\
  gap: 4px;\n\
  min-width: 0;\n\
  margin: 0;\n\
}\n\
.mk-pnl .mk-statusline [hidden] { display: none; }\n\
.mk-pnl .mk-statusline .mk-pick { padding: 0; border: 0; }\n\
.mk-pnl .mk-line-chip { flex: none; }\n\
.mk-pnl .mk-line-switches {\n\
  display: flex;\n\
  flex: 0 1 auto;\n\
  min-width: 0;\n\
  max-width: 32%;\n\
  gap: 2px;\n\
  overflow-x: auto;\n\
  scrollbar-width: none;\n\
}\n\
.mk-app.mk-pnl .mk-statusline :is(.mk-line-switches, .mk-line-chip) button {\n\
  flex: none;\n\
  border-color: transparent;\n\
  background: var(--mt-surface);\n\
}\n\
.mk-app.mk-pnl .mk-statusline :is(.mk-line-switches, .mk-line-chip) button:hover,\n\
.mk-app.mk-pnl .mk-statusline .mk-line-switches button[aria-pressed="true"] {\n\
  background: var(--mt-surface-2);\n\
}\n\
.mk-app.mk-pnl .mk-statusline .mk-line-switches button[aria-pressed="true"] { font-weight: 700; }\n\
.mk-pnl .mk-statusline:has(.mk-line-switches:not([hidden])) .mk-kymo-title,\n\
.mk-pnl .mk-statusline:has(.mk-line-chip:not([hidden])) .mk-kymo-title,\n\
.mk-pnl .mk-statusline.mk-line-prompt .mk-chip-name { display: none; }\n\
/* In the line tool, the selected switch already names the proposed line.\n\
   Keep room for the editing instruction alongside the review actions. */\n\
.mk-pnl[data-tool="line"] .mk-statusline:has(.mk-line-switches:not([hidden])) .mk-chip-name { display: none; }\n\
.mk-pnl .mk-statusline .mk-streak-name {\n\
  overflow: hidden;\n\
  text-overflow: ellipsis;\n\
  color: var(--mt-ink);\n\
  font-weight: 600;\n\
}\n\
.mk-pnl .mk-statusline .mk-btn-row { display: flex; flex-wrap: nowrap; gap: 2px; margin: 0; }\n\
.mk-app.mk-pnl .mk-statusline button { height: 22px; min-height: 22px; padding: 0 6px; font-size: var(--mt-t-meta); }\n\
.mk-pnl .mk-st-draft { font-weight: 600; }\n\
.mk-pnl .mk-st-draft:empty { display: none; }\n\
.mk-pnl .mk-statusline:has(.mk-st-draft:not(:empty)) .mk-st-hint,\n\
.mk-pnl .mk-statusline:has(.mk-pick:not([hidden])) .mk-st-hint,\n\
.mk-pnl .mk-statusline.mk-status-priority .mk-st-hint { display: none; }\n\
.mk-pnl .mk-statusline.mk-line-prompt .mk-pick { display: none; }\n\
.mk-pnl .mk-statusline:has(.mk-pick:not([hidden]), .mk-line-chip:not([hidden]), .mk-st-draft:not(:empty), .mk-notice:not([hidden])),\n\
.mk-pnl .mk-statusline.mk-status-priority { gap: var(--mt-s2); }\n\
.mk-pnl .mk-statusline:has(.mk-pick:not([hidden]), .mk-line-chip:not([hidden]), .mk-st-draft:not(:empty), .mk-notice:not([hidden])) > .mk-st-cursor,\n\
.mk-pnl .mk-statusline:has(.mk-pick:not([hidden]), .mk-line-chip:not([hidden]), .mk-st-draft:not(:empty), .mk-notice:not([hidden])) > .mk-readout,\n\
.mk-pnl .mk-statusline.mk-status-priority > .mk-st-cursor,\n\
.mk-pnl .mk-statusline.mk-status-priority > .mk-readout { display: none; }\n\
\n\
.mk-app.mk-pnl .mk-decide-row .mk-control { display: flex; flex-direction: row; align-items: center; gap: 6px; margin: 0; }\n\
.mk-app.mk-pnl .mk-decide-row .mk-btn-row { display: flex; gap: var(--mt-s1); margin: 0; }\n\
.mk-app.mk-pnl .mk-endpoints-details > summary { padding: 2px 0; font-size: var(--mt-t-ui); }\n\
.mk-app.mk-pnl .mk-endpoints { margin: 0; padding: 0; border: none; }\n\
.mk-app.mk-pnl .mk-form-row { display: flex; flex-wrap: wrap; gap: var(--mt-s1) var(--mt-s3); margin: 0; }\n\
.mk-app.mk-pnl .mk-form-row input { width: 5.5rem; }\n\
\n\
/* ── handoff: the copy-out panel when the clipboard is refused ── */\n\
.mk-app.mk-pnl > .mk-handoff { max-height: 40vh; overflow-y: auto; margin: 0; }\n\
\n\
/* ── the pictures: the kymograph fills the room; the movie beside or inset ── */\n\
.mk-app.mk-pnl > .mk-stage {\n\
  --mk-movie-column: clamp(160px, 34cqw, 300px);\n\
  --mk-movie-row: clamp(208px, 31cqh, 260px);\n\
  --mk-enlarged-strip: clamp(132px, 30cqh, 190px);\n\
  position: relative;\n\
  min-width: 0;\n\
  min-height: 0;\n\
  overflow: hidden;\n\
  background: var(--mt-matte);\n\
  container: mkstage / size;\n\
}\n\
.mk-app.mk-pnl .mk-stage > .mk-kymo-card {\n\
  position: absolute;\n\
  inset: 0;\n\
  margin: 0;\n\
  padding: 0;\n\
  border: none;\n\
  border-radius: 0;\n\
  background: var(--mt-matte);\n\
  box-shadow: none;\n\
}\n\
.mk-app.mk-pnl .mk-kymo-card .mk-kymo-wrap,\n\
.mk-app.mk-pnl .mk-kymo-card .mk-canvas-wrap { position: absolute; inset: 0; margin: 0; border-radius: 0; }\n\
html .mk-app.mk-pnl canvas.mk-kymograph { width: 100% !important; height: 100% !important; }\n\
.mk-app.mk-pnl .mk-movie-sweep {\n\
  position: absolute;\n\
  border-top: 1px solid #fff;\n\
  box-shadow: 0 -1px 0 rgba(0, 0, 0, .6);\n\
  pointer-events: none;\n\
}\n\
.mk-app.mk-pnl .mk-movie-sweep[data-playing] { background: rgba(9, 10, 12, .68); }\n\
\n\
/* The inset: the line\'s box on the movie, in the kymograph\'s top-right\n\
   corner; a click enlarges it. */\n\
.mk-app.mk-pnl .mk-stage > .mk-movie-panel {\n\
  --mk-film-side: 0px;\n\
  --mk-film-top: 0px;\n\
  --mk-inset: 1;\n\
  --mk-zoom: line;\n\
  position: absolute;\n\
  top: var(--mk-inset-top, var(--mt-s2));\n\
  right: var(--mk-inset-right, var(--mt-s2));\n\
  left: var(--mk-inset-left, auto);\n\
  z-index: 2;\n\
  display: grid;\n\
  grid-template-rows: auto auto minmax(0, 1fr);\n\
  width: var(--mk-inset-width, clamp(122px, 30cqw, 220px));\n\
  height: var(--mk-inset-height, clamp(130px, 30cqh, 200px));\n\
  margin: 0;\n\
  padding: 0;\n\
  overflow: hidden;\n\
  background: var(--mt-matte);\n\
  border: 1px solid rgba(255, 255, 255, .45);\n\
  border-radius: var(--mt-r-control);\n\
  box-shadow: var(--mt-shadow-pop);\n\
  cursor: zoom-in;\n\
}\n\
.mk-app.mk-pnl .mk-movie-panel > .mk-panel-head,\n\
.mk-app.mk-pnl .mk-movie-panel > .mk-movie-bar { display: none; }\n\
.mk-app.mk-pnl .mk-movie-panel > .mk-canvas-wrap { grid-row: 3; position: relative; min-height: 0; border-radius: 0; }\n\
.mk-app.mk-pnl .mk-movie-caption {\n\
  position: absolute;\n\
  bottom: calc(var(--mk-film-top) + 4px);\n\
  left: calc(var(--mk-film-side) + 4px);\n\
  max-width: calc(100% - 2 * var(--mk-film-side) - 8px);\n\
  padding: 2px 5px;\n\
  background: rgba(0, 0, 0, .76);\n\
  color: #fff;\n\
  font-size: var(--mt-t-meta);\n\
  font-variant-numeric: tabular-nums;\n\
  line-height: 17px;\n\
  pointer-events: none;\n\
}\n\
.mk-app.mk-pnl .mk-movie-caption > span:not([hidden]) { display: block; }\n\
.mk-app.mk-pnl button.mk-movie-toggle {\n\
  position: absolute;\n\
  display: grid;\n\
  place-items: center;\n\
  top: calc(var(--mk-film-top) + 4px);\n\
  right: calc(var(--mk-film-side) + 4px);\n\
  width: 30px;\n\
  height: 30px;\n\
  min-height: 30px;\n\
  padding: 0;\n\
  background: var(--mt-bg);\n\
  color: var(--mt-ink);\n\
}\n\
.mk-app.mk-pnl button.mk-movie-toggle:hover { background: var(--mt-surface-2); }\n\
html .mk-app.mk-pnl canvas.mk-projection {\n\
  --mk-zoom: inherit;\n\
  width: 100% !important;\n\
  height: 100% !important;\n\
  aspect-ratio: auto !important;\n\
  margin: 0 !important;\n\
}\n\
.mk-app.mk-pnl .mk-movie-panel > .mk-panel-head {\n\
  grid-row: 1;\n\
  align-items: baseline;\n\
  justify-content: space-between;\n\
  gap: var(--mt-s2);\n\
  margin: 0;\n\
  padding: 2px var(--mt-s2);\n\
  background: var(--mt-bg);\n\
  font-size: var(--mt-t-meta);\n\
  font-weight: 600;\n\
}\n\
.mk-app.mk-pnl .mk-movie-panel > .mk-movie-bar {\n\
  grid-row: 2;\n\
  flex-wrap: wrap;\n\
  align-items: center;\n\
  gap: var(--mt-s1) var(--mt-s2);\n\
  padding: 2px var(--mt-s2) var(--mt-s1);\n\
  background: var(--mt-bg);\n\
  border-bottom: 1px solid var(--mt-line);\n\
}\n\
.mk-app.mk-pnl .mk-movie-bar > .mk-move { display: flex; flex-wrap: wrap; align-items: center; gap: var(--mt-s1) var(--mt-s2); min-width: 0; flex: 0 1 auto; margin: 0; }\n\
.mk-app.mk-pnl .mk-movie-bar > .mk-move[hidden] { display: none; }\n\
.mk-app.mk-pnl .mk-movie-bar button { height: 30px; min-height: 30px; padding: 0 10px; }\n\
.mk-app.mk-pnl .mk-movie-bar .mk-btn-row { display: flex; flex-wrap: wrap; gap: var(--mt-s1); margin: 0; }\n\
.mk-app.mk-pnl .mk-movie-panel:has(canvas[data-moving]) .mk-movie-toggle { display: none; }\n\
\n\
/* Line editing uses the full stage. An enlarged movie leaves the plot and\n\
   its time cursor below it. */\n\
.mk-app.mk-pnl[data-movie="big"] .mk-stage > .mk-movie-panel,\n\
.mk-app.mk-pnl .mk-stage > .mk-movie-panel:has(canvas[data-moving]) {\n\
  --mk-inset: 0;\n\
  --mk-zoom: movie;\n\
  inset: 0;\n\
  z-index: 4;\n\
  width: auto;\n\
  height: auto;\n\
  border: none;\n\
  border-radius: 0;\n\
  box-shadow: none;\n\
  cursor: auto;\n\
}\n\
.mk-app.mk-pnl[data-movie="big"] .mk-stage:not(:has(canvas[data-moving])) > .mk-movie-panel {\n\
  bottom: var(--mk-enlarged-strip);\n\
}\n\
.mk-app.mk-pnl[data-movie="big"] .mk-stage:not(:has(canvas[data-moving])) > .mk-kymo-card {\n\
  top: calc(100% - var(--mk-enlarged-strip));\n\
}\n\
.mk-app.mk-pnl .mk-movie-panel:has(canvas[data-moving]) > .mk-panel-head,\n\
.mk-app.mk-pnl .mk-movie-panel:has(canvas[data-moving]) > .mk-movie-bar { display: flex; }\n\
\n\
/* A tall, narrow stage has room for the movie above the kymograph. */\n\
@container mkstage (width < 640px) and (min-height: 490px) {\n\
  .mk-app.mk-pnl:not([data-movie="big"]) .mk-stage > .mk-kymo-card { top: var(--mk-movie-row); }\n\
  .mk-app.mk-pnl:not([data-movie="big"]) .mk-stage > .mk-movie-panel:not(:has(canvas[data-moving])) {\n\
    --mk-inset: 0;\n\
    inset: 0 0 auto;\n\
    width: auto;\n\
    height: var(--mk-movie-row);\n\
    border: none;\n\
    border-bottom: 1px solid var(--mt-line);\n\
    border-radius: 0;\n\
    box-shadow: none;\n\
    cursor: auto;\n\
  }\n\
}\n\
\n\
/* Beside: both wide stages and the short panel\'s landscape stage can fit\n\
   the movie and plot without one covering the other. */\n\
@container mkstage (min-width: 640px) or ((min-width: 480px) and (min-aspect-ratio: 5 / 4)) {\n\
  .mk-app.mk-pnl:not([data-movie="big"]) .mk-stage > .mk-kymo-card { top: 0; right: var(--mk-movie-column); }\n\
  .mk-app.mk-pnl:not([data-movie="big"]) .mk-stage > .mk-movie-panel:not(:has(canvas[data-moving])) {\n\
    --mk-inset: 0;\n\
    --mk-zoom: column;\n\
    top: 0;\n\
    right: 0;\n\
    bottom: 0;\n\
    left: auto;\n\
    width: var(--mk-movie-column);\n\
    height: auto;\n\
    border: none;\n\
    border-left: 1px solid var(--mt-line);\n\
    border-radius: 0;\n\
    box-shadow: none;\n\
    cursor: auto;\n\
  }\n\
}\n\
\n\
/* ── frame slider: Play, "19 / 119 · 38.0 s", the stack slider ── */\n\
.mk-movie-transport {\n\
  position: relative;\n\
  display: flex;\n\
  align-items: center;\n\
  gap: var(--mt-s2);\n\
  height: 36px;\n\
  min-width: 0;\n\
  padding: 0 var(--mk-gutter) 0 6px;\n\
  background: var(--mt-bg);\n\
  border-top: 1px solid var(--mt-line);\n\
}\n\
.mk-movie-transport[hidden] { display: none; }\n\
.mk-app .mk-movie-transport .mk-play-movie {\n\
  flex: none;\n\
  width: 28px;\n\
  min-height: 28px;\n\
  height: 28px;\n\
  padding: 0;\n\
  background: var(--mt-ink);\n\
  border-color: var(--mt-ink);\n\
  border-radius: 50%;\n\
  color: var(--mt-on-ink);\n\
  font-size: var(--mt-t-meta);\n\
}\n\
.mk-app .mk-movie-transport .mk-play-movie:hover:not(:disabled) { background: var(--mt-ink); }\n\
.mk-app .mk-movie-transport .mk-play-movie:disabled { opacity: .5; }\n\
.mk-app .mk-movie-transport :focus-visible { outline-color: var(--mt-ink); }\n\
.mk-app .mk-movie-transport .mk-movie-counter-btn {\n\
  display: grid;\n\
  place-items: center;\n\
  flex: none;\n\
  height: 28px;\n\
  min-height: 28px;\n\
  margin: 0;\n\
  padding: 0 6px;\n\
  border: none;\n\
  border-radius: 6px;\n\
  background: transparent;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-ui);\n\
  font-variant-numeric: tabular-nums;\n\
  white-space: nowrap;\n\
  cursor: text;\n\
}\n\
.mk-app .mk-movie-transport .mk-movie-counter-btn:hover:not(:disabled) { background: var(--mt-surface); }\n\
.mk-app .mk-movie-transport .mk-movie-counter-btn[hidden] { display: none; }\n\
.mk-movie-counter-btn > span { grid-area: 1 / 1; }\n\
.mk-movie-counter-btn b { color: var(--mt-ink); font-weight: 600; }\n\
.mk-movie-counter-width { visibility: hidden; }\n\
.mk-movie-edit { position: relative; }\n\
.mk-app .mk-movie-edit input {\n\
  width: 7rem;\n\
  height: 28px;\n\
  min-height: 28px;\n\
  padding: 0 var(--mt-s3);\n\
  font-variant-numeric: tabular-nums;\n\
}\n\
.mk-app .mk-movie-edit input[aria-invalid="true"] { border-color: var(--mt-bad); }\n\
.mk-movie-entry-msg {\n\
  position: absolute;\n\
  bottom: calc(100% + 6px);\n\
  left: 0;\n\
  z-index: 6;\n\
  width: max-content;\n\
  padding: 6px 10px;\n\
  border-radius: var(--mt-r-control);\n\
  background: var(--mt-bad-bg);\n\
  color: var(--mt-ink);\n\
  box-shadow: var(--mt-shadow-pop);\n\
}\n\
.mk-app .mk-movie-transport .mk-movie-slider {\n\
  appearance: none;\n\
  flex: 1 1 0;\n\
  min-width: 0;\n\
  height: 24px;\n\
  min-height: 24px;\n\
  margin: 0;\n\
  padding: 0;\n\
  border: none;\n\
  background: transparent;\n\
  cursor: pointer;\n\
  --fill: 0%;\n\
}\n\
.mk-movie-slider::-webkit-slider-runnable-track {\n\
  height: 6px;\n\
  border-radius: 3px;\n\
  background: linear-gradient(to right, var(--mt-ink) var(--fill), var(--mt-surface-2) var(--fill));\n\
}\n\
.mk-movie-slider::-webkit-slider-thumb {\n\
  appearance: none;\n\
  width: 18px;\n\
  height: 18px;\n\
  margin-top: -6px;\n\
  border-radius: 50%;\n\
  background: var(--mt-ink);\n\
  border: 2px solid var(--mt-bg);\n\
  box-shadow: var(--mt-shadow-thumb);\n\
}\n\
.mk-movie-slider::-moz-range-track { height: 6px; border-radius: 3px; background: var(--mt-surface-2); }\n\
.mk-movie-slider::-moz-range-progress { height: 6px; border-radius: 3px; background: var(--mt-ink); }\n\
.mk-movie-slider::-moz-range-thumb {\n\
  width: 18px; height: 18px; border-radius: 50%;\n\
  background: var(--mt-ink); border: 2px solid var(--mt-bg); box-shadow: var(--mt-shadow-thumb);\n\
}\n\
@media (max-width: 579px) {\n\
  .mk-movie-transport { gap: 2px; }\n\
  .mk-app .mk-movie-edit input { width: 4rem; }\n\
  .mk-app .mk-movie-transport .mk-movie-counter-btn { padding-inline: 2px; font-size: var(--mt-t-meta); }\n\
}\n\
\n\
/* ── the drawer: closed it is its tab row; open, a bottom sheet ── */\n\
.mk-app.mk-pnl > .mk-drawer {\n\
  display: grid;\n\
  grid-template-columns: minmax(0, 1fr);\n\
  grid-template-rows: auto minmax(0, 1fr);\n\
  min-width: 0;\n\
  min-height: 0;\n\
  background: var(--mt-bg);\n\
  border-top: 1px solid var(--mt-line);\n\
}\n\
.mk-app.mk-pnl.mk-drawer-open > .mk-drawer { height: min(320px, 46vh); }\n\
.mk-pnl .mk-tabbar { display: flex; align-items: stretch; gap: var(--mt-s2); height: 32px; min-width: 0; padding: 0 var(--mt-s1) 0 var(--mk-gutter); }\n\
.mk-pnl.mk-drawer-open .mk-tabbar { border-bottom: 1px solid var(--mt-line); }\n\
.mk-pnl .mk-tabs { display: flex; flex: 1 1 auto; gap: 2px; min-width: 0; overflow-x: auto; scrollbar-width: none; }\n\
.mk-pnl .mk-tabs::-webkit-scrollbar { display: none; }\n\
@media (max-width: 619px) {\n\
  .mk-pnl .mk-tabbar { padding-left: var(--mt-s2); }\n\
  .mk-app.mk-pnl .mk-tabbar button.mk-tab { font-size: var(--mt-t-meta); }\n\
}\n\
.mk-app.mk-pnl button.mk-tab {\n\
  flex: none;\n\
  height: 32px;\n\
  min-height: 32px;\n\
  margin: 0;\n\
  padding: 0 2px;\n\
  border: none;\n\
  border-radius: 0;\n\
  background: none;\n\
  color: var(--mt-ink-2);\n\
  font-size: var(--mt-t-ui);\n\
}\n\
.mk-app.mk-pnl button.mk-tab:hover:not(:disabled) { background: none; color: var(--mt-ink); }\n\
.mk-app.mk-pnl.mk-drawer-open button.mk-tab[aria-selected="true"] { background: var(--mt-surface-2); color: var(--mt-ink); font-weight: 600; }\n\
.mk-app.mk-pnl button.mk-drawer-toggle { order: -1; flex: none; align-self: center; width: 28px; height: 28px; min-height: 28px; padding: 0; border: none; background: none; }\n\
.mk-pnl .mk-pane-host { min-height: 0; overflow-y: auto; overscroll-behavior: contain; }\n\
.mk-pnl:not(.mk-drawer-open) .mk-pane-host,\n\
.mk-pnl:not(.mk-drawer-open) button.mk-drawer-toggle { display: none; }\n\
.mk-pnl .mk-pane { display: flex; flex-direction: column; gap: var(--mt-s3); padding: var(--mt-s3) var(--mk-gutter); }\n\
.mk-pnl .mk-pane[hidden] { display: none; }\n\
.mk-app.mk-pnl .mk-pane > .mk-card,\n\
.mk-app.mk-pnl .mk-pane > .mk-sidebar,\n\
.mk-app.mk-pnl .mk-pane > .mk-status { margin: 0; padding: 0; border: none; box-shadow: none; background: none; }\n\
.mk-app.mk-pnl .mk-pane > .mk-toolbar { margin: 0; }\n\
\n\
/* ── the short arrangement: a rail at the pictures\' left ── */\n\
@media (max-height: 559px) {\n\
  .mk-app.mk-pnl {\n\
    /* Two equal shares, not fit-content: a title that cannot wrap has a\n\
       min-content as wide as its whole name, which pushed the status line\n\
       past the window and the title row into the host\'s corner. */\n\
    grid-template-columns: 44px minmax(0, 1fr) minmax(0, 1fr);\n\
    grid-template-rows: auto auto auto minmax(0, 1fr) auto;\n\
    grid-template-areas:\n\
      "title title status"\n\
      "warn warn warn"\n\
      "handoff handoff handoff"\n\
      "tools stage stage"\n\
      "slider slider slider";\n\
  }\n\
  .mk-movie-transport { height: 32px; }\n\
  .mk-app.mk-pnl .mk-movie-panel > .mk-panel-head { margin-top: 8px; }\n\
  /* The host\'s Comment button reaches 8 px into a 32 px header\'s stage. */\n\
  .mk-app.mk-pnl .mk-movie-panel:not(:has(canvas[data-moving])) > .mk-canvas-wrap { margin-top: 8px; }\n\
  .mk-pnl > .mk-statusline:has(.mk-line-chip:not([hidden])) .mk-st-cursor { display: none; }\n\
  .mk-app.mk-pnl .mk-header-row { height: 32px; padding: 0 var(--mt-s2) 0 var(--mk-gutter); border-bottom: 1px solid var(--mt-line); }\n\
  .mk-app.mk-pnl .mk-title { line-height: 32px; }\n\
  .mk-app.mk-pnl .mk-header-actions button { padding: 0 6px; }\n\
  .mk-pnl > .mk-statusline { height: 32px; margin-right: 104px; padding: 0; }\n\
  .mk-pnl > .mk-statusline > .mk-st-cursor { flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; }\n\
  .mk-pnl:not([data-tool="line"]) > .mk-statusline:has(.mk-st-cursor:not(:empty), .mk-readout:not(:empty)) .mk-st-hint { display: none; }\n\
  .mk-pnl > .mk-statusline > .mk-readout { flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; display: block; }\n\
  .mk-app.mk-pnl .mk-header { min-width: 0; }\n\
  .mk-pnl > .mk-toolstrip {\n\
    flex-direction: column;\n\
    height: auto;\n\
    padding: var(--mt-s1) 0;\n\
    gap: var(--mt-s1);\n\
    border-top: none;\n\
    border-bottom: none;\n\
    border-right: 1px solid var(--mt-line);\n\
    background: var(--mt-bg);\n\
  }\n\
  .mk-pnl .mk-tgroup { flex-direction: column; }\n\
  .mk-pnl .mk-tool-label { display: none; }\n\
  .mk-pnl .mk-tgroup.mk-tright { margin: auto 0 0; }\n\
  .mk-app.mk-pnl .mk-toolstrip button { width: 36px; padding: 0; gap: 0; }\n\
  .mk-app.mk-pnl .mk-toolstrip button.mk-rail-drawer { display: inline-flex; }\n\
  /* The drawer is a sheet over the pictures\' right side. */\n\
  .mk-app.mk-pnl > .mk-drawer {\n\
    grid-area: stage;\n\
    position: absolute;\n\
    z-index: 5;\n\
    top: 0;\n\
    bottom: 0;\n\
    right: 0;\n\
    width: min(360px, 60vw);\n\
    border-top: none;\n\
    border-left: 1px solid var(--mt-line);\n\
  }\n\
  .mk-app.mk-pnl:not(.mk-drawer-open) > .mk-drawer { display: none; }\n\
  .mk-app.mk-pnl.mk-drawer-open > .mk-drawer { height: auto; }\n\
  /* Decisions need the full width. Leave the title row clear of the host. */\n\
  .mk-app.mk-pnl:not([data-picture-export]):has(.mk-pick:not([hidden]), .mk-line-chip:not([hidden]), .mk-line-switches:not([hidden]), .mk-statusline .mk-notice:not([hidden]), [data-moving]),\n\
  .mk-app.mk-pnl[data-picture-export]:has(.mk-pick:not([hidden]), .mk-status-priority .mk-line-chip:not([hidden]), .mk-statusline .mk-notice:not([hidden])) {\n\
    grid-template-rows: auto auto auto auto minmax(0, 1fr) auto;\n\
    grid-template-areas:\n\
      "title title title"\n\
      "warn warn warn"\n\
      "status status status"\n\
      "handoff handoff handoff"\n\
      "tools stage stage"\n\
      "slider slider slider";\n\
  }\n\
  .mk-app.mk-pnl:not([data-picture-export]):has(.mk-pick:not([hidden]), .mk-line-chip:not([hidden]), .mk-line-switches:not([hidden]), .mk-statusline .mk-notice:not([hidden]), [data-moving]) > .mk-header .mk-header-row { padding-right: 104px; }\n\
  .mk-app.mk-pnl:not([data-picture-export]):has(.mk-pick:not([hidden]), .mk-line-chip:not([hidden]), .mk-line-switches:not([hidden]), .mk-statusline .mk-notice:not([hidden]), [data-moving]) > .mk-statusline {\n\
    margin: 0;\n\
    padding: 0 104px 0 var(--mk-gutter);\n\
  }\n\
}\n\
\n\
@media print {\n\
  .mk-app.mk-pnl > .mk-movie-transport { display: none; }\n\
}\n\
\n\
.mk-app.mk-pnl .mk-layers-popover {\n\
  width: min(420px, calc(100vw - 64px));\n\
  padding: 12px;\n\
}\n\
\n\
.mk-app.mk-pnl .mk-layers-popover > :is(.mk-toolbar, .mk-scale, .mk-legend) { margin: 0; }\n\
.mk-app.mk-pnl .mk-layers-popover .mk-toolbar-group {\n\
  flex-wrap: wrap;\n\
  min-width: 0;\n\
}\n\
\n\
.mk-app.mk-pnl .mk-help-popover { padding: 12px; }\n\
.mk-help-popover > h2 { margin: 0; font-size: var(--mt-t-sub); }\n\
.mk-help-popover > ul { display: grid; gap: 6px; padding: 0; margin: 4px 0 0; list-style: none; }\n\
.mk-help-popover kbd { font: 600 var(--mt-t-meta)/1.4 var(--mt-font); }\n\
\n\
.mk-app.mk-pnl .mk-matte-key {\n\
  position: absolute;\n\
  z-index: 1;\n\
  top: 1px;\n\
  left: 8px;\n\
  right: 8px;\n\
  display: flex;\n\
  align-items: center;\n\
  gap: 6px;\n\
  color: #f0f1f3;\n\
  font-size: var(--mt-t-meta);\n\
  line-height: 17px;\n\
  pointer-events: none;\n\
  white-space: nowrap;\n\
}\n\
.mk-app.mk-pnl .mk-matte-key .mk-key { gap: 4px; color: inherit; }\n\
.mk-app.mk-pnl .mk-matte-key .mk-key-line { width: 12px; }\n\
.mk-app.mk-pnl .mk-matte-key .mk-key-end { height: 10px; }\n\
\n\
@container mkstage (max-width: 550px) and (height < 490px) {\n\
  .mk-app.mk-pnl .mk-stage > .mk-movie-panel {\n\
    --mk-inset-width: clamp(122px, 24cqw, 132px);\n\
    --mk-inset-height: clamp(130px, 18cqh, 140px);\n\
  }\n\
}\n\
\n\
.mk-app.mk-pnl[data-new-line] .mk-statusline > .mk-readout { display: none; }\n\
.mk-app.mk-pnl .mk-statusline.mk-line-moved > .mk-readout { display: none; }\n\
.mk-app.mk-pnl .mk-results-table button.mk-unmeasured-toggle {\n\
  min-height: 30px;\n\
  padding: 0 7px;\n\
  border: none;\n\
  background: var(--mt-surface);\n\
  color: var(--mt-ink);\n\
  font-size: var(--mt-t-meta);\n\
}\n\
'
