// The stage: the movie canvas, the overlay canvas above it, and every pointer
// interaction (wheel zoom about the cursor, drag pan, click-to-select).

import { clamp, dprOf, el, clear, fitCanvas, fmt, fmtInt, fmtSig } from './util.js';
import { createView } from './view.js';
import { createOverlay, createMarksLayer, directionCounts, colorKeyHeading } from './overlay.js';
import { rectangleCorners, driftShiftAt, snapMarkPoint } from './marks.js';
import { areaContains, cometAreaCounts, cometAreaText, endingRateUnit } from './events.js';
import { quantityShown, shownRateBlock } from './result.js';
import { frameTile } from './model.js';
import { rampGradient, segmentColor, SEGMENT_ORDER, NO_SEGMENT_COLOR, DISTINGUISHABLE_TRACK_COLORS, DIRECTION_COLORS, compassGradient } from './colors.js';

/**
 * Where a snap patch sits in the sprite sheet, and what one of its cells is
 * worth in source pixels.
 *
 * Pure geometry, and exported so it can be checked without a canvas: these
 * numbers decide the source coordinate a curated ground-truth point is recorded
 * at, and they are wrong on one axis if either scale is. Returns null when the
 * window would run off the frame — the caller must not snap rather than
 * fabricate a coordinate.
 */
export function patchGeometry(view, movie, loc, ySrc, xSrc, radiusSrc) {
  const stepX = 1 / view.scaleX;
  const stepY = 1 / view.scaleY;
  const radiusTileX = Math.max(1, Math.round(radiusSrc * view.scaleX));
  const radiusTileY = Math.max(1, Math.round(radiusSrc * view.scaleY));
  // Source coordinates name pixel centres (view.js). Source pixel c covers
  // [c - 0.5, c + 0.5), so the tile pixel holding it is floor((c + 0.5) * s),
  // and tile pixel j's centre is source coordinate (j + 0.5) / s - 0.5. At
  // s = 1 both reduce to the integer itself.
  const cx = Math.floor((xSrc + 0.5) * view.scaleX);
  const cy = Math.floor((ySrc + 0.5) * view.scaleY);
  if (cx - radiusTileX < 0 || cy - radiusTileY < 0 ||
      cx + radiusTileX >= movie.tileW || cy + radiusTileY >= movie.tileH) {
    return null;
  }
  return {
    w: radiusTileX * 2 + 1,
    h: radiusTileY * 2 + 1,
    stepX,
    stepY,
    sx: loc.sx + cx - radiusTileX,
    sy: loc.sy + cy - radiusTileY,
    originY: (cy - radiusTileY + 0.5) * stepY - 0.5,
    originX: (cx - radiusTileX + 0.5) * stepX - 0.5,
  };
}

/**
 * The caveat ring's key, as a reader sees it: the name of what the ring marks
 * and a count. The ring marks a track whose path zigzags. The tooltip
 * (`caveatKeyTitle`) says what follows from it.
 * Exported so a check can count the tracks the words are true of against the
 * number printed beside them.
 */
/** The shortest track the linker kept, in frames, or null when unknown. */
function shortLivedMinFrames(model) {
  const fromSummary = model.summary ? model.summary.min_track_length_frames : null;
  const link = model.params && model.params.link ? model.params.link : null;
  return typeof fromSummary === 'number' ? fromSummary
    : link && typeof link.min_track_length_frames === 'number' ? link.min_track_length_frames : null;
}

/** One name for the faint-ring layer, on its toolbar switch and in its key. */
export function shortLivedName(model) {
  const minLen = shortLivedMinFrames(model);
  return typeof minLen === 'number' && minLen > 1 ? '<' + minLen + ' frames' : 'Too brief';
}

export function caveatKeyText(n) {
  return 'Zigzag\u00a0·\u00a0' + n;
}

/**
 * What a zigzag ring means for the numbers. The track's path speed (path
 * length over time) is left out of the path-speed median, and only that: its
 * fitted growth segments still enter the growth rate (QC's
 * ``growth_without_flagged_tracks`` measures how far they move it), so the
 * words must not say the speed is excluded as a whole. A file without a
 * path-speed report names the tracks but keeps their path speeds in the
 * viewer's median: there the path speed is "unreliable".
 */
export function caveatKeyTitle(excludedFromMedian = true) {
  return excludedFromMedian
    ? 'Path zigzags: its path speed is left out of the path-speed median. Its growth segments still count.'
    : 'Path zigzags: its path speed is unreliable and stays in the path-speed median.';
}

/** The count beside that key: the shown tracks the overlay rings, which skips
 *  edited tracks (their geometry has no QC assessment). */
export function caveatKeyCount(model, shown) {
  const excluded = model.pathSpeedReport
    ? model.pathSpeedReport.excludedIds
    : model.pathSpeedUnreliable;
  let n = 0;
  if (excluded && excluded.size) {
    for (const t of shown) if (!t.edited && excluded.has(t.id)) n++;
  }
  return n;
}

export function createStage(root, model, hooks) {
  const movie = model.movie;

  const imgCanvas = el('canvas', { class: 'image' });
  const ovCanvas = el('canvas', { class: 'overlay' });
  // What a person draws (marks.js): committed marks and the shape being drawn,
  // above the tracks, on a canvas of its own so a drag redraws nothing else.
  const mkCanvas = el('canvas', { class: 'marks' });
  // With a host outside the image (the app's strip under the movie) the key is
  // readable text there; floating on the image it stays decorative, because the
  // same facts are in the table and the Summary tab.
  const legendHost = hooks && hooks.legendHost ? hooks.legendHost : null;
  // The panel keeps the colour key on the image and puts the keys for marks
  // (rings, events, lines, region) beside their switches in Layers.
  const layerKeyHost = hooks && hooks.layerKeyHost ? hooks.layerKeyHost : null;
  const legend = legendHost
    ? el('div', { class: 'legend in-strip' })
    : el('div', { class: 'legend', 'aria-hidden': 'true' });
  const note = el('div', { class: 'stage-note' });
  const msg = el('div', { class: 'overlay-msg' });
  // "Track 42" beside the pointer when it rests on a comet, so a reader can
  // name a track without turning every ID label on.
  const hoverLabel = el('div', { class: 'hover-id', 'aria-hidden': 'true', hidden: true });

  root.appendChild(imgCanvas);
  root.appendChild(ovCanvas);
  root.appendChild(mkCanvas);
  if (legendHost) legendHost.appendChild(legend);
  else root.appendChild(legend);
  root.appendChild(note);
  root.appendChild(msg);
  root.appendChild(hoverLabel);
  root.tabIndex = 0;
  root.setAttribute('role', 'application');
  root.setAttribute('aria-label', 'Movie with tracking overlay. Drag to pan, scroll to zoom, click a track to select it.');

  const imgCtx = imgCanvas.getContext('2d', { alpha: false });
  const view = createView(model);
  // The drawn geometry, read back off the view so there is exactly one source
  // of it. The two source → image scales differ whenever the encoder rounded
  // the tile dimensions apart, which is every movie that is not square.
  const { imageW, imageH, scaleX, scaleY } = view;
  const overlay = createOverlay(ovCanvas, model, view);
  const marks = createMarksLayer(mkCanvas, model, view);

  /* Display contrast: black point, white point and invert over the sheets'
   * 8-bit levels. It changes the drawn movie only. Snapping and the pixel
   * readout read the sheets themselves, and `snapshot` draws the recorded
   * display, so nothing measured, exported or saved sees it. `lut` is null
   * while the display is the recorded one. */
  const display = { lo: 0, hi: 255, invert: false };
  let lut = null;
  let lutCanvas = null;
  let lutCtx = null;
  let lutKey = '';
  let recordedOnly = false;

  let bitmaps = null;
  let frame = 0;
  let dirty = true;
  let rafPending = 0;
  let bgColor = '';
  let disposed = false;
  let dprMedia = null;

  /** `corner` is for a standing note shown alongside the tracks; without it the
   *  message is centred, which is right only when nothing else is on the stage. */
  function setMessage(text, progress, corner) {
    clear(msg);
    if (!text) { msg.style.display = 'none'; return; }
    msg.style.display = 'flex';
    msg.classList.toggle('corner', corner === true);
    msg.appendChild(el('div', { text }));
    if (progress !== undefined) {
      const bar = el('div', { class: 'progress' }, [el('i')]);
      bar.firstChild.style.width = clamp(progress, 0, 1) * 100 + '%';
      msg.appendChild(bar);
    }
  }

  /*
   * On resize, refit an untouched viewport to the new dimensions. If the user has panned,
   * zoomed or centred on a track, preserve that framing and clamp its offset.
   */
  let fitted = false;
  let zoomVersion = 0;

  function refit() {
    view.fit();
    fitted = true;
  }

  function resize(restoreFit = false) {
    const rect = root.getBoundingClientRect();
    const w = Math.max(1, rect.width);
    const h = Math.max(1, rect.height);
    const first = view.cssW <= 1;
    view.cssW = w;
    view.cssH = h;
    fitCanvas(imgCanvas, w, h);
    fitCanvas(ovCanvas, w, h);
    fitCanvas(mkCanvas, w, h);
    if (first || fitted || restoreFit) refit();
    else view.clampPan();
    dirty = true;
    schedule();
  }

  function zoomAt(x, y, factor) {
    view.zoomAt(x, y, factor);
    view.clampPan();
    fitted = false;
    zoomVersion++;
    invalidate();
  }

  // A ResizeObserver reports CSS-box changes, not a window moving between
  // displays with different device pixel ratios. Re-arm a resolution query
  // after every transition: the old query only tells us that its old DPR no
  // longer matches. Without this, a paused viewer stayed backed at 1× on a
  // Retina display until some unrelated layout change happened.
  function armDprWatch() {
    if (disposed || !globalThis.matchMedia) return;
    if (dprMedia?.removeEventListener) {
      dprMedia.removeEventListener('change', onDprChange);
    }
    dprMedia = globalThis.matchMedia(
      '(resolution: ' + (globalThis.devicePixelRatio || 1) + 'dppx)',
    );
    dprMedia.addEventListener?.('change', onDprChange);
  }

  function onDprChange() {
    if (disposed) return;
    resize();
    armDprWatch();
  }

  function drawImage() {
    const dpr = dprOf();
    if (!bgColor) {
      const computed = getComputedStyle(root).backgroundColor;
      bgColor = computed && computed !== 'rgba(0, 0, 0, 0)' ? computed : '#090a0c';
    }
    imgCtx.setTransform(1, 0, 0, 1, 0, 0);
    imgCtx.fillStyle = bgColor;
    imgCtx.fillRect(0, 0, imgCanvas.width, imgCanvas.height);

    const s = view.scale;
    const dw = imageW * s;
    const dh = imageH * s;

    if (!bitmaps) {
      // Tracks-only mode: draw the field of view so coordinates read honestly.
      imgCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
      imgCtx.strokeStyle = 'rgba(120,132,148,0.35)';
      imgCtx.lineWidth = 1;
      imgCtx.strokeRect(view.tx, view.ty, dw, dh);
      imgCtx.fillStyle = 'rgba(255,255,255,0.012)';
      imgCtx.fillRect(view.tx, view.ty, dw, dh);
      const stepSourcePx = model.calib.hasSpatial
        ? 5 / model.calib.pixelSizeUm
        : 50;
      // The grid states a distance, so its spacing follows the axis it is
      // measured along — one step for both would be a lie on whichever axis it
      // did not come from.
      const stepPxX = stepSourcePx * view.pxPerSourceX;
      const stepPxY = stepSourcePx * view.pxPerSourceY;
      if (stepPxX > 14 && stepPxX < 400 && stepPxY > 14 && stepPxY < 400) {
        imgCtx.strokeStyle = 'rgba(120,132,148,0.09)';
        imgCtx.beginPath();
        for (let x = view.tx; x <= view.tx + dw + 0.5; x += stepPxX) {
          imgCtx.moveTo(x, view.ty); imgCtx.lineTo(x, view.ty + dh);
        }
        for (let y = view.ty; y <= view.ty + dh + 0.5; y += stepPxY) {
          imgCtx.moveTo(view.tx, y); imgCtx.lineTo(view.tx + dw, y);
        }
        imgCtx.stroke();
      }
      return;
    }

    const loc = frameTile(movie, frame);
    const bmp = bitmaps[loc.sheet];
    if (!bmp) return;
    imgCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    imgCtx.imageSmoothingEnabled = s < 1.6;
    imgCtx.imageSmoothingQuality = 'high';
    // Clamp the source rect to the bitmap: the last sheet is cropped to the
    // rows it actually needs.
    const sw = Math.min(movie.tileW, bmp.width - loc.sx);
    const sh = Math.min(movie.tileH, bmp.height - loc.sy);
    if (sw <= 0 || sh <= 0) return;
    const drawW = dw * (sw / movie.tileW);
    const drawH = dh * (sh / movie.tileH);
    const mapped = lut && !recordedOnly ? remapTile(bmp, loc, sw, sh) : null;
    if (mapped) imgCtx.drawImage(mapped, 0, 0, sw, sh, view.tx, view.ty, drawW, drawH);
    else imgCtx.drawImage(bmp, loc.sx, loc.sy, sw, sh, view.tx, view.ty, drawW, drawH);
  }

  /** The current tile through the display table, at tile resolution, so the
   *  per-pixel work is the tile's size and not the screen's. Cached until the
   *  frame or the table changes. Null when the canvas refuses its pixels; the
   *  recorded display is then drawn instead. */
  function remapTile(bmp, loc, sw, sh) {
    const key = frame + '|' + display.lo + '|' + display.hi + '|' + display.invert;
    if (!lutCanvas) {
      lutCanvas = el('canvas');
      lutCtx = lutCanvas.getContext('2d', { willReadFrequently: true });
    }
    if (!lutCtx) return null;
    if (key === lutKey && lutCanvas.width === sw && lutCanvas.height === sh) return lutCanvas;
    if (lutCanvas.width !== sw || lutCanvas.height !== sh) {
      lutCanvas.width = sw;
      lutCanvas.height = sh;
    }
    try {
      lutCtx.clearRect(0, 0, sw, sh);
      lutCtx.drawImage(bmp, loc.sx, loc.sy, sw, sh, 0, 0, sw, sh);
      const image = lutCtx.getImageData(0, 0, sw, sh);
      const d = image.data;
      for (let i = 0; i < d.length; i += 4) {
        d[i] = lut[d[i]];
        d[i + 1] = lut[d[i + 1]];
        d[i + 2] = lut[d[i + 2]];
      }
      lutCtx.putImageData(image, 0, 0);
    } catch (err) {
      lutKey = '';
      return null;
    }
    lutKey = key;
    return lutCanvas;
  }

  function setDisplay(next) {
    const lo = clamp(Math.round(Number(next.lo)), 0, 254);
    const hi = clamp(Math.round(Number(next.hi)), lo + 1, 255);
    display.lo = lo;
    display.hi = hi;
    display.invert = next.invert === true;
    if (lo === 0 && hi === 255 && !display.invert) {
      lut = null;
    } else {
      lut = new Uint8ClampedArray(256);
      for (let v = 0; v < 256; v++) {
        const out = clamp((v - lo) * 255 / (hi - lo), 0, 255);
        lut[v] = display.invert ? 255 - out : out;
      }
    }
    lutKey = '';
    invalidate();
  }

  /** The sheet's level (0-255) under a source point at frame `f`, or null.
   *  Read from the decoded sheet, like `readPatch`, so the display contrast
   *  never reaches it. */
  let levelCanvas = null;
  let levelCtx = null;
  function readLevel(f, ySrc, xSrc) {
    if (!bitmaps || !movie) return null;
    const loc = frameTile(movie, f);
    const bmp = bitmaps[loc.sheet];
    if (!bmp) return null;
    // Pixel-centre coordinates (view.js): source pixel c covers [c - 0.5, c + 0.5).
    const tx = Math.floor((xSrc + 0.5) * view.scaleX);
    const ty = Math.floor((ySrc + 0.5) * view.scaleY);
    if (tx < 0 || ty < 0 || tx >= movie.tileW || ty >= movie.tileH) return null;
    const sx = loc.sx + tx;
    const sy = loc.sy + ty;
    if (sx >= bmp.width || sy >= bmp.height) return null;
    if (!levelCanvas) {
      levelCanvas = el('canvas');
      levelCanvas.width = 1;
      levelCanvas.height = 1;
      levelCtx = levelCanvas.getContext('2d', { willReadFrequently: true });
    }
    if (!levelCtx) return null;
    try {
      levelCtx.clearRect(0, 0, 1, 1);
      levelCtx.drawImage(bmp, sx, sy, 1, 1, 0, 0, 1, 1);
      const d = levelCtx.getImageData(0, 0, 1, 1).data;
      return Math.round(0.299 * d[0] + 0.587 * d[1] + 0.114 * d[2]);
    } catch (err) {
      return null;
    }
  }

  /* The pointer's source pixel and its level, for the app's status line. */
  let pixelAt = null;
  let pixelFrame = 0;
  function reportPixel() {
    pixelFrame = 0;
    if (!hooks || typeof hooks.onPixel !== 'function') return;
    if (!pixelAt || disposed) { hooks.onPixel(null); return; }
    // The pixel whose square the pointer is over, so the readout names the
    // same pixel a mark at its integer coordinate is drawn on.
    const y = view.pixelY(pixelAt.y);
    const x = view.pixelX(pixelAt.x);
    if (y < 0 || x < 0 || y >= model.height || x >= model.width) { hooks.onPixel(null); return; }
    hooks.onPixel({ y, x, level: readLevel(frame, view.uy(pixelAt.y), view.ux(pixelAt.x)) });
  }

  function renderNow() {
    drawImage();
    overlay.state.frame = frame;
    overlay.draw();
    marks.state.frame = frame;
    marks.draw();
    updateNote();
    updateShortLived();
    positionLegend();
    // A new frame or a zoom changes the pixel under a still pointer.
    if (pixelAt) reportPixel();
    dirty = false;
    notifyRender();
  }

  /* The marks layer alone, once per display frame at most: what a drag, a
   * new mark or an edited mark redraws. The movie, the tracks and the pixel
   * readout are left as they are. */
  let marksFrame = 0;
  const renderListeners = new Set();
  function notifyRender() {
    for (const fn of renderListeners) fn();
  }
  function scheduleMarks() {
    if (marksFrame || disposed) return;
    marksFrame = requestAnimationFrame(() => {
      marksFrame = 0;
      if (disposed) return;
      marks.draw();
      notifyRender();
    });
  }

  /** Tuck the legend into the drawn image's top-right corner.
   *
   *  Same reason as the scale bar: it is a key for marks drawn on the image, so
   *  it belongs on the image. Pinned to the stage's corner it drifted away from
   *  the movie whenever the stage was wider than the drawing — which the side
   *  panel's collapse button does deliberately. Expressed as insets so the
   *  legend's own width never has to be measured. */
  function positionLegend() {
    if (legendHost) {
      // The panel pins its key to the drawn image's bottom-left corner.
      const rect = view.imgRect;
      if (rect.visible && hooks && typeof hooks.onImageRect === 'function') hooks.onImageRect(rect, view.cssW, view.cssH);
      return;
    }
    const rect = view.imgRect;
    if (!rect.visible) return;
    legend.style.right = Math.max(0, view.cssW - rect.x1) + 10 + 'px';
    legend.style.top = rect.y0 + 10 + 'px';
  }

  function schedule() {
    if (rafPending || disposed) return;
    rafPending = requestAnimationFrame(() => {
      rafPending = 0;
      if (dirty && !disposed) renderNow();
    });
  }

  function releaseBitmaps() {
    if (!bitmaps) return;
    // ImageBitmaps hold decoded frames — tens to hundreds of MB for a real
    // movie — and are not reclaimed by GC alone. The MCP App swaps bundles in
    // place, so failing to close these would grow the tab's memory by the size
    // of a whole movie on every tool result.
    for (const bmp of bitmaps) {
      if (bmp && typeof bmp.close === 'function') bmp.close();
    }
    bitmaps = null;
  }

  function invalidate() {
    dirty = true;
    schedule();
  }

  function updateNote() {
    // One number, so it has to be one axis: x, the axis the scale bar measures
    // along, so the two readings a reader can compare agree with each other.
    // The axes differ by at most half a tile pixel out of the source's width,
    // which is well under this display's two decimals.
    const zoom = view.pxPerSourceX;
    note.textContent = (zoom >= 1 ? zoom.toFixed(zoom < 10 ? 2 : 1) : zoom.toFixed(2)) + '× · ' +
      model.width + ' × ' + model.height + ' px';
    if (hooks && typeof hooks.onZoom === 'function') hooks.onZoom(zoom);
    note.classList.toggle('has-det', !!(overlay.state.showDetections && model.detections));
    detectionCountEl = null;
    if (overlay.state.showDetections && model.detections) {
      note.appendChild(document.createTextNode(' · '));
      note.appendChild(el('span', { class: 'sw det', 'aria-hidden': 'true' }));
      detectionCountEl = el('span', { class: 'det-count', text: detectionCountText() });
      note.appendChild(detectionCountEl);
    }
  }

  /**
   * The key for the dashed halo on raw path speeds excluded from QC's qualified
   * aggregate.
   *
   * Shown in every colour mode, including "Track ID" where there is otherwise
   * no legend at all: an unexplained mark on a third of the comets is worse
   * than no mark. Absent when the bundle names no such tracks, so a clean
   * result keeps the appearance it always had.
   */
  /** The tracks the overlay draws: all of them, or the "Only marked" set plus
   *  the selected track, which is never hidden. The legend counts these, so it
   *  cannot say 109 while three are on screen. */
  function shownTracks() {
    const visible = overlay.state.visibleIds;
    if (!visible) return model.tracks;
    const selected = overlay.state.selectedId;
    return model.tracks.filter((t) => visible.has(t.id) || t.id === selected);
  }

  /* The zigzag key is also its layer's switch (off by default), kept between
   * renders so focus and state hold. */
  const caveatText = el('span');
  const caveatBtn = el('button', {
    class: 'btn tog legend-tog caveat-tog', type: 'button', 'aria-pressed': 'false',
  }, [el('span', { class: 'txt' }, [el('span', { class: 'sw ring caveat', 'aria-hidden': 'true' }), caveatText])]);
  caveatBtn.addEventListener('click', () => {
    overlay.state.showCaveats = !overlay.state.showCaveats;
    renderLegend();
    invalidate();
  });
  const caveatRow = el('div', { class: 'row zig-row' }, [caveatBtn]);
  function caveatKey(shown) {
    const n = caveatKeyCount(model, shown);
    if (!n) return null;
    caveatBtn.title = caveatKeyTitle(Boolean(model.pathSpeedReport));
    caveatBtn.setAttribute('aria-pressed', overlay.state.showCaveats ? 'true' : 'false');
    // Non-breaking spaces keep "excluded · n" in one piece: the count wrapped
    // alone onto a second line as a bare "1" in every narrow layout.
    caveatText.textContent = caveatKeyText(n);
    return caveatRow;
  }

  /**
   * What "Track ID" colouring cannot do.
   *
   * The palette gives about ten colours a reader can actually tell apart — 27
   * before the value repeats exactly, but pairs become confusable well before
   * that, and `viewer/palette-check.mjs` measures where. Past it, two unrelated
   * tracks carry the same mark, and a shared colour reads as a shared identity.
   * Said for the same reason the caveat ring is: an unexplained repeat is worse
   * than a stated limit, and the reader has a way out — the IDs toggle.
   */
  function reuseKey(shown) {
    const n = shown.length;
    const total = model.tracks.length;
    const filtered = n !== total;
    if (n <= DISTINGUISHABLE_TRACK_COLORS) {
      return filtered
        ? el('div', { class: 'row' }, [el('span', { text: 'Showing ' + n + ' of ' + total + ' tracks.' })])
        : null;
    }
    return el('div', { class: 'row caveat-row' }, [
      el('span', {
        text: (filtered ? 'Showing ' + n + ' of ' + total + ' tracks · c' : 'C') + 'olours repeat: use IDs.',
        title: 'About ' + DISTINGUISHABLE_TRACK_COLORS + ' colours are distinguishable.',
      }),
    ]);
  }

  /** "131 detections in this frame", on the movie's corner plate while the
   *  Detections layer is on, so turning the layer on reflows nothing. The
   *  count follows the frame (`setFrame`). */
  let detectionCountEl = null;
  function detectionCountText() {
    const list = model.detections ? model.detections.byFrame.get(frame) : null;
    const n = list ? list.length : 0;
    return fmtInt(n) + (n === 1 ? ' detection' : ' detections') + ' in this frame';
  }

  /* The analysis region's key is also its layer's switch: the dashed swatch
   * beside the words, kept between renders so focus and state hold. */
  const regionText = el('span');
  const regionBtn = el('button', {
    class: 'btn tog legend-tog region-tog', type: 'button', 'aria-pressed': 'true',
    title: 'Show the outline of the analysis region',
  }, [el('span', { class: 'txt' }, [el('span', { class: 'sw region', 'aria-hidden': 'true' }), regionText])]);
  regionBtn.addEventListener('click', () => {
    overlay.state.showRegion = !overlay.state.showRegion;
    renderLegend();
    invalidate();
  });
  const regionRow = el('div', { class: 'row region-row' }, [regionBtn]);
  function regionKey() {
    const region = model.analysisRegion;
    if (!region || !region.polygons) return null;
    const share = region.fractionOfField === null
      ? ''
      : ' · ' + fmtSig(region.fractionOfField * 100, 2) + '% of field';
    regionBtn.setAttribute('aria-pressed', overlay.state.showRegion ? 'true' : 'false');
    regionText.textContent = 'Analysis region' + share;
    return regionRow;
  }

  /* The faint-ring key is also the layer's switch. One row, kept between
   * renders so its count can follow the frame without rebuilding the legend:
   * the number is the comets ringed on this frame. */
  const shortText = el('span');
  const shortBtn = el('button', {
    class: 'btn tog legend-tog short-tog', type: 'button', 'aria-pressed': 'true',
  }, [el('span', { class: 'txt' }, [el('span', { class: 'sw ring short', 'aria-hidden': 'true' }), shortText])]);
  shortBtn.addEventListener('click', () => {
    overlay.state.showShortLived = !overlay.state.showShortLived;
    renderLegend();
    invalidate();
  });
  const shortRow = el('div', { class: 'row short-row', 'data-short-lived': '' }, [shortBtn]);
  function shortLivedLabel() {
    const minLen = shortLivedMinFrames(model);
    const n = overlay.shortLivedCount();
    // The count and the rule are the key; the tooltip says what follows.
    const known = typeof minLen === 'number' && minLen > 1;
    shortBtn.title = (known
      ? 'Rings on comets seen in fewer than ' + minLen + ' frames: too brief to track or measure.'
      : 'Rings on comets seen too briefly to track or measure.') + ' The number counts this frame.';
    return shortLivedName(model) + '\u00a0·\u00a0' + fmtInt(n);
  }
  function shortKey() {
    if (!model.detections || !model.detections.count) return null;
    shortBtn.setAttribute('aria-pressed', overlay.state.showShortLived ? 'true' : 'false');
    shortText.textContent = shortLivedLabel();
    return shortRow;
  }
  function updateShortLived() {
    if (shortRow.isConnected) shortText.textContent = shortLivedLabel();
  }

  /* Tracks drawn thin and dashed because the growth rate is withheld for a
   * linking reason. Shown in every colour mode: the dash is on every track. */
  function linksKey() {
    if (!model.linksUnreliable) return null;
    return el('div', { class: 'row links-row has-sw' }, [
      el('span', { class: 'sw dash' }), el('span', { text: 'Links unreliable here' }),
    ]);
  }

  /* The events layer's key: the mark, the whole-movie count and rate (the
   * result's own: Python ships the rows only when they number what the rate
   * counts), and the same inside a drawn area, by the --roi rule. */
  // The key is also the layer's switch, kept between renders so focus and
  // state hold. The counts inside an area come from the picked Area mark
  // (tools.js sets `overlay.state.area`); the old "Area" button is gone.
  const eventsText = el('span', { class: 'txt' });
  const eventsBtn = el('button', {
    class: 'btn tog legend-tog events-tog', type: 'button', 'aria-pressed': 'true',
  }, [eventsText]);
  eventsBtn.addEventListener('click', () => {
    overlay.state.showEvents = !overlay.state.showEvents;
    renderLegend();
    invalidate();
  });
  const eventsRow = el('div', { class: 'row events-row' }, [eventsBtn]);

  function eventsKey() {
    const ev = model.events;
    // Curating edits tracks the saved event list describes, so the layer and
    // its key step aside while Curate is on.
    if (!ev || overlay.state.curating) return null;
    const on = overlay.state.showEvents;
    const area = overlay.state.area;
    eventsBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
    eventsRow.dataset.events = ev.kind;
    // The drawn area in source px (y0,x0,y1,x1), for whoever reads the page.
    eventsRow.dataset.area = area ? [area.y0, area.x0, area.y1, area.x1].join(',') : '';
    const inArea = (list) => list.filter((e) => areaContains(area, e.y, e.x, model.height, model.width)).length;
    clear(eventsText);
    if (ev.kind === 'comet') {
      let text = 'Comet disappearances · ' + fmtInt(ev.disappearances.length) +
        (ev.rate !== null ? ' · ' + fmt(ev.rate, 1) + '/min' : '');
      if (area && on) {
        // Counted each time: an edit to a track turns the area rate off.
        text += ' · ' + cometAreaText(cometAreaCounts(model, ev, area));
      }
      eventsBtn.title = 'Where tracking ended: a catastrophe, or a comet that faded or left focus. ' +
        'Rate ' + endingRateUnit(model) + '.';
      eventsText.appendChild(el('span', { class: 'sw endbar', 'aria-hidden': 'true' }));
      eventsText.appendChild(el('span', { 'data-events-text': '', text }));
      return eventsRow;
    }
    eventsBtn.title = 'Catastrophes (growth to shrinkage) and rescues the result counts.';
    for (const [cls, word, list] of [['cat', 'Catastrophes', ev.catastrophes], ['res', 'Rescues', ev.rescues]]) {
      eventsText.appendChild(el('span', { class: 'sw ' + cls, 'aria-hidden': 'true' }));
      eventsText.appendChild(el('span', {
        'data-events-text': cls,
        text: word + ' · ' + fmtInt(list.length) + (area && on ? ' · area ' + fmtInt(inArea(list)) : ''),
      }));
    }
    return eventsRow;
  }

  /* The kymograph paths layer, off until pressed: only when the bundle carries
   * the paths of kymographs made from this movie. */
  const kymoBtn = el('button', {
    class: 'btn tog legend-tog kymo-tog', type: 'button', 'aria-pressed': 'false',
    title: 'Show where each kymograph made from this movie was sampled',
  }, [el('span', { class: 'txt' })]);
  kymoBtn.addEventListener('click', () => {
    overlay.state.showKymoLines = !overlay.state.showKymoLines;
    renderLegend();
    invalidate();
  });
  function kymoKey() {
    if (!model.kymographLines) return null;
    kymoBtn.setAttribute('aria-pressed', overlay.state.showKymoLines ? 'true' : 'false');
    kymoBtn.querySelector('.txt').textContent = 'Kymograph lines · ' + model.kymographLines.length;
    return el('div', { class: 'row kymo-row' }, [kymoBtn]);
  }

  /* Drawing an area: "Area" arms it, one drag on the movie draws it, "Area"
   * again clears it. */
  let areaArmed = false;
  function armArea(on) {
    areaArmed = !!on;
    root.classList.toggle('drawing-area', areaArmed);
    renderLegend();
  }
  function setArea(a) {
    overlay.state.area = a || null;
    areaArmed = false;
    root.classList.remove('drawing-area');
    renderLegend();
    invalidate();
  }

  /* A control the app hangs on the end of the away/toward key (the
   * colour-blind switch). Kept between renders, so its pressed state holds. */
  let directionControl = null;
  function setDirectionControl(node) {
    directionControl = node || null;
    renderLegend();
  }

  /* Direction: away from and toward the cell body, or a compass of growth
   * angles when the result has none. */
  function directionKey() {
    const out = [];
    if (model.linksUnreliable) return out;
    if (model.cellBody) {
      const c = DIRECTION_COLORS[overlay.state.colourBlind ? 'safe' : 'standard'];
      // With the table's rows the key gives their share, the table's away share.
      const n = directionCounts(model);
      const pct = n.away + n.toward ? ' · ' + Math.round((100 * n.away) / (n.away + n.toward)) + '%' : '';
      // The plus on the movie marks the cell body: the point "away" is from.
      const titles = { away: 'The plus on the movie marks the cell body.' };
      // The heading names the cell body, so the rows need not.
      for (const [kind, text] of [['away', 'Away' + pct], ['toward', 'Toward']]) {
        const sw = el('span', { class: 'sw', 'data-direction': kind });
        sw.style.background = c[kind];
        out.push(el('div', { class: 'row', 'data-direction-key': kind, title: titles[kind] || null }, [sw, el('span', { text })]));
      }
      if (model.cellBody.segments) {
        // Growth the table does not classify: across a process or in the body.
        const sw = el('span', { class: 'sw', 'data-direction': 'other' });
        sw.style.background = NO_SEGMENT_COLOR;
        out.push(el('div', { class: 'row', 'data-direction-key': 'other' }, [sw, el('span', { text: 'Neither', title: 'Across a process or in the cell body' })]));
      }
      if (directionControl) out.push(directionControl);
      return out;
    }
    const wheel = el('span', { class: 'sw compass', 'aria-hidden': 'true' });
    wheel.style.background = compassGradient();
    out.push(el('div', { class: 'row has-sw', title: 'Right is 0°, down is 90°. No cell body in this result.' }, [
      wheel, el('span', { text: 'Hue shows growth angle' }),
    ]));
    return out;
  }

  function renderLegend() {
    clear(legend);
    if (layerKeyHost) clear(layerKeyHost);
    const side = layerKeyHost || legend;
    const mode = overlay.state.colorMode;
    const shown = shownTracks();
    const key = caveatKey(shown);
    const area = regionKey();
    const short = shortKey();
    const links = linksKey();
    const events = eventsKey();
    const kymo = kymoKey();
    updateNote();
    const show = (on) => {
      legend.style.display = on ? '' : 'none';
      // The host stays when it also carries the pixel readout, so pointing at
      // the movie never changes the layout.
      const keep = typeof hooks.keepLegendHost === 'function' ? hooks.keepLegendHost() : !!hooks.keepLegendHost;
      if (legendHost) legendHost.hidden = !on && !keep;
    };
    // Every colouring has a heading that names it and, when the page chose
    // it, why: the key always shows, so no colouring is left unexplained.
    const heading = (title) => {
      const text = colorKeyHeading(model, mode);
      return el('div', { class: text === 'Track' ? 'ttl plain-track' : 'ttl',
        'data-colour-heading': mode, text, title: title || null });
    };
    if (mode === 'track') {
      const reuse = reuseKey(shown);
      show(true);
      legend.appendChild(heading());
      // Keys for marks on the movie first, the colour-reuse note last: at
      // 832 px a second legend row sits under the transport until scrolled.
      if (events) side.appendChild(events);
      if (kymo) side.appendChild(kymo);
      if (links) side.appendChild(links);
      if (short) side.appendChild(short);
      if (key) side.appendChild(key);
      if (area) side.appendChild(area);
      if (reuse) side.appendChild(reuse);
      return;
    }
    show(true);
    // The key for the colouring in force comes first: at 832 px only the
    // strip's first row is above the transport, and the colours are what a
    // reader needs explained before any other mark.
    const rest = () => {
      if (events) side.appendChild(events);
      if (kymo) side.appendChild(kymo);
      if (area) side.appendChild(area);
      if (links) side.appendChild(links);
      if (short) side.appendChild(short);
      if (key) side.appendChild(key);
    };

    if (mode === 'direction') {
      legend.appendChild(heading());
      for (const row of directionKey()) legend.appendChild(row);
      rest();
      return;
    }

    if (mode === 'segment') {
      legend.appendChild(heading());
      const cometMode = model.cometMode;
      for (const kind of SEGMENT_ORDER) {
        const sw = el('span', { class: 'sw' });
        sw.style.background = segmentColor(kind);
        let text = kind;
        if (cometMode === true) {
          text = kind === 'growth' ? 'growth'
            : kind === 'shrink' ? 'backward comet'
              : 'slow/ambiguous comet';
        } else if (cometMode === null) {
          text = kind === 'growth' ? 'forward segment'
            : kind === 'shrink' ? 'backward segment'
              : 'slow/ambiguous segment';
        }
        legend.appendChild(el('div', { class: 'row' }, [sw, el('span', { text })]));
      }
      if (cometMode === null) {
        legend.appendChild(el('div', {
          class: 'row caveat-row',
          text: 'Marker mode not recorded.',
        }));
      }
      const sw = el('span', { class: 'sw' });
      sw.style.background = NO_SEGMENT_COLOR;
      legend.appendChild(el('div', { class: 'row' }, [sw, el('span', { text: 'unsegmented' })]));
      rest();
      return;
    }

    const isSpeed = mode === 'speed';
    // Speed is each step's speed over its neighbouring frames, which is what
    // the colour shows; the growth rate is a median over fitted growth.
    legend.appendChild(heading(isSpeed ? 'Speed of each step, frame to frame, along every track' : null));
    const ramp = el('div', { class: 'ramp' });
    ramp.style.background = rampGradient(isSpeed ? 'viridis' : 'inferno');
    const hi = isSpeed ? model.scales.speedMax : model.scales.durationMax;
    const lo = el('span', { text: '0' });
    const top = el('span', {
      // The top of the ramp is the 98th percentile of the drawn speeds: the
      // few faster steps take the top colour.
      text: (isSpeed ? '≥' : '') + fmt(hi, hi < 10 ? 2 : 0) +
        ' ' + (isSpeed ? model.calib.speedUnit : model.calib.timeUnit),
      title: isSpeed ? 'Top colour: the 98th percentile of point speeds, and faster' : null,
    });
    // The page's growth rate marked where it falls on the ramp, so the colours
    // relate to the number the reader was given.
    let growthMark = null;
    if (isSpeed && model.calib.physical && quantityShown(model, 'growth')) {
      const stat = shownRateBlock(model, 'growth_rate_um_min', 'growth');
      const median = stat && typeof stat === 'object' ? Number(stat.median) : NaN;
      if (Number.isFinite(median) && median > 0 && hi > 0) {
        const tick = el('span', { class: 'ramp-tick', 'aria-hidden': 'true' });
        tick.style.left = (100 * Math.min(1, median / hi)).toFixed(1) + '%';
        ramp.classList.add('has-tick');
        ramp.appendChild(tick);
        // The tick and its number match the verdict's growth rate; the words
        // are in the tooltip, which keeps the first screen in its budget.
        const said = 'Growth rate ' + fmtSig(median, 3) + ' ' + model.calib.speedUnit + ', marked on the scale';
        growthMark = el('span', { class: 'ramp-mark', 'data-growth-mark': fmtSig(median, 3), title: said, 'aria-label': said }, [
          el('span', { class: 'ramp-tick-key', 'aria-hidden': 'true' }),
          el('span', { text: fmtSig(median, 3) }),
        ]);
      }
    }
    if (legendHost) {
      // In the strip the scale reads as one line: 0, the ramp, the top.
      legend.appendChild(el('div', { class: 'row ramp-row', 'data-ramp-ends': '' }, [lo, ramp, top, growthMark]));
    } else {
      legend.appendChild(ramp);
      legend.appendChild(el('div', { class: 'ends', 'data-ramp-ends': '' }, [lo, top]));
    }
    rest();
  }

  /* ── intensity sampling ──────────────────────────────────────── */

  /**
   * A grid of luminance around a source-pixel position, for snapping a
   * hand-placed point to the nearest local maximum. Rectangular whenever the
   * movie's two axes were scaled apart; see `patchGeometry`.
   *
   * Read from the decoded sprite sheet at its own resolution, not from the
   * on-screen canvas: the visible canvas is zoomed, contrast-stretched by the
   * browser's smoothing, and may be showing the overlay on top. Sampling what
   * the user can see would snap to a rendering artefact rather than to the
   * imagery.
   *
   * Returns null when there is no movie, when the request falls outside the
   * frame, or when the canvas refuses to hand back pixels. Null means "do not
   * snap", which is the honest answer — never a fabricated coordinate.
   *
   * Every conversion here is per-axis. The caller asks for a radius in source
   * pixels and reads the answer back in source pixels, so a single scale would
   * both sample the wrong window and, worse, report the peak it found at the
   * wrong source row — writing a curated ground-truth point several pixels from
   * the comet it was snapped to.
   */
  function readPatch(f, ySrc, xSrc, radiusSrc) {
    if (!bitmaps || !movie) return null;
    const loc = frameTile(movie, f);
    const bmp = bitmaps[loc.sheet];
    if (!bmp) return null;

    const g = patchGeometry(view, movie, loc, ySrc, xSrc, radiusSrc);
    if (!g) return null;
    const { w, h, stepX, stepY, sx, sy, originX, originY } = g;
    if (sx < 0 || sy < 0 || sx + w > bmp.width || sy + h > bmp.height) return null;

    if (!patchCanvas) {
      patchCanvas = el('canvas');
      patchCtx = patchCanvas.getContext('2d', { willReadFrequently: true });
    }
    if (!patchCtx) return null;
    if (patchCanvas.width !== w || patchCanvas.height !== h) {
      patchCanvas.width = w;
      patchCanvas.height = h;
    }
    let data;
    try {
      patchCtx.clearRect(0, 0, w, h);
      patchCtx.imageSmoothingEnabled = false;
      patchCtx.drawImage(bmp, sx, sy, w, h, 0, 0, w, h);
      data = patchCtx.getImageData(0, 0, w, h).data;
    } catch (err) {
      // A tainted canvas cannot be read. The bundle's sheets are same-origin
      // blobs so this should not happen, but refusing to snap is the correct
      // failure: it degrades to a raw placement, which is recorded as such.
      return null;
    }
    const values = new Float32Array(w * h);
    for (let i = 0; i < values.length; i++) {
      // The movie is greyscale, but it arrives through a JPEG/PNG decoder, so
      // take luminance rather than assuming R == G == B.
      values[i] = 0.299 * data[i * 4] + 0.587 * data[i * 4 + 1] + 0.114 * data[i * 4 + 2];
    }
    return {
      values,
      w,
      h,
      stepX,
      stepY,
      // `patchGeometry` already computed these from the independently rounded
      // tile coordinates. Recomputing them here used names that only exist in
      // that helper (`cy`, `radiusTileY`, …), so the first real-image Add point
      // click reached this return and died with a ReferenceError. Passing the
      // joined geometry through also keeps one authoritative origin per axis.
      originY,
      originX,
    };
  }

  let patchCanvas = null;
  let patchCtx = null;

  /* ── interaction ─────────────────────────────────────────────── */

  let drag = null;

  /* Drawing tools (tools.js): one active at a time. `pick` is the viewer's own
   * behaviour (click picks a track or a mark, drag pans); `point`, `line` and
   * `area` draw. Space held pans with any tool. The shape being drawn lives in
   * `marks.state.draft` and only the marks layer redraws while it changes. */
  let tool = 'pick';
  let spacePan = false;
  /** Set by tools.js: commit(shape), pick(id|null), move(id, points_yx),
   *  changed(), told when a draft starts, grows or ends, and spaceReleased(). */
  const markHooks = { commit: null, pick: null, move: null, changed: null, spaceReleased: null };
  // The last point mark placed, so the second click of a double-click does
  // not place a twin on the same pixel.
  let lastPoint = null;

  function cssOf(ev) {
    const rect = root.getBoundingClientRect();
    return { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
  }

  /** The snapped source pixel under a css point, in display coordinates for
   *  the draft layer. */
  function pixelUnder(cx, cy) {
    const [dy, dx] = driftShiftAt(model, frame);
    const [y, x] = snapMarkPoint(model, frame, [view.uy(cy), view.ux(cx)]);
    return [y - dy, x - dx];
  }
  function onImage(cx, cy) {
    const y = view.pixelY(cy);
    const x = view.pixelX(cx);
    return y >= 0 && x >= 0 && y < model.height && x < model.width;
  }
  const samePixel = (a, b) => !!a && !!b && a[0] === b[0] && a[1] === b[1];

  /** A line or polygon placed click by click, and not yet finished. */
  function clicking() {
    const d = marks.state.draft;
    return d && (d.kind === 'line' || d.kind === 'poly') && !d.dragged ? d : null;
  }

  function draftChanged() {
    scheduleMarks();
    if (markHooks.changed) markHooks.changed();
  }

  function commitShape(shape) {
    marks.state.draft = null;
    draftChanged();
    if (markHooks.commit) markHooks.commit(shape);
  }

  /** Finish the line or polygon being clicked out. False when there is
   *  nothing to finish, or too little of it (the draft is then dropped). */
  function finishDraft() {
    const d = marks.state.draft;
    if (!d) return false;
    const pts = [];
    for (const p of d.pts) if (!samePixel(p, pts[pts.length - 1])) pts.push(p);
    if (d.kind === 'line' && pts.length >= 2) {
      commitShape({ kind: 'line', points_yx: pts });
      return true;
    }
    if (d.kind === 'poly' && pts.length >= 3) {
      let twice = 0;
      for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) twice += pts[j][1] * pts[i][0] - pts[i][1] * pts[j][0];
      if (twice !== 0) {
        commitShape({ kind: 'area', shape: 'polygon', points_yx: pts });
        return true;
      }
    }
    cancelDraft();
    return false;
  }

  function cancelDraft() {
    if (!marks.state.draft) return false;
    marks.state.draft = null;
    draftChanged();
    return true;
  }

  /** Take back the last corner placed; the draft goes when none is left. */
  function undoDraftVertex() {
    const d = clicking();
    if (!d) return false;
    d.pts.pop();
    if (!d.pts.length) marks.state.draft = null;
    draftChanged();
    return true;
  }

  function setTool(name) {
    const next = ['pick', 'point', 'line', 'area'].includes(name) ? name : 'pick';
    if (marks.state.draft) { marks.state.draft = null; scheduleMarks(); }
    tool = next;
    if (tool === 'line' || tool === 'area') hideHover();
    for (const t of ['point', 'line', 'area']) root.classList.toggle('tool-' + t, t === tool);
    renderLegend();
  }

  /** While a draw tool is held, the pointer moving over the stage drags the
   *  rubber band of a line or polygon being clicked out. */
  function hoverDraft(ev) {
    const d = clicking();
    if (!d || tool === 'pick') return;
    const c = cssOf(ev);
    const px = pixelUnder(c.x, c.y);
    if (samePixel(px, d.hover)) return;
    d.hover = px;
    draftChanged();
  }

  function drawMove(ev) {
    const c = cssOf(ev);
    const px = pixelUnder(c.x, c.y);
    const d = clicking();
    if (d) { d.hover = px; draftChanged(); return; }
    if (tool === 'point') marks.state.draft = { kind: 'point', pts: [px] };
    else if (tool === 'line') marks.state.draft = { kind: 'line', pts: [drag.draw.start, px], dragged: true };
    else marks.state.draft = { kind: 'rect', pts: [drag.draw.start, px] };
    draftChanged();
  }

  function drawUp(ev, wasDrag) {
    const c = cssOf(ev);
    const px = pixelUnder(c.x, c.y);
    const d = marks.state.draft;
    if (tool === 'point') {
      marks.state.draft = null;
      const at = wasDrag ? onImage(c.x, c.y) : drag.draw.onImage;
      const where = wasDrag ? px : drag.draw.start;
      const twin = lastPoint && samePixel(lastPoint.px, where) && lastPoint.frame === frame && ev.timeStamp - lastPoint.t < 500;
      if (at && !twin) {
        lastPoint = { px: where, frame, t: ev.timeStamp };
        commitShape({ kind: 'point', points_yx: [where] });
      } else draftChanged();
      return;
    }
    if (d && d.dragged) {
      // Pressed, dragged and released: a straight line, finished at once.
      marks.state.draft = null;
      if (!samePixel(d.pts[0], px)) commitShape({ kind: 'line', points_yx: [d.pts[0], px] });
      else draftChanged();
      return;
    }
    if (d && d.kind === 'rect') {
      marks.state.draft = null;
      const [a] = d.pts;
      if (a[0] !== px[0] && a[1] !== px[1]) {
        commitShape({ kind: 'area', shape: 'rectangle', points_yx: rectangleCorners(a[0], a[1], px[0], px[1]) });
      } else draftChanged();
      return;
    }
    const at = wasDrag ? px : drag.draw.start;
    if (d && clicking()) {
      if (d.kind === 'poly' && !wasDrag && d.pts.length >= 3) {
        const first = d.pts[0];
        const fx = view.sx(first[1]);
        const fy = view.sy(first[0]);
        if ((fx - c.x) ** 2 + (fy - c.y) ** 2 <= 64) { finishDraft(); return; }
      }
      if (!samePixel(d.pts[d.pts.length - 1], at)) d.pts.push(at);
      d.hover = at;
      draftChanged();
      return;
    }
    marks.state.draft = { kind: tool === 'line' ? 'line' : 'poly', pts: [at], hover: null };
    draftChanged();
  }

  function markMove(ev) {
    const m = marks.state.marks.find((k) => k.id === drag.mark.id);
    if (!m) return;
    const c = cssOf(ev);
    let pts;
    if (drag.mark.vertex >= 0) {
      const px = snapMarkPoint(model, frame, [view.uy(c.y), view.ux(c.x)]);
      const v = drag.mark.vertex;
      if (m.shape === 'rectangle') {
        const opp = m.points_yx[(v + 2) % 4];
        pts = rectangleCorners(opp[0], opp[1], px[0], px[1]);
      } else {
        pts = m.points_yx.map((p, j) => (j === v ? px : p));
      }
    } else {
      // Whole pixels, held so that every corner stays on the image.
      let dy = Math.round(view.uy(c.y) - view.uy(drag.cy));
      let dx = Math.round(view.ux(c.x) - view.ux(drag.cx));
      for (const p of m.points_yx) {
        dy = clamp(dy, -p[0], model.height - 1 - p[0]);
        dx = clamp(dx, -p[1], model.width - 1 - p[1]);
      }
      pts = m.points_yx.map((p) => [p[0] + dy, p[1] + dx]);
    }
    marks.state.moving = { id: m.id, points_yx: pts };
    scheduleMarks();
  }

  function cancelDrag(event) {
    if (!drag) return false;
    if (event?.pointerId !== undefined && event.pointerId !== drag.id) return false;
    const pointerId = drag.id;
    root.classList.remove('dragging');
    root.classList.remove('grabbing-point');
    if (drag.point) overlay.state.dragPoint = null;
    overlay.state.areaDraft = null;
    // A drag-drawn shape or a moved mark goes back; corners already clicked stay.
    if (drag.draw && marks.state.draft && !clicking()) marks.state.draft = null;
    if (drag.mark) marks.state.moving = null;
    drag = null;
    try {
      root.releasePointerCapture?.(pointerId);
    } catch (err) {
      // Blur/lost-capture normally means the browser released it already.
    }
    scheduleMarks();
    invalidate();
    return true;
  }

  // Leaving the window also lets go of a held Space: its keyup goes elsewhere.
  const onWindowBlur = () => {
    cancelDrag();
    if (spacePan) {
      spacePan = false;
      root.classList.remove('space-pan');
      if (markHooks.spaceReleased) markHooks.spaceReleased();
    }
  };
  globalThis.addEventListener('blur', onWindowBlur);

  /** Curation hooks, installed by the app when curation mode exists. Kept as a
   *  settable object rather than a constructor argument so the stage does not
   *  need to know whether curation is available at build time. */
  const edit = {
    enabled: false,
    /** (frame, ySrc, xSrc, cssX, cssY) → true if the click was consumed. */
    onPlace: null,
    /** (trackId, frame, ySrc, xSrc) after a point drag finishes. */
    onMovePoint: null,
    /** (cssX, cssY, tolCss) → {trackId, frame} | null */
    findPoint: null,
  };

  root.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0 || ev.isPrimary === false || drag) return;
    try {
      root.setPointerCapture(ev.pointerId);
    } catch (err) {
      // Capture is a nicety for drag-outside-the-box; a pointer that is already
      // gone (or a synthetic event) must not abort the click.
    }
    const rect = root.getBoundingClientRect();
    const cx = ev.clientX - rect.left;
    const cy = ev.clientY - rect.top;
    drag = {
      id: ev.pointerId,
      x0: ev.clientX,
      y0: ev.clientY,
      cx,
      cy,
      moved: false,
      point: null,
      // While an area is being drawn: its first corner in source px.
      area: areaArmed && !spacePan ? { y: view.uy(cy), x: view.ux(cx) } : null,
      // A draw tool's gesture: the pixel pressed, and whether it is on the image.
      draw: tool !== 'pick' && !spacePan ? { start: pixelUnder(cx, cy), onImage: onImage(cx, cy) } : null,
      // A mark pressed in Pick: {id, vertex}.
      mark: null,
      markClick: null,
    };
    if (drag.draw && (tool === 'line' || tool === 'area')) hideHover();
    root.focus({ preventScroll: true });
    if (drag.area || drag.draw || spacePan) return;
    if (markHooks.pick) {
      // A track under a point wins the click. A drag can still grab the picked point.
      drag.markClick = marks.hit(cx, cy, (x, y) => !!overlay.hitTest(x, y, 8));
      drag.mark = marks.hitPickedPoint(cx, cy) || drag.markClick;
      if (drag.mark) return;
    }
    // In curation mode, pressing on the selected track's point at this frame
    // grabs it. Panning still works everywhere else, so the two gestures do
    // not compete for the same pixels.
    if (edit.enabled && edit.findPoint) {
      const hit = edit.findPoint(cx, cy, 10);
      if (hit) {
        drag.point = hit;
        overlay.state.dragPoint = { trackId: hit.trackId, frame: hit.frame, y: hit.y, x: hit.x };
        root.classList.add('grabbing-point');
      }
    }
  });

  let hoverFrame = 0;
  let hoverAt = null;
  function hideHover() {
    hoverAt = null;
    hoverLabel.hidden = true;
  }
  function updateHover() {
    hoverFrame = 0;
    if (!hoverAt || drag || marks.state.draft || disposed || tool === 'line' || tool === 'area') {
      hoverLabel.hidden = true;
      return;
    }
    const hit = overlay.hitTest(hoverAt.x, hoverAt.y, 8);
    // The plus Direction draws on the cell body names itself under the pointer.
    const cb = !hit && overlay.state.colorMode === 'direction' && model.cellBody && !model.linksUnreliable
      && Math.hypot(view.sx(model.cellBody.x) - hoverAt.x, view.sy(model.cellBody.y) - hoverAt.y) <= 8;
    if (!hit && !cb) { hoverLabel.hidden = true; return; }
    hoverLabel.textContent = cb ? 'Cell body'
      : 'Track ' + hit.id + (hit.status && hit.status !== 'unreviewed' ? ' · ' + hit.status : '');
    // Beside the pointer, flipped to the left near the right edge so the label
    // is never cut off by the stage.
    const flip = hoverAt.x > view.cssW - 110;
    hoverLabel.style.left = (flip ? hoverAt.x - 10 : hoverAt.x + 14) + 'px';
    hoverLabel.style.top = Math.max(0, hoverAt.y - 24) + 'px';
    hoverLabel.classList.toggle('flip', flip);
    hoverLabel.hidden = false;
  }
  root.addEventListener('pointermove', (ev) => {
    if (drag || ev.pointerType === 'touch') return;
    const rect = root.getBoundingClientRect();
    hoverAt = { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
    pixelAt = hoverAt;
    hoverDraft(ev);
    if (!hoverFrame && !marks.state.draft && tool !== 'line' && tool !== 'area') {
      hoverFrame = requestAnimationFrame(updateHover);
    }
    if (!pixelFrame) pixelFrame = requestAnimationFrame(reportPixel);
  });
  root.addEventListener('pointerleave', () => {
    hideHover();
    pixelAt = null;
    reportPixel();
  });

  root.addEventListener('pointermove', (ev) => {
    if (!drag || ev.pointerId !== drag.id) return;
    hideHover();
    const dx = ev.clientX - drag.x0;
    const dy = ev.clientY - drag.y0;
    if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 3) return;
    drag.moved = true;
    if (drag.draw) { drawMove(ev); return; }
    if (drag.mark) { markMove(ev); return; }
    if (drag.area) {
      const rect = root.getBoundingClientRect();
      const y = clamp(view.uy(ev.clientY - rect.top), 0, model.height - 1);
      const x = clamp(view.ux(ev.clientX - rect.left), 0, model.width - 1);
      const y0 = clamp(drag.area.y, 0, model.height - 1);
      const x0 = clamp(drag.area.x, 0, model.width - 1);
      overlay.state.areaDraft = { y0: Math.min(y0, y), x0: Math.min(x0, x), y1: Math.max(y0, y), x1: Math.max(x0, x) };
      invalidate();
      return;
    }
    if (drag.point) {
      const rect = root.getBoundingClientRect();
      const cx = ev.clientX - rect.left;
      const cy = ev.clientY - rect.top;
      drag.x0 = ev.clientX;
      drag.y0 = ev.clientY;
      overlay.state.dragPoint = {
        trackId: drag.point.trackId,
        frame: drag.point.frame,
        y: view.uy(cy),
        x: view.ux(cx),
      };
      invalidate();
      return;
    }
    root.classList.add('dragging');
    drag.x0 = ev.clientX;
    drag.y0 = ev.clientY;
    view.panBy(dx, dy);
    view.clampPan();
    fitted = false;
    invalidate();
  });

  root.addEventListener('pointerup', (ev) => {
    if (!drag || ev.pointerId !== drag.id) return;
    root.classList.remove('dragging');
    root.classList.remove('grabbing-point');
    const wasDrag = drag.moved;
    const cx = drag.cx;
    const cy = drag.cy;
    const point = drag.point;
    const drawingArea = !!drag.area;
    const gesture = drag;
    drag = null;
    try {
      root.releasePointerCapture?.(ev.pointerId);
    } catch (err) {
      // Pointer completion commonly releases capture before this handler.
    }
    if (gesture.draw) {
      drag = gesture;
      try { drawUp(ev, wasDrag); } finally { drag = null; }
      return;
    }
    if (gesture.mark && wasDrag) {
      const moving = marks.state.moving;
      marks.state.moving = null;
      if (moving && markHooks.move) markHooks.move(moving.id, moving.points_yx);
      scheduleMarks();
      return;
    }
    if (gesture.markClick) {
      markHooks.pick(gesture.markClick.id);
      scheduleMarks();
      return;
    }
    if (drawingArea) {
      // Smaller than 3 source px on a side is a slip, not an area.
      const a = overlay.state.areaDraft;
      overlay.state.areaDraft = null;
      if (wasDrag && a && a.y1 - a.y0 >= 3 && a.x1 - a.x0 >= 3) {
        setArea(a);
        if (hooks && typeof hooks.onArea === 'function') hooks.onArea(a);
      } else {
        invalidate();
      }
      return;
    }

    if (point) {
      const rect = root.getBoundingClientRect();
      const upX = ev.clientX - rect.left;
      const upY = ev.clientY - rect.top;
      overlay.state.dragPoint = null;
      invalidate();
      if (wasDrag) {
        if (edit.onMovePoint) {
          edit.onMovePoint(point.trackId, point.frame, view.uy(upY), view.ux(upX));
        }
        return;
      }
      // Pressed a handle but never moved. That is a click, not a drag, so it
      // falls through to the ordinary click path — swallowing it would make
      // clicks near a track's own points mysteriously do nothing.
    }
    if (wasDrag) return;

    // Cmd/Ctrl-click means "mark", never "place a point here".
    if (edit.enabled && edit.onPlace && !(ev.metaKey || ev.ctrlKey) &&
        edit.onPlace(frame, view.uy(cy), view.ux(cx), cx, cy)) {
      return;
    }
    // A click off every mark puts the picked mark down.
    if (markHooks.pick && marks.state.pickedId !== null) markHooks.pick(null);
    const hit = overlay.hitTest(cx, cy, 8);
    // The event goes along so the app can read Shift/Cmd/Ctrl as "mark".
    hooks.onSelect(hit ? hit.id : null, ev);
  });

  root.addEventListener('pointercancel', cancelDrag);
  root.addEventListener('lostpointercapture', cancelDrag);

  root.addEventListener('wheel', (ev) => {
    ev.preventDefault();
    const rect = root.getBoundingClientRect();
    const cx = ev.clientX - rect.left;
    const cy = ev.clientY - rect.top;
    const unit = ev.deltaMode === 1 ? 16 : ev.deltaMode === 2 ? rect.height : 1;
    const factor = Math.exp(-ev.deltaY * unit * 0.0022);
    zoomAt(cx, cy, factor);
  }, { passive: false });

  // A right-click ends a line or polygon being clicked out, as in Fiji, at
  // the spot pressed, as the second click of a double-click does.
  root.addEventListener('contextmenu', (ev) => {
    const d = clicking();
    if (tool === 'pick' || !d) return;
    ev.preventDefault();
    const c = cssOf(ev);
    const px = pixelUnder(c.x, c.y);
    if (onImage(c.x, c.y) && !samePixel(d.pts[d.pts.length - 1], px)) d.pts.push(px);
    finishDraft();
  });

  root.addEventListener('dblclick', (ev) => {
    // With a draw tool a double-click ends the line or polygon; it never zooms.
    if (tool !== 'pick') {
      ev.preventDefault();
      finishDraft();
      return;
    }
    const rect = root.getBoundingClientRect();
    zoomAt(ev.clientX - rect.left, ev.clientY - rect.top, ev.shiftKey ? 1 / 1.8 : 1.8);
  });

  const ro = new ResizeObserver(() => resize());
  ro.observe(root);
  armDprWatch();
  setMessage(null);

  return {
    view,
    overlay,
    canvas: imgCanvas,
    overlayCanvas: ovCanvas,
    marksCanvas: mkCanvas,
    setMessage,
    invalidate,
    renderLegend,
    setDirectionControl,
    armArea,
    setArea,
    resize,
    readPatch,
    setDisplay,
    edit,

    /* Drawing (tools.js). */
    marks,
    markHooks,
    setTool,
    get tool() { return tool; },
    /** Space held: a drag pans whatever the tool. */
    setSpacePan(on) {
      spacePan = !!on;
      root.classList.toggle('space-pan', spacePan);
    },
    finishDraft,
    cancelDraft,
    undoDraftVertex,
    get hasDraft() { return !!marks.state.draft; },
    /** Redraw the marks layer only, at the next display frame. */
    renderMarks: scheduleMarks,
    /** Called after every redraw of the movie or the marks layer. */
    onRender(fn) { renderListeners.add(fn); return () => renderListeners.delete(fn); },

    /** css px → source px, for callers that only have a mouse position. */
    toSource(cssX, cssY) { return { y: view.uy(cssY), x: view.ux(cssX) }; },

    setFrame(f) {
      if (f === frame) return;
      frame = f;
      if (detectionCountEl) detectionCountEl.textContent = detectionCountText();
      invalidate();
    },
    get frame() { return frame; },

    setBitmaps(list) {
      if (disposed) {
        // The decode finished after the viewer was torn down (a bundle swap
        // beat it to the finish line). Free the frames rather than stranding them.
        for (const bmp of list || []) {
          if (bmp && typeof bmp.close === 'function') bmp.close();
        }
        return;
      }
      releaseBitmaps();
      bitmaps = list;
      lutKey = '';
      invalidate();
    },

    get disposed() { return disposed; },

    /** CSS changes do not invalidate pixels already painted into a canvas. */
    refreshTheme() {
      bgColor = '';
      invalidate();
    },

    /** Release everything this stage owns. Safe to call more than once. */
    destroy() {
      if (disposed) return;
      disposed = true;
      globalThis.removeEventListener('blur', onWindowBlur);
      cancelDrag();
      ro.disconnect();
      if (dprMedia?.removeEventListener) {
        dprMedia.removeEventListener('change', onDprChange);
      }
      dprMedia = null;
      if (rafPending) { cancelAnimationFrame(rafPending); rafPending = 0; }
      if (hoverFrame) { cancelAnimationFrame(hoverFrame); hoverFrame = 0; }
      if (pixelFrame) { cancelAnimationFrame(pixelFrame); pixelFrame = 0; }
      if (marksFrame) { cancelAnimationFrame(marksFrame); marksFrame = 0; }
      renderListeners.clear();
      if (legend.parentNode) legend.parentNode.removeChild(legend);
      releaseBitmaps();
    },

    fit() { refit(); invalidate(); },
    get fitted() { return fitted; },
    get zoomVersion() { return zoomVersion; },
    zoom(factor) {
      zoomAt(view.cssW / 2, view.cssH / 2, factor);
    },

    /** Centre the view on a source-pixel point without changing zoom. */
    centerOn(xSrc, ySrc) {
      view.placeAt(xSrc, ySrc, view.cssW / 2, view.cssH / 2);
      view.clampPan();
      fitted = false;
      invalidate();
    },

    /** Keep a mark clear of its card when the short panel has no other spot. */
    frameMarkBox(box, room) {
      const w = room.x1 - room.x0;
      const h = room.y1 - room.y0;
      if (w <= 24 || h <= 24) return;
      const cx = (box.x0 + box.x1) / 2;
      const cy = (box.y0 + box.y1) / 2;
      // Leave room for handles, whose stroke width stays fixed as we zoom out.
      view.zoomAt(cx, cy, Math.min(1, (w - 20) / (box.x1 - box.x0), (h - 20) / (box.y1 - box.y0)));
      view.panBy((room.x0 + room.x1) / 2 - cx, (room.y0 + room.y1) / 2 - cy);
      fitted = false;
      invalidate();
    },

    /** Composite image + overlay into a new canvas, for PNG export. The image
     *  is the recorded display: the contrast controls change the screen only. */
    snapshot() {
      const adjusted = lut !== null;
      if (adjusted) { recordedOnly = true; drawImage(); }
      const out = el('canvas');
      out.width = imgCanvas.width;
      out.height = imgCanvas.height;
      const c = out.getContext('2d');
      c.drawImage(imgCanvas, 0, 0);
      c.drawImage(ovCanvas, 0, 0);
      c.drawImage(mkCanvas, 0, 0);
      if (adjusted) { recordedOnly = false; drawImage(); }
      return out;
    },
  };
}
