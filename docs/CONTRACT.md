# Data contracts

The Claude Science connector also exposes `mt_suggest` (threshold, spot scale,
plausible threshold range and noise floor), `mt_check` (`mtrack.check.v1`, linking-distance and
detection-threshold sweeps with quantity trust and growth-rate spread), and `mt_methods`
(`mtrack.mcp.methods.v1`, a paragraph from recorded settings and optional curation).
`mt_suggest` and `mt_check` take the same movie selection as `mt_track`: axes,
Z reduction, channel, and 0-based inclusive `first_frame` / `last_frame`;
`max_frames` caps the window starting at `first_frame`. Replies identify the
source-frame window rather than presenting local tracking indices as source frames.
`mt_apply_curation.viewer_bundle_path` writes a curated `mtrack.viewer.v1` using
the recorded source selection, preprocessing and saved drift transform. A missing
source, changed source checksum or unreconstructable transform is refused.
The connector's scientific segment count excludes rejected tracks; a mean's
spread is sample SD.

Every component in this repo is written against the schemas below. They are the
only coupling between the Python analysis core, the HTML viewer, and the Claude
Science connector. **Do not change a schema without updating this file first.**

Versioning: each document carries a `schema` string ending in `.vN`. A breaking
change bumps `N`. Consumers must reject unknown major versions loudly rather
than guessing.

Units are explicit in every field name. Pixel-space fields end in `_px`,
physical-space in `_um`, `_s`, `_um_min`, `_per_min`, `_per_um`. Coordinates are
`(y, x)` in **row, column** order, matching numpy — never `(x, y)`. Frame
indices are 0-based. Pixel coordinates are 0-based **pixel centres**: integer
`(y, x)` is the centre of pixel `(y, x)`, which covers `[y - 0.5, y + 0.5)` by
`[x - 0.5, x + 0.5)`. Every page that draws them over an image adds half a pixel
to reach that centre from the image's edge.

---

## 1. `mtrack.result.v1` — tracking result

Written by `mtrack.io.write_result()`. Pure JSON, no binary, no imagery. This is
the scientific record and is what gets version-controlled or attached to a
paper.

Published result, CSV, page and synthetic-movie files use the permissions
normal file creation gives under the user's umask, after atomic replacement.
Temporary files remain owner-only while their data is written.

```jsonc
{
  "schema": "mtrack.result.v1",
  "mtrack_version": "0.1.1",
  "generated_at": "2026-07-24T18:05:00Z",      // UTC ISO-8601
  "result_id": "sha256:…",                       // deterministic content identity

  "source": {
    "filename": "eb3_tirf_01.tif",
    "path": null,                                // local runtime paths are never shared
    "sha256": "…",                               // of the source file, or null
    "n_frames": 300,
    "height_px": 512,
    "width_px": 512,
    "dtype": "uint16",
    "channel": 0,                                // which channel was analysed
    "z_reduction": "max",                        // null | max | mean | middle | integer
    "axes_override": null,                       // null or canonical axes, e.g. TZYX
    "raw_axes": "ZYX",                           // file metadata before correction, or null
    "effective_axes": "TYX",                     // axes actually used for reduction, or null
    "axis_interpretation_source": "inferred",    // metadata | user | inferred | null
    "pixel_size_um": 0.107,                      // positive, finite µm per pixel
    "frame_interval_s": 2.0,                     // positive, finite seconds
    "calibration_source": "user",                // aggregate: metadata | user | assumed
    "pixel_size_calibration_source": "metadata", // per-axis; same enum or null
    "frame_interval_calibration_source": "user"  // per-axis; same enum or null
  },

  // The CLI records realised load, preprocess, detect, link and dynamics
  // controls plus skipped stages. It does not record transport-only choices
  // such as keep_movie/compute_hash, and manually constructed Results may carry
  // any params object; consumers must not treat this field as independently
  // verified provenance.
  "params": {
    "execution": {
      "semantic_version": "0.1.1",
      "source_revision": null,                  // reserved; Git is not deterministic
      "source_dirty": null,                     // release gate checks checkout state
      "source_tree_sha256": "…",              // stable installed-source build ID
      "parameter_profile_sha256": "…",        // params excluding receipt/viewer
      "python_version": "3.12.13",
      "platform": "macOS-…",
      "implementation": "cpython",
      "dependencies": {                         // direct numerical/image stack
        "numpy": "2.4.0",
        "scipy": "1.17.0"
      }
    },
    "measurement_contract": {
      "marker_mode": "comet",
      "detector_method": "dog",                 // the default for every marker mode;
                                                // "log" and "steerable" are mtrack's
                                                // others. A result linked from an
                                                // external point detector names it
                                                // here in lowercase, e.g. "spotiflow"
      "coordinate_source": "centroid",          // "tip" needs method "steerable"
      "coordinate_source_used": "centroid",
      "projection": "pca",
      "orientation_source": "net_displacement",
      "growth_direction_yx": null,
      "dynamics_status": "measured"
    },
    "preprocess": { "…": "…" },
    "detect":     { "method": "dog", "…": "…",
      // How many marks in each brightness stratum can be camera noise, at
      // most (mtrack.detect.mark_noise_by_brightness). Absent for supplied
      // detections. Strata are null when not measured: drift correction on
      // (radius_px null), under 4 frames, or no marks. A stratum's bound is
      // 1 - (p - p0) / (1 - p0): p is the share of its marks with a mark
      // within radius_px one frame later, p0 the same share against the frame
      // half the movie away. Loose where marks are dense. "error" replaces
      // the strata when the measurement failed. Not on the growth line.
      "noise_by_brightness": {
        "method": "persistence_against_time_shuffled_pairs",
        "radius_px": 7.0,                     // the linking distance used
        "strata": {                           // keys "dark", "dim", "bright"
          "bright": {
            "area_fraction": 0.21, "marks_per_frame": 30.4, "n_marks": 2952,
            "persist_share": 0.71, "persist_share_shuffled": 0.12,
            "noise_share_at_most": 0.33       // clipped to [0, 1]; null when p0 is 1
          },
          "…": "…"
        }
      }
    },
    "link":       { "method": "lap_motion", "…": "…",
      // Applied ceiling on the implied speed of a gap-closing link (straight
      // displacement over elapsed frames). It is the smaller of the enabled
      // caps: gap_max_speed_um_min when positive (0 disables it) and the
      // caller's max_speed_um_min when given, so a declared maximum speed
      // bounds gap links too. With gap_max_speed_um_min = 0 and
      // max_speed_um_min = 6 the applied cap is 6. Absent without physical
      // calibration, or when neither cap is enabled.
      "gap_speed_cap_um_min": 60.0,
      "gap_speed_cap_px_per_frame": 18.69,
      "gap_speed_cap_source": "gap_max_speed_um_min"   // or "max_speed_um_min"
    },
    "dynamics":   {
      "marker_mode_source": "cli_argument",      // explicit --marker-mode labelled_tip
      "…": "…"
    }
  },

  // Optional. Omit (or null) for large movies; the viewer can render tracks
  // without it. When present, one entry per accepted local maximum.
  //
  // `y_px`/`x_px` are the DETECTOR's position, which is not the plus-end tip.
  // A centroid over a finite window of an exponentially-decaying comet profile
  // is pulled rearward, so the detection is systematically BEHIND the tip.
  // Measured against the simulator's recorded peak, the lag is a very stable
  // -0.75 +/- 0.03 px along the growth axis (MAD 0.25-0.41), with across-axis
  // error within +/-0.013 px, and it holds across SNR, density, drift and
  // bleaching. Small MAD with a consistent median means systematic, not noise:
  // it is a known offset, correctable if you need plus-end positions rather
  // than detector positions.
  //
  // Which of the two a result's rates were actually fitted on is recorded in
  // `summary.dynamics.coordinate_source_used`. Read it rather than assuming:
  // dynamics fits the centroid by default, and takes `tip_y_px`/`tip_x_px` only
  // when a detector really produced them and the caller asked for it. A
  // CONSTANT centroid-to-tip offset cancels out of a slope, so the two
  // conventions agree on a rate whenever comet length is stable — which is why
  // a fixture with fixed-length comets cannot tell them apart, and why the
  // difference is easy to miss. It does not cancel when comet length changes,
  // and comet length changing is the biology.
  //
  // This matters because it is invisible to any un-projected metric. Each
  // comet points a different way, so the offset cancels in x and y and a
  // scalar RMSE cannot distinguish it from ordinary noise. Score with the
  // along/across decomposition (`docs/VALIDATION.md`), not with RMSE alone —
  // a large along-axis median beside a near-zero across-axis median means a
  // convention mismatch, not a bad detector.
  "detections": [
    {
      "frame": 0,
      "id": 0,
      "y_px": 12.43, "x_px": 88.10,             // sub-pixel centroid
      "intensity": 1234.0,                       // background-subtracted peak
      "snr": 6.2,                                // intensity / annulus noise, or /
                                                 // frame noise when the annulus
                                                 // noise is zero; null when the
                                                 // annulus is clipped or when
                                                 // neither annulus nor frame gives a
                                                 // positive noise estimate
      "sigma_px": 1.8,                           // fitted/estimated spot width
      "angle_rad": 0.71,                         // comet long-axis, or null
      "elongation": 2.1,                         // major/minor axis, or null
      "tip_y_px": 12.10, "tip_x_px": 88.42,      // optional plus-end estimate
      "comet_halfmax_extent_px": 5.4,            // two half-height crossings
      "comet_front_halfwidth_px": 1.1,           // peak to sharper crossing
      "comet_rear_halfwidth_px": 4.3,            // peak to broader crossing
      "tip_direction_asymmetry": 0.59,           // (rear-front)/(rear+front)
      "comet_length_px": 5.4                     // deprecated equal v1 alias
    }
  ],

  // params.detect.threshold_provenance.measurement_provenance records the
  // detection/photometry/profile image stage, each support radius, and the IDs
  // whose complete support was unavailable. Such derived measurements are
  // null; the detection itself remains available for linking. Direction
  // asymmetry is descriptive rather than a calibrated probability, so v1 does
  // not impose an acceptance threshold.

  "tracks": [
    {
      "id": 3,
      "start_frame": 10,
      "end_frame": 42,
      "n_points": 30,                            // real detections, excl. gaps
      "n_gaps": 2,                               // interpolated points
      "points": [
        {
          "frame": 10, "y_px": 40.1, "x_px": 12.7,
          "det_id": 55, "gap": false,
          "tip_y_px": 39.8, "tip_x_px": 13.1,    // optional; null on a gap
          "comet_halfmax_extent_px": 5.4,
          "comet_front_halfwidth_px": 1.1,
          "comet_rear_halfwidth_px": 4.3,
          "tip_direction_asymmetry": 0.59,
          "comet_length_px": 5.4                 // deprecated equal v1 alias
        }
      ],

      // Physical fields are nullable per required calibration axis:
      // time for duration, space for distances, and both for speeds.
      "duration_s": 64.0,                        // null if time is unknown
      "displacement_um": 4.21,                   // null if space is unknown
      "path_length_um": 4.43,                    // null if space is unknown
      "straightness": 0.952,                     // displacement / path_length
      "mean_speed_um_min": 12.4,                 // null unless both axes known
      "speed_sd_um_min": 3.1,                    // null unless both axes known
      "direction_rad": 0.40,                     // net direction, atan2(dy, dx)
      "msd_alpha": 1.82,                         // MSD ~ t^alpha; null if n<5
      "status": "verified",                      // optional after curation:
                                                  // unreviewed | verified | rejected

      // Optional dynamic-instability segmentation. Present only when the
      // dynamics module ran. `kind` is one of growth | pause | shrink.
      "segments": [
        {
          "kind": "growth",
          "start_frame": 10, "end_frame": 30,
          "speed_um_min": 14.2,                  // null unless both axes known
          "length_um": 3.1,                      // null if space is unknown
          "duration_s": 40.0,                    // null if time is unknown
          "r2": 0.98,                            // linear fit quality
          "backward": false                      // optional comet-mode diagnostic
        }
      ]
    }
  ],

  "summary": {
    "n_detections": 8123,                        // integer or null — see below
    "n_tracks": 412,
    "n_tracks_analysed": 180,                    // analysed subset of stored tracks; never exceeds tracks.length
    "min_track_length_frames": 5,                // minimum real detections, not gaps
    "median_path_speed_um_min": 11.8, // path length / elapsed time; noise-sensitive QC descriptor
    "median_speed_um_min": 11.8,      // deprecated v1 alias of median_path_speed_um_min
    "mean_track_duration_s": 41.2,

    // Only populated when segmentation ran. `n` is the number of segments,
    // NOT the number of tracks — `n_tracks_contributing` is there so nobody
    // pseudoreplicates. `median` is the headline value, not `mean`: a few
    // mislinked tracks contribute large spurious velocities, and the mean has
    // no defence against them. Report spread as IQR or MAD — `median ± sd`
    // is statistically incoherent.
    "growth_rate_um_min": {
      "median": 13.6, "iqr": [11.2, 16.4], "mad": 2.1,
      "mean": 14.1, "sd": 4.0,
      "n": 210, "n_tracks_contributing": 96
    },
    "shrink_rate_um_min": null,        // null, never 0, when not measurable

    // Catastrophe frequency is emitted as two operational estimates, not
    // corrected to a point. Counting every unexplained disappearance includes
    // tracking failure; counting only disappearances that gap-link to a
    // reappearance requires an observed rescue and misses terminal
    // shortenings. The legacy field names are upper/lower, but coverage is not
    // guaranteed: validate.score reports bracket_covers_truth and width on
    // synthetic truth when the pair is ordered; for an inverted pair it reports
    // bracket_inverted=true and leaves those interval-only metrics null. The
    // denominator is classified growth time only, never growth + pause. Emit
    // both estimates plus the synthetic-calibrated ratio from THIS configuration
    // — bias depends on detector, linker, SNR, density and movie length, so a
    // universal factor must not be published. If n_frames was not supplied,
    // termination-based upper/excluding-border values are null because movie-end
    // censoring cannot be separated from an early disappearance. A missing
    // backward-gap counter likewise makes lower null; missing provenance is not
    // a measured zero.
    "catastrophe_freq_per_min": {
      "upper": 2.32, "lower": 1.31, "point": null, // legacy v1 aliases below
      // In comet mode a person reads unexplained_termination_rate as the
      // "comet disappearance rate": Comets that stop being tracked, per minute
      // of growth after a comet's fifth detection (the track minimum). It rises with catastrophe frequency and also counts
      // comets that leave the focal plane or dim.
      "unexplained_termination_rate": 2.32,
      "backgap_linked_reappearance_rate": 1.31,
      "excluding_border_terminations": 2.10,   // see border_censoring_informative
      "calibration_ratio": 1.45,               // from synthetic ground truth, or null
      "convention": "per minute of growth"
    },
    "catastrophe_freq_per_um": {
      "upper": 0.198, "lower": 0.094,
      "unexplained_termination_rate": 0.198,
      "backgap_linked_reappearance_rate": 0.094
    },
    "rescue_freq_per_min": null,

    // Full 3x3 transition counts. Strictly more informative than any pair of
    // frequencies: both the strict (growth<->shrink) and permissive
    // (growth-or-pause -> shrink) conventions are recoverable from it without
    // re-running, and the three-state model needs it. Rows are the FROM state.
    //
    // Under strict_transitions=false (labelled-tip mode only) transitions are
    // counted on the raw phase sequence, without pause bridging, whatever
    // bridge_pauses says. The catastrophe per-minute fields divide entries
    // into shrink from growth or pause by growth PLUS pause time, and
    // `convention` reads "per minute of growth or pause";
    // catastrophe_freq_per_um has null upper and lower, because a pause-origin
    // event has no growth length as exposure. dynamics.catastrophe adds
    // n_events_from_growth, n_events_from_pause (the phase just before
    // shrink), pause_time_min, exposure_time_min and
    // freq_per_um_withheld_reason. rescue_freq_per_min then counts exits from
    // shrink to growth or pause over shrink time, as dynamics.rescue.convention
    // and dynamics.transition_convention state.
    // Null in comet mode: comets cannot show growth->shrink or shrink->growth.
    // A labelled-tip result carries the 3x3 matrix here, rows = FROM state,
    // e.g. "growth": { "growth": 0, "pause": 41, "shrink": 33 }. A comet
    // result counts forward/slow/backward motion-class changes instead under
    // dynamics.comet_motion_class_transitions, which are not phases.
    "transition_counts": null,

    // For an all-pause labelled-tip trace, this block and dynamicity are null
    // when raw/fitted motion exceeds the independent measurement floor but no
    // directional phase was admissible. A stationary/noise-bounded trace may
    // report 0/100/0 and zero dynamicity, with a note that this is operational
    // non-detection of motion rather than proof of biological stasis.
    "percent_time": {
      "growth": 62.1, "pause": 19.4, "shrink": null,
      "basis": "observed_comet_lifetime"       // name the denominator, always
    },
    "dynamicity_um_min": null
  },

  // Everything a reviewer needs to decide whether to trust the numbers.
  "qc": {
    "linking_distance_px": 7.0,
    "linking_distance_um": 0.749,
    "expected_step_px_at_20um_min": 6.2,         // sanity anchor, see SCIENCE.md
    "track_length_histogram": { "bins": [1,2,3,5,8,13,21], "counts": [180,90,52,44,28,14,4] },
    "fraction_tracks_lt_5_frames": 0.31,
    "fraction_gap_points": 0.036,

    // Crowding is measured from every detection's nearest neighbour in the
    // same frame. The pooled distribution and compact per-frame records stay
    // together so a quiet median cannot hide a short interval of ambiguity.
    "within_frame_nn_spacing_px": {
      "n": 787, "min": 5.071, "p05": 6.669, "q1": 10.961,
      "median": 24.533, "q3": 46.638, "p95": 72.622, "max": 147.373
    },
    "within_frame_nn_spacing_by_frame": [
      { "frame": 0, "n_detections": 8, "nn_median_px": 38.391,
        "fraction_detections_with_in_gate_competitor": 0.25 }
    ],
    // WHAT THE GATE ACTUALLY GATES depends on the linker. `lap_motion` (the
    // default) applies TWO constraints: raw frame-to-frame displacement must be
    // within `linking_distance_px`, and the motion-prediction residual (after
    // its angular cost) must fit inside the same nominal cost radius.
    // `lap_brownian` and `trackpy` apply only the fixed raw-displacement limit.
    //
    // `effective_linking_distance_px` is the raw-displacement limit when one
    // exists and null when it does not.
    // `effective_linking_gate` says the same thing in prose for a human.
    "linking_method": "lap_motion",
    "linking_gate_type": "displacement_and_prediction_residual", // or "displacement", "unknown"
    "effective_linking_distance_px": 10.0,
    "effective_linking_gate": "fixed 10.0 px raw-displacement limit plus a prediction-residual cost gate of the same nominal radius; the angular cost can tighten the residual allowance",

    // The gate measured against three different yardsticks. Each answers a
    // different question and `linking_too_permissive` consults all of them.
    "linking_gate_vs_p95_step": 1.31,        // vs the 95th percentile step actually observed
    "linking_gate_vs_expected_step": 3.0,    // vs the step a 20 um/min comet makes (physical anchor)
    "expected_step_px_at_20um_min": 3.33,
    "linking_distance_um_min": 60.0,         // the gate re-expressed as a speed, for sanity
    "fraction_steps_over_gate": 0.0,         // real single-frame steps exceeding the raw gate;
                                             // >0 contradicts a recorded displacement-bearing gate

    "within_frame_nn_median_px": 24.533,
    "linking_gate_vs_within_frame_nn_median": 0.454,
    "n_detections_evaluated_for_within_frame_nn": 787,
    "n_detections_with_same_frame_neighbour_inside_gate": 201,
    "fraction_detections_with_same_frame_neighbour_inside_gate": 0.2554,
    "crowding_radius_px": 5.6,               // motion linker: min(gate, 2 x p95 miss from a
    "crowding_radius_source": "prediction_residual",  // constant-velocity prediction);
    "prediction_residual_p95_px": 2.8,       // else the gate ("linking_distance")
    "n_detections_with_competitor_inside_crowding_radius": 16,
    "fraction_detections_with_competitor_inside_crowding_radius": 0.0203,  // the crowding trigger
    "in_gate_competitor_fraction_by_frame": {
      "n": 60, "min": 0.0, "p05": 0.0, "q1": 0.0,
      "median": 0.258, "q3": 0.370, "p95": 0.502, "max": 0.588
    },

    // How much of the detection count was decided by the movie and how much by
    // the detection threshold. Every reported quantity is computed from the
    // detections, so this is upstream of all of them.
    //
    // `detection_threshold_snr` is the threshold the detector ran at, whoever
    // chose it. The other fields here come from `suggest_params` and are `null`
    // unless the threshold it suggested is the threshold that ran: the whole
    // suggestion is recorded whenever ANY detection parameter was left to
    // `auto_params`, so a caller can accept the suggested sigma and pass an
    // explicit threshold, and a slope measured at a threshold that was not used
    // describes a run that did not happen. They are also null when `auto_params`
    // was off, and when the count at the chosen threshold is zero — never a 0.0
    // or an infinity standing in for an unmeasurable slope.
    //
    // `params.detect.threshold_snr_source` records who chose the threshold:
    // "user" (`threshold_snr=` or `--threshold-snr` was passed, even when it
    // equals the suggestion), "suggested" (`suggest_params` chose it) or
    // "detector_default" (`auto_params` off and no threshold passed, so the
    // detector's built-in default ran). Absent for supplied detections and for
    // results written before this field existed. It differs from
    // `detection_threshold_source` below, which says how the automatic
    // selector chose its value, whether or not that value was used.
    //
    // On a region-restricted run, `detections_per_frame_at_threshold`,
    // `detection_count_log_slope_bracket_detections_per_frame` and the slope
    // computed from them are counted over the whole field by the threshold
    // sweep, which runs before the region is applied; they do not describe the
    // region.
    //
    // `detection_count_log_slope` is |d log N / d log T| at the chosen
    // threshold, between rungs a factor 1.5 below and above it. Log-log because
    // it is scale-free: a factor 1.5 in threshold multiplies the count by
    // 1.5^slope whether the field holds 8 comets or 800, so one bound covers
    // both. A count on a plateau has a slope near zero and does not move when
    // the threshold does; a large slope means the count is an artefact of the
    // threshold, and above `thresholds.max_detection_count_log_slope` the
    // `detection_count_threshold_dependent` flag fires. When the count reaches
    // zero within a factor 1.5 above the chosen threshold — the worst case, not
    // an unmeasurable one — the slope is taken one-sided over the lower half and
    // `..._bracket_snr` reports the pair actually used, so its upper value is
    // then the chosen threshold itself. SCIENCE.md §5.5 carries the measured
    // bound and how it was set.
    //
    // `detection_threshold_source` copies `params.detect_suggestion.
    // threshold_source`. `suggest_params` writes "null_floor": the
    // simulated-noise floor chooses (SCIENCE.md §5.5). A result written by an
    // earlier version can hold "knee", "static_background" or
    // "static_background_unresolved". The two `static_background*` values mean
    // the count-versus-threshold sweep ran and never plateaued, so a proxy
    // chose the threshold; the `detection_count_threshold_dependent` flag fires
    // for them whatever the slope. Values below are the `realistic_tirf` preset.
    "detection_threshold_snr": 4.8,
    "detections_per_frame_at_threshold": 15.0,
    "detection_count_log_slope": 1.644,
    "detection_count_log_slope_bracket_snr": [3.2, 7.2],
    "detection_count_log_slope_bracket_detections_per_frame": [45.5, 12.0],
    "detection_threshold_source": "null_floor",

    // Drift is reported ONLY when the estimate passed its confidence and
    // plausibility checks. Otherwise `drift_px_per_frame` is null,
    // `drift_estimable` is false, and the reason is stated — a fabricated
    // drift figure is worse than none, because the remedy it implies
    // (shifting every frame) destroys the data. Phase correlation needs
    // extended texture; a comet channel is a few PSF-sized spots on noise and
    // often has nothing to correlate. Prefer a structural channel.
    "drift_estimable": true,
    "drift_px_per_frame": [0.02, -0.11],         // [dy, dx], null if not estimable
    "drift_reject_reason": null,                 // e.g. "low correlation confidence"
    // Share of tracks whose mean velocity is within 25% of the uncorrected
    // drift; null when no drift of at least 0.1 px/frame was left uncorrected.
    "fraction_tracks_moving_with_drift": null,
    "common_track_motion_fraction": 0.06,   // |mean track velocity| / median track speed
    "direction_speed_drift_fraction": 0.03, // how much faster tracks move one way than the other / median speed; both are recorded only: tracks' own motion cannot rule drift out
    // params.preprocess.drift_report additionally carries the complete
    // cumulative_shift_yx_px transform, one [dy, dx] row per source frame.
    // With reference="previous", one rejected consecutive pair invalidates
    // the transform chain; the estimate is withheld rather than inserting a
    // zero step that leaves every later frame permanently misregistered.

    // Median, across tracks, of total path length divided by the range of the
    // points projected onto that track's principal axis. Localisation jitter
    // increases the numerator; 1.0 is a straight monotonic track. This is NOT
    // the inverse of TrackMate's CONFINEMENT_RATIO: TrackMate uses endpoint
    // displacement / total path. That genuinely equivalent quantity is
    // computed separately and emitted as confinement_ratio_median.
    "path_length_inflation": 1.94,
    "confinement_ratio_median": 0.52,

    // Integer, or `null` when the count is not knowable from the document.
    // Four states decide it: the detections table has rows (use them); the
    // table is empty but `summary.n_detections` records a count (the
    // discriminator that survives a `--no-detections` round trip, where
    // `"detections": null` and `"detections": []` both read back as an empty
    // table); the table is empty and `summary.n_detections` is an explicit
    // `null` (curation could not reconstruct a historical count); or the table
    // was never written at all. Only the first two are known.
    //
    // `0` means the detector ran and found nothing. `null` means nothing in
    // this document records what it did. They are different claims and only
    // the first licenses "this run measured nothing". A consumer MUST NOT
    // coerce `null` to `0` — `int(x or 0)` collapses them, and that fabricated
    // zero has already reached a reader here. `qc.n_detections` is `null` in
    // exactly the cases where `no_detections` is withheld and the verdict
    // declines to name a stage. The same applies to `summary.n_detections`
    // above, which the `no_detections` flag row already promises may be null.
    "n_detections": 8123,

    // Whether dynamics treated the marker as an EB comet. THREE-STATE, and the
    // third state is the one that matters. `true` means comet data. `false` is
    // an ASSERTION — that shrinkage and rescue *are* observable — and so is
    // never a fallback for a mode that was not recorded. `null` is the absence
    // of any record, emitted only when dynamics produced segments and none of
    // the three carriers named under `marker_mode_unrecorded` carried the mode;
    // it raises that flag. A run with no dynamics has nothing to be unsure
    // about and records `false`.
    //
    // A consumer MUST NOT coerce this with `bool()`. That collapses `null` into
    // `false`, turning "we do not know" into the assertion that four quantities
    // are measurable — opposite readings of the same result.
    "comet_mode": false,                         // boolean or null

    "mean_snr": 6.4,
    "pixel_size_calibration": "metadata",
    "frame_interval_calibration": "user",
    "physical_rate_calibrated": true,            // both axes are trustworthy

    // The bounds the flags below were actually evaluated against, echoed so a
    // reader can tell a check that passed from a bound that was moved. Defaults
    // are `mtrack.qc.DEFAULT_THRESHOLDS`; `max_detection_count_log_slope` is
    // described with the detection-sensitivity fields above, and the remaining
    // members are not individually specified by this contract.
    "thresholds": { "max_detection_count_log_slope": 2.5, "…": "…" },

    // What each reported number is worth, decided once by `mtrack.trust` and
    // printed by every surface; see "Trust per quantity" below. `line` carries
    // the value when the quantity is usable and never when it is withheld.
    "trust": {
      "growth_rate": {
        "status": "usable_with_caveats",   // usable | usable_with_caveats | withheld | not_measured
        "blocking": [],                    // non-empty exactly when status is "withheld"
        "caveats": [
          { "code": "noise_dominated_tracking", "source": "flag",
            "reason": "Some tracks zigzag, so the growth rate is given with its range across settings." }
        ],
        "line": "Growth rate usable with caveats: median 14.23 µm/min (IQR 11.40-17.52) from 109 tracks (110 segments); some tracks zigzag, and the growth rate range shows how settings matter; …",
        "next_step": "compare cells and experiments with mtrack table."
      },
      "event_rates": { "status": "usable_with_caveats", "blocking": [], "caveats": [ { "…": "…" } ], "line": "…", "next_step": "compare cells and experiments with mtrack table." },
      "shrinkage_rate": { "status": "usable_with_caveats", "blocking": [], "caveats": [ { "…": "…" } ], "line": "…", "next_step": "…" },  // labelled tips only; its own status: withheld with the growth rate, and judged on its own when no growth was fitted
      "routine_notes": ["many_short_tracks", "padding_excluded"]
    },
    "trust_rules_revision": 5,                   // a stored trust from another revision is reassessed

    "flags": [
      { "level": "warn", "code": "many_short_tracks",
        "message": "Many tracks are too short; raise the detection threshold or check the linking distance. 31% of tracks fall below the 5-frame minimum; warning above 25%." }
    ]
  }
}
```

After `mtrack.curation.apply_curation`, the track, point, and segment tables
remain an audit record and may therefore contain `status: "rejected"` tracks.
The top-level scientific summary and QC have the narrower
`non_rejected` scope: unreviewed and verified tracks contribute, rejected tracks
do not. `summary.curation_scopes` and `qc.curation_scopes` carry counts for
`all_proposals`, `non_rejected`, and `verified_only`, plus the default scope
names, so a number cannot become detached from the population it describes.

With audit rows retained, status-only curation changes a verdict, not a
trajectory, and preserves the original point table (including declared
tip/comet measurements), per-track
statistics, segment rows, and audit dynamics metadata. Scoped summaries null
pooled gap counts and noise diagnostics when tracks are excluded, because those
values cannot be assigned to the retained tracks from the saved metadata. Their
backward-gap reappearance estimates are then null in both units. This also
applies when rejected tracks are dropped from the audit tables.
Dropping rows also scopes the saved dynamics metadata, so reopening the result
cannot restore events from those rows.
After a split, merge, addition, deletion, move, or new track, Python compares
the final observations and recomputes changed tracks' segments with the recorded dynamics settings
and calibration, including the realised noise value. Unchanged tracks keep
their stored segment rows exactly, including after inverse operations restore
the original observations. A population replay refreshes pooled
diagnostics; it does not replace unchanged fits. The summary and trust are
reassessed over non-rejected tracks. `params.curation.dynamics_provenance`
records `recomputed_track_ids`, `preserved_source_track_ids`,
`n_hand_placed_points` (surviving added or moved points on recomputed tracks),
`diagnostics_scope`, and `noise_rule`. The `human_curated` caveat gives the
track and point counts when a recomputed track contributes to phase quantities.
If a required setting, calibration axis, or fitted tip coordinate is missing,
Python withholds segments and phase-derived summaries with
`dynamics.status: "stale_after_geometry_curation"`, sets
`params.measurement_contract.dynamics_status` to `withheld`, and raises
`dynamics_stale_after_curation` with one sentence explaining why replay failed.
Old phase bounds are never refitted as changepoints in the curated trajectory.
A moved point is a manual
observation (`det_id: -1`, `gap: false`); all detector-derived point
measurements on that row become null. Unchanged source points retain their
declared measurements through splits and merges. `params.curation.point_provenance`
names every added or moved point, and every point of a created track, with its
`point_source` and the invalidated measurement columns.
`params.curation.created_track_ids` lists the tracks a `new_track` operation
created that have no tracker proposal behind them (a split tail of one stays
listed; a merge with a tracked track leaves the list). It is present whenever
the log has a `new_track`, possibly empty, and absent otherwise; a curated
result reopened as the base of another pass reads it back. Current self-contained viewers emit
`manual_raw` or `manual_snapped_to_display_pixels`: their imagery is an
8-bit contrast-mapped sprite which may also be downsampled and lossy, not a
source-intensity plane. `curation.to_groundtruth` therefore refuses a log
with such a point, a reopened base whose `params.curation.point_provenance`
still names one, and a result curated by mtrack 0.1.0, which wrote no
`point_provenance`, when its `qc.curation` counts added or moved points or
created tracks (`docs/CURATION.md` §2, "Display-pixel snapping").

Curation operations may name their author (`docs/CURATION.md` §4). When an
assistant wrote any operation in the log, or the curated base still carries an
unconfirmed assistant decision, `params.curation.authorship` records `rule`,
`n_operations_human`, `n_operations_assistant`, `authors` (one entry per `kind`
and `name` with `n_operations`; an operation without `author` counts under the
document `curator` as `human`), and four sorted track-id lists:

- `assistant_proposed_track_ids`: an assistant `verify_track` that no person
  has verified or declined;
- `assistant_rejected_unconfirmed_track_ids`: an assistant `reject_track` that
  no person has rejected or restored;
- `assistant_changed_unreviewed_track_ids`: an assistant split, merge, point
  addition, move or deletion, or a track an assistant created, that no person
  has verified or rejected since;
- `needs_human_review_track_ids`: the union of the three.

`summary.curation_scopes` and `qc.curation_scopes` then add
`rejected_by_assistant_unconfirmed`, the population an assistant removed from
`non_rejected`. `qc.curation` always carries `n_operations_human`,
`n_operations_assistant`, `n_assistant_proposed`,
`n_rejected_by_assistant_unconfirmed`, `n_assistant_changed_unreviewed` and
`n_needs_human_review`; each is 0 for a log written in the viewer. It also
carries `n_tracks_created`, the number of `new_track` operations. Track
`status` keeps its three values: an assistant proposal is `unreviewed`, never
`verified`. A curated result reopened for another pass reads these lists back,
so an assistant rejection never becomes an unattributed one.

`mtrack.curation.v1` gained the `new_track` operation in 0.1.1
(`docs/CURATION.md` §4). It is the one operation without `track_id`: it names
the track it creates in `new_track_id`, and a `new_track` carrying `track_id`
is refused. The schema string is unchanged because no existing log changes
meaning: every reader rejects an operation it does not know, so a reader that
predates `new_track` refuses a log containing one instead of replaying part of
it, and a log without one replays as before.

`params.dynamics.marker_mode_source == "cli_argument"` records that
`--marker-mode labelled_tip` was supplied to the CLI. It is operator-declared
provenance, not verification of the imaging modality, and is omitted for
library calls, comet-mode runs, and runs where dynamics is skipped.

`pixel_size_calibration` and `frame_interval_calibration` report the exact
per-axis provenance used by QC. `physical_rate_calibrated` is true only when
both are trustworthy, and therefore controls every QC value expressed as a
distance per time. `verdict` is the human-readable QC judgement assembled from
the same bounded diagnostics; it must not introduce a physical claim whose
required calibration axis is unavailable.

`result_id` is `sha256:` plus the SHA-256 digest of canonical JSON containing
every top-level result field except `generated_at`, `result_id`, and
`detections`; the transport-only `params.viewer` subtree is also omitted. The
digest covers the source metadata, realised analysis parameters, tracks,
summary, and QC. It therefore changes when track coordinates, analysis
parameters, summaries, or QC change. It does not change when the same result is
written at another time, when the optional detections table is omitted, or when
the same scientific result is packaged for a viewer.

`pixel_size_um` and `frame_interval_s` must both be positive finite numbers,
and `calibration_source` must be exactly `metadata`, `user`, or `assumed`.

**`pixel_size_um` is a single scalar, so every analysed movie has square
pixels.** A source with unequal X and Y spacing is **resampled on load**: the
coarser axis is linearly interpolated onto the finer spacing (new sample j at
source position `j × fine / coarse`, no extrapolation), `pixel_size_um` is the
finer size, `params.load.pixel_resample` records `axis`, `factor`,
`from_x_um`, `from_y_um`, `to_um`, `method`, `source_shape_yx` and `shape_yx`,
and the `info` flag `pixels_resampled` states it. Pixel coordinates in the
result refer to the resampled movie. When the axes differ in size or source,
`params.load.pixel_size_axes` records each axis's size and source (`metadata`,
`assumed_equal_to_x` when the file gives X only, which adds the `info` flag
`pixel_y_assumed`, or `implausible`). A
declared Y outside the plausible range is a contradiction: the metadata pixel
size is withheld and `no_calibration` raised. A reader must never adopt the X
spacing for both axes of a file that declares a different Y. Doing so
reports every distance, speed and per-length frequency wrong by the pixel aspect
ratio, silently and with metadata-grade provenance. All three TIFF readers did
exactly that until 2026-08-02, because none of them read `YResolution`,
`PhysicalSizeY` or `YCalibration` at all, and the fixture that should have caught
it wrote Y equal to X. Resampling keeps this field a scalar and every consumer
correct; carrying two sizes would widen it to a pair and every consumer with it.
Note "per-axis provenance" elsewhere in this document means **spatial versus
temporal** — `pixel_size_source` and `frame_interval_source` — and never X versus Y.
`z_reduction` records the load-time Z policy as null, `max`, `mean`, `middle`,
or a nonnegative integer slice index. `axes_override` is null or one to 64
uppercase ASCII axis letters containing exactly one `Y` and one `X`. Only `Q`,
which denotes an unknown axis, may repeat syntactically so legacy provenance
such as `QQYX` can still be represented; the movie loader refuses every Q axis
rather than assigning unknown dimensions to time. When an override has
no `C`, `channel` must be zero. When it has no `Z`, `z_reduction` must be null
or the default `max` no-op policy. New writers include both fields. Result and
ground-truth readers accept their absence in legacy v1 documents. Both fields
are part of `result_id` when present. A null Z reduction means the policy was
not recorded; a null axes override means no explicit override was supplied.
For a selected Z plane, `params.load.source_z_index` records the resolved
zero-based index in the original stack, including when the policy is `middle`.
It is absent for projections, inputs without Z, and legacy results. Tracking
an already-loaded `Movie` preserves this index in the result's load parameters.
New writers additionally preserve `raw_axes`, `effective_axes`, and
`axis_interpretation_source`. `raw_axes` is the file reader's label before any
correction and is null for arrays or containers with no axis metadata.
`effective_axes` is the exact label used for channel selection, Z reduction,
and time interpretation. The source is `metadata` when those labels were used
unchanged, `user` for an explicit override, and `inferred` when mtrack changed
or supplied the interpretation. ImageJ `ZYX` without believable physical Z
spacing is not inferred: the loader requires an explicit `TYX` or `ZYX`
override because either automatic choice can fabricate science. Unknown Q,
position, scene, and repeat axes likewise cannot be flattened into time.
Legacy documents may omit all three. When `axes_override` is non-null,
`effective_axes` (when recorded) must equal it and the interpretation source
must be `user`.

`SourceMeta.path` may hold a local path while a process is running, but writers
serialize `source.path` as null. Absolute workstation paths expose usernames,
make otherwise identical result identities host-dependent, and are not durable
provenance. `filename` plus `sha256` identify the source bytes portably. Readers
continue to accept a string path in legacy documents.

OME per-plane `DeltaT` timestamps are reduced to `frame_interval_s` only when
the selected channel and Z plane have complete, unique `TheT` indices and pass
the frame-clock tests below. Other channels and Z planes do not invalidate
that plane's clock. A `max` or `mean` Z projection uses the first plane time
in each timepoint on the selected channel; its verification receipt records
`timepoint_reference="first_plane"` and `volume_span_s`, the last-minus-first
plane time in seconds for each source timepoint. Every projected Z plane must
have one timestamp at every timepoint, and each plane's clock is tested
against the median and the mean of the first-plane clock.

In the exact band every interval lies within 0.1% of the median plus 1 ns,
and a declared `TimeIncrement`, if any, lies within 0.1% of that median plus
1 ns. The interval is then `TimeIncrement` or the median
(`nominal_verified_by_delta_t`, `delta_t_regular`), and the receipt carries
`status`, `nominal_s`, `delta_t_interval_s` (the median),
`complete_time_indices`, `n_timepoints` and `n_plane_timestamps`. Outside it,
a clock gives an interval when it passes two tests. No gap: every interval
lies within 5% of the median, plus a stamp-resolution allowance of 1 ms or 5%
of the median, whichever is smaller. No structure: over every run of 2 or more
consecutive intervals, the mean interval lies within 2% of the interval
reported. The interval reported is the mean, elapsed time over steps
(`delta_t_within_tolerance`), and no speed fitted to 3 or more points of a
clock that passes is mistimed by more than 2.0% (docs/SCIENCE.md, "Frame
clocks"). A declared `TimeIncrement` agrees when it lies
within 2% of that mean, with no absolute allowance; otherwise the interval is
withheld (`conflict`), because an exported file can carry either field stale.
Outside the exact band every receipt, accepted or `conflict`, adds
`delta_t_mean_s`, `nominal_difference_s` (the declared interval minus the
mean, when one is declared), `max_deviation_s` (the largest departure of any
contributing interval from the median; null when an interval is not
positive), `tolerance_s` (null without a positive median), `max_run_deviation`
(the largest departure of a run's mean interval from the mean, as a fraction
of it; null for a single interval), `run_tolerance` and `min_run_intervals`. The
`frame_interval_irregular` copy of a `conflict` receipt adds `min_s` and
`max_s` over every contributing plane. A burst acquisition, missing timepoint,
duplicate, or a clock that fails either test cannot be represented by v1's
single scalar interval; the metadata interval is withheld, the warning gives
the reason, and temporal calibration is assumed unless the caller supplies
`frame_interval_s`.

A selection without `DeltaT` of its own, in an image whose other planes carry
it, is judged on the first of these clocks with complete stamps: another
channel on the same Z planes, another Z plane of the selected channel, any
other plane. When that clock passes both tests and agrees with `TimeIncrement`,
the selection takes the interval that clock is given: `TimeIncrement` inside
the 0.1% band, the clock's mean outside it
(`nominal_verified_by_neighbour_delta_t`), and `neighbour_clock` holds that
clock's receipt with its `channel` and `z`. An irregular or contradicting
neighbour, no `TimeIncrement`, or no neighbour with complete stamps
(`neighbour_clock` null) withholds the interval. A file without `DeltaT` keeps
`TimeIncrement` (`nominal_only`). `params.load.frame_interval_verification`
records `nominal_only`, `delta_t_regular`, `nominal_verified_by_delta_t`,
`delta_t_within_tolerance`, `nominal_verified_by_neighbour_delta_t`,
`delta_t_supersedes_nominal`, or `conflict` with its evidence.

A microscope file (`.lsm`, `.nd2`, `.czi`, `.lif`, `.oib`, `.oif`) is judged by
the same rules: its X and Y pixel sizes and its per-plane time stamps for the
selected channel and Z plane, with the nominal interval the file declares. One
rule differs. Stamps read frame by frame, for the selected frames, in a unit
the format defines (`.lsm` `CZ_LSMINFO TimeStamps`, `.nd2` per-frame
relative times, `.czi` subblock `AcquisitionTime`, `.oib` and `.oif`
per-plane `AbsPositionValue`) supersede a declared interval more than 2%
shorter than their mean when they pass both tests
(`delta_t_supersedes_nominal`), and the load warns with both values: the
declared interval is the setting the acquisition asked for, which hardware can
lag but not beat. Stamps shorter than the declaration, the `.czi` TimeStamps
attachment and the `.lif` TimeStampList never supersede it.
`params.load.reader` names the format, the reader package and its version, and
`params.load.metadata_fields` names the file fields that gave `pixel_size` and
`frame_interval` (null where the file gave none that passed). A file that holds
several images (and an OME-TIFF of several images) records the one measured in
`params.load.series` as `{index, name, count}`, and a kymograph of it carries
the same object as `source.series`; every route that reopens the movie passes
`index` back. The CLI reads plain digits and `index:N` as zero-based indexes.
Python and the connector read integer inputs as zero-based indexes and
strings as names unless they use the `index:N` form. The `name:TEXT` form
can select a numeric or prefixed name. Fiji and Bio-Formats titles such as
`file.czi #2`, `file.nd2 (series 2)` and `Series 2` are one-based aliases
when they do not match a native image name. Lists and replies for an opened
image show both numbering conventions on multi-image files. A single-image
file records `params.load.series` only when it is
a microscope file, so TIFF results are unchanged. An Olympus `.oif` keeps its
pixels in the `.tif` files of the folder beside it, so its `source.sha256`
covers the `.oif` file and every `.tif` and `.pty` file of that folder, and
`params.load.source_files` records the rule, the folder and the file count.

A load that needs the person to choose or act raises `mtrack.io.MovieAnswer`
(a `ValueError`): a file of several images opened without `series`, a `series`
that names no image, a layout mtrack does not measure, a reader package that is
missing, outside the versions mtrack reads with, or in need of a newer Python,
and a file its reader cannot parse. `python -m mtrack` (every subcommand),
`python -m mtrack.planes`, `python -m mtrack.gallery`, `python -m mtrack.app_tools`
`python -m mtrack.regions` and `python -m mtrack.datasets` exit with status 3
for it, and no other outcome
exits 3. The text is the last thing on stderr, from the last line that starts
`error: `. It lists at most 40 images, then one line with how many more there
are and their index range, and stays under 8,000 characters; image names are
escaped, cut at 80 characters and quoted. `mtrack planes --describe --json`
also prints `answer` (`kind`, `text`, `n_images` and the listed `images`) on
stdout. The call's own arguments (an axes override, channel, z, frame range)
and the decode budget refuse with status 2, as for a TIFF.

Tracking an already-loaded `Movie` preserves its source frame window in
`params.load.frame_range` and the original indices in `source_frame_indices`.
Gallery result items loaded from a source path reuse that window, channel,
Z selection and axes override. Viewer and gallery pairing refuse a declared
channel or Z selection that differs from the supplied `Movie`, naming both
selections in the error.
`mtrack suggest` accepts the same `--axes`, `--z`, `--channel`, `--frames`
and `--max-frames` selection as `mtrack track` and measures that selected movie.
Both commands resolve and clamp negative frame indices against the source
frame count before applying `--max-frames` to the selected window.

Tracking a `max` or `mean` Z projection adds the `warn` flag `z_projection_2d`.
It asks the reader to treat speeds as 2-D estimates that can understate motion
through z. The pipeline preserves it alongside QC-owned flags, and
`mtrack.trust.FLAG_EFFECTS` makes it a caveat on both quantities.
Single-plane, `middle`, and ordinary TYX analyses do not add it. A single plane
or `middle` of a Z stack adds the `warn` flag `z_plane_2d` instead: speeds are
in-plane and track endings include exits from the focal plane. When per-plane
`DeltaT` gives a projection's volume scan time, `params.load.volume_scan_s`
(and the kymograph's `source.volume_scan_s`) records the largest span, and a
span above 10% of the frame interval adds the `warn` flag `z_scan_time`. Both
are caveats on both quantities.

Writers and readers reject invalid calibration rather than serialising
`Infinity` as `null` or allowing a provenance label to bless non-physical
units. New writers also record the two per-axis source fields. Their non-null
values use that same enum; `null` or absence means only that a legacy document
did not preserve the axis-level provenance. The aggregate is `assumed` when
either axis is assumed, otherwise `user` when either axis was supplied by the
user, otherwise `metadata`. Readers require explicit axes and the aggregate to
agree. On a legacy aggregate `assumed` document with no per-axis provenance,
both physical axes remain unknown rather than being inferred from fallback
numbers.

Physical track fields follow their required axes independently:
`duration_s` is `null` without trusted time calibration;
`displacement_um` and `path_length_um` are `null` without trusted spatial
calibration; and `mean_speed_um_min` and `speed_sd_um_min` are `null` unless
both axes are trusted. Dimensionless fields (`straightness`, `direction_rad`,
and `msd_alpha`) remain measurable in pixel/frame coordinates. The Python
`Result.track_stats` table uses `NaN` for the same unavailable cells.
The standalone `mtrack.dynamics.msd` table follows the same rule per axis:
`lag_s` needs trusted time, `msd_um2`/`pair_sd_um2` need trusted space, and
`msd_at_1s_um2` needs both; its dimensionless alpha and fit R² remain available.

`summary.median_path_speed_um_min` is the median of per-track accumulated path
length divided by elapsed time. Localisation error contributes positively to
every step, so this is a noise-sensitive linking/geometry descriptor, **not a
microtubule growth-rate estimator**. `summary.median_speed_um_min` is retained
as a deprecated v1 alias with the same value. Scientific headlines use the
fitted `growth_rate_um_min.median` when dynamics is available.

### Raw path measurements and QC eligibility

New results retain measured per-track `mean_speed_um_min` and
`speed_sd_um_min`, and the raw summary median, when QC runs. `qc.assess`
does not change measurement tables or summaries. Its optional flag update
replaces the prior QC-owned flags; it does not accumulate stale findings from
earlier thresholds. `append_flags=False` leaves the input result untouched.

`qc.path_speed_report` records the derived reporting decision:

```json
{
  "raw_median_um_min": 12.0,
  "reportable_median_um_min": 10.0,
  "n_tracks_considered": 3,
  "n_tracks_eligible": 2,
  "n_tracks_excluded": 1,
  "n_tracks_unavailable": 0,
  "population_scope": "all_tracks",
  "exclusion_reason": "path_speed_unreliable"
}
```

The population scope is `all_tracks` or `non_rejected`; the latter omits tracks
whose recorded review status is `rejected`. Considered tracks have finite
measured path speeds and trusted calibration on
both axes. The eligible and excluded populations partition those tracks.
The excluded population is the intersection of considered tracks with
`qc.path_speed_unreliable_track_ids`. That list contains unique scoped IDs
selected by the existing path-inflation and straightness criteria, and may
also flag tracks whose speed is unavailable. Unavailable tracks lack a finite
calibrated path speed, including represented tracks without statistics. The
considered and unavailable counts sum to the scoped track count. Readers check
counts, exclusion IDs and medians against retained records, allowing the
existing six-decimal serialization precision. A missing median is `null`, never zero.
`qc.median_speed_um_min` remains an alias of the reportable median. Expected
assay-rate ranges flag results for inspection and do not exclude tracks.
`qc.assay` names the band `implausible_speed` used, `qc.assay_label` describes
it, and `qc.plausible_growth_um_min` gives its growth range in µm/min. The
default `unknown` band is 0.2–40; `mtrack.track(assay=...)`, `mtrack track
--assay` and the connector's `mt_track` input `assay` choose another key of
`mtrack.qc.PLAUSIBLE_SPEED_UM_MIN` (`in_cell_comet` is 8–30). `mt_track`
rejects a result whose `qc.assay` differs from the assay it was given.
Curation re-runs QC with the assay the source result recorded.

The command line's printed summary (`mtrack track`, `mtrack apply-curation`)
reads every number from the result it writes, puts the answer first, prints
each number once and spells the micrometre `µm` throughout. After the
calibration line it prints each quantity as one row, `growth rate` and
`event rates`: the value (median, IQR, tracks and segments; the event rates
per minute of growth) and the status words of `qc.trust`, or `withheld
(code): reason` or `not measured: reason` from the trust line when the status
withholds the value. When the event rates are withheld or not measured for the
reason the growth rate gives, their row reads `withheld: same reason`. A flag
that blocks or qualifies the growth rate prints under its row as its opening
sentence; the codes of the flags that affect only the event rates and of the
routine notes follow on the `event flags` and `notes` rows. A `tracking` row
gives the marker, the detection and track counts and the linking distance. The
last line, `next:`, spells the first reason's remedy as a command-line option
with an example value; when that reason asks for another linking distance, it
gives the `mtrack check` command (§9) for this run at that distance.
`--verbose` adds, under `details:`, the channel and calibration sources, the
fitted feature (`growth rate (fitted EB-comet segments)`, or `labelled-tip
growth segments`), the two trust lines whole, the track-length minimum and mean
duration and the linking distance in µm with a 20 µm/min comet's step; then
every flag in full, grouped by what it affects (each flag's opening sentence
when either quantity is withheld, because a full message can quote the withheld
number), and `verdict:` with `qc.verdict` as written, which on a run with an
unknown axis is the writer's calibration-only statement. A stored trust line
that is not of the shape `mtrack.trust` writes prints as its status alone. `mtrack track`
writes `replaced PATH` instead of `wrote PATH` for an output that already
existed. `apply-curation` counts tracks as
kept (`summary.n_tracks_analysed`), rejected (`qc.curation.n_rejected`) and
analysed before curation (`qc.curation.n_tracks_before`). A flag message that
names the detection overlay gains, in the printed copy only, where the overlay
is: the Detections layer of the page `mtrack track --html PAGE.html` writes.
The stored message is unchanged.

Human-facing summaries lead with the reportable median and its eligible /
considered denominator. Raw values remain available for audit and subsequent
reassessment; they must not be described as QC-qualified values. The optional
report is absent in legacy records. Values already nulled by an older QC pass
cannot be recovered by relaxing thresholds; rerun the measurement from its
source. Curation still uses its recorded non-rejected population for scientific
summaries and QC while retaining rejected observations in the audit tables.

Independent summary and QC fields follow the same per-axis rule, including
nested statistic blocks: `_um` quantities require spatial calibration, `_s`
and `_min` quantities require temporal calibration, and speeds require both.
Pixel/frame diagnostics, track/detection counts, and other dimensionless
evidence that does not depend on dynamics segmentation remain available.
Dynamic-instability segmentation is different: its state classification uses
speed-based cutoffs and therefore requires both axes. If either axis is unknown,
all dynamics-derived rates, frequencies, transition counts, percentages and
segment labels are withheld together; `summary.dynamics` records only
`status: "skipped"` and the reason.

The writer enforces this projection even for a manually assembled `Result`; the
reader applies it again to legacy v1 documents before they can be re-emitted.
On incomplete calibration, `qc.physical_rate_calibrated` is recomputed as false
and any legacy free-text `qc.verdict` is replaced with a calibration-only
statement, because numeric masking cannot prove that old prose did not quote a
fallback-derived value. A QC flag keeps its structured `level` and `code`, but
its message is replaced with a neutral withholding statement when it quotes a
physical unit whose required axis is unavailable. Dynamics-only flags such as
`segments_from_comets`, `labelled_tip_mode_asserted`,
`border_censoring_informative` and `catastrophe_bracket_inverted` are omitted
when the segmentation they describe has been withheld.

The optional `tip_y_px`, `tip_x_px`, and `comet_length_px` fields are
contract-defined measurements, not transient detector internals. When a
detector emits them, the product linker carries them into `tracks[].points`,
the JSON writer preserves them, and the reader restores them. Interpolated gap
points use `null` because no detection exists from which to make the
measurement.

In comet mode a negative fitted interval is represented as
`kind: "pause", backward: true`: it is not observable shrinkage. Its duration
is reported under `summary.dynamics.time_backward_comet_min` and is excluded
from `time_growth_for_fcat_min`. It is also left out of both shares of
`summary.percent_time`, whose comet-mode denominator is growth time plus
forward-pause time: a backward interval is a likely mislink, and counting it
as pause let one mislinked block turn a comet's growth into pause time.
In either mode each share is `100 * part / whole` as computed, except that a
share within 1e-9 percentage points of 0 or 100 is reported as exactly 0 or
100: summing the same durations in two orders leaves a residue of that size.
Ordinary pauses bridged for transition counting
remain separately visible in `time_bridged_pause_min` and are also excluded:
bridging changes the event numerator, not the canonical growth-only exposure.
Consequently `time_growth_for_fcat_min == time_growth_min`. Bridging applies
to the strict convention; under `strict_transitions=false` the events are
counted on the raw sequence, and `time_bridged_pause_min` and
`transition_matrix_bridged` describe the bridged reading for comparison only.
The one exception is a region-restricted comet run, where the region-boundary
band also leaves the exposure of the termination estimates; `lower` keeps all
growth time (see "Supplied analysis inputs" below).

Likewise, comet-mode `kind: "pause", backward: false` is an operational
slow-or-ambiguous **visible comet state**, not proof that the underlying
microtubule paused. The enum stays unchanged in v1; user-facing renderers must
name the modality-specific interpretation.

`catastrophe_freq_per_min.upper` and `.lower` are **not ordered by
construction.** `upper` counts track terminations of unexplained cause; `lower`
counts backward gaps, which are mid-track events and so can occur in tracks that
survive to the last frame and never terminate. `lower` is therefore not a subset
of `upper` and may exceed it. `summary.dynamics.catastrophe.bracket_inverted` is
`true` when the reported `lower` exceeds the reported `upper`, and the
`catastrophe_bracket_inverted` flag accompanies it; while that flag is present
the two fields are two estimates and the span between them is not an interval.
`bracket_inverted_per_min` and `bracket_inverted_per_um` (bool or null) compare
the reported rates in each unit; a unit whose `lower` or `upper` is null is not
compared and its field is null. When both estimates divide by the same growth
(no region, an empty boundary band, or segmented mode), `bracket_inverted`
compares the counts, which then order the same way as the rates. On a
region-restricted comet run `lower` divides by more growth than `upper`, so
more backward gaps than terminations need not make `lower` the larger rate;
there `bracket_inverted` is `true` when either unit is inverted, `false` when
at least one unit was compared and neither is, and null when neither unit
could be compared. It is null whenever either count is null.
The counts behind both remain in `summary.dynamics.catastrophe` as
`n_events_upper` and `n_events_lower`, beside their denominators
`growth_time_min` and `growth_time_lower_min`, and comet-mode QC mirrors the
counts and the flag as `catastrophe_n_events_upper`,
`catastrophe_n_events_lower` and `catastrophe_bracket_inverted`.
New v1 writers also emit the same two values under their operational names,
`unexplained_termination_rate` and `backgap_linked_reappearance_rate`, in both
the per-minute and per-micrometre blocks. `upper` and `lower` remain deprecated
aliases for compatibility. A renderer must name the two estimators separately;
it must never format them as a numeric range, even when they happen to be
ordered.

New writers always include `result_id`. Readers accept legacy v1 files without
it and compute the identity in memory. When the field is present, readers
recompute it and reject a mismatch. Curation logs use this value to identify
the result they were written against. Source-file SHA and track counts are
supplementary checks. Timestamps remain audit metadata and do not block replay
when the content identity matches.

### Supplied analysis inputs: external detections and a region of interest

Both inputs are optional. A run that uses neither writes none of the fields
below, so its document is unchanged.

**Detections from another tool.** `mtrack.track(detections=..., detector=...)`
and `mtrack track --detections FILE.csv --detector-name NAME` link a supplied
table instead of running mtrack's detector. Linking, filtering, statistics,
dynamics and QC are the standard pipeline. The run records:

```jsonc
"params": {
  "measurement_contract": { "detector_method": "spotiflow", "…": "…" },
  "detect": {
    "method": "spotiflow",                 // equals detector.name
    "source": "external",                  // absent for mtrack's own detectors
    "detector": {
      "name": "spotiflow",                 // ^[a-z][a-z0-9_.-]{0,63}$; never dog, log or steerable
      "version": "0.6.0",                  // string or null
      "checkpoint": "general@0.6.0",       // string or null: checkpoint, revision or weights hash
      "…": "…"                             // other JSON provenance, sorted keys, at most 64 KiB in all
    },
    "detections_file": {                   // null for an in-memory table
      "filename": "real.detections.csv",   // basename only
      "sha256": "…",                       // of exactly the bytes parsed
      "bytes": 81234
    },
    "n_rows_supplied": 2140,
    "columns_used": ["frame", "y_px", "x_px"],
    "ignored_columns": ["model_probability"],
    "det_id_source": "assigned_in_row_order",   // or "supplied"
    "frame_index_convention": "…",
    "coordinate_convention": "…",
    "preprocessing_applies_to": "drift_qc_and_display_only",
    "n_detections": 2140
  }
}
```

`params.detect_suggestion` is not written, so every detection-threshold field
of `qc` is null. The table needs `frame` (the 0-based source-file frame index),
`y_px` and `x_px` (0-based pixel centres, accepted in [0, H-0.5] by
[0, W-0.5]). Every row must lie on an analysed frame: under a frame
selection, a whole-movie table and a table numbered from 0 on the selection
are both refused. Optional columns are `det_id` (unique non-negative integers,
assigned in row order when absent), `intensity`, `snr`, `sigma_px`,
`angle_rad`, `elongation`, `tip_y_px` and `tip_x_px` (both or neither, in
every row), and the comet profile columns. A missing optional column is null.
Duplicate `(frame, y_px, x_px)` rows, a header that names one column twice,
non-numeric or infinite values, more than 5,000,000 rows, a file over
1,600,000,000 bytes, and more than one row per 4 px² in one frame are refused. So
is any row the result writer would refuse: a tip more than 64 px from its
centroid or from the image, a negative comet width, `comet_length_px` unequal
to `comet_halfmax_extent_px`, or `tip_direction_asymmetry` outside 0 to 1.
The loader validates these coordinates as supplied. For Fiji Results CSVs
with `X`, `Y` and one of `Slice` or `Frame`, it accepts the Fiji measurement
headings with or without a row-number column. `--fiji-results-units` declares
`px` or `um`. The loader subtracts one from the frame. It divides micrometre
coordinates by the movie's confirmed pixel size, then adds the movie's ImageJ
origin to either input unit. An unreadable origin is refused. The conversion records a shifted origin as
`origin_xy` in pixels, and any `Ch` value must match the selected channel
after subtracting one.
If pixel input fits within the calibrated field and the dimensions in pixels
are at least four times the dimensions in micrometres, the reply warns and the
conversion record sets `looks_calibrated` to true. Declared micrometre
coordinates outside the calibrated field are refused.
`method`, the detector-only arguments and
`correct_drift=True` are refused alongside `detections`.
`Result.detections.frame` holds the analysed-frame index.

`qc.detection_checks` is present only for supplied detections:

```jsonc
"detection_checks": {
  "source": "external", "detector": "spotiflow", "detector_version": "0.6.0",
  "mean_snr": "not_assessable",            // no snr column; or "computed_from_supplied_snr",
                                           // or "no_finite_values" (an snr column with no finite
                                           // value on the analysed detections)
  "threshold_sensitivity": "not_assessable",
  "positions_on_movie": "passed"           // only when the supplied points passed the check
                                           // against the movie (params.detect.position_check)
}
```

**Region of interest.** `mtrack.track(roi=...)` and `--roi 'y,x;y,x;...'`
(`--roi='y,x;...'` when the first coordinate is negative) take a rectangle `(y0, x0, y1, x1)` (two corners on the command line), a
polygon of at least three `(y, x)` vertices, or a list of both, in source
pixels. Polygons must be simple and must not overlap (touching is allowed):
at most 64 shapes of up to 1024 vertices each, with vertices kept to six
decimals. A region with no area inside the field is refused. Detections
outside the region are dropped before linking, for either detector source.
A region together with `correct_drift=True` (`--correct-drift`) is refused,
because drift correction moves detections off their source-pixel positions.
The CLI also accepts `--roi-file` with an ImageJ area ROI or ROI set. The
recorded outlines trace the source pixels Fiji counts, and any saved channel
must match the selected channel.

```jsonc
"params": {
  "roi": {
    "polygons_yx": [[[40.0, 40.0], [40.0, 120.0], [120.0, 120.0], [120.0, 40.0]]],
    "shapes": ["rectangle"],               // rectangle | polygon, one per polygon
    "coordinate_convention": "…",
    "inside_rule": "…",                    // closed union: a boundary point is inside
    "boundary_px": 5.0,
    "exit_extrapolation_frames": 1,
    "n_detections_before_roi": 198,
    "n_detections_outside_roi": 81
  }
},
"summary": {
  "n_detections": 117,                     // inside the region
  "analysis_region": {
    "kind": "roi", "n_polygons": 1,
    "area_px2": 6400.0,                    // inside the field's continuous extent
    "area_um2": 73.27,                     // null without spatial calibration
    "field_area_px2": 25600.0,
    "fraction_of_field": 0.25
  },
  "dynamics": {
    "time_growth_for_fcat_min": 3.1,       // time_growth_min minus the band below
    "time_growth_region_boundary_band_min": 0.6,
    "length_grown_region_boundary_band_um": 0.9,
    "catastrophe": {
      "terminations": { "movie_end": 3, "border": 0, "region_boundary": 5,
                        "interior_cause_unknown": 1 },
      "growth_time_min": 3.1,              // termination estimates' denominator
      "growth_length_um": 41.2,
      "growth_time_lower_min": 3.7,        // lower's denominator: all growth
      "growth_length_lower_um": 42.1,
      "bracket_inverted": false,           // also bracket_inverted_per_min, _per_um
      "region_boundary_rule": "…"
    }
  }
},
"qc": { "analysis_region": { "fraction_of_field": 0.25, "n_tracks_ending_at_region_boundary": 5, "…": "…" } }
```

A growth-ending track whose last point lies within `boundary_px` of the
region boundary, or whose final per-frame displacement carried forward
`exit_extrapolation_frames` frames leaves the region, counts under
`terminations.region_boundary`. The region boundary is the outline of the
union of the shapes: an edge that two touching polygons share lies inside the
region and is not boundary. Precedence is movie end, then field edge, then
region boundary. Such a track is in neither catastrophe estimate. In comet
mode, the growth time and length of every interval that ends where an ending
would be read that way leave `summary.dynamics.catastrophe.growth_time_min`
and `growth_length_um`, the denominators of the termination estimates
(`upper`, `unexplained_termination_rate` and `excluding_border_terminations`).
`lower` (`backgap_linked_reappearance_rate`) counts backward gaps, mid-track
events in tracks that go on, so it divides by all growth time and length,
recorded in `catastrophe` as `growth_time_lower_min` and
`growth_length_lower_um`. Without a region each pair equals the other.
`AnalysisRegion.from_record(params.roi)` rebuilds the
region exactly, and `dynamics.compute_summary(..., analysis_region=params.roi)`
recomputes the summary with it.

### Trust per quantity (`qc.trust`)

`qc.trust` says, for each number mtrack reports, whether it can be used.
`mtrack.trust.assess_trust` computes it once, when QC runs (`qc.assess`, and
again when curation adds its flags), and writes it into the result. Every
surface prints what it says and decides nothing for itself. Withholding governs
what a surface prints, not what is stored: a withheld `growth_rate_um_min`
stays in `summary`. A result written before `qc.trust` existed has no such
key. The pages and the connector report it as before, with one sentence saying
it predates the trust status. In Python, `mtrack.trust.trust_for_result` gives
it a status by the current rule, and `mtrack table` uses that. A `qc.trust` of
the wrong shape (§8.1 lists the checks) is unreadable: the tracking page, the
gallery and the region page print no number for it and say "status
unreadable".

- `growth_rate` covers `summary.growth_rate_um_min` (and the shrinkage rate,
  a fitted speed from the same tracks). `event_rates` covers the catastrophe,
  rescue and comet-disappearance estimates.
- Two summary quantities take a status they do not have of their own:
  `dynamicity_um_min` follows `growth_rate`, and `percent_time` (growth, pause
  and shrink) follows `event_rates`. The results page also hides its
  transition table when `event_rates` is withheld or not measured.
- `status` is `usable`, `usable_with_caveats`, `withheld` or `not_measured`.
  `withheld` means the result holds a value that no surface prints;
  `not_measured` means the result holds no value. `blocking` is non-empty
  exactly when `status` is `withheld`; `caveats` may be non-empty for
  `usable_with_caveats` and `withheld`; both are empty for `usable` and
  `not_measured`, whose `line` says why there is no value.
- Each reason is `{ "code", "source", "reason" }`. `source` is `flag` (its
  `reason` is the flag's opening sentence), `calibration`, `linking_gate` or
  `measurement`. The non-flag codes are `pixel_size_unknown`,
  `frame_interval_unknown`, `pixel_size_out_of_range`,
  `frame_interval_out_of_range`, `linking_gate_truncates_growth`,
  `linking_gate_unverified` (a caveat), `tracks_not_directed`,
  `motion_explained_by_drift`, `qc_not_run`,
  `catastrophe_sampling_collapse`, and the growth-rate caveats
  `growth_rate_setting_sensitive` (a varied setting moved the median past its
  expected error), `growth_rate_linking_unmeasured` (no other linking
  distance gave a rate) and `growth_rate_error_uncalibrated` (the step per
  frame lies outside the simulated range, or no step is recorded, so no error
  can be stated). None of them is a flag code, and none may become one.
- A usable growth-rate `line` states its expected error, by the median step
  per frame (`mtrack.trust.GROWTH_EXPECTED_ERROR_PERCENT`, `docs/SCIENCE.md`
  §5.7), and the range the median took over the settings the call varied. The
  measurements behind it are in `qc.growth_without_flagged_tracks`
  (`ratio` of the median without zigzag tracks to the median with them),
  `qc.growth_without_reversal_fits` (the same without the growth fits listed
  in `summary.dynamics.phase_sampling_resolution.growth_segments_with_unresolved_reversals`
  as `[track_id, segment_index]` pairs),
  `qc.growth_sensitivity` (`linking` and `threshold`: the re-run distances or
  thresholds that printed a rate and their `medians_um_min`) and, when the
  distance was automatic, `qc.linking_search` (`tried_px`, `chosen_px`,
  `first_reason`, `outcome`: `not_needed`, `passed`, `no_rate`, `no_distance`
  or `limit`). A linking record's `search_start` holds the automatic
  distance's median, kept in the range but not counted as another setting.
  Outside `GROWTH_CALIBRATED_STEP_PX` the caveat `growth_rate_error_uncalibrated`
  replaces the figure. A flag whose effect one of these measures lowers the status only
  when its shift exceeds the expected error.
- `line` is one sentence a person can read aloud. It carries the value when
  the status is usable and never when it is withheld.
- `next_step` is one short instruction for that quantity, stored for Python
  and connector callers: an action on the data or a tool, never how to word
  the number. The CLI prints the growth-rate instruction verbatim
  after `next:`; when available, a separate `check:` line repeats the movie's
  options in a complete command. Older trust blocks are reassessed to add it.
  The connector leaves out a stored step that begins "quote" (written before
  revision 16 for a usable quantity) and cuts "before quoting ..." from an
  older withheld step.
- `routine_notes` lists the flag codes that fired but change no reported
  number.

The comet event-rate `line` names segmented growth time as its denominator.
`mtrack synth` also reports a validation estimate over whole-track time for
tracks with at least three measured detections, including their pauses; its
reply names that basis beside the number and explains the difference from
the result's unexplained-ending estimate. Both exclude endings in the last
movie frame, and neither identifies biological catastrophe.

A quantity is withheld only when something measured in this movie shows that
the number is unreliable. A setting that could cause trouble, such as a
linking distance far wider than the steps, is a caveat.

The status is decided in this order: no analysed track gives
`not_measured`, naming any calibration reason in its `line`; a calibration
reason withholds, even when no value was computed (the automatic linking
distance is derived from µm/min); no stored value gives `not_measured`, and a blocking
reason that would have withheld one is named in its `line`; any other
blocking reason withholds; a caveat gives `usable_with_caveats`; otherwise
`usable`. QC that did not run (`qc.partial`) withholds both (`qc_not_run`).

**Calibration.** An unknown axis blocks both quantities. So does a known value
outside the range a light microscope produces, which is how a unit slip shows:
pixel size 0.005 to 10 µm/px, frame interval 0.005 to 600 s. The reason names
the likely slip and the value it most likely meant (107 µm/px: nanometres
typed as micrometres, 0.107; 2000 s: milliseconds typed as seconds, 2). The
pages then treat the named axis as unknown and give speeds in px/frame or
px/min.

**Linking gate.** A raw-displacement linking distance blocks both quantities
(`linking_gate_truncates_growth`) when the 95th-percentile observed
single-frame step reaches 80% of it and the 99th percentile reaches 95%
(the 80% rule alone when no 99th percentile is recorded): the steps pile up against the distance,
so the tracker refused real comet steps longer than it. The reason advises a
distance 1.5 times wider, capped below the distance at which
`linking_too_permissive` calls the gate faster than any microtubule (three
times the recorded `reference_speed_um_min` step); it is terminal ("no linking distance passes both
checks on this movie at this frame interval") when the spots are also crowded
or the cap is reached. The rule reads only the observed steps, so naming an
assay cannot clear it, and slow comets whose steps stay far inside a small
distance are not withheld. A 20 µm/min step appears in the reason only as a
labelled hint for scale.

**Measurement.** `tracks_not_directed` blocks both quantities on comet data
when more than 30% of the analysed tracks zigzag more than they advance
(`qc.fraction_tracks_path_speed_unreliable`: path over 1.35 times the net
range, under half of it kept as displacement). Comet tracks are straight;
tracks built from shuffled frames or from noise are not, and their fitted
"rate" is a property of the linking distance. When the gate also truncates,
the reason says to widen it first and to stop if the tracks still zigzag.
Labelled-tip data is exempt, because a tip that grows and shrinks retraces its
path. `motion_explained_by_drift` blocks both when at least half the tracks
move with the uncorrected drift (`qc.fraction_tracks_moving_with_drift`),
whatever the track count. Raw direction reversals lost before labelled-tip events were counted
(`catastrophe_sampling_collapse_suspected`) block the event rates.
In both labelled-tip and comet modes they block the growth rate when at least
5% of fitted growth segments contain an unresolved direction change, or when
fewer than 20 growth segments exist and any is affected. A median tolerates a
small contaminated share: below this threshold, a caveat reports the affected
and total counts and asks the reader to check the zigzag tracks.
`summary.dynamics.phase_sampling_resolution` records
`n_growth_segments_with_unresolved_reversals` and `n_growth_segments` as integers,
and keeps `growth_rate_contains_unresolved_reversals` true when the affected
count exceeds zero. An affected fit has unmatched reversals on that track
strictly inside the samples used to fit its growth slope. Shared boundary
samples omitted from the slope do not count. Reversals confined to other
tracks or fitted phases do not affect a clean growth fit. Curation keeps
the original fit-noise parameter for this screen while clearing pooled gap
counts. The boolean and growth counts are null when the reversal check cannot
run. When an older result records a collapse but lacks the boolean or counts,
reassessment rebuilds them from saved points, segments and fitting parameters;
if reconstruction is unavailable, the growth rate is withheld.

**Flags that block by trigger.** `linking_too_permissive` withholds when its
same-frame crowding trigger or its merged-track trigger holds, because both
are measured in this movie's tracks; when only the gate-width triggers hold
(the gate over twice the 95th-percentile step, or over three times a 20 µm/min
step) it is a caveat. Its narrower distance is 0.75 times the gate but never
below the observed 95th-percentile step divided by 0.8, so the re-run cannot
pile the steps up, and never below one frame's step of a fast comet (the top
of the named assay's band, or 20 µm/min). The second floor is an assumption
that governs only the advice: on the real EB3 movie, whose steps fill any
distance set, repeated narrowing otherwise cleared every check at 7 px, a
third of a 20 µm/min step. When a floor reaches the gate, the reason is
terminal.
`few_tracks` withholds the growth rate only when its median rests on fewer than
12 growth segments; from 12 to 29 it is a caveat whose opening names the count.
The count is of segments, the values the median is taken over, so a labelled
tip that grows many times counts each growth phase (VALIDATION.md §5.8).
`drift_uncorrected` withholds the growth rate only when at least 20 tracks were
analysed; on a sparser movie a few comets moving the same way read as stage
drift, so it is a caveat whose reason does not advise correcting it.
`implausible_speed` withholds the growth rate only when the median is outside
0.2–40 µm/min, the band for an unspecified assay; inside it, a speed outside
the named assay's band is a caveat, because that band is a prior about the
sample and not a measurement of the movie.

**What no rule can see.** A frame interval or pixel size typed wrong but inside
the plausible range scales every rate and leaves every check silent: a frame
interval entered as half its true value doubles the growth rate under a usable
status. The status also cannot see a detection bias that shortens or misses
comets uniformly.

Each flag code affects each quantity in one of three ways; a code with no
effect on either is a routine note. `mtrack.trust.FLAG_EFFECTS` is the table,
and a test fails when a flag code is missing from it.

| code | growth_rate | event_rates |
|---|---|---|
| `no_calibration` | blocks | blocks |
| `dynamics_skipped_no_calibration` | blocks | blocks |
| `linking_too_permissive` | blocks (caveat when only a gate-width trigger holds) | blocks (caveat when only a gate-width trigger holds) |
| `implausible_speed` | blocks | caveat |
| `drift_uncorrected` | blocks (caveat with fewer than 20 tracks) | caveat |
| `orientation_unresolved` | blocks | blocks |
| `dynamics_stale_after_curation` | blocks | blocks |
| `curation_log_inconsistent` | blocks | blocks |
| `no_detections` | blocks | blocks |
| `marker_mode_unrecorded` | — | blocks |
| `dynamics_below_phase_resolution` | — | blocks |
| `detection_count_threshold_dependent` | caveat | caveat |
| `detection_quality_unassessed` | caveat | caveat |
| `linking_external` | caveat | caveat |
| `low_snr` | caveat | caveat |
| `few_tracks` | blocks (caveat with 12 or more growth segments) | caveat |
| `noise_dominated_tracking` | caveat | — |
| `human_curated` | caveat | caveat |
| `assistant_edits_unreviewed` | caveat | caveat |
| `roi_restricted` | caveat | caveat |
| `z_projection_2d` | caveat | caveat |
| `z_plane_2d` | caveat | caveat |
| `z_scan_time` | caveat | caveat |
| `pixels_resampled` | — | — |
| `pixel_y_assumed` | — | — |
| `segments_from_comets` | — | caveat |
| `labelled_tip_mode_asserted` | — | caveat |
| `catastrophe_near_sampling_ceiling` | — | caveat |
| `border_censoring_informative` | — | caveat |
| `catastrophe_bracket_inverted` | — | caveat |
| `many_interpolated_points` | — | caveat |
| `many_short_tracks` | — (routine) | — (routine) |
| `drift_not_estimable` | caveat | — (routine) |
| `padding_excluded` | — (routine) | — (routine) |

An extension code the table does not know is a caveat on both quantities at
`warn` level and a routine note at `info` level.

`qc.verdict` opens with the two trust lines. It states a growth rate, a
shrinkage rate or an event-rate estimate only when that quantity is usable,
and closes with the routine notes and the statement that a usable number is
not a validation against ground truth.

### Flag codes (stable identifiers — the viewer keys off these)

| code | level | meaning |
|---|---|---|
| `no_calibration` | `warn` | `calibration_source == "assumed"` means at least one calibration axis used a fallback. The flag message states which axis when provenance is available: missing pixel size makes distances, speeds and per-length frequencies unavailable; missing frame interval makes durations, speeds and per-time frequencies unavailable |
| `dynamics_skipped_no_calibration` | `warn` | Dynamic-instability segmentation was requested but not run because one or both calibration axes were unknown. The result carries no segment-rate or transition claims from placeholder physical units. |
| `orientation_unresolved` | `warn` | Labelled-tip dynamics were requested without a biological minus-to-plus direction. Segmentation and every direction-dependent rate or transition were withheld because the first observed phase could be shrinkage and silently invert all labels. Supply a reviewed `growth_direction_yx`, or explicitly opt into the documented `first_phase` convention. |
| `many_short_tracks` | `warn` | >25% of tracks have fewer real detections than the min-length filter |
| `linking_too_permissive` | `warn` | too many detections have a same-frame competitor inside the gate; the gate is >2× observed step p95 or >3× the 20 µm/min physical anchor; or >15% of tracks show an outlier step coincident with a >90° reversal |
| `detection_count_threshold_dependent` | `warn` | the detection count moves faster than the threshold that produced it: `detection_count_log_slope` exceeds `thresholds.max_detection_count_log_slope` (2.5). The count is set by the threshold rather than by the movie, so every quantity derived from those detections is too. The message quotes the count at the chosen threshold and at a lower rung, and says to read the overlay before quoting any derived number. Also raised, with its own message, when `detection_threshold_source` is `static_background` or `static_background_unresolved` (an earlier version's no-plateau selection, which the frame window can move), whatever the local slope, including when that slope is `null`. Raised only when `suggest_params` chose the threshold the detector used (SCIENCE.md §5.5) |
| `no_detections` | `warn` | the run has zero detections to link (the detector fired zero times, a region of interest excluded every detection, or supplied detections have no row on an analysed frame) and nothing downstream survived, so every count, rate and frequency in the result is the absence of data, not a measurement of zero. Raised only when the count is *known* to be zero: a result whose detection table was never written records `n_detections: null` and does not raise it. **The message carries the remedy and a consumer must reproduce it, not summarise it** — the remedy depends on how the threshold was chosen, which `params.detect.threshold_snr_source` and `params.detect_suggestion` record, and only the message turns that into an action. Seven branches. When a region of interest excluded every detection the field had: under a supplied `threshold_snr` that differs from the auto-selected one, the message quotes both and says to re-run at the measured value and to check the region's vertices; when no suggestion was recorded and `threshold_snr_source` is `user` or `detector_default`, it says the threshold was not measured on this movie, to run `mtrack suggest` or re-run with `auto_params` on and no `threshold_snr`, and to check the vertices; otherwise it says the detector is not what to change and to check the vertices or analyse the whole field. When the detections were supplied by another tool and none lies on an analysed frame, the message says to check that tool's output and threshold. Otherwise: a supplied `threshold_snr` overrode the auto-selected one (re-run at the measured value, quoted with its plausible range and noise-only floor); the auto-selected threshold was the one used and still found nothing (**the threshold is not what to change** — check the channel, the z-plane and the background, because lowering it further has little room before it admits noise); no suggestion was recorded (there is no measured range to quote — run `mtrack suggest`). Every branch states that pooling more cells or more fields of view cannot help. Each branch's action falls inside the first 399 characters, which is all a consumer reproducing the message under a 400-character bound will show |
| `low_snr` | `warn` | mean SNR < 3 |
| `drift_uncorrected` | `warn` | drift was **reliably estimated**, exceeds 0.5 px/frame, and correction was off |
| `drift_not_estimable` | `warn` | drift estimation did not meet its confidence or plausibility bounds; **no drift figure may be quoted and correction must not be recommended** |
| `few_tracks` | `warn` | fewer than 20 analysed tracks, or fewer than 30 growth segments behind the median growth rate (`summary.growth_rate_um_min.n`) — underpowered. Under 30 segments the opening names the count; under 12 the growth rate is withheld |
| `implausible_speed` | `warn` | median speed outside the plausible band for the declared assay type (SCIENCE.md §1.8). Requests source-frame, calibration and tracking review; unusual biology is not ruled out and the flag does not exclude observations |
| `noise_dominated_tracking` | `warn` | `path_length_inflation` high — total path greatly exceeds principal-axis range. Localisation jitter, curvature/backtracking and mislinking can all contribute, so path-length speed is unreliable but this ratio alone does not identify the cause (SCIENCE.md §3.5) |
| `many_interpolated_points` | `warn` | more than one position in four is a gap fill; a substantial fraction of the displayed trajectory was inferred rather than detected |
| `segments_from_comets` | `info` | shrink/rescue cannot be measured from EB comets alone (see SCIENCE.md §2) |
| `labelled_tip_mode_asserted` | `info` | labelled-tip dynamics were enabled by an operator declaration made with `--marker-mode labelled_tip`; mtrack cannot verify the imaging modality. Shrinkage, rescue, catastrophe and dynamicity depend on that declaration. EB comets cannot establish these quantities |
| `marker_mode_unrecorded` | `warn` | dynamics produced segments but **no carrier recorded which marker was imaged** — not `summary.dynamics`, not `params.dynamics`, not the segment table's `mtrack_dynamics` attrs. Shrinkage rate, rescue frequency, dynamicity and percent-time-shrink are observable for a lattice or labelled-tip marker and **not** observable for an EB comet, so with the mode unrecorded those four quantities are unverified and are treated as missing data. Growth rate, the track statistics and the counts do not depend on the marker and are unaffected. The remedy is to establish the mode: re-run dynamics with an explicit marker mode, or restore `params.dynamics` from the run that produced the result — `io.read_result` rehydrates the segment attrs from it, so a document carrying it cannot lose the mode. **Distinct from `labelled_tip_mode_asserted`**, which is a mode the operator *declared*; this is no mode at all. Raised because every other marker-mode flag keys off a *truthy* `comet_mode`, so an unrecorded mode silences all of them, and silence reads as ordinary labelled-tip data |
| `dynamics_below_phase_resolution` | `warn` | an all-pause segmentation still contains fitted or raw directional excursion beyond the recorded independent noise/displacement floor, so no resolved directional phase supports an exact zero. `percent_time` and `dynamicity_um_min` are null (withheld), not zero. In comet mode the check judges the forward pauses only: a fitted backward interval is resolved motion that `percent_time` leaves out, so the check leaves it out too and measures each track's raw excursion separately on the stretches between its backward intervals. When every pause is backward there is no forward pause to judge, so the check reads every pause, backward ones included; `percent_time` is then null in any case, because its denominator, growth plus forward-pause time, is zero. The flag names that limitation explicitly; inspect the kymograph/trajectory and acquire faster if the motion consists of phases shorter than the recorded minimum. Lowering the minimum phase duration weakens the evidence behind every fitted rate |
| `catastrophe_near_sampling_ceiling` | `warn` | either the reported upper catastrophe/termination estimate is greater than one tenth of `dynamics.f_cat_max_observable_per_min`, or `dynamics.phase_sampling_resolution` records at least two raw direction reversals that segmentation did not retain. `dynamics.f_cat_max_observable_basis` names the ceiling's definition. Under `phase_minimum` (labelled tips) it is `60 / (frame_interval_s * min_phase_intervals)`. Under `comet_track_minimum` (comet mode) it is `60 / (frame_interval_s * min_track_intervals)`, because a comet ending is counted only once its track reaches the track minimum: `dynamics.min_track_intervals` is one less than the largest of the segmentation's `min_track_frames` and `min_segment_frames` and the linker's `min_track_length_frames`, and never below `min_phase_intervals`. On the product path at 2 s per frame the linker's 5 detections give 7.5 min⁻¹; the phase-minimum value stays in `dynamics.f_cat_phase_ceiling_per_min`. With independently supplied localisation noise, raw reversals clear both the noise and configured phase-displacement floors. With the default same-trajectory noise estimate, a large estimated-noise floor is not allowed to veto repeated reversals that clear the phase-displacement floor: transitions can inflate the second-difference estimate that would then hide those same transitions. The record carries both floors, both reversal counts, the noise source and the active floor basis. That conflict is an unresolved resolution state, not proof of biological reversals; localisation failure and mislinking can produce it too. Both triggers mean the estimate and phase fractions must not be read as unconstrained biology. `dynamics.catastrophe.exceeds_observable_ceiling` distinguishes a reported estimate above the ceiling; under the default strict convention it is a consistency diagnostic because each event consumes an admissible growth phase, but the permissive convention divides entries into shrink from growth or pause by growth plus pause time, so the same bound holds |
| `border_censoring_informative` | `info` | tracks terminate at the field edge; their endings count in `upper` and not in `excluding_border_terminations`. The edge is an imaging boundary. Its censoring can be informative if, for example, it coincides with a biological boundary such as the cortex, which the image does not show, or if which tracks leave through it, and how soon, depends on their catastrophe risk (SCIENCE.md §2.4) |
| `catastrophe_bracket_inverted` | `warn` | the reported comet `lower` rate exceeds the reported `upper` rate (`summary.dynamics.catastrophe.bracket_inverted`; on a region-restricted run, in either unit, as `bracket_inverted_per_min` and `bracket_inverted_per_um` record). The two count different populations — terminations versus mid-track backward gaps — so they are not ordered by construction and here they are two estimates, not an interval. The span between them must not be quoted as a bracket |
| `detection_quality_unassessed` | `warn` | the detections were supplied by another tool, so mtrack's detection-stage checks could not run: threshold sensitivity is never assessable from a table, and mean SNR is assessable only from a supplied `snr` column. Raised for every external-detection run, so such a run never grades better than an assessed one. Validate the detector on ground truth or an overlay count before quoting any number |
| `linking_external` | `warn` | another tool linked the tracks (`mtrack import-tracks`); mtrack kept its links, cut splits and merges into separate tracks, and cannot check the linking. Raised with `detection_quality_unassessed` on every imported-tracks run. `qc.movie_comets` records mtrack's own detector on the same frames: `n_comets`, `n_comets_covered` and `n_points_on_no_comet` (paired within `match_radius_px`), and `fraction_comets_with_neighbour_inside_gate` at the tracks' longest step; when that exceeds the supplied points' own fraction (`crowding_from` is `mtrack_comets`), QC's crowding numbers are the movie's |
| `roi_restricted` | `info` | the analysis covers a region of interest, not the field. The message gives the fraction of the field, the area and the detections dropped. In comet mode it also says that region-boundary endings are censored, that their boundary-band growth time leaves the denominators of the termination estimates, and that `lower` keeps all growth time. Counts describe the region, except the threshold sweep's counts (`detections_per_frame_at_threshold`, `detection_count_log_slope_bracket_detections_per_frame` and the slope from them), which are whole-field; when `detection_count_threshold_dependent` quotes them, the message names that exception. Per-area quantities use `summary.analysis_region.area_*` |
| `z_projection_2d` | `warn` | a `max` or `mean` Z projection was tracked; speeds are 2-D estimates that can understate motion through z, and projected tracks carry no depth |
| `padding_excluded` | `info` | pixels that hold one value in every frame, touch the border and lie below the data beside them (deskew or registration padding) were treated as outside the image: no detection, no filter response from the step, no noise sample. `params.preprocess.padding` and `qc.padding_excluded` give the count |
| `z_plane_2d` | `warn` | one focal plane (or `middle`) of a Z stack was tracked; speeds are in-plane and track endings include exits from the plane |
| `z_scan_time` | `warn` | a projection's volume scan (`params.load.volume_scan_s`) exceeds 10% of the frame interval; times between volumes are uncertain by up to the scan time |
| `pixels_resampled` | `info` | the file declared non-square pixels and was resampled to square on load (`params.load.pixel_resample`); distances are right in every direction and pixel coordinates refer to the resampled movie |
| `pixel_y_assumed` | `info` | the file gave an X pixel size only; Y was assumed equal to X (`params.load.pixel_size_axes`) |
| `human_curated` | `info` | one or more curation operations were replayed onto this result. When an assistant wrote any of them, the message gives the counts by author kind and the number of assistant rejections no person confirmed. Per-track statistics describe the curated trajectories rather than unmodified tracker output; cite the curation log with them |
| `assistant_edits_unreviewed` | `warn` | at least one track carries an assistant decision no person has confirmed: a rejection (already excluded from the measurements), a verification proposal (counted as unreviewed), or a change to its points or identity (unreviewed until a person verifies it). The track ids are in `params.curation.authorship`. The result is assistant-curated until a person confirms or undoes each decision in the viewer |
| `dynamics_stale_after_curation` | `warn` | one or more geometry operations changed a track, so original phase boundaries and rates were withheld. Run full dynamics over the curated points before quoting phases, transitions, frequencies, or dynamicity |
| `curation_log_inconsistent` | `warn` | the curation log does not describe the curated result. Two causes, each named in the message: one or more well-formed operations could not be applied at their place in the log and were skipped, so the curated tracks are not what the log describes; or, under non-strict replay (`strict=False`, `apply-curation --permissive`), the log's `track_status` map disagrees with the verdicts its operations produce, and every status and verdict count comes from the operations (strict replay refuses such a log). Read the message before using the result |

Four rules govern this table, all learned the hard way:

1. **A flag may not quote a number that has not been bounds-checked.** `drift_uncorrected` once reported a fabricated 9.5 px/frame drift — derived from phase correlation on a movie with nothing correlatable — and advised a correction that would have shifted frames off the field. Hence the split into `drift_uncorrected` (estimate trusted) and `drift_not_estimable` (estimate rejected). QC validates its own inputs against physical bounds before quoting them.
2. **Flags describe the analysis, not the biology.** `implausible_speed` identifies a value outside the assay reference band. That alone establishes neither tracking error nor a biological discovery; inspect the source and context before interpreting it.
3. **A flag may not assert a measurement that did not happen, and may not offer advice that
   cannot help.** A run at `threshold_snr=100` detected nothing and still reported
   `segments_from_comets` — "Dynamics were measured from EB-comet tracks" — beside `few_tracks`,
   whose only advice was "Pool more cells or more fields of view". Every message that presupposes
   a population now reads `n_detections`, `n_tracks`, `n_tracks_analysed` and the segment count
   first, and names the stage that emptied rather than the last one. The rule binds readers as
   well as authors: a consumer that paraphrases a flag's remedy into advice of its own will
   eventually paraphrase the wrong branch. `connector/src/text.ts` summarised `no_detections` as
   "the detection threshold is what to change" and thereby told a reader to lower an
   auto-selected threshold until it admitted noise.
4. **A message opens with one plain sentence in a biologist's words.** The sentence describes
   the finding in at most 15 words, and the explanation follows. When the opening contains
   advice, the trust line uses the semicolon to separate it from the cause. A flag with
   several causes gets one opening per cause, each true on
   its own path. `python/tests/test_flag_messages_open_with_one_plain_sentence.py` walks every
   flag and holds each opening to this. A first-time reader reads the first sentence and stops;
   before this rule the action arrived after 80 to 200 words of detail.

---

## 2. `mtrack.viewer.v1` — self-contained viewer bundle

Written by `mtrack.viewer.write_bundle()`. Wraps a result together with enough
imagery to render it. This is what gets inlined into the standalone HTML
artifact and what the Claude Science MCP App consumes.

```jsonc
{
  "schema": "mtrack.viewer.v1",
  "result": { /* a complete mtrack.result.v1 document */ },

  "movie": {
    "encoding": "jpeg",                  // jpeg | png | webp
    "n_frames": 300,
    "tile_w_px": 512, "tile_h_px": 512,  // per-frame tile size in the sheet
    "source_h_px": 512, "source_w_px": 512,  // the frame geometry those tiles came from
    "display_scale": 1.0,                // NOMINAL scale only — see the rules below
    "cols": 8, "rows": 8,                // tile grid within one sheet
    "frames_per_sheet": 64,
    "sheets": [ "data:image/jpeg;base64,…" ],   // in frame order
    "contrast": {
      "mode": "percentile",              // percentile | minmax | manual
      "lo": 120.0, "hi": 3100.0,         // source intensity mapped to 0..255
      "invert": false
    },
    "bytes": 18234112                     // total decoded size of `sheets`
  }
}
```

Rules the writer must obey:

- Sheets are **≤ 4096 px on each side** (safe canvas limit everywhere).
- Frames fill each sheet **row-major**: frame `i` lives at
  `col = (i % frames_per_sheet) % cols`, `row = floor((i % frames_per_sheet) / cols)`
  of sheet `floor(i / frames_per_sheet)`.
- Track coordinates in `result` stay in **source pixels**, and are drawn with a
  **separate scale per axis**: `tile_h_px / source_h_px` on y,
  `tile_w_px / source_w_px` on x. Never pre-scale the coordinates.
- `display_scale` is the *nominal* isotropic scale the encoder aimed at, kept for
  readers that predate `source_h_px`/`source_w_px`. It is **not** the mapping.
  The two tile dimensions are rounded to integers independently, so it is exact
  only on the longer axis: 1000×4096 into a 128 px tile gives `tile_w_px = 128`
  (0.03125 exactly) and `tile_h_px = round(31.25) = 31` (0.031). Draw y with
  0.03125 and source row 999 lands at tile row 31.22 of a 31-row tile; invert a
  click with it and the last eight source rows cannot be reached at all — a comet
  clicked at the bottom of the movie is recorded eight pixels from where it is.
  The per-axis ratios are integral and cannot drift from the pixels that were
  packed. Use them. On a square movie all three agree, which is why this is easy
  to miss and why a square fixture cannot test it.
- A writer emitting one of `source_h_px`/`source_w_px` must emit both: one axis
  alone cannot describe the mapping, and a reader falling back to the scalar for
  the other axis is the defect above. A bundle carrying neither is read at
  `display_scale` on both axes, which is what it was written to mean.
- The writer enforces a byte budget and downscales/re-quantises to stay under
  it, recording what it did in `result.params`. Silently dropping frames is
  forbidden — if frames are subsampled, `n_frames` reflects the subsampled count
  and every `points[].frame` is remapped, with the stride recorded in
  `result.params.viewer.frame_stride`. A strided display is a different result
  document because its timeline and points are remapped: its recomputed
  `result_id` identifies that display document, while
  `result.params.viewer.source_result_id` records the original unadapted
  result identity. Because `params.viewer` is transport-only and excluded from
  identity, every timeline-changing field is mirrored under the
  identity-covered `result.qc.viewer_adaptation` object
  (`frame_stride`, `source_result_id`, `n_source_frames`,
  `n_encoded_frames`). Readers require the two copies to agree and require the
  `viewer_frames_subsampled` flag. Curation and viewer-derived exports are
  disabled on this many-to-one display timeline.
- A result whose `qc.trust` was written under an older `trust_rules_revision`
  keeps that block, because it is identity-covered and a curation log binds
  to the identity. The writer adds `result.params.viewer.trust`, the block the
  current rules give, only when it decides the same status for the same
  blocking reasons (and, for `usable_with_caveats`, the same caveats). The
  page shows its words when both statuses agree, and the stored block
  otherwise.

---

## 3. Tabular exports

`mtrack.io.write_csv()` emits three flat CSVs. Column names are fixed; downstream
scripts and Prism/R users depend on them.

A frame window (`--frames`, `first_frame` and `last_frame`, `frame_range`)
renumbers the frames: `frame`, `start_frame`, `end_frame` and `t_s` count from
the first analysed frame, so `t_s` starts at 0 and frame 0 is source frame
`params.load.frame_range[0]`. `params.load.source_frame_indices` (§1) maps each
frame back to the source file.

These are lossy companion exports, not standalone provenance records. A
physical cell is blank when its required calibration axis is unknown; blank
means unavailable, never zero. The authoritative per-axis provenance is in the
adjacent result JSON/QC, which must travel with the CSVs.

Every CSV that `write_csv()` and `mtrack.kymograph.write_measurements_csv()`
write opens with three comment lines (`mtrack.io.CSV_CALIBRATION_LINES`), then
the header:

```
# mtrack calibration: skip these 3 lines to read the table (pandas: skiprows=3; R: skip=3)
# pixel_size_um: 0.107 µm (metadata)
# frame_interval_s: 2 s (user)
```

An axis whose source is not `metadata` or `user` reads `unknown (assumed)`. A
square-pixel resample is named on the pixel line. Read with
`pd.read_csv(path, skiprows=3)` or `read.csv(path, skip=3)`; in Excel or Prism,
start the import at row 4.

Beside the CSVs, `write_csv()` writes `{prefix}_columns.txt`: each file, each
column, its unit and one line of meaning, generated from
`mtrack.io.COLUMN_GUIDE`. A test checks that table against the headers the
writers produce. Each CSV export of `mtrack export` gets `X_columns.txt` beside
`X.csv` (a CTC folder `D` gets `D_columns.txt`).

**`*_tracks.csv`** — one row per track: `track_id, start_frame, end_frame,
n_points, n_gaps, duration_s, displacement_um, path_length_um, straightness,
mean_path_speed_um_min, path_speed_sd_um_min, direction_rad, msd_alpha,
path_speed_qc_status, track_review_status, growth_rate_status`

The last three columns are additive in 0.1.1; earlier columns retain their order.
`mean_path_speed_um_min` and `path_speed_sd_um_min` hold the track statistics
`mean_speed_um_min` and `speed_sd_um_min`: path length over duration and the
spread of step speeds, not a growth rate. Only the CSV header carries the new
names; the result document, `track_stats` and the viewer bundle keep the old
ones. mtrack 0.1.0, and 0.1.1 builds before 2026-11-14, wrote the old names in
the header, and every reader of a tracks CSV (the connector's save validators
and `mt_track`'s overwrite check) accepts either name.
Path-speed values are raw measurements. `path_speed_qc_status` distinguishes
`eligible`, `excluded`, `unavailable`, `not_assessed`, and `rejected` (a human
review decision). The report and exclusion reasons remain in the companion
JSON. An unassessed or geometry-edited track must not claim QC eligibility.
Two columns are appended after `path_speed_qc_status`: `track_review_status`
and `growth_rate_status`. Their meanings and values are defined with the
segments CSV below; `path_speed_qc_status` still governs path-speed eligibility.

**`*_points.csv`** — one row per point: `track_id, frame, t_s, y_px, x_px, y_um,
x_um, gap, intensity, snr`, then `score` as the last column only when the result
carries one: the other detector's own score, unitless, higher is more confident.

`intensity` and `snr` in a curated viewer export are auxiliary values joined
from the optional detections table by `det_id`. Since `result_id` deliberately
excludes that table, these two columns are not identity-bound and a verified
track status does not verify them. Frames, coordinates, gaps, and verdicts are
identity-covered; `mtrack.groundtruth.v1` omits detection photometry. A separate
detections digest is reserved for a later schema version.

**`*_segments.csv`** (when dynamics ran) — `track_id, segment_index, kind,
start_frame, end_frame, duration_s, length_um, speed_um_min, r2, backward,
track_review_status, growth_rate_status, counts_for_growth_rate, mid_y_um,
mid_x_um, distance_from_body_um`. `kind` is `backward` for a comet
interval with negative fitted motion (`backward` true). `mid_y_um` and
`mid_x_um` are the phase's middle, halfway between its first and last
positions. `distance_from_body_um` is that middle's distance from the cell
body's centre along paths inside the cell, from the map `mtrack regions`
divides the cell by; it is blank when no cell body was found, when the
middle lies more than 1 µm outside the cell, when the movie was
drift-corrected, and in tables written after curation.

Both rate-bearing flat CSVs retain raw audit values. `track_review_status`
is the parent track's `unreviewed`, `verified` or `rejected` status; an absent
review status means `unreviewed`. `growth_rate_status` is the result's
`qc.trust.growth_rate.status`: `usable`, `usable_with_caveats`, `withheld` or
`not_measured`, obtained through `trust_for_result` for legacy results too.
Rejected tracks and withheld or unmeasured growth rates remain identifiable
on every row. A growth-rate analysis must exclude rejected rows and use only
`usable` or `usable_with_caveats` growth rates. Existing column positions are
unchanged. Point CSVs carry no rate and keep their existing columns.

In the tracks and segments CSVs, `end_frame` is the frame of the last point,
included, and `duration_s` is `(end_frame - start_frame)` times the frame
interval; adjacent segments of a track share their boundary frame.
`backward` is true on a comet-mode interval of negative fitted motion, stored as
`kind: "pause"` (§1).

The segments CSV is omitted when either calibration axis is unknown. Segment
`kind` is produced by a speed-based state classifier, so blanking only the
physical columns would still expose invalid growth/pause/shrink labels and
derivable transition counts.

### Interop formats

Interop track tables and graphs number frames as 0-based **source** frames,
also after `--frames`, and leave out gap-filled points. `mtrack export RESULT --to
tracks-csv|napari|trackmate-csv|geff|ctc|imagej -o PATH` writes each one. See
`docs/INTEROP.md`.

- **napari Tracks layer**: `numpy` array of `[track_id, t, y, x]` in that exact
  order — `mtrack.io.to_napari()`; observed points only.
- **Cell Tracking Challenge**: `mtrack.interop.write_ctc()` writes a folder of
  per-frame uint16 disc masks (mask000.tif, mask001.tif, ...), `res_track.txt`
  (`L B E P`) and `labels.csv` (label to `track_id`); a track with unobserved
  frames is split there with a parent link. `mtrack.io.to_ctc()` writes the
  `res_track.txt` lifetimes table alone, which no CTC tool reads without the
  masks.
- **Tracks CSV**: `track_id, frame, y_px, x_px` plus `intensity, snr, sigma_px`
  — `mtrack.interop.write_tracks_csv()`; `mtrack import-tracks` reads it back.
- **GEFF**: nodes `t, y, x` in source frames and pixels, one edge per link, and
  the axis scale and scaled unit set when calibrated —
  `mtrack.interop.write_geff()` (needs the geff package).
- **TrackMate-compatible CSV**: `mtrack.io.to_trackmate_csv()` emits
  `LABEL, ID, TRACK_ID, QUALITY, POSITION_X, POSITION_Y, POSITION_Z, POSITION_T,
  FRAME, RADIUS, MEAN_INTENSITY_CH1` with positions in µm and `POSITION_T` in s.
  Interpolated gap points are omitted because TrackMate rows represent observed
  spots; hand-placed points (`det_id = -1, gap = false`) remain observations and
  are exported.
  Export is refused unless both calibration axes are known because TrackMate
  has no field that can label fallback coordinates as uncalibrated.
- **ImageJ/Fiji**: A folder with an ImageJ movie TIFF and overlay, the same
  ROIs as a zip, a TrackMate session XML, an uncommented tracks CSV and
  a macro to open the bundle. The XML and CSV carry observed points and source frame
  numbers. For a Z stack, a separate ImageJ TIFF retains all channels, planes and
  time points, with the recorded voxel depth where available. Tracks measured on
  one plane are overlaid at their source channel, Z and time positions. Tracks
  measured on a projection stay on that projection. A rotation macro opens the
  first volume of the tracked channel. ImageJ ROI positions are one-based. A separate kymograph record
  adds its line ROIs and float32 TIFFs. A marks sidecar adds its ROIs. The
  `--no-movie` flag omits the movie TIFF and the macro applies the TrackMate
  calibration to the opened image. Kymographs must use the same source axis
  interpretation, channel and Z selection as the tracking result.

Every interop track table or graph reads back with `mtrack import-tracks`,
GEFF when the geff package is installed. Positions in an export are in the movie file's
pixels: a movie with non-square pixels was resampled to square ones for the
analysis, and the export maps them back. On import, file pixels are mapped onto
the square ones; a `--csv` table of a resampled movie, whose pixel line names
the resample, is already square and is read as it is.

### Comparison of two results (`mtrack.compare.v1`)

`mtrack compare RESULT_A RESULT_B [--truth GROUNDTRUTH.json] [--match-px 3]`
writes `compare.json`, `compare.png`, `compare_frames.csv`,
`compare_tracks.csv` and `compare_columns.txt` to `--out-dir`. Both results
must come from the same movie (checksum, image of the file, axes as read,
frame count, image size, channel, z plane, analysed frames) with the same
calibration; anything else is refused. On a movie of one z plane any z
selection is plane 0, and `middle` is the plane at half the recorded depth,
rounded down. A `--truth` file must match the same way (frame count, image
size, calibration) and carry each result's checksum when both record one. Its
channel, axes and z plane must be the result's, and so must its image when the
truth names one. A truth that names the middle plane without the number of
planes takes the result's only when their checksums and axes agree.
`ground_truth_note` names each part of that identity that could not be
compared.

| Field | Meaning |
| --- | --- |
| `answer`, `lines` | the printed first line, and every printed line |
| `movie` | filename, sha256, n_frames, height_px, width_px, pixel_size_um, frame_interval_s |
| `match_px`, `matching_rule` | the gate in pixels, and the rule in words |
| `a`, `b` | label, name_source, file, detector, tracker, spots_source, n_spots, n_tracks, `growth` {line, median_um_min (null when withheld), status, n_segments, n_tracks}, `truth` (null without `--truth`) {precision, recall, f1, n_true_spots, matched, median_growth_um_min, true_median_growth_um_min, growth_error_pct} |
| `spots` | matched, only_a, only_b, found_pct (matched / A), added_pct (only B / A), only_b_pct_of_b, median_distance_px, median_offset_px {dy, dx} |
| `tracks` | null when a side has no tracks; else a_total, a_followed, b_total, b_followed, shifted, shifted_threshold_px, shifted_a_track_ids (at most 50) |
| `growth` | difference_um_min (B minus A; null when a rate is withheld), not_computed_reason |
| `picture_frame`, `picture_movie`, `files` | the frame drawn, the movie it was read from, absolute paths of the five files |
| `ground_truth_note` | null without `--truth` and when every part of the truth's identity was compared; otherwise one sentence for each part that was not: a movie checksum a side does not record (and what the truth was matched on instead), the image of the file the truth does not name, or a z plane a side does not record as a plane number |

Spots match one to one inside each frame within `match_px`, by the
detection matcher of `mtrack.validate`. A track is followed by the other
side's track holding most of its matched points when that is at least half of
its points; a followed pair is shifted when the median distance between its
matched points exceeds 1 px.

### Viewer exports and saves (`mtrack.save.v1`)

The tracking viewer's **File** menu writes four **scoped tables**. A scope names
which tracks a table holds:

| scope | tracks |
|---|---|
| `all` | every track in the viewer's current state, including curation splits and merges |
| `non_rejected` | every track whose status is not `rejected` |
| `marked` | the tracks the reader marked; marks are display state and never enter the curation log |

Every row of a scoped table ends in `export_scope`, holding the scope, and the
scope is the last token of the file name (`eb3_tracks_marked.csv`). A subset
therefore says what it is both inside and outside the file.

| table | columns |
|---|---|
| tracks | the `*_tracks.csv` columns through `msd_alpha`, then `status`, `path_speed_qc_status`, `export_scope` |
| points | the `*_points.csv` columns, then `status`, `export_scope` |
| segments | the `*_segments.csv` columns through `counts_for_growth_rate`, then `status`, `export_scope` |
| summary | `quantity, value, unit, n_tracks, source, export_scope` |

The dialect is fixed: comma-separated, one header row, `\n` line ends, and no
quoting except in the summary table's text values (below). A blank cell means
unavailable, never zero; `gap` and `backward` are `True` or `False`; `status`
is `unreviewed`, `verified` or `rejected`. The
calibration rule of the flat CSVs above holds unchanged: a physical cell is
blank when its axis is unknown, and the segments table has no rows unless both
axes are known. `segment_index` is the segment's position in the result
document's list for that track.

The summary table is long format, one quantity per row. `unit` is one of `um`,
`um/min`, `s`, `1/min`, `1/um`, `%`, `ratio`, `text`, `tracks`, `points` or
`segments`, and a numeric quantity's name ends in its unit. `source = viewer`
rows are computed in the viewer over the tracks in scope (counts, and medians
of duration, displacement, raw path speed and QC-eligible path speed).
`source = python_run` rows copy the result's run summary (growth rate,
catastrophe or comet-disappearance estimates,
`catastrophe_freq_excluding_border_per_min`, `catastrophe_calibration_ratio`,
rescue, dynamicity, percent time) under the same calibration and marker-mode
gating as **Results**. In comet mode the ending rates carry the column names
of `mtrack table`: `comet_disappearance_per_min`,
`comet_backgap_reappearance_per_min`,
`comet_disappearance_excluding_border_per_min` and the `_per_um` pair. They appear only in the `all` table and only before
the session has curation operations, because they describe the analysed
population, not a subset.

When the result has `qc.trust` (§1, "Trust per quantity"), the `python_run`
rows begin with four `text` rows: `growth_rate_trust_status` and
`event_rates_trust_status` hold the status (`usable`, `usable_with_caveats`,
`withheld` or `not_measured`; `unreadable` when the page cannot read the
block, in which case the rate rows are blank), and `growth_rate_trust_line` and
`event_rates_trust_line` hold the `line` verbatim. A `text` value that holds a
comma or a double quote is written in double quotes, with each inner quote
doubled. A row whose quantity is `withheld` or `not_measured` keeps its name
and unit and has a blank `value`: the growth and shrink rates and dynamicity
follow `growth_rate`; the event rates and percent time follow `event_rates`.
The two path-speed medians (`median_raw_path_speed_um_min`,
`median_qc_eligible_path_speed_um_min`) are blank, with their `n` kept, when
the growth rate is withheld by a reason whose source is not `calibration`, and
when the block is unreadable; every page applies the same rule to its
path-speed summaries (the Stats column, the plot caption, the gallery fact,
the region page), because path speeds rest on the same tracks.
A result without `qc.trust` has no `text` rows, and its values are written as
before.

A host saves a viewer file when the page dispatches a `mtrack:save`
`CustomEvent` and the host calls `detail.claim()` during dispatch. The detail:

```jsonc
{
  "schema": "mtrack.save.v1",
  "kind": "tracks_csv",          // closed set below
  "scope": "marked",             // optional and additive; older pages omit it
  "name": "eb3_tracks_marked.csv", // the browser download name; never a path
  "mime": "text/csv;charset=utf-8",
  "text": "track_id,…,export_scope\n…",
  "claim": "function",           // call synchronously to answer
  "respond": "function"          // ({ ok, path, error }) once the write ends
}
```

A request without `scope` is the original whole-result save, which older pages
send and the connector still accepts. The connector's `mt_save_curation` takes
`{bundle_id, kind, scope?, text}`, derives the destination from the loaded
bundle (`<stem>` is its file name without `.json`), and never accepts a path:

| kind | scope | file beside the bundle |
|---|---|---|
| `curation` | refused | `<stem>.curation.json` |
| `groundtruth` | refused | `<stem>.groundtruth.json` |
| `marks` | refused | `<stem>.marks.json` (all marks from this movie and result) |
| `tracks_table_csv` | refused | `<stem>.tracks.csv` (older pages) |
| `tracks_csv` | omitted | `<stem>.curated_tracks.csv` (older pages) |
| `points_csv` | omitted | `<stem>.curated_points.csv` (older pages) |
| `tracks_csv` | `all`, `non_rejected`, `marked` | `<stem>.tracks.<scope>.csv` |
| `points_csv` | `all`, `non_rejected`, `marked` | `<stem>.points.<scope>.csv` |
| `segments_csv` | required | `<stem>.segments.<scope>.csv` |
| `summary_csv` | required | `<stem>.summary.<scope>.csv` |

For a scoped request the connector requires the exact header above and an
`export_scope` equal to the requested scope on every row, so a subset can be
written only under its own name. The `mtrack.mcp.save.v1` result echoes
`scope` when the request had one. A later save of the same kind and scope
atomically replaces the earlier file.

---

## 4. Ground-truth format for validation

`mtrack.synth` emits `mtrack.groundtruth.v1` alongside every synthetic movie.
`mtrack synth` records the SHA-256 of the movie file it writes beside the truth
in `source.sha256`; a truth made without writing a movie file records null.

```jsonc
{
  "schema": "mtrack.groundtruth.v1",
  "source": { "…": "same shape as result.source" },
  "seed": 12345,
  "tracks": [
    {
      "id": 0,
      "points": [ { "frame": 0, "y_px": 10.0, "x_px": 20.0 } ],
      "segments": [ { "kind": "growth", "start_frame": 0, "end_frame": 20,
                      "speed_um_min": 15.0 } ]
    }
  ]
}
```

Scoring against ground truth (`mtrack.validate`) reports the standard tracking
metrics — see `docs/VALIDATION.md`. Matching is by Hungarian assignment within a
gate of `match_radius_px` (default 3.0), per frame.

### Partial curation and the scope of `precision`

A ground truth produced by manual curation may cover only part of a movie, and
that breaks `precision` in a way it does not break `recall`. Every truth point is
real, so a missed one is a real miss. But an unmatched *prediction* is either a
false positive or a comet nobody reviewed, and the arithmetic cannot tell — so a
whole-movie precision over a partial curation reports a curation gap as a tracker
failure. Measured on a 20-frame fixture with one unreviewed track: 0.71
unrestricted against 1.00 over the reviewed frames.

`mtrack.curation.to_groundtruth` therefore writes a `coverage` block into the
truth, and **`score()` reads it**:

```jsonc
"coverage": {
  "complete": false,
  "n_tracks_curated": 2, "n_verified": 1, "n_rejected": 0, "n_unreviewed": 1,
  "movie_frame_range": [0, 19],
  "fully_reviewed_frames": [[0, 11]],     // no unreviewed track has a point here
  "fully_reviewed_frame_count": 12,
  "note": "…"
}
```

Consequences for anything consuming a score dict:

| Key | Meaning |
|---|---|
| `precision_scope` | **Always present.** `whole_movie`, `fully_reviewed_frames`, or `no_fully_reviewed_frames`. |
| `precision` | Restricted to the reviewed frames when the curation is partial — i.e. always the figure that *is* an error rate. |
| `precision_whole_movie` | Present only when partial. The unrestricted figure, a lower bound. |
| `f1` | **NaN when the curation is partial**, because a whole-movie recall and a restricted precision do not combine into anything. |
| `tracking_scope` | **Present whenever tracking metrics are computed.** `whole_movie`, or `withheld_incomplete_truth` when the curation is partial. |
| `mota`, `idf1`, `tracking.idp`, `track_purity`, `tracking.track_purity_median` | **NaN when the curation is partial.** Each counts an unmatched prediction as an error, and an unmatched prediction may be an unreviewed real track. No reviewed-frames version exists, because an identity can cross the edge of the reviewed frames. |
| `tracking.false_positive_tracks` | `null` when the curation is partial, for the same reason. |
| `tracking.idr`, `target_effectiveness`, `id_switches`, `mostly_tracked` … | Kept: like `recall`, each is counted over the truth tracks, so its population and denominator are truth-side and an unmatched prediction does not count against it. The numerators still depend on the predictions and their correspondence: IDR is IDTP / N_GT, so with no predictions it is 0. |

`coverage` absent (an older file) means *unknown*, not *complete*: `precision_scope`
and `tracking_scope` stay `whole_movie` and no restriction is applied, so a consumer that needs the
guarantee must check for the block rather than assume it.

When the curated result carries `params.curation.authorship`, the `coverage`
block describes human verdicts and says so: `verdict_population:
"human_verdicts"`, plus `n_rejected_by_assistant_unconfirmed`,
`n_assistant_proposed` and `n_assistant_changed_unreviewed`. An assistant
rejection no person confirmed counts as unreviewed here, although the
measurements exclude that track. As a result, `fully_reviewed_frames` never
includes a frame whose only verdict came from an assistant, and `complete`
requires a person's verdict on every track. `mtrack.curation.agreement`
compares the same population and reports `verdicts.verdict_population` and
`verdicts.n_assistant_verdicts_excluded: {"a": n, "b": m}`.

Two rules follow from this, alongside the flag rules in §1:

> **A metric that has a scope must carry it in the same object.** Not in a note,
> not in a doc — `precision_scope` is stored beside `precision` because a number and
> its caveat get separated the moment either is copied.

> **Withhold a number rather than compute one whose meaning is mixed.** `f1` is
> NaN, not a plausible-looking blend of two different scopes.

`mtrack.curation.agreement` obeys both. It carries `kappa_scope` beside
`cohen_kappa` and `scope` / `scope_frame_ranges` beside every distance, because
the comparison is restricted to the frames *both* curators finished — the same
reasoning as above, applied to two humans instead of a human and a tracker. And
`cohen_kappa` is **NaN under unanimity**, where expected agreement is 1 and the
statistic is 0/0: reporting 1.0 there would claim the strongest possible evidence
from a dataset containing none. `kappa_note` says which case you are in.

### 4.1 Command line: `python -m mtrack.curation`

```
python -m mtrack.curation add-ops --result RESULT.json [--log LOG.json]
    --ops OPS.json --author-name NAME --author-kind human|assistant
    --output NEW.json [--curator NAME] [--regions REGIONS.json]
    [--at YYYY-MM-DDTHH:MM:SSZ] [--overwrite]
```

`OPS.json` is a JSON array with one object per operation. To reject track 3, it
holds `[{"op": "reject_track", "track_id": 3}]`. Take the id from the `track_id`
column of the tracks CSV. `mtrack track --csv PREFIX` writes it as
`PREFIX_tracks.csv`. Then run:

```
python -m mtrack.curation add-ops --result RESULT.json --ops OPS.json \
    --author-name "Jane Doe" --author-kind human --output NEW.json
```

It prints `status: "written"` and `tracks_affected: [3]`. NEW.json holds the
rejection.

`add-ops` checks each operation against the log replayed so far, appends them
all or none, and writes a new log. With `--author-kind assistant` it refuses
an operation that would reverse a person's verdict (a `restore_track` or
`verify_track` on a track a person rejected, an `unverify_track` or
`reject_track` on a track a person verified), a `merge_tracks` of a track a
person rejected with a track no person rejected (the merged track's rejection
would become the assistant's), and a `delete_point` on a track's last point
(`docs/CURATION.md` §4). On a region-restricted result it refuses,
for either author kind, a `new_track`, `add_point` or `move_point` whose
coordinate lies outside `params.roi`; the boundary counts as inside
(`docs/CURATION.md` §5a). It refuses an `--output` that names any
input, even with `--overwrite`. A `new_track` request is `{"op": "new_track",
"frame", "y_px", "x_px"}` with an optional `new_track_id`; without one it takes
the next free id. To extend the track in the same request, give
`new_track_id` and name it in the `add_point` operations that follow. It
prints one JSON object,
`mtrack.curation.add_ops.v1`:

- on success: `status: "written"`, `output`, `author`, `result_id`, `curator`,
  `n_operations_before`, `n_operations_added`, `n_operations_after`,
  `operations_added` (compact: no `at` or `author`; `author_kind`, and
  `selection_batch` where present), `n_tracks_affected`, `tracks_affected`,
  `warnings`, `n_skipped`, `skipped`, `track_status_counts`,
  `needs_human_review` (`n_tracks` and the four id lists of §1), and
  `truncated`. Every list is cut at 100 entries; `truncated` says whether any
  was cut.
- on refusal: `status: "refused"`, `error`, `operation_index` (null for a
  problem with the request as a whole), exit code 2, and nothing written.

`python -m mtrack.curation review --result RESULT.json --log LOG.json` prints
`mtrack.curation.review.v1`: `status: "ok"`, `result_id`, `curator`,
`n_operations`, `n_operations_human`, `n_operations_assistant`, `n_tracks`, the
four id lists, and `truncated`.

```
python -m mtrack.curation select --result RESULT.json [--log LOG.json]
    --criterion NAME [--parameters JSON] [--regions REGIONS.json]
```

`select` previews a selection and writes nothing. It evaluates
`mtrack.curation.select_tracks` on the tracks as the log leaves them (the
tracks as tracked when `--log` is omitted). `--parameters` is a JSON object,
for example `{"frames": 5}`. It prints one JSON object,
`mtrack.curation.select.v1`: `status: "ok"`, `result_id`, `criterion`,
`parameters` (as recorded), `n_tracks_considered`, `n_matched`, `matched`
(`{track_id, observed}`, the value that met the criterion), `n_not_evaluated`,
`not_evaluated` (`{track_id, reason}`: a QC or region criterion skips a track
whose points or identity the log changed), `select` (`{criterion, parameters,
expect_track_ids}`, complete, to pass back as `{"op": …, "select": …}` to
`add-ops`), `note`, and `truncated`. `matched` and `not_evaluated` are cut at
100 entries. `add-ops` can still skip a matched track that the operation would
not change, or that a person already judged when an assistant applies the
selection; it reports those under `skipped`. A refusal prints `status:
"refused"`, `error` and `operation_index: null`, exits 2, and writes nothing.

### 4.2 Connector receipts: `mt_curation_add_ops` and `mt_curation_review`

`mt_curation_add_ops` runs `add-ops` with `--author-kind assistant` as a
literal: the tool has no input that names an author kind, so every operation it
writes is an assistant's. The operations travel in a mode-0600 temporary file
that is removed after the call. `output_path` must end in `.json` and may not
name `result_path`, `curation_path` or `regions_path`; `curator` is accepted
only when no `curation_path` starts the log. The receipt,
`mtrack.mcp.curation-add-ops.v1`, carries `status` (`written` or `refused`),
the paths, `author: {kind: "assistant", name}`, and the parsed report renamed
to camel case: `nOperationsBefore`, `nOperationsAdded`, `nOperationsAfter`,
`operationsAdded`, `nTracksAffected`, `tracksAffected`, `warnings`, `nSkipped`,
`skipped`, `trackStatusCounts {verified, rejected, unreviewed}`,
`needsHumanReview {nTracks, assistantProposedTrackIds,
assistantRejectedUnconfirmedTrackIds, assistantChangedUnreviewedTrackIds,
needsHumanReviewTrackIds}`, `truncated`, and `outputSha256`. A refusal carries
`error` and `operationIndex` and writes nothing. The text reply lists every
merge plausibility warning, names each track a `new_track` created and says it
stays unreviewed until a person verifies or rejects it, and ends with "Open the
viewer to confirm or undo tracks …". The tool description tells the assistant
to pass `new_track` only with pixel coordinates the person supplied.

`mt_curation_review` is read-only and returns
`mtrack.mcp.curation-review.v1`: `nOperations`, `nOperationsHuman`,
`nOperationsAssistant`, `curator`, `resultId`, the same `needsHumanReview`
block, and `truncated`.

`mt_curation_select` is read-only and runs `select`. Its receipt,
`mtrack.mcp.curation-select.v1`, carries `status` (`ok` or `refused`), the
paths, `criterion`, `parameters`, `nTracksConsidered`, `nMatched`, `matched`
(`{trackId, observed}`), `nNotEvaluated`, `notEvaluated` (`{trackId,
reason}`), `select`, `truncated`, and `error` on a refusal. The text reply
lists the matched ids with their observed values and prints the `select`
object as JSON for the next `mt_curation_add_ops` call. A `select` with more
than 10,000 ids is refused with an instruction to narrow the criterion.

`mt_apply_curation` adds `operations.tracksCreated` (`new_track` operations),
`operations.byAssistant` (operations whose
`author.kind` is `assistant`) and `tracksAwaitingPerson` (the length of
`params.curation.authorship.needs_human_review_track_ids` in the curated
result, or null when no assistant was involved). Its reply states "N of M
operations were written by an assistant; K tracks await a person" whenever
either number is non-zero.

---

## 5. Connector bounded document projection

The connector does not pass the complete result or viewer document through MCP
tool results. Its `document` projection allowlists identity (`mtrackVersion`,
`generatedAt`, and `resultId`), source, counts, scalar summary statistics and a
compact QC block. The source projection includes nullable `zReduction` and
`axesOverride`; legacy documents without those source fields project both as
null. When
`params.detect_suggestion.knee_found` is present, the projection also carries:

```jsonc
"thresholdProvenance": {
  "thresholdSnr": 4.8,                    // the suggested noise floor (params.detect_suggestion.threshold_snr)
  "appliedThresholdSnr": 4.8,             // the value detection used (params.detect.threshold_snr)
  "appliedThresholdSource": "suggested",  // params.detect.threshold_snr_source; null when not recorded
  "source": "null_floor",
  "knee": null,
  "floor": 4.8,
  "kneeFound": true,
  "plausibleRange": [4.8, 7.2],
  "note": "…",
  "overrideParameter": "threshold_snr"
}
```

`kneeFound` is true when the floor was measured from the movie's noise
(SCIENCE.md §5.5). A result written by an earlier version can carry
`"source": "knee"` with a `knee` value, or a `static_background` source.

`thresholdSnr` is not necessarily the value the run used: a person's
`threshold_snr` or the detector's default can replace it, and
`appliedThresholdSource` then reads `user` or `detector_default`. When a
result written by an earlier version records a no-plateau selection, the reply
carries a `THRESHOLD CAVEAT` line. It calls
the value "the selected threshold" only when `appliedThresholdSource` is
`suggested`, or when it is null and `appliedThresholdSnr` equals `thresholdSnr`
or is null. When `appliedThresholdSource` is null and the two values differ,
the caveat states the value the run used, says it is not the sweep's
suggestion, and says the result does not record who chose it. Whenever
`appliedThresholdSnr` is recorded, the summary text carries one line, with or
without a caveat: `Detection threshold: threshold_snr=<value> (<who>)`, where
`<who>` is "set by the person", "the sweep's suggestion", "the detector
default" or "who chose it is not recorded".

A run with supplied detections or a region of interest (§1, "Supplied analysis
inputs") also projects:

```jsonc
"analysisInputs": {
  "detections": {                         // null when mtrack's detector ran
    "source": "external",
    "detectorName": "spotiflow",          // params.detect.detector.name
    "detectorVersion": "0.6.0",           // or null
    "detectorCheckpoint": null,
    "detectionsFilename": "real.detections.csv",
    "detectionsFileSha256": "…",          // params.detect.detections_file.sha256
    "nRowsSupplied": 2140
  },
  "region": {                             // null when the whole field was analysed
    "kind": "roi", "nPolygons": 1, "shapes": ["rectangle"],
    "areaPx2": 6400.0,
    "areaUm2": 73.27,                     // null without spatial calibration
    "fieldAreaPx2": 25600.0, "fractionOfField": 0.25,
    "nDetectionsBeforeRoi": 198, "nDetectionsOutsideRoi": 81
  }
}
```

`analysisInputs` is absent when neither input was used. Every connector text
surface that presents such a document states `ANALYSIS REGION:` and
`EXTERNAL DETECTOR:` lines before any count, and `mt_track` refuses a written
result whose detections digest or number of region shapes disagrees with the
call.

The QC block carries each flag message whole. When `qc.trust` says either
quantity is withheld or not measured, it carries only each message's opening
sentence, and `flagsNote` says the full messages are in the result file.

This is deliberately narrower than forwarding `params`: arbitrary nested
configuration remains outside the MCP projection. If `kneeFound` is false and
the source or note identifies a no-plateau static-background selection (a
result written by an earlier version), every
connector text surface that presents the document prepends a `THRESHOLD
CAVEAT` before counts or dynamics. The caveat names the selected starting
value, preserves the plausible range when available, and says how to override
`threshold_snr`; a failed knee search must never be rendered as a clean
measurement.

---

## 6. Kymograph records

Kymograph sampling uses a separate record because its primary data are
intensity matrices along line ROIs rather than point tracks.

### 6.1 `mtrack.kymograph.v1`

The record has this root shape:

```jsonc
{
  "schema": "mtrack.kymograph.v1",
  "mtrack_version": "0.1.1",
  "generated_at": "2026-07-28T00:00:00Z",
  "kymograph_id": "sha256:…",
  "source": {
    "filename": "movie.tif",
    "path": "/absolute/path/movie.tif",
    "sha256": "sha256:…",
    "n_frames": 120,
    "source_n_frames": 120,
    "source_frame_indices": [0, 1, 2, 3],
    "height_px": 256,
    "width_px": 256,
    "dtype": "uint16",
    "channel": 0,
    "z_reduction": "max",
    "axes_override": "TYX",
    "raw_axes": "ZYX",
    "effective_axes": "TYX",
    "axis_interpretation_source": "inferred",
    "pixel_size_um": 0.107,
    "frame_interval_s": 2.0,
    "calibration_source": "user",
    "pixel_size_calibration_source": "user",
    "frame_interval_calibration_source": "metadata"
  },
  "observation": {
    "marker_mode": "lattice",
    "end": "plus"
  },
  "params": {
    "roi_mode": "line",
    "projection": "max",
    "width_px": 5.0,
    "step_px": 1.0,
    "interpolation": "linear",
    "reduce": "mean",
    "image_stage": "loaded",
    "channel": 0,
    "roi_selection": { "mode": "line" }
  },
  "projection": {
    "method": "max",
    "image_stage": "loaded",
    "width_px": 256,
    "height_px": 256,
    "encoding": "png",
    "data_url": "data:image/png;base64,…",
    "sha256": "sha256:…",
    "contrast": { "lo": 12.0, "hi": 840.0, "invert": false }
  },
  "rois": ["see §6.2"],
  "measurements": ["see §6.4"],
  "summary": {
    "status": "image_only",
    "n_rois": 1,
    "n_measurements": 0
  },
  "qc": {
    "physical_rate_calibrated": true,
    "review_complete": true,
    "flags": []
  }
}
```

The abbreviated example shows four `source_frame_indices`; a real record has
exactly `n_frames` entries. `n_frames` is the loaded movie-view length.
`source_n_frames` is the frame count before any load-time slice, and
`source_frame_indices[i]` gives the original source-file frame for loaded frame
`i`. The map is strictly increasing.

`filename`, `path`, and `sha256` may be null. `pixel_size_um` and
`frame_interval_s` are positive numbers or null. Each calibration source is
`metadata`, `user`, or `assumed`; a value is null exactly when its per-axis
source is `assumed`. `calibration_source` is `assumed` when either axis is
assumed, otherwise `user` when either axis is user-supplied, otherwise
`metadata`.

Kymograph source records require `z_reduction` and `axes_override`.
`z_reduction` is null, `max`, `mean`, `middle`, or a nonnegative integer.
`axes_override` is null or one to 64 canonical uppercase ASCII axis letters
containing exactly one `Y` and one `X`; only the unknown-axis label `Q` may
repeat. When an override has no `C`, `channel` is zero; when it has no `Z`,
`z_reduction` is null or `max`. Null means
“not recorded” for Z reduction and “not supplied” for axes override.
Track-derived ROIs require the tracking result and sampled movie to use the
same Z reduction and axes override. Track-mode pairing rejects a legacy
tracking result when either source field is absent because the loader
configuration cannot be established.

Kymograph source records also require the result-source axis provenance fields
`raw_axes`, `effective_axes`, and `axis_interpretation_source`, with the §1
validation rules. They are part of `kymograph_id`: an ImageJ header that said
`ZYX` but was interpreted as inferred `TYX` must remain distinguishable from a
file whose metadata declared `TYX` directly. The same distinction is shown in
the review artifact and the connector's bounded receipt.

`marker_mode` is `lattice`, `labelled_tip`, `comet`, or `unknown`. `end` is
`plus`, `minus`, or `unknown`. Projection is `max`, `mean`, `std`, or `sum`.
Interpolation is `nearest`, `linear`, or `cubic`. Reduction is `mean`, `max`,
or `sum`.

The projection dimensions match the loaded image. Its SHA-256 digest covers
the decoded PNG bytes. The projection metadata and digest are part of
`kymograph_id`; its base64 transport and contrast metadata are excluded.
Projection and intensity contrast controls affect display only.

`summary.status` is `image_only` when `measurements` is empty and `measured`
when it is non-empty. Counts equal the corresponding array lengths.
`qc.physical_rate_calibrated` is true only when both calibration axes have
metadata or user provenance. `qc.review_complete` is true exactly when no ROI
remains proposed. A QC flag has exactly `level`, `code`, and `message`;
`level` is `info`, `warn`, or `error`. Readers recompute the complete ordered
flag list from time sampling, calibration, ROI review state, growth direction,
and marker mode. A record with a missing, changed, reordered, or additional
flag is invalid. This prevents an artifact from suppressing marker limitations
while retaining the original identity.

The order opens with one `track_path_refused` flag per refused track, in
request order. Next is `single_frame_no_time_axis`, raised at `warn`
when the sampled arrays hold fewer than two time rows. A kymograph's vertical
axis is time, so a one-row record has no time axis: it is a projection of a
single frame and no slope, duration or rate exists in it. The record is still
emitted — the ROI geometry and the projection are real — but no measurement
can be drawn from it, because both endpoints would have to land on the only
row and §6.4 requires the end to be later in time than the start.

### 6.2 ROI and sampled intensity

Each of the one to eight ROIs has this shape:

```jsonc
{
  "id": 1,
  "label": "Manual ROI 1",
  "source": "manual",
  "review_status": "accepted",
  "source_track_id": null,
  "vertices_yx": [[42.0, 18.0], [42.0, 20.0]],
  "coords_yx": [[42.0, 18.0], [42.0, 19.0], [42.0, 20.0]],
  "width_px": 5.0,
  "step_px": 1.0,
  "length_px": 2.0,
  "growth_direction": "unknown",
  "direction_source": "unknown",
  "sampling": {
    "frame_indices": [0, 1, 2],
    "interpolation": "linear",
    "reduce": "mean",
    "shape": [3, 3],
    "dtype": "float32-le",
    "byte_count": 36,
    "intensity_sha256": "sha256:…",
    "data_base64": "…",
    "display": { "lo": 10.0, "hi": 900.0, "invert": false }
  },
  "axes": {
    "distance": {
      "unit": "µm",
      "physical": true,
      "values": [0.0, 0.107, 0.214]
    },
    "time": {
      "unit": "s",
      "physical": true,
      "values": [0.0, 2.0, 4.0]
    }
  }
}
```

`source` is `manual`, `track_axis`, or `auto_ridge`. `review_status` is
`proposed`, `accepted`, or `rejected`. `source_track_id` is an integer only for
`track_axis` and is null otherwise. `growth_direction` is `start_to_end`,
`end_to_start`, or `unknown`. `direction_source` is `track_motion`,
`reviewer`, or `unknown`. Direction and source are both known or both unknown.
Only a `track_axis` ROI may use `track_motion`. Without a requested direction,
a track-mode ROI proposes `start_to_end` from `track_motion` only when
`observation.marker_mode` is `comet`, because a comet exists only while its
plus end grows. For `lattice`, `labelled_tip` and `unknown` markers both
fields are `unknown` until a reviewer sets the polarity: net motion of a
lattice speckle or a labelled tip does not show which end is the plus end.

`source="manual"` describes explicit line coordinates; it does not prove that a
human reviewed them. A connector or model may supply an explicit line, so new
line ROIs default to `proposed` in the Python object model, samplers, CLI, and
Claude Science connector. Python's explicit `line_review_status="accepted"`
(or the CLI's `--line-review-status accepted`) records the caller's assertion
of a reviewer decision; software must not choose it merely because it supplied
the coordinates. Existing records retain their stored review state.
`qc.review_complete` reports only whether every ROI proposal has a decision. It
does not report measurement coverage, phase-review coverage, or independent
human validation.

`vertices_yx` records the line or polyline. `coords_yx` maps every intensity
column to a sampled centreline `(y, x)` coordinate. Both stay within the source
image.
`length_px` equals `(shape[1] - 1) × step_px`.

The sampling payload is canonical RFC 4648 base64 of row-major,
little-endian float32 values. It contains no NaN or infinity.
`byte_count = shape[0] × shape[1] × 4`, and `intensity_sha256` covers the
decoded bytes. `frame_indices` has one frame index into the loaded movie
for each intensity row, in strictly increasing order. The corresponding
original source-file frame is
`source.source_frame_indices[frame_indices[i]]`.

Distance uses `µm` with `physical=true` when spatial calibration is known,
otherwise `px` with `physical=false`. Time follows the same rule with `s` or
`frame`. Axis values derive from `step_px`, `frame_indices`, and the
interval between loaded frames. The artifact also shows the original
source-file frame.

A record contains at most 8,000,000 float cells in one ROI and 12,000,000
float cells across all ROIs.

### 6.3 ROI-selection provenance

`params.roi_selection` is one of these exact shapes:

```jsonc
// Reviewer-supplied lines
{ "mode": "line" }

// Selected point tracks
{
  "mode": "track",
  "source_result_id": "sha256:…",
  "source_result_path": "result.json",
  "track_ids": [4, 11],
  "geometry": "principal_axis",
  "coordinate_fields": ["y_px", "x_px"],
  "include_gap_points": false,
  "extend_px": null,
  "extend_fraction": 0.25,
  "sample_all_frames": true
}

// Ridge proposals
{
  "mode": "auto",
  "n_lines_requested": 5,
  "extend_px": 5.0,
  "straight": false,
  "min_separation_px": 8.0,
  "ridge": {
    "method": "sato",
    "sigmas_px": [1.0, 2.0, 3.0],
    "black_ridges": false,
    "threshold_value": 0.031,
    "threshold_spec": null,
    "noise_floor_sd": 5.0,
    "min_length_px": 15.0,
    "min_size_px": 12,
    "simplify_eps_px": 1.0
  }
}
```

`source_result_path` is the tracking result's file name, without its folder, or null. Track `geometry` is `principal_axis`,
`track_shape` (the default: straight, or bent along a fitted quadratic) or
`smoothed_track_path`. Track IDs are unique and exactly match the
`source_track_id` values in the ROIs, except that under `track_shape` a
requested track whose points do not follow one smooth path has no ROI and a
`track_path_refused` flag (`warn`) names it. `sample_all_frames` states whether the
recorded frame map contains every frame in the loaded movie view.

The automatic ridge method is `sato`, `frangi`, or `meijering`.
`threshold_spec` is null, a string, or a finite number. Automatic mode may
return fewer proposals than requested and fails when it finds none.

### 6.4 Python-computed measurements

A newly sampled record has an empty `measurements` array. After Python applies
a review, each entry has this exact shape:

```jsonc
{
  "id": "measurement-1",
  "roi_id": 1,
  "source": "python",
  "classification": "growth",
  "classification_note": "",
  "start": {
    "row": 3.25,
    "column": 10.0,
    "frame": 3.25,
    "distance_px": 10.0,
    "distance_um": 1.07,
    "time_s": 6.5
  },
  "end": {
    "row": 12.0,
    "column": 28.0,
    "frame": 12.0,
    "distance_px": 28.0,
    "distance_um": 2.996,
    "time_s": 24.0
  },
  "elapsed_frames": 8.75,
  "duration_s": 17.5,
  "distance_px": 18.0,
  "distance_um": 1.926,
  "slope_px_per_frame": 2.057142857,
  "speed_um_min": 6.603428571,
  "rate": { "value": 6.603428571, "unit": "µm/min" },
  "growth_axis_slope_px_per_frame": 2.057142857,
  "growth_axis_speed_um_min": 6.603428571,
  "growth_axis_rate": { "value": 6.603428571, "unit": "µm/min" }
}
```

`classification` is `unclassified`, `growth`, `pause`, or `shrink`.
`classification_note` is a string of at most 2,000 characters and must be
non-empty for `pause`, where it records the reviewer's displacement or rate
criterion.

Every measurement references an accepted ROI and ends later in time than it
starts. Unknown direction permits only `unclassified`. Unknown marker mode
permits only `unclassified`. Comet mode permits `growth` or `unclassified`.
Growth requires a positive growth-axis slope; shrink requires a negative one.

`rate` uses `µm/min`, `µm/frame`, `px/min`, or `px/frame` according to the two
calibration axes. `growth_axis_rate` applies the reviewed direction and is null
when direction is unknown. Fields that require unavailable calibration are
null.

Top-level `distance_px`, `distance_um`, `slope_px_per_frame`, `speed_um_min`,
and `rate` are signed from the ROI's first vertex toward its last.
`growth_axis_*` multiplies those values by the reviewed biological direction.

### 6.5 Scientific identity

`kymograph_id` is a SHA-256 digest of these root fields:

`schema`, `mtrack_version`, `source`, `observation`, `params`, `projection`,
`rois`, and `measurements`.

For each ROI, `label` and `axes` are excluded. Within `sampling`,
`data_base64` and `display` are excluded; `intensity_sha256`, shape, byte count,
frame map, interpolation, and reduction remain covered. Within `projection`,
`data_url` and `contrast` are excluded; method, image stage, dimensions,
encoding, and `sha256` remain covered. `generated_at`, `summary`, and `qc` are
excluded. `summary` and `qc` are fully derived and readers require their exact
recomputed values. Intensity and projection bytes remain bound through their
SHA-256 digests.

Before JSON serialization, every finite JSON number is replaced by
`"f64:"` followed by the 16 lowercase hexadecimal digits of its big-endian
IEEE-754 binary64 representation. Object keys are sorted, JSON is compact
UTF-8, and the stored ID is `sha256:` plus the lowercase digest. Integers must
fit JavaScript's exact integer range.

Applying a review changes ROI decisions and measurements, so the reviewed
record receives a new `kymograph_id`.

### 6.6 `mtrack.kymograph.review.v1`

The browser export has this root shape:

```jsonc
{
  "schema": "mtrack.kymograph.review.v1",
  "generated_at": "2026-07-28T00:05:00.000Z",
  "kymograph_id": "sha256:…",
  "source_sha256": "sha256:…",
  "projection_sha256": "sha256:…",
  "roi_intensity_digests": [
    { "roi_id": 1, "intensity_sha256": "sha256:…" }
  ],
  "roi_reviews": [
    {
      "roi_id": 1,
      "review_status": "accepted",
      "growth_direction": "start_to_end",
      "direction_source": "reviewer"
    }
  ],
  "measurements": [
    {
      "id": "measurement-1",
      "roi_id": 1,
      "source": "reviewer",
      "classification": "growth",
      "classification_note": "",
      "start": {
        "row": 3.25,
        "column": 10.0,
        "frame": 3.25,
        "distance_px": 10.0
      },
      "end": {
        "row": 12.0,
        "column": 28.0,
        "frame": 12.0,
        "distance_px": 28.0
      },
      "preview": {
        "duration_frames": 8.75,
        "displacement_px": 18.0,
        "slope_px_per_frame": 2.057142857,
        "duration_s": 17.5,
        "displacement_um": 1.926,
        "rate_um_min": 6.603428571,
        "growth_axis_slope_px_per_frame": 2.057142857,
        "growth_axis_rate_um_min": 6.603428571
      }
    }
  ],
  "authority": {
    "measurements": "python_recomputes_from_endpoints"
  }
}
```

`source_sha256` may be null. Preview fields vary with calibration and may
instead include `slope_um_per_frame`, `rate_px_min`,
`growth_axis_slope_um_per_frame`, `growth_axis_rate_px_min`, or
`growth_axis_rate_px_per_frame`. Preview content is advisory. Python ignores
it and recomputes the result from endpoint rows and columns.

When applying a review, Python requires the source `kymograph_id`,
`source_sha256`, `projection_sha256`, and complete ROI intensity-digest map to
match. It checks that endpoint `frame` and `distance_px` agree with `row`,
`column`, the frame indices in the sampling record, and `step_px`. It then
applies ROI decisions and direction, enforces the marker and classification
rules in §6.4, and writes Python-computed measurements.

## 7. `mtrack.regions.v1` — segmentation membership sidecar

`mtrack.assign_regions(result, labels, *, names=None, provenance=None,
temporal_identity_confirmed=False)` returns a deterministic JSON-compatible
sidecar without modifying the tracking result. It accepts integer YX labels
(static for every frame) or TYX labels (one plane per analysed frame, that is
`source.n_frames` of the result, not of the original file), with 0
outside and positive, JSON-safe integer object IDs. Boolean, negative,
fractional, empty-axis and shape-mismatched label arrays are rejected. TYX
requires `temporal_identity_confirmed=True`: the caller asserts that a label
identifies the same object across time. Independent per-frame instance numbers
are not identities. Label coordinates must already be registered to the
analysed movie; this function does not estimate registration or identity.

`labels_from_masks(masks, *, shape=None, overlap="unassigned")` accepts an
N×Y×X or N×T×Y×X binary stack, a list of binary arrays, or SAM-style dictionaries
with `segmentation` arrays. IDs follow the supplied order, starting at 1;
confidence scores do not choose a winner. It returns `RegionLabels`, holding
integer `labels` and a separate boolean `ambiguous` bitmap. Overlaps are zero
and ambiguous, including pixels covered by more than two masks. The only other
policy is `overlap="error"`. Empty lists require an explicit YX/TYX `shape`.
`load_region_labels(path)` reads integer `.npy` (without pickle) or TIFF arrays
as-is; the caller must resolve time/channel/depth semantics before assignment.
No model or checkpoint is loaded by these adapters.

The sidecar has these fields:

- `schema`, `report_id` (SHA-256 of all other canonical JSON content),
  `source_result_id` (the existing result content identity), and `source`
  (the result's portable source metadata, including calibration provenance).
- `labels`: `axes`, `shape`, `sha256` (canonical little-endian uint64 labels,
  shape and ambiguity bitmap), `region_ids`, `temporal_identity_confirmed`,
  `n_ambiguous_pixels`, `overlap_policy`, `plane_source_frames` and
  `source_frame_range`. `plane_source_frames` lists, for TYX labels, the
  source-file frame of each plane, copied from the result's
  `params.load.source_frame_indices`; it is null for YX labels and when the
  result does not record the mapping. `source_frame_range` copies
  `params.load.frame_range`, or is null.
- `analysis_region`: null for a whole-field result. For a region-restricted
  result, `{"roi": …}` holding the result's `params.roi` together with the
  fields of its `summary.analysis_region`; `limitations` then gains a line
  saying that a label region outside it has no observed points because it was
  not analysed.
- `coordinate_convention`: 0-based `(y, x)` detector-centroid coordinates,
  nearest integer pixel center with half-pixel ties toward increasing indices
  and clamping at the last pixel. Coordinates must lie inside `[0,H)×[0,W)`;
  source frames must lie inside `[0,T)`. Sampling uses the canonical result
  JSON's four-decimal pixel coordinates; source in-memory coordinates are also
  checked before rounding. The sidecar never switches silently to tip positions.
- `provenance`: a JSON object supplied by the caller, e.g. layer, model,
  checkpoint, prompts, source channel and manual-review state. This is an audit
  assertion, not independently verified evidence. Adapter provenance is stored
  separately as `mask_adapter`.
- `points`: sorted non-gap observations with `track_id`, `frame`, `det_id`,
  `y_px`, `x_px`, `sample_y_px`, `sample_x_px`, nullable `region_id`,
  `membership` (`inside`, `outside`, `ambiguous`), and `boundary`. A boundary is
  an assigned pixel adjacent in the four-connected neighbourhood to another
  label, ambiguity or the image exterior. It remains assigned but its
  discretisation uncertainty is visible. Outside/ambiguous pixels are unassigned.
- `tracks`: sorted `track_id`, `status`, nullable `stable_region_id`,
  `region_ids`, `region_point_counts`, observed/gap/assigned/outside/ambiguous/
  boundary/unassigned counts and `source_track_status`. `stable` requires all
  observed points inside the same region; `crossing` visits multiple regions;
  `mixed` combines one region with unassigned observations; `unassigned` visits
  no region; `no_observations` contains only gaps. These describe sampled
  observations, not proof that a polymer crossed a membrane. Gaps never supply
  membership evidence, so stable membership does not certify the unobserved path.
- `regions`: sorted `region_id`, `name`, `n_observed_points`, `n_boundary_points`,
  `touching_track_ids`, `stable_track_ids`, `measurement_track_ids`,
  `n_mixed_or_crossing_tracks`, and `fraction_in_analysis_region`.
  `measurement_track_ids` includes only stable, non-rejected tracks.
  `fraction_in_analysis_region` is the share of the region's label pixels
  whose centres lie inside `params.roi`: 1.0 for a whole-field result, and 0.0
  for a region that was never analysed. `raw_median_path_speed_um_min`,
  `median_path_speed_um_min`, `n_path_speed_tracks`,
  `n_path_speed_tracks_excluded`, `path_speed_qc_applied`, and
  `growth_rate_um_min` describe existing measurements from that population.
  The path-speed median excludes source-QC unreliable track IDs; the raw median
  retains them. The growth block has `median`, `iqr`, `n`, and
  `n_tracks_contributing`, and uses finite non-backward `growth` segment speeds.
  Missing medians/IQR are null, counts remain zero. Speeds require both trusted
  calibration axes. No cross-region track contributes a whole-track measurement
  to any region, and no partial track or new dynamics is fitted here.
- `summary`: total and observed/gap/assigned/outside/ambiguous/boundary/unassigned
  point counts, track/region counts, and `track_status_counts`.
- `limitations`: explicit segmentation/registration, temporal-identity,
  unobserved-path and source-measurement caveats; `source_flags` preserves the
  source result's QC flags.

Separate calls support independent named layers such as cells, nuclei and
compartments; neither overlapping layers nor nested compartments imply a
biological hierarchy automatically. Standard JSON serialization provides a
lossless round trip. The sidecar does not embed images or mask pixels; keep the
hashed original label artifact for audit and rerunning.

### 7.1 Command line: `python -m mtrack.regions`

The command joins one label file to one tracking run and writes the sidecar
above. It loads no model and no checkpoint.

```text
python -m mtrack.regions --result RUN.json --labels LABELS.tif --output OUT.regions.json \
    --model NAME --review-status {unreviewed,reviewed,corrected,manual} \
    [--checkpoint REV] [--input-channel TEXT] [--note TEXT] \
    [--temporal-identity-confirmed] [--movie MOVIE --html-output OUT.html] \
    [--title TEXT] [--theme {light,dark,auto}] [--overwrite]
```

- `--result` takes an `mtrack.result.v1` file or an `mtrack.viewer.v1` bundle.
  A bundle's embedded result goes through the same reader. A display bundle
  with `params.viewer.frame_stride` above 1 is refused, because its frame
  indices are remapped.
- `--labels` takes `.tif`, `.tiff` or `.npy` through `load_region_labels`.
  Pickled `.npy` (for example a Cellpose `_seg.npy`) is refused with the export
  step. YX or TYX only; the shape must equal the result's YX, or its
  `source.n_frames` by YX. TYX requires `--temporal-identity-confirmed`.
- `--roi-file` uses ImageJ area ROIs in place of labels or named regions.
  The command writes the resulting fixed YX label image beside the record.
- A result whose `params.preprocess.drift.applied` is true is refused: its
  coordinates are in drift-corrected frames, not source pixels.
- `provenance` is written as `{model, checkpoint, input_channel,
  review_status, note, label_file: {filename, sha256, dtype, axes, shape},
  tracking_input: {filename, schema, sha256}, assigned_by}`. Both digests are
  `sha256:`-prefixed digests of the file bytes. No absolute path is written.
- `--html-output` requires `--movie`. The movie is reloaded with the result's
  channel, Z reduction, axes override and frame range, and must match the
  result's source SHA-256. A result that records no source file (one tracked
  from an in-memory array, as `mtrack synth` does) is refused, because its
  movie cannot be reloaded the way it was tracked. Metadata calibration is compared at the six-decimal
  precision the result records; the workbench then uses the result's
  calibration. The HTML embeds the sidecar, so its `report_id` and
  `source_result_id` appear in the page, and its header reads the review status
  from `provenance.review_status`. `--theme` sets the page theme (default
  `light`; `auto` follows the reader's colour-scheme setting); the imagery stays
  on black in every theme.
- The page data (from the Python call as well as the command line)
  carries `source_growth_trust` beside the sidecar: `{status, line,
  calibration_blocked, path_speed_shown}` copied from the result's `qc.trust.growth_rate` by
  `regions.source_growth_trust`, or null for a result written before
  `qc.trust`. A `qc.trust` of the wrong shape gives the status `unreadable`
  (`gallery.read_trust_block`, the rule the tracking page applies).
  `calibration_blocked` is true when a blocking reason of either quantity has
  source `calibration`; the page then gives path speeds in px/frame.
  `path_speed_shown` is false when the growth rate is withheld by a reason of
  another source, or the block is unreadable; the page then prints no regional
  path-speed median. It is not
  part of the sidecar, and the exported report is the sidecar unchanged. The
  page's banner states that status and line; with null it keeps the older
  count of warning-level source flags. When the status is `withheld`,
  `not_measured` or `unreadable`, no region's growth median is shown, and the
  page says why.
- Outputs must end in `.json` / `.html`, must not be symbolic links, must not be
  an input, and are not replaced without `--overwrite`. The HTML is written
  before the JSON, so a refused movie leaves neither file.
- Exit 0 prints `wrote PATH` for each file and a final one-line JSON receipt
  `{report_id, source_result_id, n_regions, n_tracks}`. Refusals exit 2 with
  `error: …` on stderr. A movie load that needs the person to act, such as a
  reader package that is missing, exits 3 and ends stderr with the answer (§1).

The four limits every run states, in `mtrack.regions.CLI_LIMITS` and in the
connector reply:

1. Masks are spatial context only: membership samples the tracker's own
   detector coordinates, and mask centroids never replace comet coordinates.
2. Regions from one field of view are descriptive groups, not biological
   replicates; aggregate per cell and per replicate before any test.
3. TYX labels count as tracked cells only when a video segmenter or cell
   tracker preserved identities and the caller confirmed it.
4. Overlapping masks leave the shared pixels ambiguous; points there are
   assigned to no region.

### 7.2 Connector receipt: `mtrack.mcp.regions.v1`

`mt_regions` runs the command above with an argument array and returns a
bounded receipt, never the point or track tables.
The reply gives each reported regional growth rate with its segment count and
describes it as descriptive, with no regional error estimate.

- `delivery` is `html-file` when `movie_path` was given (the workbench is
  written beside the record as `<record>.html`, named under Files and in
  `htmlPath`; `artifact` carries that file's `{filename, bytes, sha256}`),
  otherwise `record-only`. The picture of every ending is attached when its
  base64 is at most 500 KB, and is always named under Files.
- `segmentationModelRun` is always `false`.
- `reportId` and `sourceResultId` come from the written sidecar. The connector
  checks that `provenance.tracking_input.sha256` and
  `provenance.label_file.sha256` are the digests of the exact files the call
  passed, and that model, review status and temporal identity were preserved.
  When the sidecar's `source_result_id` differs from the identity the result
  file declares (an older writer, or a hand-edited file), the reply says so in
  a note rather than refusing.
- `labels`, `provenance`, `summary` (counts and `trackStatusCounts`), up to 64
  `regions` with growth-rate and QC-qualified path-speed medians
  (`regionsTruncated` marks the cut), up to 32 `sourceFlagCodes`, and the four
  `limits` above, verbatim.

### 7.3 Embedded HTML digests

`mt_export_viewer`, `mt_kymograph`, `mt_regions` and `mt_review_gallery` write
their pages to files and name them in the reply; no reply attaches HTML.
`mt_export_viewer` reports the `bytes` of the file it wrote. `mt_apply_kymograph_review`
reports the digest of the file it wrote to the caller's path, byte for byte.

---

## 8. Review gallery

`mtrack.gallery` lays many movies out as tiles on one offline page
(`python -m mtrack.gallery OUT.html --spec SPEC.json --json`). It never
tracks. The command line and `gallery.write_html` refuse an output that is the
same file as an input (the spec, a path the spec or an item names, or the file
a movie item was read from), including through a hard link. The page embeds `mtrack.gallery.v1` and exports a review sheet,
`mtrack.gallery.triage.v1`.

### 8.1 `mtrack.gallery.v1` — embedded page data

Written by `gallery.build_payload` into
`<script type="application/json">` on the page.

```jsonc
{
  "schema": "mtrack.gallery.v1",
  "gallery_id": "sha256:…",              // SHA-256 of this object without gallery_id and generated_at
  "generated_at": "2026-11-11T10:00:00Z",
  "title": "EB3 review",
  "mtrack_version": "0.1.1",
  "triage_schema": "mtrack.gallery.triage.v1",
  "marks": { "keep": "…", "needs_fix": "…", "exclude": "…" },
  "preview": { "max_tile_px": 144, "max_frames": 60, "quality": 60, "encoding": "jpeg",
               "tail_frames": 8, "playback_fps_at_1x": 12, "max_bytes": 12000000 },
  "notes": { "previews": "…", "measurement": "…",
             "planes": "…",                // null unless a tile is a z plane or a projection
             "marks": "…" },
  "items": [ {
    "id": "item-01", "index": 0, "label": "cell 1", "group": "control",
    "plane": { "axis": "z", "index": 2, "count": 5 },   // or "channel"; null for a whole movie
    "projection": "Z max projection",     // or null
    "tracked": true,
    "identity": { "filename": "cell01.tif", "source_sha256": "…", "frames_sha256": "sha256:…",
                  "result_id": "sha256:…", "analysis_result_id": null, "channel": 0,
                  "z_reduction": "max", "effective_axes": "TYX" },
    "timeline": { "n_frames": 120, "source_step": 1, "frame_interval_s": 2.0, "pixel_size_um": 0.107,
                  "time_known": true, "space_known": true, "units": "…", "calibration_text": "…",
                  "height_px": 512, "width_px": 512 },
    "preview": { "tile_w": 144, "tile_h": 144, "cols": 8, "frames_per_sheet": 64, "n": 60,
                 "step": 2, "contrast": [lo, hi], "contrast_mode": "…", "bytes": 81234,
                 "sheets": ["<base64 JPEG>"] },
    "qc": { "verdict": "warn", "flags": [ { "level": "warn", "code": "few_tracks", "message": "…" } ] },
    "trust": { "growth_rate": { "status": "usable", "line": "Growth rate usable: …",
                                "median": 14.2, "unit": "µm/min" },  // median, unit: null unless usable
               "event_rates": { "status": "usable_with_caveats", "line": "…" } },  // or null
    "curation": { "curated": false, "n_verified": 0, "n_rejected": 0 },
    "facts": [ { "label": "Growth rate, median", "value": 14.2, "unit": "µm/min", "detail": "…" } ],
    "tracks": { "n": 40, "rejected": 0, "shown": 40, "speed_unit": "µm/min",   // rejected: tracks with status rejected
                "columns": { "id": [], "start": [], "end": [], "points": [], "gaps": [],
                             "duration_s": [], "speed": [], "speed_excluded": [],
                             "status": [] } },  // status only when any track was reviewed
    "overlay": { "t": [], "f": [], "x": [], "y": [], "g": [], "r": [], "growth_speed": [] },
    "viewer_html": "cell01.viewer.html",  // relative link or null
    "viewer_instruction": "…",
    "notes": ["…"]
  } ]
}
```

`qc.verdict` uses the connector's rule (any `error` flag fails, any `warn`
flag warns) and is null for an untracked tile. `curation.curated` is true
when the result records `params.curation`, carries the `human_curated` QC flag,
or has a track whose status is `verified` or `rejected`. The path-speed fact is
"Path speed, median", the QC-qualified `reportable_median_um_min`, when the
result has a QC path-speed report, and "Path speed, raw median",
`summary.median_path_speed_um_min`, when it has none. Frame numbers in `tracks` and
`overlay` are acquired frames. Physical values are null when their calibration
axis is unknown. At most 200 items and 500 track rows per item.

`overlay` holds track points sorted by track then frame. Optional point
columns `g` and `r` mark gaps and rejected tracks. Optional
`overlay.growth_speed` holds one value per distinct track ID in `t`, in
first-occurrence order, independent of the track table's row limit. A value
is the median fitted speed in µm/min of that track's growth segments marked
`counts_for_growth_rate`. An excluded track has a null value. The column is
omitted when the movie has no eligible tracks or its growth rate cannot be
used. For older results with the recorded fit and minimum, the producer can
recover missing eligibility flags from the acquired-frame detections.

`trust` copies each `status` and `line` from the result's `qc.trust`
(§1, "Trust per quantity"); `gallery.build_payload` applies no rule of its
own. `growth_rate.median` is `summary.growth_rate_um_min.median`, and `unit`
is `µm/min`, only when the status is `usable` or `usable_with_caveats`; for
`withheld` and `not_measured` both are null, so a withheld number is not in
the page. `trust` is null for an untracked tile and for a result written
before `qc.trust` existed. A `qc.trust` of the wrong shape
(`gallery.read_trust_block`: `mtrack.trust.is_trust_block` fails, a quantity
is withheld without a blocking reason or has one while not withheld, a reason
has no sentence, or a line is empty) gives the status `unreadable` for both
quantities, one line saying so, and no median; the tracking page reads the
same files as unreadable. Each tile prints the growth-rate status in words
(Usable, Usable with caveats, Withheld, Not measured, Status unreadable, No
trust record, Not tracked) and the median only when `median` is set; the focus
view prints both lines. The "Growth rate, median" fact then reads `null`
(shown as withheld), `"not measured"` or `"status unreadable"`, and on a
result with no `qc.trust` its detail says so. When a blocking reason has
source `calibration`, the path-speed fact and the track list give speeds in
px/frame.
The page filters and sorts by this status.

`speed_excluded` is present when path-speed QC left at least one listed speed
out of its median: true for a row whose raw `speed` is shown and whose track
is in `qc.path_speed_unreliable_track_ids`. The page heads the column "Path
speed" and marks such a speed "excluded"; the raw value stays for audit.

An item read from a file takes that file's stem as its default label. A file
named result.json or result.viewer.json whose result records no movie file
name (what `mtrack synth` writes: it tracks an array in memory) is labelled
`<folder>/result` instead, for example `mtrack-synth-realistic_tirf-seed7/result`.
A tile whose movie has no file name says "No source file recorded".

### 8.2 `mtrack.gallery.triage.v1` — the exported review sheet

Written by the page when a person presses Export marks. Download CSV writes the
same rows with a `record` column, and splits `z_reduction` into `z_plane` (a
plane index) and `z_projection` (a projection name), so each CSV column holds
one kind of value.

```jsonc
{
  "schema": "mtrack.gallery.triage.v1",
  "about": "Marks and notes are the reviewer's judgements made on previews. …",
  "mark_meanings": { "keep": "…", "needs_fix": "…", "exclude": "…" },
  "gallery_id": "sha256:…", "gallery_title": "EB3 review",
  "gallery_generated_at": "…", "exported_at": "2026-11-11T10:20:00.000Z",
  "counts": { "keep": 3, "needs_fix": 1, "exclude": 1, "unmarked": 7 },
  "items": [ {
    "item_id": "item-01", "label": "cell 1", "group": "control",
    "plane": "z=2 of 5 planes",           // or a projection label, or null
    "filename": "cell01.tif", "source_sha256": "…", "frames_sha256": "sha256:…",
    "result_id": "sha256:…", "analysis_result_id": null, "channel": 0, "z_reduction": "max",
    "tracked": true, "qc_verdict": "warn", "qc_flag_codes": ["few_tracks"],
    "reviewer_mark": "needs_fix",         // keep | needs_fix | exclude | null
    "reviewer_note": "merge 3 and 7"      // or null
  } ]
}
```

A mark is a person's judgement on a preview. It is not a measurement and
changes no result; match a row to its movie by `result_id` and `source_sha256`,
not by `label`. The growth-rate status the tiles show is page data only; the
sheet carries no field for it.

### 8.3 Connector receipts: `mt_review_gallery` and `mt_read_review_sheet`

`mt_review_gallery` writes the item list and page options to a mode-0600
temporary spec with absolute paths, runs the command above, and returns the
page as a `text/html` resource (§7.3). Its receipt,
`mtrack.mcp.review-gallery.v1`, carries `outputPath`, `galleryId` (checked
against the page's `mtrack-gallery-id` meta tag), `nItems`, `nTracked`,
`artifact {filename, bytes, sha256}`, and three `limits`, which the reply also
states. `artifact.sha256` covers the returned text, which ends at `</html>`;
the reply also says whether the file at `outputPath` holds exactly that text
or gives that file's own size and SHA-256, and it calls `galleryId` an id of
the set of tiles, not the digest of any file. The three limits: tiles are
downsampled previews; each z plane is tracked on its own with nothing linked
across planes; review marks are notes, not measurements.

`mt_read_review_sheet` is read-only. It accepts only a `.json` file whose
`schema` is `mtrack.gallery.triage.v1`, at most 4 MiB, and returns
`mtrack.mcp.review-sheet.v1`: `galleryId`, `galleryTitle`, `exportedAt`,
`counts {keep, needsFix, exclude, unmarked}` recomputed from the rows, `nItems`,
up to 200 `items` (`itemId`, `label`, `group`, `plane`, `filename`,
`sourceSha256`, `framesSha256`, `resultId`, `analysisResultId`, `tracked`,
`qcVerdict`, `qcFlagCodes`, `reviewerMark`, `reviewerNote`), and
`itemsTruncated`. `analysisResultId` is the analysis result a strided display
bundle was built from, and null for any other tile; the curation tools take
that id, not the bundle's `resultId`. A mark
outside `keep`, `needs_fix`, `exclude` or null is refused.

### 8.4 Connector receipt: `mt_stats_table`

`mt_stats_table` runs `mtrack table` (§10) on 1 to 50 result files, and its
text is the command's standard output. Its receipt,
`mtrack.mcp.stats-table.v1`, carries `status` (`ok`), `interpreter`, `files`,
`movies`, `groups`, `replicates`, `comparisons` and `label_changes` copied from the `mtrack.table.v1`
document, and `durationMs`. `files` holds `stats_csv` and `table_json`;
`growth_rates_csv`, unless no movie has a usable growth rate; and
`group_medians_csv` and `group_stats_csv` when groups are given. The reader
refuses a document that holds a number under a withheld or not-measured
status, so a reply holds only what the table printed. A text of more than
12,000 characters, for more than 40 movies, keeps the first 40 movie lines and
names the `stats_csv` file for the rest. `output_prefix` is an absolute file-name
stem; one that names a folder is refused.

## 9. `mtrack.check.v1` — linking-distance and detection-threshold sweeps

`mtrack check MOVIE [the options of mtrack track]` (Python:
`mtrack.check.gate_sweep(path_or_movie, factors=..., only=None, **track_kwargs)`) runs
both sweeps by default. `--only {linking,threshold}` (`only=` in Python) runs one
sweep. The connector's `mt_check` runs one sweep per call: `vary` is `linking`
(the default) or `threshold`, because Claude Science limits each tool call to 60 s. The linking sweep tracks one movie at several distances: 0.75, 1 and 1.5 times the reference
distance by default (`--factors`, `factors=`; 1 is always run). When the
default leaves only the 1x run with a rate, 0.9 and 1.1 are run too, the
conclusion opens by saying so, and `simulated_comparison` holds empty lists,
because its spreads cover 0.75 to 1.5x; explicit factors never add runs.
The reference
is the automatic distance, `--max-distance-px` when given, or the distance
`--max-speed-um-min` gives; the other runs multiply that distance (rounded to
0.01 px) or that speed. Each run is the run `mtrack track` gives with
`--max-distance-px` set to the run's distance: detection and preprocessing
run once and are shared by linking runs, which changes the cost and not the numbers. The
command prints each sweep's table, spread and conclusion, and `--json PATH`
writes the document below (`replaced PATH` when the file existed).

```jsonc
{
  "schema": "mtrack.check.v1",
  "check": "gate_sweep",
  "mtrack_version": "0.1.1",
  "movie": { "filename": "movie.tif", "n_frames": 60, "height_px": 160, "width_px": 160,
             "channel": 0, "frame_range": null, "pixel_size_um": 0.107, "frame_interval_s": 2.0,
             "pixel_size_calibration": "metadata", "frame_interval_calibration": "metadata" },
  "detection": { "shared_by_all_runs": true, "source": "mtrack", "method": "dog",
                 "threshold_snr": 5.0, "threshold_snr_source": "suggested", "n_detections": 284 },
  "reference": { "factor": 1.0, "source": "automatic",   // or "max_distance_px", "max_speed_um_min"
                 "linking_distance_px": 10.982631, "max_speed_um_min": null },
  "factors": [0.75, 1.0, 1.5],
  "runs": [ {
    "factor": 0.75,
    "max_distance_px": 8.24,               // the distance passed; null for the reference run
    "linking_distance_px": 8.24, "linking_distance_um": 0.88168,
    "n_detections": 284, "n_tracks": 45, "n_tracks_analysed": 23,
    "growth_rate": {
      "status": "usable",                  // that run's qc.trust.growth_rate.status
      "median_um_min": 14.205973,          // null unless status is usable or usable_with_caveats
      "iqr_um_min": [10.839532, 15.582079],
      "n_tracks_contributing": 23, "n_segments": 23,
      "blocking_codes": [],                // codes of qc.trust.growth_rate.blocking
      "line": "Growth rate usable: median 14.21 µm/min (IQR 10.84–15.58), 23 segments from 23 tracks."
    },
    "event_rates_status": "usable_with_caveats",
    "flag_codes": ["many_short_tracks", "…"]
  } ],
  "spread": { "n_runs": 3, "n_runs_with_rate": 3, "reference_factor": 1.0,
              "median_low_um_min": 14.205973, "median_high_um_min": 14.866642,
              "percent_of_reference": 4.44,  // (high - low) / reference median x 100
              "trend": "neither" },           // "rises", "falls", "neither"; null below two runs
  "conclusion": "The growth rate as tracked (10.98 px) has a 4.4% spread over 8.24 to 16.47 px.",
  "simulated_comparison": { "presets": ["bleaching", "drifting", "easy", "low_snr", "realistic_tirf"],
                            "spread_percent": [0.3, 4.4] },
  "elapsed_s": 6.46
}
```

A run's growth rate (`median_um_min`, `iqr_um_min`, `n_tracks_contributing`,
`n_segments`) is given only when that run's `qc.trust.growth_rate.status` is
`usable` or `usable_with_caveats`; otherwise those fields are null and `line`
and `blocking_codes` say why. The spread is taken only over runs that give a
rate, and `percent_of_reference` is null unless the reference run gives one
and at least one other run does. `trend` compares the medians as printed (two
decimals) in order of distance; with two runs it says only which is higher.
No field turns the spread into a pass or a fail. `simulated_comparison` is
what the same check gives on mtrack's simulated presets at their default
seeds: the presets on which a spread is stated and the smallest and largest of
those spreads (`python/tests/test_check_gate_sweep.py` recomputes it). `elapsed_s` is the
wall time of the sweep, so two documents for the same movie differ in it.
When no run gives a growth rate and a linking check is the reference run's
first blocking reason, the
conclusion says changing the distance did not resolve the limits in this
sweep and asks the user to inspect detections and links. It gives no new
distance to try; the tested distances do not establish that an untested
distance would work.

The additive threshold fields keep the schema `mtrack.check.v1`; reports written
before these fields existed remain linking-only reports:

- `sweeps`: the sweeps with runs, ordered `"linking"`, `"threshold"`.
- `threshold_sweep`: null for `only="linking"`; otherwise an object with
  `linking_distance_px` (the unrounded fixed distance), `reference_threshold_snr`,
  `threshold_floor` (or null), `range` (the two thresholds tracked, or null), and
  `not_run_reason` (null, or a sentence when external detections, no reference
  linking distance or an empty reference prevent the sweep).
- `threshold_runs`: up to five runs, ordered by `threshold_snr`. Each carries
  the linking run fields plus `threshold_snr`, `threshold_source` (`"used"`,
  `"suggest_range_low"`, `"suggest_range_high"`, `"fallback_low"` or
  `"fallback_high"`) and `below_noise_floor`. `factor` is threshold divided by
  the reference threshold; `n_detections` records each fresh detection run.
  `max_distance_px` is the distance passed: the unrounded reference distance
  when no speed or distance was supplied, the supplied distance unchanged, or
  null when speed is used. The reused reference keeps its original passed value.
- `threshold_spread`: the same fields and criterion as `spread`, over threshold
  runs that give a rate, relative to the reference median.
- `threshold_conclusion`: the conclusion for the threshold sweep, with the same
  cases as the linking conclusion. A below-noise-floor run keeps its own status;
  the printed row marks it so its spread is read with that condition.

Threshold bounds come from the reference result's recorded
`params.detect_suggestion.plausible_range`; the suggestion is never repeated.
An end is used only on its own side of the reference and at least 5% away.
Otherwise the low end is 0.8 times and the high end 1.25 times the reference
threshold, rounded to two decimals. Detection repeats for the two new runs;
the reference is reused from the linking sweep. All detector settings except
the threshold and all linking settings stay fixed. A supplied speed or distance
is passed unchanged; otherwise the reference's unrounded distance is passed.
`detection.shared_by_all_runs` retains its linking-sweep meaning.

For `only="threshold"`, `runs` and `factors` are empty, `spread` has zero runs
and null measurements, and `conclusion` is `"The linking sweep was not run."`.
For `only="linking"`, `threshold_sweep` is null and the other threshold keys
are absent.

`mt_check.result_path` writes the full report beside that result: `run.json`
gives `run.check.json`. A rerun replaces only an existing valid check report.
Without `result_path`, `check.json` is written in a fresh managed run directory.
The reply names `check_path` under Files and in its structured content. The file
holds both sweeps: a call replaces the sweep it ran (`sweeps`, and the `runs` or
`threshold_runs` keys) and keeps the other as an earlier call left it. `identities`
records, per sweep, the source checksum, selection, analysis options, software
version, movie, detection, detector scale (`detector_settings`: sigma, minimum
separation, edge margin) and reference the sweep was run on.
`mt_methods.check_path` reads a bounded, validated check file and passes its
report as `linking_check`. Without either input, an uncurated result uses its
sibling check file when present. Giving both inputs is refused. Each sweep is
matched to the result on its own identity. A sweep run on a different movie,
selection, calibration, detector, linking or analysis setting, or software
version is left out of Methods and the reply names it; when no sweep matches, the
call is refused with the differing item named. A found sibling
check is skipped after curation and the reply says it describes the uncurated
run. `Check used: PATH (sweeps)` names a file that was used. Methods builds each
sweep's sentence from the runs' statuses, names the runs that gave a rate, and never
copies a stored conclusion.

## 10. `mtrack.table.v1` — movie statistics and column tables

`mtrack table RESULT.json [RESULT.json ...] [-o PREFIX] [--label NAME]...
[--group NAME]... [--json PATH] [--plot PATH]` prints one row per movie. Labels and groups,
when supplied, must each occur once per result in input order, and results
and options may be given in any order. Default labels use the source
filename's stem, then the result path's stem (the folder's name when the stem
is `result`), then `movie`. Duplicate labels gain numeric suffixes (`_2`,
`_3`, ...); the command reports renames on stderr. Giving one movie twice is
refused, naming both inputs and asking the caller to remove one. Acquisition
identity uses the source checksum, Z plane or projection, channel, selected
source-frame indices and region geometry. The Z plane uses
`params.load.source_z_index` when recorded, otherwise the declared selection.
A rerun at another threshold, a curated version and an identical result
dictionary are analyses of the same movie. Different regions or other selections
are allowed. Boundary-QC settings,
detector counts, polygon winding, the first vertex and redundant collinear
vertices do not change region identity. Results without a source checksum still
receive the content-identity check, with the reader's optional source defaults
applied equally to paths, objects and dictionaries; independent reruns of such
legacy results cannot be identified reliably.
The checks apply to paths, objects, dictionaries and mixtures of these inputs,
including paths supplied by `mt_stats_table`. `-o` writes CSVs as `PREFIX_stats.csv` and so on; a
`PREFIX` that ends in `/` (or is `.` or `..`) names a folder, so `-o out/`
writes `out/stats.csv`, `out/growth_rates.csv`, `out/group_medians.csv` and
`out/group_stats.csv`. `--json` independently writes the table document. Existing
destinations are atomically replaced, with a single closing `wrote`/`replaced`
line. Inputs and destinations must not alias one another.

Python: `mtrack.table.stats_table(results, labels=None, groups=None)` accepts
`Result` objects, result-document dictionaries or paths;
`write_table(document, prefix, plot=None)` returns the written paths, and
`format_table(document)` returns the dense terminal table: counts as integers
and rates to two decimals, the precision `mtrack track` prints, so one movie
shows one figure in both. A movie label or group name over 24 characters is
shortened with an ellipsis in that table only; files keep the full text. Every
statistic the table computes is rounded to six decimals, the precision of a
saved result; raw growth rates keep the precision of their inputs.
`write_plot(document, path)` writes a PNG or SVG independently and returns its
path. The `plot` argument of `write_table` adds the same figure to the atomic
CSV write; it is keyword-only.

The document has `schema`, `movies` (input order), `growth_rate_columns`
(label to list of raw growth-segment speeds), and `label_changes` (each has
`input_index`, `original`, `label`). With groups it also has `groups`, in first
appearance order. Each movie optionally carries its `group`.

`PREFIX_stats.csv` has one movie per row. Its leading columns, in order:
`label`, `source_file`, `marker_mode`, `pixel_size_um`, `frame_interval_s`,
`n_tracks`, `growth_rate_status`, `growth_rate_reason`, `n_segments`,
`growth_median_um_min`, `growth_q1_um_min`, `growth_q3_um_min`,
`growth_mean_um_min`, `growth_sd_um_min`, `growth_min_um_min`,
`growth_max_um_min`, `event_rates_status`, `event_rates_reason`. These are
also the movie's JSON fields. Statistics use finite `speed_um_min` values from segments whose
`kind` is `growth` and whose `counts_for_growth_rate` is not false (the summary's population),
excluding rejected tracks; quartiles use linear interpolation, SD uses n − 1 and
is null for n < 2. `n_tracks` counts analysed tracks; the JSON field `n_growth_tracks`, given
with the other growth statistics, counts the tracks that hold those segments. The median, quartiles, mean and SD are
the stored `summary.growth_rate_um_min` values when its `n` equals the number
of growth segments the table keeps, so an uncurated result's table equals its
summary exactly (a saved result rounds segments and summary separately, and a
median recomputed from rounded segments can differ from the summary in the
sixth decimal). Otherwise, for example after tracks were rejected, they are
computed from the segments and rounded to six decimals. Minimum and maximum
are the segments' own values, rounded the same way.

Columns then include the estimates carried by the input modes, in first
appearance order. Comets use `comet_disappearance_per_min`,
`comet_backgap_reappearance_per_min`, `comet_disappearance_per_um`,
`comet_backgap_reappearance_per_um`, and
`comet_disappearance_excluding_border_per_min`. These name the unexplained
termination and back-gap estimators, never biological catastrophes.
Labelled tips use `catastrophe_per_min`, `catastrophe_per_um` and
`rescue_per_min`. When carried, `dynamicity_um_min`,
`percent_time_growth_pct`, `percent_time_pause_pct`, `percent_time_shrink_pct`
and `transitions_growth_to_growth`, `transitions_growth_to_pause`,
`transitions_growth_to_shrink`, `transitions_pause_to_growth`,
`transitions_pause_to_pause`, `transitions_pause_to_shrink`,
`transitions_shrink_to_growth`, `transitions_shrink_to_pause`,
`transitions_shrink_to_shrink` follow. Next are `caveats` and
`flags`, each a semicolon-joined list of codes. Comet percent time describes
the growth/slow-state split within observed comet lifetimes (§1), not all
microtubule phases.

New columns follow every existing column, preserving their positions:
`group` when groups were supplied, then `detector_method`, `threshold_snr`,
`threshold_snr_source`, `linking_distance_px`, `min_track_length_frames`,
`n_frames`, `frames_analysed`, `z_reduction`, `channel`, `fraction_of_field`,
`curation_n_operations`, `n_tracks_unreviewed`, `n_tracks_verified`,
`n_tracks_rejected`, `linking_distance_source`, `max_speed_um_min`. These are
also per-movie JSON fields. Threshold provenance is `measured`, `user` or
`default` (the tracking receipt's `suggested` and
`detector_default` become `measured` and `default`); absent provenance is null.
The linking gate is in pixels. `linking_distance_source` is `measured` for an
automatic nearest-neighbour gate (including a biological clamp), `default`
when the recorded automatic gate used a floor without measured displacements,
`user` for an explicit distance or speed limit, and null when unrecorded.
`max_speed_um_min` is the user speed limit when it set that gate, otherwise null.
`frames_analysed` names the original source
frames as `start:stop:step`, with an exclusive stop, or a JSON index list for
an irregular selection; `n_frames` counts analysed frames. `z_reduction` is a
zero-based plane index or `max`, `mean`, `middle`, or null when unrecorded.
`channel` is zero-based. `fraction_of_field` is the analysed region's fraction
of the image area, 1 for the full field, or null for an unrecorded region area.
The curation operation count comes from the curation receipt, zero for an
uncurated result. Review counts describe the tracks retained in the result,
including rejected proposals retained for review. Missing track statuses
count as unreviewed. Dropped proposals are absent from these counts.
For multiple movies, the terminal table reports measured thresholds and linking
distances as one line each, with the range rounded to two decimals and the movie
labels. Each line also labels any user, default or unknown values; the threshold
line asks the reader to inspect detection overlays. Only differences involving a
user-set threshold, distance or speed limit, the detector, or the minimum track
length receive a "differs" notice, one line per setting with movie labels.
Equal user speed limits remain equal across calibrations even when their pixel
distances differ. Missing values read `unknown`. Other selections and curation
counts do not produce setting-difference lines.

Trust comes only from `mtrack.trust.trust_for_result`. A `withheld` or
`not_measured` growth status nulls every growth statistic (including
`n_segments`) and dynamicity, omits that movie's raw-value column and excludes
its median from groups. Event estimates, percent time and transition counts
are null unless event trust is `usable` or `usable_with_caveats`. CSV nulls
are empty cells. `growth_rate_reason` and `event_rates_reason` are the first
blocking reason's code for that quantity, otherwise null; statuses always
remain visible. A malformed trust block keeps only its mapping entries. No trust sentence containing
a stored withheld number is copied into the table.

`PREFIX_growth_rates.csv` is a Prism/Excel Column table: movie labels followed
by ` (µm/min)` in its
header, then one raw growth rate per row, with shorter columns padded with
empty cells. It contains only reportable movies. `PREFIX_group_medians.csv`
has the same layout, with group names followed by ` (µm/min)` and one
reportable movie median per row. Neither file has an index, units row or
comments; the units appear in each column heading.
With no reportable movie `PREFIX_growth_rates.csv` is not written (an older
file of that name is left as it is), and the command says that no movie has a
usable growth rate. Text cells that start with `=`, `+`, `-`, `@`, a tab or a
carriage return gain a leading `'` in every CSV, as in the kymograph
measurements CSV, so a label cannot run as a spreadsheet formula; numbers and
the JSON are unchanged.

Each `groups` entry has `group`, `movie_labels` (contributing movies),
`medians_um_min`, `n` (movies used), `n_movies` (movies given to the group,
including those whose growth rate is withheld or not measured; the terminal
column reads `2 of 4`), `mean_um_min`, `sd_um_min`, `sem_um_min` and
`ci95_um_min` (two bounds or null), each statistic rounded to six decimals.
`PREFIX_group_stats.csv` flattens these to `group`, `n`, `n_movies`,
`mean_um_min`, `sd_um_min`, `sem_um_min`, `ci95_low_um_min`,
`ci95_high_um_min`. Mean is null for n = 0; sample SD, SEM and the interval
are null for n < 2. The interval is mean ±
Student's t(0.975, n − 1) × SEM, with SEM = SD / sqrt(n). Each movie counts
once, regardless of its number of segments. This assumes movies are the
independent sampling units; it does not establish biological replication.
No per-movie SEM or confidence interval is computed.

With groups, the document also has `replicates` (`source`: `given`,
`file_name_date` or null; `by_movie`: label to experiment, dates as
YYYY-MM-DD). With two or more groups it has `comparisons`, one per group after
the first, set against the first: `design` (`no_data`, `unknown`,
`one_replicate`, `confounded`, `too_few_replicates`, `paired`,
`independent`), `unit` (`movies` or `experiments`), `n_movies`,
`n_replicates`, `means_um_min`, `difference_um_min`, `difference_pct`,
`ci95_um_min` and `df` (Welch over movies, or paired or Welch t over
experiment means), `p_value` (only when the unit is experiments),
`experiment_means_um_min` and `experiments_left_out` when the unit is
experiments, `acquisition` (settings that differ between and within the two
groups, and `step_bias`, the expected frame-interval or pixel-size artefact),
`verdict`, and the words `headline`, `support`, `cautions` and `text`.
docs/SCIENCE.md §5.4 gives the statistics and why.

`--plot PATH` optionally writes a PNG or SVG, selected by filename extension.
Each group shows one dot per reportable movie at that movie's median growth
rate, with the mean and SEM across movie medians. `n` counts contributing
movies. A single movie has a mean marker without an SEM bar; an empty group
has `n = 0`. Withheld and unmeasured movies are listed below the axes by label,
group and status, and do not produce dots or enter the mean or SEM. Without
groups, all movies share `All movies`. The vertical axis gives µm/min and the
figure has no title. Matplotlib is imported only for plotting; if unavailable,
the command reports `Plotting requires matplotlib; install mtrack[dev].` on
one line and writes no outputs. No plotting dependency is required for tables.
The plot, CSVs and optional JSON participate in the same rollback transaction.

## 11. `mtrack.marks.v1` — viewer marks

A marks file keeps annotations beside a movie and its tracking result.
Use `mtrack.marks.load`, `save` and `validate` to work with the sidecar.

```json
{
  "schema": "mtrack.marks.v1",
  "movie": {"name": "cells.ome.tif"},
  "marks": [
    {"id": "m1", "kind": "point", "frame": 12, "time_s": 12.0,
     "points_yx": [[140.0, 233.0]], "track_ids": [57], "note": "Check this comet."},
    {"id": "m2", "kind": "line", "frame": null, "length_um": 1.0,
     "points_yx": [[8.0, 12.0], [11.0, 16.0]]}
  ]
}
```

`movie.name` is a file name. `movie.sha256` is optional and carries the
movie's 64-digit hex digest. `result_id` is optional and carries the result's
identity or its 12-digit digest prefix from a paste. Mark IDs are unique.
The viewer saves the normalized movie caption as `movie.name`, or
`tracking result` for an unnamed source. A normalized caption without a
movie checksum can substitute for the full filename when the full result
identity matches.
Each mark has a zero-based source `frame` or `null` for all frames. A mark on a
single frame may carry `time_s`, a finite number of seconds. Optional
`z_index` is the zero-based source plane. When absent, the mark follows
the tracking view. A line may carry
`length_um`, a finite positive length in µm. Omit these fields when the
corresponding calibration is unknown. Coordinates are finite source pixels in
`[y, x]` order. A point has one pair. A line has
at least two. An area adds `shape`, either `rectangle` (four axis-aligned
corners in boundary order) or `polygon` (at least three vertices). Optional
`track_ids` is a list of distinct track IDs. An optional `note` may include line
breaks. Its one-line form is limited to 2,000 UTF-16 code units, as in the viewer.

The clipboard uses one block per mark, with a blank line between blocks.
The first line is `mtrack mark ID · MOVIE`, with an optional
` · result HASH` using the first 12 hex digits of the result digest.
The second line starts with `all frames` or `frame F (Fiji F+1)`.
Add `, N s` when the mark carries `time_s`, then `, Fiji Z plane N` when it
carries `z_index` (Fiji counts from one). Then comes ` · ` and one of these shapes.

- `point x X, y Y px`
- `line x X, y Y to x X, y Y px (N px)`. Repeat ` to x X, y Y` for
  each extra vertex. The pixel length sums distances between consecutive
  printed vertices. Add `, N µm` inside the parentheses only when the mark carries
  `length_um`.
- `rectangle x X to X, y Y to Y px`. Use the smaller bound first on each axis.
  Equal whole-number bounds describe a single row or column of pixels.
- `polygon x X, y Y; x X, y Y; x X, y Y px`. Separate extra vertices with `; `.

Coordinates, lengths and seconds use one decimal place. The smallest displayed
calibrated length is 0.1 µm. The second line may end with ` · track ID` for
one track or ` · tracks ID, ID, ...` for several. The optional third line is
`note: TEXT`. In the movie caption and the note, the writer replaces
U+0000 through U+001F, U+007F, U+0085, U+2028 and U+2029 with spaces,
removes Unicode format characters, converts nonbreaking spaces to spaces,
and collapses and trims spaces. The movie caption also loses leading and
trailing dots and middle dots. Internal ` · ` separators become ` - `.
In a sidecar, the movie name and mark ID may not contain the listed control
characters. A mark ID may not contain Unicode format characters.
`mtrack.marks.parse_text` accepts LF or CRLF, nonbreaking spaces in place of
spaces, one Markdown quote level, and an enclosing code fence. It skips
surrounding chat prose. All blocks must explicitly agree on the movie name
and optional result prefix. The parser refuses control characters inside
header, shape and note lines. It also refuses format characters in header and
shape lines and removes them from notes. The note ends at its line ending.
A malformed block invalidates the paste.
The parser stores `time_s` and
`length_um` at the precision shown in the paste, and both survive a sidecar
save and reload.

`mt_marks` returns the validated document in structured content. Its text
names the saved marks file beside the resolved result, or in a managed run
folder when that location is unavailable. An existing marks file can be
reused when no result resolves. The saved copy is bound to the resolved result
and is ready to use as the marks file for Fiji export. The text lists
each mark's location, frame and any computed track list, quotes its note, and gives the inspection
tool and a single JSON line of arguments or redraw advice. A note is the
person's comment about the image. Pass a known `result_path` or `movie_path` when
the connector cannot resolve it. When the result comes from another run of the
same movie, the reply drops the old track IDs and routes using the supplied
result. A mismatch in movie name or available source identity is refused. A
discovered sibling movie must resolve within the sibling folder or a configured
`MTRACK_OUTPUT_ROOTS` directory.

When given a marks file, `mt_export_viewer` looks for matching
*NAME.result.json* and *NAME.viewer.json* files beside each other. It checks that
every mark fits the source image, from −0.5 through the last pixel centre plus
0.5 on each axis, and that its source frame is below the movie's frame count.
Marks from an earlier result are accepted when the movie checksums agree. The
page finds their tracks again from their shapes and frames.
In the live viewer, opening a different embedded marks document replaces the
visible marks, including when the incoming document is empty. The viewer
protects unsaved changes and preserves them on a refresh of the same document.

To import Fiji selections, pass an absolute `roi_file` (.roi or RoiSet.zip)
in place of `text` or `path`, together with `result_path` or `movie_path`.
Fiji positions become zero-based source frames, with position 0 applying to
all frames. A single stack position uses ImageJ's order: channel first,
then Z, then time. Per-point stack positions use the same order. Marks on a
different channel are skipped. Marks with a recorded Z position keep it in
the saved document and reply. A mark on a slice outside the tracking view
has no inspection call or growth rate. The viewer keeps that mark in the
Marks list. A mark uses
the source frame's timestamp when available, or the source frame interval.
Fiji marks require square source pixels. A Fiji file does not record its
movie: the reply says so and names the movie, size and frame count it placed
the marks on, and the saved marks file carries no movie checksum.

An integer-position, integer-size Fiji rectangle uses the centres of its
first and last included pixels. Other areas become polygons along the outside
edges of the pixels Fiji counts. For separate pieces, holes, or a polygon too
detailed for the inspection call, use `mt_regions(roi_file=...)` to count the
pixels directly. Lines use the same one-decimal coordinates in the mark and
in the kymograph call. A line that collapses or cannot be sampled at those
coordinates is skipped.
New marks use the Fiji selection's name when it is available, begins with an
ASCII letter and has at most 16 ASCII letters, digits, underscores or hyphens.
The viewer reserves names starting with m followed by digits. Otherwise the
import uses the next free name, such as fiji1 or fiji2, with a `Fiji: name` note.
The connector also avoids names from earlier Fiji imports for the same movie
caption during its session. A returned mtrack area keeps its exported name.
Tagged overlays are skipped. For an untagged *NAME_RoiSet.zip*, overlay names
are recognised only on entries with mtrack's original ZIP date and when the
adjacent *NAME_tracks.xml* identifies an mtrack export.
On a rectangle exported by mtrack, a track number is recovered only for the
same tracking result. The reply identifies skipped selections and reports
line widths that the marks format cannot store. When at least one selection
becomes a mark, it also includes one clipboard block for Marks > Clipboard > Paste marks.
Track numbers are filled in when you paste the marks into the viewer.

An all-frames point needs a frame for `mt_look`. With `track_id`, the PNG
follows the track on up to six frames, including the requested source frame.
Observed positions take priority over interpolated ones. The crops share a
window when it can hold the whole path within about three times the usual
crop width. Each crop labels the source frame and the saved position, including
interpolated positions. Drawings are clipped at the image edge.
`crop_frames` lists the source frames in PNG order. `frame`, `x` and `y`
describe the requested frame or, by default, the first crop. A track request
without a frame takes the median of its reportable growth segments.
The call from `mt_marks` also carries the
verified `result_id` when `mt_marks` found the result, and `mt_look` asks for a
fresh paste if the result has changed. Its crop and nearby track observations
use source frames and pixels, and rectangular source pixels are refused.
Growth rates come from reportable growth segments. The text describes each
as one track's fitted rate. The first line states when source verification was unavailable
because the result carries no checksum. A line feeds `mt_kymograph` with the
known source calibration, channel, plane and recorded marker. A named mark
opens as an accepted line. Its `calibration_result_path`
verifies the supplied calibration values against the result and preserves their
per-axis provenance. An area feeds `mt_regions`, which compares across all
tracked frames and reports the drawing frame separately. The rectangle call
uses a pixel-edge outline to include every pixel centre on its boundary.
`mt_kymograph` and `mt_regions` have no marks result-identity recheck.
