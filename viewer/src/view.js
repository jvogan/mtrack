// The zoom/pan transform shared by the image and the overlay.
//
// Three coordinate spaces:
//   source px  — what `result.tracks[].points[]` uses. Never pre-scaled.
//                Coordinates name pixel centres: integer (y, x) is the centre
//                of source pixel (y, x), which covers [y - 0.5, y + 0.5).
//                docs/CONTRACT.md states the same convention for result.json.
//   image px   — the sprite-sheet tile grid: source × the per-axis scale.
//   css px     — the stage element. image × view.scale + view.tx/ty.
//
// The source → image step is two numbers, not one. The encoder rounds the two
// tile dimensions independently, so the nominal `display_scale` is exact only
// on the longer axis; using it on both draws the short axis in the wrong place
// and inverts a click to the wrong source pixel. See `viewGeometry`.

import { clamp } from './util.js';

export const MIN_SCALE = 0.05;
export const MAX_SCALE = 40;

/**
 * The image geometry a model implies: the drawn image's size in image px and
 * the per-axis source → image scale.
 *
 * The single place the two are decided, so the view can never be built from
 * geometry that disagrees with the model's. `movie.scaleX`/`scaleY` come from
 * `tile_?_px / source_?_px` — the integers that were actually resampled —
 * falling back to the nominal scalar only for a bundle that predates them.
 */
export function viewGeometry(model) {
  const movie = model.movie;
  if (!movie) {
    // Tracks-only: the "image" is the source field of view itself, drawn 1:1.
    return { imageW: model.width, imageH: model.height, scaleX: 1, scaleY: 1 };
  }
  return {
    imageW: movie.tileW,
    imageH: movie.tileH,
    scaleX: movie.scaleX,
    scaleY: movie.scaleY,
  };
}

/**
 * The transform for `model`.
 *
 * Takes the model rather than four numbers on purpose: the caller having to
 * assemble the geometry is what let the stage hand one nominal scale to both
 * axes for as long as it did. There is now one call, and no way to make it
 * with geometry that is not the model's.
 */
export function createView(model) {
  const { imageW, imageH, scaleX, scaleY } = viewGeometry(model);
  if (!(scaleX > 0) || !(scaleY > 0)) {
    // Every mapping below divides by these. A non-positive scale would put
    // every drawn mark and every recorded click at Infinity or NaN, silently.
    throw new Error(
      'createView needs positive per-axis scales; got x=' + scaleX + ' y=' + scaleY
    );
  }
  return {
    imageW,
    imageH,
    scaleX,
    scaleY,
    scale: 1,
    tx: 0,
    ty: 0,
    cssW: 1,
    cssH: 1,

    fit(pad) {
      const p = pad === undefined ? 6 : pad;
      const s = Math.min(
        (this.cssW - 2 * p) / this.imageW,
        (this.cssH - 2 * p) / this.imageH
      );
      this.scale = clamp(s > 0 ? s : 1, MIN_SCALE, MAX_SCALE);
      this.tx = (this.cssW - this.imageW * this.scale) / 2;
      this.ty = (this.cssH - this.imageH * this.scale) / 2;
    },

    /** Zoom by `factor`, holding the image point under (cx, cy) fixed. */
    zoomAt(cx, cy, factor) {
      const next = clamp(this.scale * factor, MIN_SCALE, MAX_SCALE);
      if (next === this.scale) return;
      const ix = (cx - this.tx) / this.scale;
      const iy = (cy - this.ty) / this.scale;
      this.scale = next;
      this.tx = cx - ix * next;
      this.ty = cy - iy * next;
    },

    panBy(dx, dy) {
      this.tx += dx;
      this.ty += dy;
    },

    /** Keep at least a sliver of the image on screen after a pan or a resize. */
    clampPan() {
      const w = this.imageW * this.scale;
      const h = this.imageH * this.scale;
      const keepX = Math.min(48, w);
      const keepY = Math.min(48, h);
      this.tx = clamp(this.tx, keepX - w, this.cssW - keepX);
      this.ty = clamp(this.ty, keepY - h, this.cssH - keepY);
    },

    // source px → css px. The image is drawn edge to edge from (tx, ty), so
    // source pixel c spans [c, c + 1] pixel widths from that corner and its
    // centre, coordinate c, sits half a pixel in. This half pixel is the
    // viewer's one statement of the pixel-centre convention: every mark,
    // hit test, drag and placed point goes through these four functions.
    // Without it every mark sat at the top-left corner of its comet's pixel
    // and a point dragged onto a comet was saved 0.5 px down and right.
    sx(xSrc) { return this.tx + (xSrc + 0.5) * this.scaleX * this.scale; },
    sy(ySrc) { return this.ty + (ySrc + 0.5) * this.scaleY * this.scale; },

    // css px → source px. Exactly the inverse of sx/sy, per axis: a click on a
    // drawn comet must read back the source pixel it was drawn from, and a
    // click on a pixel's centre reads back its integer coordinate.
    ux(cssX) { return (cssX - this.tx) / (this.scale * this.scaleX) - 0.5; },
    uy(cssY) { return (cssY - this.ty) / (this.scale * this.scaleY) - 0.5; },

    /** The source pixel (integer index) under a css point, per axis. */
    pixelX(cssX) { return Math.floor((cssX - this.tx) / (this.scale * this.scaleX)); },
    pixelY(cssY) { return Math.floor((cssY - this.ty) / (this.scale * this.scaleY)); },

    /** Pan so source point (xSrc, ySrc) sits at css (cx, cy), zoom unchanged. */
    placeAt(xSrc, ySrc, cx, cy) {
      this.tx += cx - this.sx(xSrc);
      this.ty += cy - this.sy(ySrc);
    },

    /** css px per source px, per axis — used to keep marks physical. There is
     *  no isotropic accessor on purpose: a caller that draws a length has to
     *  say which axis it is measuring along. */
    get pxPerSourceX() { return this.scale * this.scaleX; },
    get pxPerSourceY() { return this.scale * this.scaleY; },

    /**
     * The drawn image's rectangle in css px, clipped to the stage.
     *
     * The scale bar and the colour legend anchor to this, not to the stage.
     * They used the stage's own edges, which is the same rectangle only while
     * the image fills the stage — collapse the side panel and the movie kept
     * its size while the stage grew by 430 px, leaving a "5 µm" bar that far
     * from the image it scales. A detached scale bar is a correctness problem,
     * not a layout one: someone will measure against it.
     *
     * `visible` is false when the image has been panned off the stage
     * entirely, which is the one case where there is no honest place to put
     * either of them.
     */
    get imgRect() {
      const w = this.imageW * this.scale;
      const h = this.imageH * this.scale;
      const x0 = Math.max(0, this.tx);
      const y0 = Math.max(0, this.ty);
      const x1 = Math.min(this.cssW, this.tx + w);
      const y1 = Math.min(this.cssH, this.ty + h);
      return { x0, y0, x1, y1, w: x1 - x0, h: y1 - y0, visible: x1 > x0 && y1 > y0 };
    },
  };
}
