// Network panel: live request list with a detail view per request.
import { h, iconButton, button, act, batched, tabs, searchBox, bytes, ms, clock, kv, pretty, copy, fail, empty, plural } from './ui.js';

const FILTERS = { all: null, fetch: ['XHR', 'Fetch'], js: ['Script'], css: ['Stylesheet'], img: ['Image'], doc: ['Document'], other: [] };
const NAMED = new Set(Object.values(FILTERS).flat().filter(Boolean));
const FILTER_LABELS = [['all', 'All'], ['fetch', 'Fetch/XHR'], ['js', 'JS'], ['css', 'CSS'], ['img', 'Images'], ['doc', 'Documents'], ['other', 'Other']];
const SENSITIVE = /^(cookie|set-cookie|authorization|proxy-authorization|x-api-key|x-auth-token|x-csrf-token)$/i;

export function headerList(headers) {
  return kv(Object.entries(headers || {}).sort(([a], [b]) => a.localeCompare(b)).map(([k, v]) => {
    if (!SENSITIVE.test(k)) return [k, v];
    const el = h('button.secret', { onclick: () => el.replaceWith(h('span', v)) }, 'Hidden. Tap to show.');
    return [k, el];
  }));
}

function parts(url) {
  try {
    const u = new URL(url);
    if (u.protocol === 'data:') return { name: url.slice(0, 60), host: 'data URL' };
    return { name: (u.pathname.split('/').filter(Boolean).pop() || u.host) + u.search, host: u.host };
  } catch { return { name: url, host: '' }; }
}

export function createNetwork(app) {
  const entries = new Map(), rows = new Map(), dirty = new Set();
  let filter = 'all', query = '', open = null;
  const list = h('div.requests', { role: 'list' }), summary = h('footer.summary');
  const preserve = h('input', { type: 'checkbox', onchange: act(async e => { app.settings = await app.call('settings.set', { preserve_log: e.target.checked }); }) });
  const chips = tabs(FILTER_LABELS, id => { filter = id; rebuild(); }, 'Request type');
  chips.select('all', true);
  const listView = h('div.view',
    h('div.toolbar', iconButton('clear', 'Clear requests', act(() => app.tab('network.clear'))), searchBox('Filter URL', v => { query = v; rebuild(); }),
      h('label.check', preserve, 'Preserve log')),
    chips, h('div.request.head', { 'aria-hidden': 'true' }, h('span', 'Name'), h('span', 'Status'), h('span', 'Type'), h('span', 'Size'), h('span', 'Time')),
    list, summary);
  const detail = h('div.view', { hidden: true });
  const el = h('div.network', listView, detail);

  const matches = e => (filter === 'all' || (filter === 'other' ? !NAMED.has(e.type) : FILTERS[filter].includes(e.type))) &&
    (!query || `${e.method} ${e.url} ${e.status ?? ''}`.toLowerCase().includes(query));
  const status = e => e.state === 'failed' ? (e.canceled ? 'canceled' : 'failed') : e.status ?? 'pending';

  function row(e) {
    const { name, host } = parts(e.url), bad = e.state === 'failed' || e.status >= 400;
    return h(`button.request${bad ? '.bad' : ''}${e.state === 'pending' ? '.pending' : ''}`, { onclick: () => show(e.id), title: e.url },
      h('span.name', h('b', name), h('small', `${e.method} ${host}`)),
      h('span.st', String(status(e))), h('span', e.type), h('span', e.cached ? e.cached : bytes(e.size)), h('span', ms(e.duration) || '…'));
  }
  const flush = batched(() => {
    const stick = list.scrollHeight - list.scrollTop - list.clientHeight < 60;
    for (const id of dirty) {
      const e = entries.get(id);
      if (!e || !matches(e)) { rows.get(id)?.remove(); rows.delete(id); continue; }
      const fresh = row(e), old = rows.get(id);
      if (old) old.replaceWith(fresh); else list.append(fresh);
      rows.set(id, fresh);
    }
    dirty.clear();
    list.querySelector('.none')?.remove();
    if (!rows.size) list.append(h('p.none', entries.size ? 'No requests match this filter.' : 'Waiting for requests. Reload the page to record its loading.',
      !entries.size && button('Reload page', act(() => app.tab('page.reload')))));
    if (stick) list.scrollTop = list.scrollHeight;
    const shown = [...entries.values()].filter(matches);
    summary.textContent = `${shown.length} of ${plural(entries.size, 'request')}, ${bytes(shown.reduce((n, e) => n + e.size, 0))} transferred`;
  });
  function rebuild() {
    list.replaceChildren();
    rows.clear();
    for (const id of entries.keys()) dirty.add(id);
    flush();
  }
  function update(e) {
    entries.set(e.id, e);
    if (entries.size > 1500) { const [old] = entries.keys(); entries.delete(old); dirty.add(old); }
    dirty.add(e.id);
    flush();
  }

  // -- detail ------------------------------------------------------------------
  function hide() {
    open = null;
    detail.hidden = true;
    listView.hidden = false;
  }
  async function show(id) {
    let e;
    try { e = await app.tab('network.detail', { id }); } catch (error) { return fail(error); }
    open = id;
    const pane = h('div.scroll.pad');
    const pages = { headers, payload, response, timing };
    const bar = tabs([['headers', 'Headers'], ['payload', 'Payload'], ['response', 'Response'], ['timing', 'Timing']], page => pane.replaceChildren(...pages[page](e)), 'Request details');
    detail.replaceChildren(h('div.toolbar', iconButton('back', 'Back to requests', hide), h('strong.grow', parts(e.url).name),
      iconButton('reload', 'Refresh details', () => show(id)), iconButton('copy', 'Copy URL', () => copy(e.url, 'URL copied'))), bar, pane);
    bar.select('headers');
    listView.hidden = true;
    detail.hidden = false;
  }
  const headers = e => [
    kv([['URL', e.url], ['Method', e.method], ['Status', `${status(e)} ${e.statusText || ''}`.trim()], ['Error', e.error], ['Redirected to', e.redirectedTo],
      ['Type', e.type], ['MIME type', e.mime], ['Protocol', e.protocol], ['Remote address', e.remote], ['Served from', e.cached && `${e.cached} cache`],
      ['Started by', [e.initiator, e.initiatorUrl].filter(Boolean).join(' ')], ['Started at', clock(e.started)]]),
    h('h3', 'Response headers'), Object.keys(e.resHeaders).length ? headerList(e.resHeaders) : h('p.dim', 'None received.'),
    h('h3', 'Request headers'), headerList(e.reqHeaders)];
  const payload = e => {
    const query = (() => { try { return [...new URL(e.url).searchParams]; } catch { return []; } })();
    return [query.length ? [h('h3', 'Query parameters'), kv(query)] : null,
      e.postData ? [h('h3', 'Request body'), code(e.postData, e.postClipped)] : null,
      e.postError && h('p.dim', `The request body is not available: ${e.postError}`),
      !query.length && !e.postData && !e.postError && h('p.dim', 'This request has no payload.')].flat().filter(Boolean);
  };
  function code(text, clipped) {
    const shown = pretty(text);
    return h('div', h('div.actions', button('Copy', () => copy(text))), clipped && h('p.dim', 'Only the first part is shown.'), h('pre.code', shown));
  }
  function response(e) {
    const box = h('div', h('p.dim', 'Loading the body…'));
    app.tab('network.body', { id: e.id }).then(r => {
      if (!r.body) return box.replaceChildren(h('p.dim', r.clipped ? `The body is too large to show (${bytes(r.size)}).` : 'The response body is empty.'));
      if (r.mime.startsWith('image/') && (r.base64 || r.mime.includes('svg'))) {
        const src = r.base64 ? `data:${r.mime};base64,${r.body}` : `data:image/svg+xml;charset=utf-8,${encodeURIComponent(r.body)}`;
        const img = h('img.preview', { alt: 'Response image', src });
        const size = h('p.dim', bytes(r.size));
        img.addEventListener('load', () => { size.textContent = `${img.naturalWidth} × ${img.naturalHeight} px, ${bytes(r.size)}`; });
        return box.replaceChildren(img, size);
      }
      if (r.base64) return box.replaceChildren(h('p.dim', `Binary data, ${bytes(r.size)} (${r.mime || 'unknown type'}).`), h('div.actions', button('Copy as Base64', () => copy(r.body))));
      box.replaceChildren(code(r.body, r.clipped));
    }, error => box.replaceChildren(empty(error.message, error.hint)));
    return [box];
  }
  function timing(e) {
    const t = e.timing, out = [kv([['Started', clock(e.started)], ['Total', ms(e.duration) || 'still loading'], ['Size', bytes(e.size)]])];
    if (!t) return [...out, h('p.dim', e.cached ? 'Served from cache, so there is no connection timing.' : 'Chrome reported no phase timing for this request.')];
    const phases = [['Waiting to start', 0, [t.dnsStart, t.connectStart, t.sendStart].find(v => v >= 0) ?? 0], ['DNS lookup', t.dnsStart, t.dnsEnd], ['Connecting', t.connectStart, t.connectEnd],
      ['TLS handshake', t.sslStart, t.sslEnd], ['Sending', t.sendStart, t.sendEnd], ['Waiting for server', t.sendEnd, t.receiveHeadersEnd]].filter(([, a, b]) => a >= 0 && b >= a);
    const last = Math.max(e.duration || 0, t.receiveHeadersEnd);
    if (e.duration) phases.push(['Downloading', Math.min(t.receiveHeadersEnd, last), last]);
    out.push(h('div.phases', phases.map(([name, a, b]) => {
      const bar = h('i');
      bar.style.setProperty('--from', `${a / last * 100}%`);
      bar.style.setProperty('--size', `${Math.max(0.5, (b - a) / last * 100)}%`);
      return h('div', h('span', name), h('span.track', bar), h('span', b - a < 1 ? `${(b - a).toFixed(2)} ms` : ms(b - a)));
    })));
    return out;
  }

  return {
    el,
    show() { preserve.checked = app.settings.preserve_log; },
    onTab(session) {
      entries.clear();
      hide();
      for (const e of session?.network || []) entries.set(e.id, e);
      rebuild();
    },
    onEvent(event, data) {
      if (event === 'network.update') update(data);
      else if (event === 'network.cleared' || event === 'logs.navigated') { entries.clear(); rebuild(); if (open) hide(); }
    },
  };
}
