// WebSocket panel: connections and their frames.
import { h, icon, iconButton, button, act, batched, tabs, searchBox, bytes, clock, kv, pretty, copy, fail } from './ui.js';
import { headerList } from './network.js';

const OPCODES = { 0: 'continuation', 1: 'text', 2: 'binary', 8: 'close', 9: 'ping', 10: 'pong' };

export function createWebSocket(app) {
  const sockets = new Map();
  let open = null, frames = [], dir = 'all', query = '';
  const list = h('div.sockets'), detail = h('div.view', { hidden: true });
  const listView = h('div.view', h('div.toolbar', iconButton('clear', 'Clear log', act(() => app.tab('ws.clear'))), h('strong.grow', 'WebSocket connections')), list);
  const el = h('div.network', listView, detail);

  const draw = batched(() => {
    list.replaceChildren(...(sockets.size ? [...sockets.values()].map(s => h('button.socket', { onclick: () => show(s.id) },
      h(`i.state.${s.state}`), h('span.name', h('b', s.url), h('small', `${s.state}, opened ${clock(s.created)}`), s.error && h('small.error', s.error)),
      h('span.counts', `${s.sent} sent, ${s.received} received`))) : [h('p.none',
      'No WebSocket connections recorded. Chrome only reports connections opened while the tab is being inspected, so reload the page to catch existing ones.',
      button('Reload page', act(() => app.tab('page.reload'))))]));
    if (open && sockets.has(open)) head();
    app.render();
  });

  const frameList = h('div.frames', { role: 'log' }), title = h('strong.grow'), state = h('i.state'), headerBox = h('details.others', h('summary', 'Handshake'));
  function head() {
    const s = sockets.get(open);
    title.textContent = s.url;
    state.className = `state ${s.state}`;
    state.title = s.state;
  }
  const matches = f => (dir === 'all' || f.dir === dir) && (!query || (f.data || '').toLowerCase().includes(query));
  function row(f) {
    const text = f.opcode === 2 ? hex(f.data) : f.data;
    const body = h('pre.code', { hidden: true });
    const line = h('button.frame-line', {
      'aria-expanded': 'false',
      onclick: () => {
        body.hidden = !body.hidden;
        line.setAttribute('aria-expanded', !body.hidden);
        if (!body.childNodes.length) body.append(pretty(text), f.clipped ? '\n… truncated' : '');
      },
    }, h('b', { 'aria-label': f.dir }, icon({ sent: 'up', received: 'down', error: 'close' }[f.dir])), h('span.data', text.slice(0, 300) || `(${OPCODES[f.opcode] || 'empty'})`),
      h('small', `${f.opcode === 1 ? '' : `${OPCODES[f.opcode] || f.opcode} `}${bytes(f.size)}`), h('time', clock(f.ts)));
    return h(`div.frame.${f.dir}`, line, body, iconButton('copy', 'Copy message', () => copy(text, 'Message copied')));
  }
  function hex(base64) {
    let raw = '';
    try { raw = atob(base64.slice(0, 4000)); } catch { return base64; }
    return [...raw].map(c => c.charCodeAt(0).toString(16).padStart(2, '0')).join(' ');
  }
  let queue = [];
  const flush = batched(() => {
    const stick = frameList.scrollHeight - frameList.scrollTop - frameList.clientHeight < 60;
    frameList.querySelector('.none')?.remove();
    frameList.append(...queue.filter(matches).map(row));
    queue = [];
    while (frameList.childElementCount > 500) frameList.firstChild.remove();
    if (!frameList.childElementCount) frameList.append(h('p.none', frames.length ? 'No messages match.' : 'No messages yet.'));
    if (stick) frameList.scrollTop = frameList.scrollHeight;
  });
  const rebuild = () => { frameList.replaceChildren(); queue = [...frames]; flush(); };
  const chips = tabs([['all', 'All'], ['sent', 'Sent'], ['received', 'Received'], ['error', 'Errors']], id => { dir = id; rebuild(); }, 'Direction');
  chips.select('all', true);
  function hide() { open = null; detail.hidden = true; listView.hidden = false; }
  detail.append(h('div.toolbar', iconButton('back', 'Back to connections', hide), state, title, iconButton('copy', 'Copy URL', () => copy(sockets.get(open).url, 'URL copied'))),
    h('div.toolbar', chips, searchBox('Filter messages', v => { query = v; rebuild(); })), headerBox, frameList);

  async function show(id) {
    open = id;
    try {
      const s = await app.tab('ws.frames', { id });
      frames = s.frames;
      headerBox.replaceChildren(h('summary', 'Handshake'), kv([['URL', s.url], ['Status', s.status], ['Opened', clock(s.created)], ['Closed', s.closed && clock(s.closed)], ['Error', s.error]]),
        h('h3', 'Response headers'), headerList(s.resHeaders), h('h3', 'Request headers'), headerList(s.reqHeaders));
    } catch (error) { open = null; return fail(error); }
    head();
    listView.hidden = true;
    detail.hidden = false;
    rebuild();
  }
  function load(items) {
    sockets.clear();
    for (const s of items) sockets.set(s.id, s);
    draw();
  }

  return {
    el,
    badge: () => [...sockets.values()].filter(s => s.state === 'open').length,
    onTab(session) { hide(); load(session?.websocket || []); },
    onEvent(event, data) {
      if (event === 'ws.update') { sockets.set(data.id, data); draw(); }
      else if (event === 'ws.frame' && data.id === open) {
        if (frames.some(f => f.seq === data.frame.seq)) return;
        frames.push(data.frame);
        queue.push(data.frame);
        flush();
      } else if (event === 'ws.cleared') { load(data); frames = []; rebuild(); }
      else if (event === 'logs.navigated') { hide(); load([]); }
    },
  };
}
