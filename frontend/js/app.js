// Application shell: connection state, the selected tab, navigation, drawer.
import { Api } from './api.js';
import { h, icon, iconButton, act, fail, toast, sheet, button, empty, batched, plural } from './ui.js';
import { createBrowser, openTabSwitcher } from './browser.js';
import { createConnect } from './connect.js';
import { createConsole } from './console.js';
import { createDevice } from './device.js';
import { createElements } from './elements.js';
import { createNetwork } from './network.js';
import { createSettings } from './settings.js';
import { createStorage } from './storage.js';
import { createWebSocket } from './websocket.js';

const api = new Api();
const $ = id => document.getElementById(id);
const remembered = JSON.parse(localStorage.getItem('selectedTab') || 'null');

export const app = {
  api,
  status: { phase: 'starting', message: 'Starting', steps: [], devices: [], sockets: [], packages: {} },
  targets: [], settings: {},
  selected: remembered?.id || null,     // tab the user wants to inspect
  selectedUrl: remembered?.url || '',
  session: null,                        // set while the backend is attached to it
  attachError: null,
  panel: null,

  get connected() { return api.online && this.status.phase === 'connected'; },
  get tabs() { return this.targets.filter(t => t.tab); },
  target(id = this.selected) { return this.targets.find(t => t.id === id); },
  call: (method, params) => api.call(method, params),
  /** Call for the selected tab. */
  tab(method, params = {}) { return api.call(method, { ...params, targetId: this.selected }); },
  cdp(method, params = {}) { return api.call('cdp', { targetId: this.selected, method, params }); },
  select, show, openTabSwitcher: () => openTabSwitcher(app),
};

const consolePanel = createConsole(app);
const connectView = createConnect(app);
const panels = {
  browser: createBrowser(app, connectView), elements: createElements(app), console: consolePanel,
  network: createNetwork(app), storage: createStorage(app), websocket: createWebSocket(app),
  device: createDevice(app), settings: createSettings(app, connectView),
};
const LABELS = { browser: 'Browser', elements: 'Elements', console: 'Console', network: 'Network', storage: 'Storage', websocket: 'WebSocket', device: 'Device', settings: 'Settings' };
const NEEDS_TAB = new Set(['elements', 'console', 'network', 'storage', 'websocket']);

// -- selected tab -------------------------------------------------------------
let attaching = null, retry = 0, retryTimer;

function select(id) {
  clearTimeout(retryTimer);
  retry = 0;
  setSession(null);
  app.selected = id;
  app.attachError = null;
  remember();
  render();
  return id ? attach() : undefined;
}

function remember() {
  if (!app.selected) return localStorage.removeItem('selectedTab');
  app.selectedUrl = app.target()?.url || app.selectedUrl;
  localStorage.setItem('selectedTab', JSON.stringify({ id: app.selected, url: app.selectedUrl }));
}

async function attach() {
  const id = app.selected;
  if (!id || !app.connected || attaching === id) return;
  attaching = id;
  render();
  try {
    const session = await api.call('tabs.attach', { targetId: id });
    if (app.selected !== id) return;
    retry = 0;
    app.attachError = null;
    setSession(session);
    if (session.dialog) showDialog(session.dialog);
  } catch (error) {
    if (app.selected !== id) return;
    app.attachError = error;
    // A tab that vanished is not worth retrying. A sleeping one is.
    if (error.code === 'NO_TARGET') { adoptByUrl() || forget(); }
    else if (!['OFFLINE', 'SELF_TARGET'].includes(error.code) && ++retry < 4) retryTimer = setTimeout(attach, 1500 * retry);
  } finally {
    if (attaching === id) attaching = null;
    render();
    // The selection may have changed while we were waiting.
    if (app.selected && app.selected !== id && !app.session) attach();
  }
}

/** Tab ids change when Chrome restarts. Follow the page if it is unambiguous. */
function adoptByUrl() {
  const same = app.tabs.filter(t => !t.self && t.url === app.selectedUrl && t.url !== 'about:blank');
  if (same.length !== 1) return false;
  queueMicrotask(() => select(same[0].id));
  return true;
}

function forget() {
  app.selected = null;
  setSession(null);
  remember();
  toast('The inspected tab was closed');
}

function setSession(session) {
  app.session = session;
  for (const panel of Object.values(panels)) panel.onTab?.(session);
}

function checkSelection() {
  if (!app.connected || !app.selected) return;
  if (!app.target()) { if (!adoptByUrl()) forget(); return; }
  remember();
  if (!app.session && !app.attachError) attach();
}

// -- backend events --------------------------------------------------------------
api.listen((event, data, target) => {
  if (event === 'hello') {
    Object.assign(app, { status: data.status, targets: data.targets, settings: data.settings, attachError: null });
    setSession(null);
    checkSelection();
  } else if (event === 'offline') {
    setSession(null);
    app.targets = [];
  } else if (event === 'status') {
    const was = app.status.phase;
    app.status = data;
    if (data.phase !== was) { app.attachError = null; if (data.phase !== 'connected') setSession(null); }
    checkSelection();
  } else if (event === 'targets') {
    app.targets = data;
    checkSelection();
  } else if (target === app.selected) {
    if (event === 'session.closed') { setSession(null); setTimeout(checkSelection, 400); }
    else if (event === 'session.crashed') toast('This page crashed. Reload it to continue.', { kind: 'error' });
    else if (event === 'cdp' && data.method === 'Page.javascriptDialogOpening') showDialog(data.params);
    else if (event === 'cdp' && data.method === 'Page.javascriptDialogClosed') closeDialog?.();
    if (app.session) for (const panel of Object.values(panels)) panel.onEvent?.(event, data);
    if (event !== 'page.navigated' && event !== 'session.closed') return;
  } else return;
  for (const panel of Object.values(panels)) panel.onState?.(event);
  render();
});

let closeDialog = null;
function showDialog({ type, message, defaultPrompt, url }) {
  closeDialog?.();
  const answer = (accept, promptText) => app.cdp('Page.handleJavaScriptDialog', { accept, ...(accept && promptText !== undefined ? { promptText } : {}) })
    .catch(error => { if (!/No dialog/i.test(error.message)) fail(error); });
  sheet(type === 'beforeunload' ? 'Leave this page?' : 'The page is asking', close => {
    const input = type === 'prompt' ? h('input.mono', { value: defaultPrompt || '', 'aria-label': 'Answer' }) : null;
    closeDialog = () => { closeDialog = null; close('closed'); };
    return [h('p', message || url), input, h('div.actions',
      type !== 'alert' && button('Cancel', () => { answer(false); close('answered'); }),
      button('OK', () => { answer(true, input?.value); close('answered'); }, 'primary'))];
  }).then(result => { closeDialog = null; if (!result) answer(false); });
}

// -- shell -------------------------------------------------------------------------
const statusButton = h('button.status', { onclick: () => show(app.connected ? 'settings' : 'browser') }, h('i.dot'));
const tabButton = h('button.current', { onclick: () => app.connected ? openTabSwitcher(app) : show('browser') });
const reloadButton = iconButton('reload', 'Reload page', act(() => app.tab('page.reload')));
const drawerButton = iconButton('console', 'Console drawer', () => toggleDrawer());
$('topbar').append(statusButton, tabButton, reloadButton, drawerButton);

const navButtons = Object.fromEntries(Object.entries(LABELS).map(([id, label]) =>
  [id, h('button', { onclick: () => show(id) }, icon(id), h('span', label), h('b.badge', { hidden: true }))]));
$('nav').append(...Object.values(navButtons));

function show(id) {
  if (!panels[id]) id = 'browser';
  if (app.panel !== id) {
    panels[app.panel]?.hide?.();
    app.panel = id;
    localStorage.setItem('panel', id);
    if (id === 'console') toggleDrawer(false);
    for (const [key, b] of Object.entries(navButtons)) b.setAttribute('aria-current', key === id ? 'page' : 'false');
    navButtons[id].scrollIntoView({ block: 'nearest', inline: 'center' });
  }
  mounted = null;
  render();
}

function toggleDrawer(open = $('drawer').hidden) {
  if (open && app.panel === 'console') return;
  $('drawer').hidden = !open;
  drawerButton.setAttribute('aria-pressed', open);
  drawerView = null;
  render();
}

function placeholder() {
  if (!api.online) {
    return empty('The backend stopped', 'Run ./start.sh in Termux. This page reconnects on its own.', button('Retry now', () => api.retryNow(), 'primary'));
  }
  if (!app.connected) {
    return empty(app.status.message, app.status.hint, button('Set up the connection', () => show('browser'), 'primary'));
  }
  if (app.attachError) {
    return empty(app.attachError.message, app.attachError.hint,
      app.attachError.code !== 'SELF_TARGET' && button('Show in Chrome', act(() => app.tab('tabs.activate'))),
      app.attachError.code !== 'SELF_TARGET' && button('Retry', () => { app.attachError = null; attach(); }, 'primary'),
      button('Pick another tab', () => openTabSwitcher(app)));
  }
  if (app.selected) return empty('Attaching to the tab…', app.target()?.title);
  return empty('No tab selected', 'Choose the Chrome tab you want to inspect.', button('Choose a tab', () => openTabSwitcher(app), 'primary'));
}

let mounted = null, drawerView = null;
const render = batched(() => {
  const { status } = app, target = app.target();
  const phase = !api.online ? 'offline' : status.phase;
  statusButton.dataset.phase = phase;
  statusButton.setAttribute('aria-label', !api.online ? 'Backend not reachable' : status.message);
  statusButton.title = statusButton.getAttribute('aria-label');
  tabButton.replaceChildren(
    h('strong', !api.online ? 'Backend not reachable' : !app.connected ? status.message
      : target ? target.title || target.url || 'Untitled' : 'Choose a tab'),
    h('small', !app.connected ? status.device || 'Not connected' : target ? target.url : `${plural(app.tabs.length, 'tab')} open`),
    ...(app.connected ? [icon('down')] : []));
  reloadButton.disabled = !app.session;

  const usable = !NEEDS_TAB.has(app.panel) || app.session;
  const view = usable ? panels[app.panel].el : 'placeholder';
  if (view !== mounted || view === 'placeholder') {
    $('panel').replaceChildren(usable ? view : placeholder());
    mounted = view;
    if (usable) panels[app.panel].show?.();
  }
  $('panel').dataset.panel = app.panel;
  if (!$('drawer').hidden) {
    const wanted = app.session ? consolePanel.el : 'placeholder';
    if (wanted !== drawerView || wanted === 'placeholder') {
      $('drawer').replaceChildren(app.session ? wanted : placeholder());
      drawerView = wanted;
      if (app.session) consolePanel.show();
    }
  }
  for (const [id, b] of Object.entries(navButtons)) {
    const count = app.session ? panels[id].badge?.() : 0;
    const badge = b.querySelector('.badge');
    badge.hidden = !count;
    badge.textContent = count > 99 ? '99+' : count || '';
  }
});
app.render = render;

window.addEventListener('focus', () => api.retryNow());
document.addEventListener('visibilitychange', () => { if (!document.hidden) api.retryNow(); });
window.addEventListener('unhandledrejection', e => fail(e.reason));
api.connect();
show(localStorage.getItem('panel') || 'browser');
