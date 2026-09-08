// Project-name regression with intercepted snapshots; no records or chats are changed.
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path'),{spawn}=require('node:child_process');
const root=path.resolve(__dirname,'..'),state=fs.mkdtempSync(path.join(os.tmpdir(),'cuntrol-projects-')),port=18999;
const server=spawn('python3',['-m','worksignal.server','--config','examples/demo.json','--state',state,'--port',String(port)],{cwd:root,stdio:['ignore','pipe','pipe']});
const ready=new Promise((resolve,reject)=>{const timeout=setTimeout(()=>reject(Error('Server startup timeout')),10000);server.stdout.once('data',()=>{clearTimeout(timeout);resolve();});server.once('exit',code=>{clearTimeout(timeout);reject(Error('Server exited: '+code));});});
let browser;
(async()=>{
 await ready;browser=await chromium.launch({headless:true,...(process.env.WORKSIGNAL_CHROME?{executablePath:process.env.WORKSIGNAL_CHROME}:{})});
 const page=await browser.newPage({viewport:{width:1440,height:1040}}),errors=[],unexpected=[];page.setDefaultTimeout(10000);page.on('pageerror',error=>errors.push(error.message));
 const make=(id,project,fields={})=>({id,project,title:'Karte '+id,revision:'revision-'+id,thread_id:'owner-'+id,kind:'Execution',status:'In Progress',visibility:'team',needs_owner:false,unread:false,urgency:'normal',due_at:null,archived:false,archived_at:null,outcome:'Synthetisches Ergebnis',next:'Synthetischer nächster Schritt',waiting_on:'',verified_at:new Date().toISOString(),source:'Project identity fixture',evidence:'Synthetic evidence',changes:[],replies:[],actions:[],action_results:[],attachments:[],choices:[],depends_on:[],...fields});
 const cards=[
  make('project:fanclave','FanClave',{kind:'Project',title:'FanClave Projektmaster'}),
  make('project:fanclave-private','  fanclave  ',{kind:'Project',visibility:'private',title:'Privater Projektmaster mit eigenem Verantwortlichen'}),
  make('task:upper','FANCLAVE'),make('task:whitespace',' \tfanclave\n',{depends_on:['private:lower']}),
  make('private:lower','fanclave',{visibility:'private'}),make('private:mixed','FanClave',{visibility:'private'}),
  make('task:separate-space','Fan Clave'),make('task:separate-space-extra','  Fan   Clave  '),
  make('task:tools','FanClave Tools'),make('task:other','Other',{thread_id:'owner-task:upper'})
 ];
 const fanIds=cards.filter(c=>c.project.trim().toLowerCase()==='fanclave').map(c=>c.id),labels=['Fan Clave','FanClave','FanClave Tools','Other'].sort();
 const fixture={cards,version:980001,local_action:null,source_error:null,title:'Synthetic project identity',demo:true,csrf:'synthetic-csrf',delivery_enabled:false,pairing_enabled:false};
 await page.route('**/api/**',route=>{const request=route.request(),endpoint=new URL(request.url()).pathname;if(request.method()==='GET'&&endpoint==='/api/snapshot')return route.fulfill({json:fixture});if(request.method()==='GET'&&endpoint==='/api/machines')return route.fulfill({json:{enabled:false,machines:[]}});if(request.method()==='GET'&&endpoint==='/api/events')return route.fulfill({contentType:'text/event-stream',body:`retry: 60000\n\ndata: ${fixture.version}\n\n`});unexpected.push(request.method()+' '+endpoint);return route.fulfill({status:409,json:{error:'Unexpected mutation in project identity test'}});});
 await page.goto(`http://127.0.0.1:${port}/?view=graph&scope=all`);await page.locator('.graph-node.project').first().waitFor();
 const model=()=>page.evaluate(()=>{const m=graphModel(filtered());return {nodes:m.nodes.map(n=>({id:n.id,label:n.label,project:n.project,kind:n.kind,cardId:n.card?.id||null})),edges:m.edges};});
 const assertGraph=async(expectedCards,expectedLabels)=>{
  const m=await model();
  assert.deepEqual(m.nodes.filter(n=>n.kind==='project').map(n=>n.label).sort(),[...expectedLabels].sort(),'Canonical project hubs differ from expected distinct identities');
  assert.deepEqual(m.nodes.filter(n=>n.cardId).map(n=>n.cardId).sort(),[...expectedCards].sort(),'Canonical grouping dropped or duplicated a card/master');
  const rendered=await page.locator('.graph-node').evaluateAll(nodes=>nodes.map(n=>n.dataset.node).sort());
  assert.deepEqual(rendered,m.nodes.map(n=>n.id).sort(),'Rendered graph differs from the complete canonical graph model');
  assert.equal(await page.locator('.graph-node.project').count(),expectedLabels.length);
  assert.equal(m.edges.filter(e=>e.kind==='owner').length,0,'Shared owner invented a relationship between distinct projects');
  return m;
 };
 const assertCards=async ids=>assert.deepEqual(await page.locator('#board .card .card-foot .card-actions .open[data-id]').evaluateAll(buttons=>buttons.map(b=>b.dataset.id).sort()),[...ids].sort());
 const options=()=>page.locator('#project-filter option').evaluateAll(options=>options.filter(o=>o.value).map(o=>o.textContent).sort());
 const navigate=async name=>{if(name==='projects'&&!await page.locator('#more-nav').evaluate(el=>el.open))await page.locator('#more-nav summary').click();await page.locator(`[data-view="${name}"]`).click();};
 const combined=await assertGraph(cards.map(c=>c.id),labels);
 assert.equal(combined.nodes.filter(n=>n.kind==='project'&&n.label==='FanClave').length,1,'Mixed FanClave spelling still produces two hubs');
 assert.equal(combined.edges.filter(e=>e.kind==='dependency').length,1,'Recorded dependency was lost during project canonicalization');
 assert.deepEqual(await options(),labels,'Project filter contains duplicate spelling variants');

 // The helper is pure, deterministic, and conservative about explicit source aliases.
 const canonical=await page.evaluate(input=>{const before=JSON.stringify(input),forward=canonicalProjectCards(input),reverse=canonicalProjectCards([...input].reverse());return {unchanged:before===JSON.stringify(input),forward,reverse};},cards);
 assert.ok(canonical.unchanged,'Canonical naming mutated source records');
 const byId=items=>Object.fromEntries(items.map(c=>[c.id,c.project]).sort(([a],[b])=>a.localeCompare(b)));
 assert.deepEqual(byId(canonical.forward),byId(canonical.reverse),'Canonical labels depend on input order');
 for(const id of fanIds)assert.equal(canonical.forward.find(c=>c.id===id).project,'FanClave','Team project master did not supply the stable display name');
 for(const original of cards){const changed=canonical.forward.find(c=>c.id===original.id);for(const key of ['id','title','revision','thread_id','visibility','status','kind'])assert.equal(changed[key],original[key],'Canonical naming changed '+key);}
 const aliases=await page.evaluate(()=>{
  const master={id:'project:infrastructure',kind:'Project',project:'Infrastruktur',visibility:'team'},task={id:'task:infra',project:'infrastructure',visibility:'team'};
  const result=items=>Object.fromEntries(canonicalProjectCards(items).map(c=>[c.id,c.project]));
  return {unique:result([master,task]),distinct:result([master,task,{id:'project:other-infra',kind:'Project',project:'Infrastructure',visibility:'team'}]),ambiguous:result([master,task,{id:'project:Infrastructure',kind:'Project',project:'Platform',visibility:'team'}]),privateAlias:result([{id:'task:shared',project:'shared',visibility:'team'},{id:'project:shared',kind:'Project',project:'Private acquisition',visibility:'private'}]),privateName:result([{id:'task:public-spelling',project:'shared',visibility:'team'},{id:'project:private-spelling',kind:'Project',project:'SHARED',visibility:'private'}])};
 });
 assert.equal(aliases.unique['task:infra'],'Infrastruktur','Explicit unique record-ID alias was not resolved');
 assert.equal(aliases.distinct['task:infra'],'Infrastructure','An explicit distinct project was overmerged through an alias');
 assert.equal(aliases.ambiguous['task:infra'],'infrastructure','Ambiguous source aliases were guessed');
 assert.equal(aliases.privateAlias['task:shared'],'shared','Private master regrouped a public task');
 assert.equal(aliases.privateName['task:public-spelling'],'shared','Private master renamed a public project');

 const positions=()=>page.locator('.graph-node').evaluateAll(nodes=>nodes.map(n=>[n.dataset.node,n.getAttribute('transform')]).sort(([a],[b])=>a.localeCompare(b)));
 const beforeShuffle=await positions();fixture.cards.reverse();fixture.version++;await page.evaluate(()=>refresh());
 await assertGraph(cards.map(c=>c.id),labels);assert.deepEqual(await positions(),beforeShuffle,'Input shuffle moved canonically grouped graph nodes');
 await page.locator('#project-filter').selectOption({label:'FanClave'});await assertGraph(fanIds,['FanClave']);
 await navigate('kanban');await assertCards(fanIds);
 await page.locator('#project-filter').selectOption('');await navigate('projects');
 assert.deepEqual(await page.locator('.project-row').evaluateAll(rows=>rows.map(r=>r.dataset.project).sort()),labels,'Project list contains duplicate spellings or merges unrelated names');
 await page.locator('.project-row[data-project="FanClave"]').click();await assertCards(fanIds);
 for(const scope of ['team','private']){
  await page.locator(`[data-scope="${scope}"]`).click();
  await navigate('kanban');
  await page.locator('#project-filter').selectOption({label:'FanClave'});
  const expected=cards.filter(c=>fanIds.includes(c.id)&&(c.visibility==='private'?'private':'team')===scope).map(c=>c.id);
  await assertCards(expected);await navigate('mindmap');await assertGraph(expected,['FanClave']);
  assert.equal((await model()).edges.filter(e=>e.kind==='dependency').length,0,'Filtered graph exposes a dependency to a hidden card');
  await page.locator('#project-filter').selectOption('');
  await assertGraph(cards.filter(c=>(c.visibility==='private'?'private':'team')===scope).map(c=>c.id),scope==='private'?['FanClave']:labels);
  await page.reload();await page.locator('.graph-node.project').first().waitFor();
  await assertGraph(cards.filter(c=>(c.visibility==='private'?'private':'team')===scope).map(c=>c.id),scope==='private'?['FanClave']:labels);
 }
 await page.locator('#scope-all').click();await assertGraph(cards.map(c=>c.id),labels);
 await page.locator('#project-filter').selectOption({label:'Fan Clave'});await navigate('kanban');await assertCards(['task:separate-space','task:separate-space-extra']);
 await page.locator('#project-filter').selectOption({label:'FanClave Tools'});await assertCards(['task:tools']);
 await page.locator('#project-filter').selectOption('');await navigate('mindmap');
 const final=await page.evaluate(()=>data.cards);for(const original of cards){const current=final.find(c=>c.id===original.id);for(const key of ['id','title','revision','thread_id','visibility','status','kind'])assert.equal(current[key],original[key],'UI normalization changed original '+key);}
 fs.mkdirSync(path.join(root,'output'),{recursive:true});await page.screenshot({path:path.join(root,'output/project-identity-combined.png')});
 assert.deepEqual(unexpected,[],'Project identity navigation mutated records');assert.deepEqual(errors,[],'Browser JavaScript errors');
 console.log(JSON.stringify({passed:true,checks:['one mixed-case/whitespace FanClave hub with stable master spelling','all cards and distinct project masters preserved','project dropdown/list and filtered cards agree','combined/private/team graph visibility','source owners/revisions unchanged and input-shuffle deterministic','explicit aliases without conflicts or private-to-public leaks','unrelated names and recorded dependencies remain distinct'],pageErrors:errors}));
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{await browser?.close();if(server.exitCode===null){const stopped=new Promise(resolve=>server.once('exit',resolve));server.kill('SIGTERM');await stopped;}fs.rmSync(state,{recursive:true,force:true});});
