// Small DOM toolkit. Text always goes through text nodes, never innerHTML:
// nearly everything shown here is controlled by the inspected page.
const SVG = 'http://www.w3.org/2000/svg';
const ICONS = {
  browser: 'M3 6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM3 9h18M7 6.5h.01M10 6.5h.01',
  elements: 'm8 7-5 5 5 5M16 7l5 5-5 5M13.5 5l-3 14',
  console: 'M4 5h16v14H4zM7.5 9l3 3-3 3M13 15h4',
  network: 'M7 20V5M7 5 3.5 8.5M7 5l3.5 3.5M17 4v15M17 19l-3.5-3.5M17 19l3.5-3.5',
  storage: 'M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zM4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3',
  websocket: 'M8 12h8M5 8.5a5 5 0 0 0 0 7M19 8.5a5 5 0 0 1 0 7M2.5 6a9 9 0 0 0 0 12M21.500 6a9 9 0 0 1 0 12',
  device: 'M8 2h8a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2zM11 18.500h2',
  settings: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 4.500v5M9 14.500v5',
  back: 'M15 5l-7 7 7 7', forward: 'M9 5l7 7-7 7', down: 'M6 9l6 6 6-6', up: 'M6 15l6-6 6 6',
  reload: 'M20 11a8 8 0 1 0-2.300 6.300M20 4v7h-7', plus: 'M12 5v14M5 12h14', close: 'M6 6l12 12M18 6 6 18',
  copy: 'M9 9h11v11H9zM5 15H4V4h11v1', search: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM16 16l5 5',
  clear: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM5.700 5.700l12.600 12.600', open: 'M14 4h6v6M20 4l-9 9M18 14v6H4V6h6',
  trash: 'M4 7h16M9 7V4h6v3M6 7l1 14h10l1-14M10 11v6M14 11v6', play: 'M7 4l13 8-13 8z', stop: 'M6 6h12v12H6z',
  pick: 'M4 4h16v7M4 4v16h7M13 13l7 3-3 1-1 3z', edit: 'M4 20h4L19 9l-4-4L4 16zM13 7l4 4', check: 'M5 12l5 5L20 7',
};

export function icon(name) {
  const svg = document.createElementNS(SVG, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('class', 'icon');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(SVG, 'path');
  path.setAttribute('d', ICONS[name]);
  svg.append(path);
  return svg;
}

/** h('div.a.b', {title, onclick, hidden}, ...children) */
export function h(spec, props, ...children) {
  if (props instanceof Node || typeof props === 'string' || Array.isArray(props)) { children.unshift(props); props = null; }
  const [tag, ...classes] = spec.split('.');
  const el = document.createElement(tag || 'div');
  if (classes.length) el.className = classes.join(' ');
  if (tag === 'button') el.type = 'button';
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null) continue;
    if (key.startsWith('on')) el.addEventListener(key.slice(2), value);
    else if (key === 'dataset') Object.assign(el.dataset, value);
    else if (key in el && key !== 'list' && key !== 'form') el[key] = value;
    else el.setAttribute(key, value === true ? '' : value);
  }
  el.append(...children.flat(Infinity).filter(c => c !== null && c !== undefined && c !== false));
  return el;
}

export const iconButton = (name, label, onclick, extra = {}) =>
  h('button.icon-btn', { title: label, 'aria-label': label, onclick, ...extra }, icon(name));

export const button = (label, onclick, cls = '') => h(`button.btn${cls && '.' + cls}`, { onclick }, label);

/** Runs an async action from a control: disables it meanwhile, reports failure. */
export function act(fn) {
  return async event => {
    const el = event?.currentTarget;
    if (el?.disabled) return;
    const lock = el instanceof HTMLButtonElement;
    if (lock) el.disabled = true;
    try { await fn(event); } catch (error) { fail(error); } finally { if (lock) el.disabled = false; }
  };
}

export function toast(message, { hint = '', kind = '' } = {}) {
  const box = document.getElementById('toasts');
  while (box.children.length > 2) box.firstChild.remove();
  const el = h(`div.toast${kind && '.' + kind}`, h('div', message), hint && h('small', hint));
  el.addEventListener('click', () => el.remove());
  box.append(el);
  setTimeout(() => el.remove(), kind === 'error' ? 7000 : 2600);
}

export function fail(error) {
  if (!error?.code) console.error(error);
  toast(error?.message || String(error), { hint: error?.hint, kind: 'error' });
}

/** Modal sheet. body(close) returns nodes. Resolves with the value given to close(). */
export function sheet(title, body, { wide = false } = {}) {
  return new Promise(resolve => {
    let result;
    const dialog = h(`dialog.sheet${wide ? '.wide' : ''}`, { 'aria-label': title });
    const close = value => { result = value; dialog.close(); };
    dialog.append(
      h('header', h('h2', title), iconButton('close', 'Close', () => close())),
      h('div.sheet-body', body(close)));
    dialog.addEventListener('click', e => { if (e.target === dialog) close(); });
    dialog.addEventListener('close', () => { dialog.remove(); resolve(result); });
    document.body.append(dialog);
    dialog.showModal();
  });
}

export const confirmAction = (title, detail, verb) => sheet(title, close => [
  h('p', detail),
  h('div.actions', button('Keep', () => close(false)), button(verb, () => close(true), 'danger')),
]).then(Boolean);

/** Edits a few text fields. Returns an object or undefined when dismissed. */
export function editFields(title, fields, verb = 'Save') {
  return sheet(title, close => {
    const inputs = fields.map(f => h(f.multiline ? 'textarea' : 'input', {
      value: f.value ?? '', readOnly: f.readOnly, rows: f.multiline ? 7 : null, autocapitalize: 'off',
      autocomplete: 'off', spellcheck: false, 'aria-label': f.label, className: 'mono',
    }));
    return h('form.fields', {
      onsubmit: e => { e.preventDefault(); close(Object.fromEntries(fields.map((f, i) => [f.name, inputs[i].value]))); },
    }, fields.map((f, i) => h('label', h('span', f.label), inputs[i])),
      h('div.actions', button('Cancel', () => close()), h('button.btn.primary', { type: 'submit' }, verb)));
  });
}

export async function copy(text, what = 'Copied') {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const area = h('textarea', { value: text });
    document.body.append(area);
    area.select();
    const ok = document.execCommand('copy');
    area.remove();
    if (!ok) return toast('The browser did not allow copying', { kind: 'error' });
  }
  toast(what);
}

export function tabs(items, onselect, label) {
  const buttons = items.map(([id, text]) => h('button', { role: 'tab', dataset: { id }, onclick: () => select(id) }, text));
  const el = h('div.subtabs', { role: 'tablist', 'aria-label': label }, buttons);
  function select(id, silent) {
    for (const b of buttons) b.setAttribute('aria-selected', b.dataset.id === id);
    el.dataset.value = id;
    buttons.find(b => b.dataset.id === id)?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    if (!silent) onselect(id);
  }
  el.select = select;
  return el;
}

export const searchBox = (placeholder, oninput) => h('label.search', icon('search'), h('input', {
  type: 'search', placeholder, 'aria-label': placeholder, autocapitalize: 'off', autocomplete: 'off',
  spellcheck: false, oninput: e => oninput(e.target.value.trim().toLowerCase()),
}));

export const empty = (title, text, ...actions) =>
  h('div.empty', h('h2', title), text && h('p', text), actions.length ? h('div.actions', actions) : null);

export const toggle = (label, checked, onchange, detail) => h('label.toggle',
  h('span', label, detail && h('small', detail)),
  h('input', { type: 'checkbox', role: 'switch', checked, onchange }));

export const kv = rows => h('dl.kv', rows.filter(r => r[1] !== null && r[1] !== undefined && r[1] !== '')
  .map(([k, v]) => h('div', h('dt', k), h('dd', v instanceof Node ? v : String(v)))));

export const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

export function bytes(n) {
  if (!n) return '0 B';
  const unit = Math.min(4, Math.floor(Math.log(n) / Math.log(1024)));
  return `${(n / 1024 ** unit).toFixed(unit && n / 1024 ** unit < 100 ? 1 : 0)} ${['B', 'kB', 'MB', 'GB', 'TB'][unit]}`;
}
export const ms = n => n === null || n === undefined ? '' : n < 1000 ? `${Math.round(n)} ms` : n < 60000 ? `${(n / 1000).toFixed(2)} s` : `${(n / 60000).toFixed(1)} min`;
export const clock = ts => {
  const d = new Date(ts);
  return `${d.toTimeString().slice(0, 8)}.${String(d.getMilliseconds()).padStart(3, '0')}`;
};

export function pretty(text) {
  const t = text.trim();
  if (/^[[{]/.test(t) && t.length < 500000) { try { return JSON.stringify(JSON.parse(t), null, 2); } catch { /* not JSON */ } }
  return text;
}

/** Runs fn at most once per frame. Falls back to a timer when hidden. */
export function batched(fn) {
  let queued = false;
  return () => {
    if (queued) return;
    queued = true;
    (document.hidden ? cb => setTimeout(cb, 100) : requestAnimationFrame)(() => { queued = false; fn(); });
  };
}
