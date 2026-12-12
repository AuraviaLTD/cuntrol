// Optional end-to-end suite: install Playwright in your development environment.
const {chromium} = require('playwright');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const root = path.resolve(__dirname, '..');
const state = fs.mkdtempSync(path.join(os.tmpdir(), 'cuntrol-browser-'));
const port = Number(process.env.CUNTROL_TEST_PORT || 18990);
fs.mkdirSync(path.join(root, 'output'), {recursive: true});
const server = spawn('python3', ['-m', 'cuntrol.server', '--config', 'examples/demo.json', '--state', state, '--port', String(port)], {cwd: root, stdio: ['ignore', 'pipe', 'pipe']});
let browser;
const ready = new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(Error('Server startup timeout')), 10000);
  server.stdout.once('data', () => { clearTimeout(timer); resolve(); });
  server.once('exit', code => { clearTimeout(timer); reject(Error('Server exited: ' + code)); });
});
async function testActionResults(page,snapshot){
  // All dispatch and navigation are synthetic: no native action or chat receives a call.
  const target='https://cuntrol-action.example.test/approved';
  const card={...snapshot.cards[0],id:'a:action-results',title:'Direktaktionstest',kind:'Execution',project:'Action test',visibility:'team',status:'BLOCKER',needs_owner:true,unread:false,urgency:'normal',due_at:null,replies:[],choices:[],attachments:[],depends_on:[],action_results:[],actions:[{id:'test-url',kind:'open_url',label:'Testseite öffnen',url:target},{id:'test-native',kind:'unlock_bitwarden',label:'Testdialog öffnen'}]};
  const fixture={...snapshot,version:930001,local_action:null,cards:[card]};
  const calls=[],retryCalls=[];let replies=0,releaseFirst;
  const firstResponse=new Promise(resolve=>{releaseFirst=resolve;});
  const countReplies=request=>{if(request.url().endsWith('/api/reply'))replies++;};
  page.on('request',countReplies);
  await page.context().route(target,route=>route.fulfill({contentType:'text/html',body:'<!doctype html><title>Synthetic action destination</title><p>Local browser fixture</p>'}));
  await page.unroute('**/api/snapshot');
  await page.route('**/api/snapshot',route=>route.fulfill({json:fixture}));
  await page.route('**/api/action',async route=>{
    const body=route.request().postDataJSON();calls.push(body);
    if(calls.length===1)await firstResponse;
    const native=body.action==='test-native';
    const event={event_id:`event-${calls.length}`,action_id:body.action,kind:native?'unlock_bitwarden':'open_url',label:native?'Testdialog öffnen':'Testseite öffnen',state:native?'running':body.opened?'opened':'blocked',message:native?'Entsperrdialog geöffnet; Ergebnis steht noch aus.':body.opened?'Browserfenster geöffnet. Eine Anmeldung wurde nicht geprüft.':'Der Browser hat das neue Fenster blockiert.',at:Date.now()/1000,delivery_state:native?'awaiting_result':'pending',delivery_receipt:''};
    card.action_results.unshift(event);fixture.version++;
    if(native)fixture.local_action={state:'running',message:event.message,at:event.at};
    await route.fulfill({json:{state:event.state,message:event.message,event_id:event.event_id}});
  });
  await page.route('**/api/action-retry',async route=>{
    retryCalls.push(route.request().postDataJSON());card.action_results[0].delivery_state='delivered';fixture.version++;
    await route.fulfill({json:{state:'delivered',message:'Ergebnis im Chat angekommen',event_id:card.action_results[0].event_id}});
  });
  await page.setViewportSize({width:1440,height:1040});
  await page.goto(`http://127.0.0.1:${port}/?view=inbox`);
  await page.locator('#board .card').getByRole('button',{name:'Ansehen & antworten'}).click();
  await page.locator('#reply').fill('Entwurf bleibt während der Aktion erhalten');
  const urlButton=()=>page.locator('#detail-body button[data-action="test-url"]');
  await urlButton().evaluate(button=>{button.dataset.url='https://unapproved.invalid/';});
  const popupReady=page.waitForEvent('popup'),requestReady=page.waitForRequest('**/api/action');
  await urlButton().click();
  const popup=await popupReady;await requestReady;await popup.waitForURL(target);
  await popup.waitForLoadState('domcontentloaded');
  if(!await popup.evaluate(()=>window.opener===null&&document.referrer===''))throw Error('Action popup retained opener or referrer');
  if(popup.url()!==target)throw Error('Action opened a DOM-supplied URL instead of its approved snapshot URL');
  if(!await urlButton().isDisabled())throw Error('Action button stays enabled in flight');
  fixture.version++;await page.evaluate(()=>refresh());
  if(!await urlButton().isDisabled())throw Error('Snapshot refresh unlocked an in-flight action');
  await page.evaluate(()=>{runDirectAction('a:action-results','test-url');runDirectAction('a:action-results','test-url');});
  if(calls.length!==1)throw Error('In-flight action was dispatched twice');
  const first=calls[0];
  if(first.card!==card.id||first.revision!==card.revision||first.action!=='test-url'||first.opened!==true||!/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(first.id))throw Error('Opened action lacks truthful navigation, revision, or UUID');
  releaseFirst();await popup.close();
  const result=()=>page.locator('#detail-body .action-result');
  await result().getByText('Ergebnis wird dem Chat mitgeteilt',{exact:true}).waitFor();
  const updateResult=async fields=>{Object.assign(card.action_results[0],fields);fixture.version++;await page.evaluate(()=>refresh());};
  for(const [delivery_state,message] of [['sending','Ergebnis wird dem Chat mitgeteilt'],['delivered','Ergebnis im Chat angekommen'],['blocked','Ergebnis gespeichert; der Chat ist nicht erreichbar.'],['unknown','Chat-Zustellung unbestätigt. Es wird nicht automatisch erneut gesendet.']]){
    await updateResult({delivery_state});
    if(!await result().getByText(message,{exact:true}).isVisible())throw Error(`Action delivery ${delivery_state} is missing`);
    if(delivery_state!=='blocked'&&await result().locator('button').count())throw Error(`Action delivery ${delivery_state} incorrectly permits retry`);
    if(await page.locator('#reply').inputValue()!=='Entwurf bleibt während der Aktion erhalten')throw Error('Action result refresh lost the open draft');
    if(delivery_state==='blocked'){
      await result().getByRole('button',{name:'Ergebnis erneut zustellen',exact:true}).click();
      await result().getByText('Ergebnis im Chat angekommen',{exact:true}).waitFor();
      if(retryCalls.length!==1||retryCalls[0].event_id!=='event-1'||retryCalls[0].card!==card.id||retryCalls[0].revision!==card.revision||calls.length!==1)throw Error('Delivery retry repeated the action instead of its saved notification');
    }
  }
  if(calls.length!==1||await result().locator('button').count())throw Error('Uncertain action result was retried');
  await page.evaluate(()=>{window.__actionTestOpen=window.open;window.open=()=>null;});
  await urlButton().click();
  await result().getByText('Der Browser hat das neue Fenster blockiert.',{exact:true}).waitFor();
  await page.evaluate(()=>{window.open=window.__actionTestOpen;delete window.__actionTestOpen;});
  if(calls.length!==2||calls[1].opened!==false||calls[1].id===first.id)throw Error('Blocked popup was reported opened or reused an earlier invocation');
  await updateResult({delivery_state:'delivered'});
  await page.locator('#reply').press('Escape');
  if(!await page.locator('#board .card').getByRole('heading',{name:card.title,exact:true}).isVisible()||await page.locator('#board .card .badge').innerText()==='Beantwortet')throw Error('Delivered action result incorrectly answered the blocker');
  await page.locator('#board .card').getByRole('button',{name:'Ansehen & antworten'}).click();
  await page.locator('#detail-body button[data-action="test-native"]').click();
  await result().getByText('Entsperrdialog geöffnet; Ergebnis steht noch aus.',{exact:true}).waitFor();
  if(calls.length!==3||Object.hasOwn(calls[2],'opened'))throw Error('Native action sent an invented navigation result');
  if(await result().locator('.action-delivery').count()||!await page.locator('#detail-body button[data-action="test-native"]').isDisabled())throw Error('Running native action prematurely claims chat delivery or permits another launch');
  fixture.local_action={state:'cancelled',message:'Dialog abgebrochen.',at:Date.now()/1000};
  await updateResult({state:'cancelled',message:'Dialog abgebrochen. Es wurde nichts entsperrt.',delivery_state:'delivered'});
  if(!await result().getByText('Ergebnis im Chat angekommen',{exact:true}).isVisible()||!await result().getByText('Dialog abgebrochen. Es wurde nichts entsperrt.',{exact:true}).isVisible())throw Error('Native terminal result or its delivery is missing');
  if(!await page.locator('#detail-body button[data-action="test-native"]').isEnabled())throw Error('Completed native action remains disabled');
  card.actions=[];card.status='Done';await updateResult({delivery_state:'skipped'});
  if(!await result().getByText('Ergebnis gespeichert; keine Chat-Mitteilung vorgesehen.',{exact:true}).isVisible()||await result().count()!==1)throw Error('Latest action result disappears after actions close');
  if(await page.locator('#reply').inputValue()!=='Entwurf bleibt während der Aktion erhalten'||replies||calls.length!==3)throw Error('Action result changed a draft or invoked the reply path');
  await page.locator('#reply').press('Escape');
  await page.unroute('**/api/action');await page.unroute('**/api/action-retry');await page.unroute('**/api/snapshot');await page.context().unroute(target);page.off('request',countReplies);
}
(async () => {
  await ready;
  browser = await chromium.launch({headless: true, ...(process.env.CUNTROL_CHROME ? {executablePath: process.env.CUNTROL_CHROME} : {})});
  const page = await browser.newPage({viewport: {width: 1440, height: 1040}});
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.goto(`http://127.0.0.1:${port}`);
  await page.locator('#login').waitFor({state: 'visible'});
  await page.locator('#access').fill(fs.readFileSync(path.join(state, 'access-token'), 'utf8').trim());
  await page.getByRole('button', {name: 'Arbeitsraum öffnen'}).click();
  await page.locator('#workspace').waitFor({state: 'visible'});
  if(process.env.CUNTROL_TEST_CASE==='action-results'){
    const snapshot=await page.evaluate(async()=>await(await fetch('/api/snapshot')).json());
    await testActionResults(page,snapshot);
    if(errors.length)throw Error(errors.join('; '));
    console.log(JSON.stringify({passed:true,checks:['action result delivery and draft preservation','popup navigation truth and opener isolation','unique action dispatch without reply or blind retry','native running and terminal result'],pageErrors:errors}));return;
  }
  if(!/^Cuntrol\b/.test(await page.title()))throw Error('Document title does not use Cuntrol');
  if(!await page.locator('.wordmark').innerText().then(t=>t.includes('Cuntrol')))throw Error('Cuntrol wordmark missing');
  const manifest=await page.evaluate(async()=>await(await fetch(document.querySelector('link[rel="manifest"]').href)).json());
  if(!manifest.name.includes('Cuntrol')||manifest.short_name!=='Cuntrol')throw Error('Installable app branding is stale');
  // No scope in the URL means "Projekte & Privat" (all); team and private are named.
  const assertView=async (internal,urlView,scope='all')=>{
   await page.locator(`[data-view="${internal}"].active`).waitFor({state:'attached'});
   const params=new URL(page.url()).searchParams;
   if(params.get('view')!==urlView)throw Error(`Selected ${internal} view missing from URL`);
   if(params.get('scope')!==(scope==='all'?null:scope))throw Error('URL scope differs from selected scope');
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
  const undoSeen=page.locator('#toast').getByRole('button',{name:'Rückgängig',exact:true});
  if(!await undoSeen.isVisible())throw Error('Seen toast has no undo action');
  await undoSeen.click();
  await page.waitForFunction(()=>document.querySelector('.card.needs')?.classList.contains('new'));
  if(!await page.locator('#toast').getByText('Gesehen-Markierung rückgängig gemacht.',{exact:true}).isVisible())throw Error('Seen undo has no confirmation');
  await packaging().getByRole('button',{name:/als gesehen markieren/}).click();
  await page.waitForFunction(()=>!document.querySelector('.card.needs')?.classList.contains('new'));
  if(!await packaging().locator('time[datetime][title]').count())throw Error('Missing relative timestamp with exact tooltip');
  if(!await packaging().getByText('Deine Farbauswahl.',{exact:false}).isVisible())throw Error('Waiting reason missing on card');
  let actionCalls=0,replyCallsBeforeDialog=0;
  page.on('request',r=>{if(r.url().endsWith('/api/action'))actionCalls++;if(r.url().endsWith('/api/reply'))replyCallsBeforeDialog++;});
  await packaging().getByRole('button',{name:'Demo-Dialog öffnen'}).click();
  await page.locator('#toast').getByText('Demo: kein Dialog gestartet.',{exact:true}).waitFor();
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
  await page.locator('#reply').press('Escape');
  await page.locator('#detail').waitFor({state:'hidden'});
  if(sends)throw Error('Escape sent the draft');
  await packaging().getByRole('button',{name:'Ansehen & antworten'}).click();
  if(await page.locator('#reply').inputValue()!=='Mein Entwurf')throw Error('Escape lost the saved draft');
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
  // A durably queued answer needs no second user decision while Cuntrol retries it.
  const snapshot=await page.evaluate(async()=>await(await fetch('/api/snapshot')).json());
  const queued=JSON.parse(JSON.stringify(snapshot));queued.version+=50;
  queued.cards.find(c=>c.id===saved.id).replies[0].state='queued';
  await page.route('**/api/snapshot',route=>route.fulfill({json:queued}));
  await page.reload();await page.locator('#workspace').waitFor({state:'visible'});
  if(await packaging().count())throw Error('Queued answer still asks the user for the same decision');
  await page.unroute('**/api/snapshot');
  // Simulate uncertain delivery and a newer source revision, without dispatching anything.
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
  const assertGraphLegend=async()=>{
   const legend=page.locator('.graph-legend');await legend.waitFor({state:'visible'});
   for(const text of ['Großer Knoten: Projekt','Rückfrage / Entscheidung','Freigabe / deine Aktion','Pfeil: gehört zum Projekt','Beschrifteter Pfeil: Hauptprojekt → Unteraufgabe','Gestrichelter Pfeil: Voraussetzung → Folgeaufgabe','Rot: blockiert oder heute kritisch','Ring: Codex arbeitet']){
    if(!await legend.getByText(text,{exact:false}).isVisible())throw Error(`Graph legend does not visibly explain ${text}`);
   }
  };
  await assertGraphLegend();
  const initialZoom=Number.parseInt(await page.locator('.graph-zoom').innerText(),10);
  await page.getByRole('button',{name:'Graph vergrößern',exact:true}).click();
  if(Math.abs(Number.parseInt(await page.locator('.graph-zoom').innerText(),10)-initialZoom*1.25)>1.5)throw Error('Graph relative zoom failed');
  await page.getByRole('button',{name:'Zentrieren',exact:true}).click();
  await page.locator('.graph-node.project').filter({hasText:'Luma Studio'}).locator('.node-surface').click();
  if(await page.locator('#detail').isVisible())await page.getByRole('button',{name:'Details schließen'}).click();
  await page.locator('.graph-node.task').filter({hasText:'Verpackung'}).locator('.node-surface').click();
  await page.locator('#detail').waitFor({state:'visible'});
  await page.getByRole('button',{name:'Details schließen'}).click();
  await page.locator('.graph-node.task').filter({hasText:'Verpackung'}).locator('.graph-label-hit').click();
  await page.locator('#detail').waitFor({state:'visible'});
  if(!await page.locator('#detail-body h2').innerText().then(text=>text.includes('Verpackung')))throw Error('Clicking a graph label did not open its task');
  await page.keyboard.press('Escape');await page.locator('#detail').waitFor({state:'hidden'});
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
  const resultAttachments=[
   {type:'table',title:'Synthetischer Anbietervergleich',columns:['Anbieter','Monat netto','Preisbedingung'],rows:[['Demo Cloud','46,26 €','<b>Nur Text</b>'],['Demo Compute','92,93 €','Monatsoption; unverbindliche Testdaten'],['Demo Platform','144,16 €','Backup im Testmodell enthalten'],['Vierter Tarif','80,97 €','Keine Bestellung']],caption:'Synthetische UI-Prüfung, kein echtes Anbieterangebot.',sources:[{label:'Offizielle Beispielquelle',url:'https://example.org/pricing'}]},
   {type:'metrics',title:'Synthetische Budgetkennzahlen',items:[{label:'Modelle',value:'4',detail:'Vergleichbare Testmodelle'},{label:'Monatliches Modell',value:'46,26 € netto',detail:'Mit synthetischem Backupansatz'}]},
   {type:'image',title:'Synthetischer Bildanhang',alt:'Lokales Ergebnisbild für die UI-Prüfung',url:'/icon-192.png',width:192,height:192,caption:'Lokales App-Icon als Bildfixture.'}
  ];
  fixture.cards.push(
   {...sample,id:'p:alpha',title:'Alpha master',project:'Alpha',kind:'Project',status:'In Progress',unread:true},
   {...sample,id:'t:work',title:'Lieferbestand prüfen',project:'Alpha',kind:'Execution',status:'In Progress',unread:true,needs_owner:false,attachments:resultAttachments},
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
  const resultCard=()=>page.locator('.card').filter({has:page.getByRole('heading',{name:'Lieferbestand prüfen',exact:true})});
  const preview=resultCard().locator('.card-results-preview');
  if(!await preview.isVisible()||await preview.locator('.result-table tbody tr').count()!==3)throw Error('Card result preview is absent or no longer compact');
  await preview.getByRole('button',{name:'3 Ergebnisse ansehen',exact:false}).click();
  await page.locator('#detail .card-results').waitFor({state:'visible'});
  if(await page.locator('#detail .result-table tbody tr').count()!==4)throw Error('Full result table omits rows');
  if(!await page.locator('#detail .result-table').getByText('<b>Nur Text</b>',{exact:true}).isVisible()||await page.locator('#detail .result-table td b').count())throw Error('Result table cell markup was not escaped');
  if(!await page.locator('#detail .result-metrics').getByText('46,26 € netto',{exact:true}).isVisible())throw Error('Result metric value missing');
  const resultSource=page.locator('#detail .card-results').getByRole('link',{name:'Offizielle Beispielquelle',exact:false});
  if(await resultSource.getAttribute('href')!=='https://example.org/pricing'||!(await resultSource.getAttribute('rel')||'').includes('noopener'))throw Error('Result source link is missing or unsafe');
  const resultImage=page.locator('#detail .result-image img');
  await resultImage.scrollIntoViewIfNeeded();
  await resultImage.evaluate(image=>image.decode());
  if(await resultImage.getAttribute('alt')!=='Lokales Ergebnisbild für die UI-Prüfung'||!await resultImage.evaluate(image=>image.naturalWidth===192&&image.naturalHeight===192))throw Error('Result image did not load with accessible text');
  await page.locator('#reply').fill('Ergebnis-Entwurf erhalten');
  await page.locator('#reply').press('Escape');await page.locator('#detail').waitFor({state:'hidden'});
  await resultCard().locator('.results-open').click();
  if(await page.locator('#reply').inputValue()!=='Ergebnis-Entwurf erhalten')throw Error('Escape lost the draft on a result card');
  await page.locator('#reply').press('Escape');await page.locator('#detail').waitFor({state:'hidden'});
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
  const dependencyPath=await edge.getAttribute('d');if(!dependencyPath.includes('H')||!dependencyPath.includes('V'))throw Error('Dependency arrow is still a straight line');
  if(await page.locator('.graph-edge.project[data-to="card:t:block"]').count())throw Error('Dependent task still has a competing line from the project');
  const membership=page.locator('.graph-edge.project[data-from="project:Alpha"][data-to="card:t:work"]');
  if(!await membership.getAttribute('marker-end'))throw Error('Ordinary project membership lacks its directional arrow');
  const membershipPath=await membership.getAttribute('d');if(!membershipPath.includes('H')||!membershipPath.includes('V'))throw Error('Project arrow does not follow the routed branch layout');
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
  await assertGraphLegend();
  const expand=page.locator('[data-graph="expand"]'),compactBounds=await page.locator('.graph-container').boundingBox();
  await expand.click();
  if(await expand.getAttribute('aria-pressed')!=='true')throw Error('Large graph view did not activate');
  const expandedBounds=await page.locator('.graph-container').boundingBox();
  if(expandedBounds.height<=compactBounds.height)throw Error('Large graph view does not create more display space');
  await assertGraphLegend();
  await page.keyboard.press('Escape');
  if(await expand.getAttribute('aria-pressed')!=='false')throw Error('Escape did not return from large graph view');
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
  await resultCard().locator('.results-open').click();
  await page.locator('#detail .card-results').waitFor({state:'visible'});
  if(await page.locator('#detail').evaluate(dialog=>dialog.scrollWidth>dialog.clientWidth))throw Error('Rich results overflow the mobile dialog');
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error('Rich results overflow the mobile page');
  await page.screenshot({path:path.join(root,'output/result-attachments-mobile.png'),fullPage:true});
  await page.keyboard.press('Escape');await page.locator('#detail').waitFor({state:'hidden'});

  // A portfolio-sized graph must open as a complete spatial overview, including on mobile.
  const portfolio=JSON.parse(JSON.stringify(snapshot));portfolio.version=910001;portfolio.cards=[];
  for(let p=0;p<5;p++)for(let t=0;t<9;t++)portfolio.cards.push({...sample,
   id:`radar:${p}:${t}`,project:`Radar ${p+1}`,title:t?`Aufgabe ${t}: ${t%3?'Lieferung prüfen':'Ein längerer Titel für die Projektübersicht'}`:`Radar ${p+1} Leitung`,
   kind:t?'Execution':'Project',status:t===2?'BLOCKER':t===1?'In Progress':'To-Do',
   needs_owner:t===2,unread:false,visibility:'team',waiting_on:'',choices:[],replies:[],depends_on:[]
  });
  await page.unroute('**/api/snapshot');await page.route('**/api/snapshot',route=>route.fulfill({json:portfolio}));
  await page.setViewportSize({width:1440,height:1040});await page.emulateMedia({reducedMotion:'reduce'});
  const graphGeometry=()=>page.locator('.graph-container>svg').evaluate(svg=>{
   const bounds=svg.getBoundingClientRect();
   return {viewport:{left:bounds.left,top:bounds.top,right:bounds.right,bottom:bounds.bottom},nodes:[...svg.querySelectorAll('.graph-node')].map(el=>{
    const box=el.getBoundingClientRect(),local=el.getBBox(),matrix=el.transform.baseVal.consolidate().matrix,label=el.querySelector('text'),style=label&&getComputedStyle(label);
    const layout=el.classList.contains('project')?Object.fromEntries(['radius','angle','sector-start','sector-end','child-count'].map(key=>[key,Number(el.getAttribute((['radius','angle'].includes(key)?'data-layout-':'data-')+key))])):null;
    return {id:el.dataset.node,project:el.dataset.project,kind:el.classList.contains('project')?'project':'task',x:matrix.e,y:matrix.f,box:{x:local.x,y:local.y,width:local.width,height:local.height},layout,left:box.left,top:box.top,right:box.right,bottom:box.bottom,
     labelVisible:!!label&&style.opacity==='1'&&style.visibility!=='hidden'&&style.display!=='none'};
   })};
  });
  const graphCircle=points=>{
   let triangle=null,area=0;
   for(let i=0;i<points.length;i++)for(let j=i+1;j<points.length;j++)for(let k=j+1;k<points.length;k++){
    const [a,b,c]=[points[i],points[j],points[k]],cross=Math.abs((b.x-a.x)*(c.y-a.y)-(b.y-a.y)*(c.x-a.x));
    if(cross>area){area=cross;triangle=[a,b,c];}
   }
   if(!triangle||area<1e-6)throw Error('Graph hubs collapsed onto one point or line');
   const [a,b,c]=triangle,d=2*(a.x*(b.y-c.y)+b.x*(c.y-a.y)+c.x*(a.y-b.y)),aa=a.x*a.x+a.y*a.y,bb=b.x*b.x+b.y*b.y,cc=c.x*c.x+c.y*c.y;
   return {x:(aa*(b.y-c.y)+bb*(c.y-a.y)+cc*(a.y-b.y))/d,y:(aa*(c.x-b.x)+bb*(a.x-c.x)+cc*(b.x-a.x))/d};
  };
  const assertSpatialOverview=async (context,{expectedCount=45,weighted=false}={})=>{
   const {viewport,nodes}=await graphGeometry();
   if(nodes.length!==expectedCount)throw Error(`${context}: portfolio graph node count changed`);
   if(await page.locator('.graph-cluster').count())throw Error(`${context}: stacked card clusters remain`);
   const anchors=await page.locator('.graph-node.project .node-surface').evaluateAll(circles=>circles.map(circle=>{
    const point=new DOMPoint(0,0).matrixTransform(circle.getScreenCTM());
    return {x:point.x,y:point.y,r:Number(circle.getAttribute('r'))};
   }));
   if(anchors.length!==5)throw Error(`${context}: project anchors missing`);
   const center=graphCircle(anchors);
   const radii=anchors.map(n=>Math.hypot(n.x-center.x,n.y-center.y));
   if(Math.min(...radii)<=0||Math.max(...radii)-Math.min(...radii)>.25){await page.screenshot({path:path.join(root,'output/graph-circle-failure.png'),fullPage:true});throw Error(`${context}: largest nodes are not arranged on an equal-radius circle (radii ${radii.map(r=>r.toFixed(2)).join(', ')}px)`);}
   const angles=anchors.map(n=>(Math.atan2(n.y-center.y,n.x-center.x)+Math.PI*2)%(Math.PI*2)).sort((a,b)=>a-b);
   const angleGaps=angles.map((angle,i)=>angles[(i+1)%angles.length]+(i===angles.length-1?Math.PI*2:0)-angle);
   if(weighted&&Math.max(...angleGaps)-Math.min(...angleGaps)<.01)throw Error(`${context}: unequal projects retain forced equal angles`);
   for(const node of nodes){
    if(!node.labelVisible)throw Error(`${context}: graph label hidden until hover`);
    if(node.left<viewport.left-1||node.top<viewport.top-1||node.right>viewport.right+1||node.bottom>viewport.bottom+1)throw Error(`${context}: graph node lies outside initial overview`);
   }
   for(let i=0;i<nodes.length;i++)for(let j=i+1;j<nodes.length;j++){
    const a=nodes[i],b=nodes[j];
    const overlap={width:Math.min(a.right,b.right)-Math.max(a.left,b.left),height:Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)};
    if(overlap.width>.5&&overlap.height>.5){await page.screenshot({path:path.join(root,'output/graph-overlap-failure.png'),fullPage:true});throw Error(`${context}: graph node labels overlap: ${a.id} / ${b.id} (${overlap.width.toFixed(1)} × ${overlap.height.toFixed(1)}px)`);}
   }
   const hubs=nodes.filter(n=>n.kind==='project'),worldCenter=graphCircle(hubs),corners=node=>[[node.box.x,node.box.y],[node.box.x+node.box.width,node.box.y],[node.box.x,node.box.y+node.box.height],[node.box.x+node.box.width,node.box.y+node.box.height]].map(([x,y])=>({x:node.x+x,y:node.y+y}));
   let sectorSum=0;const groupBoxes=[];
   for(const hub of hubs){
    const layout=hub.layout,members=nodes.filter(n=>n.project===hub.project),span=layout['sector-end']-layout['sector-start'];
    if(!hub.project||!(span>0)||layout['child-count']!==members.length-1)throw Error(`${context}: invalid project-sector metadata`);
    sectorSum+=span;
    const points=members.flatMap(corners);groupBoxes.push({id:hub.id,left:Math.min(...points.map(p=>p.x)),top:Math.min(...points.map(p=>p.y)),right:Math.max(...points.map(p=>p.x)),bottom:Math.max(...points.map(p=>p.y))});
    const right=hub.x>=worldCenter.x,hubEdge=right?Math.max(...corners(hub).map(p=>p.x)):Math.min(...corners(hub).map(p=>p.x));
    for(const child of members.filter(n=>n!==hub)){const edge=right?Math.min(...corners(child).map(p=>p.x)):Math.max(...corners(child).map(p=>p.x));if(right?edge<hubEdge-1e-5:edge>hubEdge+1e-5)throw Error(`${context}: ${child.id} is not behind its own hub on the assigned half-circle`);}
   }
   for(let i=0;i<groupBoxes.length;i++)for(let j=i+1;j<groupBoxes.length;j++){
    const a=groupBoxes[i],b=groupBoxes[j],x=Math.min(a.right,b.right)-Math.max(a.left,b.left),y=Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top);
    if(x>1e-5&&y>1e-5)throw Error(`${context}: project hulls ${a.id} and ${b.id} overlap`);
   }
   if(Math.abs(sectorSum-Math.PI*2)>1e-5)throw Error(`${context}: project sectors do not partition a full circle`);
   const orderedSectors=hubs.map(h=>h.layout).sort((a,b)=>a['sector-start']-b['sector-start']);
   if(orderedSectors.slice(1).some((sector,i)=>Math.abs(sector['sector-start']-orderedSectors[i]['sector-end'])>1e-5))throw Error(`${context}: adjacent project sectors overlap or leave a gap`);
  };
  const stableGraphPositions=async()=>JSON.stringify((await graphGeometry()).nodes.map(({id,x,y})=>({id,x,y})).sort((a,b)=>a.id.localeCompare(b.id)));
  for(const viewport of [{width:1440,height:1040},{width:375,height:812}]){
   await page.setViewportSize(viewport);await page.reload();await page.locator('#workspace').waitFor({state:'visible'});
   await page.getByRole('button',{name:'Graph',exact:true}).click();
   await assertGraphLegend();
   await assertSpatialOverview(`${viewport.width}px initial`);
   await page.getByRole('button',{name:'Graph vergrößern',exact:true}).click();
   const camera=await page.locator('.graph-layer').getAttribute('transform');
   await page.evaluate(()=>refresh());
   if(camera!==await page.locator('.graph-layer').getAttribute('transform'))throw Error('Unchanged snapshot resets graph camera');
   portfolio.version++;await page.evaluate(()=>refresh());
   if(camera!==await page.locator('.graph-layer').getAttribute('transform'))throw Error('Unchanged graph with a new snapshot version resets camera');
   // A manual camera keeps its layout after a viewport resize and snapshot remount.
   const manualPositions=await stableGraphPositions(),resized={width:viewport.width>740?980:540,height:viewport.height>900?740:660};
   await page.setViewportSize(resized);await page.waitForTimeout(80);
   if(await stableGraphPositions()!==manualPositions)throw Error('Manual zoom layout moved during viewport resize');
   portfolio.version++;await page.evaluate(()=>refresh());
   const remountedPositions=await stableGraphPositions();
   if(remountedPositions!==manualPositions){const before=JSON.parse(manualPositions),after=JSON.parse(remountedPositions),changed=after.filter((node,i)=>node.x!==before[i].x||node.y!==before[i].y).slice(0,3).map(node=>({id:node.id,before:before.find(n=>n.id===node.id),after:node}));throw Error(`${viewport.width}→${resized.width}px: resized manual zoom layout moved after an otherwise identical new snapshot: ${JSON.stringify(changed)}`);}
   if(camera!==await page.locator('.graph-layer').getAttribute('transform'))throw Error('Resized manual zoom camera changed after snapshot remount');
   await page.getByRole('button',{name:'Zentrieren',exact:true}).click();
   await assertSpatialOverview(`${viewport.width}px manual zoom → ${resized.width}px resize → snapshot → centered`);
   await page.setViewportSize(viewport);await page.waitForTimeout(80);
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

  for(const [caseIndex,counts] of [[0,[0,1,3,8,18]],[1,[0,1,2,3,40]]]){
   const weightedSnapshot={...snapshot,version:930000+caseIndex*100,cards:[]};
   counts.forEach((count,p)=>{
    const project=`Weighted group ${p+1}`;
    weightedSnapshot.cards.push({...sample,id:`weighted:${p}:master`,project,title:`${project} master`,kind:'Project',status:'In Progress',needs_owner:false,unread:false,visibility:'team',urgency:'normal',due_at:null,attachments:[],depends_on:[],choices:[],replies:[]});
    for(let t=0;t<count;t++)weightedSnapshot.cards.push({...sample,id:`weighted:${p}:${t}`,project,title:`${project}: ${t%3?'Aufgabe prüfen':'Längerer Titel für eine Aufgabe im Projekt'} ${t+1}`,kind:'Execution',status:t%3?'To-Do':'In Progress',needs_owner:false,unread:false,visibility:'team',urgency:'normal',due_at:null,attachments:[],depends_on:[],choices:[],replies:[]});
   });
   await page.unroute('**/api/snapshot');await page.route('**/api/snapshot',route=>route.fulfill({json:weightedSnapshot}));
   for(const viewport of [{width:1440,height:1040},{width:375,height:812}]){
    await page.setViewportSize(viewport);await page.reload();await page.locator('#workspace').waitFor({state:'visible'});
    await page.getByRole('button',{name:'Graph',exact:true}).click();
    const context=`weighted ${counts.join('/')} at ${viewport.width}px`,options={expectedCount:counts.reduce((a,b)=>a+b,0)+counts.length,weighted:true};
    await assertSpatialOverview(context,options);
    const positions=await stableGraphPositions();
    weightedSnapshot.cards.reverse();weightedSnapshot.version++;await page.evaluate(()=>refresh());
    if(await stableGraphPositions()!==positions)throw Error(`${context}: input shuffle changes measured node positions`);
    weightedSnapshot.cards=weightedSnapshot.cards.map((c,i)=>({...c,unread:!c.unread,status:i%2?'Waiting':'In Progress'}));weightedSnapshot.version++;await page.evaluate(()=>refresh());
    if(await stableGraphPositions()!==positions)throw Error(`${context}: status/unread updates change measured node positions`);
    await assertSpatialOverview(context+' after status/unread update',options);
    await page.screenshot({path:path.join(root,`output/graph-weighted-${caseIndex}-${viewport.width}.png`),fullPage:true});
   }
  }

  // Urgency comes from explicit source data; scope counts deduplicate decisions and project masters.
  const dueDates=await page.evaluate(()=>{const now=new Date(),day=offset=>new Date(now.getFullYear(),now.getMonth(),now.getDate()+offset,12).toISOString();return {past:day(-1),today:day(0),future:day(1)};});
  // This independent fixture has its own version sequence; do not present it as
  // an older snapshot from the preceding weighted graph's server instance.
  const urgencyFixture={...snapshot,instance_id:'synthetic-urgency-fixture',version:920001,cards:[]};
  const urgencyCard=(id,title,fields={})=>({...sample,id,title,project:'Urgency test',kind:'Execution',status:'In Progress',visibility:'team',needs_owner:false,unread:true,urgency:'normal',due_at:null,replies:[],choices:[],attachments:[],depends_on:[],waiting_on:'',attention_group:'',thread_id:id,...fields});
  urgencyFixture.cards=[
   urgencyCard('u:master','Urgency master',{kind:'Project',needs_owner:true,thread_id:'urgency-owner'}),
   urgencyCard('u:today','Critical today',{urgency:'critical',due_at:dueDates.today,needs_owner:true,thread_id:'urgency-owner'}),
   urgencyCard('u:past','Critical overdue',{urgency:'critical',due_at:dueDates.past,replies:[{id:'u-critical-reply',revision:sample.revision,state:'delivered',body:'Accepted; task still running',at:Date.now()/1000,receipt:'Fixture receipt'}]}),
   urgencyCard('u:future','Critical tomorrow',{urgency:'critical',due_at:dueDates.future,needs_owner:true}),
   urgencyCard('u:normal','Normal tomorrow',{due_at:dueDates.future}),
   urgencyCard('u:urgent','Urgent tomorrow',{urgency:'urgent',due_at:dueDates.future}),
   urgencyCard('u:done','Completed critical',{status:'Done',urgency:'critical',due_at:dueDates.past,needs_owner:true}),
   urgencyCard('u:dup-a','Shared decision A',{status:'BLOCKER',needs_owner:true,attention_group:'same-decision'}),
   urgencyCard('u:dup-b','Shared decision B',{status:'BLOCKER',needs_owner:true,attention_group:'same-decision'}),
   urgencyCard('u:answered','Answered decision',{status:'BLOCKER',needs_owner:true,replies:[{id:'u-reply',revision:sample.revision,state:'demo',body:'Fixture answer',at:Date.now()/1000,receipt:'Demo'}]}),
   urgencyCard('u:private-today','PRIVATE URGENCY FIXTURE',{project:'Private urgency',visibility:'private',urgency:'critical',due_at:dueDates.today,needs_owner:true}),
   urgencyCard('u:private-a','PRIVATE DECISION A',{project:'Private urgency',visibility:'private',status:'BLOCKER',needs_owner:true,attention_group:'private-decision'}),
   urgencyCard('u:private-b','PRIVATE DECISION B',{project:'Private urgency',visibility:'private',status:'BLOCKER',needs_owner:true,attention_group:'private-decision'})
  ];
  await page.unroute('**/api/snapshot');await page.route('**/api/snapshot',route=>route.fulfill({json:urgencyFixture}));
  await page.setViewportSize({width:1440,height:1040});await page.getByRole('button',{name:'Alle Aufgaben',exact:true}).click();await page.evaluate(()=>refresh());
  const urgencyCardByTitle=title=>page.locator('.card').filter({has:page.getByRole('heading',{name:title,exact:true})});
  for(const title of ['Critical today','Critical overdue']){
   const card=urgencyCardByTitle(title);
   if(!await card.evaluate(el=>el.classList.contains('today-critical'))||!await card.locator('.urgency-badge').getByText('Heute kritisch',{exact:true}).isVisible())throw Error(`${title} lacks its explicit today-critical alarm`);
   if(!await card.locator('.deadline time[data-deadline][datetime]').count())throw Error(`${title} lacks a dated deadline`);
  }
  for(const title of ['Critical tomorrow','Normal tomorrow','Urgent tomorrow','Completed critical']){
   if(await urgencyCardByTitle(title).evaluate(el=>el.classList.contains('today-critical')))throw Error(`${title} incorrectly has a today-critical alarm`);
  }
  if(!await urgencyCardByTitle('Critical tomorrow').locator('.urgency-badge').getByText('Kritisch',{exact:true}).isVisible())throw Error('Future critical urgency is missing');
  if(!await urgencyCardByTitle('Urgent tomorrow').locator('.urgency-badge').getByText('Dringend',{exact:true}).isVisible())throw Error('Urgent source marker is missing');
  if(await urgencyCardByTitle('Normal tomorrow').locator('.urgency-badge').count())throw Error('Normal urgency invents an alarm badge');
  const assertScopeCounts=async()=>{
   for(const [scope,count,critical] of [['team',4,2],['private',2,1]]){
    const scopeButton=page.locator(`[data-scope="${scope}"]`),badge=scopeButton.locator('.scope-count'),criticalBadge=scopeButton.locator('.scope-critical-count');
    if(!await badge.isVisible()||Number(await badge.innerText())!==count)throw Error(`${scope} scope count lost decision/master/answered deduplication`);
    if(!await criticalBadge.isVisible()||!(await criticalBadge.innerText()).includes(`${critical} heute kritisch`))throw Error(`${scope} scope today-critical count is wrong`);
    const red=await badge.evaluate(el=>[getComputedStyle(el).color,getComputedStyle(el).backgroundColor].some(color=>{const values=color.match(/[\d.]+/g)?.map(Number)||[];return values.length>=3&&(values.length<4||values[3]>0)&&values[0]>values[1]+20&&values[0]>values[2]+10;}));
    if(!red)throw Error(`${scope} scope attention count is not visibly red`);
   }
  };
  await assertScopeCounts();
  await page.getByRole('button',{name:'Für mich'}).click();
  const firstAttention=await page.locator('.card').evaluateAll(cards=>cards.slice(0,2).map(card=>card.classList.contains('today-critical')));
  if(firstAttention.length!==2||!firstAttention.every(Boolean))throw Error('Inbox does not put explicit due-critical tasks first, including answered running work');
  if(!await urgencyCardByTitle('Critical overdue').isVisible())throw Error('Delivered reply hid a still-open critical task');
  await page.getByRole('button',{name:'Alle Aufgaben',exact:true}).click();
  if(await page.locator('#board').innerText().then(text=>text.includes('PRIVATE URGENCY FIXTURE')))throw Error('Private urgency details leaked into team cards');
  await page.locator('[data-scope="private"]').click();await assertScopeCounts();
  if(await page.locator('.card.today-critical').count()!==1||!await urgencyCardByTitle('PRIVATE URGENCY FIXTURE').isVisible())throw Error('Private today-critical card is absent or mixed with team alarms');
  await page.locator('[data-scope="team"]').click();await page.setViewportSize({width:375,height:812});
  await assertScopeCounts();
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error('Urgency or scope badges overflow mobile');
  await page.screenshot({path:path.join(root,'output/urgency-and-scope-counts.png'),fullPage:true});

  await testActionResults(page,snapshot);
  if (errors.length) throw Error(errors.join('; '));
  console.log(JSON.stringify({passed: true, checks: ['Cuntrol document, wordmark and installable app branding', 'view URL reload, browser history and invalid-view fallback', 'private scope URL and history isolation', 'Escape closes cards and preserves drafts', 'table, metric and local image results with compact preview', 'result sources and escaped cell content', 'mobile result dialog without overflow', 'visible graph legend and expanded view with Escape', 'graph labels open their tasks by mouse', 'explicit urgency and local deadlines without false alarms', 'deduplicated red scope counts and critical counts across private/team', 'due-critical inbox priority remains after delivery until Done', 'private login', 'waiting reason on card', 'duplicate copy suppressed without losing distinct outcome', 'direct action bypasses reply path', 'inline choice sends immediately and preserves draft', 'modal choice fills only', 'Ctrl/Cmd+Enter validation and single send', 'relative card and reply timestamps with exact tooltips', 'answered inbox and persistence', 'uncertain and new revisions remain visible', 'network graph zoom and task opening', 'seen undo and persistence', 'Kanban lanes', 'project drilldown', '375px no overflow', 'reduced motion', 'dark mode', 'private mail scope', 'visual graph blocker arrival without unsolicited modals', 'draft interruption protection', 'merged master and dependency arrows', 'connected blocker grouping', 'working border and reduced motion', 'visible inbox rotation including owner questions', 'explicit work motion overrides only small indicators and persists across reload', 'work-motion switch and return to system preference', 'centered project and task spinner rings', 'visible rotation of project, task and card spinners', '45-node spatial overview without overlap on desktop and mobile', 'largest nodes on a true circle with weighted project sectors', 'unequal 0/1/3/8/18 and dominant groups stay coherent without label overlap', 'shuffled and status/unread updates preserve measured layout', 'graph fit and camera persistence', 'manual zoom survives resize and snapshot remount until explicit centering'], pageErrors: errors}));
})().catch(e => { console.error(e); process.exitCode = 1; }).finally(async () => {
  await browser?.close();
  if (server.exitCode === null) {
    const stopped = new Promise(resolve => server.once('exit', resolve));
    server.kill('SIGTERM'); await stopped;
  }
  fs.rmSync(state, {recursive: true, force: true});
});
