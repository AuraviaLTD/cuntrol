// Pictures and videos to approve (`cuntrol notify -f`) show and play right on the card, by their checked type.
// Synthetic snapshot, no live mutations. Run: node tests/card-media-browser.cjs (needs Playwright).
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');

const root = path.resolve(__dirname, '..');
const state = fs.mkdtempSync(path.join(os.tmpdir(), 'cuntrol-media-'));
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
  const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==', 'base64');
  const att = (id, extra) => ({url: `/api/attachments/${id}?scope=private`, title: extra.name || extra.alt, ...extra});
  const attachments = [
    att('a', {type: 'image', alt: 'blatt.png', width: 1, height: 1}),
    att('b', {type: 'file', name: 'x.webp', mime: 'image/webp', size: 2048}),
    att('c', {type: 'video', alt: 'clip.mp4'}),
    att('d', {type: 'file', name: 'take.mov', mime: 'video/quicktime', size: 5 << 20}),
    att('e', {type: 'file', name: 'schnitt.webm', mime: 'video/webm', size: 4096}),
    att('f', {type: 'file', name: 'angebot.pdf', mime: 'application/pdf', size: 3 << 20}),
  ];
  const cards = [{...base_card, id: 'notify-media', revision: 'r1', title: 'Passen Bild und Videos?', outcome: 'Bitte ansehen.',
    next: 'Antworten.', attachments}];
  const fixture = {cards, version: 991102, instance_id: 'synthetic-media', frontend_version: 'synthetic-assets',
    local_action: null, source_error: null, thread_error: null, title: 'Synthetic', demo: true,
    csrf: 'synthetic-csrf', delivery_enabled: false, pairing_enabled: false};
  await page.route('**/api/**', route => {
    const request = route.request(), endpoint = new URL(request.url()).pathname;
    if (request.method() === 'GET' && endpoint === '/api/snapshot') return route.fulfill({json: fixture});
    if (request.method() === 'GET' && endpoint === '/api/machines') return route.fulfill({json: {enabled: false, machines: []}});
    if (request.method() === 'GET' && endpoint === '/api/events') return route.fulfill({contentType: 'text/event-stream', body: `retry: 60000\n\ndata: ${fixture.version}\n\n`});
    if (request.method() === 'GET' && endpoint.startsWith('/api/attachments/')) return route.fulfill({contentType: 'image/png', body: png});
    return route.fulfill({status: 409, json: {error: 'Unexpected mutation'}});
  });
  await page.goto(base + '/?view=kanban&scope=private');
  await page.locator('#workspace').waitFor({state: 'visible'});
  const media = sel => page.locator(sel).evaluateAll(els => els.map(el => el.tagName === 'IMG' ? ['img', el.getAttribute('alt')]
    : ['video', el.getAttribute('aria-label'), [...el.querySelectorAll('source')].map(s => s.type)]));
  // List card: every picture and video (up to four) instead of only the first attachment.
  assert.deepEqual(await media('[data-card-id="notify-media"] .card-results-preview img, [data-card-id="notify-media"] .card-results-preview video'), [
    ['img', 'blatt.png'], ['img', 'x.webp'], ['video', 'clip.mp4', ['video/mp4']], ['video', 'take.mov', ['video/mp4', 'video/quicktime']]]);
  // Opened card: all of them inline, the PDF stays a link, videos keep an "open" link.
  await page.locator('[data-card-id="notify-media"] .results-open').click();
  assert.deepEqual((await media('#detail-body .card-results img, #detail-body .card-results video')).map(m => m.slice(0, 2)), [
    ['img', 'blatt.png'], ['img', 'x.webp'], ['video', 'clip.mp4'], ['video', 'take.mov'], ['video', 'schnitt.webm']]);
  const links = await page.locator('#detail-body .result-file').evaluateAll(els => els.map(el => el.textContent.split(':')[0]));
  assert.deepEqual(links, ['Bild öffnen', 'Video öffnen', 'Video öffnen', 'PDF öffnen']);
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({passed: true, checks: ['list card shows pictures and videos', 'detail plays all videos inline', 'files stay links']}));
})().catch(error => {console.error(error); process.exitCode = 1;}).finally(async () => {
  if (browser) await browser.close();
  server.kill('SIGTERM');
  fs.rmSync(state, {recursive: true, force: true});
});
