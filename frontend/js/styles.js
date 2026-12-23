// Matched CSS rules with in-place editing through CSS.setStyleTexts.
import { h, act, batched, iconButton, editFields, fail } from './ui.js';

const INHERITED = /^(--.*|color|cursor|direction|font.*|letter-spacing|line-height|list-style.*|orphans|quotes|tab-size|text-align.*|text-indent|text-shadow|text-transform|text-wrap.*|visibility|white-space.*|widows|word-.*|overflow-wrap|writing-mode|border-collapse|border-spacing|caption-side|empty-cells|-webkit-text-.*|-webkit-font-.*|accent-color|caret-color|color-scheme|hyphens|user-select)$/;

/** Offset of a stylesheet position inside the style's own text. */
function offset(style, line, column) {
  const { startLine, startColumn } = style.range;
  if (line === startLine) return column - startColumn;
  const lines = style.cssText.split('\n');
  return lines.slice(0, line - startLine).reduce((sum, l) => sum + l.length + 1, 0) + column;
}
const splice = (style, p, text) =>
  style.cssText.slice(0, offset(style, p.range.startLine, p.range.startColumn)) + text +
  style.cssText.slice(offset(style, p.range.endLine, p.range.endColumn));

export function createStyles(app, current) {
  let sheets = {};
  const el = h('div.rules');

  const refresh = batched(() => { const node = current(); if (node) update(node).catch(fail); });

  async function write(style, text) {
    await app.cdp('CSS.setStyleTexts', { edits: [{ styleSheetId: style.styleSheetId, range: style.range, text }] });
    refresh();
  }
  const declaration = (name, value, important) => `${name}: ${value}${important && !/!\s*important/i.test(value) ? ' !important' : ''};`;

  async function edit(style, p) {
    const r = await editFields('Edit property', [
      { name: 'name', label: 'Property', value: p.name },
      { name: 'value', label: 'Value (leave empty to delete)', value: p.value.replace(/\s*!\s*important\s*$/i, '') + (p.important ? ' !important' : ''), multiline: p.value.length > 40 }]);
    if (r) await write(style, splice(style, p, r.value.trim() && r.name.trim() ? declaration(r.name.trim(), r.value.trim()) : ''));
  }
  async function add(style) {
    const r = await editFields('Add property', [{ name: 'name', label: 'Property' }, { name: 'value', label: 'Value' }], 'Add');
    if (!r?.name.trim() || !r.value.trim()) return;
    const base = style.cssText.trimEnd();
    await write(style, `${base}${base && !/[;}/]$/.test(base) ? ';' : ''}${style.cssText.includes('\n') ? '\n  ' : ' '}${declaration(r.name.trim(), r.value.trim())}${style.cssText.includes('\n') ? '\n' : ' '}`);
  }
  const flip = (style, p) => write(style, splice(style, p, p.disabled
    ? p.text.replace(/^\/\*\s*/, '').replace(/\s*\*\/$/, '')
    : `/* ${p.text.replace(/\*\//g, '')} */`));

  function source(rule) {
    if (!rule) return '';
    if (rule.origin === 'user-agent') return 'browser default';
    const sheet = sheets[rule.styleSheetId];
    const line = (rule.style.range?.startLine ?? 0) + 1;
    if (!sheet?.url) return rule.origin === 'injected' ? 'injected' : `<style>:${line}`;
    let name = sheet.url;
    try { name = new URL(sheet.url).pathname.split('/').pop() || new URL(sheet.url).host; } catch { /* keep */ }
    return `${sheet.inline ? '<style>' : name}:${line}`;
  }

  function block(title, style, { rule, inherited, winners } = {}) {
    const editable = Boolean(style.styleSheetId && style.range) && rule?.origin !== 'user-agent';
    // Longhands without a range are Chrome's expansion of an authored shorthand.
    const authored = style.cssProperties.filter(p => p.range || (!editable && !p.implicit));
    const list = authored.filter(p => !inherited || INHERITED.test(p.name));
    if (inherited && !list.length) return null;
    const context = [...(rule?.media || []).map(m => `@media ${m.text}`), ...(rule?.containerQueries || []).map(c => `@container ${c.text}`),
      ...(rule?.supports || []).map(s => `@supports ${s.text}`), ...(rule?.layers || []).map(l => `@layer ${l.text}`)];
    return h('section.rule', context.map(c => h('div.at', c)),
      h('header', h('code', title), h('small', source(rule))),
      h('ul', list.map(p => {
        const lost = !p.disabled && p.parsedOk !== false && winners?.get(p.name) !== p;
        return h(`li${p.disabled ? '.off' : ''}${p.parsedOk === false ? '.bad' : ''}${lost ? '.lost' : ''}`,
          editable && p.range ? h('input', { type: 'checkbox', checked: !p.disabled, 'aria-label': `Toggle ${p.name}`, onchange: act(() => flip(style, p)) }) : h('i'),
          h('button', { disabled: !editable || p.disabled, onclick: act(() => edit(style, p)) },
            /^(#|rgb|hsl|oklch|lab|lch|color\()/i.test(p.value) || /color$/.test(p.name) ? swatch(p.value) : null,
            h('span.p-name', p.name), ': ', h('span.p-value', p.value), p.important && !/important/i.test(p.value) ? h('b', ' !important') : '',
            p.parsedOk === false ? h('em', ' invalid') : ''));
      })),
      editable && h('footer', iconButton('plus', `Add a property to ${title}`, act(() => add(style)))));
  }
  function swatch(value) {
    const color = value.replace(/!important/i, '').trim();
    if (!CSS.supports('color', color) || /^(inherit|initial|unset|revert|currentcolor|var)/i.test(color)) return null;
    const el = h('i.swatch');
    el.style.background = color;
    return el;
  }

  /** Which declaration of each property wins, strongest rule first. */
  function cascade(styles, inheritedOnly) {
    const winners = new Map();
    for (const style of styles) {
      // Chrome repeats authored properties (and expands shorthands) without a
      // source range. Those copies must not beat the authored line itself.
      const authored = new Set(style.cssProperties.filter(p => p.range && !p.disabled).map(p => p.name));
      for (const p of [...style.cssProperties].reverse()) {
        if (!p.range && authored.has(p.name)) continue;
        if (p.disabled || p.parsedOk === false || (inheritedOnly && !INHERITED.test(p.name))) continue;
        const now = winners.get(p.name);
        if (!now || (p.important && !now.important)) winners.set(p.name, p);
      }
    }
    return winners;
  }

  let turn = 0;
  async function update(node) {
    const mine = ++turn;
    const target = node.nodeType === 3 ? node.parent : node;
    if (target?.nodeType !== 1) return el.replaceChildren(h('p.dim.pad', 'Select an element to see its CSS rules.'));
    const r = await app.cdp('CSS.getMatchedStylesForNode', { nodeId: target.nodeId });
    if (mine !== turn) return;
    const rules = [...(r.matchedCSSRules || [])].reverse().map(m => m.rule);
    const own = [r.inlineStyle, ...rules.map(x => x.style), r.attributesStyle].filter(Boolean);
    const winners = cascade(own);
    const out = [];
    if (r.inlineStyle) out.push(block('element.style', r.inlineStyle, { winners }));
    for (const rule of rules) out.push(block(rule.selectorList.text, rule.style, { rule, winners }));
    if (r.attributesStyle?.cssProperties.length) out.push(block('Attributes style', { ...r.attributesStyle, styleSheetId: null }, { winners }));
    const taken = new Set(winners.keys());
    let parent = target.parent;
    for (const level of r.inherited || []) {
      while (parent && parent.nodeType !== 1) parent = parent.parent;
      const levelRules = [...level.matchedCSSRules].reverse().map(m => m.rule).filter(x => x.origin !== 'user-agent');
      const levelWinners = cascade([level.inlineStyle, ...levelRules.map(x => x.style)].filter(Boolean), true);
      for (const name of [...levelWinners.keys()]) if (taken.has(name)) levelWinners.delete(name); else taken.add(name);
      const blocks = [level.inlineStyle && block('style attribute', level.inlineStyle, { inherited: true, winners: levelWinners }),
        ...levelRules.map(rule => block(rule.selectorList.text, rule.style, { rule, inherited: true, winners: levelWinners }))].filter(Boolean);
      if (blocks.length) out.push(h('h3', `Inherited from ${parent?.localName || 'ancestor'}`), ...blocks);
      parent = parent?.parent;
    }
    el.replaceChildren(...out.filter(Boolean));
  }

  return {
    el, update,
    setSheets(map) { sheets = map; },
    onSheet({ method, params }) {
      if (method === 'CSS.styleSheetRemoved') delete sheets[params.styleSheetId];
      else sheets[params.header.styleSheetId] = { url: params.header.sourceURL, origin: params.header.origin, inline: params.header.isInline };
    },
  };
}
