// Real SSE with synthetic snapshots: no backend, live records, replies, or actions.
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const fs=require('node:fs'),path=require('node:path'),http=require('node:http');
const root=path.resolve(__dirname,'..'),web=path.join(root,'cuntrol/web'),port=Number(process.env.CUNTROL_TEST_PORT||0);
const make=(id,project,fields={})=>({id,project,title:'Karte '+id,revision:'revision-'+id,thread_id:'owner-'+id,kind:'Execution',status:'In Progress',visibility:'team',needs_owner:false,unread:false,urgency:'normal',due_at:null,archived:false,archived_at:null,outcome:'Synthetischer Ausgangsstand',next:'Nächster synthetischer Schritt',waiting_on:'',verified_at:new Date().toISOString(),source:'Live update fixture',evidence:'Synthetic evidence',changes:[],replies:[],actions:[],action_results:[],attachments:[],choices:[],depends_on:[],...fields});
const fixture={cards:[
 make('task:archive','Alpha',{status:'BLOCKER',needs_owner:true,unread:true}),
 make('task:delete','Beta',{status:'BLOCKER',needs_owner:true,visibility:'private',unread:true}),
 make('task:keep','Alpha'),make('task:private','Beta',{status:'Waiting',visibility:'private'}),
 make('task:already-archived','Gamma',{archived:true,archived_at:new Date().toISOString()})
],version:990001,instance_id:'synthetic-instance-one',frontend_version:'synthetic-assets-one',local_action:null,source_error:null,title:'Synthetic live updates',demo:true,csrf:'synthetic-csrf',delivery_enabled:false,pairing_enabled:false};
const usageFixture={enabled:true,state:'current',interval_seconds:300,policy:{},coverage:{accounts_observed:1,accounts_expected:1,attribution:'current'},freshness:{state:'current',observed_at:new Date().toISOString()},accounts:[{account_ref:'fixture-account',runtime_ref:'fixture-runtime',profile_state:'active',provider_snapshot:{state:'current',observed_at:new Date().toISOString(),buckets:[{limit_id:'codex',window:'primary',remaining_percent:37},{limit_id:'codex',window:'weekly',remaining_percent:72}],reset_credits:{available_count:0,credits:[]}}}],history:{buckets:[{attribution_state:'local_thread_counter_delta',model:'large-model',project:'Alpha',total_tokens:1000,end_at:new Date().toISOString()},{attribution_state:'local_thread_counter_delta',model:'small-model',project:'Beta',total_tokens:250,end_at:new Date().toISOString()}]}};
const card=id=>fixture.cards.find(c=>c.id===id),streams=new Set(),unexpected=[],requests=[];
let browser,nextGate=null,activeSnapshots=0,maxActiveSnapshots=0,snapshotReads=0,connections=0,startupGap=true,navigations=0;
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(predicate,label){const deadline=Date.now()+10000;while(!predicate()){if(Date.now()>deadline)throw Error('Timed out: '+label);await pause(20);}}
function emit(){for(const res of streams)res.write('data: '+JSON.stringify({instance_id:fixture.instance_id,version:fixture.version})+'\n\n');}
function holdNext(){let release;const wait=new Promise(resolve=>release=resolve),gate={wait,release,started:false};assert.equal(nextGate,null);nextGate=gate;return gate;}
const types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.png':'image/png','.svg':'image/svg+xml','.webmanifest':'application/manifest+json'};
const server=http.createServer(async(req,res)=>{
 const pathname=new URL(req.url,'http://127.0.0.1').pathname;
 const json=(value,status=200)=>{res.writeHead(status,{'Content-Type':'application/json','Cache-Control':'no-store'});res.end(JSON.stringify(value));};
 if(req.method!=='GET'){unexpected.push(req.method+' '+pathname);return json({error:'Mutation forbidden in live-update fixture'},409);}
 if(pathname==='/api/snapshot'){
  snapshotReads++;activeSnapshots++;maxActiveSnapshots=Math.max(maxActiveSnapshots,activeSnapshots);
  res.once('close',()=>activeSnapshots--);
  const copy=JSON.parse(JSON.stringify(fixture)),gate=nextGate;nextGate=null;
  requests.push({version:copy.version,instance:copy.instance_id});
  if(gate){gate.started=true;await gate.wait;}
  return json(copy);
 }
 if(pathname==='/api/machines')return json({enabled:false,machines:[]});
 if(pathname==='/api/usage')return json(usageFixture);
 if(pathname==='/api/events'){
  connections++;streams.add(res);req.on('close',()=>streams.delete(res));
  // An update between initial snapshot and subscribing must be recovered on open.
  if(startupGap){startupGap=false;fixture.version++;card('task:keep').outcome='Änderung im Verbindungsaufbau';}
  res.writeHead(200,{'Content-Type':'text/event-stream','Cache-Control':'no-cache','Connection':'keep-alive'});
  res.write('retry: 150\n\n: connected\n\n');return;
 }
 if(pathname.startsWith('/api/')){unexpected.push(req.method+' '+pathname);return json({error:'Unknown fixture endpoint'},404);}
 const filename=pathname==='/'?'index.html':pathname.slice(1);
 if(!/^[a-zA-Z0-9_.-]+$/.test(filename)||!fs.existsSync(path.join(web,filename))){res.writeHead(404);return res.end();}
 res.writeHead(200,{'Content-Type':types[path.extname(filename)]||'application/octet-stream','Cache-Control':'no-store'});res.end(fs.readFileSync(path.join(web,filename)));
});
(async()=>{
 await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(port,'127.0.0.1',resolve);});
 browser=await chromium.launch({headless:true,...(process.env.CUNTROL_CHROME?{executablePath:process.env.CUNTROL_CHROME}:{})});
 const page=await browser.newPage({viewport:{width:1440,height:1040},serviceWorkers:'block'}),errors=[];
 page.setDefaultTimeout(10000);page.on('pageerror',error=>errors.push(error.message));page.on('domcontentloaded',()=>navigations++);
 const settled=()=>page.waitForFunction(()=>!refreshPromise);
 const applied=async()=>{await page.waitForFunction(expected=>data.version===expected.version&&data.instance_id===expected.instance,{version:fixture.version,instance:fixture.instance_id});await settled();};
 const publish=async()=>{fixture.version++;emit();await applied();};
 const renderedIds=()=>page.locator('.graph-node.task').evaluateAll(nodes=>nodes.map(n=>n.dataset.node.replace(/^card:/,'')).sort());
 const expectGraph=async ids=>assert.deepEqual(await renderedIds(),[...ids].sort(),'Graph retained a removed/archived task or lost an active task');
 // Archived decisions wait in the closed "Für später" section of "Für mich": not visible.
 const expectList=async ids=>assert.deepEqual(await page.locator('#board .card .card-foot .card-actions .open[data-id]').evaluateAll(buttons=>buttons.filter(b=>!b.closest('details:not([open])')).map(b=>b.dataset.id).sort()),[...ids].sort(),'Card list differs from the active scope/archive');
 const navigate=async name=>{if(['archived','projects'].includes(name)&&!await page.locator('#more-nav').evaluate(el=>el.open))await page.locator('#more-nav summary').click();await page.locator(`[data-view="${name}"]`).click();};
 const openGraph=async id=>{await page.locator(`.graph-node[data-node="card:${id}"]`).press('Enter');assert.equal(await page.locator('#detail').evaluate(d=>d.open),true);};
 const openList=async id=>{await page.locator(`#board .card .card-foot .card-actions .open[data-id="${id}"]`).click();assert.equal(await page.locator('#detail').evaluate(d=>d.open),true);};
 const camera=()=>page.locator('.graph-layer').getAttribute('transform');
 const expectClosedDraft=async(id,draft)=>{
  assert.equal(await page.locator('#detail').evaluate(d=>d.open),false,'Removed/externally archived card left its detail open');
  assert.equal(await page.evaluate(id=>sessionStorage.getItem('draft:'+id),id),draft,'External update discarded an unsent draft');
  assert.equal(await page.locator('#board').evaluate(board=>document.activeElement===board),true,'Closing an obsolete card lost keyboard focus');
 };
 await page.goto(`http://127.0.0.1:${server.address().port}/?view=graph&scope=all`);
 await page.waitForFunction(()=>data.cards.find(c=>c.id==='task:keep')?.outcome==='Änderung im Verbindungsaufbau');await settled();
 assert.ok(snapshotReads>=2,'SSE startup did not close the snapshot/subscription race');
 await expectGraph(['task:archive','task:delete','task:keep','task:private']);
 assert.equal(await page.locator('#nav-count').innerText(),'2');
 await page.locator('#usage-panel:not([hidden])').waitFor();await page.locator('#usage-details>summary').click();
 assert.deepEqual(await page.locator('.usage-bucket .usage-bar-fill').evaluateAll(rects=>rects.map(rect=>rect.getAttribute('width'))),['37.00','72.00'],'Quota bars lost their numeric widths');
 assert.deepEqual(await page.locator('.usage-bar-fill').first().evaluate(rect=>({rx:rect.getAttribute('rx'),y:rect.getAttribute('y'),height:rect.getAttribute('height'),shape:getComputedStyle(rect).shapeRendering})),{rx:null,y:'1',height:'5',shape:'crispedges'},'Usage fill still relies on distorted rounded SVG caps');
 const modelChart=page.locator('.usage-chart').filter({has:page.getByRole('heading',{name:'Nach Modell'})});
 assert.deepEqual(await modelChart.locator('.usage-bar-fill').evaluateAll(rects=>rects.map(rect=>rect.getAttribute('width'))),['100.00','25.00'],'Model bars rendered as equal full-width fills');
 assert.equal(await page.locator('#usage-panel meter,.usage-bar-track [style]').count(),0,'Usage bars still depend on native meters or inline widths');

 // Snapshot redraws preserve the spinner phase and highlight only changed prose.
 await navigate('kanban');const keepCard=page.locator('[data-card-id="task:keep"]');
 assert.equal(await keepCard.locator('.card-update-highlight').count(),0,'Initial render highlighted a card');
 Object.assign(card('task:keep'),{revision:'keep-telemetry-only',verified_at:new Date().toISOString()});await publish();
 assert.equal(await keepCard.locator('.card-update-highlight').count(),0,'Timestamp-only update highlighted content');
 Object.assign(card('task:keep'),{revision:'keep-outcome-update',outcome:'Nur dieser Ergebnisabsatz wurde aktualisiert'});await publish();
 assert.equal(await keepCard.locator('.summary.card-update-highlight').count(),1,'Changed outcome paragraph was not highlighted');
 assert.equal(await keepCard.locator('.waiting.card-update-highlight,.next.card-update-highlight,.card-results-preview.card-update-highlight').count(),0,'Unchanged card blocks were highlighted');
 assert.equal(await keepCard.evaluate(element=>element.classList.contains('card-update-highlight')||getComputedStyle(element).animationName==='signal'),false,'Whole card flashed after a paragraph update');
 assert.equal(await keepCard.locator('.summary').evaluate(element=>getComputedStyle(element).animationName),'card-block-update');
 assert.ok(parseFloat(await keepCard.locator('.working-spinner').evaluate(element=>getComputedStyle(element).animationDelay))<0,'Redraw restarted the working spinner at zero');
 await openList('task:keep');Object.assign(card('task:keep'),{revision:'keep-waiting-update',waiting_on:'Nur dieser Warteabsatz wurde aktualisiert'});await publish();
 assert.equal(await page.locator('#detail-body [data-detail-block="waiting"] p.card-update-highlight').count(),1,'Changed detail paragraph was not highlighted');
 assert.equal(await page.locator('#detail-body [data-detail-block="summary"] .card-update-highlight,#detail-body [data-detail-block="next"] .card-update-highlight').count(),0,'Unchanged detail paragraphs were highlighted');
 await page.locator('#close-detail').click();await navigate('mindmap');

 // Open details update over real SSE without replacing the composer or graph camera.
 await page.locator('#search').fill('Karte');await page.locator('[data-graph="in"]').click();
 const initialCamera=await camera(),initialURL=page.url();await openGraph('task:keep');
 const draft='Noch ungesendeter Entwurf bleibt exakt erhalten.';await page.locator('#reply').fill(draft);
 await page.locator('#reply').evaluate(reply=>{reply.focus();reply.setSelectionRange(6,22,'backward');window.__liveReply=reply;});
 Object.assign(card('task:keep'),{revision:'keep-r2',status:'Waiting',outcome:'Automatisch aktualisiertes Ergebnis',next:'Automatisch aktualisierter Schritt',waiting_on:'Automatisch aktualisierte Wartefrage',replies:[{id:'synthetic-reply',revision:'keep-r2',state:'delivered',body:'Automatisch aktualisierte Chat-Antwort',receipt:'Synthetic receipt',at:Date.now()/1000}]});
 await publish();
 for(const text of ['Automatisch aktualisiertes Ergebnis','Automatisch aktualisierter Schritt','Automatisch aktualisierte Wartefrage','Automatisch aktualisierte Chat-Antwort'])assert.ok((await page.locator('#detail-body').innerText()).includes(text));
 assert.ok((await page.locator('#detail-status').innerText()).includes('Wartet'));
 assert.deepEqual(await page.locator('#reply').evaluate(reply=>({same:reply===window.__liveReply,value:reply.value,focused:reply===document.activeElement,start:reply.selectionStart,end:reply.selectionEnd,direction:reply.selectionDirection})),{same:true,value:draft,focused:true,start:6,end:22,direction:'backward'});
 assert.equal(await page.locator('#detail-update').isVisible(),true);assert.equal(await camera(),initialCamera);assert.equal(page.url(),initialURL);assert.equal(await page.locator('#search').inputValue(),'Karte');
 await page.locator('#close-detail').click();

 // A slow response cannot run alongside a newer fetch or overwrite the final event.
 await settled();const gate=holdNext();card('task:keep').outcome='Zwischenstand aus langsamer Antwort';fixture.version++;emit();await until(()=>gate.started,'held snapshot request');
 const oldVersion=fixture.version;card('task:keep').outcome='Neuester Stand nach mehreren Events';fixture.version++;emit();fixture.version++;emit();
 await page.waitForFunction(()=>refreshQueued);assert.equal(activeSnapshots,1,'Events launched overlapping snapshots');gate.release();await applied();
 assert.equal(maxActiveSnapshots,1,'Snapshot requests were not serialized');assert.ok(requests.some(r=>r.version===oldVersion));
 assert.equal(await page.evaluate(()=>data.cards.find(c=>c.id==='task:keep').outcome),'Neuester Stand nach mehreren Events');assert.equal(await camera(),initialCamera);
 // A stale same-instance version is rejected even when an endpoint serves it later.
 const newest=JSON.parse(JSON.stringify(fixture)),beforeOldRead=snapshotReads;fixture.version-=2;card('task:keep').outcome='Veraltete verspätete Antwort';emit();
 await until(()=>snapshotReads>beforeOldRead,'stale snapshot request');await settled();
 assert.equal(await page.evaluate(()=>data.version),newest.version);assert.equal(await page.evaluate(()=>data.cards.find(c=>c.id==='task:keep').outcome),newest.cards.find(c=>c.id==='task:keep').outcome);
 Object.assign(fixture,newest);

 // A server restart can reuse the number while its distinct instance changes the data.
 fixture.instance_id='synthetic-instance-two';card('task:keep').outcome='Neuer Server bei identischer Versionsnummer';emit();await applied();
 assert.equal(await page.evaluate(()=>data.cards.find(c=>c.id==='task:keep').outcome),'Neuer Server bei identischer Versionsnummer');
 // Real EventSource reconnects recover updates missed while there was no connection.
 const previousConnections=connections;card('task:keep').outcome='Während Verbindungsunterbrechung geändert';fixture.version++;
 for(const res of [...streams])res.end();await until(()=>connections>previousConnections,'EventSource reconnect');await applied();
 assert.equal(await page.evaluate(()=>data.cards.find(c=>c.id==='task:keep').outcome),'Während Verbindungsunterbrechung geändert');
 assert.equal(await page.locator('#connection').getAttribute('aria-label'),'Verbunden');
 for(const event of ['focus','online','pageshow','visibilitychange']){
  card('task:keep').outcome='Stiller Abgleich durch '+event;fixture.version++;
  await page.evaluate(event=>(event==='visibilitychange'?document:window).dispatchEvent(new Event(event)),event);await applied();
  assert.equal(await page.evaluate(()=>data.cards.find(c=>c.id==='task:keep').outcome),'Stiller Abgleich durch '+event);
 }
 fixture.source_error='Synthetische Quelle vorübergehend unvollständig';await publish();assert.equal(await page.locator('#source-error').innerText(),fixture.source_error);
 fixture.source_error=null;await publish();assert.equal(await page.locator('#source-error').isVisible(),false);

 // Archiving elsewhere removes the active node and badge, safely closing its draft.
 await openGraph('task:archive');const archiveDraft='Entwurf zur extern archivierten Karte',archiveCamera=await camera();await page.locator('#reply').fill(archiveDraft);
 Object.assign(card('task:archive'),{archived:true,archived_at:new Date().toISOString()});await publish();await expectClosedDraft('task:archive',archiveDraft);
 await expectGraph(['task:delete','task:keep','task:private']);assert.equal(await camera(),archiveCamera);assert.equal(await page.locator('#search').inputValue(),'Karte');assert.equal(page.url(),initialURL);
 assert.equal(await page.locator('#nav-count').innerText(),'1');assert.equal(await page.locator('#scope-all .scope-count').innerText(),'1');assert.ok((await page.locator('#result-count').innerText()).startsWith('3 Meldungen'));
 await navigate('inbox');await expectList(['task:delete']);
 await navigate('kanban');await expectList(['task:delete','task:keep','task:private']);
 await navigate('archived');await expectList(['task:archive','task:already-archived']);assert.equal(await page.locator('#metrics').isVisible(),false);
 await openList('task:archive');assert.equal(await page.locator('#reply').inputValue(),archiveDraft);
 Object.assign(card('task:archive'),{archived:false,archived_at:null});await publish();await expectClosedDraft('task:archive',archiveDraft);
 await expectList(['task:already-archived']);assert.equal(new URL(page.url()).searchParams.get('view'),'archived');assert.equal(await page.locator('#nav-count').innerText(),'2');
 await navigate('inbox');await expectList(['task:archive','task:delete']);

 // Source deletion while open leaves a stored draft, removes counts and the last hub.
 await navigate('mindmap');await openGraph('task:delete');const deleteDraft='Entwurf zur entfernten Karte',deleteCamera=await camera();await page.locator('#reply').fill(deleteDraft);
 fixture.cards=fixture.cards.filter(c=>c.id!=='task:delete'&&c.id!=='task:private');await publish();await expectClosedDraft('task:delete',deleteDraft);
 await expectGraph(['task:archive','task:keep']);assert.equal(await page.locator('.graph-node.project[data-project="Beta"]').count(),0);assert.equal(await page.locator('#project-filter option[value="Beta"]').count(),0);
 assert.equal(await page.locator('#nav-count').innerText(),'1');assert.equal(await camera(),deleteCamera);
 await navigate('kanban');await expectList(['task:archive','task:keep']);await navigate('projects');assert.deepEqual(await page.locator('.project-row').evaluateAll(rows=>rows.map(r=>r.dataset.project)),['Alpha']);

 assert.equal(navigations,1,'Data updates reloaded the document');

 // A new frontend waits for an open draft, then safely reloads once when idle.
 await navigate('mindmap');await page.locator('#project-filter').selectOption('Alpha');await page.locator('[data-status-filter="waiting"]').click();
 await page.locator('[data-graph="in"]').click();await openGraph('task:keep');
 const assetURL=page.url(),assetDraft='Entwurf bleibt auch beim automatischen UI-Update erhalten';await page.locator('#reply').fill(assetDraft);
 fixture.frontend_version='synthetic-assets-two';await publish();
 await page.waitForFunction(()=>pendingFrontendVersion==='synthetic-assets-two');await page.waitForTimeout(1250);
 assert.equal(navigations,1,'Frontend update reloaded while a draft dialog was open');assert.equal(await page.locator('#detail').evaluate(d=>d.open),true);assert.equal(await page.locator('#reply').inputValue(),assetDraft);
 await page.locator('#close-detail').click();const assetCamera=await camera();await until(()=>navigations===2,'idle automatic frontend reload');await applied();
 await page.locator('.graph-node.task').waitFor();assert.equal(page.url(),assetURL);assert.equal(await page.locator('#search').inputValue(),'Karte');assert.equal(await page.locator('#project-filter').inputValue(),'Alpha');
 assert.equal(await page.locator('#scope-all').getAttribute('aria-pressed'),'true');assert.equal(await page.locator('[data-status-filter="waiting"]').getAttribute('aria-pressed'),'true');assert.equal(await camera(),assetCamera);await expectGraph(['task:keep']);
 assert.equal(await page.evaluate(()=>sessionStorage.getItem('draft:task:keep')),assetDraft);await openGraph('task:keep');assert.equal(await page.locator('#reply').inputValue(),assetDraft);await page.locator('#close-detail').click();
 await page.waitForTimeout(1250);assert.equal(navigations,2,'One asset version caused repeated document reloads');
 assert.deepEqual(unexpected,[],'Automatic updates issued a mutation or unrelated API request');assert.deepEqual(errors,[],'Browser JavaScript errors');
 console.log(JSON.stringify({passed:true,checks:['real SSE startup/reconnect resync','browser-independent SVG usage bar widths','paragraph-only update highlight without spinner restart','serialized snapshots and stale version rejection','same-version new instance applies','focus/online/pageshow/visibility source resync','open detail source/replies update with draft and camera preserved','external archive/restore/delete closes detail and saves draft','list/graph/project/badges and scoped archive update','data updates without document reload or POST','automatic asset reload defers for open draft and preserves scope/status/search/project/camera'],connections,snapshotReads,maxActiveSnapshots,pageErrors:errors}));
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{nextGate?.release();await browser?.close();for(const res of streams)res.end();server.closeAllConnections();await new Promise(resolve=>server.close(resolve));});
