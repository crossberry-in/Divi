// DOM tree plus the Styles / Computed / Layout / Attributes inspector.
import { h, icon, iconButton, button, act, batched, tabs, searchBox, editFields, copy, toast, fail, empty } from './ui.js';
import { createStyles } from './styles.js';

const ELEMENT = 1, TEXT = 3, COMMENT = 8, DOCUMENT = 9, DOCTYPE = 10, FRAGMENT = 11;
const HIGHLIGHT = {
  showInfo: true, showStyles: false, contentColor: { r: 111, g: 168, b: 220, a: 0.55 }, paddingColor: { r: 147, g: 196, b: 125, a: 0.5 },
  borderColor: { r: 255, g: 229, b: 153, a: 0.6 }, marginColor: { r: 246, g: 178, b: 107, a: 0.6 },
};
const attrs = node => { const out = []; for (let i = 0; i < (node.attributes?.length || 0); i += 2) out.push([node.attributes[i], node.attributes[i + 1]]); return out; };
const clip = (s, n) => s.length > n ? `${s.slice(0, n)}…` : s;

export function label(node) {
  if (node.nodeType !== ELEMENT) return node.nodeName.toLowerCase();
  const map = Object.fromEntries(attrs(node));
  const classes = (map.class || '').trim().split(/\s+/).filter(Boolean).slice(0, 2).map(c => `.${c}`).join('');
  return (node.pseudoType ? `::${node.pseudoType}` : node.localName) + (map.id ? `#${map.id}` : '') + classes;
}

export function createElements(app) {
  const nodes = new Map();
  let root = null, selected = null, loaded = false, loading = false, visible = false, picking = false;
  const dirty = new Set();

  const tree = h('div.tree', { role: 'tree', 'aria-label': 'DOM tree' });
  const crumbs = h('div.crumbs', { 'aria-label': 'Parent elements' });
  const pane = h('div.pane');
  const pickButton = iconButton('pick', 'Pick an element in the page', act(() => setPicking(!picking)));
  const highlightButton = iconButton('browser', 'Highlight in page', act(highlight));
  const styles = createStyles(app, () => selected);
  const views = { styles, computed: createComputed(), layout: createLayout(), attributes: createAttributes() };
  let view = localStorage.getItem('elementsView') || 'styles';
  const subtabs = tabs([['styles', 'Styles'], ['computed', 'Computed'], ['layout', 'Layout'], ['attributes', 'Attributes']], id => {
    view = id;
    localStorage.setItem('elementsView', id);
    showView();
  }, 'Element details');
  subtabs.select(view, true);
  let found = null;
  const search = searchBox('Find by text, selector or XPath', () => { found = null; });
  search.querySelector('input').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); act(findNext)(); } });
  const hits = h('span.dim.hits');
  const divider = h('button.divider', { 'aria-label': 'Resize: tap to cycle, drag to adjust' });
  const el = h('div.elements',
    h('div.toolbar', pickButton, highlightButton, iconButton('reload', 'Reload the tree', act(load)), search, hits, iconButton('down', 'Find next', act(findNext))),
    tree, divider, h('div.details-pane', crumbs, subtabs, pane));

  // -- split between tree and details ------------------------------------------
  let split = Number(localStorage.getItem('elementsSplit')) || 45;
  const applySplit = () => { el.style.setProperty('--split', `${split}%`); localStorage.setItem('elementsSplit', split); };
  applySplit();
  divider.addEventListener('pointerdown', e => {
    const box = el.getBoundingClientRect(), start = [e.clientX, e.clientY];
    let moved = false;
    divider.setPointerCapture(e.pointerId);
    const move = ev => {
      if (!moved && Math.hypot(ev.clientX - start[0], ev.clientY - start[1]) < 5) return;
      moved = true;
      const wide = getComputedStyle(el).flexDirection === 'row';
      split = Math.round(Math.max(12, Math.min(88, wide ? (ev.clientX - box.left) / box.width * 100 : (ev.clientY - box.top) / box.height * 100)));
      applySplit();
    };
    divider.addEventListener('pointermove', move);
    divider.addEventListener('pointerup', () => {
      divider.removeEventListener('pointermove', move);
      if (!moved) { split = split < 40 ? 45 : split < 60 ? 75 : 25; applySplit(); }
    }, { once: true });
  });

  // -- model ---------------------------------------------------------------------
  function register(node, parent) {
    node.parent = parent;
    nodes.set(node.nodeId, node);
    for (const list of [node.children, node.shadowRoots, node.pseudoElements]) list?.forEach(c => register(c, node));
    if (node.contentDocument) register(node.contentDocument, node);
    return node;
  }
  function unregister(node) {
    nodes.delete(node.nodeId);
    kids(node).forEach(unregister);
  }
  const kids = node => [...(node.contentDocument ? [node.contentDocument] : []), ...(node.shadowRoots || []),
    ...(node.pseudoElements || []), ...(node.children || [])];
  const hasKids = node => kids(node).length > 0 || node.childNodeCount > 0;
  const inlineText = node => !node.shadowRoots && !node.contentDocument && !node.pseudoElements && node.children?.length === 1 &&
    node.children[0].nodeType === TEXT && node.children[0].nodeValue.length < 80 ? node.children[0] : null;

  async function load() {
    if (loading || !app.session) return;
    loading = true;
    const path = selected ? pathOf(selected) : null;
    try {
      const { root: doc, stylesheets } = await app.tab('elements.open');
      nodes.clear();
      root = register(doc, null);
      loaded = true;
      styles.setSheets(stylesheets);
      const html = root.children?.find(n => n.nodeType === ELEMENT);
      if (html) { html.open = true; html.children?.forEach(n => { if (n.localName === 'body') n.open = true; }); }
      root.open = true;
      renderTree();
      const again = path && await follow(path);
      select(again || html?.children?.find(n => n.localName === 'body') || html || root, { quiet: true });
    } finally { loading = false; }
  }
  /** Child-index path, used to find the same element again after a reload. */
  function pathOf(node) {
    const path = [];
    for (let n = node; n.parent; n = n.parent) path.unshift(kids(n.parent).indexOf(n));
    return path;
  }
  async function follow(path) {
    let node = root;
    for (const i of path) {
      if (!node.children && node.childNodeCount) await expand(node, true);
      const next = kids(node)[i];
      if (!next) break;
      node = next;
    }
    return node;
  }
  async function expand(node, quiet) {
    if (node.childNodeCount && !node.children) {
      await app.cdp('DOM.requestChildNodes', { nodeId: node.nodeId, depth: 2 });
      // DOM.setChildNodes is delivered before the reply, but give it a tick.
      for (let i = 0; i < 20 && !node.children; i++) await new Promise(r => setTimeout(r, 25));
    }
    if (!quiet) { node.open = true; refresh(node); }
  }

  // -- tree rendering --------------------------------------------------------------
  const refresh = node => { dirty.add(node); paint(); };
  const paint = batched(() => {
    for (const node of dirty) {
      const old = node.el;
      if (!old?.isConnected || nodes.get(node.nodeId) !== node) continue;
      old.replaceWith(build(node, node.depth));
    }
    dirty.clear();
    mark();
  });
  function renderTree() {
    tree.replaceChildren(...kids(root).map(n => build(n, 0)));
    mark();
  }
  function text(node) {
    if (node.nodeType === TEXT) return h('span.t-text', clip(node.nodeValue.trim(), 400));
    if (node.nodeType === COMMENT) return h('span.t-comment', `<!--${clip(node.nodeValue, 200)}-->`);
    if (node.nodeType === DOCTYPE) return h('span.t-comment', `<!doctype ${node.nodeName}>`);
    if (node.nodeType === DOCUMENT) return h('span.t-comment', '#document');
    if (node.nodeType === FRAGMENT) return h('span.t-comment', node.shadowRootType ? `#shadow-root (${node.shadowRootType})` : '#fragment');
    if (node.pseudoType) return h('span.t-comment', `::${node.pseudoType}`);
    return [h('span.t-punct', '<'), h('span.t-tag', node.localName || node.nodeName),
      attrs(node).map(([k, v]) => [' ', h('span.t-attr', k), v !== '' && [h('span.t-punct', '="'), h('span.t-value', clip(v, 120)), h('span.t-punct', '"')]]),
      h('span.t-punct', '>')];
  }
  const closing = node => [h('span.t-punct', '</'), h('span.t-tag', node.localName || node.nodeName), h('span.t-punct', '>')];

  function build(node, depth) {
    node.depth = depth;
    const single = inlineText(node), expandable = hasKids(node) && !single;
    const line = h('div.node', { onclick: () => select(node), ondblclick: () => expandable && flip(node) },
      expandable ? h('button.twist', { 'aria-label': node.open ? 'Collapse' : 'Expand', onclick: act(async e => { e.stopPropagation(); await flip(node); }) }, icon('forward')) : h('i.twist'),
      h('code', text(node), single && [h('span.t-text', single.nodeValue.trim()), closing(node)],
        expandable && !node.open && node.nodeType === ELEMENT && [h('span.t-dots', '…'), closing(node)]));
    line.style.setProperty('--depth', Math.min(depth, 14));
    if (single) single.owner = node;
    const open = expandable && node.open;
    node.line = line;
    node.el = h('div.branch', { role: 'treeitem', 'aria-expanded': expandable ? String(Boolean(open)) : null }, line,
      open && kids(node).map(c => build(c, depth + 1)),
      open && node.nodeType === ELEMENT && (() => {
        const end = h('div.node.end', { onclick: () => select(node) }, h('i.twist'), h('code', closing(node)));
        end.style.setProperty('--depth', Math.min(depth, 14));
        return end;
      })());
    return node.el;
  }
  async function flip(node) {
    if (node.open) { node.open = false; refresh(node); } else await expand(node);
  }
  /** The row showing a node. Short text is shown inside its parent's row. */
  const lineOf = node => [node?.line, node?.owner?.line].find(l => l?.isConnected);
  function mark() {
    tree.querySelector('.node.selected')?.classList.remove('selected');
    lineOf(selected)?.classList.add('selected');
  }

  // -- selection ----------------------------------------------------------------------
  async function select(node, { quiet = false, reveal = false } = {}) {
    selected = node;
    if (reveal) {
      // Redraw only from the outermost closed ancestor: large pages are slow to rebuild.
      let top = null;
      for (let p = node.parent; p; p = p.parent) if (!p.open) { p.open = true; top = p; }
      if (top?.el?.isConnected) top.el.replaceWith(build(top, top.depth));
      if (!lineOf(node)) renderTree();
      lineOf(node)?.scrollIntoView({ block: 'center' });
    }
    mark();
    const chain = [];
    for (let n = node; n && n !== root; n = n.parent) chain.unshift(n);
    crumbs.replaceChildren(...chain.map(n => h('button', { onclick: () => select(n, { reveal: true }), 'aria-current': n === node ? 'true' : 'false' }, label(n))));
    crumbs.scrollLeft = crumbs.scrollWidth;
    if (!quiet) highlight().catch(() => {});
    showView();
  }
  async function highlight() {
    const node = selected?.nodeType === TEXT ? selected.parent : selected;
    if (node?.nodeType === ELEMENT) await app.cdp('Overlay.highlightNode', { nodeId: node.nodeId, highlightConfig: HIGHLIGHT });
  }
  const showView = batched(async () => {
    const target = views[view];
    if (pane.firstChild !== target.el) pane.replaceChildren(target.el);
    if (!selected || !app.session) return;
    try { await target.update(selected); } catch (error) {
      if (!/Could not find node|not attached/i.test(error.message)) fail(error);
    }
  });

  async function setPicking(on) {
    await app.cdp('Overlay.setInspectMode', { mode: on ? 'searchForNode' : 'none', highlightConfig: HIGHLIGHT });
    picking = on;
    pickButton.setAttribute('aria-pressed', on);
    if (on) toast('Now tap an element in the page', { hint: 'Open the inspected tab in Chrome, tap, then come back here.' });
  }
  async function reveal(params, pick) {
    const { nodeIds } = await app.cdp('DOM.pushNodesByBackendIdsToFrontend', params);
    await pickNode(nodeIds[0], pick);
  }
  async function pickNode(id) {
    for (let i = 0; i < 20 && !nodes.has(id); i++) await new Promise(r => setTimeout(r, 25));
    const node = nodes.get(id);
    if (!node) throw { message: 'That element is not part of the visible tree', code: 'NO_NODE' };
    await select(node, { reveal: true });
  }
  async function findNext() {
    const query = search.querySelector('input').value.trim();
    if (!query) return;
    if (!found) {
      const r = await app.cdp('DOM.performSearch', { query, includeUserAgentShadowDOM: false });
      found = { id: r.searchId, count: r.resultCount, at: -1 };
    }
    hits.textContent = found.count ? '' : 'None';
    if (!found.count) return;
    found.at = (found.at + 1) % found.count;
    const { nodeIds } = await app.cdp('DOM.getSearchResults', { searchId: found.id, fromIndex: found.at, toIndex: found.at + 1 });
    hits.textContent = `${found.at + 1}/${found.count}`;
    await pickNode(nodeIds[0]);
  }

  // -- live updates ---------------------------------------------------------------------
  function onDom(method, p) {
    const node = nodes.get(p.nodeId ?? p.parentNodeId ?? p.parentId ?? p.hostId);
    if (method === 'DOM.documentUpdated') { loaded = false; selected = null; found = null; if (visible) load().catch(fail); return; }
    if (method === 'Overlay.inspectNodeRequested') {
      setPicking(false).catch(() => {});
      app.show('elements');
      reveal({ backendNodeIds: [p.backendNodeId] }).catch(fail);
      return;
    }
    if (method === 'DOM.setChildNodes') {
      if (!node) return;
      node.children = p.nodes;
      p.nodes.forEach(n => register(n, node));
      node.childNodeCount = p.nodes.length;
      return refresh(node);
    }
    if (!node) return;
    switch (method) {
      case 'DOM.childNodeInserted': {
        node.children ??= [];
        const at = p.previousNodeId ? node.children.findIndex(n => n.nodeId === p.previousNodeId) + 1 : 0;
        node.children.splice(at, 0, register(p.node, node));
        node.childNodeCount = node.children.length;
        break;
      }
      case 'DOM.childNodeRemoved':
      case 'DOM.shadowRootPopped':
      case 'DOM.pseudoElementRemoved': {
        const gone = nodes.get(p.nodeId === node.nodeId && method === 'DOM.childNodeRemoved' ? p.nodeId : p.rootId ?? p.pseudoElementId ?? p.nodeId);
        const parent = gone?.parent;
        if (!parent) return;
        for (const key of ['children', 'shadowRoots', 'pseudoElements']) if (parent[key]) parent[key] = parent[key].filter(n => n !== gone);
        parent.childNodeCount = parent.children?.length ?? 0;
        let inside = selected;
        while (inside && inside !== gone) inside = inside.parent;
        unregister(gone);
        if (inside) select(parent, { quiet: true });
        return refresh(parent);
      }
      case 'DOM.shadowRootPushed': (node.shadowRoots ??= []).push(register(p.root, node)); break;
      case 'DOM.pseudoElementAdded': (node.pseudoElements ??= []).push(register(p.pseudoElement, node)); break;
      case 'DOM.childNodeCountUpdated': node.childNodeCount = p.childNodeCount; break;
      case 'DOM.characterDataModified':
        node.nodeValue = p.characterData;
        if (node.owner) refresh(node.owner);
        if (node === selected || node.parent === selected) showView();
        break;
      case 'DOM.attributeModified':
      case 'DOM.attributeRemoved': {
        const at = attrs(node).findIndex(([k]) => k === p.name) * 2;
        if (method === 'DOM.attributeRemoved') { if (at >= 0) node.attributes.splice(at, 2); }
        else if (at >= 0) node.attributes[at + 1] = p.value;
        else node.attributes.push(p.name, p.value);
        if (node === selected && !pane.contains(document.activeElement)) showView();
        break;
      }
      default: return;
    }
    refresh(node);
  }

  // -- Computed ------------------------------------------------------------------------
  function createComputed() {
    let list = [], query = '';
    const rows = h('dl.props');
    const draw = () => rows.replaceChildren(...list.filter(p => !query || `${p.name}: ${p.value}`.includes(query))
      .map(p => h('div', h('dt', p.name), h('dd', p.value))));
    return {
      el: h('div', searchBox('Filter properties', v => { query = v; draw(); }), rows),
      async update(node) {
        const target = node.nodeType === TEXT ? node.parent : node;
        list = target.nodeType === ELEMENT ? (await app.cdp('CSS.getComputedStyleForNode', { nodeId: target.nodeId })).computedStyle : [];
        list.sort((a, b) => a.name.startsWith('-') - b.name.startsWith('-') || a.name.localeCompare(b.name));
        draw();
      },
    };
  }

  // -- Layout --------------------------------------------------------------------------
  function createLayout() {
    const box = h('div');
    const n = v => String(Math.round(v * 100) / 100);
    const edges = (outer, inner) => ({ top: inner[1] - outer[1], right: outer[2] - inner[2], bottom: outer[5] - inner[5], left: inner[0] - outer[0] });
    const ring = (name, e, child) => h(`div.ring.${name}`, h('em', name), h('span.top', n(e.top)), h('span.left', n(e.left)), child, h('span.right', n(e.right)), h('span.bottom', n(e.bottom)));
    return {
      el: box,
      async update(node) {
        const target = node.nodeType === TEXT ? node.parent : node;
        if (target.nodeType === ELEMENT) await expand(target, true);
        const family = h('section', h('h3', 'Children'), h('div.chips', (target.children || []).filter(c => c.nodeType === ELEMENT).slice(0, 60)
          .map(c => h('button', { onclick: () => select(c, { reveal: true }) }, label(c)))));
        if (!family.querySelector('.chips').childElementCount) family.append(h('p.dim', 'No child elements.'));
        const parent = target.parent?.nodeType === ELEMENT &&
          h('section', h('h3', 'Parent'), h('div.chips', h('button', { onclick: () => select(target.parent, { reveal: true }) }, label(target.parent))));
        let model = null;
        try { ({ model } = await app.cdp('DOM.getBoxModel', { nodeId: target.nodeId })); } catch { /* not rendered */ }
        box.replaceChildren(...[model ? h('div.boxmodel',
          h('p', h('strong', `${model.width} × ${model.height}`), ' px'),
          ring('margin', edges(model.margin, model.border), ring('border', edges(model.border, model.padding),
            ring('padding', edges(model.padding, model.content), h('div.core', `${n(model.content[2] - model.content[0])} × ${n(model.content[5] - model.content[1])}`))))) :
          h('p.dim.pad', 'This element is not rendered, so it has no dimensions.'),
        h('div.actions.pad', button('Scroll into view', act(() => app.cdp('DOM.scrollIntoViewIfNeeded', { nodeId: target.nodeId }))), button('Highlight', act(highlight))),
        parent, family].filter(Boolean));
      },
    };
  }

  // -- Attributes and text ----------------------------------------------------------------
  function createAttributes() {
    const box = h('div');
    return {
      el: box,
      async update(node) {
        const target = node.nodeType === TEXT && node.owner ? node.owner : node;
        const isElement = target.nodeType === ELEMENT && !target.pseudoType;
        if (isElement) await expand(target, true);
        const set = (name, value) => app.cdp('DOM.setAttributeValue', { nodeId: target.nodeId, name, value });
        const rows = isElement ? attrs(target).map(([k, v]) => h('div.attr-row',
          h('button.attr-main', {
            onclick: act(async () => {
              const r = await editFields(`Edit ${k}`, [{ name: 'value', label: k, value: v, multiline: v.length > 40 }]);
              if (r) await set(k, r.value);
            }),
          }, h('span.t-attr', k), h('span.t-value', v || '(empty)')),
          iconButton('trash', `Remove ${k}`, act(() => app.cdp('DOM.removeAttribute', { nodeId: target.nodeId, name: k }))))) : [];
        const texts = [TEXT, COMMENT].includes(target.nodeType) ? [target] : (target.children || []).filter(c => c.nodeType === TEXT);
        box.replaceChildren(...[isElement && h('section', h('h3', 'Attributes'), rows.length ? rows : h('p.dim', 'No attributes.'),
          button('Add attribute', act(async () => {
            const r = await editFields('Add attribute', [{ name: 'name', label: 'Name' }, { name: 'value', label: 'Value' }], 'Add');
            if (r?.name) await set(r.name.trim(), r.value);
          }))),
        h('section', h('h3', 'Text'), texts.length ? texts.map(t => h('button.text-row', {
          onclick: act(async () => {
            const r = await editFields('Edit text', [{ name: 'value', label: 'Text', value: t.nodeValue, multiline: true }]);
            if (r) await app.cdp('DOM.setNodeValue', { nodeId: t.nodeId, value: r.value });
          }),
        }, clip(t.nodeValue.trim(), 300) || '(blank)', icon('edit'))) : h('p.dim', 'No text directly inside this element.')),
        isElement && h('div.actions.pad', button('Copy HTML', act(async () => copy((await app.cdp('DOM.getOuterHTML', { nodeId: target.nodeId })).outerHTML, 'HTML copied'))))].filter(Boolean));
      },
    };
  }

  return {
    el,
    show() { visible = true; if (!loaded && app.session) { tree.replaceChildren(empty('Reading the page…')); load().catch(fail); } },
    hide() { visible = false; if (app.session && loaded) app.cdp('Overlay.hideHighlight').catch(() => {}); },
    onTab() {
      loaded = false; root = selected = found = null; picking = false;
      hits.textContent = '';
      pickButton.setAttribute('aria-pressed', false);
      nodes.clear();
      if (visible && app.session) load().catch(fail);
    },
    onEvent(event, data) {
      if (event !== 'cdp') return;
      if (data.method.startsWith('CSS.')) return styles.onSheet(data);
      if (/^(DOM|Overlay)\./.test(data.method)) onDom(data.method, data.params);
    },
  };
}
