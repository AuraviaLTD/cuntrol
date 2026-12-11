// Line breaks of a card's text (`cuntrol notify -p $'A\n\nB'`) show on the card and in the detail.
// Synthetic snapshot, no live mutations. Run: node tests/card-linebreaks-browser.cjs (needs Playwright).
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');

const root = path.resolve(__dirname, '..');
const state = fs.mkdtempSync(path.join(os.tmpdir(), 'cuntrol-linebreaks-'));
const port = Number(process.env.CUNTROL_TEST_PORT || 18988);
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
  await page.route('**/api/**', route => {
    const request = route.request(), endpoint = new URL(request.url()).pathname;
    if (request.method() === 'GET' && endpoint === '/api/snapshot') return route.fulfill({json: fixture});
    if (request.method() === 'GET' && endpoint === '/api/machines') return route.fulfill({json: {enabled: false, machines: []}});
    if (request.method() === 'GET' && endpoint === '/api/events') return route.fulfill({contentType: 'text/event-stream', body: `retry: 60000\n\ndata: ${fixture.version}\n\n`});
    return route.fulfill({status: 409, json: {error: 'Unexpected mutation'}});
  });
  await page.goto(base + '/?view=kanban');
  await page.locator('#workspace').waitFor({state: 'visible'});
  const multi = page.locator('[data-card-id="notify-multi"] .summary');
  // Card preview: paragraphs and single breaks kept; the sentence repeated by the next step left out.
  assert.equal(await multi.evaluate(el => el.textContent), 'Zwei Nachrichten senden? Ja gibt sie frei.\n\n#1 an Anna:\nHi Anna!\n\nKurzer Text.');
  assert.equal(await multi.evaluate(el => getComputedStyle(el).whiteSpace), 'pre-line');
  const lines = await multi.evaluate(el => Math.round(el.getBoundingClientRect().height / parseFloat(getComputedStyle(el).lineHeight)));
  assert.ok(lines >= 3, `preview shows its line breaks (got ${lines} lines)`);
  // A one-line text stays one line.
  assert.equal(await page.locator('[data-card-id="notify-flat"] .summary').evaluate(el => el.textContent), 'Erster Satz. Zweiter Satz.');
  // Opened card: the whole text with its breaks.
  await page.locator('[data-card-id="notify-multi"] .open').click();
  const detail = page.locator('#detail .detail-summary');
  assert.equal(await detail.evaluate(el => el.textContent), outcome);
  assert.ok(['pre-wrap', 'pre-line'].includes(await detail.evaluate(el => getComputedStyle(el).whiteSpace)));
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({passed: true, checks: ['card preview keeps line breaks and paragraphs', 'one-line preview unchanged', 'detail keeps line breaks']}));
})().catch(error => {console.error(error); process.exitCode = 1;}).finally(async () => {
  if (browser) await browser.close();
  server.kill('SIGTERM');
  fs.rmSync(state, {recursive: true, force: true});
});
