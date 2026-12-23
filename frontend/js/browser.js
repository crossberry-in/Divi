// Browser panel: address bar and the real Chrome tab list.
import { h, icon, iconButton, act, button, copy, sheet, toast, searchBox } from './ui.js';

const hostOf = url => { try { return new URL(url).host || url; } catch { return url; } };

/** Tab list shared by the panel and the switcher sheet. */
function tabList(app, { onpick } = {}) {
  let query = '';
  const list = h('ul.tabs'), others = h('div');
  const search = searchBox('Search tabs', value => { query = value; update(); });

  function row(t) {
    const current = t.id === app.selected;
    return h('li', { className: current ? 'current' : '' },
      h('button.tab-main', { onclick: act(async () => { if (t.self) return toast('That is this app. Pick another tab.'); app.select(t.id); onpick?.(); }), 'aria-current': current ? 'true' : 'false' },
        h('span.glyph', (hostOf(t.url).replace(/^www\./, '')[0] || '·').toUpperCase()),
        h('span.tab-text', h('strong', t.title || t.url || 'Untitled'),
          h('small', t.self ? h('b', 'This app · ') : t.attached && h('b.live', current ? 'Inspecting · ' : 'Recording · '), t.url))),
      iconButton('open', 'Show in Chrome', act(() => app.call('tabs.activate', { targetId: t.id }))),
      iconButton('copy', 'Copy URL', () => copy(t.url, 'URL copied')),
      !t.self && iconButton('close', 'Close tab', act(async () => {
        await app.call('tabs.close', { targetId: t.id });
        if (t.id === app.selected) app.select(null);
      })));
  }

  function update() {
    const match = t => !query || `${t.title} ${t.url}`.toLowerCase().includes(query);
    const tabs = app.tabs.filter(match), rest = app.targets.filter(t => !t.tab && match(t));
    list.replaceChildren(...(tabs.length ? tabs.map(row)
      : [h('li.none', query ? `No tab matches “${query}”.` : 'Chrome has no open tabs. Open one with the button above.')]));
    others.replaceChildren(...(rest.length ? [h('details.others', h('summary', `Other targets (${rest.length})`),
      h('ul', rest.map(t => h('li', h('em.tag', t.type.replace('_', ' ')), h('span', t.title || t.url)))))] : []));
  }
  return { search, list, others, update };
}

export function createBrowser(app, connectView) {
  const address = h('input.mono', {
    type: 'text', inputMode: 'url', placeholder: 'Search or enter address', 'aria-label': 'Address', enterkeyhint: 'go',
    autocapitalize: 'off', autocomplete: 'off', spellcheck: false, onfocus: () => address.select(),
  });
  const back = iconButton('back', 'Back', act(() => app.tab('page.step')));
  const forward = iconButton('forward', 'Forward', act(() => app.tab('page.step', { forward: true })));
  const reload = iconButton('reload', 'Reload', act(() => app.tab('page.reload')));
  const go = async () => {
    if (!app.session) return openNew(address.value);
    const r = await app.tab('page.navigate', { url: address.value });
    address.blur();
    if (r.error) toast(`Could not open the page: ${r.error}`, { hint: r.url, kind: 'error' });
  };
  /** Attaches to a blank tab first, so the page's own load is recorded. */
  const openNew = async url => {
    const { id } = await app.call('tabs.new', { url: 'about:blank' });
    await app.select(id);
    if (app.selected !== id || !url || url === 'about:blank') return;
    const r = await app.call('page.navigate', { targetId: id, url });
    if (r.error) toast(`Could not open the page: ${r.error}`, { hint: r.url, kind: 'error' });
  };
  const form = h('form.address', { onsubmit: e => { e.preventDefault(); act(go)(); } }, address,
    h('button.icon-btn', { type: 'submit', 'aria-label': 'Go', title: 'Go' }, icon('forward')));
  const tabs = tabList(app);
  const count = h('h2');
  const version = h('footer.version');
  const connected = h('div.browser',
    h('div.toolbar.wrap', back, forward, reload, form),
    h('div.list-head', count, tabs.search, button('New tab', act(() => openNew('about:blank')), 'primary')),
    tabs.list, tabs.others, version);
  const el = h('div.scroll');

  async function history() {
    if (!app.session) return;
    try { app.session.nav = await app.tab('page.history'); } catch { return; }
    navState();
  }
  function navState() {
    const nav = app.session?.nav;
    back.disabled = !nav?.back;
    forward.disabled = !nav?.forward;
    reload.disabled = !app.session;
  }
  function onState() {
    if (!app.connected) {
      connectView.onState();
      if (el.firstChild !== connectView.el) el.replaceChildren(connectView.el);
      return;
    }
    if (el.firstChild !== connected) el.replaceChildren(connected);
    count.textContent = `${app.tabs.length} ${app.tabs.length === 1 ? 'tab' : 'tabs'}`;
    if (document.activeElement !== address) address.value = app.target()?.url || '';
    tabs.update();
    navState();
    const b = app.status.browser;
    version.textContent = [b.Browser, b['Android-Package'], app.status.device].filter(Boolean).join(' · ');
  }
  return {
    el, onState, show: onState,
    onTab: () => { if (app.connected) onState(); },
    onEvent: event => { if (event === 'page.navigated') { history(); setTimeout(history, 600); } },
  };
}

export function openTabSwitcher(app) {
  const tabs = tabList(app, { onpick: () => dialogClose() });
  let dialogClose = () => {};
  const timer = setInterval(tabs.update, 1000);
  tabs.update();
  sheet('Tabs', close => {
    dialogClose = close;
    return [h('div.list-head', tabs.search, button('New tab', act(async () => {
      const { id } = await app.call('tabs.new', { url: 'about:blank' });
      app.select(id);
      app.show('browser');
      close();
    }), 'primary')), tabs.list];
  }).then(() => clearInterval(timer));
}
