// Search and three priorities in the cockpit and the inbox page: synthetic cards, intercepted APIs, no live sends.
// Run: node tests/priority-browser.cjs (needs Playwright; CUNTROL_CHROME may point to a Chromium binary).
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const root = path.resolve(__dirname, '..');
const state = fs.mkdtempSync(path.join(os.tmpdir(), 'cuntrol-priority-'));
const port = Number(process.env.CUNTROL_TEST_PORT || 18997);
const base = `http://127.0.0.1:${port}`;
// The demo config plus an (empty) inbox, so /inbox/ is served; its state API is intercepted below.
const config = path.join(state, 'config.json');
for (const dir of ['inbox-state', 'inbox-records']) fs.mkdirSync(path.join(state, dir));
fs.writeFileSync(config, JSON.stringify({...JSON.parse(fs.readFileSync(path.join(root, 'examples/demo.json'), 'utf8')),
  inbox: {state: path.join(state, 'inbox-state'), records: path.join(state, 'inbox-records')}}));
const server = spawn('python3', ['-m', 'cuntrol.server', '--config', config, '--state', path.join(state, 'cockpit'), '--port', String(port)],
  {cwd: root, stdio: ['ignore', 'pipe', 'pipe']});
const ready = new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(Error('Server startup timeout')), 10000);
  server.stdout.once('data', () => {clearTimeout(timer); resolve();});
  server.once('exit', code => {clearTimeout(timer); reject(Error('Server exited: ' + code));});
});
let browser;

(async () => {
  await ready;
  browser = await chromium.launch({headless: true, ...(process.env.CUNTROL_CHROME ? {executablePath: process.env.CUNTROL_CHROME} : {})});
  const page = await browser.newPage({viewport: {width: 1440, height: 1040}});
  page.setDefaultTimeout(10000);
  const errors = [], unexpected = [], posted = [];
  page.on('pageerror', error => errors.push(error.message));
  const now = new Date(), revision = 'synthetic-priority-revision';
  const card = (id, title, fields = {}) => ({id, title, revision, kind: 'Execution', project: 'Alpha', status: 'Waiting',
    visibility: 'team', needs_owner: true, unread: true, urgency: 'normal',  // unread: "Für mich" shows them under "jetzt" (forMeSplit)
    outcome: '', next: '', waiting_on: '',
    verified_at: now.toISOString(), source: 'Meldungen an Veit', changes: [], replies: [], actions: [], action_results: [],
    attachments: [], choices: [], depends_on: [], ...fields});
  const cards = [
    card('gmail:refund', 'Rückerstattung für Pascal prüfen', {urgency: 'urgent', priority: 'urgent', priority_source: 'urgent',
      source: 'Private Mailtriage und Assistenz', next: 'Stripe öffnen'}),
    card('notify-migration', 'Migration löscht Spalte X – ok?', {priority: 'normal', priority_source: 'normal', project: 'helio-web'}),
    card('paperclip-attention-openai', 'Connect OpenAI', {urgency: 'low', priority: 'low', priority_source: 'low', project: 'Infrastructure'}),
    // Seen: waits under "Für später"; search and the priority filter apply there too.
    card('task:seen-invoice', 'Rechnung Vattenfall prüfen', {unread: false, priority: 'urgent', priority_source: 'urgent', urgency: 'urgent'}),
  ];
  const fixture = {cards, version: 950001, local_action: null, source_error: null, title: 'Synthetic priority test', demo: true,
    csrf: 'synthetic-csrf', delivery_enabled: false, pairing_enabled: false};
  const inboxState = {csrf: 'synthetic-csrf', push: {available: false}, feeder: {at: now.toISOString(), errors: []}, cards: [
    {id: 'phantasia:7:q1', type: 'phantasia', kind: 'Execution', needs_owner: true, case: 7, customer: 'Kim', title: 'Rabatt?',
      question: 'Rabatt geben?', options: ['Ja', 'Nein'], recommended: 0, asked_at: now.toISOString(), instance_key: 'k1'},
    {id: 'claude:local_x:toolu_1', type: 'claude', kind: 'Execution', needs_owner: true, title: 'Soll ich deployen?', project: 'helio',
      chat: 'local_x', chat_title: 'HELIO Deploy', asked_at: now.toISOString(), instance_key: 'k2'},
  ]};
  await page.route('**/api/**', async route => {
    const request = route.request(), endpoint = new URL(request.url()).pathname;
    if (request.method() === 'GET' && endpoint === '/api/snapshot') return route.fulfill({json: fixture});
    if (request.method() === 'GET' && endpoint === '/api/machines') return route.fulfill({json: {enabled: false, interval_seconds: 30, machines: []}});
    if (request.method() === 'GET' && endpoint === '/api/usage') return route.fulfill({json: {enabled: false, accounts: [], errors: []}});
    if (request.method() === 'GET' && endpoint === '/api/usage/control') return route.fulfill({json: {enabled: false, state: 'disabled'}});
    if (request.method() === 'GET' && endpoint === '/api/events') return route.fulfill({contentType: 'text/event-stream', body: `retry: 60000\n\ndata: ${fixture.version}\n\n`});
    if (request.method() === 'GET' && endpoint === '/inbox/api/count') return route.fulfill({json: {open: 0}});
    if (request.method() === 'GET' && endpoint === '/inbox/api/state') return route.fulfill({json: inboxState});
    if (request.method() === 'POST' && endpoint === '/api/priority') {
      const body = JSON.parse(request.postData());
      posted.push(body);
      const target = fixture.cards.find(c => c.id === body.card);
      target.priority = body.priority;
      target.priority_manual = body.priority === target.priority_source ? null : body.priority;
      fixture.version++;
      return route.fulfill({json: {ok: true}});
    }
    unexpected.push(request.method() + ' ' + endpoint);
    return route.fulfill({status: 409, json: {error: 'Unexpected request in isolated priority test'}});
  });
  const visible = () => page.locator('#board > .grid .card[data-card-id], #board .blocker-group .card[data-card-id]').evaluateAll(items => items.map(i => i.dataset.cardId));
  const folded = () => page.locator('#board .low-fold .card[data-card-id]').evaluateAll(items => items.map(i => i.dataset.cardId));

  await page.goto(base + '/?view=inbox');
  await page.locator('#workspace').waitFor({state: 'visible'});
  // "Für mich": urgent first, low folded away below and not counted.
  assert.deepEqual(await visible(), ['gmail:refund', 'notify-migration']);
  assert.deepEqual(await folded(), ['paperclip-attention-openai']);
  assert.equal(await page.locator('#board .low-fold').evaluate(el => el.open), false, 'Low cards must start folded');
  assert.equal(await page.locator('#nav-count').innerText(), '2', 'Low cards must not count');
  // The "Braucht mich" chip counts what its filter shows: every open decision, seen ones too (app 1.5), without Egal.
  assert.equal(await page.locator('#metrics [data-status-filter="attention"] b').innerText(), '3', '"Braucht mich" must leave out Egal');
  assert.ok((await page.locator('#board .low-fold summary').innerText()).includes('Egal'));
  assert.ok((await page.locator('[data-card-id="gmail:refund"] .urgency-badge').innerText()).includes('Dringend'));
  assert.ok((await page.locator('[data-card-id="paperclip-attention-openai"] .urgency-badge').textContent()).includes('Egal'), 'folded: hidden, so textContent');
  // The fold stays open across a re-render.
  await page.locator('#board .low-fold summary').click();
  fixture.version++; await page.evaluate(() => refresh());
  assert.equal(await page.locator('#board .low-fold').evaluate(el => el.open), true, 'The fold closed on refresh');
  fs.mkdirSync(path.join(root, 'output'), {recursive: true});
  await page.screenshot({path: path.join(root, 'output/priority-forme-desktop.png'), fullPage: true});

  // "Für später" holds the seen card and is not counted.
  const later = () => page.locator('#board .for-later .card[data-card-id]').evaluateAll(items => items.map(i => i.dataset.cardId));
  assert.deepEqual(await later(), ['task:seen-invoice']);
  await page.locator('#search').fill('vattenfall');
  assert.deepEqual([await visible(), await later()], [[], ['task:seen-invoice']], 'Search must reach "Für später"');
  await page.locator('#search').fill('');
  await page.locator('#priority-filter').selectOption('low');
  assert.deepEqual(await later(), [], 'The priority filter must reach "Für später"');
  await page.locator('#priority-filter').selectOption('all');

  // Search: every word, any order, accents ignored, source and id included.
  await page.locator('#search').fill('ruckerstattung PASCAL');
  assert.deepEqual(await visible(), ['gmail:refund']);
  await page.locator('#search').fill('mailtriage');
  assert.deepEqual(await visible(), ['gmail:refund']);
  await page.locator('#search').fill('paperclip');
  assert.deepEqual([...await visible(), ...await folded()], ['paperclip-attention-openai']);
  await page.locator('#search').fill('gibt es nicht');
  assert.ok((await page.locator('#board .empty').innerText()).includes('Keine passenden Meldungen'), 'A search with no hit must say so');
  await page.locator('#search').fill('');

  // Priority filter: low shows flat, and the URL keeps it.
  await page.locator('#priority-filter').selectOption('low');
  assert.deepEqual(await visible(), ['paperclip-attention-openai']);
  assert.equal(await page.locator('#board .low-fold').count(), 0);
  assert.equal(new URL(page.url()).searchParams.get('prio'), 'low');
  await page.reload(); await page.locator('#workspace').waitFor({state: 'visible'});
  assert.equal(await page.locator('#priority-filter').inputValue(), 'low', 'Priority filter lost on reload');
  await page.locator('#priority-filter').selectOption('all');
  assert.equal(new URL(page.url()).searchParams.get('prio'), null);

  // Hand-set priority from the card: the card moves into the fold at once.
  const picker = page.locator('[data-card-priority="notify-migration"]');
  assert.deepEqual(await picker.locator('option').allInnerTexts(), ['Dringend', 'Normal (Quelle)', 'Egal']);
  // A snapshot arriving while the picker is open must not rebuild the board under it.
  await picker.focus();
  fixture.version++; await page.evaluate(() => refresh());
  assert.equal(await page.evaluate(() => document.activeElement?.dataset.cardPriority), 'notify-migration', 'Refresh replaced the focused picker');
  await picker.selectOption('low');
  await page.waitForFunction(() => document.querySelectorAll('#board .low-fold .card').length === 2);
  assert.deepEqual(posted, [{card: 'notify-migration', revision, priority: 'low'}]);
  assert.deepEqual(await visible(), ['gmail:refund']);
  assert.equal(await page.locator('#nav-count').innerText(), '1');
  assert.ok((await page.locator('#toast').innerText()).includes('Priorität: Egal'));
  assert.ok((await page.locator('[data-card-id="notify-migration"] .urgency-badge').textContent()).includes('✋'), 'Hand-set marker missing');
  // Undo restores the old level.
  await page.locator('#toast .toast-action').click();
  await page.waitForFunction(() => document.querySelectorAll('#board .low-fold .card').length === 1);
  assert.deepEqual(posted.at(-1), {card: 'notify-migration', revision, priority: 'normal'});
  // The detail dialog offers the same choice.
  await page.locator('[data-card-id="gmail:refund"] .open').click();
  assert.equal(await page.locator('#priority-detail').inputValue(), 'urgent');
  await page.locator('#priority-detail').selectOption('normal');
  await page.waitForFunction(() => document.querySelector('#priority-detail')?.value === 'normal');
  assert.deepEqual(posted.at(-1), {card: 'gmail:refund', revision, priority: 'normal'});
  await page.keyboard.press('Escape');

  // 375 px: controls stay usable.
  await page.setViewportSize({width: 375, height: 812});
  const box = await page.locator('#priority-filter').boundingBox();
  assert.ok(box && box.width > 80 && box.x + box.width <= 375, 'Priority filter does not fit a phone');
  await page.screenshot({path: path.join(root, 'output/priority-forme-phone.png'), fullPage: true});
  // The detail's priority picker must not widen the dialog on a phone.
  await page.locator('[data-card-id="gmail:refund"] .open').click();
  await page.locator('#priority-detail').waitFor();
  assert.equal(await page.locator('#detail').evaluate(d => d.scrollWidth > d.clientWidth + 1), false, 'Priority picker widens the detail on a phone');
  await page.screenshot({path: path.join(root, 'output/priority-detail-phone.png')});
  await page.keyboard.press('Escape');

  // Inbox page search.
  await page.setViewportSize({width: 1000, height: 900});
  await page.goto(base + '/inbox/');
  await page.locator('#main article').first().waitFor();
  const inboxCards = () => page.locator('#main article').count();
  const all = await inboxCards();
  await page.locator('#search').fill('c7 kim');
  assert.equal(await inboxCards(), 1);
  await page.screenshot({path: path.join(root, 'output/priority-inbox-search.png')});
  assert.ok((await page.locator('#main').innerText()).includes('Rabatt'));
  await page.locator('#search').fill('helio deploy');
  assert.ok((await page.locator('#main').innerText()).includes('Soll ich deployen?'));
  assert.ok(!(await page.locator('#main').innerText()).includes('Rabatt geben?'));
  await page.locator('#search').fill('nichts davon');
  assert.ok((await page.locator('#main').innerText()).includes('Keine Treffer'));
  await page.locator('#search').fill('');
  assert.equal(await inboxCards(), all);

  assert.deepEqual(unexpected, [], 'Unexpected API calls');
  assert.deepEqual(errors, [], 'Browser JavaScript errors');
  console.log(JSON.stringify({passed: true, checks: ['low fold and count', 'fold survives refresh', 'search words/accents/source/id',
    'empty search state', 'priority filter and URL', 'card picker, toast and undo', 'detail picker', '375px filter', 'inbox search']}));
})().catch(error => {console.error(error); process.exitCode = 1;}).finally(async () => {
  await browser?.close();
  if (server.exitCode === null) {
    const stopped = new Promise(resolve => server.once('exit', resolve));
    server.kill('SIGTERM'); await stopped;
  }
  fs.rmSync(state, {recursive: true, force: true});
});
