// Drives the real interface against a running backend. Needs a PC with Node.
//   npm i playwright-core
//   python -m tests.site 20500 &          (the page being inspected)
//   LINK="http://127.0.0.1:8765/?token=..." CHROME=/path/to/chrome node tests/ui/check.mjs
// CHROME runs the interface. The inspected browser is whatever the backend is connected to.
// SHOTS=folder saves screenshots.
import { chromium } from 'playwright-core';

const { LINK, CHROME, SHOTS, SITE: S = 'http://127.0.0.1:20500/' } = process.env;
const browser = await chromium.launch({ executablePath: CHROME, args: ['--no-sandbox', '--no-zygote', '--disable-gpu'] });
const page = await (await browser.newContext({ viewport: { width: 390, height: 780 }, deviceScaleFactor: 2, hasTouch: true, isMobile: true })).newPage();
const problems = [];
page.on('console', m => ['error', 'warning'].includes(m.type()) && problems.push(m.text()));
page.on('pageerror', e => problems.push(e.stack));
page.setDefaultTimeout(6000);
await page.goto(LINK);
const shot = async (_, name) => { if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` }); };
const nav = (_, name) => page.locator('#nav button', { hasText: name }).click();
let failed = 0;
const ok = (name, value) => { failed += !value; console.log(value ? 'ok  ' : 'FAIL', name); };
await page.waitForSelector('.tabs li');
await page.fill('.address input', S); await page.keyboard.press('Enter'); await page.waitForTimeout(1500);
await nav(page, 'Network'); await page.waitForTimeout(400);
ok('load recorded', await page.locator('button.request').count() >= 3);
await page.locator('.network .subtabs button', { hasText: 'Images' }).click(); await page.waitForTimeout(200);
ok('image filter', await page.locator('button.request').count() === 1);
await page.locator('button.request').first().click(); await page.locator('.network .subtabs button', { hasText: 'Response' }).click(); await page.waitForSelector('img.preview'); await page.waitForTimeout(300);
ok('image preview', (await page.locator('.view:not([hidden]) .scroll').innerText()).includes('1 × 1'));
await page.locator('[aria-label="Back to requests"]').click();
// elements editing
await nav(page, 'Elements'); await page.waitForSelector('.node.selected');
await page.locator('.node', { hasText: '<h1' }).first().click(); await page.waitForTimeout(400);
ok('winner not struck', !(await page.locator('.rule li', { hasText: 'font-weight: 700' }).getAttribute('class') || '').includes('lost'));
await shot(page, 'styles');
await page.locator('.rule', { hasText: '.card' }).locator('li', { hasText: 'padding' }).locator('button').click();
await page.locator('dialog input').nth(1).fill('30px'); await shot(page, 'editprop'); await page.locator('dialog .primary').click(); await page.waitForTimeout(400);
await page.locator('[aria-label="Add a property to element.style"]').click();
await page.locator('dialog input').nth(0).fill('background'); await page.locator('dialog input').nth(1).fill('tomato'); await page.locator('dialog .primary').click(); await page.waitForTimeout(400);
await page.locator('[aria-label="Add a property to element.style"]').click();
await page.locator('dialog input').nth(0).fill('width'); await page.locator('dialog input').nth(1).fill('200px'); await page.locator('dialog .primary').click(); await page.waitForTimeout(400);
await page.locator('.rule', { hasText: 'element.style' }).locator('input[type=checkbox]').first().click(); await page.waitForTimeout(400);
ok('inline attr shown', (await page.locator('.node.selected').innerText()).includes('/* background: tomato; */ width: 200px;'));
await page.locator('.elements .subtabs button', { hasText: 'Layout' }).click(); await page.waitForTimeout(400); await shot(page, 'layout');
ok('box', (await page.locator('.boxmodel').innerText()).includes('200'));
await page.locator('.elements .subtabs button', { hasText: 'Computed' }).click(); await page.waitForTimeout(300);
await page.fill('.pane .search input', 'padding-top'); ok('computed', (await page.locator('.props').textContent()).includes('30px'));
await page.locator('.elements .subtabs button', { hasText: 'Attributes' }).click(); await page.waitForTimeout(300);
await page.locator('.attr-main', { hasText: 'data-role' }).click(); await page.locator('dialog input').fill('via-ui'); await page.locator('dialog .primary').click(); await page.waitForTimeout(400);
ok('attr', (await page.locator('.node.selected').innerText()).includes('via-ui'));
await page.locator('.text-row').first().click(); await page.locator('dialog textarea').fill('Howdy '); await page.locator('dialog .primary').click(); await page.waitForTimeout(400);
await shot(page, 'attrs');
await page.fill('.elements .toolbar input', 'li'); await page.keyboard.press('Enter'); await page.waitForTimeout(500); await page.keyboard.press('Enter'); await page.waitForTimeout(500);
ok('search', (await page.locator('.hits').innerText()).startsWith('2/'));
// drawer
await page.locator('button[aria-label="Console drawer"]').click(); await page.waitForTimeout(300);
await page.fill('#drawer textarea', "document.querySelector('h1').textContent"); await page.keyboard.press('Enter'); await page.waitForTimeout(400);
ok('text edit', (await page.locator('#drawer').innerText()).includes('"Howdy DevTools"'));
await page.fill('#drawer textarea', "document.body.prepend(document.createElement('nav')); console.log('%cstyled %s', 'color:red', 'yes')"); await page.keyboard.press('Enter'); await page.waitForTimeout(400);
ok('live DOM', (await page.locator('.tree').innerText()).includes('<nav>')); ok('format', (await page.locator('#drawer').innerText()).includes('styled yes'));
await shot(page, 'drawer');
await page.fill('#drawer textarea', "confirm('Sure?')"); await page.keyboard.press('Enter'); await page.waitForSelector('dialog'); await shot(page, 'dialog');
await page.locator('dialog .primary').click(); await page.waitForTimeout(400); ok('dialog answered', (await page.locator('#drawer .entry.result').last().innerText()).trim() === 'true');
await page.locator('button[aria-label="Console drawer"]').click();
// storage
await nav(page, 'Storage'); await page.waitForTimeout(400);
await page.locator('.storage .subtabs button', { hasText: 'IndexedDB' }).click(); await page.waitForTimeout(500);
await page.locator('.kv-row', { hasText: 'items' }).click(); await page.waitForTimeout(400); await shot(page, 'idb'); ok('idb record', (await page.locator('dialog').innerText()).includes('apple')); await page.locator('dialog [aria-label=Close]').click();
await page.locator('.storage .subtabs button', { hasText: 'Local' }).click(); await page.waitForTimeout(400);
await page.locator('[aria-label="Delete all local storage items"]').click(); await shot(page, 'confirm'); await page.locator('dialog button', { hasText: 'Keep' }).click(); await page.waitForTimeout(300);
ok('kept', await page.locator('.kv-row').count() === 1);
await page.locator('.storage .subtabs button', { hasText: 'Clear' }).click(); await page.waitForTimeout(400); await shot(page, 'clear');
// device emulation
await nav(page, 'Device'); await page.waitForTimeout(400); await page.locator('.chips button', { hasText: 'iPhone' }).click(); await page.locator('button', { hasText: 'Emulate' }).click(); await page.waitForTimeout(700);
ok('emulated', (await page.locator('.emulated').innerText()).includes('393 × 852')); await page.locator('.emulated').scrollIntoViewIfNeeded(); await shot(page, 'emul');
await page.locator('button', { hasText: 'Stop emulating' }).click(); await page.waitForTimeout(500); ok('emulation off', !await page.locator('.emulated').count());
// switcher
await page.locator('.current').click(); await page.waitForTimeout(300); await shot(page, 'switcher'); await page.locator('dialog [aria-label=Close]').click();
// reload keeps the selected tab and logs
await page.reload(); await page.waitForTimeout(900); await nav(page, 'Console'); await page.waitForTimeout(300); ok('logs survive UI reload', (await page.locator('.console-log').innerText()).includes('page ready'));
ok(`no script errors ${problems.join('; ')}`, !problems.length);
await browser.close();
process.exit(failed ? 1 : 0);
