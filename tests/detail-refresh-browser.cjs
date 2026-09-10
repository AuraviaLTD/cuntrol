// Synthetic detail-refresh regression. Every API is intercepted; nothing is sent.
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path'),{spawn}=require('node:child_process');
const root=path.resolve(__dirname,'..'),state=fs.mkdtempSync(path.join(os.tmpdir(),'cuntrol-detail-')),port=18998;
const server=spawn('python3',['-m','cuntrol.server','--config','examples/demo.json','--state',state,'--port',String(port)],{cwd:root,stdio:['ignore','pipe','pipe']});
const ready=new Promise((resolve,reject)=>{const timeout=setTimeout(()=>reject(Error('Server startup timeout')),10000);server.stdout.once('data',()=>{clearTimeout(timeout);resolve();});server.once('exit',code=>{clearTimeout(timeout);reject(Error('Server exited: '+code));});});
let browser;
(async()=>{
 await ready;browser=await chromium.launch({headless:true,...(process.env.CUNTROL_CHROME?{executablePath:process.env.CUNTROL_CHROME}:{})});
 const page=await browser.newPage({viewport:{width:1440,height:1040}}),errors=[],unexpected=[];page.setDefaultTimeout(10000);
 page.on('pageerror',error=>errors.push(error.message));
 const now=new Date().toISOString(),summary=prefix=>prefix+'\n'+Array.from({length:12},(_,i)=>`Synthetischer Kontextabsatz ${i+1}: Der Karteninhalt bleibt ausreichend lang für eine echte Scrollprüfung.`).join('\n');
 const target={id:'detail:target',title:'Karte vor Aktualisierung',revision:'detail-r1',kind:'Execution',project:'Detail fixture',visibility:'team',thread_id:'synthetic-detail-owner',status:'Waiting',needs_owner:true,unread:true,archived:false,archived_at:null,urgency:'normal',due_at:null,outcome:summary('Alter Ergebnisstand'),next:'Alter nächster Schritt',waiting_on:'Alte Wartefrage',verified_at:now,source:'Synthetic detail regression',evidence:'Alter Nachweis',changes:[{at:now,summary:'Erste synthetische Änderung'},{at:now,summary:'Zweite synthetische Änderung'}],replies:[{id:'reply-one',revision:'detail-r1',state:'sending',body:'Bisherige synthetische Antwort',receipt:'Übertragung läuft',at:Date.now()/1000}],actions:[],action_results:[],attachments:[],choices:['Nein, Adobe wird nicht mehr gebraucht.','Später neutral prüfen.','Ja, Adobe wird weiter gebraucht.'],depends_on:[],original:{outcome:'Ursprünglicher Kontext bleibt erhalten.',next:'Ursprünglicher nächster Schritt',waiting_on:'Ursprüngliche Frage'}};
 const peer={...target,id:'detail:peer',title:'Andere Karte',project:'Other fixture',thread_id:'synthetic-peer-owner',status:'To-Do',needs_owner:false,outcome:'Unveränderte andere Karte',replies:[],choices:[],original:null};
 const fixture={cards:[target,peer],version:970001,local_action:null,source_error:null,title:'Synthetic detail refresh',demo:true,csrf:'synthetic-csrf',delivery_enabled:false,pairing_enabled:false};
 await page.route('**/api/**',route=>{
  const request=route.request(),endpoint=new URL(request.url()).pathname;
  if(request.method()==='GET'&&endpoint==='/api/snapshot')return route.fulfill({json:fixture});
  if(request.method()==='GET'&&endpoint==='/api/machines')return route.fulfill({json:{enabled:false,machines:[]}});
  if(request.method()==='GET'&&endpoint==='/api/usage')return route.fulfill({json:{enabled:false,accounts:[],errors:[]}});
  if(request.method()==='GET'&&endpoint==='/api/events')return route.fulfill({contentType:'text/event-stream',body:`retry: 60000\n\ndata: ${fixture.version}\n\n`});
  unexpected.push(request.method()+' '+endpoint);return route.fulfill({status:409,json:{error:'Unexpected mutation in detail refresh test'}});
 });
 await page.goto(`http://127.0.0.1:${port}/?view=graph&motion=on`);await page.locator('.graph-node.task').first().waitFor();
 await page.locator('[data-graph="in"]').click();await page.locator('[data-graph="in"]').click();
 await page.locator('.graph-node[data-node="card:detail:target"] .graph-label-hit').click();await page.locator('#detail').waitFor({state:'visible'});
 const block=name=>page.locator(`#detail-body [data-detail-block="${name}"]`);
 const update=async fields=>{Object.assign(target,fields);fixture.version++;await page.evaluate(()=>refresh());};
 const state=()=>page.evaluate(()=>({revision:selectedRevision,id:messageId,sent:sentText,sending,value:document.querySelector('#reply').value,start:document.querySelector('#reply').selectionStart,end:document.querySelector('#reply').selectionEnd,direction:document.querySelector('#reply').selectionDirection,replyScroll:document.querySelector('#reply').scrollTop,dialogScroll:document.querySelector('#detail').scrollTop,focused:document.activeElement?.id,expanded:[...document.querySelectorAll('#detail-body details')].map(d=>[d.dataset.detailSection,d.open])}));
 const expectText=async(locator,text)=>assert.ok((await locator.innerText()).includes(text),'Missing updated detail text: '+text);
 assert.equal((await state()).revision,'detail-r1');await expectText(page.locator('#detail-status'),'Wartet');
 const choiceButtons=page.locator('#choices .choice-button');
 assert.deepEqual(await choiceButtons.evaluateAll(buttons=>buttons.map(button=>({tone:['positive','neutral','negative'].find(tone=>button.classList.contains(tone)),icon:button.querySelector('.choice-symbol')?.textContent,text:button.textContent.trim()}))),[
  {tone:'positive',icon:'✓',text:'✓Ja, Adobe wird weiter gebraucht.'},
  {tone:'neutral',icon:'•',text:'•Später neutral prüfen.'},
  {tone:'negative',icon:'×',text:'×Nein, Adobe wird nicht mehr gebraucht.'}
 ]);
 const tops=await choiceButtons.evaluateAll(buttons=>buttons.map(button=>button.getBoundingClientRect().top));assert.ok(Math.max(...tops)-Math.min(...tops)<2,'Answer choices do not share one row at desktop width');
 assert.equal(await page.locator('#choices').evaluate(row=>row.scrollWidth<=row.clientWidth),true,'Answer choices require horizontal scrolling at desktop width');
 await page.setViewportSize({width:375,height:800});
 const mobileTops=await choiceButtons.evaluateAll(buttons=>buttons.map(button=>button.getBoundingClientRect().top));assert.equal(new Set(mobileTops.map(Math.round)).size,3,'Narrow answer choices do not stack vertically');
 assert.equal(await page.locator('#choices').evaluate(row=>row.scrollWidth<=row.clientWidth),true,'Narrow answer choices require horizontal scrolling');
 await page.setViewportSize({width:1440,height:1040});
 assert.equal(await page.evaluate(()=>Boolean(document.querySelector('#reply-form').compareDocumentPosition(document.querySelector('[data-detail-block="history"]'))&Node.DOCUMENT_POSITION_FOLLOWING)),true,'Answer composer is not before Seit deinem letzten Check');

 // With no unsent draft, source updates advance the answer revision automatically.
 await update({revision:'detail-r2',title:'Aktualisierte Karte',status:'In Progress',outcome:summary('Neuer Ergebnisstand'),next:'Neuer nächster Schritt',waiting_on:'Neue Wartefrage',replies:[{...target.replies[0],state:'delivered',body:'Aktualisierte zugestellte Antwort',receipt:'Synthetic receipt'}]});
 assert.equal((await state()).revision,'detail-r2','Empty composer did not follow the newest source revision');
 assert.equal(await page.locator('#detail-update').isVisible(),false);
 await expectText(block('heading'),'Aktualisierte Karte');await expectText(block('summary'),'Neuer Ergebnisstand');await expectText(block('next'),'Neuer nächster Schritt');await expectText(block('waiting'),'Neue Wartefrage');await expectText(block('replies'),'Aktualisierte zugestellte Antwort');await expectText(block('replies'),'Von Codex angenommen');
 assert.equal(await block('summary').getByText('Alter Ergebnisstand',{exact:true}).count(),0,'Old source summary remains visible');
 await expectText(page.locator('#detail-status .badge'),'In Arbeit');
 assert.equal(await page.locator('#detail-status .working-indicator').isVisible(),true,'In-progress detail has no visible spinner');
 assert.ok(await page.locator('#detail-status .working-indicator').evaluate(spinner=>{const r=spinner.getBoundingClientRect(),parent=spinner.closest('.detail-status').getBoundingClientRect();return r.width>0&&r.height>0&&r.left>=parent.left-1&&r.right<=parent.right+1&&r.top>=parent.top-1&&r.bottom<=parent.bottom+1;}),'Detail spinner is not positioned within its status');
 fs.mkdirSync(path.join(root,'output'),{recursive:true});await page.locator('#detail').screenshot({path:path.join(root,'output/detail-refresh-working.png')});

 // A new source version updates displayed content, while the draft retains its prior base.
 const draft=Array.from({length:30},(_,i)=>`Entwurfszeile ${i+1}: Diese Antwort ist noch nicht gesendet.`).join('\n');
 await page.locator('#reply').fill(draft);
 await page.evaluate(()=>{document.querySelectorAll('#detail-body details').forEach(d=>d.open=true);const reply=document.querySelector('#reply');reply.focus({preventScroll:true});reply.setSelectionRange(5,29,'backward');reply.scrollTop=35;document.querySelector('#detail').scrollTop=180;window.__detailReply=reply;window.__detailForm=document.querySelector('#reply-form');});
 const before=await state();assert.ok(before.dialogScroll>0&&before.replyScroll>0,'Scroll preservation fixture does not actually scroll');
 await update({revision:'detail-r3',outcome:summary('Dritter Ergebnisstand'),next:'Dritter nächster Schritt',waiting_on:'Dritte Wartefrage'});
 const after=await state();
 assert.equal(after.revision,'detail-r2','Draft silently switched to a newer source revision');
 for(const key of ['value','start','end','direction','replyScroll','dialogScroll','focused'])assert.equal(after[key],before[key],'Source update disturbed composer state: '+key);
 assert.deepEqual(after.expanded,before.expanded,'Source update collapsed expanded evidence');
 assert.ok(await page.evaluate(()=>window.__detailReply===document.querySelector('#reply')&&window.__detailForm===document.querySelector('#reply-form')),'Source update replaced the composer');
 assert.equal(await page.locator('#detail-update').isVisible(),true,'Draft revision mismatch lacks its visible notice');
 await expectText(block('summary'),'Dritter Ergebnisstand');await expectText(block('next'),'Dritter nächster Schritt');await expectText(block('waiting'),'Dritte Wartefrage');

 // Receipt-only updates keep the send identity and the graph camera, without rebasing a draft.
 await page.evaluate(draft=>{messageId='synthetic-existing-reply-id';sentText=draft;},draft);
 const receiptBefore=await state(),camera=await page.locator('.graph-layer').getAttribute('transform');
 await update({replies:[{...target.replies[0],state:'unknown',body:'Aktuelle Antwort mit unbestätigter Zustellung',receipt:'Noch keine Bestätigung'}]});
 const receiptAfter=await state();
 for(const key of ['revision','id','sent','value','start','end','direction','dialogScroll','focused'])assert.equal(receiptAfter[key],receiptBefore[key],'Receipt update reset '+key);
 await expectText(block('replies'),'Zustellung unklar');await expectText(block('replies'),'Aktuelle Antwort mit unbestätigter Zustellung');
 assert.equal(await block('replies').getByText('Aktualisierte zugestellte Antwort',{exact:true}).count(),0,'Old reply remained after receipt refresh');
 assert.equal(await page.locator('.graph-layer').getAttribute('transform'),camera,'Reply-only update reset the manually zoomed graph camera');

 // Updating a focused evidence block preserves its expanded state and keyboard focus.
 await page.locator('[data-detail-section="evidence"] summary').evaluate(summary=>summary.focus({preventScroll:true}));
 const evidenceScroll=await page.locator('#detail').evaluate(dialog=>dialog.scrollTop);
 await update({evidence:'Neuer Nachweis innerhalb des geöffneten Abschnitts'});
 await expectText(block('evidence'),'Neuer Nachweis innerhalb des geöffneten Abschnitts');
 assert.equal(await page.locator('[data-detail-section="evidence"]').evaluate(details=>details.open),true);
 assert.ok(await page.locator('[data-detail-section="evidence"] summary').evaluate(summary=>summary===document.activeElement),'Changed evidence block lost the focused summary');
 assert.equal(await page.locator('#detail').evaluate(dialog=>dialog.scrollTop),evidenceScroll,'Focused evidence update moved the dialog');
 await page.locator('#use-current-detail').click();
 assert.equal((await state()).revision,'detail-r3');assert.equal(await page.locator('#reply').inputValue(),draft,'Explicit revision adoption discarded draft');assert.equal(await page.locator('#detail-update').isVisible(),false);

 // Simulate the existing in-flight boundary without issuing a POST or starting a task.
 await page.evaluate(draft=>{sending=true;messageId='synthetic-inflight-id';sentText=draft;document.querySelector('#send').disabled=true;document.querySelector('#send').textContent='Wird zugestellt …';},draft);
 await update({revision:'detail-r4',replies:[{id:'inflight-receipt',revision:'detail-r4',state:'blocked',body:'Synthetischer ausstehender Versand',receipt:'Fixture blocked receipt',at:Date.now()/1000}]});
 const inflight=await state();assert.equal(inflight.revision,'detail-r3');assert.equal(inflight.id,'synthetic-inflight-id');assert.equal(inflight.sent,draft);assert.equal(inflight.sending,true);
 assert.equal(await page.locator('#send').isDisabled(),true,'Refresh re-enabled an in-flight send');assert.equal(await block('replies').locator('.retry-reply').isDisabled(),true,'Refresh enabled a second delivery during an in-flight send');
 await expectText(page.locator('#send'),'Wird zugestellt');
 await page.locator('#reply').press('Control+Enter');
 await page.locator('#use-current-detail').evaluate(button=>button.click());assert.equal((await state()).revision,'detail-r3','In-flight request changed its source revision');
 assert.deepEqual(unexpected,[],'Refreshing a detail or pressing its disabled shortcut sent a request');

 await page.evaluate(()=>{sending=false;messageId=null;sentText=null;});await page.locator('#reply').fill('');
 await update({revision:'detail-r5',status:'Done',needs_owner:false,outcome:'Abgeschlossenes aktuelles Ergebnis',next:'Kein weiterer Schritt',waiting_on:''});
 assert.equal((await state()).revision,'detail-r5');assert.equal(await page.locator('#detail-update').isVisible(),false);
 await expectText(page.locator('#detail-status .badge'),'Erledigt');assert.equal(await page.locator('#detail-status .working-indicator').count(),0,'Completed detail retains the working spinner');
 await expectText(block('summary'),'Abgeschlossenes aktuelles Ergebnis');assert.equal((await block('waiting').innerText()).trim(),'','Removed waiting question remains in the open detail');
 assert.deepEqual(unexpected,[],'Detail regression issued an API mutation');assert.deepEqual(errors,[],'Browser JavaScript errors');
 console.log(JSON.stringify({passed:true,checks:['answer composer precedes history','positive neutral negative choices share one desktop row and stack without scrolling on narrow screens','open status/source/reply refresh and header spinner','draft revision notice and explicit adoption','draft/form identity, focus, selection, scroll and expanded evidence preserved','focused evidence replacement','receipt-only send identity and graph camera preservation','in-flight send and retry remain disabled without POST','empty composer follows revisions and completed status removes spinner'],pageErrors:errors}));
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{await browser?.close();if(server.exitCode===null){const stopped=new Promise(resolve=>server.once('exit',resolve));server.kill('SIGTERM');await stopped;}fs.rmSync(state,{recursive:true,force:true});});
