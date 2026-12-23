// JavaScript console, shown as a panel or in the drawer.
import { h, icon, iconButton, act, batched, searchBox, fail, copy } from './ui.js';
import { renderObject } from './objects.js';

const KEYS = ['(', ')', '{', '}', '[', ']', '.', '=', "'", '"', '`', ';', '=>', '$', '/'];
const FORMAT = /%[sdifoOc%]/;

function place({ url, line }) {
  if (!url) return null;
  let name = url;
  try { name = new URL(url).pathname.split('/').pop() || new URL(url).host; } catch { /* keep as is */ }
  return h('span.src', { title: `${url}:${line}` }, `${name.slice(-32)}:${line}`);
}

export function createConsole(app) {
  let entries = [], seen = new Set(), level = 'all', query = '', running = 0;
  const history = JSON.parse(localStorage.getItem('consoleHistory') || '[]');
  let cursor = history.length, draft = '';

  const log = h('div.console-log', { role: 'log' });
  const input = h('textarea.mono', {
    rows: 1, placeholder: 'Run JavaScript in this tab', 'aria-label': 'JavaScript', enterkeyhint: 'send',
    autocapitalize: 'off', autocomplete: 'off', spellcheck: false, autocorrect: 'off',
  });
  const grow = () => { input.style.height = 'auto'; input.style.height = `${Math.min(input.scrollHeight, 160)}px`; };
  const run = iconButton('play', 'Run', () => submit(), { className: 'icon-btn run' });
  const stop = iconButton('stop', 'Stop the running script', act(() => app.cdp('Runtime.terminateExecution')), { className: 'icon-btn stop', hidden: true });
  const filters = h('select', { 'aria-label': 'Level', onchange: e => { level = e.target.value; rebuild(); } },
    [['all', 'All levels'], ['error', 'Errors'], ['warning', 'Warnings'], ['info', 'Info'], ['log', 'Logs'], ['verbose', 'Verbose']].map(([v, t]) => h('option', { value: v }, t)));
  const el = h('div.console',
    h('div.toolbar', iconButton('clear', 'Clear console', act(() => app.tab('console.clear'))), filters, searchBox('Filter', v => { query = v; rebuild(); })),
    log,
    h('div.keys', { 'aria-label': 'Symbols' }, KEYS.map(k => h('button', { onpointerdown: e => e.preventDefault(), onclick: () => insert(k) }, k))),
    h('div.prompt', h('div.recall', iconButton('up', 'Previous command', () => recall(-1)), iconButton('down', 'Next command', () => recall(1))), input, stop, run));

  function insert(text) {
    input.setRangeText(text, input.selectionStart, input.selectionEnd, 'end');
    input.focus();
    grow();
  }
  function recall(step) {
    if (cursor === history.length) draft = input.value;
    cursor = Math.max(0, Math.min(history.length, cursor + step));
    input.value = cursor === history.length ? draft : history[cursor];
    grow();
  }
  async function submit() {
    const code = input.value.trim();
    if (!code) return;
    if (history.at(-1) !== code) history.push(code);
    history.splice(0, history.length - 100);
    localStorage.setItem('consoleHistory', JSON.stringify(history));
    cursor = history.length;
    input.value = '';
    grow();
    stick = true;
    running++;
    setTimeout(() => { stop.hidden = !running; }, 400);
    try { await app.tab('console.eval', { expression: code }); } catch (error) { fail(error); } finally { running--; stop.hidden = !running; }
  }
  input.addEventListener('input', grow);
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); }
    const single = !input.value.includes('\n');
    if (single && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) { e.preventDefault(); recall(e.key === 'ArrowUp' ? -1 : 1); }
  });

  // -- rendering ---------------------------------------------------------------
  function formatted(args) {
    // console.log('%s is %d', …): fill in the usual placeholders, drop %c styles.
    if (args[0]?.type !== 'string' || !FORMAT.test(args[0].value)) return args.map(a => renderObject(app, a, { raw: true }));
    const rest = args.slice(1);
    const parts = args[0].value.split(/(%[sdifoOc%])/).map(part => {
      if (!/^%[sdifoOc%]$/.test(part)) return part;
      if (part === '%%') return '%';
      if (!rest.length) return part;
      const a = rest.shift();
      return part === '%c' ? '' : a.objectId && part !== '%s' ? renderObject(app, a) : String(a.value ?? a.description ?? a.type);
    });
    return [h('span.text', parts), ...rest.map(a => renderObject(app, a, { raw: true }))];
  }
  function body(e) {
    if (e.kind === 'input') return h('span.text', e.text);
    if (e.kind === 'exception' || e.failed || e.kind === 'log' || !e.args.length) return h('span.text', e.text || '');
    if (e.kind === 'result') return renderObject(app, e.args[0]);
    if (e.api === 'table') return [h('span.v-dim', 'table '), ...formatted(e.args)];
    return formatted(e.args);
  }
  function row(e) {
    const at = e.kind === 'result' || e.kind === 'input' ? null : e.stack?.[0] && place(e.stack[0]);
    const trace = e.stack?.length > 1 && ['exception'].includes(e.kind) || e.api === 'trace'
      ? h('details.trace', h('summary', 'Stack trace'), e.stack.map(f => h('div', `${f.fn || '(anonymous)'} `, place(f)))) : null;
    const text = () => log.querySelector(`[data-seq="${e.seq}"] .msg`)?.innerText || '';
    return h(`div.entry.${e.level}.${e.kind}`, { dataset: { seq: e.seq }, title: new Date(e.ts).toLocaleTimeString() },
      h('i.mark'), h('div.msg', body(e), trace), at,
      h('button.copy', { 'aria-label': 'Copy message', onclick: () => copy(text()) }, icon('copy')));
  }
  const matches = e => (level === 'all' || e.level === level || e.kind === 'input') &&
    (!query || JSON.stringify([e.text, e.args, e.stack?.[0]?.url]).toLowerCase().includes(query));

  let stick = true, queue = [];
  log.addEventListener('scroll', () => { stick = log.scrollHeight - log.scrollTop - log.clientHeight < 40; });
  const flush = batched(() => {
    const added = queue.filter(matches).map(row);
    queue = [];
    log.querySelector('.none')?.remove();
    log.append(...added);
    while (log.childElementCount > 1000) log.firstChild.remove();
    if (!log.childElementCount) log.append(h('p.none', query || level !== 'all' ? 'No messages match this filter.' : 'Messages from the page appear here. Results of your code too.'));
    if (stick) log.scrollTop = log.scrollHeight;
    app.render();
  });
  function rebuild() {
    log.replaceChildren();
    queue = [...entries];
    stick = true;
    flush();
  }
  function add(e) {
    if (seen.has(e.seq)) return;
    seen.add(e.seq);
    entries.push(e);
    if (entries.length > 1000) entries.shift();
    queue.push(e);
    flush();
  }
  function reset(list = []) {
    entries = [...list];
    seen = new Set(list.map(e => e.seq));

    rebuild();
  }

  return {
    el,
    show: () => { if (stick) log.scrollTop = log.scrollHeight; },
    badge: () => entries.filter(e => e.level === 'error').length,
    onTab: session => { if (session) reset(session.console); },
    onEvent: (event, data) => {
      if (event === 'console.entry') add(data);
      else if (event === 'console.cleared' || event === 'logs.navigated') reset();
    },
  };
}
