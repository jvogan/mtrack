// Playback clock. Decoupled from rendering: the clock decides which frame we
// should be on, the stage decides how to draw it.
//
// The transport runs at a viewing rate, BASE_FPS times the chosen speed, not
// at real time: at a 2 s frame interval real time is one frame every two
// seconds. The speed box labels each choice with the real-time multiple that
// rate gives (`speedLabel`), and the frame counter carries experiment time.

export const BASE_FPS = 12;
export const SPEEDS = [0.25, 0.5, 1, 2, 4, 8];

/**
 * A speed choice in the experiment's terms: "12× real time" when the seconds
 * per shown frame are known, frames per second when they are not. A bare "1×"
 * read as real time while the movie ran 12 or 24 times faster than it was
 * acquired, and at a different multiple for every frame interval.
 */
export function speedLabel(speed, secondsPerFrame) {
  const fps = BASE_FPS * speed;
  if (Number.isFinite(secondsPerFrame) && secondsPerFrame > 0) {
    return speedNumber(fps * secondsPerFrame) + '× real time';
  }
  return speedNumber(fps) + ' fps';
}

/** Whole numbers from 10 up, two significant figures below: 96, 12, 8.4, 0.6. */
function speedNumber(v) {
  return v >= 10 ? String(Math.round(v)) : String(Number(v.toPrecision(2)));
}

/** A frame number the timeline can actually show. Non-numbers become 0. */
function clampFrame(f, nFrames) {
  const n = Math.round(Number(f));
  if (!Number.isFinite(n) || n < 0) return 0;
  return n >= nFrames ? Math.max(0, nFrames - 1) : n;
}

export function createPlayer(nFrames, onFrame, onTransportChange, startFrame) {
  // Where the transport *opens*. The movie is untouched: frame 0 is still frame
  // 0 and still one ⏮ away. See `openingFrame` in model.js for the rule.
  let frame = clampFrame(startFrame, nFrames);
  let playing = false;
  let speed = 1;
  let loop = true;
  let last = 0;
  let acc = 0;
  let raf = 0;

  function emit() {
    onFrame(frame);
  }

  function announce() {
    if (onTransportChange) onTransportChange(playing);
  }

  function tick(now) {
    raf = 0;
    if (!playing) return;
    const dt = last ? Math.min(250, now - last) : 0;
    last = now;
    acc += (dt / 1000) * BASE_FPS * speed;
    if (acc >= 1) {
      const step = Math.floor(acc);
      acc -= step;
      let next = frame + step;
      let stopped = false;
      if (next >= nFrames) {
        if (loop) next = next % nFrames;
        else { next = nFrames - 1; playing = false; stopped = true; }
      }
      if (next !== frame) { frame = next; emit(); }
      if (stopped) announce();
    }
    if (playing) raf = requestAnimationFrame(tick);
  }

  return {
    get frame() { return frame; },
    get playing() { return playing; },
    get speed() { return speed; },
    get loop() { return loop; },

    seek(f) {
      const next = clampFrame(f, nFrames);
      if (next === frame) return;
      frame = next;
      acc = 0;
      emit();
    },
    step(delta) {
      let next = frame + delta;
      if (next < 0) next = loop ? nFrames + (next % nFrames) : 0;
      if (next >= nFrames) next = loop ? next % nFrames : nFrames - 1;
      this.seek(next);
    },
    play() {
      if (playing || nFrames < 2) return;
      playing = true;
      last = 0;
      acc = 0;
      if (frame >= nFrames - 1 && !loop) { frame = 0; emit(); }
      raf = requestAnimationFrame(tick);
      announce();
    },
    pause() {
      if (!playing) return;
      playing = false;
      if (raf) { cancelAnimationFrame(raf); raf = 0; }
      announce();
    },
    toggle() { if (playing) this.pause(); else this.play(); },
    setSpeed(s) { speed = s; acc = 0; },
    setLoop(v) { loop = !!v; },
    get fps() { return BASE_FPS * speed; },
  };
}
