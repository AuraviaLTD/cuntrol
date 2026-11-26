// Isolated status-filter regression: synthetic cards and intercepted APIs, no live sends.
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const root = path.resolve(__dirname, '..');
const state = fs.mkdtempSync(path.join(os.tmpdir(), 'cuntrol-filters-'));
const port = Number(process.env.CUNTROL_TEST_PORT || 18995);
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
  const now = new Date(), revision = 'synthetic-filter-revision';
  const answer = id => [{id, revision, state: 'delivered', body: 'Synthetic prior answer', receipt: 'Synthetic receipt', at: now.getTime()/1000}];
  const card = (id, title, fields={}) => ({id, title, revision, kind: 'Execution', project: 'Alpha',
    status: 'To-Do', visibility: 'team', thread_id: 'synthetic-owner-' + id, needs_owner: false,
    unread: false, urgency: 'normal', due_at: null, outcome: '', next: '', waiting_on: '',
    verified_at: now.toISOString(), source: 'Isolated browser fixture', changes: [{summary: 'Synthetic update', at: now.getTime()/1000}],
    replies: [], actions: [], action_results: [], attachments: [], choices: [], depends_on: [], ...fields});
  const team = [
    // New decisions (unread) are what "Für mich" and the attention badges count; seen ones wait below.
    card('t:needs', 'TEAM NEEDS', {status: 'BLOCKER', needs_owner: true, unread: true}),
    card('t:answered', 'TEAM ANSWERED NORMAL', {status: 'BLOCKER', needs_owner: true, replies: answer('answer-normal')}),
    card('t:due', 'TEAM DUE ANSWERED', {project: 'Beta', urgency: 'critical', due_at: new Date(now.getTime()-86400000).toISOString(), replies: answer('answer-critical')}),
    card('t:internal-blocker', 'TEAM INTERNAL BLOCKER', {project: 'Beta', status: 'BLOCKER'}),
    card('t:working', 'TEAM WORKING', {status: 'In Progress'}),
    card('t:working-news', 'TEAM WORKING NEWS', {project: 'Beta', status: 'In Progress', unread: true}),
    card('t:waiting', 'TEAM WAITING', {status: 'Waiting'}),
    card('t:waiting-news', 'TEAM WAITING NEWS', {project: 'Beta', status: 'Waiting', unread: true}),
    card('t:done-news', 'TEAM DONE NEWS', {project: 'Beta', status: 'Done', unread: true}),
    card('t:todo-news', 'TEAM TODO NEWS', {unread: true}),
    card('t:quiet', 'TEAM QUIET')
  ];
  const privateCards = [
    card('p:needs', 'PRIVATE NEEDS', {status: 'BLOCKER', needs_owner: true, unread: true}),
    card('p:working', 'PRIVATE WORKING', {status: 'In Progress'}),
    card('p:waiting', 'PRIVATE WAITING', {status: 'Waiting'}),
    card('p:news', 'PRIVATE DONE NEWS', {status: 'Done', unread: true}),
    card('p:quiet', 'PRIVATE QUIET')
  ].map(c => ({...c, project: 'Personal', visibility: 'private'}));
  // A shared decision deduplicates within its visibility, never across private/team.
  team[0].attention_group = privateCards[0].attention_group = 'shared-synthetic-decision';
  Object.assign(team.find(c => c.id === 't:quiet'), {needs_owner: true, attention_group: 'shared-synthetic-decision'});
  const archived = [card('a:team', 'ARCHIVED TEAM', {archived: true, archived_at: now.getTime()/1000, status: 'BLOCKER', needs_owner: true, unread: true, urgency: 'critical', due_at: now.toISOString()}),
    card('a:private', 'ARCHIVED PRIVATE', {archived: true, archived_at: now.getTime()/1000, visibility: 'private', project: 'Personal archive', status: 'In Progress', unread: true})];
  const fixture = {cards: [...team, ...privateCards, ...archived], version: 940001, local_action: null, source_error: null,
    title: 'Synthetic filter test', demo: true, csrf: 'synthetic-csrf', delivery_enabled: false, pairing_enabled: false};
  await page.route('**/api/**', route => {
    const request = route.request(), endpoint = new URL(request.url()).pathname;
    if (request.method() === 'GET' && endpoint === '/api/snapshot') return route.fulfill({json: fixture});
    if (request.method() === 'GET' && endpoint === '/api/machines') return route.fulfill({json: {enabled: false, interval_seconds: 30, machines: []}});
    if (request.method() === 'GET' && endpoint === '/api/usage') return route.fulfill({json: {enabled: false, accounts: [], errors: []}});
    if (request.method() === 'GET' && endpoint === '/api/usage/control') return route.fulfill({json: {enabled: false, state: 'disabled'}});
    if (request.method() === 'GET' && endpoint === '/api/events') return route.fulfill({contentType: 'text/event-stream', body: `retry: 60000\n\ndata: ${fixture.version}\n\n`});
    unexpected.push(request.method() + ' ' + endpoint);
    return route.fulfill({status: 409, json: {error: 'Unexpected mutation in isolated filter test'}});
  });
  await page.goto(base + '/?view=inbox');
  await page.locator('#workspace').waitFor({state: 'visible'});
  await page.locator('[data-scope="team"]').click();
  const chip = value => page.locator(`#metrics button[data-status-filter="${value}"]`);
  const assertFilter = async (value, view='inbox', scope='team') => {
    await page.waitForFunction(value => document.querySelector(`#metrics button[data-status-filter="${value}"]`)?.getAttribute('aria-pressed') === 'true', value);
    assert.equal(await page.locator('#metrics button[aria-pressed="true"]').count(), 1, 'Exactly one status filter must be active');
    const params = new URL(page.url()).searchParams;
    assert.equal(params.get('view'), view, 'Selected view missing from URL');
    assert.equal(params.get('scope'), scope === 'all' ? null : scope, 'Selected scope missing from URL');
    assert.equal(await page.locator(`[data-scope="${scope}"]`).getAttribute('aria-pressed'), 'true', 'Visible scope selection differs from its URL');
    if (value === 'all') assert.ok([null, 'all'].includes(params.get('filter')), 'Cleared filter remains in URL');
    else assert.equal(params.get('filter'), value, 'Selected status filter missing from URL');
  };
  const assertCards = async ids => {
    // Cards in the closed "Für später" section at the bottom of "Für mich" are not visible.
    const actual = await page.locator('#board .card .open[data-id]').evaluateAll(items => items.filter(item => !item.closest('details:not([open])')).map(item => item.dataset.id).sort());
    assert.deepEqual(actual, [...ids].sort(), 'Visible cards differ from the explicitly selected set');
  };
  const assertCounts = async values => {
    for (const [filter, expected] of Object.entries(values)) {
      const number = (await chip(filter).innerText()).match(/\d+/);
      assert.equal(number ? Number(number[0]) : null, expected, `${filter} counter is not based on the full scope/search/project subset`);
    }
    for (const [scope, expected] of [['team', 1], ['private', 1], ['all', 2]]) {
      assert.equal(Number(await page.locator(`[data-scope="${scope}"] .scope-count`).innerText()), expected,
        'Scope attention badges must remain independent of status/search/project filters');
    }
  };
  const navigate = async view => {
    if (['projects', 'answered', 'changes', 'archived'].includes(view) && !await page.locator('#more-nav').evaluate(el => el.open)) await page.locator('#more-nav summary').click();
    await page.locator(`[data-view="${view}"]`).click();
  };
  const teamCounts = {attention: 1, working: 2, waiting: 2, unread: 5};
  const teamMatches = {attention: ['t:needs'], working: ['t:working', 't:working-news'],
    waiting: ['t:waiting', 't:waiting-news'], unread: ['t:needs', 't:working-news', 't:waiting-news', 't:done-news', 't:todo-news']};
  const normalInbox = teamMatches.attention;
  assert.equal(await page.locator('.scope-filter-bar .scope-bar').count(), 1, 'Scope switch is not in the combined bar');
  assert.equal(await page.locator('.scope-filter-bar #metrics').count(), 1, 'Status counters are not in the combined bar');
  assert.equal(await page.locator('.scope-filter-bar .toolbar #search').count(), 1, 'Search is not in the shared scope/status row');
  assert.equal(await page.locator('.scope-filter-bar #result-count').count(), 0, 'Result count takes space inside the shared filter row');
  assert.ok((await page.locator('#scope-all').innerText()).includes('Projekte & Privat'), 'Combined scope label is missing');
  assert.equal(await page.locator('#metrics button[data-status-filter]').count(), 5);
  for (const [filter, label] of Object.entries({all: 'Alle', attention: 'Braucht mich', working: 'In Arbeit', waiting: 'Wartet', unread: 'Ungesehen'})) {
    assert.ok((await chip(filter).innerText()).includes(label), `Status label ${label} missing`);
  }
  await assertFilter('all'); await assertCounts(teamCounts); await assertCards(normalInbox);
  for (const [filter, ids] of Object.entries(teamMatches)) {
    await chip(filter).click(); await assertFilter(filter); await assertCards(ids); await assertCounts(teamCounts);
    await chip(filter).click(); await assertFilter('all'); await assertCards(normalInbox);
  }
  // Native buttons must work with both keyboard activation keys, including clearing.
  await chip('working').focus(); await chip('working').press('Space'); await assertFilter('working'); await assertCards(teamMatches.working);
  await chip('working').focus(); await chip('working').press('Enter'); await assertFilter('all');
  await chip('waiting').focus(); await chip('waiting').press('Enter'); await assertFilter('waiting');
  await chip('all').click(); await assertFilter('all'); await assertCards(normalInbox);
  await chip('working').focus(); fixture.version++; await page.evaluate(() => refresh());
  assert.equal(await page.evaluate(() => document.activeElement?.dataset.statusFilter), 'working', 'Snapshot refresh lost focused status chip');
  await chip('working').press('Space'); await assertFilter('working'); await assertCards(teamMatches.working);
  await page.locator('#board .card .open[data-id="t:working"]').click();
  await page.locator('#reply').fill('Synthetic draft survives status-counter refresh');
  fixture.version++; await page.evaluate(() => refresh());
  assert.equal(await page.locator('#reply').inputValue(), 'Synthetic draft survives status-counter refresh', 'Status-counter refresh lost the open draft');
  await page.locator('#reply').press('Escape'); await chip('all').click(); await assertFilter('all');

  await chip('unread').click();
  await page.locator('#search').fill('NEWS');
  await assertCounts({attention: 0, working: 1, waiting: 1, unread: 4}); await assertCards(teamMatches.unread.filter(id => id !== 't:needs'));
  await page.locator('#project-filter').selectOption('Alpha');
  await assertCounts({attention: 0, working: 0, waiting: 0, unread: 1}); await assertCards(['t:todo-news']);
  await page.locator('#search').fill(''); await page.locator('#project-filter').selectOption('');
  await chip('working').click();
  await page.locator('[data-scope="private"]').click();
  await assertFilter('working', 'inbox', 'private'); await assertCounts({attention: 1, working: 1, waiting: 1, unread: 2});
  await assertCards(['p:working']);
  await page.reload(); await page.locator('#workspace').waitFor({state: 'visible'});
  await assertFilter('working', 'inbox', 'private'); await assertCards(['p:working']);
  await chip('waiting').click(); await assertFilter('waiting', 'inbox', 'private'); await assertCards(['p:waiting']);
  await page.goBack(); await assertFilter('working', 'inbox', 'private'); await assertCards(['p:working']);
  await page.goForward(); await assertFilter('waiting', 'inbox', 'private'); await assertCards(['p:waiting']);
  await page.locator('[data-scope="team"]').click(); await assertFilter('waiting'); await assertCards(teamMatches.waiting);
  await assertCounts(teamCounts);

  const combinedCounts = {attention: 2, working: 3, waiting: 3, unread: 7};
  const combinedWorking = [...teamMatches.working, 'p:working'];
  await page.locator('#scope-all').click(); await assertFilter('waiting', 'inbox', 'all');
  await assertCards([...teamMatches.waiting, 'p:waiting']); await assertCounts(combinedCounts);
  await chip('working').click(); await assertFilter('working', 'inbox', 'all'); await assertCards(combinedWorking);
  await page.reload(); await page.locator('#workspace').waitFor({state: 'visible'});
  await assertFilter('working', 'inbox', 'all'); await assertCards(combinedWorking);
  await page.locator('[data-scope="private"]').click(); await assertFilter('working', 'inbox', 'private');
  await page.goBack(); await assertFilter('working', 'inbox', 'all'); await assertCards(combinedWorking);
  await page.goForward(); await assertFilter('working', 'inbox', 'private'); await assertCards(['p:working']);
  await page.locator('#scope-all').click(); await chip('attention').click(); await assertFilter('attention', 'inbox', 'all');
  await assertCards([...teamMatches.attention, 'p:needs']); await assertCounts(combinedCounts);
  assert.equal(Number(await page.locator('#nav-count').innerText()), 2, 'Combined attention count merged a private decision into a team decision');
  await chip('working').click(); await page.locator('#search').fill('WORKING');
  await assertCards(combinedWorking); await assertCounts({attention: 0, working: 3, waiting: 0, unread: 1});
  await page.locator('#project-filter').selectOption('Personal');
  await assertCards(['p:working']); await assertCounts({attention: 0, working: 1, waiting: 0, unread: 0});
  await page.locator('#search').fill(''); await page.locator('#project-filter').selectOption('');
  await chip('all').click(); await navigate('kanban'); await assertFilter('all', 'kanban', 'all');
  await assertCards([...team, ...privateCards].map(c => c.id));
  await navigate('projects');
  assert.deepEqual(await page.locator('.project-row').evaluateAll(rows => rows.map(row => row.dataset.project).sort()), ['Alpha', 'Beta', 'Personal'], 'Combined project list omits a scope or includes archive-only work');
  await navigate('archived'); await assertCards(archived.map(c => c.id));
  assert.equal(await page.locator('#metrics').isVisible(), false, 'Archive status chips should stay hidden in the combined scope');
  assert.equal(new URL(page.url()).searchParams.get('scope'), null);
  await page.reload(); await page.locator('#workspace').waitFor({state: 'visible'}); await assertCards(archived.map(c => c.id));
  assert.equal(new URL(page.url()).searchParams.get('view'), 'archived', 'Combined archive view was lost on reload');
  await page.locator('[data-scope="team"]').click(); await assertCards(['a:team']);
  await page.locator('[data-scope="private"]').click(); await assertCards(['a:private']);
  await page.locator('[data-scope="team"]').click(); await navigate('inbox'); await chip('waiting').click();

  await chip('working').click();
  for (const [internal, external] of [['kanban', 'kanban'], ['mindmap', 'graph'], ['projects', 'projects'], ['inbox', 'inbox']]) {
    await navigate(internal); await assertFilter('working', external);
    if (internal === 'inbox' || internal === 'kanban') await assertCards(teamMatches.working);
  }
  await navigate('answered'); await assertFilter('all', 'answered'); await assertCards(['t:answered', 't:due']);
  await chip('attention').click(); await assertFilter('attention'); await assertCards(teamMatches.attention);
  await navigate('changes'); await assertFilter('all', 'changes'); await assertCards(teamMatches.unread);
  await chip('waiting').click(); await assertFilter('waiting'); await assertCards(teamMatches.waiting);

  // The unfiltered graph includes quiet/read work; filtered graphs have independent cameras.
  await chip('all').click(); await navigate('mindmap'); await assertFilter('all', 'graph');
  const graphIds = () => page.locator('#board .graph-node.task').evaluateAll(items => items.map(item => item.dataset.node).sort());
  assert.deepEqual(await graphIds(), team.map(c => 'card:' + c.id).sort(), 'Default graph lost tasks to inbox status logic');
  await page.locator('[data-graph="in"]').click(); await page.locator('[data-graph="in"]').click();
  const allCamera = await page.locator('.graph-layer').getAttribute('transform');
  await chip('working').click(); await assertFilter('working', 'graph');
  assert.deepEqual(await graphIds(), teamMatches.working.map(id => 'card:' + id).sort());
  assert.notEqual(await page.locator('.graph-layer').getAttribute('transform'), allCamera, 'Filtered graph reused the unrelated full-graph camera');
  await chip('working').click(); await assertFilter('all', 'graph');
  assert.deepEqual(await graphIds(), team.map(c => 'card:' + c.id).sort());
  assert.equal(await page.locator('.graph-layer').getAttribute('transform'), allCamera, 'Clearing graph status filter lost its prior manual camera');
  await chip('waiting').click(); await page.reload(); await page.locator('#workspace').waitFor({state: 'visible'});
  await assertFilter('waiting', 'graph');
  assert.deepEqual(await graphIds(), teamMatches.waiting.map(id => 'card:' + id).sort());

  await page.locator('#scope-all').click(); await assertFilter('waiting', 'graph', 'all');
  assert.deepEqual(await graphIds(), [...teamMatches.waiting, 'p:waiting'].map(id => 'card:' + id).sort());
  await chip('all').click(); await assertFilter('all', 'graph', 'all');
  assert.deepEqual(await graphIds(), [...team, ...privateCards].map(c => 'card:' + c.id).sort(), 'Combined graph must contain all 15 active cards, with no archived cards');
  await chip('working').click();
  assert.deepEqual(await graphIds(), combinedWorking.map(id => 'card:' + id).sort(), 'Combined graph status filter lost a visibility');
  await page.locator('[data-scope="team"]').click();

  await navigate('inbox'); await chip('all').click();
  const desktop = await page.evaluate(() => ({heading: parseFloat(getComputedStyle(document.querySelector('#view-title')).fontSize),
    chipHeights: [...document.querySelectorAll('#metrics button[data-status-filter]')].map(el => el.getBoundingClientRect().height)}));
  assert.ok(desktop.heading <= 24, `Heading still oversized: ${desktop.heading}px`);
  assert.ok(desktop.chipHeights.every(height => height <= 48), `Status chips still oversized: ${desktop.chipHeights.join(', ')}px`);
  fs.mkdirSync(path.join(root, 'output'), {recursive: true});
  await page.locator('.scope-filter-bar').screenshot({path: path.join(root, 'output/filters-compact-bar.png')});
  await page.screenshot({path: path.join(root, 'output/filters-compact-desktop.png')});
  await page.setViewportSize({width: 375, height: 812});
  for (const filter of ['attention', 'working', 'waiting', 'unread', 'all']) {
    await chip(filter).click(); await assertFilter(filter);
    assert.ok(await chip(filter).isVisible(), `Mobile filter ${filter} is not visible`);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1), false, 'Combined status/scope controls overflow 375px');
  }
  await page.locator('[data-scope="private"]').click();
  await chip('working').click(); await assertFilter('working', 'inbox', 'private'); await assertCards(['p:working']);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1), false, 'Private scope controls overflow 375px');
  await page.screenshot({path: path.join(root, 'output/filters-compact-mobile.png')});
  await page.locator('#scope-all').click(); await assertFilter('working', 'inbox', 'all'); await assertCards(combinedWorking);
  for (const width of [1280, 1440, 375]) {
    await page.setViewportSize({width, height: 900});
    for (const dark of [true, false]) {
      await page.evaluate(dark => document.body.classList.toggle('dark', dark), dark);
      await page.waitForFunction(() => {
        const button = document.querySelector('.scope-bar [data-scope="all"][aria-pressed="true"]');
        if (!button) return false;
        const style = getComputedStyle(button);
        return style.backgroundColor !== 'transparent' && style.backgroundColor !== 'rgba(0, 0, 0, 0)' || style.backgroundImage !== 'none';
      });
      const layout = await page.evaluate(() => {
        const rect = selector => {const r = document.querySelector(selector).getBoundingClientRect(); return {left:r.left,right:r.right,top:r.top,bottom:r.bottom};};
        const scope = getComputedStyle(document.querySelector('[data-scope="all"]'));
        const status = getComputedStyle(document.querySelector('#metrics [aria-pressed="true"]'));
        return {scope:rect('.scope-bar'),metrics:rect('#metrics'),search:rect('.toolbar .search'),toolbar:rect('.scope-filter-bar .toolbar'),bar:rect('.scope-filter-bar'),scopeBg:scope.backgroundColor,scopeImage:scope.backgroundImage,statusBg:status.backgroundColor,statusImage:status.backgroundImage,overflow:document.documentElement.scrollWidth>innerWidth+1};
      });
      assert.equal(layout.overflow, false, `${width}px ${dark?'dark':'light'} shared controls overflow the page`);
      assert.ok(layout.scopeBg !== 'transparent' && layout.scopeBg !== 'rgba(0, 0, 0, 0)' || layout.scopeImage !== 'none', `Selected scope has no visible fill: ${JSON.stringify(layout)}`);
      assert.ok(layout.scopeBg !== layout.statusBg || layout.scopeImage !== layout.statusImage, 'Scope selection looks identical to the neutral status filter');
      if (width > 375) {
        assert.ok(layout.search.top < layout.scope.bottom && layout.search.bottom > layout.scope.top, `Search wraps below scope at ${width}px`);
        assert.ok(layout.search.top < layout.metrics.bottom && layout.search.bottom > layout.metrics.top, `Search wraps below status filters at ${width}px`);
        assert.ok(layout.search.left >= layout.metrics.right - 1, `Search is not to the right of the status filters at ${width}px`);
        assert.ok(Math.abs(layout.toolbar.right-layout.bar.right) < 18, `Search controls are not aligned right at ${width}px`);
      }
      await page.locator('.scope-filter-bar').screenshot({path:path.join(root,`output/filters-shared-row-${width}-${dark?'dark':'light'}.png`)});
    }
  }
  // Completed source choices must never survive as actionable buttons. Passive
  // updates are separate from the default decision inbox. Under the unread
  // filter they fade for one day, then leave it while staying in task views.
  await page.setViewportSize({width: 1440, height: 1040});
  fixture.cards.push(
    card('t:passive-aging', 'PASSIVE AGING', {status: 'Done', unread: true, verified_at: new Date(now.getTime()-12*60*60*1000).toISOString()}),
    card('t:passive-expired', 'PASSIVE EXPIRED', {status: 'Done', unread: true, verified_at: new Date(now.getTime()-25*60*60*1000).toISOString()}),
    card('t:stale-choices', 'STALE CHOICES', {status: 'Waiting', unread: true, needs_owner: false, choices: ['Jetzt bezahlen.', 'Noch nicht bezahlen.']}),
    card('t:one-sided', 'ONE SIDED DECISION', {status: 'BLOCKER', needs_owner: true, unread: true, choices: ['Noch nicht fortfahren.']})
  );
  fixture.version++;
  await page.locator('[data-scope="team"]').click(); await navigate('inbox'); await chip('all').click(); await page.evaluate(() => refresh());
  assert.equal(await page.locator('[data-card-id="t:passive-aging"]').count(), 0, 'The decision inbox includes passive news');
  await chip('unread').click();
  const aging = page.locator('[data-card-id="t:passive-aging"]');
  await aging.waitFor();
  const agingOpacity = Number(await aging.evaluate(el => getComputedStyle(el).opacity));
  assert.ok(agingOpacity > .5 && agingOpacity < .7, `12-hour passive card opacity is ${agingOpacity}`);
  assert.equal(await page.locator('[data-card-id="t:passive-expired"]').count(), 0, 'Expired passive card remains in For me');
  assert.equal(await page.locator('[data-card-id="t:stale-choices"] .card-choice').count(), 0, 'Closed decision still exposes stale choices');
  await page.locator('[data-card-id="t:stale-choices"] .open').click();
  assert.equal(await page.locator('#choices button').count(), 0, 'Closed decision exposes stale choices in its detail view');
  await page.locator('#detail').press('Escape');
  await chip('all').click();
  const decisionChoices = page.locator('[data-card-id="t:one-sided"] .card-choice');
  assert.deepEqual(await decisionChoices.evaluateAll(buttons => buttons.map(button => button.dataset.choice)), ['Noch nicht fortfahren.'], 'The overview must only offer published choices');
  await page.locator('[data-card-id="t:one-sided"] .open').click();
  assert.deepEqual(await page.locator('#choices button').evaluateAll(buttons => buttons.map(button => button.dataset.choice)), ['Noch nicht fortfahren.'], 'The detail must only offer published choices');
  await page.locator('#detail').press('Escape');
  await navigate('kanban');
  assert.equal(await page.locator('[data-card-id="t:passive-expired"]').count(), 1, 'Expired passive card disappeared from All tasks');
  Object.assign(team.find(c => c.id === 't:working'), {next:'Execute the exact next step', waiting_on:'Provider reply for this exact task', goal_primary:true,goal:{id:'goal-running',objective:'Reach the verified customer outcome',status:'active',created_at:now.getTime()/1000-600,updated_at:now.getTime()/1000,work_state:'running',actual_start_at:now.getTime()/1000-300,current_turn:{id:'turn-live',status:'inProgress',started_at:now.getTime()/1000-300},last_result:{text:'Previous verified result',turn_id:'turn-done',completed_at:now.getTime()/1000-400},next_action:'Run the concrete accepted check.'}});
  Object.assign(team.find(c => c.id === 't:waiting'), {kind:'Project',status:'In Progress',goal_primary:true,goal:{id:'goal-unstarted',objective:'A newly assigned goal',status:'active',created_at:now.getTime()/1000,updated_at:now.getTime()/1000,work_state:'not_started',actual_start_at:null,current_turn:null,last_result:null,next_action:'Start the first bounded task.'}});
  fixture.version++; await page.evaluate(() => refresh());
  assert.equal(await page.locator('[data-card-id="t:waiting"].working').count(), 0, 'A newly activated project goal inherited a false working animation');
  assert.ok((await page.locator('[data-card-id="t:waiting"] .badge').innerText()).includes('Start noch nicht belegt'));
  await navigate('projects');
  assert.equal(await page.locator('.master-card').count(), 2, 'Project master overview omitted a native goal');
  assert.equal(await page.locator('.master-card.working').count(), 1, 'Goal activation was mistaken for running work');
  assert.equal(await page.locator('.master-card .working-indicator').count(), 1, 'Only the evidenced running turn should animate');
  const runningMaster = page.locator('[data-master-thread="synthetic-owner-t:working"]');
  assert.ok((await runningMaster.innerText()).includes('Goal aktiv'));
  assert.ok((await runningMaster.innerText()).includes('Arbeitet jetzt'));
  assert.ok((await runningMaster.innerText()).includes('Previous verified result'));
  assert.ok((await runningMaster.innerText()).includes('Run the concrete accepted check.'));
  await runningMaster.locator('.master-dependencies summary').click();
  assert.ok((await runningMaster.innerText()).includes('Provider reply for this exact task'));
  assert.ok((await page.locator('[data-master-thread="synthetic-owner-t:waiting"]').innerText()).includes('Start noch nicht belegt'));
  assert.deepEqual(unexpected, [], 'Status navigation called an unexpected API or mutation');
  assert.deepEqual(errors, [], 'Browser JavaScript errors');
  console.log(JSON.stringify({passed: true, checks: ['scoped counters and exact inbox filters', 'answered blocker and due-critical distinction',
    'search/project counters without changing scope badges', 'keyboard activation and clear', 'URL reload/back/forward',
    'scope and broad-view filter continuity', 'combined scope union with visibility-aware decision deduplication', 'combined scope reload/history/search/project/graph/archive',
    'answered/changes navigation reset', 'default full graph and distinct filtered cameras', 'right-aligned shared search row at 1280/1440', 'distinct filled scopes and neutral statuses in dark/light', 'compact desktop and 375px controls', 'stale choice suppression and balanced decisions', '24-hour passive inbox aging', 'native goal versus evidenced work state and exact dependency']}));
})().catch(error => {console.error(error); process.exitCode = 1;}).finally(async () => {
  await browser?.close();
  if (server.exitCode === null) {
    const stopped = new Promise(resolve => server.once('exit', resolve));
    server.kill('SIGTERM'); await stopped;
  }
  fs.rmSync(state, {recursive: true, force: true});
});
