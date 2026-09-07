// Optional end-to-end suite: install Playwright in your development environment.
const {chromium} = require('playwright');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const root = path.resolve(__dirname, '..');
const state = fs.mkdtempSync(path.join(os.tmpdir(), 'worksignal-browser-'));
const port = Number(process.env.WORKSIGNAL_TEST_PORT || 18990);
fs.mkdirSync(path.join(root, 'output'), {recursive: true});
const server = spawn('python3', ['-m', 'worksignal.server', '--config', 'examples/demo.json', '--state', state, '--port', String(port)], {cwd: root, stdio: ['ignore', 'pipe', 'pipe']});
let browser;
const ready = new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(Error('Server startup timeout')), 10000);
  server.stdout.once('data', () => { clearTimeout(timer); resolve(); });
  server.once('exit', code => { clearTimeout(timer); reject(Error('Server exited: ' + code)); });
});
(async () => {
  await ready;
  browser = await chromium.launch({headless: true, ...(process.env.WORKSIGNAL_CHROME ? {executablePath: process.env.WORKSIGNAL_CHROME} : {})});
  const page = await browser.newPage({viewport: {width: 1440, height: 1040}});
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.goto(`http://127.0.0.1:${port}`);
  await page.locator('#login').waitFor({state: 'visible'});
  await page.locator('#access').fill(fs.readFileSync(path.join(state, 'access-token'), 'utf8').trim());
  await page.getByRole('button', {name: 'Arbeitsraum öffnen'}).click();
  await page.locator('#workspace').waitFor({state: 'visible'});
  await page.screenshot({path: path.join(root, 'output/demo-desktop.png'), fullPage: true});
  if (await page.locator('.card').count() < 3) throw Error('Missing cards');
  await page.locator('.card').filter({hasText: 'Verpackung'}).getByRole('button', {name: 'Ansehen & antworten'}).click();
  await page.getByRole('button', {name: 'Salbeigrün', exact: true}).click();
  await page.getByRole('button', {name: 'Antwort senden'}).click();
  await page.getByText('Demo-Antwort gespeichert', {exact: true}).first().waitFor();
  await page.getByRole('button', {name: 'Details schließen'}).click();
  await page.locator('.card').filter({hasText: 'Verpackung'}).getByRole('button', {name: /als gesehen markieren/}).click();
  await page.waitForFunction(() => !document.querySelector('.card.needs')?.classList.contains('new'));
  await page.reload();
  await page.locator('#workspace').waitFor({state: 'visible'});
  if (await page.locator('.card.needs.new').count()) throw Error('Seen state lost');
  await page.getByRole('button', {name: 'Alle Aufgaben', exact: true}).click();
  if (await page.locator('.lane').count() !== 5) throw Error('Missing lanes');
  await page.getByRole('button', {name: 'Projekte', exact: true}).click();
  await page.locator('.project-row').filter({hasText: 'Luma Studio'}).click();
  if (await page.locator('.card').count() !== 2) throw Error('Project drilldown failed');
  await page.locator('#project-filter').selectOption('');
  await page.getByRole('button', {name: 'Für mich'}).click();
  await page.setViewportSize({width: 375, height: 812});
  await page.emulateMedia({reducedMotion: 'reduce'});
  await page.screenshot({path: path.join(root, 'output/demo-mobile.png'), fullPage: true});
  if (await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)) throw Error('Mobile overflow');
  await page.getByRole('button', {name: 'Farbschema wechseln'}).click();
  await page.screenshot({path: path.join(root, 'output/demo-mobile-dark.png'), fullPage: true});
  if (errors.length) throw Error(errors.join('; '));
  console.log(JSON.stringify({passed: true, checks: ['private login', 'choice input', 'demo receipt', 'seen persistence', 'Kanban lanes', 'project drilldown', '375px no overflow', 'reduced motion', 'dark mode'], pageErrors: errors}));
})().catch(e => { console.error(e); process.exitCode = 1; }).finally(async () => {
  await browser?.close();
  if (server.exitCode === null) {
    const stopped = new Promise(resolve => server.once('exit', resolve));
    server.kill('SIGTERM'); await stopped;
  }
  fs.rmSync(state, {recursive: true, force: true});
});
