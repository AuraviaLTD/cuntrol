// Isolated navigation regression: synthetic cards and intercepted APIs, no live sends.
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const root = path.resolve(__dirname, '..');
const state = fs.mkdtempSync(path.join(os.tmpdir(), 'cuntrol-sidebar-'));
const port = Number(process.env.CUNTROL_TEST_PORT || 18996);
const base = `http://127.0.0.1:${port}`;
const server = spawn('python3', ['-m', 'cuntrol.server', '--config', 'examples/demo.json', '--state', state, '--port', String(port)],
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
  const errors = [], unexpected = [];
  page.on('pageerror', error => errors.push(error.message));
  const now = new Date();
  const card = (id, title, fields={}) => ({id, title, revision: 'synthetic-sidebar-revision', kind: 'Execution', project: 'Alpha',
    status: 'To-Do', visibility: 'team', thread_id: 'synthetic-owner-' + id, needs_owner: false,
    unread: false, urgency: 'normal', due_at: null, outcome: '', next: '', waiting_on: '',
    verified_at: now.toISOString(), source: 'Isolated browser fixture', changes: [],
    replies: [], actions: [], action_results: [], attachments: [], choices: [], depends_on: [], ...fields});
  const fixture = {cards: [card('t:needs', 'Synthetic attention', {status: 'BLOCKER', needs_owner: true, unread: true}),
    card('t:work', 'Synthetic working', {status: 'In Progress'}),
    card('t:quiet', 'Synthetic quiet', {project: 'Beta'})], version: 960001,
    local_action: null, source_error: null, title: 'Synthetic sidebar test', demo: true,
    csrf: 'synthetic-csrf', delivery_enabled: false, pairing_enabled: false};
  await page.route('**/api/**', route => {
    const request = route.request(), endpoint = new URL(request.url()).pathname;
    if (request.method() === 'GET' && endpoint === '/api/snapshot') return route.fulfill({json: fixture});
    if (request.method() === 'GET' && endpoint === '/api/machines') return route.fulfill({json: {enabled: false, interval_seconds: 30, machines: []}});
    if (request.method() === 'GET' && endpoint === '/api/usage') return route.fulfill({json: {enabled: false, accounts: [], errors: []}});
    if (request.method() === 'GET' && endpoint === '/api/events') return route.fulfill({contentType: 'text/event-stream', body: `retry: 60000\n\ndata: ${fixture.version}\n\n`});
    unexpected.push(request.method() + ' ' + endpoint);
    return route.fulfill({status: 409, json: {error: 'Unexpected mutation in isolated sidebar test'}});
  });
  await page.goto(base + '/?view=inbox');
  await page.locator('#workspace').waitFor({state: 'visible'});
  const rail = page.locator('.sidebar');
  const assertWidth = async (width, label) => {
    await page.waitForFunction(width => Math.abs(document.querySelector('.sidebar').getBoundingClientRect().width - width) < 1, width);
    assert.ok(Math.abs((await rail.boundingBox()).width - width) < 1, label);
  };
  const assertView = async (internal, external=internal) => {
    await page.waitForFunction(view => document.querySelector(`.nav[data-view="${view}"]`)?.classList.contains('active'), internal);
    assert.equal(new URL(page.url()).searchParams.get('view'), external, 'Navigation did not update the view URL');
  };
  await page.mouse.move(800, 100);
  await assertWidth(64, 'Desktop navigation must start as a narrow icon rail');
  const mainBounds = await page.locator('main').boundingBox();
  for (const [view, label] of [['inbox', 'Für mich'], ['kanban', 'Alle Aufgaben'], ['mindmap', 'Graph'],
    ['projects', 'Projekte'], ['answered', 'Beantwortet'], ['changes', 'Neue Meldungen']]) {
    const nav = page.locator(`.nav[data-view="${view}"]`);
    assert.equal(await page.getByRole('button', {name: label, exact: true, includeHidden: true}).count(), 1,
      `${view} must retain an accessible name when its visible label is hidden`);
    assert.ok(await nav.locator('svg').count() > 0, `${view} has no icon`);
  }
  assert.equal(await page.locator('#nav-count').innerText(), '1', 'Attention badge disappeared from the rail');
  const badge = await page.locator('#nav-count').boundingBox(), railBounds = await rail.boundingBox();
  assert.ok(badge && badge.x >= railBounds.x && badge.x + badge.width <= railBounds.x + railBounds.width,
    'Attention badge is clipped or positioned outside the collapsed rail: ' + JSON.stringify({badge, railBounds}));
  assert.equal(await page.locator('.sidebar .eyebrow, .sidebar .alpha, .sidebar-bottom p, .sidebar-bottom small, #subtitle, #workspace > footer').count(), 0,
    'Decorative sidebar and page copy was not removed');
  await rail.hover();
  await assertWidth(176, 'Pointer hover must reveal compact navigation labels');
  assert.deepEqual(await page.locator('main').boundingBox(), mainBounds, 'Sidebar expansion shifts the page');
  const languagePicker=page.locator('.language-picker'),languageBounds=await languagePicker.boundingBox(),expandedBounds=await rail.boundingBox();
  assert.ok(languageBounds&&languageBounds.x>=expandedBounds.x&&languageBounds.x+languageBounds.width<=expandedBounds.x+expandedBounds.width,'Language buttons are clipped by the expanded sidebar');
  assert.equal(await page.locator('.language-picker select').count(),0,'Language picker still uses a browser-native dropdown');
  await page.locator('[data-language="en"]').click();assert.equal(await page.locator('html').getAttribute('lang'),'en');assert.equal(await page.locator('[data-language="en"]').getAttribute('aria-pressed'),'true');
  await page.locator('[data-language="de"]').click();assert.equal(await page.locator('html').getAttribute('lang'),'de');assert.equal(await page.locator('[data-language="de"]').getAttribute('aria-pressed'),'true');
  await page.locator('[data-view="kanban"]').click();
  await assertView('kanban');
  await page.mouse.move(900, 100);
  await assertWidth(64, 'Mouse navigation must collapse again after pointer leave');

  // Keyboard users can reveal and activate each destination without hover.
  await page.keyboard.press('Tab');
  await page.locator('[data-view="inbox"]').focus();
  await assertWidth(176, 'Keyboard focus must reveal navigation labels');
  for (const [internal, external] of [['inbox', 'inbox'], ['kanban', 'kanban'], ['mindmap', 'graph']]) {
    await page.locator(`[data-view="${internal}"]`).focus();
    await page.keyboard.press('Enter');
    await assertView(internal, external);
  }
  const more = page.locator('#more-nav');
  await page.locator('#more-nav summary').focus();
  if (!await more.evaluate(el => el.open)) await page.keyboard.press('Enter');
  assert.equal(await more.evaluate(el => el.open), true, 'Keyboard cannot open additional views');
  for (const view of ['projects', 'answered', 'changes']) {
    if (!await more.evaluate(el => el.open)) {
      await page.locator('#more-nav summary').focus(); await page.keyboard.press('Enter');
    }
    await page.locator(`[data-view="${view}"]`).focus();
    await page.keyboard.press('Enter');
    await assertView(view);
  }
  if (!await more.evaluate(el => el.open)) {
    await page.locator('#more-nav summary').focus(); await page.keyboard.press('Enter');
  }
  const motion = page.locator('#motion-toggle'), priorMotion = await motion.getAttribute('aria-pressed');
  await motion.focus(); await page.keyboard.press('Space');
  assert.notEqual(await motion.getAttribute('aria-pressed'), priorMotion, 'Motion control lost keyboard activation');
  assert.ok((await motion.getAttribute('aria-label')) || (await motion.innerText()).trim(), 'Motion control has no accessible name');
  await page.locator('#search').focus();
  await assertWidth(64, 'Navigation must collapse when keyboard focus leaves');

  // The overlay must not resize/remount the graph or reset its current camera.
  await page.locator('[data-view="mindmap"]').click();
  await assertView('mindmap', 'graph');
  await page.mouse.move(900, 100);
  await assertWidth(64);
  await page.locator('[data-graph="in"]').click();
  await page.evaluate(() => {window.sidebarTestSvg = document.querySelector('.graph-container svg');});
  const camera = await page.locator('.graph-layer').getAttribute('transform');
  const graphBounds = await page.locator('.graph-container').boundingBox();
  await rail.hover(); await assertWidth(176);
  assert.equal(await page.locator('.graph-layer').getAttribute('transform'), camera, 'Hover resets graph camera');
  assert.deepEqual(await page.locator('.graph-container').boundingBox(), graphBounds, 'Hover resizes graph');
  await page.mouse.move(1000, 100); await assertWidth(64);
  assert.equal(await page.evaluate(() => window.sidebarTestSvg === document.querySelector('.graph-container svg')), true, 'Sidebar hover remounts graph SVG');
  assert.equal(await page.locator('.graph-layer').getAttribute('transform'), camera, 'Leaving hover resets graph camera');
  fs.mkdirSync(path.join(root, 'output'), {recursive: true});
  await page.screenshot({path: path.join(root, 'output/sidebar-icons-desktop.png')});
  await rail.hover(); await assertWidth(176);
  await page.screenshot({path: path.join(root, 'output/sidebar-expanded-desktop.png')});

  await page.setViewportSize({width: 375, height: 812});
  await page.emulateMedia({reducedMotion: 'reduce'});
  await page.locator('[data-view="inbox"]').click(); await assertView('inbox');
  const mobileRail = await page.locator('.sidebar nav').boundingBox();
  assert.equal(Math.round(mobileRail.width), 375, 'Mobile navigation should span the bottom edge');
  assert.ok(mobileRail.height <= 80, 'Mobile navigation is no longer compact');
  assert.ok(mobileRail.y + mobileRail.height >= 811, 'Mobile navigation is not at the bottom');
  for (const internal of ['inbox', 'kanban', 'mindmap']) {
    const nav = page.locator(`[data-view="${internal}"]`), bounds = await nav.boundingBox();
    assert.ok(bounds.width >= 44 && bounds.height >= 44, `${internal} mobile touch target is too small`);
    await nav.click(); await assertView(internal, internal === 'mindmap' ? 'graph' : internal);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, `${internal} overflows the mobile page horizontally`);
  }
  if (!await more.evaluate(el => el.open)) await page.locator('#more-nav summary').click();
  for (const view of ['projects', 'answered', 'changes']) {
    if (!await more.evaluate(el => el.open)) await page.locator('#more-nav summary').click();
    const bounds = await page.locator(`[data-view="${view}"]`).boundingBox();
    assert.ok(bounds && bounds.x >= 0 && bounds.x + bounds.width <= 375 && bounds.y >= 0 && bounds.y + bounds.height <= 812,
      `${view} is outside the mobile viewport`);
    await page.locator(`[data-view="${view}"]`).click(); await assertView(view);
  }
  if (!await more.evaluate(el => el.open)) await page.locator('#more-nav summary').click();
  await motion.click();
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, 'Mobile More menu overflows the page');
  await page.screenshot({path: path.join(root, 'output/sidebar-mobile.png')});
  assert.deepEqual(errors, [], 'Page errors during sidebar navigation');
  assert.deepEqual(unexpected, [], 'Navigation made an unexpected API call or mutation');
  console.log(JSON.stringify({passed: true, checks: ['narrow icon rail and compact hover labels', 'mouse and keyboard automatic collapse',
    'accessible icons and attention badge', 'all keyboard destinations, More and motion control', 'graph geometry, camera and SVG preserved',
    'compact 375px bottom navigation and visible More menu', 'decorative sidebar and page copy removed'], pageErrors: errors}));
})().catch(error => {console.error(error); process.exitCode = 1;}).finally(async () => {
  await browser?.close();
  server.kill('SIGTERM');
  fs.rmSync(state, {recursive: true, force: true});
});
