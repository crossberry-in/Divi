// Settings: connection choices, diagnostics and the backend log.
import { h, button, act, toggle, kv, copy, iconButton } from './ui.js';
import { stepList } from './connect.js';

export function createSettings(app, connectView) {
  const link = h('section.card'), log = h('pre.code.logtail'), results = h('div');
  const save = key => async value => { app.settings = await app.call('settings.set', { [key]: value }); };
  const option = (key, label, detail) => {
    const el = toggle(label, false, act(e => save(key)(e.target.checked)), detail);
    return { el, input: el.querySelector('input') };
  };
  const auto = option('auto_connect', 'Connect automatically', 'Find the phone and reconnect without asking');
  const preserve = option('preserve_log', 'Preserve logs', 'Keep console, network and WebSocket entries when a page navigates');
  const loadLog = async () => { log.textContent = (await app.call('log.tail')).join('\n') || 'The log is empty.'; log.scrollTop = log.scrollHeight; };
  const el = h('div.scroll.pad.settings', link,
    h('section.card', h('h3', 'Behaviour'), auto.el, preserve.el),
    h('section.card', h('header', h('h3', 'Diagnostics'), button('Run checks', act(async () => {
      results.replaceChildren(h('p.dim', 'Testing each layer…'));
      const r = await app.call('link.diagnostics');
      results.replaceChildren(stepList(r.checks), h('h3', 'Last connection attempt'), stepList(r.steps));
    }))), results),
    h('section.card', h('header', h('h3', 'Backend log'), button('Load', act(loadLog)), iconButton('copy', 'Copy log', () => copy(log.textContent))), log),
    h('section.card', h('h3', 'Privacy'), h('p.dim', 'Everything stays on this phone. The server listens on 127.0.0.1 only and needs your access key. Cookies, headers and pairing codes are never written to the log.')));

  const picker = (label, options, value, onchange) => h('label', h('span', label), h('select.mono', { onchange: act(e => onchange(e.target.value)) },
    options.map(([v, t]) => h('option', { value: v, selected: v === value }, t))));

  function onState() {
    if (!el.isConnected && link.childElementCount) return;
    if (link.contains(document.activeElement) && document.activeElement.tagName === 'SELECT') return;
    const s = app.status, ready = s.devices.filter(d => d.state === 'device');
    link.replaceChildren(...[h('header', h('h3', 'Connection'), h(`em.tag${app.connected ? '.live' : '.warn'}`, app.connected ? 'Connected' : 'Not connected')),
      h('p', s.message, s.hint && h('small.dim.block', s.hint)),
      app.connected && kv([['Device', s.device], ['Found by', s.method], ['Address', s.serial], ['Browser', s.browser.Browser], ['Local CDP port', s.port], ['adb', s.adb.version], ['Reconnects', s.reconnects]]),
      h('div.fields', ready.length > 1 && picker('Device', ready.map(d => [d.serial, `${d.info.model || ''} ${d.serial}`.trim()]), s.serial, v => app.call('link.selectDevice', { serial: v })),
        s.sockets.length > 1 && picker('Browser to debug', s.sockets.map(x => [x, x]), s.socket, v => app.call('link.selectSocket', { socket: v }))),
      h('div.actions', button('Reconnect', act(() => app.call('link.reconnect'))), button('Pair a phone', () => connectView.openPairing()), button('Connect by address', () => connectView.openConnect())),
      s.serial && h('div.actions', Object.entries(s.packages).map(([pkg, name]) => button(`Open ${name}`, act(() => app.call('link.openChrome', { package: pkg })))))].filter(Boolean));
    auto.input.checked = app.settings.auto_connect;
    preserve.input.checked = app.settings.preserve_log;
  }
  return { el, onState, show: onState };
}
