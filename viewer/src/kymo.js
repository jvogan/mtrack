// Per-track coordinate projection: signed principal-axis position versus time,
// with the fitted growth / pause / shrink segments drawn on top.
//
// The y axis is the signed projection onto the track's principal axis, not the
// cumulative path length — that is what makes a shrinkage event read as a
// downward slope instead of continuing to climb.

import { clamp, fmt, isNum } from './util.js';
import { beginPlot, drawFrame, label, theme } from './chart.js';
import { segmentColor, withAlpha } from './colors.js';

const HEIGHT = 232;
const RIBBON = 8;

export function createKymograph(canvas, model, onSeek) {
  let track = null;
  let frame = 0;
  let lastPlot = null;

  function layout() {
    const cssW = Math.max(160, canvas.parentElement.clientWidth || 320);
    return { cssW, cssH: HEIGHT };
  }

  function render() {
    const { cssW, cssH } = layout();
    lastPlot = null;
    if (!track) {
      const p = beginPlot(canvas, { cssW, cssH, x0: 0, x1: 1, y0: 0, y1: 1 });
      const t = theme();
      p.ctx.fillStyle = t.mute;
      p.ctx.font = t.note;
      p.ctx.textAlign = 'center';
      p.ctx.textBaseline = 'middle';
      p.ctx.fillText('Select a track to see its coordinate projection', cssW / 2, cssH / 2);
      return;
    }

    const dt = model.calib.timeStep;
    const n = track.n;
    const tStart = track.frames[0] * dt;
    const tEnd = track.frames[n - 1] * dt;
    let dMin = Infinity;
    let dMax = -Infinity;
    for (let i = 0; i < n; i++) {
      if (track.proj[i] < dMin) dMin = track.proj[i];
      if (track.proj[i] > dMax) dMax = track.proj[i];
    }
    if (!(dMax > dMin)) { dMax = dMin + 0.2; }
    const padY = (dMax - dMin) * 0.12;

    const p = beginPlot(canvas, {
      cssW,
      cssH,
      x0: tStart,
      x1: tEnd > tStart ? tEnd : tStart + dt,
      y0: dMin - padY,
      y1: dMax + padY,
      pad: { l: 56, r: 12, t: 8 + RIBBON + 6, b: 42 },
    });
    lastPlot = p;
    drawFrame(p, {
      xLabel: model.calib.hasTemporal ? 't (s)' : 'frame',
      yLabel: 'distance (' + model.calib.distanceUnit + ')',
      xTicks: Math.max(3, Math.round(p.plotW / 72)),
      yTicks: 4,
    });
    const t = theme();

    // Segment ribbon: always visible, even for segments too short to label.
    for (const s of track.segments) {
      const xa = p.X(s.startFrame * dt);
      const xb = p.X(s.endFrame * dt);
      p.ctx.fillStyle = withAlpha(segmentColor(s.backward ? 'shrink' : s.kind), 0.85);
      p.ctx.fillRect(xa, 8, Math.max(1.5, xb - xa), RIBBON);
    }

    // Current-frame marker.
    if (frame >= track.frames[0] && frame <= track.frames[n - 1]) {
      const x = p.X(frame * dt);
      p.ctx.strokeStyle = withAlpha(t.sel, 0.6);
      p.ctx.lineWidth = 1;
      p.ctx.beginPath();
      p.ctx.moveTo(x + 0.5, p.pad.t);
      p.ctx.lineTo(x + 0.5, p.pad.t + p.plotH);
      p.ctx.stroke();
    }

    // The trace.
    p.ctx.strokeStyle = withAlpha(t.text, 0.55);
    p.ctx.lineWidth = 1.2;
    p.ctx.beginPath();
    for (let i = 0; i < n; i++) {
      const x = p.X(track.frames[i] * dt);
      const y = p.Y(track.proj[i]);
      if (i === 0) p.ctx.moveTo(x, y); else p.ctx.lineTo(x, y);
    }
    p.ctx.stroke();

    const showDots = p.plotW / Math.max(1, n) > 3.2;
    if (showDots) {
      for (let i = 0; i < n; i++) {
        const x = p.X(track.frames[i] * dt);
        const y = p.Y(track.proj[i]);
        p.ctx.beginPath();
        p.ctx.arc(x, y, 1.9, 0, Math.PI * 2);
        if (track.gaps[i]) {
          p.ctx.strokeStyle = withAlpha(t.dim, 0.9);
          p.ctx.lineWidth = 1;
          p.ctx.stroke();
        } else {
          p.ctx.fillStyle = withAlpha(t.text, 0.8);
          p.ctx.fill();
        }
      }
    }

    // Fitted segment slopes are reported by the analysis in µm/min. They are
    // not a unit-free decoration: drawing one against px or frame axes would
    // visually bless an assumed calibration. Keep the categorical ribbon above
    // (growth/pause/shrink is still useful), but withhold physical slope lines
    // and rate labels unless both axes are calibrated.
    // With no recorded marker mode, a backward fitted phase cannot be called a
    // shrinkage measurement. Growth remains marker-independent; withhold the
    // other fitted-rate lines while retaining the operational ribbon above.
    const fittedSegments = model.calib.physical
      ? track.segments.filter((segment) =>
        model.cometMode !== null || segment.kind === 'growth')
      : [];
    for (const s of fittedSegments) {
      const slope = segmentSlopeForDisplay(s, model.calib);
      if (!isNum(slope)) continue;
      const t0 = s.startFrame * dt;
      const residuals = [];
      for (let i = 0; i < n; i++) {
        const f = track.frames[i];
        if (f < s.startFrame || f > s.endFrame) continue;
        residuals.push(track.proj[i] - slope * (f * dt - t0));
      }
      if (!residuals.length) continue;
      residuals.sort((a, b) => a - b);
      const c = residuals[residuals.length >> 1];
      const xa = p.X(t0);
      const xb = p.X(s.endFrame * dt);
      const ya = p.Y(c);
      const yb = p.Y(c + slope * (s.endFrame * dt - t0));
      const color = segmentColor(s.backward ? 'shrink' : s.kind);
      p.ctx.strokeStyle = color;
      p.ctx.lineWidth = 2;
      p.ctx.setLineDash(s.kind === 'pause' ? [4, 3] : []);
      p.ctx.beginPath();
      p.ctx.moveTo(xa, ya);
      p.ctx.lineTo(xb, yb);
      p.ctx.stroke();
      p.ctx.setLineDash([]);

      if (xb - xa > 34) {
        const rate = isNum(s.speedUmMin) ? s.speedUmMin : slope * 60;
        const sign = s.kind === 'shrink' || (s.kind === 'pause' && s.backward)
          ? '−'
          : s.kind === 'growth' ? '+' : '';
        label(
          p,
          sign + fmt(Math.abs(rate), 1),
          (xa + xb) / 2,
          (ya + yb) / 2 - 11,
          color,
          'center'
        );
      }
    }

    // Overall slope of the whole track, as a reference line.
    const slopeAll = leastSquaresSlope(track, dt);
    if (isNum(slopeAll)) {
      p.ctx.strokeStyle = withAlpha(t.dim, 0.4);
      p.ctx.lineWidth = 1;
      p.ctx.setLineDash([2, 3]);
      const c = track.proj[0];
      p.ctx.beginPath();
      p.ctx.moveTo(p.X(tStart), p.Y(c));
      p.ctx.lineTo(p.X(tEnd), p.Y(c + slopeAll * (tEnd - tStart)));
      p.ctx.stroke();
      p.ctx.setLineDash([]);
      label(
        p,
        'net ' + fmt(slopeAll * model.calib.speedTimeMultiplier, 1) +
          ' ' + model.calib.speedUnit,
        p.pad.l + 4,
        p.pad.t + 9,
        t.mute,
        'left'
      );
    }
  }

  function onPointer(ev) {
    if (!track || !lastPlot) return;
    const rect = canvas.getBoundingClientRect();
    const scale = rect.width ? lastPlot.cssW / rect.width : 1;
    const tv = lastPlot.invX((ev.clientX - rect.left) * scale);
    const f = clamp(Math.round(tv / model.calib.timeStep), 0, model.nFrames - 1);
    onSeek(f);
  }

  canvas.addEventListener('pointerdown', onPointer);
  canvas.addEventListener('pointermove', (ev) => {
    if (ev.buttons === 1) onPointer(ev);
  });

  return {
    setTrack(tr) { track = tr; render(); },
    setFrame(f) {
      if (f === frame) return;
      frame = f;
      if (track) render();
    },
    render,
  };
}

/** Reported physical rate → µm/s along the projection axis, signed by kind. */
export function segmentSlopeForDisplay(seg, calib) {
  if (!calib || !calib.physical) return NaN;
  if (!isNum(seg.speedUmMin)) return NaN;
  const mag = Math.abs(seg.speedUmMin) / 60;
  if (seg.kind === 'shrink') return -mag;
  if (seg.kind === 'pause') return seg.backward ? -mag : 0;
  return mag;
}

function leastSquaresSlope(track, dt) {
  const n = track.n;
  if (n < 3) return NaN;
  let sx = 0;
  let sy = 0;
  for (let i = 0; i < n; i++) { sx += track.frames[i] * dt; sy += track.proj[i]; }
  const mx = sx / n;
  const my = sy / n;
  let sxy = 0;
  let sxx = 0;
  for (let i = 0; i < n; i++) {
    const dx = track.frames[i] * dt - mx;
    sxy += dx * (track.proj[i] - my);
    sxx += dx * dx;
  }
  return sxx > 1e-9 ? sxy / sxx : NaN;
}
