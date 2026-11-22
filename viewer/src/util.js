// Small DOM + number helpers. Nothing here ever touches innerHTML.

export class ViewerError extends Error {
  constructor(message, detail) {
    super(message);
    this.name = 'ViewerError';
    this.detail = detail || '';
  }
}

/** Whole-document bounds applied before any bundle or curation object is used.
 *
 * Ordinary strings are capped well below a megabyte so a curator name or QC
 * message cannot become a DOM/memory payload. The one intentional exception is
 * a direct entry of `bundle.movie.sheets`, whose base64 image ceiling is
 * independently checked by model.js. The whole graph still has a combined
 * character and UTF-8 byte budget.
 */
export const SAFE_JSON_LIMITS = Object.freeze({
  values: 3_000_000,
  depth: 64,
  stringChars: 64 * 1024,
  sheetStringChars: 32 * 1024 * 1024,
  totalStringChars: 128 * 1024 * 1024,
  totalStringBytes: 128 * 1024 * 1024,
  textChars: 128 * 1024 * 1024,
  textBytes: 128 * 1024 * 1024,
});

const SAFE_JSON_FORBIDDEN_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

/** Validate UTF-16 and count the bytes its exact UTF-8 encoding will occupy. */
function safeJsonStringBytes(value, label) {
  let bytes = 0;
  for (let index = 0; index < value.length; index++) {
    const code = value.charCodeAt(index);
    if (code <= 0x7f) {
      bytes += 1;
    } else if (code <= 0x7ff) {
      bytes += 2;
    } else if (code >= 0xd800 && code <= 0xdbff) {
      const next = value.charCodeAt(index + 1);
      if (!(next >= 0xdc00 && next <= 0xdfff)) {
        throw new ViewerError(label + ' contains an unpaired Unicode surrogate.');
      }
      bytes += 4;
      index++;
    } else if (code >= 0xdc00 && code <= 0xdfff) {
      throw new ViewerError(label + ' contains an unpaired Unicode surrogate.');
    } else {
      bytes += 3;
    }
  }
  return bytes;
}

/** Bound raw JSON before a reviver can recursively visit it. */
export function assertSafeJsonText(text, label = 'JSON text') {
  if (typeof text !== 'string') throw new ViewerError(label + ' must be a string.');
  if (text.length > SAFE_JSON_LIMITS.textChars) {
    throw new ViewerError(label + ' exceeds the raw input character limit.');
  }
  if (safeJsonStringBytes(text, label) > SAFE_JSON_LIMITS.textBytes) {
    throw new ViewerError(label + ' exceeds the raw input UTF-8 byte limit.');
  }

  let nesting = 0;
  let inString = false;
  let escaped = false;
  for (let index = 0; index < text.length; index++) {
    const code = text.charCodeAt(index);
    if (inString) {
      if (escaped) {
        escaped = false;
      } else if (code === 0x5c) {
        escaped = true;
      } else if (code === 0x22) {
        inString = false;
      }
      continue;
    }
    if (code === 0x22) {
      inString = true;
    } else if (code === 0x7b || code === 0x5b) {
      nesting++;
      if (nesting > SAFE_JSON_LIMITS.depth) {
        throw new ViewerError(
          label + ' exceeds ' + SAFE_JSON_LIMITS.depth +
          ' levels of nesting before JSON parsing.'
        );
      }
    } else if (code === 0x7d || code === 0x5d) {
      nesting = Math.max(0, nesting - 1);
    }
  }
  return text;
}

/**
 * Iteratively prove that `root` is a bounded plain-JSON graph.
 *
 * Iteration is deliberate: a recursive validator can itself overflow the call
 * stack on the hostile depth it is meant to reject. Repeated references,
 * cycles, sparse arrays, accessors and custom prototypes are not JSON and are
 * refused along with prototype-sensitive keys.
 */
export function assertSafeJson(root, label = 'JSON document', options) {
  const allowMovieSheets = !!(options && options.allowMovieSheets);
  const stack = [{ value: root, depth: 0, route: 0, largeString: false }];
  const seen = new WeakSet();
  let values = 0;
  let stringChars = 0;
  let stringBytes = 0;

  function accountString(value, largeString) {
    const perStringLimit = largeString
      ? SAFE_JSON_LIMITS.sheetStringChars
      : SAFE_JSON_LIMITS.stringChars;
    if (value.length > perStringLimit) {
      throw new ViewerError(
        label + ' contains a string longer than the ' + perStringLimit +
        '-character limit' + (largeString ? ' for a movie sheet.' : '.')
      );
    }
    stringChars += value.length;
    stringBytes += safeJsonStringBytes(value, label);
    if (
      stringChars > SAFE_JSON_LIMITS.totalStringChars ||
      stringBytes > SAFE_JSON_LIMITS.totalStringBytes
    ) {
      throw new ViewerError(label + ' exceeds the total string-size budget.');
    }
  }

  while (stack.length) {
    const frame = stack.pop();
    const value = frame.value;
    values++;
    if (values > SAFE_JSON_LIMITS.values) {
      throw new ViewerError(
        label + ' contains more than ' + SAFE_JSON_LIMITS.values +
        ' JSON values or entries.'
      );
    }
    if (frame.depth > SAFE_JSON_LIMITS.depth) {
      throw new ViewerError(
        label + ' exceeds ' + SAFE_JSON_LIMITS.depth + ' levels of JSON nesting.'
      );
    }
    if (value === null || typeof value === 'boolean') continue;
    if (typeof value === 'string') {
      accountString(value, frame.largeString);
      continue;
    }
    if (typeof value === 'number') {
      if (!Number.isFinite(value)) {
        throw new ViewerError(label + ' contains NaN or Infinity, which is not valid JSON.');
      }
      continue;
    }
    if (typeof value !== 'object') {
      throw new ViewerError(label + ' contains a value that JSON cannot represent.');
    }
    if (seen.has(value)) {
      throw new ViewerError(label + ' contains a cycle or repeated object reference.');
    }
    seen.add(value);

    if (Array.isArray(value)) {
      if (value.length > SAFE_JSON_LIMITS.values) {
        throw new ViewerError(label + ' contains an array over the JSON entry limit.');
      }
      const keys = Object.keys(value);
      if (keys.length !== value.length) {
        throw new ViewerError(label + ' contains a sparse or extended array, which is not plain JSON.');
      }
      for (let index = value.length - 1; index >= 0; index--) {
        if (keys[index] !== String(index)) {
          throw new ViewerError(label + ' contains a non-index array property.');
        }
        stack.push({
          value: value[index],
          depth: frame.depth + 1,
          route: 0,
          largeString: allowMovieSheets && frame.route === 2,
        });
      }
      continue;
    }

    const prototype = Object.getPrototypeOf(value);
    if (prototype !== Object.prototype && prototype !== null) {
      throw new ViewerError(label + ' contains an object with a non-JSON prototype.');
    }
    if (Object.getOwnPropertySymbols(value).length) {
      throw new ViewerError(label + ' contains a symbol-keyed property, which JSON cannot represent.');
    }
    const keys = Object.keys(value);
    for (let index = keys.length - 1; index >= 0; index--) {
      const key = keys[index];
      accountString(key, false);
      if (SAFE_JSON_FORBIDDEN_KEYS.has(key)) {
        throw new ViewerError(label + ' contains unsafe object key "' + key + '".');
      }
      const descriptor = Object.getOwnPropertyDescriptor(value, key);
      if (!descriptor || !Object.prototype.hasOwnProperty.call(descriptor, 'value')) {
        throw new ViewerError(label + ' contains an accessor property, which is not plain JSON.');
      }
      let route = 0;
      if (allowMovieSheets && frame.depth === 0 && key === 'movie') route = 1;
      else if (allowMovieSheets && frame.route === 1 && key === 'sheets') route = 2;
      stack.push({
        value: descriptor.value,
        depth: frame.depth + 1,
        route,
        largeString: false,
      });
    }
  }
  return root;
}

export function clamp(v, lo, hi) {
  return v < lo ? lo : v > hi ? hi : v;
}

export function isNum(v) {
  return typeof v === 'number' && Number.isFinite(v);
}

/** Accept a finite JSON number, or `fallback`.
 *
 * Numeric strings are not numbers in the result contract. Coercing them would
 * let typed tampering reach human-readable scientific summaries even though
 * the structural timeline validator correctly rejects the same trick.
 */
export function num(v, fallback = NaN) {
  return typeof v === 'number' && Number.isFinite(v) ? v : fallback;
}

/** Coerce untrusted JSON to a non-negative integer, or `fallback`. */
export function uint(v, fallback = 0) {
  const n = num(v, NaN);
  return Number.isFinite(n) && n >= 0 ? Math.floor(n) : fallback;
}

export function str(v, fallback = '') {
  return typeof v === 'string' ? v : fallback;
}

export function arr(v) {
  return Array.isArray(v) ? v : [];
}

/** Create an element. `props` sets properties (not attributes) except for
 *  keys starting with `aria-`/`data-`; children may be nodes or strings. */
export function el(tag, props, children) {
  const node = document.createElement(tag);
  if (props) {
    for (const k of Object.keys(props)) {
      const v = props[k];
      if (v === null || v === undefined) continue;
      if (k === 'class') node.className = String(v);
      else if (k === 'text') node.textContent = String(v);
      else if (k.startsWith('aria-') || k.startsWith('data-') || k === 'role' || k === 'for') {
        node.setAttribute(k, String(v));
      } else if (k.startsWith('on') && typeof v === 'function') {
        node.addEventListener(k.slice(2), v);
      } else {
        node[k] = v;
      }
    }
  }
  if (children) {
    for (const c of children) {
      if (c === null || c === undefined || c === false) continue;
      node.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
    }
  }
  return node;
}

export function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
  return node;
}

/** Fixed-decimal format that degrades gracefully for missing values. */
export function fmt(v, digits = 2) {
  if (!isNum(v)) return '—';
  const a = Math.abs(v);
  if (a !== 0 && (a < 1e-3 || a >= 1e6)) return v.toExponential(1);
  return v.toFixed(digits);
}

/** Significant-figure format, for values whose magnitude varies a lot.
 *
 *  Use this, not `fmt`, for anything derived from a measurement rather than
 *  counted. `fmt` takes decimal places, which is right for a frame index and
 *  wrong for a rate: at 0.107 µm/px and 2 s/frame, one pixel per frame is
 *  3.21 µm/min, so "14.47 µm/min" claimed a resolution 321 times finer than
 *  the smallest change the data can register. It also cannot format a bracket
 *  whose ends differ in magnitude — "0.0034 – 0.1738" gave two significant
 *  figures to one end and four to the other.
 *
 *  Trailing zeros are deliberately kept: 1.50 and 1.5 say different things
 *  about how well a value is known, and the zero is what carries that.
 *
 *  A TWIN OF THIS FUNCTION LIVES IN `kymograph-viewer/src/app.js`, and the two
 *  must round one number the same way or the two viewers report the same
 *  measurement differently. THE RULE is what matches: same branch structure,
 *  same thresholds, same digit arithmetic, same six-decimal cap. THE TEXT does
 *  not — the identifiers differ, and so does the finiteness guard, `isNum(v)`
 *  here against `Number.isFinite(value)` there. Those two are behaviourally
 *  identical only because `isNum` is `typeof v === 'number' && Number.isFinite(v)`
 *  and `Number.isFinite` does not coerce; change `isNum` and this twin moves
 *  without a character of it changing.
 *
 *  `viewer/fmtsig-twins-check.mjs` is what holds them together: it evaluates
 *  both twins over a shared corpus and compares their normalised shape, and it
 *  fails if either one moves alone.
 *
 *  They cannot share a module today, and the obstacle is not laziness:
 *  `kymograph-viewer/build.mjs` rejects its source outright if it contains the
 *  word `import` or `export` — it concatenates one self-contained classic
 *  script and does not walk a module graph at all, where `viewer/build.mjs`
 *  flattens a seventeen-module ES graph. Sharing would mean giving the
 *  kymograph bundler this one's whole machinery — dependency ordering, cycle
 *  detection, duplicate top-level-name detection — to de-duplicate ten lines,
 *  and coupling two separately shipped offline artifacts in the process. If you
 *  edit this, edit that. */
export function fmtSig(v, sig = 3) {
  if (!isNum(v)) return '—';
  if (v === 0) return '0';
  const a = Math.abs(v);
  if (a < 1e-3 || a >= 1e6) return v.toExponential(sig - 1);
  const digits = Math.max(0, sig - 1 - Math.floor(Math.log10(a)));
  return v.toFixed(Math.min(digits, 6));
}

export function fmtInt(v) {
  return isNum(v) ? String(Math.round(v)) : '—';
}

/** Seconds → compact `m:ss.s` above a minute, plain seconds below. */
export function fmtTime(s) {
  if (!isNum(s)) return '—';
  if (s < 60) return s.toFixed(1) + ' s';
  const m = Math.floor(s / 60);
  const rem = s - m * 60;
  return m + ':' + (rem < 10 ? '0' : '') + rem.toFixed(1);
}

export function fmtBytes(b) {
  if (!isNum(b)) return '—';
  if (b < 1024) return b + ' B';
  if (b < 1024 * 1024) return (b / 1024).toFixed(0) + ' kB';
  return (b / 1048576).toFixed(1) + ' MB';
}

/** Median of a plain array of finite numbers. Returns NaN when empty. */
export function median(values) {
  const v = values.filter(isNum).sort((a, b) => a - b);
  if (!v.length) return NaN;
  const m = v.length >> 1;
  return v.length % 2 ? v[m] : 0.5 * (v[m - 1] + v[m]);
}

export function quantile(sorted, q) {
  if (!sorted.length) return NaN;
  const pos = clamp(q, 0, 1) * (sorted.length - 1);
  const lo = Math.floor(pos);
  const hi = Math.ceil(pos);
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo);
}

/** Can this document deliver a file to the filesystem? `'yes'`, `'no'` or
 *  `'unknown'`.
 *
 *  There is no API that answers this, and the failure is silent: a sandboxed
 *  iframe without `allow-downloads` discards an `<a download>` click without
 *  throwing and without firing any event, so a try/catch sees success.
 *  Observed in headless Chromium:
 *
 *      frame                                      frameElement   downloads
 *      -----------------------------------------  -------------  ---------
 *      top-level document                         null           yes
 *      iframe, no sandbox attribute               readable       yes
 *      iframe sandbox="allow-scripts"             null           NO
 *      iframe sandbox="… allow-same-origin"       readable       per tokens
 *      iframe sandbox="… allow-downloads"         null           yes
 *
 *  Rows 3 and 5 are indistinguishable from inside — `window.frameElement` is
 *  null in both — so a sandboxed viewer genuinely cannot know, and the third
 *  value is not defensive padding. Claude Science runs this HTML sandboxed
 *  in-app (`docs/ARCHITECTURE.md` §Surfaces), which is exactly that case.
 */
export function downloadSupport() {
  if (window.top === window.self) return 'yes';
  let frame = null;
  try {
    frame = window.frameElement;
  } catch (err) {
    return 'unknown';                 // cross-origin parent: nothing readable
  }
  if (!frame) return 'unknown';        // opaque-origin frame: see rows 3 and 5
  const sandbox = frame.getAttribute('sandbox');
  if (sandbox === null) return 'yes';  // framed but unsandboxed
  return sandbox.split(/\s+/).indexOf('allow-downloads') >= 0 ? 'yes' : 'no';
}

/** Attempt a client-side download. Returns what is actually known about the
 *  outcome: `'saved'`, `'unverified'` (attempted, delivery unobservable) or
 *  `'blocked'`. Callers must offer another way out for anything but `'saved'`,
 *  because a curator who is told "saved" and was not has lost the work. */
export function downloadBlob(blob, filename, deferRevoke) {
  const support = downloadSupport();
  if (support === 'no') return 'blocked';
  let url = null;
  let a = null;
  try {
    url = URL.createObjectURL(blob);
    a = el('a', { href: url, download: filename });
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    if (deferRevoke) deferRevoke(url);
    else setTimeout(() => URL.revokeObjectURL(url), 4000);
  } catch (err) {
    if (a && a.parentNode) a.parentNode.removeChild(a);
    if (url !== null) URL.revokeObjectURL(url);
    return 'blocked';
  }
  return support === 'yes' ? 'saved' : 'unverified';
}

/** Size a canvas to its CSS box at device resolution. Returns true on change. */
export function fitCanvas(canvas, cssW, cssH) {
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = Math.max(1, Math.round(cssW * dpr));
  const h = Math.max(1, Math.round(cssH * dpr));
  if (canvas.width === w && canvas.height === h) return false;
  canvas.width = w;
  canvas.height = h;
  return true;
}

export function dprOf() {
  return Math.min(window.devicePixelRatio || 1, 2);
}

/**
 * Marks a value the viewer computed from a track's own points rather than read
 * from the result document. Without it a derived 1.13 µm/min and a measured
 * 15.71 read identically, which is the whole difference between "we found this"
 * and "we worked this out because nobody told us".
 *
 * Shared by the detail panel and the track table on purpose. One fact must not
 * wear two glyphs depending on which surface you are looking at, and two
 * private copies of a character are exactly the kind of thing that drifts.
 */
export const DERIVED_MARK = '†';
