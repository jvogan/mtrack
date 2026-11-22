// Expand: the side panel takes about 60% of the window, so the plots and the
// tables have room for two columns; Restore returns the panel to its usual
// width. Not "Collapse": the toolbar's "Collapse the side panel" hides it. The class on `.body` is the whole change: the stage and the side
// panel each have a ResizeObserver (stage.js, app.js) that redraws them at the
// new width, so the movie keeps playing and keeps its aspect, and the plot
// canvases are drawn again at device-pixel resolution.
//
// The page keeps no session state anywhere (no storage, no URL hash), so the
// choice lasts until the page is reloaded and is not restored after.
//
// Below 900 px the panel is already the full width under the movie and the
// button is hidden (style.css, "plots and expand").

import { el } from './util.js';

/** The class on the `.body` grid while the panel is widened. */
export const EXPANDED_CLASS = 'mt-expanded';

/**
 * Put the Expand button at the right end of the tab bar.
 * @param {HTMLElement} tabBar the `.tabbar` row
 * @param {HTMLElement} body the `.body` grid holding the stage and the panel
 */
export function installExpand(tabBar, body) {
  let on = false;
  // An arrow to the panel's edge: leftwards to widen, rightwards to narrow.
  // A glyph, as the toolbar's own icons are, so the page needs no SVG.
  const icon = el('span', { class: 'ico', 'aria-hidden': 'true', text: '⇤' });
  // The word shows where the tab row has room for it (style.css); the
  // accessible name starts with the same word.
  const text = el('span', { class: 'lbl', text: 'Expand' });
  const btn = el('button', { class: 'expand-btn', type: 'button' }, [icon, text]);
  function set(next) {
    on = !!next;
    body.classList.toggle(EXPANDED_CLASS, on);
    btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    btn.setAttribute('aria-label', on ? 'Restore panel width' : 'Expand');
    text.textContent = on ? 'Restore' : 'Expand';
    btn.title = on ? 'Narrow the panel to its usual width' : 'Widen the panel for plots and tables';
    icon.textContent = on ? '⇥' : '⇤';
  }
  set(false);
  btn.addEventListener('click', () => set(!on));
  tabBar.appendChild(btn);
  return { set, isExpanded: () => on };
}
