// Isolated mail-card regression: synthetic snapshot and no live mutations.
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');

const root = path.resolve(__dirname, '..');
const state = fs.mkdtempSync(path.join(os.tmpdir(), 'cuntrol-mail-preview-'));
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
  const card = {id: 'gmail:synthetic-short', title: 'Kurze Testmail', project: 'Privat', kind: 'Mail',
    revision: 'mail-r1', visibility: 'team', status: 'To-Do', needs_owner: false, unread: true,
    urgency: 'normal', due_at: null, outcome: 'Neue kurze Nachricht.', next: 'Nachricht einordnen.', waiting_on: '',
    verified_at: now, source: 'Synthetic mail fixture', evidence: 'Synthetic only', thread_id: 'synthetic-owner',
    source_url: 'https://mail.google.com/mail/u/0/#all/synthetic-message',
    mail_from: 'FanClave Operations <operations@example.test>',
    mail_to: 'Creator <creator@example.test>',
    mail_subject: 'A reviewable pilot invitation', mail_status: 'draft',
    mail_preview: 'Hallo <b>Veit</b>,\ndies ist die vollständige kurze Nachricht.',
    changes: [], replies: [], actions: [], action_results: [], attachments: [], choices: [], depends_on: []};
  const fixture = {cards: [card], version: 991001, instance_id: 'synthetic-mail', frontend_version: 'synthetic-assets',
    local_action: null, source_error: null, thread_error: null, title: 'Synthetic mail', demo: true,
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
  const overview = page.locator('[data-card-id="gmail:synthetic-short"]');
  assert.equal(await overview.locator('.mail-preview p').innerText(), card.mail_preview);
  assert.ok((await overview.locator('.mail-preview').innerText()).includes(card.mail_to));
  assert.ok((await overview.locator('.mail-preview').innerText()).includes(card.mail_from));
  assert.ok((await overview.locator('.mail-preview').innerText()).includes(card.mail_subject));
  assert.ok((await overview.locator('.mail-status').innerText()).includes('Entwurf · nicht gesendet'));
  assert.equal(await overview.locator('.mail-preview b').count(), 0, 'Mail HTML was interpreted');
  const link = overview.locator('.source-link');
  assert.equal(await link.getAttribute('href'), card.source_url);
  assert.ok((await link.innerText()).includes('Gmail öffnen'));
  assert.equal(await overview.evaluate(element => element.scrollWidth <= element.clientWidth), true, 'Mail card controls overflow horizontally');
  assert.equal(await page.locator('#detail').evaluate(dialog => dialog.open), false);
  assert.equal(await link.getAttribute('target'), '_blank');
  assert.equal(await link.getAttribute('rel'), 'noopener noreferrer');
  await overview.locator('.open').click();
  assert.equal(await page.locator('#detail .mail-preview p').innerText(), card.mail_preview);
  assert.ok((await page.locator('#detail .mail-preview').innerText()).includes(card.mail_to));
  assert.equal(await page.locator('#detail .source-link').getAttribute('href'), card.source_url);
  await page.evaluate(() => window.cuntrolI18n.set('en'));
  assert.ok((await page.locator('[data-card-id="gmail:synthetic-short"] .source-link').innerText()).includes('Open Gmail'));
  assert.equal(await page.locator('#detail .mail-preview').getAttribute('aria-label'), 'Email draft');
  assert.ok((await page.locator('#detail .mail-status').innerText()).includes('Draft · not sent'));
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({passed: true, checks: ['complete structured mail shown on card and detail', 'sender, recipient, subject and delivery status visible', 'HTML escaped', 'Gmail deep link present on overview and detail', 'German and English labels']}));
})().catch(error => {console.error(error); process.exitCode = 1;}).finally(async () => {
  if (browser) await browser.close();
  server.kill('SIGTERM');
  fs.rmSync(state, {recursive: true, force: true});
});
