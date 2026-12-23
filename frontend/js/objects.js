// Renders CDP RemoteObjects as expandable trees.
import { h, icon, fail } from './ui.js';

const quote = s => JSON.stringify(s);

/** One-line text for a preview property or a primitive. */
function short(p) {
  if (p.type === 'string') return h('span.v-string', quote(p.value ?? ''));
  if (p.type === 'function') return h('span.v-fn', 'ƒ');
  if (p.type === 'accessor') return h('span.v-dim', '(…)');
  if (p.type === 'object' && p.subtype !== 'null') return h('span.v-dim', p.value || p.description || 'Object');
  return h(`span.v-${p.subtype || p.type}`, String(p.value ?? p.description ?? p.type));
}

function preview(p) {
  const list = p.subtype === 'array' || p.subtype === 'typedarray';
  const items = p.entries
    ? p.entries.map(e => [e.key && [previewValue(e.key), ' => '], previewValue(e.value)])
    : (p.properties || []).map(q => list && /^\d+$/.test(q.name) ? short(q) : [h('span.v-key', q.name), ': ', short(q)]);
  const body = [];
  items.forEach((item, i) => body.push(i ? ', ' : '', item));
  const name = list || (p.description === 'Object') ? (list && p.description ? `${p.description} ` : '') : `${p.description} `;
  return h('span', h('span.v-dim', name), list ? '[' : '{', body, p.overflow ? ', …' : '', list ? ']' : '}');
}
const previewValue = p => p.properties || p.entries ? preview(p) : short(p);

function headline(o, raw) {
  if (o.type === 'string') {
    const text = o.value + (o.clipped ? ` … (${o.clipped} characters)` : '');
    return raw ? h('span', text) : h('span.v-string', quote(text));
  }
  if (o.type === 'function') return h('span.v-fn', (o.description || 'function').split('\n')[0].slice(0, 200));
  if (o.type === 'undefined') return h('span.v-undefined', 'undefined');
  if (o.subtype === 'null') return h('span.v-null', 'null');
  if (o.subtype === 'error') return h('span.v-error', o.description);
  if (o.type === 'object') return o.preview ? preview(o.preview) : h('span', o.description || o.className || 'Object');
  return h(`span.v-${o.type}`, o.unserializableValue || o.description || String(o.value));
}

async function children(app, objectId) {
  const r = await app.cdp('Runtime.getProperties', { objectId, ownProperties: true, generatePreview: true });
  const rows = r.result.filter(p => p.value || p.get).map(p => {
    const key = h(`span.${p.enumerable ? 'v-key' : 'v-hidden'}`, p.symbol?.description || p.name);
    return renderObject(app, p.value || { type: 'accessor' }, { key });
  });
  for (const p of r.internalProperties || []) {
    if (p.value) rows.push(renderObject(app, p.value, { key: h('span.v-hidden', `[[${p.name.replace(/^\[\[|\]\]$/g, '')}]]`) }));
  }
  return rows.length ? rows : [h('div.v-dim', 'No properties')];
}

/** raw: print strings without quotes, as console.log does. */
export function renderObject(app, object, { key, raw } = {}) {
  const line = [key, key && ': ', object.type === 'accessor' ? h('span.v-dim', 'getter') : headline(object, raw)];
  if (!object.objectId) return h('div.obj', h('span.obj-line', h('span', line)));
  const kids = h('div.obj-kids', { hidden: true });
  const toggle = h('button.obj-line', { 'aria-expanded': 'false' }, icon('forward'), h('span', line));
  toggle.addEventListener('click', async () => {
    const open = kids.hidden;
    if (open && !kids.childElementCount) {
      try { kids.append(...await children(app, object.objectId)); } catch (error) {
        return fail(/find object|Could not|context|closed/i.test(error.message)
          ? { message: 'This object no longer exists in the page', hint: 'The page navigated or was reloaded.', code: 'GONE' } : error);
      }
    }
    kids.hidden = !open;
    toggle.setAttribute('aria-expanded', open);
  });
  return h('div.obj', toggle, kids);
}
