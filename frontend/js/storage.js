// Storage panel: cookies, local/session storage, IndexedDB and clearing.
import { h, iconButton, button, act, batched, tabs, searchBox, bytes, kv, pretty, copy, sheet, editFields, confirmAction, toast, fail, plural } from './ui.js';
import { renderObject } from './objects.js';

const CLEARABLE = [['cookies', 'Cookies'], ['local_storage', 'Local storage'], ['session_storage', 'Session storage'], ['indexeddb', 'IndexedDB'], ['cache_storage', 'Cache storage'], ['service_workers', 'Service workers']];

export function createStorage(app) {
  let origins = [], current = null, view = localStorage.getItem('storageView') || 'cookies', query = '', visible = false;
  const origin = h('select.mono', { 'aria-label': 'Origin', onchange: () => { current = origins[origin.selectedIndex]; load(); } });
  const body = h('div.scroll');
  const bar = tabs([['cookies', 'Cookies'], ['local', 'Local'], ['session', 'Session'], ['idb', 'IndexedDB'], ['clear', 'Clear site data']], id => { view = id; localStorage.setItem('storageView', id); load(); }, 'Storage type');
  bar.select(view, true);
  const el = h('div.storage', h('div.toolbar', origin, iconButton('reload', 'Refresh', act(() => open()))), bar, body);
  const at = extra => ({ storageKey: current.storageKey, origin: current.origin, url: current.url, ...extra });

  async function open() {
    if (!app.session) return;
    origins = await app.tab('storage.origins');
    const keep = origins.find(o => o.storageKey === current?.storageKey);
    current = keep || origins[0] || null;
    origin.replaceChildren(...origins.map(o => h('option', { selected: o === current }, `${o.origin}${o.main ? '' : ' (frame)'}`)));
    origin.disabled = !origins.length;
    await load();
  }
  const load = batched(async () => {
    if (!app.session) return;
    if (!current) return body.replaceChildren(h('p.none', 'This page has no origin with storage, for example about:blank.'));
    const asked = view;
    try {
      const nodes = await { cookies, local: () => items(true), session: () => items(false), idb: databases, clear: clearing }[view]();
      if (asked === view) body.replaceChildren(...nodes.flat().filter(Boolean));
    } catch (error) { body.replaceChildren(h('p.none', error.message)); if (!error.code) fail(error); }
  });

  /** A searchable key/value list. */
  function table(rows, { add, clear, noun }) {
    const list = h('div.kv-list');
    const draw = () => {
      const hits = rows.filter(r => !query || `${r.key} ${r.value}`.toLowerCase().includes(query));
      list.replaceChildren(...(hits.length ? hits.map(r => h('button.kv-row', { onclick: act(r.open) }, h('b', r.key), h('span', r.value.slice(0, 300)), r.note && h('small', r.note)))
        : [h('p.none', rows.length ? 'Nothing matches.' : `No ${noun} for this origin.`)]));
    };
    const search = searchBox(`Filter ${noun}`, v => { query = v; draw(); });
    search.querySelector('input').value = query;
    draw();
    return [h('div.toolbar', search, iconButton('plus', 'Add', act(add)), iconButton('trash', `Delete all ${noun}`, act(clear), { disabled: !rows.length })), list];
  }

  /** Shows one value. Resolves to 'edit', 'delete' or undefined. */
  const inspect = (title, value, extra, canEdit = true) => sheet(title, close => [
    extra && kv(extra), h('pre.code', pretty(value) || '(empty)'),
    h('div.actions', button('Copy value', () => copy(value)), canEdit && button('Edit', () => close('edit')), button('Delete', () => close('delete'), 'danger'))], { wide: true });

  async function cookies() {
    const list = await app.tab('storage.cookies', at());
    const flags = c => [c.httpOnly && 'HttpOnly', c.secure && 'Secure', c.sameSite && `SameSite=${c.sameSite}`].filter(Boolean).join(', ');
    return table(list.map(c => ({
      key: c.name, value: c.value, note: [c.domain + c.path, flags(c)].filter(Boolean).join(' · '),
      open: async () => {
        const choice = await inspect(c.name, c.value, [['Domain', c.domain], ['Path', c.path], ['Expires', c.session ? 'When Chrome closes' : new Date(c.expires * 1000).toLocaleString()], ['Attributes', flags(c)], ['Size', `${c.size} B`], ['Partition', c.partitionKey?.topLevelSite]]);
        if (choice === 'edit') {
          const r = await editFields(`Edit ${c.name}`, [{ name: 'value', label: 'Value', value: c.value, multiline: true }]);
          if (r) await app.tab('storage.setCookie', at({ name: c.name, value: r.value, cookie: c }));
        } else if (choice === 'delete' && await confirmAction('Delete this cookie?', `“${c.name}” for ${c.domain} will be removed. This can sign you out.`, 'Delete cookie')) {
          await app.tab('storage.deleteCookies', at({ cookies: [c], confirm: true }));
        }
        load();
      },
    })), {
      noun: 'cookies',
      add: async () => {
        const r = await editFields('Add cookie', [{ name: 'name', label: 'Name' }, { name: 'value', label: 'Value' }], 'Add');
        if (r?.name) { await app.tab('storage.setCookie', at(r)); load(); }
      },
      clear: async () => {
        if (!await confirmAction('Delete all cookies?', `${plural(list.length, 'cookie')} sent to ${current.origin} will be removed. This will probably sign you out.`, 'Delete cookies')) return;
        const r = await app.tab('storage.deleteCookies', at({ confirm: true }));
        toast(`${plural(r.deleted, 'cookie')} deleted`);
        load();
      },
    });
  }

  async function items(local) {
    const list = await app.tab('storage.items', at({ local })), noun = local ? 'local storage items' : 'session storage items';
    return table(list.map(([key, value]) => ({
      key, value,
      open: async () => {
        const choice = await inspect(key, value, [['Size', bytes((key.length + value.length) * 2)]]);
        if (choice === 'edit') {
          const r = await editFields(`Edit ${key}`, [{ name: 'value', label: 'Value', value, multiline: true }]);
          if (r) await app.tab('storage.setItem', at({ local, key, value: r.value }));
        } else if (choice === 'delete' && await confirmAction('Delete this item?', `“${key}” will be removed from ${current.origin}.`, 'Delete item')) {
          await app.tab('storage.removeItem', at({ local, key, confirm: true }));
        }
        load();
      },
    })), {
      noun,
      add: async () => {
        const r = await editFields('Add item', [{ name: 'key', label: 'Key' }, { name: 'value', label: 'Value', multiline: true }], 'Add');
        if (r?.key) { await app.tab('storage.setItem', at({ local, ...r })); load(); }
      },
      clear: async () => {
        if (!await confirmAction(`Delete all ${noun}?`, `${plural(list.length, 'item')} of ${current.origin} will be removed.`, 'Delete items')) return;
        await app.tab('storage.clearItems', at({ local, confirm: true }));
        load();
      },
    });
  }

  async function databases() {
    const dbs = await app.tab('storage.databases', at());
    if (!dbs.length) return [h('p.none', 'No IndexedDB databases for this origin.')];
    return dbs.map(db => h('section.card',
      h('header', h('h3', db.name), h('small', `version ${db.version}`), iconButton('trash', `Delete database ${db.name}`, act(async () => {
        if (!await confirmAction('Delete this database?', `“${db.name}” and all of its records will be removed.`, 'Delete database')) return;
        await app.tab('storage.deleteDatabase', at({ database: db.name, confirm: true }));
        load();
      }))),
      db.objectStores.length ? db.objectStores.map(s => h('button.kv-row', { onclick: act(() => records(db, s)) }, h('b', s.name),
        h('small', [s.count !== null && plural(s.count, 'record'), s.keyPath?.string && `key: ${s.keyPath.string}`, s.indexes.length && plural(s.indexes.length, 'index', 'indexes')].filter(Boolean).join(' · ')))) : h('p.dim', 'No object stores.')));
  }
  async function records(db, store) {
    const list = h('div.kv-list');
    let skip = 0;
    const more = button('Load more', act(page));
    async function page() {
      const r = await app.tab('storage.records', at({ database: db.name, store: store.name, skip }));
      list.append(...r.entries.map(e => h('div.record', renderObject(app, e.primaryKey), renderObject(app, e.value))));
      skip += r.entries.length;
      more.hidden = !r.more;
      if (!skip) list.append(h('p.none', 'This store is empty.'));
    }
    await page();
    const choice = await sheet(`${db.name} › ${store.name}`, close => [list, h('div.actions', more, button('Delete all records', () => close('clear'), 'danger'))], { wide: true });
    if (choice === 'clear' && await confirmAction('Delete all records?', `Everything in “${store.name}” will be removed. The store itself stays.`, 'Delete records')) {
      await app.tab('storage.clearStore', at({ database: db.name, store: store.name, confirm: true }));
      load();
    }
  }

  async function clearing() {
    const usage = await app.tab('storage.usage', at()).catch(() => null);
    const boxes = CLEARABLE.map(([value, label]) => h('label.check', h('input', { type: 'checkbox', value, checked: value !== 'cookies' }), label));
    return [h('section.card', usage && [h('h3', `Using ${bytes(usage.usage)} of ${bytes(usage.quota)}`), kv(usage.breakdown.map(b => [b.storageType.replaceAll('_', ' '), bytes(b.usage)]))],
      h('h3', `Clear data of ${current.origin}`), h('div.checks', boxes),
      h('div.actions', button('Clear selected data', act(async () => {
        const types = boxes.map(b => b.querySelector('input')).filter(i => i.checked).map(i => i.value);
        if (!types.length) return toast('Select at least one kind of data');
        const names = CLEARABLE.filter(([v]) => types.includes(v)).map(([, l]) => l.toLowerCase()).join(', ');
        if (!await confirmAction('Clear site data?', `This removes ${names} for ${current.origin}. It cannot be undone.`, 'Clear data')) return;
        await app.tab('storage.clearSite', at({ types, confirm: true }));
        toast('Site data cleared');
        load();
      }), 'danger')))];
  }

  return {
    el,
    show() { visible = true; open().catch(fail); },
    hide() { visible = false; },
    onTab(session) { current = null; body.replaceChildren(); if (session && visible) open().catch(fail); },
    onEvent(event, data) {
      if (!visible) return;
      if (event === 'cdp' && data.method.startsWith('DOMStorage.') && ['local', 'session'].includes(view)) load();
      if (event === 'cdp' && data.method === 'Page.loadEventFired') open().catch(fail);
    },
  };
}
