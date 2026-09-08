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
  if(!/^Cuntrol\b/.test(await page.title()))throw Error('Document title does not use Cuntrol');
  if(!await page.locator('.wordmark').innerText().then(t=>t.includes('Cuntrol')))throw Error('Cuntrol wordmark missing');
  const manifest=await page.evaluate(async()=>await(await fetch(document.querySelector('link[rel="manifest"]').href)).json());
  if(!manifest.name.includes('Cuntrol')||manifest.short_name!=='Cuntrol')throw Error('Installable app branding is stale');
  const assertView=async (internal,urlView,scope='team')=>{
   await page.locator(`[data-view="${internal}"].active`).waitFor({state:'attached'});
   const params=new URL(page.url()).searchParams;
   if(params.get('view')!==urlView)throw Error(`Selected ${internal} view missing from URL`);
   if(params.get('scope')!==(scope==='private'?'private':null))throw Error('URL scope differs from selected scope');
   if(await page.locator(`[data-scope="${scope}"]`).getAttribute('aria-pressed')!=='true')throw Error('URL scope was not restored');
  };
  // Every view is shareable and survives reload; browser history restores actual navigation.
  for(const [internal,urlView] of [['mindmap','graph'],['kanban','kanban'],['projects','projects'],['answered','answered'],['changes','changes'],['inbox','inbox']]){
   if(['projects','answered','changes'].includes(internal)&&!await page.locator('#more-nav').evaluate(el=>el.open))await page.locator('#more-nav summary').click();
   await page.locator(`[data-view="${internal}"]`).click();
   await assertView(internal,urlView);
   await page.reload();await page.locator('#workspace').waitFor({state:'visible'});
   await assertView(internal,urlView);
  }
  await page.getByRole('button',{name:'Graph',exact:true}).click();
  await page.getByRole('button',{name:'Alle Aufgaben',exact:true}).click();
  await page.goBack();await assertView('mindmap','graph');
  await page.goForward();await assertView('kanban','kanban');
  for(const invalidView of ['invalid-view','toString']){
   await page.goto(`http://127.0.0.1:${port}/?view=${invalidView}`);
   await page.locator('#workspace').waitFor({state:'visible'});
   if(!await page.locator('[data-view="inbox"].active').count())throw Error(`Invalid view ${invalidView} did not fall back to inbox`);
  }
  await page.screenshot({path: path.join(root, 'output/demo-desktop.png'), fullPage: true});
  if (await page.locator('.card').count() < 3) throw Error('Missing cards');
  const packaging=()=>page.locator('.card').filter({hasText:'Verpackung'});
  await packaging().getByRole('button',{name:/als gesehen markieren/}).click();
  await page.waitForFunction(()=>!document.querySelector('.card.needs')?.classList.contains('new'));
  if(!await packaging().locator('time[datetime][title]').count())throw Error('Missing relative timestamp with exact tooltip');
  if(!await packaging().getByText('Deine Farbauswahl.',{exact:false}).isVisible())throw Error('Waiting reason missing on card');
  let actionCalls=0,replyCallsBeforeDialog=0;
  page.on('request',r=>{if(r.url().endsWith('/api/action'))actionCalls++;if(r.url().endsWith('/api/reply'))replyCallsBeforeDialog++;});
  await packaging().getByRole('button',{name:'Demo-Dialog öffnen'}).click();
  await page.getByText('Demo: kein Dialog gestartet.',{exact:true}).waitFor();
  if(actionCalls!==1||replyCallsBeforeDialog!==0)throw Error('Direct action invoked reply/AI path');
  let sends=0;
  page.on('request',r=>{if(r.url().endsWith('/api/reply')&&r.method()==='POST')sends++;});
  await packaging().getByRole('button',{name:'Ansehen & antworten'}).click();
  await page.locator('#reply').press('Control+Enter');
  if(sends)throw Error('Empty answer sent');
  await page.locator('#reply').fill('Mein Entwurf');
  await page.getByRole('button',{name:'Details schließen'}).click();
  await packaging().getByRole('button',{name:'Ansehen & antworten'}).click();
  if(await page.locator('#reply').inputValue()!=='Mein Entwurf')throw Error('Saved draft lost');
  if(!await page.locator('#reply').evaluate(el=>el===document.activeElement))throw Error('Composer not focused');
  if(await page.locator('#detail').evaluate(el=>el.scrollTop)!==0)throw Error('Modal not at top');
  await page.locator('#choices').getByRole('button',{name:'Salbeigrün',exact:true}).click();
  if(await page.locator('#reply').inputValue()!=='Salbeigrün')throw Error('Modal choice did not fill field');
  await page.locator('#reply').press('Enter');
  if(sends)throw Error('Choice or plain Enter sent an answer');
  await page.route('**/api/reply',async route=>{await new Promise(r=>setTimeout(r,150));await route.continue();});
  await page.locator('#reply').press('Control+Enter');
  await page.locator('#reply').press('Control+Enter');
  await page.locator('#detail').waitFor({state:'hidden'});
  if(sends!==1)throw Error('Shortcut sent duplicate answers');
  if(await packaging().count())throw Error('Answered blocker still in attention inbox');
  await page.locator('#more-nav summary').click();
  await page.getByRole('button',{name:'Beantwortet',exact:true}).click();
  if(await packaging().count()!==1)throw Error('Answered card missing');
  const saved=await page.evaluate(async()=>{const d=await (await fetch('/api/snapshot')).json();return d.cards.find(c=>c.title.includes('Verpackung'));});
  await packaging().getByRole('button',{name:'Ansehen',exact:false}).click();
  if(!await page.locator('.receipt time[datetime][title]').count())throw Error('Reply lacks relative timestamp');
  await page.locator('#reply').fill('Zusätzlicher Demo-Hinweis');
  await page.locator('#reply').press('Meta+Enter');
  await page.locator('#detail').waitFor({state:'hidden'});
  if(sends!==2)throw Error('Cmd+Enter did not send once');
  if(saved.status!=='BLOCKER'||saved.replies[0].revision!==saved.revision)throw Error('Answer changed task status or lacks revision');
  await page.goto(`http://localhost:${port}/`);
  await page.locator('#workspace').waitFor({state:'visible'});
  if(new URL(page.url()).hostname!=='127.0.0.1')throw Error('Localhost did not reuse canonical login');
  if(await packaging().count())throw Error('Answered state lost after reload');
  // Simulate uncertain delivery and a newer source revision, without dispatching anything.
  const snapshot=await page.evaluate(async()=>await(await fetch('/api/snapshot')).json());
  const uncertain=JSON.parse(JSON.stringify(snapshot));uncertain.version+=100;
  uncertain.cards.find(c=>c.id===saved.id).replies[0].state='unknown';
  await page.route('**/api/snapshot',route=>route.fulfill({json:uncertain}));
  await page.reload();await packaging().waitFor();
  // The UI sees a blocked card; a deterministic demo endpoint records the exact inline action.
  await page.unroute('**/api/reply');
  let inlineBody;
  await page.route('**/api/reply',async route=>{
    inlineBody=route.request().postDataJSON();
    await new Promise(r=>setTimeout(r,150));
    uncertain.version++;
    uncertain.cards.find(c=>c.id===saved.id).replies.unshift({id:inlineBody.id,revision:inlineBody.revision,state:'demo',body:inlineBody.text,at:Date.now()/1000,receipt:'Demo'});
    await route.fulfill({json:{ok:true,id:inlineBody.id}});
  });
  await page.evaluate(()=>sessionStorage.setItem('draft:task:studio-color','Unfertiger Entwurf'));
  await packaging().getByRole('button',{name:'Warmes Weiß',exact:true}).click();
  await packaging().waitFor({state:'hidden'});
  if(inlineBody?.text!=='Warmes Weiß'||sends!==3)throw Error('Inline choice did not send exactly once');
  if(await page.locator('#detail').isVisible())throw Error('Inline send opened modal');
  if(await page.evaluate(()=>sessionStorage.getItem('draft:task:studio-color'))!=='Unfertiger Entwurf')throw Error('Inline send erased unrelated draft');
  await page.unroute('**/api/reply');

  const repeated=JSON.parse(JSON.stringify(snapshot));repeated.version+=150;
  const repeatedCard=repeated.cards.find(c=>c.id===saved.id);
  repeatedCard.replies=[];repeatedCard.waiting_on='Deine Farbauswahl.';repeatedCard.next='Deine Farbauswahl.';repeatedCard.outcome='Die Muster sind geprüft. Deine Farbauswahl.';
  await page.unroute('**/api/snapshot');await page.route('**/api/snapshot',route=>route.fulfill({json:repeated}));
  await page.reload();await packaging().waitFor();
  if((await packaging().innerText()).split('Deine Farbauswahl.').length!==2)throw Error('Duplicate card copy remains');
  if(!await packaging().getByText('Die Muster sind geprüft.',{exact:true}).isVisible())throw Error('Distinct outcome suppressed');
  const newer=JSON.parse(JSON.stringify(snapshot));newer.version+=200;
  newer.cards.find(c=>c.id===saved.id).revision='new-source-revision';
  await page.unroute('**/api/snapshot');await page.route('**/api/snapshot',route=>route.fulfill({json:newer}));
  await page.reload();await packaging().waitFor();
  await page.unroute('**/api/snapshot');await page.reload();await page.locator('#workspace').waitFor({state:'visible'});
  await page.getByRole('button',{name:'Graph',exact:true}).click();
  const initialZoom=Number.parseInt(await page.locator('.graph-zoom').innerText(),10);
  await page.getByRole('button',{name:'Graph vergrößern',exact:true}).click();
  if(Math.abs(Number.parseInt(await page.locator('.graph-zoom').innerText(),10)-initialZoom*1.25)>1.5)throw Error('Graph relative zoom failed');
  await page.getByRole('button',{name:'Zentrieren',exact:true}).click();
  await page.locator('.graph-node.project').filter({hasText:'Luma Studio'}).click();
  if(await page.locator('#detail').isVisible())await page.getByRole('button',{name:'Details schließen'}).click();
  await page.locator('.graph-node.task').filter({hasText:'Verpackung'}).click();
  await page.locator('#detail').waitFor({state:'visible'});
  await page.getByRole('button',{name:'Details schließen'}).click();
  await page.getByRole('button', {name: 'Alle Aufgaben', exact: true}).click();
  if (await page.locator('.lane').count() !== 5) throw Error('Missing lanes');
  await page.locator('#more-nav summary').click();
  await page.locator('[data-view=projects]').click();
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
  // Exercise the new behavior with synthetic private mail, a merged master and real dependency IDs.
  await page.setViewportSize({width:1440,height:1040});
  const fixture=JSON.parse(JSON.stringify(snapshot));fixture.version=900001;
  fixture.cards=fixture.cards.map(c=>({...c,status:'Done',needs_owner:false,unread:false,replies:[]}));
  const sample=fixture.cards[0];
  fixture.cards.push(
   {...sample,id:'p:alpha',title:'Alpha master',project:'Alpha',kind:'Project',status:'In Progress',unread:true},
   {...sample,id:'t:work',title:'Lieferbestand prüfen',project:'Alpha',kind:'Execution',status:'In Progress',unread:true,needs_owner:false},
   {...sample,id:'t:work-owner',title:'Laufende Arbeit mit Rückfrage',project:'Alpha',kind:'Execution',status:'In Progress',unread:true,needs_owner:true,waiting_on:'Eine konkrete Rückfrage zur laufenden Arbeit',choices:[],depends_on:[]},
   {...sample,id:'t:block',title:'Angebot freigeben',project:'Alpha',kind:'Execution',status:'BLOCKER',unread:true,needs_owner:true,depends_on:['t:work'],waiting_on:'Deine Angebotsfreigabe',choices:['Freigeben']},
   {...sample,id:'m:private',title:'PRIVATE MAIL FIXTURE',project:'Privater Alltag',kind:'Mail',visibility:'private',status:'BLOCKER',needs_owner:true,unread:true,waiting_on:'Private Auswahl',depends_on:['t:work']}
  );
  await page.route('**/api/snapshot',route=>route.fulfill({json:fixture}));
  await page.evaluate(()=>refresh());
  await page.getByRole('button',{name:'Alle Aufgaben',exact:true}).click();
  if(await page.locator('#board').innerText().then(t=>t.includes('PRIVATE MAIL FIXTURE')))throw Error('Private mail leaked into team view');
  if(await page.locator('#project-filter').innerText().then(t=>t.includes('Privater Alltag')))throw Error('Private project leaked into team filter');
  if(!await page.locator('.card.working .working-indicator').count())throw Error('Working border missing');
  if(!await page.locator('.dependency-link').filter({hasText:'Lieferbestand prüfen'}).count())throw Error('Dependency title missing from card');
  await page.getByRole('button',{name:'Für mich'}).click();
  if(!await page.locator('.blocker-group').count())throw Error('Connected blocker group missing');
  if(await page.locator('#detail').isVisible())throw Error('Unsolicited blocker modal');
  const inboxWorkingCards=['Lieferbestand prüfen','Laufende Arbeit mit Rückfrage'].map(title=>page.locator('.card').filter({has:page.getByRole('heading',{name:title,exact:true})}));
  const inboxSpinnerTransforms=()=>Promise.all(inboxWorkingCards.map(c=>c.locator('.working-indicator .working-spinner').evaluate(el=>getComputedStyle(el).transform)));
  for(const card of inboxWorkingCards){
   if(!await card.locator('.working-indicator .working-spinner').count())throw Error('In-progress inbox card lacks spinner, including owner questions');
   const arc=await card.locator('.working-spinner').evaluate(el=>({fill:getComputedStyle(el).fill,dashes:getComputedStyle(el).strokeDasharray.split(/[ ,]+/).map(Number.parseFloat)}));
   if(arc.fill!=='none'||arc.dashes.length<2||!arc.dashes.every(n=>n>0)||arc.dashes[0]===arc.dashes[1])throw Error('Inbox spinner lacks a visible ring with an asymmetric gap');
   if(await card.locator('.working-tip').count())throw Error('Inbox spinner retains the shooting-star tip');
  }
  const stillInboxSpinners=await inboxSpinnerTransforms();await page.waitForTimeout(220);
  if(JSON.stringify(stillInboxSpinners)!==JSON.stringify(await inboxSpinnerTransforms()))throw Error('Reduced-motion inbox spinner moves');
  await page.emulateMedia({reducedMotion:'no-preference'});
  const movingInboxSpinners=await inboxSpinnerTransforms();await page.waitForTimeout(220);
  const laterInboxSpinners=await inboxSpinnerTransforms();
  if(movingInboxSpinners.some((transform,i)=>transform===laterInboxSpinners[i]))throw Error('Normal or owner-question spinner in Für mich does not rotate');
  await page.screenshot({path:path.join(root,'output/inbox-working-spinners.png'),fullPage:true});
  await page.emulateMedia({reducedMotion:'reduce'});
  // A deliberate local choice can animate only work indicators despite a system motion preference.
  await page.goto(`http://127.0.0.1:${port}/?view=inbox&motion=on`);
  await page.locator('#workspace').waitFor({state:'visible'});await assertView('inbox','inbox');
  if(new URL(page.url()).searchParams.has('motion'))throw Error('One-time motion URL option was not removed');
  if(await page.evaluate(()=>localStorage.getItem('cuntrol-work-motion'))!=='on')throw Error('Explicit motion choice was not saved');
  for(const phase of ['explicit URL choice','reload']){
   if(phase==='reload'){await page.reload();await page.locator('#workspace').waitFor({state:'visible'});await assertView('inbox','inbox');}
   if(await page.locator('#motion-toggle').getAttribute('aria-pressed')!=='true')throw Error(`${phase}: motion control disagrees with enabled indicators`);
   const before=await inboxSpinnerTransforms();await page.waitForTimeout(220);const after=await inboxSpinnerTransforms();
   if(before.some((transform,i)=>transform===after[i]))throw Error(`${phase}: explicit work motion does not rotate under reduced motion`);
   if(await inboxWorkingCards[0].evaluate(el=>getComputedStyle(el,'::before').animationName)!=='none')throw Error('Work-motion override reenabled unrelated border motion');
  }
  await page.locator('#more-nav summary').click();await page.locator('#motion-toggle').click();
  if(await page.locator('#motion-toggle').getAttribute('aria-pressed')!=='false')throw Error('Motion switch did not turn off indicators');
  if(await page.evaluate(()=>localStorage.getItem('cuntrol-work-motion'))!=='off')throw Error('Disabled work motion was not saved');
  await page.emulateMedia({reducedMotion:'no-preference'});
  const disabledInboxSpinners=await inboxSpinnerTransforms();await page.waitForTimeout(220);
  if(JSON.stringify(disabledInboxSpinners)!==JSON.stringify(await inboxSpinnerTransforms()))throw Error('Disabled work indicators still rotate');
  if(await inboxWorkingCards[0].evaluate(el=>getComputedStyle(el,'::before').animationName)!=='work-orbit')throw Error('Work-motion switch disabled unrelated border motion');
  await page.evaluate(()=>localStorage.removeItem('cuntrol-work-motion'));
  await page.reload();await page.locator('#workspace').waitFor({state:'visible'});
  await page.emulateMedia({reducedMotion:'reduce'});
  await page.waitForFunction(()=>document.body.dataset.workMotion==='off');
  const automaticInboxSpinners=await inboxSpinnerTransforms();await page.waitForTimeout(220);
  if(JSON.stringify(automaticInboxSpinners)!==JSON.stringify(await inboxSpinnerTransforms()))throw Error('Cleared motion preference did not return to system reduced motion');
  await page.evaluate(()=>openDetail('t:work',true));
  await page.locator('#reply').fill('Entwurf behalten');
  fixture.version++;fixture.cards.find(c=>c.id==='t:block').waiting_on='Neue konkrete Frage';
  await page.evaluate(()=>refresh());
  if(await page.locator('#reply').inputValue()!=='Entwurf behalten')throw Error('New blocker interrupted draft');
  if(await page.locator('#detail-body h2').innerText()!=='Lieferbestand prüfen')throw Error('New blocker stole open dialog');
  await page.getByRole('button',{name:'Details schließen'}).click();
  await page.locator('#scope-private').click();
  await assertView('inbox','inbox','private');
  await page.reload();await page.locator('#workspace').waitFor({state:'visible'});
  await assertView('inbox','inbox','private');
  if(await page.locator('#detail').isVisible())throw Error('Private scope opened unsolicited modal');
  if(!await page.locator('#board').innerText().then(t=>t.includes('PRIVATE MAIL FIXTURE')))throw Error('Private mail question missing');
  await page.evaluate(()=>openDetail('m:private'));
  if(await page.locator('#detail .dependency-link').count())throw Error('Cross-scope dependency label leaked');
  await page.getByRole('button',{name:'Details schließen'}).click();
  await page.locator('[data-scope=team]').click();
  await assertView('inbox','inbox');
  await page.goBack();await assertView('inbox','inbox','private');
  if(!await page.locator('#board').innerText().then(t=>t.includes('PRIVATE MAIL FIXTURE')))throw Error('Browser Back did not restore private content');
  await page.goForward();await assertView('inbox','inbox');
  if(await page.locator('#board').innerText().then(t=>t.includes('PRIVATE MAIL FIXTURE')))throw Error('Browser Forward leaked private content into team scope');
  await page.getByRole('button',{name:'Graph',exact:true}).click();
  if(await page.locator('[data-node="card:p:alpha"]').count())throw Error('Duplicate project master node');
  if(!await page.locator('[data-node="card:t:block"].new-blocker').count())throw Error('New graph blocker lacks arrival signal');
  if(await page.locator('#detail').isVisible())throw Error('Graph opened unsolicited modal');
  const node=page.locator('[data-node="project:Alpha"]');
  if(await node.locator('text').first().evaluate(el=>getComputedStyle(el).opacity)!=='1')throw Error('Graph labels require hovering');
  const edge=page.locator('.graph-edge.dependency[data-from="card:t:work"][data-to="card:t:block"]');
  if(!await edge.count()||!await edge.getAttribute('marker-end'))throw Error('Missing directional dependency arrow');
  await page.locator('[aria-label="Projekt im Netz finden"]').selectOption('project:Alpha');
  if(!await page.locator('.graph-working-indicator .working-spinner').count())throw Error('Graph working spinner missing');
  await page.getByRole('button',{name:'Zentrieren',exact:true}).click();
  const spinnerNodes=[page.locator('[data-node="project:Alpha"]'),page.locator('[data-node="card:t:work"]')];
  for(const spinnerNode of spinnerNodes){
   const ring=await spinnerNode.evaluate(node=>{
    const surface=node.querySelector('.node-surface'),spinner=node.querySelector('.working-spinner');
    const center=el=>{const box=el.getBBox();return new DOMPoint(box.x+box.width/2,box.y+box.height/2).matrixTransform(el.getScreenCTM());};
    const a=center(surface),b=center(spinner);
    return {offset:Math.hypot(a.x-b.x,a.y-b.y),radius:Number(spinner.getAttribute('r')),nodeRadius:Number(surface.getAttribute('r'))};
   });
   if(ring.offset>.25||Math.abs(ring.radius-ring.nodeRadius-5)>.01)throw Error('Graph spinner is not a centered ring around its node');
  }
  const spinnerTransforms=()=>Promise.all(spinnerNodes.map(n=>n.locator('.working-spinner').evaluate(el=>getComputedStyle(el).transform)));
  const staticTransforms=await spinnerTransforms();
  await page.waitForTimeout(220);
  if(JSON.stringify(staticTransforms)!==JSON.stringify(await spinnerTransforms()))throw Error('Reduced-motion graph spinner moves');
  await page.emulateMedia({reducedMotion:'no-preference'});
  for(const spinnerNode of spinnerNodes){
   const spinner=spinnerNode.locator('.working-spinner');
   await page.mouse.move(0,0);
   if(await spinner.evaluate(el=>getComputedStyle(el).fill)!=='none')throw Error('Graph spinner appears as a filled disc');
   await spinnerNode.locator('.node-surface').hover({force:true});
   if(await spinner.evaluate(el=>getComputedStyle(el).fill)!=='none')throw Error('Hover fills graph spinner');
  }
  const movingTransforms=await spinnerTransforms();
  await page.waitForTimeout(220);
  const laterTransforms=await spinnerTransforms();
  if(movingTransforms.some((transform,i)=>transform===laterTransforms[i]))throw Error('Project or task spinner does not rotate');
  await page.mouse.move(0,0);
  await page.screenshot({path:path.join(root,'output/graph-dependencies.png')});
  await page.emulateMedia({reducedMotion:'reduce'});
  await page.getByRole('button',{name:'Alle Aufgaben',exact:true}).click();
  if(await page.locator('.card.working').first().evaluate(el=>getComputedStyle(el,'::before').animationName)!=='none')throw Error('Reduced-motion ignored for working border');
  await page.emulateMedia({reducedMotion:'no-preference'});
  if(await page.locator('.card.working').first().evaluate(el=>getComputedStyle(el,'::before').animationName)!=='work-orbit')throw Error('Working border does not animate');
  if(await page.locator('.working-indicator .working-spinner').first().evaluate(el=>getComputedStyle(el).animationName)!=='working-spin')throw Error('Working icon does not spin');
  const cardSpinner=page.locator('.working-indicator .working-spinner').first();
  const cardTransform=await cardSpinner.evaluate(el=>getComputedStyle(el).transform);
  await page.waitForTimeout(220);
  if(cardTransform===await cardSpinner.evaluate(el=>getComputedStyle(el).transform))throw Error('Card working icon does not rotate');
  await page.setViewportSize({width:375,height:812});
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error('New controls overflow mobile');
  await page.screenshot({path:path.join(root,'output/dependencies-mobile.png'),fullPage:true});

  // A portfolio-sized graph must open as a complete spatial overview, including on mobile.
  const portfolio=JSON.parse(JSON.stringify(snapshot));portfolio.version=910001;portfolio.cards=[];
  for(let p=0;p<5;p++)for(let t=0;t<9;t++)portfolio.cards.push({...sample,
   id:`radar:${p}:${t}`,project:`Radar ${p+1}`,title:t?`Aufgabe ${t}: ${t%3?'Lieferung prüfen':'Ein längerer Titel für die Projektübersicht'}`:`Radar ${p+1} Leitung`,
   kind:t?'Execution':'Project',status:t===2?'BLOCKER':t===1?'In Progress':'To-Do',
   needs_owner:t===2,unread:false,visibility:'team',waiting_on:'',choices:[],replies:[],depends_on:[]
  });
  await page.unroute('**/api/snapshot');await page.route('**/api/snapshot',route=>route.fulfill({json:portfolio}));
  await page.setViewportSize({width:1440,height:1040});await page.emulateMedia({reducedMotion:'reduce'});
  const graphGeometry=()=>page.locator('.graph-container svg').evaluate(svg=>{
   const bounds=svg.getBoundingClientRect();
   return {viewport:{left:bounds.left,top:bounds.top,right:bounds.right,bottom:bounds.bottom},nodes:[...svg.querySelectorAll('.graph-node')].map(el=>{
    const box=el.getBoundingClientRect(),label=el.querySelector('text'),style=label&&getComputedStyle(label);
    return {id:el.dataset.node,left:box.left,top:box.top,right:box.right,bottom:box.bottom,
     labelVisible:!!label&&style.opacity==='1'&&style.visibility!=='hidden'&&style.display!=='none'};
   })};
  });
  const assertSpatialOverview=async context=>{
   const {viewport,nodes}=await graphGeometry();
   if(nodes.length!==45)throw Error(`${context}: portfolio graph node count changed`);
   if(await page.locator('.graph-cluster').count())throw Error(`${context}: stacked card clusters remain`);
   const anchors=await page.locator('.graph-node.project .node-surface').evaluateAll(circles=>circles.map(circle=>{
    const point=new DOMPoint(0,0).matrixTransform(circle.getScreenCTM());
    return {x:point.x,y:point.y,r:Number(circle.getAttribute('r'))};
   }));
   if(anchors.length!==5)throw Error(`${context}: project anchors missing`);
   const center={x:anchors.reduce((s,n)=>s+n.x,0)/anchors.length,y:anchors.reduce((s,n)=>s+n.y,0)/anchors.length};
   const radii=anchors.map(n=>Math.hypot(n.x-center.x,n.y-center.y));
   if(Math.min(...radii)<=0||Math.max(...radii)-Math.min(...radii)>.25){await page.screenshot({path:path.join(root,'output/graph-circle-failure.png'),fullPage:true});throw Error(`${context}: largest nodes are not arranged on an equal-radius circle (radii ${radii.map(r=>r.toFixed(2)).join(', ')}px)`);}
   const angles=anchors.map(n=>(Math.atan2(n.y-center.y,n.x-center.x)+Math.PI*2)%(Math.PI*2)).sort((a,b)=>a-b);
   if(angles.some((angle,i)=>Math.abs((angles[(i+1)%angles.length]+(i===angles.length-1?Math.PI*2:0)-angle)-Math.PI*2/angles.length)>.001))throw Error(`${context}: project anchors are not evenly spaced on the circle`);
   for(const node of nodes){
    if(!node.labelVisible)throw Error(`${context}: graph label hidden until hover`);
    if(node.left<viewport.left-1||node.top<viewport.top-1||node.right>viewport.right+1||node.bottom>viewport.bottom+1)throw Error(`${context}: graph node lies outside initial overview`);
   }
   for(let i=0;i<nodes.length;i++)for(let j=i+1;j<nodes.length;j++){
    const a=nodes[i],b=nodes[j];
    const overlap={width:Math.min(a.right,b.right)-Math.max(a.left,b.left),height:Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)};
    if(overlap.width>.5&&overlap.height>.5){await page.screenshot({path:path.join(root,'output/graph-overlap-failure.png'),fullPage:true});throw Error(`${context}: graph node labels overlap: ${a.id} / ${b.id} (${overlap.width.toFixed(1)} × ${overlap.height.toFixed(1)}px)`);}
   }
   for(let p=0;p<5;p++){
    const members=nodes.filter(n=>n.id.startsWith(`card:radar:${p}:`));
    const xs=members.map(n=>(n.left+n.right)/2),ys=members.map(n=>(n.top+n.bottom)/2);
    if(Math.max(...xs)-Math.min(...xs)<10||Math.max(...ys)-Math.min(...ys)<10)throw Error(`${context}: project tasks are stacked on one axis`);
   }
  };
  for(const viewport of [{width:1440,height:1040},{width:375,height:812}]){
   await page.setViewportSize(viewport);await page.reload();await page.locator('#workspace').waitFor({state:'visible'});
   await page.getByRole('button',{name:'Graph',exact:true}).click();
   await assertSpatialOverview(`${viewport.width}px initial`);
   await page.getByRole('button',{name:'Graph vergrößern',exact:true}).click();
   const camera=await page.locator('.graph-layer').getAttribute('transform');
   await page.evaluate(()=>refresh());
   if(camera!==await page.locator('.graph-layer').getAttribute('transform'))throw Error('Unchanged snapshot resets graph camera');
   portfolio.version++;await page.evaluate(()=>refresh());
   if(camera!==await page.locator('.graph-layer').getAttribute('transform'))throw Error('Unchanged graph with a new snapshot version resets camera');
   await page.getByRole('button',{name:'Zentrieren',exact:true}).click();
   await assertSpatialOverview(`${viewport.width}px centered`);
   // Snapshot refresh must retain automatic fit through a later resize.
   portfolio.version++;await page.evaluate(()=>refresh());
   await page.setViewportSize({width:viewport.width,height:viewport.height-80});
   await page.waitForTimeout(80);
   await assertSpatialOverview(`${viewport.width}px resized after refresh`);
   await page.setViewportSize(viewport);await page.waitForTimeout(80);
   if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error('Graph overview overflows page');
   await page.screenshot({path:path.join(root,`output/graph-overview-${viewport.width}.png`),fullPage:true});
  }

  if (errors.length) throw Error(errors.join('; '));
  console.log(JSON.stringify({passed: true, checks: ['Cuntrol document, wordmark and installable app branding', 'view URL reload, browser history and invalid-view fallback', 'private scope URL and history isolation', 'private login', 'waiting reason on card', 'duplicate copy suppressed without losing distinct outcome', 'direct action bypasses reply path', 'inline choice sends immediately and preserves draft', 'modal choice fills only', 'Ctrl/Cmd+Enter validation and single send', 'relative card and reply timestamps with exact tooltips', 'answered inbox and persistence', 'uncertain and new revisions remain visible', 'network graph zoom and task opening', 'seen persistence', 'Kanban lanes', 'project drilldown', '375px no overflow', 'reduced motion', 'dark mode', 'private mail scope', 'visual graph blocker arrival without unsolicited modals', 'draft interruption protection', 'merged master and dependency arrows', 'connected blocker grouping', 'working border and reduced motion', 'visible inbox rotation including owner questions', 'explicit work motion overrides only small indicators and persists across reload', 'work-motion switch and return to system preference', 'centered project and task spinner rings', 'visible rotation of project, task and card spinners', '45-node spatial overview without overlap on desktop and mobile', 'largest nodes evenly arranged on a circle', 'graph fit and camera persistence'], pageErrors: errors}));
})().catch(e => { console.error(e); process.exitCode = 1; }).finally(async () => {
  await browser?.close();
  if (server.exitCode === null) {
    const stopped = new Promise(resolve => server.once('exit', resolve));
    server.kill('SIGTERM'); await stopped;
  }
  fs.rmSync(state, {recursive: true, force: true});
});
