// English view: a stuck translation never piles up requests (one at a time), "later" answers
// come back after a pause, and translations land on the page.
const {chromium} = require('playwright');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const root = path.resolve(__dirname, '..');
const state = fs.mkdtempSync(path.join(os.tmpdir(), 'cuntrol-translate-'));
const port = Number(process.env.CUNTROL_TEST_PORT || 18993);
const server = spawn('python3', ['-m', 'cuntrol.server', '--config', 'examples/demo.json', '--state', state, '--port', String(port)], {cwd: root, stdio: ['ignore', 'pipe', 'pipe']});
const ready = new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(Error('Server startup timeout')), 10000);
  server.stdout.once('data', () => { clearTimeout(timer); resolve(); });
  server.once('exit', code => { clearTimeout(timer); reject(Error('Server exited: ' + code)); });
});
const sleep = ms => new Promise(r => setTimeout(r, ms));
let browser;
(async () => {
  await ready;
  browser = await chromium.launch({headless: true, ...(process.env.CUNTROL_CHROME ? {executablePath: process.env.CUNTROL_CHROME} : {})});
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  let open = 0, most = 0, calls = 0, mode = 'hold';
  const held = [];
  await page.route('**/api/translate', async route => {
    calls++; open++; most = Math.max(most, open);
    const texts = route.request().postDataJSON().texts;
    if (mode === 'hold') await new Promise(r => held.push(r));
    const translations = mode === 'later' || mode === 'hold' ? texts.map(() => null) : texts.map(t => 'EN ' + t);
    open--;
    await route.fulfill({json: {translations}});
  });
  await page.goto(`http://127.0.0.1:${port}`);
  await page.locator('#access').fill(fs.readFileSync(path.join(state, 'access-token'), 'utf8').trim());
  await page.getByRole('button', {name: 'Arbeitsraum öffnen'}).click();
  await page.locator('#workspace').waitFor({state: 'visible'});
  await page.evaluate(() => localStorage.setItem('cuntrol-language', 'en'));
  await page.reload();
  await page.locator('#workspace').waitFor({state: 'visible'});
  await sleep(3000);
  if (calls !== 1 || most !== 1) throw Error(`stuck translation: ${calls} requests, ${most} at once (want 1)`);
  // The page still answers while the translation hangs.
  const ok = await page.evaluate(async () => (await fetch('/api/snapshot')).ok);
  if (!ok) throw Error('snapshot blocked while translation hangs');
  mode = 'later'; held.forEach(r => r());
  await sleep(1500);
  if (calls !== 1) throw Error(`"later" retried without a pause (${calls} requests)`);
  mode = 'done';
  await page.waitForFunction(() => document.body.innerText.includes('EN '), null, {timeout: 15000});
  if (errors.length) throw Error(errors.join('; '));
  console.log(JSON.stringify({passed: true, requests: calls, mostAtOnce: most}));
})().catch(e => { console.error(e); process.exitCode = 1; }).finally(async () => { await browser?.close(); server.kill(); });
