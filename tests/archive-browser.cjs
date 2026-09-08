// Isolated archive regression: synthetic cards and archive responses, no chat sends.
const {chromium}=require('playwright');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path'),{spawn}=require('node:child_process');
const root=path.resolve(__dirname,'..'),state=fs.mkdtempSync(path.join(os.tmpdir(),'cuntrol-archive-')),port=18997;
const server=spawn('python3',['-m','worksignal.server','--config','examples/demo.json','--state',state,'--port',String(port)],{cwd:root,stdio:['ignore','pipe','pipe']});
const ready=new Promise((resolve,reject)=>{const timeout=setTimeout(()=>reject(Error('Server startup timeout')),10000);server.stdout.once('data',()=>{clearTimeout(timeout);resolve();});server.once('exit',code=>{clearTimeout(timeout);reject(Error('Server exited: '+code));});});
let browser;
(async()=>{
 await ready;
 browser=await chromium.launch({headless:true,...(process.env.WORKSIGNAL_CHROME?{executablePath:process.env.WORKSIGNAL_CHROME}:{})});
 const page=await browser.newPage({viewport:{width:1440,height:1040}}),errors=[],mutations=[];
 page.on('pageerror',error=>errors.push(error.message));
 page.on('request',request=>{if(request.method()==='POST')mutations.push(new URL(request.url()).pathname);});
 await page.route('**/api/machines',route=>route.fulfill({json:{enabled:false,machines:[]}}));
 for(const endpoint of ['reply','action','action-retry','seen'])await page.route(`**/api/${endpoint}`,route=>route.fulfill({status:400,json:{error:'Unexpected mutation in archive regression'}}));
 await page.goto(`http://127.0.0.1:${port}/`);await page.locator('#login').waitFor({state:'visible'});
 await page.locator('#access').fill(fs.readFileSync(path.join(state,'access-token'),'utf8').trim());
 await page.getByRole('button',{name:'Arbeitsraum öffnen'}).click();await page.locator('#workspace').waitFor({state:'visible'});
 mutations.length=0; // The local test login precedes the archive mutation boundary.
 const snapshot=await page.evaluate(async()=>await(await fetch('/api/snapshot')).json()),sample=snapshot.cards[0],now=Date.now()/1000;
 const make=(id,title,fields={})=>({...sample,id,title,project:'Project '+id,kind:'Execution',status:'BLOCKER',needs_owner:true,unread:true,visibility:'team',thread_id:id,revision:'archive-r1',replies:[],actions:[],action_results:[],attachments:[],choices:[],changes:[],depends_on:[],attention_group:'',urgency:'normal',due_at:null,archived:false,archived_at:null,waiting_on:'Synthetic archive question',...fields});
 const target=make('ar:target','Archive target'),working=make('ar:working','Active working task',{status:'In Progress',needs_owner:false}),waiting=make('ar:waiting','Active waiting task',{status:'Waiting',needs_owner:false,unread:false});
 const archivedDone=make('ar:done','Archived completed task',{status:'Done',needs_owner:false,archived:true,archived_at:now-200,replies:[{id:'archived-reply',revision:'archive-r1',body:'Synthetic delivered answer',state:'delivered',at:now-300,receipt:'Fixture'}]});
 const archivedCritical=make('ar:critical','Archived critical blocker',{archived:true,archived_at:now-100,urgency:'critical',due_at:new Date().toISOString()});
 const privateActive=make('ar:private-active','Private active task',{visibility:'private'}),privateArchived=make('ar:private-archived','Private archived task',{visibility:'private',archived:true,archived_at:now-50});
 const fixture={...snapshot,version:960001,cards:[target,working,waiting,archivedDone,archivedCritical,privateActive,privateArchived]};
 const originalState=new Map(fixture.cards.map(c=>[c.id,JSON.stringify({status:c.status,needs_owner:c.needs_owner,unread:c.unread,replies:c.replies})]));
 const calls=[];let rejectArchive=false,releaseFirst;
 const firstResponse=new Promise(resolve=>{releaseFirst=resolve;});
 await page.route('**/api/snapshot',route=>route.fulfill({json:fixture}));
 await page.route('**/api/archive',async route=>{
  const body=route.request().postDataJSON();calls.push(body);
  if(calls.length===1)await firstResponse;
  if(rejectArchive)return route.fulfill({status:409,json:{error:'Synthetischer Archivfehler'}});
  const card=fixture.cards.find(c=>c.id===body.card);
  if(!card||body.revision!==card.revision||typeof body.archived!=='boolean')return route.fulfill({status:400,json:{error:'Invalid synthetic archive request'}});
  card.archived=body.archived;card.archived_at=body.archived?Date.now()/1000:null;fixture.version++;
  await route.fulfill({json:{ok:true,archived:card.archived,archived_at:card.archived_at}});
 });
 await page.evaluate(()=>refresh());
 const card=record=>page.locator('#board .card').filter({has:page.getByRole('heading',{name:record.title,exact:true})});
 const view=async name=>{if(['projects','answered','changes','archived'].includes(name)&&!await page.locator('#more-nav').evaluate(el=>el.open))await page.locator('#more-nav summary').click();await page.locator(`[data-view="${name}"]`).click();};
 const count=async(name,expected)=>{const value=Number(await page.locator(`#metrics [data-status-filter="${name}"] b`).innerText());if(value!==expected)throw Error(`${name} count is ${value}; expected ${expected}`);};
 const scopeCount=async(scope,expected)=>{const badge=page.locator(`[data-scope="${scope}"] .scope-count`);if(Number(await badge.innerText())!==expected||await badge.isVisible()!==(expected>0))throw Error(`${scope} attention count includes archived tasks or misses active tasks`);};
 await count('attention',1);await count('working',1);await count('waiting',1);await count('unread',2);await scopeCount('team',1);await scopeCount('private',1);await scopeCount('all',2);
 if(await page.locator('[data-scope="team"] .scope-critical-count').isVisible())throw Error('Archived critical task triggers a critical scope alarm');
 if(await card(archivedCritical).count()||await card(archivedDone).count())throw Error('Pre-archived cards appear in the default inbox');

 // Detail archive preserves the draft, uses the selected revision, and guards double clicks.
 await card(target).locator('.open').click();await page.locator('#reply').fill('Entwurf bleibt im Archiv erhalten');
 if(await page.locator('#archive-detail').getAttribute('data-archived')!=='true')throw Error('Detail archive button has no archive target');
 const firstRequest=page.waitForRequest('**/api/archive');await page.locator('#archive-detail').click();await firstRequest;
 if(!await page.locator('#archive-detail').isDisabled())throw Error('Archive control stays enabled in flight');
 await page.evaluate(()=>document.querySelector('#archive-detail').click());
 if(calls.length!==1)throw Error('Archive double click dispatches twice');
 releaseFirst();await page.locator('#detail').waitFor({state:'hidden'});await card(target).waitFor({state:'hidden'});
 if(calls[0].card!==target.id||calls[0].revision!==target.revision||calls[0].archived!==true)throw Error('Archive request omits the card, revision, or boolean intent');
 if(await page.evaluate(id=>sessionStorage.getItem('draft:'+id),target.id)!=='Entwurf bleibt im Archiv erhalten')throw Error('Archiving discarded the draft');
 await count('attention',0);await count('unread',1);await scopeCount('team',0);await scopeCount('private',1);
 if(await page.locator('#nav-count').innerText()!=='0')throw Error('Archived blocker remains in navigation attention count');
 for(const name of ['inbox','kanban','mindmap','projects','answered','changes']){
  await view(name);
  const text=await page.locator('#board').innerText();
  for(const hidden of [target,archivedDone,archivedCritical,privateActive,privateArchived]){
   if(text.includes(hidden.title)||await page.locator(`.graph-node[data-node="card:${hidden.id}"]`).count())throw Error(`${hidden.title} leaks into default ${name}`);
  }
  const options=await page.locator('#project-filter').innerText();
  if(options.includes(target.project)||options.includes(archivedDone.project)||options.includes(archivedCritical.project))throw Error(`Archive-only project remains selectable in ${name}`);
  if(name==='projects'&&await page.locator('.project-row').count()!==2)throw Error('Archived project remains in project list counts');
  if(name==='kanban'&&await page.locator('#board .card').count()!==2)throw Error('Archived card remains in a Kanban lane');
 }

 // Archive navigation resets status filtering and retains its URL/scope on reload.
 await view('inbox');await page.locator('#metrics [data-status-filter="working"]').click();await view('archived');
 if(new URL(page.url()).searchParams.get('view')!=='archived'||new URL(page.url()).searchParams.has('filter')||await page.locator('#metrics').isVisible())throw Error('Archive URL or status-filter isolation is wrong');
 for(const archived of [target,archivedDone,archivedCritical])if(!await card(archived).isVisible())throw Error('Archive view omits '+archived.title);
 if(await page.locator('#board .card').count()!==3)throw Error('Archive view includes active or private cards');
 await page.reload();await card(target).waitFor();
 if(!await page.locator('[data-view="archived"].active').count()||await page.locator('#metrics').isVisible())throw Error('Archive selection did not survive reload');
 await page.locator('#scope-all').click();await card(privateArchived).waitFor();
 if(await page.locator('#board .card').count()!==4||await card(privateActive).count()||await card(working).count())throw Error('Combined archive does not contain exactly both archived scopes');
 await scopeCount('all',1);await page.reload();await card(privateArchived).waitFor();
 if(new URL(page.url()).searchParams.get('scope')!=='all'||new URL(page.url()).searchParams.get('view')!=='archived'||await page.locator('#metrics').isVisible())throw Error('Combined archive URL or hidden status filters did not survive reload');
 await page.locator('[data-scope="private"]').click();await card(privateArchived).waitFor();
 if(await page.locator('#board .card').count()!==1||await card(privateActive).count())throw Error('Private archive mixes active or team cards');
 await page.reload();await card(privateArchived).waitFor();
 const privateURL=new URL(page.url());if(privateURL.searchParams.get('view')!=='archived'||privateURL.searchParams.get('scope')!=='private')throw Error('Private archive URL was not preserved');
 const restorePrivate=card(privateArchived).locator(`[data-card-archive="${privateArchived.id}"]`);
 if(await restorePrivate.getAttribute('data-archived')!=='false')throw Error('Archived card button does not restore');
 await restorePrivate.click();await card(privateArchived).waitFor({state:'hidden'});await scopeCount('private',2);
 await view('inbox');await card(privateArchived).waitFor();if(await page.locator('#metrics').isHidden())throw Error('Status filters stay hidden after leaving the archive');
 await page.locator('#scope-all').click();await view('archived');
 await card(target).locator('.open').click();
 if(await page.locator('#reply').inputValue()!=='Entwurf bleibt im Archiv erhalten'||await page.locator('#archive-detail').getAttribute('data-archived')!=='false')throw Error('Archive detail lost draft or restore intent');
 await page.locator('#archive-detail').click();await page.locator('#detail').waitFor({state:'hidden'});await card(target).waitFor({state:'hidden'});
 await view('inbox');await card(target).waitFor();await scopeCount('team',1);await scopeCount('all',3);
 if(!await card(privateActive).isVisible()||!await card(privateArchived).isVisible())throw Error('Restore in combined scope lost active private cards');
 await page.reload();await card(target).waitFor();
 if(target.archived||privateArchived.archived||calls[1].archived!==false||calls[2].archived!==false)throw Error('Restore did not persist independently for team/private cards');

 // Failed archive leaves both the card and its open draft intact, with a visible error.
 await card(target).locator('.open').click();await page.locator('#reply').fill('Auch bei Fehlern bleibt dieser Entwurf');rejectArchive=true;
 await page.locator('#archive-detail').click();await page.locator('#toast').getByText('Synthetischer Archivfehler',{exact:true}).waitFor();
 if(!await page.locator('#detail').isVisible()||!await card(target).isVisible()||!await page.locator('#archive-detail').isEnabled()||await page.locator('#reply').inputValue()!=='Auch bei Fehlern bleibt dieser Entwurf')throw Error('Failed archive hid the card/dialog or lost the draft');
 if(target.archived||await page.evaluate(id=>data.cards.find(c=>c.id===id).archived,target.id))throw Error('Failed archive optimistically changed archived state');
 await page.locator('#reply').press('Escape');rejectArchive=false;
 await view('kanban');await card(working).locator(`[data-card-archive="${working.id}"]`).click();await card(working).waitFor({state:'hidden'});await count('working',0);
 await view('archived');await card(working).locator(`[data-card-archive="${working.id}"]`).click();await card(working).waitFor({state:'hidden'});
 await view('kanban');await card(working).waitFor();await count('working',1);
 const finalCards=await page.evaluate(()=>data.cards);
 for(const current of finalCards){if(JSON.stringify({status:current.status,needs_owner:current.needs_owner,unread:current.unread,replies:current.replies})!==originalState.get(current.id))throw Error('Archiving changed task status, attention, unread, or replies for '+current.id);}
 if(calls.length!==6||mutations.length!==6||mutations.some(path=>path!=='/api/archive')||calls.some(body=>Object.keys(body).sort().join(',')!=='archived,card,revision'))throw Error('Archive invoked another mutation or included status/send fields: '+JSON.stringify({calls,mutations}));
 await page.setViewportSize({width:375,height:812});await view('archived');
 if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error('Archive cards overflow mobile');
 fs.mkdirSync(path.join(root,'output'),{recursive:true});await page.screenshot({path:path.join(root,'output/archive-mobile.png'),fullPage:true});
 if(errors.length)throw Error(errors.join('; '));
 console.log(JSON.stringify({passed:true,checks:['archive excludes default views, projects, graph and counts','detail and card archive/restore with single dispatch','team/private and combined archive with reloadable URL','combined-scope restore and union attention counts','archive hides status filters only in archive','draft persistence and visible failure without removal','no task status/reply mutation or chat sends','mobile archive layout'],pageErrors:errors}));
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{await browser?.close();if(server.exitCode===null){const stopped=new Promise(resolve=>server.once('exit',resolve));server.kill('SIGTERM');await stopped;}fs.rmSync(state,{recursive:true,force:true});});
