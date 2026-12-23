// Device panel: real device facts, page metrics and emulation, kept apart.
import { h, button, act, kv, fail, toast } from './ui.js';

const PRESETS = [
  ['Small phone', 360, 640, 3, true], ['Phone', 412, 915, 2.625, true], ['iPhone size', 393, 852, 3, true],
  ['Tablet', 820, 1180, 2, true], ['Laptop', 1366, 768, 1, false],
];
const DESKTOP_UA = major => `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${major}.0.0.0 Safari/537.36`;

const metrics = p => kv([
  ['Viewport', `${p.innerWidth} × ${p.innerHeight} CSS px`], ['Page size', `${p.pageWidth} × ${p.pageHeight} CSS px`],
  ['Screen', `${p.screenWidth} × ${p.screenHeight} CSS px`], ['Device scale factor', p.dpr], ['Orientation', p.orientation],
  ['Touch points', p.touch], ['Language', p.language], ['Platform', p.platform], ['CPU threads', p.cores],
  ['Device memory', p.memory && `${p.memory} GB (rounded by Chrome)`], ['Online', p.online ? 'Yes' : 'No'],
  ['Visibility', p.visibility], ['User agent', p.ua]]);

export function createDevice(app) {
  const facts = h('div'), form = h('section.card'), el = h('div.scroll.pad.device', facts, form);
  let built = false;

  async function load() {
    if (!app.api.online) return facts.replaceChildren(h('p.none', 'The backend is not reachable.'));
    const info = await app.call('device.info', app.session ? { targetId: app.selected } : {});
    const e = info.emulation;
    facts.replaceChildren(...[
      h('section.card', h('header', h('h3', 'Android device'), h('em.tag.live', 'Actual')),
        Object.keys(info.android).length ? kv(Object.entries(info.android)) : h('p.dim', 'No Android device is connected.')),
      h('section.card', h('header', h('h3', 'Browser'), h('em.tag.live', 'Actual')), Object.keys(info.browser).length ? kv([['Version', info.browser.Browser], ['Package', info.browser['Android-Package']],
        ['V8', info.browser['V8-Version']], ['Protocol', info.browser['Protocol-Version']], ['User agent', info.browser['User-Agent']]]) : h('p.dim', 'Chrome is not connected.')),
      info.error && h('section.card', h('p.error', info.error)),
      e && h('section.card.emulated', h('header', h('h3', 'What the page sees'), h('em.tag.warn', 'Emulated')),
        e.problems.length ? h('p.error', `Chrome did not apply everything: ${e.problems.join('. ')}`) : null, metrics(info.page)),
      e && info.actual && h('section.card', h('header', h('h3', 'Page before emulation'), h('em.tag.live', 'Actual')), metrics(info.actual)),
      !e && info.page && h('section.card', h('header', h('h3', 'Page'), h('em.tag.live', 'Actual')), metrics(info.page)),
      h('div.actions', button('Refresh', act(load)))].filter(Boolean));
    drawForm(e);
  }

  function drawForm(active) {
    form.hidden = !app.session;
    if (form.hidden || (built && form.contains(document.activeElement))) return;
    built = true;
    const input = (label, name, value, extra) => [h('label', h('span', label), h('input.mono', { name, value, inputMode: 'decimal', ...extra }))];
    const box = h('form.fields', {
      onsubmit: ev => {
        ev.preventDefault();
        act(async () => {
          const f = ev.target.elements, major = (app.status.browser.Browser || '').match(/\/(\d+)/)?.[1] || '150';
          const r = await app.tab('device.emulate', { width: f.w.value, height: f.h.value, dpr: f.dpr.value, mobile: f.mobile.checked, ua: f.desktop.checked ? DESKTOP_UA(major) : '' });
          toast(r.problems.length ? 'Applied in part' : 'Emulation is on', { hint: r.problems.length ? '' : 'Reload the page if it only checks at start-up.' });
          document.activeElement?.blur();
          await load();
        })();
      },
    },
    h('div.chips', PRESETS.map(([name, w, hh, dpr, mobile]) => h('button', { onclick: () => { const f = box.elements; f.w.value = w; f.h.value = hh; f.dpr.value = dpr; f.mobile.checked = mobile; } }, name))),
    h('div.trio', input('Width', 'w', active?.width || 412), input('Height', 'h', active?.height || 915), input('Scale factor', 'dpr', active?.dpr || 2.625)),
    h('label.check', h('input', { type: 'checkbox', name: 'mobile', checked: active?.mobile ?? true }), 'Mobile viewport and touch'),
    h('label.check', h('input', { type: 'checkbox', name: 'desktop', checked: Boolean(active?.ua) }), 'Send a desktop user agent'),
    h('div.actions', h('button.btn.primary', { type: 'submit' }, 'Emulate'),
      active && button('Stop emulating', act(async () => { await app.tab('device.reset'); built = false; await load(); }))));
    form.replaceChildren(h('h3', 'Emulate another device'), h('p.dim', 'Affects only the inspected tab and ends when it is released. The result is read back from the page.'), box);
  }
  return { el, show() { built = false; load().catch(fail); }, onTab() { built = false; if (el.isConnected) load().catch(fail); } };
}
