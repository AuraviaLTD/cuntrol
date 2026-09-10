// Synthetic runtime snapshots and native request receipts only; no Codex connection.
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const fs=require('node:fs'),path=require('node:path'),http=require('node:http');
const root=path.resolve(__dirname,'..'),web=path.join(root,'cuntrol/web');
const now=new Date().toISOString();
const runtime=(state,fields={})=>({state,stale:false,content_scope:'card',active_for_card:state==='active',observed_at:now,last_activity_at:now,turn_id:'synthetic-turn',turn_status:state==='active'?'inProgress':'completed',activity:{kind:'commentary',text:'Synthetische aktuelle Aktivität'},plan:[],requests:[],owner_requests:[],result:null,error:null,...fields});
const make=(id,codex,fields={})=>({id,title:'Laufzeit '+id,project:'Runtime fixture',revision:'revision-'+id,thread_id:'owner-'+id,kind:'Execution',status:'In Progress',visibility:'team',needs_owner:false,unread:false,urgency:'normal',due_at:null,archived:false,archived_at:null,outcome:'Veröffentlichter Projektstand bleibt erhalten.',next:'Veröffentlichter nächster Schritt',waiting_on:'',verified_at:now,source:'Synthetic runtime fixture',evidence:'Synthetic evidence',changes:[],replies:[],actions:[],action_results:[],attachments:[],choices:[],depends_on:[],codex,...fields});
const inputRequest={id:'native-input-one',revision:'a'.repeat(64),request_scope:'card',kind:'user_input',title:'Synthetische native Rückfrage',details:'Es wird nur die lokale Fixture beantwortet.',questions:[{id:'route',header:'Route',question:'Welcher synthetische Weg soll geprüft werden?',isSecret:false,options:[{label:'Synthetischer Weg A',description:'Erste Testoption'},{label:'Synthetischer Weg B',description:'Zweite Testoption'}]}],choices:[],can_respond:true};
const approvalRequest={id:'native-approval-one',revision:'b'.repeat(64),request_scope:'card',kind:'command_approval',title:'Synthetische native Freigabe',details:'printf synthetic-command — kein echter Aufruf',questions:[],choices:[{value:'accept',label:'Einmal erlauben'},{value:'decline',label:'Ablehnen'}],can_respond:true};
const shared=runtime('active',{activity:{kind:'tool',text:'Synthetische Browserprüfung läuft'},plan:[{step:'Fixture vorbereiten',status:'completed'},{step:'Laufzeitanzeige prüfen',status:'in_progress'},{step:'Ergebnis prüfen',status:'pending'}]});
const sharedOwner={...structuredClone(shared),content_scope:'owner',active_for_card:false};
const fixture={cards:[
 make('active',shared,{thread_id:'shared-owner',status:'BLOCKER',needs_owner:true,attention_group:'shared-active-blocker'}),
 make('active-sibling',sharedOwner,{thread_id:'shared-owner',status:'BLOCKER',needs_owner:true,attention_group:'shared-active-blocker'}),
 make('owner-group-a',structuredClone(sharedOwner),{thread_id:'owner-group-only',status:'BLOCKER',needs_owner:true,attention_group:'owner-only-active-blocker'}),
 make('owner-group-b',structuredClone(sharedOwner),{thread_id:'owner-group-only',status:'BLOCKER',needs_owner:true,attention_group:'owner-only-active-blocker'}),
 make('project-runtime',structuredClone(shared),{thread_id:'shared-owner',kind:'Project'}),
 make('waiting-input',runtime('waiting_input',{requests:[inputRequest]})),
 make('waiting-approval',runtime('waiting_approval',{requests:[approvalRequest]})),
 make('idle',runtime('idle')),
 make('failed',runtime('failed',{error:{message:'Synthetischer Laufzeitfehler',will_retry:false}})),
 make('interrupted',runtime('interrupted')),
 make('unknown',runtime('unknown'),{status:'To-Do'}),
 make('stale',runtime('active',{stale:true,observed_at:'2026-01-01T00:00:00Z'}),{status:'To-Do'}),
 make('result',runtime('idle',{result:{text:'Synthetisches bestätigtes Laufzeitergebnis',files:[]}})),
 make('published-waiting',runtime('idle'),{status:'Waiting',waiting_on:'Veröffentlichte Abhängigkeit'}),
 make('unrelated',runtime('idle'),{project:'Anderes Projekt',status:'To-Do'})
],version:995001,instance_id:'synthetic-runtime-instance',frontend_version:'synthetic-runtime-assets',local_action:null,source_error:null,title:'Synthetic runtime checks',demo:true,csrf:'synthetic-runtime-csrf',delivery_enabled:false,pairing_enabled:false};
const item=id=>fixture.cards.find(card=>card.id===id),streams=new Set(),unexpected=[],posts=[];
let browser,snapshotReads=0,nativeGate=null,releaseNative=null;
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(predicate,label){const deadline=Date.now()+10000;while(!predicate()){if(Date.now()>deadline)throw Error('Timed out: '+label);await pause(20);}}
const emit=()=>{for(const response of streams)response.write('data: '+JSON.stringify({instance_id:fixture.instance_id,version:fixture.version})+'\n\n');};
const types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.png':'image/png','.svg':'image/svg+xml','.webmanifest':'application/manifest+json'};
const server=http.createServer(async(request,response)=>{
 const pathname=new URL(request.url,'http://127.0.0.1').pathname;
 const json=(value,status=200)=>{response.writeHead(status,{'Content-Type':'application/json','Cache-Control':'no-store'});response.end(JSON.stringify(value));};
 if(request.method==='POST'&&pathname==='/api/codex-request'){
  let text='';for await(const chunk of request)text+=chunk;
  const body=JSON.parse(text);posts.push({body,csrf:request.headers['x-cuntrol-csrf']});
  if(nativeGate){const gate=nativeGate;nativeGate=null;gate.started=true;await gate.wait;}
  return json({ok:true,id:body.id,state:'delivered',message:'Von Codex angenommen. Die Aufgabe ist damit noch nicht abgeschlossen.'});
 }
 if(request.method!=='GET'){unexpected.push(request.method+' '+pathname);return json({error:'Unexpected mutation in synthetic runtime test'},409);}
 if(pathname==='/api/snapshot'){snapshotReads++;return json(fixture);}
 if(pathname==='/api/machines')return json({enabled:false,machines:[]});
 if(pathname==='/api/usage')return json({enabled:false,accounts:[],errors:[]});
 if(pathname==='/api/events'){
  streams.add(response);request.on('close',()=>streams.delete(response));
  response.writeHead(200,{'Content-Type':'text/event-stream','Cache-Control':'no-cache','Connection':'keep-alive'});response.write('retry: 60000\n\n: synthetic runtime connected\n\n');return;
 }
 if(pathname.startsWith('/api/')){unexpected.push(request.method+' '+pathname);return json({error:'Unknown synthetic endpoint'},404);}
 const filename=pathname==='/'?'index.html':pathname.slice(1);
 if(!/^[a-zA-Z0-9_.-]+$/.test(filename)||!fs.existsSync(path.join(web,filename))){response.writeHead(404);return response.end();}
 response.writeHead(200,{'Content-Type':types[path.extname(filename)]||'application/octet-stream','Cache-Control':'no-store'});response.end(fs.readFileSync(path.join(web,filename)));
});
(async()=>{
 await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(Number(process.env.CUNTROL_TEST_PORT||0),'127.0.0.1',resolve);});
 const executablePath=process.env.CUNTROL_CHROME;
 browser=await chromium.launch({headless:true,...(executablePath?{executablePath}:{})});
 const page=await browser.newPage({viewport:{width:1440,height:1040},serviceWorkers:'block',reducedMotion:'reduce'}),errors=[];
 page.setDefaultTimeout(10000);page.on('pageerror',error=>errors.push(error.message));
 const url=`http://127.0.0.1:${server.address().port}/`;
 const applied=async()=>{await page.waitForFunction(version=>data.version===version,fixture.version);await page.waitForFunction(()=>!refreshPromise);};
 const publish=async()=>{fixture.version++;emit();await applied();};
 const graph=id=>page.locator(`.graph-node[data-node="card:${id}"]`);
 const card=id=>page.locator('#board .card').filter({has:page.locator(`.card-actions .open[data-id="${id}"]`)});
 const open=async id=>{await graph(id).press('Enter');await page.locator('#detail').waitFor({state:'visible'});};
 const close=()=>page.locator('#close-detail').click();
 const hasText=async(locator,text)=>assert.ok((await locator.innerText()).includes(text),'Missing visible text: '+text);
 const transforms=locators=>Promise.all(locators.map(locator=>locator.evaluate(element=>getComputedStyle(element).transform)));
 const unchangedPublished=async()=>assert.deepEqual(await page.evaluate(()=>data.cards.map(card=>[card.id,card.status,card.outcome])),fixture.cards.map(card=>[card.id,card.status,card.outcome]),'Runtime inferred or overwrote a published project status/result');
 await page.goto(url+'?view=graph&motion=on');await applied();await graph('active').waitFor();

 // Actual runtime activity is independent of a published In Progress/Waiting status.
 const activeIds=['active','active-sibling','owner-group-a','owner-group-b'],inactiveIds=['waiting-input','waiting-approval','idle','failed','interrupted','unknown','stale','result','published-waiting','unrelated'];
 const project=page.locator('.graph-node[data-node="project:Runtime fixture"]');
 for(const node of [...activeIds.map(graph),project])assert.equal(await node.locator('.working-spinner').count(),1,'Fresh active runtime lacks its spinner');
 for(const id of inactiveIds)assert.equal(await graph(id).locator('.working-spinner').count(),0,id+' incorrectly animates from its published status');
 for(const [id,symbol] of [['waiting-input','question'],['waiting-approval','action'],['published-waiting','waiting'],['result','result'],['idle','task']]){
  assert.equal(await graph(id).getAttribute('data-symbol'),symbol,'Wrong graph meaning for '+id);
  assert.equal(await graph(id).locator('.graph-node-symbol').count(),1,'Graph meaning has no visible symbol for '+id);
 }
 for(const id of activeIds){assert.equal(await graph(id).getAttribute('data-symbol'),'task',id+' retains a blocker symbol while its shared work is active');assert.equal(await graph(id).evaluate(node=>node.classList.contains('blocked')),false,id+' remains visually blocked while work is active');}
 assert.equal(await project.getAttribute('data-symbol'),'project');assert.equal(await project.locator('.graph-node-symbol').count(),1);
 for(const node of [...activeIds.map(graph),project]){
  const geometry=await node.evaluate(node=>{
   const surface=node.querySelector('.node-surface'),spinner=node.querySelector('.working-spinner');
   const center=element=>{const box=element.getBBox();return new DOMPoint(box.x+box.width/2,box.y+box.height/2).matrixTransform(element.getScreenCTM());};
   const a=center(surface),b=center(spinner);return {offset:Math.hypot(a.x-b.x,a.y-b.y),radius:Number(spinner.getAttribute('r')),nodeRadius:Number(surface.getAttribute('r'))};
  });
  assert.ok(geometry.offset<.3&&geometry.radius>geometry.nodeRadius,'Runtime spinner ring is not centered around its graph node: '+JSON.stringify(geometry));
 }
 const graphSpinners=[...activeIds.map(id=>graph(id).locator('.working-spinner')),project.locator('.working-spinner')];
 const before=await transforms(graphSpinners);await page.waitForTimeout(180);const after=await transforms(graphSpinners);
 assert.ok(before.every((transform,index)=>transform!==after[index]),'Explicit motion=on does not visibly rotate all runtime rings');
 await unchangedPublished();
 fs.mkdirSync(path.join(root,'output'),{recursive:true});await page.screenshot({path:path.join(root,'output/runtime-graph-dark.png'),fullPage:true});

 await page.locator('[data-view="kanban"]').click();
 for(const id of activeIds)assert.equal(await card(id).locator('.working-spinner').count(),1);
 for(const id of inactiveIds)assert.equal(await card(id).locator('.working-spinner').count(),0,'Card spinner ignores runtime: '+id);
 for(const id of [...activeIds,...inactiveIds])assert.equal(await card(id).locator('.codex-status').getAttribute('data-codex-state'),id==='stale'?'stale':item(id).codex.state,'Card omits its actual runtime state: '+id);
 for(const id of activeIds){await hasText(card(id),'In Arbeit');assert.equal(await card(id).evaluate(element=>element.classList.contains('needs')),false,id+' remains an attention card while shared work is active');}
 await hasText(card('idle'),'In Arbeit');await hasText(card('unrelated'),'Als Nächstes');
 const cardSpinners=activeIds.map(id=>card(id).locator('.working-spinner')),cardBefore=await transforms(cardSpinners);await page.waitForTimeout(180);
 const cardAfter=await transforms(cardSpinners);assert.ok(cardBefore.every((transform,index)=>transform!==cardAfter[index]),'Active card spinners remain stationary');
 await page.locator('[data-view="inbox"]').click();
 for(const id of activeIds)assert.equal(await card(id).count(),0,'Für mich retains a blocker while its shared task is actively working: '+id);
 for(const id of ['waiting-input','waiting-approval'])assert.equal(await card(id).isVisible(),true,'Für mich omits an actual owner request: '+id);

 await page.locator('[data-view="mindmap"]').click();await page.locator('[data-graph="in"]').click();
 const camera=await page.locator('.graph-layer').getAttribute('transform');await open('active');
 assert.equal(await page.locator('#detail .codex-runtime').isVisible(),true);await hasText(page.locator('.codex-plan'),'Laufzeitanzeige prüfen');await hasText(page.locator('.codex-activity'),'Synthetische Browserprüfung läuft');
 assert.equal(await page.locator('#detail-status .working-spinner').count(),1);
 const replyDraft='Der Hauptentwurf bleibt unverändert.',reply=page.locator('#reply');await reply.fill(replyDraft);
 await reply.evaluate(element=>{element.focus();element.setSelectionRange(4,17,'backward');window.__runtimeReply=element;});
 for(const id of ['active','active-sibling','owner-group-a','owner-group-b','project-runtime'])item(id).codex=runtime('idle',{activity:{kind:'message',text:'Synthetische Aktivität ist beendet'},result:{text:'Synthetisches Ergebnis nach aktiver Arbeit',files:[]}});
 await publish();
 await hasText(page.locator('.codex-result'),'Synthetisches Ergebnis nach aktiver Arbeit');
 assert.equal(await page.locator('#detail-status .working-spinner').count(),0,'Stopped runtime keeps spinning in open detail');
 assert.deepEqual(await reply.evaluate(element=>({same:element===window.__runtimeReply,value:element.value,focused:element===document.activeElement,start:element.selectionStart,end:element.selectionEnd,direction:element.selectionDirection})),{same:true,value:replyDraft,focused:true,start:4,end:17,direction:'backward'});
 assert.equal(await page.locator('.graph-layer').getAttribute('transform'),camera);await unchangedPublished();await close();
 for(const node of [...activeIds.map(graph),project])assert.equal(await node.locator('.working-spinner').count(),0,'Shared-owner sibling did not follow runtime state');
 await open('failed');await hasText(page.locator('.codex-error'),'Synthetischer Laufzeitfehler');await close();

 // Refreshing other runtime sections must preserve a native answer and the main draft.
 await page.locator('#theme').click();await open('waiting-input');
 const request=page.locator('.codex-request[data-request-id="native-input-one"]'),answer=request.locator('textarea[data-question-id="route"]');
 await hasText(request,inputRequest.questions[0].question);
 const mainDraft='Ungesendeter Hauptentwurf neben der nativen Rückfrage',nativeDraft='Synthetischer eigener Weg bleibt als Entwurf erhalten.';
 await reply.fill(mainDraft);await answer.fill(nativeDraft);
 await answer.evaluate(element=>{element.focus();element.setSelectionRange(5,21,'backward');window.__runtimeNative=element;});
 item('waiting-input').codex.activity={kind:'tool',text:'Aktualisierte Aktivität während der Antwort'};
 item('waiting-input').codex.plan=[{step:'Weiterhin auf native Eingabe warten',status:'pending'}];await publish();
 assert.deepEqual(await answer.evaluate(element=>({value:element.value,focused:element===document.activeElement,start:element.selectionStart,end:element.selectionEnd,direction:element.selectionDirection})),{value:nativeDraft,focused:true,start:5,end:21,direction:'backward'},'Runtime update discarded or disturbed the native answer');
 assert.equal(await reply.inputValue(),mainDraft);await hasText(page.locator('.codex-activity'),'Aktualisierte Aktivität während der Antwort');
 await reply.evaluate(element=>{element.focus();element.setSelectionRange(3,15);window.__nativeMainReply=element;});
 item('waiting-input').codex.activity={kind:'tool',text:'Noch ein synthetischer Aktivitätsstand'};await publish();
 assert.deepEqual(await reply.evaluate(element=>({same:element===window.__nativeMainReply,value:element.value,focused:element===document.activeElement,start:element.selectionStart,end:element.selectionEnd})),{same:true,value:mainDraft,focused:true,start:3,end:15});
 assert.equal(await answer.inputValue(),nativeDraft);assert.equal(posts.length,0,'A live refresh submitted an unsent native answer');
 await page.setViewportSize({width:375,height:812});await answer.scrollIntoViewIfNeeded();
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,'Native request causes mobile document overflow');
 assert.equal(await page.locator('#detail').evaluate(dialog=>dialog.scrollWidth>dialog.clientWidth+1),false,'Native request causes horizontal detail overflow');
 await page.locator('#detail').screenshot({path:path.join(root,'output/runtime-request-mobile-light.png')});
 await page.setViewportSize({width:1440,height:1040});

 // Receipt confirms only acceptance; no automatic completion or repeated submission.
 const gate={started:false};gate.wait=new Promise(resolve=>{gate.release=resolve;releaseNative=resolve;});nativeGate=gate;
 await request.locator('[type="submit"]').click();await until(()=>gate.started,'held synthetic native answer');
 assert.equal(await request.locator('[type="submit"]').isDisabled(),true,'Native answer can be submitted twice while in flight');
 await request.evaluate(element=>(element.tagName==='FORM'?element:element.querySelector('form')).requestSubmit());
 await pause(80);assert.equal(posts.length,1,'Native answer sent twice');gate.release();
 await page.waitForFunction(()=>document.querySelector('.codex-request[data-request-id="native-input-one"]')?.textContent.includes('Von Codex angenommen'));
 assert.equal(posts[0].csrf,fixture.csrf);assert.deepEqual(Object.keys(posts[0].body).sort(),['answer','card','id','request_id','request_revision','revision']);
 const inputBody=posts[0].body;assert.ok(/^[0-9a-f-]{36}$/i.test(inputBody.id),'Native answer lacks an idempotency UUID');
 assert.deepEqual({...inputBody,id:'client-id'},{card:'waiting-input',revision:item('waiting-input').revision,id:'client-id',request_id:inputRequest.id,request_revision:inputRequest.revision,answer:{answers:{route:[nativeDraft]}}});
 assert.equal(await reply.inputValue(),mainDraft,'Native acceptance cleared the unrelated main draft');
 await hasText(request,'noch nicht abgeschlossen');assert.equal(await page.locator('#detail-status .badge').innerText(),'Projektstand: In Arbeit');assert.equal(await page.locator('.codex-result').count(),0,'Acceptance was presented as a completed runtime result');await unchangedPublished();
 item('waiting-input').codex=runtime('active',{activity:{kind:'tool',text:'Nach der angenommenen Antwort weiterarbeiten'}});await publish();
 assert.equal(await page.locator('.codex-request').count(),0,'Resolved native request remains actionable');assert.equal(await page.locator('#detail-status .working-spinner').count(),1);
 item('waiting-input').codex=runtime('idle',{result:{text:'Erst dieser Laufzeitstand enthält das abgeschlossene Ergebnis',files:[]}});await publish();
 await hasText(page.locator('.codex-result'),'Erst dieser Laufzeitstand enthält das abgeschlossene Ergebnis');assert.equal(await page.locator('#detail-status .working-spinner').count(),0);await unchangedPublished();await close();

 await open('waiting-approval');
 const approval=page.locator('.codex-request[data-request-id="native-approval-one"]');await hasText(approval,approvalRequest.details);
 await approval.getByRole('button',{name:'Ablehnen',exact:true}).click();await until(()=>posts.length===2,'synthetic approval response');
 await page.waitForFunction(()=>document.querySelector('.codex-request[data-request-id="native-approval-one"]')?.textContent.includes('Von Codex angenommen'));
 assert.deepEqual({...posts[1].body,id:'client-id'},{card:'waiting-approval',revision:item('waiting-approval').revision,id:'client-id',request_id:approvalRequest.id,request_revision:approvalRequest.revision,answer:{decision:'decline'}});
 assert.notEqual(posts[1].body.id,posts[0].body.id);assert.equal(posts[1].csrf,fixture.csrf);await unchangedPublished();await close();

 // A stale prompt remains readable but cannot submit an outdated native answer.
 item('waiting-input').codex=runtime('waiting_input',{stale:true,requests:[{...inputRequest,id:'stale-native-input',revision:'c'.repeat(64)}]});await publish();await open('waiting-input');
 const staleRequest=page.locator('.codex-request[data-request-id="stale-native-input"]');
 assert.equal(await staleRequest.locator('textarea').isDisabled(),true);assert.equal(await staleRequest.locator('[type="submit"]').isDisabled(),true);
 await staleRequest.evaluate(form=>form.requestSubmit());await pause(80);assert.equal(posts.length,2,'Stale native prompt sent an answer');assert.equal(await page.locator('#detail-status .working-spinner').count(),1,'A stale runtime erased the explicit published In Progress marker');await close();

 // A new browser context without a saved override follows system reduced motion.
 const reduced=await browser.newPage({viewport:{width:1100,height:850},serviceWorkers:'block',reducedMotion:'reduce'});
 reduced.on('pageerror',error=>errors.push(error.message));
 for(const id of ['active','active-sibling','project-runtime'])item(id).codex=structuredClone(shared);
 fixture.version++;await reduced.goto(url+'?view=graph');await reduced.locator('.graph-node[data-node="card:active"] .working-spinner').waitFor();
 assert.equal(await reduced.evaluate(()=>localStorage.getItem('cuntrol-work-motion')),null,'Reduced-motion test unexpectedly inherited a stored switch');
 const reducedSpinner=reduced.locator('.graph-node[data-node="card:active"] .working-spinner'),staticBefore=await reducedSpinner.evaluate(element=>getComputedStyle(element).transform);await reduced.waitForTimeout(180);
 assert.equal(await reducedSpinner.evaluate(element=>getComputedStyle(element).transform),staticBefore,'Automatic reduced motion still rotates a runtime spinner');await reduced.close();

 // One owner can work on several cards; only an exact card-to-turn binding attributes content.
 const ownerId='synthetic-stripe-order-mail-owner',boundTurn='synthetic-order-mail-turn';
 const attributedText='Synthetische bestätigte Rückmeldung zum gebundenen Order-und-Mail-Turn';
 const attributionRequest={...inputRequest,id:'attributed-order-mail-request',revision:'d'.repeat(64),title:'Rückfrage zum gebundenen Auftrag',details:'Diese Testfrage gehört zum Order-und-Mail-Turn.'};
 const ownerRequest={...attributionRequest,request_scope:'owner'};
 const boundContent=runtime('waiting_input',{turn_id:boundTurn,title:'Gemeinsame synthetische Codex-Aufgabe',activity:{kind:'commentary',text:attributedText},plan:[{step:'Gebundenen Order-und-Mail-Schritt prüfen',status:'completed'}],requests:[attributionRequest],result:{text:attributedText,files:[]}});
 const ownerContent={...structuredClone(boundContent),content_scope:'owner',active_for_card:false,requests:[],owner_requests:[ownerRequest],error:{message:'Fremder synthetischer Orderfehler',will_retry:false}};
 fixture.cards=[
  make('attribution:stripe',ownerContent,{thread_id:ownerId,project:'Attribution fixture',title:'Stripe ohne Turn-Zuordnung',outcome:'Veröffentlichte Stripe-Projektmeldung bleibt die maßgebliche Karteninformation.'}),
  make('attribution:order',structuredClone(boundContent),{thread_id:ownerId,project:'Attribution fixture',title:'Order mit exakter Turn-Zuordnung',outcome:'Veröffentlichte Order-Projektmeldung bleibt zuerst sichtbar.'}),
  make('attribution:mail',structuredClone(boundContent),{thread_id:ownerId,project:'Attribution fixture',title:'Mail mit derselben exakten Turn-Zuordnung',outcome:'Veröffentlichte Mail-Projektmeldung bleibt zuerst sichtbar.'})
 ];await publish();
 assert.equal(await page.locator('#nav-count').innerText(),'1','An unrelated owner question inflated the deduplicated inbox count');
 assert.equal(await page.locator('[data-status-filter="attention"] b').innerText(),'1');
 assert.equal(await page.locator('[data-status-filter="waiting"] b').innerText(),'2','Unbound owner state classified Stripe as a waiting card');
 assert.equal(await page.locator('[data-status-filter="working"] b').innerText(),'0');
 assert.equal(await graph('attribution:stripe').getAttribute('data-symbol'),'task','An owner-only request became Stripe’s card question symbol');
 const expectNeutralOwnerGraph=async verb=>{
  for(const [surface,text] of [['tooltip',await graph('attribution:stripe').locator(':scope > title').textContent()],['aria-label',await graph('attribution:stripe').getAttribute('aria-label')]]){
   assert.ok(text.includes('Gemeinsame synthetische Codex-Aufgabe '+verb),'Graph '+surface+' omits the neutral owner status');
   assert.equal(/Codex hat eine Rückfrage|Codex wartet auf Freigabe/.test(text),false,'Graph '+surface+' attributes an owner-only request to Stripe');
  }
 };
 await expectNeutralOwnerGraph('wartet');
 for(const id of ['attribution:order','attribution:mail'])assert.equal(await graph(id).getAttribute('data-symbol'),'question');
 for(const id of ['attribution:stripe','attribution:order','attribution:mail'])assert.equal(await graph(id).locator('.working-spinner').count(),0);
 await page.locator('[data-view="inbox"]').click();
 assert.equal(await card('attribution:stripe').count(),0,'Für mich contains a Stripe card only because its owner has another question');
 assert.equal(await card('attribution:order').count()+await card('attribution:mail').count(),1,'The exact-bound shared native question is missing or duplicated in Für mich');
 await page.locator('[data-view="kanban"]').click();
 assert.equal(await card('attribution:stripe').evaluate(element=>element.classList.contains('needs')),false);
 assert.equal(await card('attribution:stripe').locator('.codex-status').count(),1,'Unbound card lost its compact owner status');
 assert.equal(await card('attribution:stripe').locator('.working-spinner').count(),0);
 await page.locator('[data-view="mindmap"]').click();await open('attribution:stripe');
 const expectPrimaryPublished=async()=>{
  await hasText(page.locator('#detail .detail-summary'),item(await page.evaluate(()=>selected)).outcome);
  assert.equal(await page.evaluate(()=>Boolean(document.querySelector('#detail .detail-summary').compareDocumentPosition(document.querySelector('#detail .codex-runtime'))&Node.DOCUMENT_POSITION_FOLLOWING)),true,'Runtime content precedes the card’s primary published message');
 };
 const expectNoOwnerContent=async()=>{
  for(const selector of ['.codex-result','.codex-activity','.codex-plan','.codex-error'])assert.equal(await page.locator('#detail '+selector).count(),0,'Unbound owner content leaked onto Stripe: '+selector);
  const text=await page.locator('#detail').innerText();
  for(const foreign of [attributedText,'Gebundenen Order-und-Mail-Schritt prüfen','Fremder synthetischer Orderfehler'])assert.equal(text.includes(foreign),false,'Unrelated content is visible on Stripe: '+foreign);
 };
 await expectPrimaryPublished();await expectNoOwnerContent();
 const ownerDetails=page.locator('#detail details.codex-owner-requests[data-detail-section="owner-requests"]');
 assert.equal(await ownerDetails.count(),1);assert.equal(await ownerDetails.evaluate(details=>details.open),false,'Owner-only prompts opened as primary card content');
 await hasText(ownerDetails.locator('summary'),'Weitere Rückfragen der zuständigen Codex-Aufgabe');
 const ownerForm=ownerDetails.locator('.codex-request[data-request-id="attributed-order-mail-request"]');
 assert.equal(await ownerForm.isVisible(),false);assert.equal(await page.locator('[data-detail-block="codex-requests"] .codex-request').count(),0,'Unbound owner request entered the card request region');
 await page.locator('#detail').evaluate(dialog=>dialog.scrollTop=0);await page.locator('#detail').screenshot({path:path.join(root,'output/runtime-attribution-owner.png')});
 await ownerDetails.locator('summary').click();await hasText(ownerDetails,'Nicht dieser Karte zugeordnet');
 assert.equal(await ownerForm.isVisible(),true,'Owner-only question is no longer reachable');
 assert.equal(await ownerForm.locator('[type="submit"]').isEnabled(),true,'Reachable owner-only question cannot be answered explicitly');
 const ownerDraft='Ungesendete Antwort auf die weitere Owner-Rückfrage';await ownerForm.locator('textarea').fill(ownerDraft);
 await ownerForm.locator('textarea').evaluate(element=>{element.focus();element.setSelectionRange(3,19,'backward');window.__attributionOwnerAnswer=element;});
 // The compatibility shape must keep the same secondary form, draft and expansion.
 item('attribution:stripe').codex.requests=[ownerRequest];item('attribution:stripe').codex.owner_requests=[];await publish();
 assert.equal(await ownerDetails.evaluate(details=>details.open),true);
 assert.deepEqual(await ownerForm.locator('textarea').evaluate(element=>({same:element===window.__attributionOwnerAnswer,value:element.value,focused:element===document.activeElement,start:element.selectionStart,end:element.selectionEnd,direction:element.selectionDirection})),{same:true,value:ownerDraft,focused:true,start:3,end:19,direction:'backward'});
 await expectNoOwnerContent();assert.equal(await page.locator('#nav-count').innerText(),'1');assert.equal(posts.length,2,'Showing or refreshing an owner-only request submitted it');await close();
 for(const id of ['attribution:order','attribution:mail']){
  await open(id);await expectPrimaryPublished();
  await hasText(page.locator('#detail .codex-runtime'),'Rückmeldung zu dieser Karte');
  assert.equal(await page.locator('#detail .codex-result h4').innerText(),'Codex-Antwort auf die zugeordnete Anweisung');
  await hasText(page.locator('#detail .codex-result'),attributedText);
  assert.equal((await page.locator('#detail').innerText()).split(attributedText).length-1,1,'Identical bound activity and result are shown twice');
  assert.equal(await page.locator('[data-detail-block="codex-requests"] .codex-request[data-request-id="attributed-order-mail-request"]').isVisible(),true,'Exact turn-bound request is not in its card’s primary request region');
  assert.equal(await page.locator('details.codex-owner-requests .codex-request').count(),0,'Bound request was demoted to owner-only content');
  if(id==='attribution:order'){await page.locator('#detail').evaluate(dialog=>dialog.scrollTop=0);await page.locator('#detail').screenshot({path:path.join(root,'output/runtime-attribution-bound.png')});}
  await close();
 }
 // A later owner turn must not reactivate cards whose previous bound result remains valid.
 for(const id of ['attribution:stripe','attribution:order','attribution:mail'])Object.assign(item(id).codex,{state:'active',turn_id:'synthetic-unrelated-new-owner-turn',active_for_card:false,requests:[],owner_requests:[],turn_status:'inProgress'});
 await publish();
 assert.equal(await page.locator('#nav-count').innerText(),'0');assert.equal(await page.locator('[data-status-filter="working"] b').innerText(),'0','Unrelated active owner turn counts as active card work');
 assert.equal(await page.locator('[data-status-filter="waiting"] b').innerText(),'0');
 await expectNeutralOwnerGraph('arbeitet');
 for(const id of ['attribution:stripe','attribution:order','attribution:mail']){
  assert.equal(await graph(id).locator('.working-spinner').count(),0,'Unrelated owner turn reactivated a card spinner');
  assert.equal(await graph(id).evaluate(element=>element.classList.contains('working')),false);
 }
 await page.locator('[data-view="kanban"]').click();
 for(const id of ['attribution:stripe','attribution:order','attribution:mail']){
  assert.equal(await card(id).locator('.working-spinner').count(),0,'Unrelated owner work leaked into a card spinner');
  assert.equal(await card(id).evaluate(element=>element.classList.contains('working')),false);
 }
 await page.locator('[data-view="mindmap"]').click();
 await open('attribution:order');await expectPrimaryPublished();await hasText(page.locator('#detail .codex-result'),attributedText);
 assert.equal(await page.locator('#detail-status .working-spinner').count(),0);assert.equal(await page.locator('#detail .codex-status').getAttribute('data-codex-state'),'active','Unrelated owner state itself was discarded');
 assert.equal((await page.locator('#detail').innerText()).split(attributedText).length-1,1);await close();
 await open('attribution:stripe');await expectNoOwnerContent();assert.equal(await page.locator('#detail-status .working-spinner').count(),0);await close();
 await unchangedPublished();
 assert.deepEqual(unexpected,[],'Runtime rendering issued an unexpected API request');assert.deepEqual(errors,[],'Browser JavaScript errors');
 assert.equal(posts.length,2,'Only the two explicit synthetic native responses may POST');
 console.log(JSON.stringify({passed:true,checks:['runtime state controls spinner independently of published status','explicit card-bound runtime propagation without inferred completion','semantic graph symbols and centered rotating rings','open detail runtime sections preserve main draft/focus/camera','native drafts survive SSE and mobile layout','native input/approval exact schema and duplicate-send protection','stale native requests remain disabled','accepted receipt remains distinct from runtime completion','automatic reduced-motion follows system preference','shared owner does not attribute foreign content, prompts or counts','neutral owner wording in graph tooltip and aria-label','collapsed owner requests remain reachable and retain drafts','exact-bound result shown once after primary published message','previous bound result survives an unrelated active owner turn without spinner'],snapshotReads,nativePosts:posts.length,pageErrors:errors}));
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{releaseNative?.();await browser?.close();for(const response of streams)response.end();server.closeAllConnections();await new Promise(resolve=>server.close(resolve));});
