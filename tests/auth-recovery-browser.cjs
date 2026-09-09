// Real HTTP/SSE with disposable session fixtures. Every POST is handled locally.
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const fs=require('node:fs'),path=require('node:path'),http=require('node:http');
const root=path.resolve(__dirname,'..'),web=path.join(root,'cuntrol/web'),scenarios=new Map(),unexpected=[],pageErrors=[];
const now=new Date().toISOString(),pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(predicate,label,timeout=12000){const deadline=Date.now()+timeout;while(!predicate()){if(Date.now()>deadline)throw Error('Timed out: '+label);await pause(20);}}
const make=(id,fields={})=>({id,title:'Synthetische Karte '+id,project:'Auth recovery fixture',revision:'revision-'+id,thread_id:'synthetic-owner-'+id,kind:'Execution',status:'Waiting',visibility:'team',needs_owner:true,unread:false,archived:false,archived_at:null,urgency:'normal',due_at:null,outcome:'Gültiger veröffentlichter Ausgangsstand',next:'Synthetischer nächster Schritt',waiting_on:'Synthetische Rückfrage',verified_at:now,source:'Synthetic auth recovery',evidence:'No real account or backend',changes:[],replies:[],actions:[],action_results:[],attachments:[],choices:[],depends_on:[],...fields});
function scenario(name,fields={}){
 const value={name,snapshotMode:'ok',postMode:'ok',reads:[],posts:[],streams:new Set(),connections:0,nextGate:null,securitySnapshot:null,securityReads:0,fixture:{cards:[make('auth:target'),make('auth:peer',{needs_owner:false,status:'To-Do'})],version:996001,instance_id:'synthetic-auth-'+name,frontend_version:'synthetic-auth-assets',csrf:'synthetic-csrf-original',local_action:null,source_error:null,title:'Synthetic auth recovery',demo:false,delivery_enabled:true,pairing_enabled:false},...fields};
 scenarios.set(name,value);return value;
}
function holdNext(value){let release;const wait=new Promise(resolve=>release=resolve),gate={wait,release,started:false};assert.equal(value.nextGate,null);value.nextGate=gate;return gate;}
function emit(value){for(const response of value.streams)response.write('data: '+JSON.stringify({version:value.fixture.version,instance_id:value.fixture.instance_id})+'\n\n');}
const types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.png':'image/png','.svg':'image/svg+xml','.webmanifest':'application/manifest+json'};
const server=http.createServer(async(request,response)=>{
 const pathname=new URL(request.url,'http://127.0.0.1').pathname;
 const caseId=String(request.headers.cookie||'').match(/(?:^|;\s*)auth_fixture=([^;]+)/)?.[1],value=scenarios.get(caseId);
 const json=(body,status=200)=>{response.writeHead(status,{'Content-Type':'application/json','Cache-Control':'no-store'});response.end(JSON.stringify(body));};
 const fail=mode=>{
  if(mode==='network'){
   if(request.method==='POST'){
    // Once headers arrive Chromium must not transparently replay this transport.
    response.writeHead(200,{'Content-Type':'application/json','Content-Length':'1024','Cache-Control':'no-store'});response.write('{"synthetic":"interrupted response');setTimeout(()=>response.destroy(),25);
   }else request.socket.destroy();
   return true;
  }
  if(mode==='bad-gateway'||mode==='non-json'){response.writeHead(mode==='bad-gateway'?502:200,{'Content-Type':'text/html','Cache-Control':'no-store'});response.end('<html>Synthetic proxy response, not JSON</html>');return true;}
  if(mode==='session'){json({code:'session_required',error:'Privater Zugang erforderlich'},401);return true;}
  if(mode==='forbidden'){json({code:'forbidden',error:'Synthetisch nicht erlaubt'},403);return true;}
  return false;
 };
 if(pathname.startsWith('/api/')&&!value){unexpected.push(request.method+' '+pathname+' without fixture');return json({error:'Unknown synthetic fixture'},409);}
 if(request.method==='GET'&&pathname==='/api/snapshot'){
  const mode=value.snapshotMode,gate=value.nextGate;value.nextGate=null;
  const copy=structuredClone(value.securitySnapshot||value.fixture);
  if(value.securitySnapshot){value.securitySnapshot=null;value.securityReads++;}
  value.reads.push({at:Date.now(),mode,csrf:copy.csrf,version:copy.version});
  if(gate){gate.started=true;await gate.wait;}
  if(!fail(mode))json(copy);return;
 }
 if(request.method==='GET'&&pathname==='/api/machines')return json({enabled:false,machines:[]});
 if(request.method==='GET'&&pathname==='/api/events'){
  value.connections++;value.streams.add(response);request.on('close',()=>value.streams.delete(response));
  response.writeHead(200,{'Content-Type':'text/event-stream','Cache-Control':'no-cache','Connection':'keep-alive'});response.write('retry: 150\n\n: synthetic connection\n\n');return;
 }
 if(request.method==='POST'&&pathname==='/api/reply'){
  let raw='';for await(const chunk of request)raw+=chunk;
  const body=JSON.parse(raw);value.posts.push({raw,body,csrf:request.headers['x-cuntrol-csrf'],cookie:request.headers.cookie,at:Date.now()});
  if(value.postMode==='csrf-repeat'||value.postMode==='csrf-once'&&value.posts.length===1){
   value.fixture.csrf='synthetic-csrf-renewed-'+value.posts.length;
   if(value.postMode==='csrf-once')value.securitySnapshot={...structuredClone(value.fixture),instance_id:'security-only-instance-must-not-render',version:value.fixture.version+50,cards:[make('auth:target',{revision:'security-only-revision',outcome:'SECURITY-ONLY SNAPSHOT MUST NEVER REPLACE THE OPEN CARD'})]};
   return json({code:'csrf_expired',error:'Synthetic CSRF token expired before any mutation'},403);
  }
  if(fail(value.postMode))return;
  value.fixture.cards[0].replies=[{id:body.id,revision:body.revision,body:body.text,state:'delivered',receipt:'Synthetic accepted reply',at:Date.now()/1000}];value.fixture.version++;
  return json({ok:true,id:body.id,state:'delivered'});
 }
 if(pathname.startsWith('/api/')||request.method!=='GET'){unexpected.push(request.method+' '+pathname);return json({error:'Unexpected synthetic API request'},409);}
 const filename=pathname==='/'?'index.html':pathname.slice(1);
 if(!/^[a-zA-Z0-9_.-]+$/.test(filename)||!fs.existsSync(path.join(web,filename))){response.writeHead(404);return response.end();}
 response.writeHead(200,{'Content-Type':types[path.extname(filename)]||'application/octet-stream','Cache-Control':'no-store'});response.end(fs.readFileSync(path.join(web,filename)));
});
let browser;
(async()=>{
 await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(Number(process.env.CUNTROL_TEST_PORT||0),'127.0.0.1',resolve);});
 browser=await chromium.launch({headless:true,...(process.env.CUNTROL_CHROME?{executablePath:process.env.CUNTROL_CHROME}:{})});
 const origin=`http://127.0.0.1:${server.address().port}`,checks=[];
 async function start(value){
  const context=await browser.newContext({viewport:{width:1360,height:960},serviceWorkers:'block'});
  await context.addCookies([{name:'auth_fixture',value:value.name,url:origin},{name:'cuntrol_session',value:'synthetic-valid-session',url:origin}]);
  const page=await context.newPage();page.setDefaultTimeout(12000);value.context=context;value.page=page;value.navigations=0;
  page.on('pageerror',error=>pageErrors.push(value.name+': '+error.message));page.on('domcontentloaded',()=>value.navigations++);
  await page.addInitScript(()=>{
   window.__authLoginSeen=false;window.__authPostFetches=[];
   const originalFetch=fetch;window.fetch=function(input,options){if(options?.method==='POST')window.__authPostFetches.push({url:String(input),body:options.body});return originalFetch.call(this,input,options);};
   new MutationObserver(()=>{const login=document.querySelector('#login');if(login&&!login.hidden)window.__authLoginSeen=true;}).observe(document,{subtree:true,childList:true,attributes:true,attributeFilter:['hidden']});
  });
  await page.goto(origin+'/?view=graph');return page;
 }
 const foreground=(page,event)=>page.evaluate(event=>(event==='visibilitychange'?document:window).dispatchEvent(new Event(event)),event);
 const recovered=async(value)=>{
  await value.page.locator('#workspace').waitFor({state:'visible'});await value.page.locator('.graph-node[data-node="card:auth:target"]').waitFor();
  await value.page.waitForFunction(()=>!refreshPromise);await value.page.locator('#connection-recovery').waitFor({state:'hidden'});
  assert.equal(await value.page.locator('#login').isVisible(),false);assert.equal(await value.page.evaluate(()=>window.__authLoginSeen),false,'A transient failure exposed the login form');
 };
 const recovering=async(value,loaded=false)=>{
  await value.page.locator('#connection-recovery').waitFor({state:'visible'});
  assert.ok((await value.page.locator('#connection-recovery').innerText()).includes('Verbindung wird wiederhergestellt'));
  assert.equal(await value.page.locator('#login').isVisible(),false,'Temporary error was misclassified as logout');
  assert.equal(await value.page.locator('#workspace').isVisible(),loaded,'Recovery changed whether the previous workspace is visible');
 };
 const close=async(value)=>{await value.context.close();for(const response of value.streams)response.end();};

 // A valid cookie needs no token entry when the initial read fails temporarily.
 for(const [mode,event] of [['bad-gateway',null],['non-json','online'],['network','focus'],['bad-gateway','pageshow'],['non-json','visibilitychange']]){
  const value=scenario('initial-'+mode+'-'+(event||'timer'),{snapshotMode:mode});await start(value);await recovering(value);
  assert.equal(new URL(value.page.url()).hash,'');assert.equal(await value.page.locator('#access').inputValue(),'');
  if(!event){fs.mkdirSync(path.join(root,'output'),{recursive:true});await value.page.screenshot({path:path.join(root,'output/auth-recovery-initial.png'),fullPage:true});}
  const failedReads=value.reads.length;value.snapshotMode='ok';if(event)await foreground(value.page,event);await recovered(value);
  assert.ok(value.reads.length>failedReads,'Recovery did not perform another read');assert.ok(value.reads.length<12,'Initial recovery loops without a bounded retry delay');
  assert.equal(value.posts.length,0);assert.equal(value.navigations,1,'Recovery reloaded the page');await close(value);
 }
 checks.push('initial 502, non-JSON and network failures recover without login/token through timer and foreground events');

 // Inject one render failure while the first successful snapshot is still pending.
 const firstRender=scenario('initial-render-failure'),firstGate=holdNext(firstRender);await start(firstRender);await until(()=>firstGate.started,'held bootstrap snapshot');
 await firstRender.page.evaluate(()=>{const original=render;render=function(...args){render=original;throw Error('Synthetic initial render failure');};});firstGate.release();await recovering(firstRender);
 const firstVersion=firstRender.fixture.version;await foreground(firstRender.page,'online');await recovered(firstRender);
 assert.equal(await firstRender.page.evaluate(()=>data.version),firstVersion,'A render failure needs an artificial newer version to recover');assert.equal(firstRender.navigations,1);await close(firstRender);
 checks.push('initial render failure retries the same version without showing login');

 // Existing source, camera, open dialog and unsent draft survive read/render failures.
 const live=scenario('existing-workspace');await start(live);await recovered(live);
 await live.page.locator('[data-graph="in"]').click();await live.page.locator('.graph-node[data-node="card:auth:target"]').press('Enter');
 const draft='Dieser ungesendete Entwurf bleibt bei Verbindungsfehlern erhalten.';await live.page.locator('#reply').fill(draft);
 await live.page.locator('#reply').evaluate(reply=>{reply.focus();reply.setSelectionRange(7,24,'backward');window.__authReply=reply;});
 const retained=()=>live.page.evaluate(()=>({same:document.querySelector('#reply')===window.__authReply,open:document.querySelector('#detail').open,value:document.querySelector('#reply').value,focused:document.activeElement===document.querySelector('#reply'),start:document.querySelector('#reply').selectionStart,end:document.querySelector('#reply').selectionEnd,direction:document.querySelector('#reply').selectionDirection,camera:document.querySelector('.graph-layer').getAttribute('transform')}));
 const before=await retained();
 for(const mode of ['bad-gateway','non-json','network']){
  live.snapshotMode=mode;live.fixture.version++;emit(live);await recovering(live,true);assert.deepEqual(await retained(),before,'Temporary read failure disturbed the existing draft: '+mode);
  live.snapshotMode='ok';await foreground(live.page,'online');await recovered(live);assert.deepEqual(await retained(),before,'Read recovery replaced or disturbed the draft: '+mode);
 }
 await live.page.evaluate(()=>{const original=render;render=function(...args){render=original;throw Error('Synthetic live render failure');};});
 live.fixture.version++;live.fixture.cards[0].outcome='Der gleiche Snapshot wird nach Renderfehler erneut angewendet';emit(live);await recovering(live,true);assert.deepEqual(await retained(),before);
 await foreground(live.page,'focus');await recovered(live);assert.ok((await live.page.locator('#detail .detail-summary').innerText()).includes(live.fixture.cards[0].outcome));assert.deepEqual(await retained(),before);
 assert.equal(live.posts.length,0);assert.equal(live.navigations,1);await close(live);
 checks.push('existing workspace, graph camera, draft, focus and selection survive fetch, parse and render failures');

 // A direct CSRF-only read must not wait for, or overwrite, a queued source refresh.
 const csrf=scenario('csrf-once',{postMode:'csrf-once'});await start(csrf);await recovered(csrf);
 await csrf.page.locator('.graph-node[data-node="card:auth:target"]').press('Enter');const csrfDraft='Explizite synthetische Antwort mit genau einem CSRF-Retry';await csrf.page.locator('#reply').fill(csrfDraft);
 const sourceBefore=await csrf.page.evaluate(()=>({version:data.version,instance:data.instance_id,outcome:data.cards[0].outcome,revision:selectedRevision}));
 const slowSource=holdNext(csrf);emit(csrf);await until(()=>slowSource.started,'held source refresh before CSRF response');
 await csrf.page.locator('#send').click();await until(()=>csrf.posts.length===2,'CSRF retry while older source read is held');
 assert.equal(csrf.securityReads,1,'CSRF renewal did not use exactly one direct snapshot');assert.equal(csrf.posts[0].raw,csrf.posts[1].raw,'CSRF retry changed the serialized POST body');
 assert.equal(csrf.posts[0].csrf,'synthetic-csrf-original');assert.equal(csrf.posts[1].csrf,'synthetic-csrf-renewed-1');
 assert.ok(/^[0-9a-f-]{36}$/i.test(csrf.posts[0].body.id));assert.equal(csrf.posts[0].body.text,csrfDraft);
 assert.deepEqual(await csrf.page.evaluate(()=>({version:data.version,instance:data.instance_id,outcome:data.cards[0].outcome,revision:selectedRevision})),sourceBefore,'Security-only snapshot replaced source content or rebased the open draft');
 assert.equal(await csrf.page.locator('#reply').inputValue(),csrfDraft);assert.equal((await csrf.page.locator('#detail').innerText()).includes('SECURITY-ONLY SNAPSHOT'),false);
 slowSource.release();await csrf.page.locator('#detail').waitFor({state:'hidden'});await recovered(csrf);assert.equal(csrf.posts.length,2);assert.equal(await csrf.page.evaluate(()=>data.instance_id),csrf.fixture.instance_id);await close(csrf);
 checks.push('csrf_expired renews security token directly and retries the identical POST once without source overwrite or refresh deadlock');

 // Repeated CSRF rejection and ambiguous writes must never enter a retry loop.
 for(const mode of ['csrf-repeat','bad-gateway','network','forbidden']){
  const value=scenario('post-'+mode,{postMode:mode});await start(value);await recovered(value);
  await value.page.locator('.graph-node[data-node="card:auth:target"]').press('Enter');const text='Nicht automatisch erneut senden: '+mode;await value.page.locator('#reply').fill(text);await value.page.locator('#send').click();
  await value.page.locator('#reply-error').waitFor({state:'visible'});await value.page.waitForFunction(()=>!sending);
  const expected=mode==='csrf-repeat'?2:1;assert.equal(value.posts.length,expected,'Unexpected POST retry for '+mode);assert.equal(await value.page.evaluate(()=>window.__authPostFetches.length),expected,'Application repeated fetch for '+mode);
  assert.equal(await value.page.locator('#reply').inputValue(),text);assert.equal(await value.page.locator('#detail').evaluate(dialog=>dialog.open),true);assert.equal(await value.page.locator('#login').isVisible(),false);
  value.fixture.version++;emit(value);await foreground(value.page,'online');await value.page.waitForFunction(()=>!refreshPromise);await pause(200);
  assert.equal(value.posts.length,expected,'Read-only recovery retried an ambiguous POST: '+mode);assert.equal(await value.page.evaluate(()=>window.__authPostFetches.length),expected);
  if(mode==='csrf-repeat')assert.equal(value.posts[0].raw,value.posts[1].raw);
  assert.equal(await value.page.evaluate(()=>window.__authLoginSeen),false);await close(value);
 }
 checks.push('repeated csrf_expired stops after one retry; 502, network and generic 403 writes never retry automatically');

 // Genuine session expiry alone enters the private-access flow.
 const expired=scenario('initial-session-required',{snapshotMode:'session'});await start(expired);await expired.page.locator('#login').waitFor({state:'visible'});
 assert.equal(await expired.page.locator('#workspace').isVisible(),false);assert.equal(await expired.page.locator('#connection-recovery').isVisible(),false);assert.equal(expired.posts.length,0);await close(expired);
 const later=scenario('later-session-required');await start(later);await recovered(later);
 await later.page.locator('.graph-node[data-node="card:auth:target"]').press('Enter');const sessionDraft='Entwurf vor tatsächlichem Sitzungsablauf';await later.page.locator('#reply').fill(sessionDraft);
 later.snapshotMode='session';emit(later);await later.page.locator('#login').waitFor({state:'visible'});
 assert.equal(await later.page.locator('#workspace').isVisible(),false);assert.equal(await later.page.locator('#detail').evaluate(dialog=>dialog.open),false,'Expired-session dialog obstructs the login form');assert.equal(await later.page.evaluate(()=>sessionStorage.getItem('draft:auth:target')),sessionDraft);assert.equal(later.posts.length,0);await close(later);
 checks.push('actual 401 session_required shows login and retains a previously unsent draft');
 assert.deepEqual(unexpected,[],'Auth recovery issued an unexpected endpoint or login POST');assert.deepEqual(pageErrors,[],'Uncaught browser errors');
 console.log(JSON.stringify({passed:true,checks,cases:scenarios.size,snapshotReads:[...scenarios.values()].reduce((sum,value)=>sum+value.reads.length,0),syntheticPosts:[...scenarios.values()].reduce((sum,value)=>sum+value.posts.length,0),pageErrors}));
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{for(const value of scenarios.values())value.nextGate?.release();await browser?.close();for(const value of scenarios.values())for(const response of value.streams)response.end();server.closeAllConnections();await new Promise(resolve=>server.close(resolve));});
