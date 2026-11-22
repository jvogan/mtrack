// Shared by the results gate and the screenshot run. All geometry is in
// viewport pixels, outside the scrolling drawer and handoff contents.
export function measurePanel() {
  const root = document.querySelector('.mk-app');
  const scroller = document.scrollingElement;
  const status = root.querySelector('.mk-statusline');
  const statusRect = status.getBoundingClientRect();
  const visible = (node) => {
    if (node.closest('.mk-sr-only, [hidden]') || !node.checkVisibility({ visibilityProperty: true })) return false;
    const r = node.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.right > 0 && r.left < innerWidth && r.bottom > 0 && r.top < innerHeight;
  };
  const label = (node) => (node.getAttribute('aria-label') || node.textContent || node.tagName).trim().slice(0, 70);
  const controlSelector = 'button, input, select, summary, a[href], textarea';
  const controls = [...root.querySelectorAll(controlSelector)].filter(visible);
  const topRight = [...controls, ...root.querySelectorAll('canvas')].filter(visible)
    .filter((node) => {
      const r = node.getBoundingClientRect();
      return r.right > innerWidth - 100 && r.top < 40;
    }).map(label);
  const notice = controls.filter((node) => {
    const r = node.getBoundingClientRect();
    return r.left >= innerWidth - 360 && r.top >= innerHeight - 110;
  }).map(label);
  const small = [];
  const words = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let node = words.nextNode(); node; node = words.nextNode()) {
    const parent = node.parentElement;
    if (!node.textContent.trim() || !visible(parent)) continue;
    const range = new Range();
    range.selectNodeContents(node);
    const r = range.getBoundingClientRect();
    const owner = parent.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    if (Math.min(r.right, owner.right) > innerWidth - 100 && r.top < 40) topRight.push(label(parent));
    if (parseFloat(getComputedStyle(parent).fontSize) < 13) small.push(label(parent));
  }
  const statusOutside = [...status.querySelectorAll('*')].filter(visible).filter((node) => {
    const r = node.getBoundingClientRect();
    return r.left < statusRect.left - 0.5 || r.right > statusRect.right + 0.5 ||
      r.top < statusRect.top - 0.5 || r.bottom > statusRect.bottom + 0.5;
  }).map(label);
  return {
    scroll: [scroller.scrollWidth - scroller.clientWidth, scroller.scrollHeight - scroller.clientHeight],
    topRight, notice, small, statusOutside,
    status: status.innerText.replace(/\s+/g, ' ').trim(),
    draft: visible(root.querySelector('.mk-draft-bar')),
    picked: visible(root.querySelector('.mk-pick')),
    moving: root.querySelector('.mk-projection').hasAttribute('data-moving'),
  };
}

export async function checkClockWording(page, check, timeTitle, suffix = '') {
  const wording = await page.evaluate(() => {
    const root = document.querySelector('.mk-app');
    const proto = CanvasRenderingContext2D.prototype;
    const fillText = proto.fillText;
    const axis = [];
    const timeTicks = [];
    const drawn = [];
    proto.fillText = function (value, x, y, ...args) {
      drawn.push(value);
      if (this.canvas.matches('.mk-kymograph')) {
        if (String(value).startsWith('time ')) axis.push(value);
        if (this.textAlign === 'right' && x === 61) timeTicks.push({ value, y });
      }
      return fillText.call(this, value, x, y, ...args);
    };
    try { window.dispatchEvent(new Event('resize')); } finally { proto.fillText = fillText; }
    const fields = [...root.querySelectorAll('.mk-endpoints label')].filter(
      (label) => /^(Start|End) frame\b/.test(label.firstElementChild.textContent),
    );
    const attributes = [...root.querySelectorAll('*')].flatMap((node) =>
      ['aria-label', 'title', 'placeholder', 'alt'].map((name) => node.getAttribute(name)));
    return {
      axis: [...new Set(axis)],
      firstTimeTick: timeTicks.sort((a, b) => a.y - b.y)[0]?.value,
      frameFields: fields.map((label) => label.firstElementChild.textContent),
      accessibleFields: fields.map((label) => label.control.getAttribute('aria-label')),
      interval: [...root.querySelectorAll('.mk-context dt')]
        .map((node) => node.textContent).filter((label) => label.startsWith('Frame interval')),
      banned: [root.textContent, ...attributes, ...drawn].some((value) => /\bloaded view\b/i.test(value)),
    };
  });
  check(wording.axis.length === 1 && wording.axis[0] === timeTitle && wording.firstTimeTick === '0',
    'the plot draws "' + timeTitle + '" from zero: ' + JSON.stringify(wording.axis));
  const endpoints = ['Start frame' + suffix, 'End frame' + suffix].join('|');
  check(wording.frameFields.join('|') === endpoints && wording.accessibleFields.join('|') === endpoints &&
    wording.interval.join('|') === 'Frame interval' + suffix,
  'the endpoint and interval labels describe their frames: ' + JSON.stringify(wording));
  check(!wording.banned, 'the page uses plain words for its frame selection');
}

// The three tabs share one drawer. Its rail button supplies the first
// click in the short layout, where closed tabs are off the stage.
export async function openPane(scope, name) {
  const tab = scope.locator('#mk-tab-' + name.toLowerCase());
  if (await scope.locator('#mk-pane-' + name.toLowerCase()).isVisible()) return;
  if (!(await tab.isVisible())) await scope.locator('.mk-rail-drawer').click();
  if (!(await scope.locator('#mk-pane-' + name.toLowerCase()).isVisible())) await tab.click();
}

export async function openLayers(scope) {
  const button = scope.getByRole('button', { name: 'Layers', exact: true });
  if (await button.getAttribute('aria-expanded') !== 'true') await button.click();
}

export async function closePane(scope) {
  const layers = scope.getByRole('button', { name: 'Layers', exact: true });
  if (await layers.getAttribute('aria-expanded') === 'true') await layers.click();
  const close = scope.locator('.mk-drawer-toggle');
  if (await close.isVisible()) await close.click();
}
