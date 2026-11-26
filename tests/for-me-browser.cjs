// "Für mich": new decisions on top, seen and archived ones collapsed under "Für später".
// Same split as Attention.forMe (Android) and Attention.for_me (questions.py). Nothing is sent.
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const root = path.resolve(__dirname, '..');
const state = fs.mkdtempSync(path.join(os.tmpdir(), 'cuntrol-for-me-ui-'));
const port = 18997, base = `http://127.0.0.1:${port}`;
const server = spawn('python3', ['-m', 'cuntrol.server', '--config', 'examples/demo.json', '--state', state, '--port', String(port)], {cwd: root, stdio: ['ignore', 'pipe', 'pipe']});
const ready = new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(Error('Server startup timeout')), 10000);
  server.stdout.once('data', () => {clearTimeout(timer); resolve();});
  server.once('exit', code => {clearTimeout(timer); reject(Error('Server exited: ' + code));});
});
let browser;
(async () => {
  await ready;
  browser = await chromium.launch({headless: true, ...(process.env.CUNTROL_CHROME ? {executablePath: process.env.CUNTROL_CHROME} : {})});
  const page = await browser.newPage({viewport: {width: 1200, height: 900}});
  const errors = [], now = new Date().toISOString();
  page.on('pageerror', error => errors.push(error.message));
  const card = (id, title, fields) => ({id, title, revision: id + '-r1', kind: 'Execution', project: 'Demo', status: 'Waiting', visibility: 'team', needs_owner: true, unread: true, outcome: title, next: 'Entscheiden.', verified_at: now, source: 'Demo', thread_id: 'fixture-thread', replies: [], changes: [], actions: [], choices: ['Ja', 'Nein'], attachments: [], depends_on: [], ...fields});
  const fresh = card('decision:new', 'New decision');
  const seen = card('decision:seen', 'Seen decision', {unread: false});
  const parked = card('decision:parked', 'Parked decision', {unread: false, archived: true, parked: {state: 'parked', reason: 'seit 30 Tagen unverändert', at: 1}});
  const done = card('decision:done', 'Done decision', {unread: false, status: 'Done'});
  const fixture = {cards: [seen, fresh, parked, done], version: 1, demo: false, csrf: 'test', delivery_enabled: true, pairing_enabled: false, local_action: null, source_error: null};
  await page.route('**/api/**', route => {
    const request = route.request(), endpoint = new URL(request.url()).pathname;
    if (request.method() === 'GET' && endpoint === '/api/snapshot') return route.fulfill({json: fixture});
    if (request.method() === 'GET' && endpoint === '/api/machines') return route.fulfill({json: {enabled: false, machines: []}});
    if (request.method() === 'GET' && endpoint === '/api/usage') return route.fulfill({json: {enabled: false, accounts: []}});
    if (request.method() === 'GET' && endpoint === '/api/events') return route.fulfill({contentType: 'text/event-stream', body: 'retry: 60000\n\n'});
    return route.fulfill({status: 409, json: {error: 'Unexpected request'}});
  });
  await page.goto(base + '/?view=inbox');
  await page.locator('#workspace').waitFor({state: 'visible'});
  const top = page.locator('#board > .grid [data-card-id], #board > section [data-card-id]');
  const later = page.locator('details.for-later');
  await page.locator('[data-card-id="decision:new"]').waitFor();
  assert.deepEqual(await top.evaluateAll(nodes => nodes.map(n => n.dataset.cardId)), ['decision:new']);
  assert.equal(await page.locator('#nav-count').innerText(), '1', 'only new decisions count');
  assert.equal(await later.getAttribute('open'), null, 'closed by default');
  assert.match(await later.locator('> summary').innerText(), /Für später\s*2/);
  assert.equal(await page.locator('[data-card-id="decision:done"]').count(), 0);
  assert.equal(await page.locator('[data-card-id="decision:seen"]').isVisible(), false);

  await later.locator('> summary').click();
  assert.equal(await page.locator('[data-card-id="decision:seen"]').isVisible(), true);
  const archive = later.locator('details.for-later-archive');
  assert.equal(await page.locator('[data-card-id="decision:parked"]').isVisible(), false);
  await archive.locator('> summary').click();
  const parkedCard = page.locator('[data-card-id="decision:parked"]');
  assert.equal(await parkedCard.isVisible(), true);
  assert.match(await parkedCard.locator('.parked-note').innerText(), /Zurückgestellt: seit 30 Tagen unverändert/);
  assert.equal(await parkedCard.locator('[data-card-archive]').getAttribute('data-archived'), 'false', 'offers Wiederherstellen');

  // A live update redraws the board: the open sections stay open.
  fixture.version++; await page.evaluate(() => refresh());
  assert.equal(await later.getAttribute('open'), '');
  assert.equal(await archive.getAttribute('open'), '');

  // A new revision from the writer makes the seen card unread: it moves back up and counts.
  Object.assign(seen, {unread: true, revision: 'decision:seen-r2', next: 'Neu entscheiden.'}); fixture.version++;
  await page.evaluate(() => refresh());
  assert.deepEqual((await top.evaluateAll(nodes => nodes.map(n => n.dataset.cardId))).sort(), ['decision:new', 'decision:seen']);
  assert.equal(await page.locator('#nav-count').innerText(), '2');
  assert.match(await later.locator('> summary').innerText(), /Für später\s*1/);
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({passed: true}));
})().catch(error => {console.error(error); process.exitCode = 1;}).finally(async () => {
  await browser?.close();
  if (server.exitCode === null) {const stopped = new Promise(resolve => server.once('exit', resolve)); server.kill('SIGTERM'); await stopped;}
  fs.rmSync(state, {recursive: true, force: true});
});
