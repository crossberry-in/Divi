// Connection screen: what was tried, what to do next, and one-time pairing.
import { h, act, button, sheet, toast } from './ui.js';

const STATUS_TEXT = { ok: 'Done', fail: 'No', skip: 'Skipped', info: 'Note' };

export const stepList = steps => h('ol.steps', steps.map(s =>
  h(`li.${s.status}`, h('b', s.name), h('span', s.detail), h('i', STATUS_TEXT[s.status] || s.status))));

const field = (label, props) => {
  const input = h('input.mono', { autocomplete: 'off', autocapitalize: 'off', spellcheck: false, required: true, ...props });
  return { input, el: h('label', h('span', label), input) };
};

export function createConnect(app) {
  const title = h('h1'), hint = h('p.lead'), steps = h('div'), openers = h('div.actions');
  const again = button('Look again', act(() => app.call('link.reconnect')), 'primary');
  const setup = h('section.card');
  const el = h('div.connect', h('header', title, hint, openers), h('details.card', { open: true },
    h('summary', 'What was tried'), steps), setup);

  // Android closes the pairing dialog when it loses focus, hence split screen.
  function pairForm(done) {
    const known = app.status.pairing?.[0];
    const host = field('IP address', { value: known?.host || '127.0.0.1', inputMode: 'decimal' });
    const port = field('Pairing port', { value: known?.port || '', inputMode: 'numeric', maxLength: 5, placeholder: '37123' });
    const code = field('Pairing code', { inputMode: 'numeric', maxLength: 6, pattern: '\\d{6}', placeholder: '123456' });
    const submit = h('button.btn.primary', { type: 'submit' }, 'Pair');
    return h('form.fields', {
      onsubmit: e => {
        e.preventDefault();
        act(async () => {
          submit.disabled = true;
          submit.textContent = 'Pairing…';
          try {
            await app.call('link.pair', { host: host.input.value, port: port.input.value, code: code.input.value });
            toast('Paired. Connecting…');
            done?.();
          } finally {
            code.input.value = '';
            submit.disabled = false;
            submit.textContent = 'Pair';
          }
        })();
      },
    }, host.el, h('div.pair', port.el, code.el), h('div.actions', submit));
  }

  function connectForm(done) {
    const host = field('IP address', { value: '127.0.0.1' });
    const port = field('Port', { inputMode: 'numeric', maxLength: 5, placeholder: '41234' });
    return h('form.fields', {
      onsubmit: e => {
        e.preventDefault();
        act(async () => {
          await app.call('link.connect', { host: host.input.value, port: port.input.value });
          toast('Connected');
          done?.();
        })();
      },
    }, h('p.dim', 'Use the IP address & port on the main Wireless debugging screen. The phone must already be paired.'),
      h('div.pair', host.el, port.el), h('div.actions', h('button.btn', { type: 'submit' }, 'Connect')));
  }

  const instructions = () => h('ol.guide',
    h('li', h('b', 'Turn on Developer options. '), 'Settings › About phone, then tap Build number seven times.'),
    h('li', h('b', 'Turn on Wireless debugging. '), 'It is inside Developer options and needs Wi-Fi.'),
    h('li', h('b', 'Open split screen '), 'with Settings and this page. Android closes the pairing dialog as soon as you leave it.'),
    h('li', h('b', 'Tap “Pair device with pairing code” '), 'and copy the port and code below. You do this once.'));

  let built = null;
  function onState() {
    const s = app.status;
    title.textContent = s.message;
    hint.textContent = s.hint;
    steps.replaceChildren(s.steps.length ? stepList(s.steps) : h('p.dim', 'Working…'));
    const canOpen = ['chrome_closed', 'no_socket', 'cdp_error'].includes(s.phase) ? Object.entries(s.packages) : [];
    openers.replaceChildren(...canOpen.map(([pkg, name], i) =>
      button(`Open ${name}`, act(() => app.call('link.openChrome', { package: pkg })), i ? '' : 'primary')), again);
    again.classList.toggle('primary', !canOpen.length);
    const needsSetup = ['no_device', 'needs_pairing', 'offline', 'paused'].includes(s.phase);
    setup.hidden = !needsSetup;
    // Never rebuild the form while someone may be typing in it.
    const key = needsSetup ? `form:${s.pairing?.[0]?.port || ''}` : null;
    if (key === built || (needsSetup && setup.contains(document.activeElement))) return;
    built = key;
    if (needsSetup) {
      const returning = s.phase === 'no_device' && s.steps.length && /not need to pair/.test(s.hint);
      setup.replaceChildren(h('details', { open: !returning }, h('summary', 'Pair this phone (first time only)'), instructions(), pairForm()),
        h('details', h('summary', 'Connect by address instead'), connectForm()));
    }
  }

  return {
    el, onState,
    openPairing: () => sheet('Pair a phone', close => [instructions(), pairForm(close)]),
    openConnect: () => sheet('Connect by address', close => connectForm(close)),
  };
}
