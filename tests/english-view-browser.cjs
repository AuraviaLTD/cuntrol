// English view: without a model on the server (503) the page says so once and keeps retrying;
// with one, card text turns English. Run: node tests/english-view-browser.cjs (needs Playwright).
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');

const root = path.resolve(__dirname, '..');
const state = fs.mkdtempSync(path.join(os.tmpdir(), 'cuntrol-english-'));
const port = Number(process.env.CUNTROL_TEST_PORT || 18989);
const base = `http://127.0.0.1:${port}`;
const server = spawn('python3', ['-m', 'cuntrol.server', '--config', 'examples/demo.json', '--state', state, '--port', String(port)],
  {cwd: root, stdio: ['ignore', 'pipe', 'pipe']});
const ready = new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(Error('Server startup timeout')), 10000);
  server.stdout.once('data', () => {clearTimeout(timer); resolve();});
  server.once('exit', code => {clearTimeout(timer); reject(Error(`Server exited: ${code}`));});
});
let browser;

(async () => {
  await ready;
  browser = await chromium.launch({headless: true, ...(process.env.CUNTROL_CHROME ? {executablePath: process.env.CUNTROL_CHROME} : {})});
  const page = await browser.newPage({viewport: {width: 1120, height: 900}});
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const now = new Date().toISOString();
  const base_card = {kind: 'Execution', project: 'test', visibility: 'private', status: 'Waiting', needs_owner: true,
    unread: true, urgency: 'normal', due_at: null, waiting_on: 'Veit', verified_at: now, source: 'cuntrol notify',
    evidence: 'Synthetic only', changes: [], replies: [], actions: [], action_results: [], attachments: [], choices: [], depends_on: []};
  const outcome = 'Zwei Nachrichten senden? Ja gibt sie frei.\n\n#1 an Anna:\nHi Anna!\n\nKurzer Text. Ansehen, erledigen, dann archivieren.';
  const cards = [
    {...base_card, id: 'notify-multi', revision: 'r1', title: 'Zwei Nachrichten senden?', outcome,
      next: 'Ansehen, erledigen, dann archivieren.'},
    {...base_card, id: 'notify-flat', revision: 'r1', title: 'Einzeilig', outcome: 'Erster Satz. Zweiter Satz.', next: 'Antworten.'},
  ];
  const fixture = {cards, version: 991101, instance_id: 'synthetic-linebreaks', frontend_version: 'synthetic-assets',
    local_action: null, source_error: null, thread_error: null, title: 'Synthetic', demo: true,
    csrf: 'synthetic-csrf', delivery_enabled: false, pairing_enabled: false};
  const asked = [];
  let modelReady = false;
  await page.route('**/api/**', route => {
    const request = route.request(), endpoint = new URL(request.url()).pathname;
    if (request.method() === 'GET' && endpoint === '/api/snapshot') return route.fulfill({json: fixture});
    if (request.method() === 'GET' && endpoint === '/api/machines') return route.fulfill({json: {enabled: false, machines: []}});
    if (request.method() === 'GET' && endpoint === '/api/events') return route.fulfill({contentType: 'text/event-stream', body: `retry: 60000\n\ndata: ${fixture.version}\n\n`});
    if (request.method() === 'POST' && endpoint === '/api/translate') {
      asked.push(request.postDataJSON().texts);
      if (!modelReady) return route.fulfill({status: 503, json: {error: 'nicht eingerichtet'}});
      return route.fulfill({json: {translations: request.postDataJSON().texts.map(t => t === 'Erster Satz. Zweiter Satz.' ? 'First sentence. Second sentence.' : t)}});
    }
    return route.fulfill({status: 409, json: {error: 'Unexpected mutation'}});
  });
  await page.clock.install();
  await page.addInitScript(() => localStorage.setItem('cuntrol-language', 'en'));
  await page.goto(base + '/?view=kanban');
  await page.locator('#workspace').waitFor({state: 'visible'});
  const flat = page.locator('[data-card-id="notify-flat"] .summary');
  await page.clock.runFor(1000);
  await page.locator('#toast', {hasText: 'not set up on the server'}).waitFor({state: 'visible'});
  assert.equal(await flat.textContent(), 'Erster Satz. Zweiter Satz.');
  const before = asked.length;
  assert.ok(before >= 1);
  await page.clock.runFor(10000);
  assert.equal(asked.length, before, 'no request storm while the model is missing');
  modelReady = true;  // set up on the server: the page picks it up without a reload
  await page.clock.runFor(62000);
  await page.waitForFunction(() => document.querySelector('[data-card-id="notify-flat"] .summary').textContent === 'First sentence. Second sentence.');
  await page.evaluate(() => window.cuntrolI18n.set('de'));
  assert.equal(await flat.textContent(), 'Erster Satz. Zweiter Satz.');
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({passed: true, checks: ['missing model is shown', 'no retry storm', 'translation arrives once the model is there', 'DE restores']}));
})().catch(error => {console.error(error); process.exitCode = 1;}).finally(async () => {
  if (browser) await browser.close();
  server.kill('SIGTERM');
  fs.rmSync(state, {recursive: true, force: true});
});
