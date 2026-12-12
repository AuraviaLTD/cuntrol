'use strict';
const $ = s => document.querySelector(s);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let data = {cards: []}, view = 'inbox', selected = null, selectedRevision = null, stream, sending = false, messageId = null, sentText = null;
const AREAS=['projekte','auravia','veit'];
let scope='all', statusFilter='all', priorityFilter='all', areaFilter='all', lowFoldOpen=false;
const statusFilters={all:'Alle',attention:'Braucht mich',working:'In Arbeit',waiting:'Wartet',unread:'Ungesehen'};
const viewNames={inbox:'inbox',kanban:'kanban',graph:'mindmap',mindmap:'mindmap',projects:'projects',telegram:'telegram',deployments:'deployments',orchestrator:'orchestrator',answered:'answered',changes:'changes',archived:'archived'};
function readLocation(){const params=new URLSearchParams(location.search);view=Object.hasOwn(viewNames,params.get('view'))?viewNames[params.get('view')]:'inbox';scope=['private','team'].includes(params.get('scope'))?params.get('scope'):'all';statusFilter=Object.hasOwn(statusFilters,params.get('filter'))?params.get('filter'):'all';if(['answered','changes','archived'].includes(view))statusFilter='all';priorityFilter=PRIORITY_LEVELS.includes(params.get('prio'))?params.get('prio'):'all';const prio=$('#priority-filter');if(prio)prio.value=priorityFilter;areaFilter=AREAS.includes(params.get('area'))?params.get('area'):'all';const area=$('#area-filter');if(area)area.value=areaFilter;}
function saveLocation(replace=false){const url=new URL(location.href);url.searchParams.set('view',view==='mindmap'?'graph':view);if(scope!=='all')url.searchParams.set('scope',scope);else url.searchParams.delete('scope');if(statusFilter!=='all')url.searchParams.set('filter',statusFilter);else url.searchParams.delete('filter');if(priorityFilter!=='all')url.searchParams.set('prio',priorityFilter);else url.searchParams.delete('prio');if(areaFilter!=='all')url.searchParams.set('area',areaFilter);else url.searchParams.delete('area');if(url.href!==location.href)history[replace?'replaceState':'pushState'](null,'',url);}
function navigate(nextView,nextScope=scope){view=nextView;scope=nextScope;if(['answered','changes','archived'].includes(view))statusFilter='all';saveLocation();render();}
function selectStatus(next){if(!Object.hasOwn(statusFilters,next))return;statusFilter=next===statusFilter?'all':next;if(['answered','changes','archived'].includes(view))view='inbox';saveLocation();render();$('#metrics [data-status-filter="'+next+'"]')?.focus({preventScroll:true});}
readLocation();
window.addEventListener('popstate',()=>{readLocation();$('#project-filter').value='';$('#search').value='';$('#more-nav').open=false;if(!$('#workspace').hidden)render();});
const inScope=(c,selectedScope=scope)=>selectedScope==='all'||(c.visibility==='private'?'private':'team')===selectedScope;
// Areas (cuntrol/areas.py): who may see a card. Members get only theirs from the server.
const inArea=c=>areaFilter==='all'||(c.area||'veit')===areaFilter;
const scopedCards=()=>data.cards.filter(c=>inScope(c)&&inArea(c)&&(view==='archived'?c.archived:!c.archived));
const archiving=new Set();
const updatedBlocks=new Map();
const actionRequests = new Set();
const actionDeliveryRequests = new Set();
const codexRequestSends=new Map();
let disposeGraph=null;
const labels = {'To-Do':'Als Nächstes','In Progress':'In Arbeit','Waiting':'Wartet','BLOCKER':'Blockiert','Done':'Erledigt','Failed':'Fehlgeschlagen'};
const delivery = {queued:'Wartet auf Verbindung',sending:'Wird zugestellt …',delivered:'Von Codex angenommen',blocked:'Noch nicht zugestellt',unknown:'Zustellung unklar',demo:'Demo-Antwort gespeichert',superseded:'Durch spätere Antwort ersetzt'};
// "Für mich" is an assignment inbox. Internal blockers and deadlines remain
// visible in project views, but do not become owner decisions by status alone.
const isAttention = c => c.id?.startsWith('paperclip-') ? c.id.startsWith('paperclip-attention-') && c.needs_owner && c.status !== 'Done' : !hasActiveWork(c) && (c.needs_owner === true || hasRuntimeRequest(c));
const isOpen = c => c.status !== 'Done';
const ownerUnavailable=c=>['archived','removed'].includes(c?.owner_state);
// Paperclip cards use their native execution feed and reply transport. The
// default Desktop "unknown" placeholder is not an assigned Codex chat.
const codexRuntime=c=>!c?.id?.startsWith('paperclip-')&&c?.codex&&typeof c.codex==='object'?c.codex:null;
// "unavailable" is a known fact (nothing accepts the Desktop connection), so it
// wins over the generic stale marker that it also carries for older readers.
function runtimeState(c){const r=codexRuntime(c);return !r?null:r.state==='unavailable'?'unavailable':r.stale?'stale':r.state||'unknown';}
// The published card state remains meaningful when live Codex telemetry is
// delayed, stale, or temporarily unavailable.  Runtime activity can add the
// working marker, but must never hide an explicit "In Progress" checkpoint.
function hasActiveWork(c){
 const r=codexRuntime(c),state=runtimeState(c);if(r&&state==='active'&&r.active_for_card!==false)return true;
 // An explicit attention group says that one owner-level run resolves the same
 // user decision on every grouped card. Share only the activity marker here;
 // runtime text and requests stay protected by their exact card binding.
 if(c.attention_group&&(state==='active'||data.cards.some(peer=>peer.id!==c.id&&peer.attention_group===c.attention_group&&peer.visibility===c.visibility&&runtimeState(peer)==='active')))return true;
 return false;
}
function isWorking(c){
 if(c.source_error&&c.id?.startsWith('paperclip-'))return false;
 if(c.id?.startsWith('paperclip-issue-')&&c.paperclip_execution)return c.paperclip_execution==='running';
 if(c.goal_primary)return c.goal.work_state==='running';
 const r=codexRuntime(c),state=runtimeState(c);return hasActiveWork(c)||(c.status==='In Progress'&&(!r||['unknown','stale','unavailable'].includes(state)));
}
function cardCodexRequests(c){return (codexRuntime(c)?.requests||[]).filter(request=>request.request_scope!=='owner');}
function ownerCodexRequests(c){const r=codexRuntime(c);return [...(r?.owner_requests||[]),...(r?.requests||[]).filter(request=>request.request_scope==='owner')].filter((request,index,all)=>all.findIndex(other=>other.id===request.id&&other.revision===request.revision)===index);}
function isWaiting(c){return hasRuntimeRequest(c)||c.status==='Waiting';}
function hasRuntimeRequest(c){const r=codexRuntime(c);return !!r&&!r.stale&&['waiting_input','waiting_approval'].includes(r.state)&&cardCodexRequests(c).some(request=>!['accepted','delivered','completed'].includes(request.response?.state));}
const runtimeLabels={active:'Codex arbeitet',waiting_input:'Codex hat eine Rückfrage',waiting_approval:'Codex wartet auf Freigabe',idle:'Codex bereit',failed:'Codex-Fehler',interrupted:'Codex unterbrochen',unknown:'Codex-Status unbekannt',stale:'Codex-Stand nicht aktuell',unavailable:'Codex Desktop nicht verbunden'};
function workingIndicator(c){return isWorking(c)?`<svg class="working-indicator" viewBox="0 0 24 24" role="img" aria-label="${codexRuntime(c)?'Zuständige Aufgabe arbeitet':'In Arbeit laut letzter Projektmeldung'}"><circle class="working-track" cx="12" cy="12" r="8"/><circle class="working-spinner" cx="12" cy="12" r="8" pathLength="100"/></svg>`:'';}
function nodeSymbol(c,project=false){
 if(!c)return project?'project':'task';
 if(project)return 'project';
 const r=codexRuntime(c),requests=r&&!r.stale?cardCodexRequests(c).filter(q=>!['accepted','delivered','completed'].includes(q.response?.state)):[];
 if(requests.some(q=>q.kind==='user_input')||(c.choices?.length&&isAttention(c)))return 'question';
 if(requests.length)return 'action';
 if(isWorking(c))return 'task';
 if(c.needs_owner)return 'action';
 if(c.status==='BLOCKER')return 'waiting';
 if(isWaiting(c))return 'waiting';
 if(c.status==='Done'||(r?.content_scope==='card'&&r.result?.text))return 'result';
 return project?'project':'task';
}
const symbolLabels={question:'Rückfrage oder Entscheidung',action:'Deine Freigabe oder Aktion nötig',waiting:'Wartet',result:'Ergebnis vorhanden',task:'Aufgabe',project:'Projekt'};
// All symbols share a fixed box; changing status never changes graph geometry.
const symbolPaths={question:'M-3-3.5a3 3 0 0 1 6 0c0 2-3 2-3 4M0 4v.1',action:'M0-5v6M0 4v.1',waiting:'M0-5a5 5 0 1 0 0 10a5 5 0 1 0 0-10M0-3v3l2 1.5',result:'M-4 0l2.5 3L4-4',task:'M-3.5-5h7v10h-7zM-1.5-2h3M-1.5 1h3',project:'M-5-3h4l1-2h5v9H-5z'};
function symbolSVG(kind){return `<svg class="status-symbol" viewBox="-8 -8 16 16" aria-hidden="true"><path d="${symbolPaths[kind]||symbolPaths.task}"/></svg>`;}
function runtimeLabel(c){
 const r=codexRuntime(c);if(!r)return '';
 const state=runtimeState(c),owner=r.thread_title||r.title||c.owner_title||'Zuständige Codex-Aufgabe',unbound=r.active_for_card===false||r.content_scope!=='card';
 const ownerVerbs={active:'arbeitet',waiting_input:'wartet',waiting_approval:'wartet',idle:'ist bereit',failed:'hat einen Fehler',interrupted:'wurde unterbrochen',unknown:'– Status unbekannt',stale:'– Stand nicht aktuell',unavailable:'– Codex Desktop nicht verbunden'};
 return unbound?owner+' '+(ownerVerbs[state]||ownerVerbs.unknown):runtimeLabels[state]||runtimeLabels.unknown;
}
function runtimeLine(c){
 const r=codexRuntime(c);if(!r)return '';
 const state=runtimeState(c),unbound=r.active_for_card===false||r.content_scope!=='card',label=runtimeLabel(c);
 return `<p class="codex-status ${esc(unbound?'owner-status':state)}" data-codex-state="${esc(state)}" title="${r.observed_at?'Codex beobachtet: '+esc(timestamp(r.observed_at).toLocaleString('de-DE')):esc(r.reason||'Noch kein bestätigter Laufzeitstand')}">${unbound?'':symbolSVG(nodeSymbol(c,c.kind==='Project'))}<span>${esc(label)}</span>${r.observed_at?timeTag(r.observed_at):''}</p>`;
}
function localDay(value=new Date()){const d=new Date(value);return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;}
function isDueCritical(c){if(!isOpen(c)||c.urgency!=='critical'||cardPriority(c)!=='urgent')return false;if(!c.due_at)return Boolean(c.due_on&&c.due_on<=localDay());const due=new Date(c.due_at);return !Number.isNaN(due.getTime())&&localDay(due)<=localDay();}
function urgencyBadge(c){if(!isOpen(c))return '';const level=cardPriority(c),hand=c.priority_manual?' · von Hand gesetzt':'';if(level==='low')return `<span class="urgency-badge low" title="Priorität Egal${hand}">Egal${c.priority_manual?' ✋':''}</span>`;if(level!=='urgent')return '';return `<span class="urgency-badge ${c.urgency==='critical'?'critical':'urgent'} ${isDueCritical(c)?'today-critical':''}" title="Priorität Dringend${hand}">${isDueCritical(c)?'Heute kritisch':c.urgency==='critical'?'Kritisch':'Dringend'}${c.priority_manual?' ✋':''}</span>`;}
function deadline(c){if(!c.due_at){if(!c.due_on||!/^\d{4}-\d{2}-\d{2}$/.test(c.due_on))return '';const [year,month,day]=c.due_on.split('-').map(Number),due=new Date(year,month-1,day),overdue=isOpen(c)&&c.due_on<localDay();return `<p class="deadline ${overdue?'overdue':''}">${overdue?'Gemeldetes Fristdatum überschritten':'Gemeldetes Fristdatum'}: <time datetime="${esc(c.due_on)}" data-deadline>${esc(due.toLocaleDateString('de-DE'))}</time> · Uhrzeit nicht angegeben</p>`;}const due=new Date(c.due_at);if(Number.isNaN(due.getTime()))return '';const overdue=isOpen(c)&&due.getTime()<Date.now();return `<p class="deadline ${overdue?'overdue':''}">${overdue?'Frist überschritten':'Frist'}: <time datetime="${esc(c.due_at)}" data-deadline title="${esc(due.toLocaleString('de-DE',{dateStyle:'full',timeStyle:'long'}))}">${esc(due.toLocaleString('de-DE',{dateStyle:'medium',timeStyle:'short'}))}</time></p>`;}
// 3 today critical, 2 critical, 1 urgent, 0 normal, -1 low ("Egal", also when set by hand).
function urgencyRank(c){if(!isOpen(c))return 0;const level=cardPriority(c);return level==='low'?-1:level!=='urgent'?0:isDueCritical(c)?3:c.urgency==='critical'?2:1;}
let lastLocalDay=localDay();
// A native interaction stays the same question when its source context changes.
function unresolvedNativeReply(c){return c?.id?.startsWith('paperclip-attention-issue_thread_interaction-')?(c.replies||[]).find(r=>['sending','queued','unknown'].includes(r.state)):null;}
function currentReply(c){return unresolvedNativeReply(c)||(c.replies||[]).find(r=>r.revision===c.revision);}
function isAnswered(c){const latest=currentReply(c);return latest?.state==='delivered'||(data.demo&&latest?.state==='demo');}
function answerIsPending(c){return ['sending','queued'].includes(currentReply(c)?.state);}
function answerWasSubmitted(c){return ['sending','queued','unknown','delivered'].includes(currentReply(c)?.state)||(data.demo&&currentReply(c)?.state==='demo');}
const passiveLifetime=24*60*60*1000;
function hasImmediateAction(c){return (c.actions||[]).some(action=>action?.kind&&action.kind!=='open_task');}
function isPassiveCard(c){return !isAttention(c)&&!isWorking(c)&&!hasRuntimeRequest(c)&&!answerIsPending(c)&&!hasImmediateAction(c);}
function passiveProgress(c){
 if(!isPassiveCard(c))return null;
 const verified=new Date(c.verified_at).getTime();if(!Number.isFinite(verified))return null;
 return Math.max(0,(Date.now()-verified)/passiveLifetime);
}
function passiveStep(progress){return Math.min(23,Math.max(0,Math.floor(progress*24)));}
function passiveExpired(c){const progress=passiveProgress(c);return progress!==null&&progress>=1;}
function actionableChoices(c){
 return c.needs_owner ? (c.choices||[]) : [];
}
const attentionKey=c=>(c.visibility==='private'?'private:':'team:')+(hasRuntimeRequest(c)&&c.thread_id?'codex:'+c.thread_id:c.attention_group||c.id);
function attentionCards(cards){
 const items=cards.filter(c=>(isOpen(c)||hasRuntimeRequest(c))&&isAttention(c)).sort((a,b)=>urgencyRank(b)-urgencyRank(a)),tasks=items.filter(c=>c.kind!=='Project'),keys=new Set();
 return items.filter(c=>{
  if((isAnswered(c)||answerIsPending(c))&&!isDueCritical(c)&&!hasRuntimeRequest(c))return false;
  if(c.kind==='Project'&&tasks.some(t=>(t.visibility==='private')===(c.visibility==='private')&&((t.thread_id===c.thread_id&&t.project===c.project)||(c.attention_group&&t.attention_group===c.attention_group))&&(!isDueCritical(c)||isDueCritical(t))))return false;
  const key=attentionKey(c);if(keys.has(key))return false;keys.add(key);return true;
 });
}
// "Für mich" in three parts, like Attention.forMe (Android) and Attention.for_me (questions.py):
// now = not seen since the last change, plus live Codex requests (a task is blocked on them right now, seen or not);
// later = the rest once seen; archived = archived ones not also open.
// Only `now` counts and rings; a new revision makes a card unread, so it moves back up by itself.
function forMeSplit(cards,archivedCards=[]){
 const open=attentionCards(cards.filter(c=>!c.archived)),keys=new Set(open.map(attentionKey));
 const now=c=>c.unread||hasRuntimeRequest(c);
 return {now:open.filter(now),later:open.filter(c=>!now(c)),archived:attentionCards(archivedCards.filter(c=>c.archived)).filter(c=>!keys.has(attentionKey(c)))};
}
const forLater={open:false,archive:false};
function laterSection({later,archived}){
 if(!later.length&&!archived.length)return '';
 return `<details class="for-later" data-for-later="open"${forLater.open?' open':''}><summary class="section-label">Für später <small>${later.length+archived.length} gesehen oder archiviert</small></summary>${later.length?`<div class="grid">${later.map(card).join('')}</div>`:''}${archived.length?`<details class="for-later-archive" data-for-later="archive"${forLater.archive?' open':''}><summary class="section-label">Archiv <small>${archived.length}</small></summary><div class="grid">${archived.map(card).join('')}</div></details>`:''}</details>`;
}

const timestamp = value => new Date(value==null||value===''?NaN:typeof value === 'number'?value*1000:value);
let relativeFormat = new Intl.RelativeTimeFormat(window.cuntrolI18n.locale(),{numeric:'auto'});
function relativeTime(value){
 const d=timestamp(value);if(Number.isNaN(d.getTime()))return 'Zeitpunkt fehlt';
 const seconds=(d.getTime()-Date.now())/1000,age=Math.abs(seconds);
 if(age<45)return 'gerade eben';
 for(const [unit,size] of [['year',31536000],['month',2592000],['week',604800],['day',86400],['hour',3600],['minute',60]]){
  if(age>=size||unit==='minute')return relativeFormat.format(Math.round(seconds/size),unit);
 }
}
function timeTag(value){const d=timestamp(value);if(Number.isNaN(d.getTime()))return '<span>Zeitpunkt fehlt</span>';const absolute=d.toLocaleString(window.cuntrolI18n.locale(),{dateStyle:'full',timeStyle:'long'});return `<time datetime="${d.toISOString()}" title="${esc(absolute)}">${esc(relativeTime(value))}</time>`;}
function updateTimes(){
 document.querySelectorAll('time[datetime]:not([data-deadline])').forEach(el=>{el.textContent=relativeTime(el.dateTime);});
 let expired=false;document.querySelectorAll('.card[data-passive-since]').forEach(card=>{const age=(Date.now()-Number(card.dataset.passiveSince))/passiveLifetime;if(age>=1)expired=true;else{const before=Number(card.dataset.passiveStep),after=passiveStep(age);if(before!==after){card.classList.remove(`passive-age-${before}`);card.classList.add(`passive-age-${after}`);card.dataset.passiveStep=String(after);}}});
 if(expired||lastLocalDay!==localDay()){lastLocalDay=localDay();if(!$('#workspace').hidden)render();}
}
setInterval(updateTimes,30000);

function notify(text,action){
 const toast=$('#toast'),token=(notify.token||0)+1;notify.token=token;clearTimeout(notify.timer);toast.replaceChildren();
 const message=document.createElement('span');message.textContent=text;toast.append(message);
 if(action){const button=document.createElement('button');button.type='button';button.className='toast-action';button.textContent=action.label;button.addEventListener('click',async()=>{if(notify.token!==token)return;button.disabled=true;clearTimeout(notify.timer);await action.run();},{once:true});toast.append(button);}
 toast.hidden=false;notify.timer=setTimeout(()=>{if(notify.token===token)toast.hidden=true;},action?10000:5000);
}
let sessionRequired=false,recoveryTimer=null,recoveryAttempt=0;
function apiError(message,status=0,code='network_error'){return Object.assign(new Error(message),{status,code});}
async function requestAPI(path,serialized,csrf=''){
 const controller=serialized===undefined?new AbortController():null,timer=controller?setTimeout(()=>controller.abort(),10000):null;
 try{
  const response=await fetch('/api/'+path,{method:serialized===undefined?'GET':'POST',headers:serialized===undefined?{}:{'Content-Type':'application/json','X-Cuntrol-CSRF':csrf},body:serialized,signal:controller?.signal});
  let result;try{result=await response.json();}catch{throw apiError(response.status===401?'Bitte melde dich erneut an.':'Der Server hat noch keine gültige Antwort geliefert.',response.status,response.status===401?'session_required':'invalid_response');}
  if(!response.ok)throw apiError(typeof result?.error==='string'?result.error:'Die Anfrage konnte nicht abgeschlossen werden.',response.status,result?.code||'request_failed');
  return result;
 }catch(error){if(error.status!==undefined)throw error;throw apiError('Die Verbindung ist unterbrochen.');}
 finally{clearTimeout(timer);}
}
window.cuntrolCsrf=()=>data.csrf||'';
async function api(path,body){
 const serialized=body===undefined?undefined:JSON.stringify(body);let csrf=data.csrf||'';
 try{
  for(let attempt=0;attempt<2;attempt++){
   try{return await requestAPI(path,serialized,csrf);}
   catch(error){
    // This explicit server rejection is guaranteed to precede any mutation.
    if(serialized===undefined||attempt!==0||error.status!==403||error.code!=='csrf_expired')throw error;
    const fresh=await requestAPI('snapshot');
    if(typeof fresh?.csrf!=='string'||!fresh.csrf)throw apiError('Der Sitzungsschutz konnte noch nicht erneuert werden.',200,'invalid_response');
    csrf=fresh.csrf;
    // Security-only fetch: never apply a parallel snapshot over the serialized
    // UI stream, change a draft revision, or await the in-flight refresh here.
    resync();
   }
  }
 }catch(error){
  if(error.status===401)requireSession(error);
  else if(!error.status||error.status>=500||error.code==='invalid_response')recoverConnection();
  throw error;
 }
}
window.cuntrolApi=api;
let refreshPromise=null,refreshQueued=false,loadedFrontendVersion=null,pendingFrontendVersion=null,reloadTimer=null,reloading=false;
function saveViewForReload(){
 disposeGraph?.();disposeGraph=null;
 sessionStorage.setItem('cuntrol:resume-view',JSON.stringify({url:location.href,search:$('#search').value,project:$('#project-filter').value,scrollX,scrollY,cameras:[...graphCameras]}));
}
function maybeReloadFrontend(){
 clearTimeout(reloadTimer);
 if(!pendingFrontendVersion||reloading)return;
 const active=document.activeElement,busy=sending||actionRequests.size||actionDeliveryRequests.size||[...codexRequestSends.values()].some(r=>r.state==='sending')||archiving.size||document.querySelector('dialog[open]')||active?.matches('input,textarea,select,[contenteditable="true"]');
 if(busy){reloadTimer=setTimeout(maybeReloadFrontend,1000);return;}
 reloading=true;saveViewForReload();location.reload();
}
function noteFrontendVersion(version){
 if(!version)return;
 if(!loadedFrontendVersion){loadedFrontendVersion=version;return;}
 if(version===loadedFrontendVersion){pendingFrontendVersion=null;return;}
 pendingFrontendVersion=version;clearTimeout(reloadTimer);reloadTimer=setTimeout(maybeReloadFrontend,1000);
}
let resumeView=null;
try{resumeView=JSON.parse(sessionStorage.getItem('cuntrol:resume-view'));sessionStorage.removeItem('cuntrol:resume-view');if(resumeView?.url!==location.href)resumeView=null;if(resumeView)for(const [key,camera] of resumeView.cameras||[])graphCameras.set(key,camera);}catch{resumeView=null;}
function resultSignature(card){return JSON.stringify((card.attachments||[]).filter(a=>['image','video','file','metrics','table'].includes(a.type)));}
function noteMeaningfulCardUpdates(previousCards,nextCards,wasHidden){
 updatedBlocks.clear();
 if(wasHidden||!previousCards.length)return;
 const previousById=new Map(previousCards.map(card=>[card.id,card]));
 for(const nextCard of nextCards){
  const previousCard=previousById.get(nextCard.id);if(!previousCard)continue;
  const before=cardTextParts(previousCard),after=cardTextParts(nextCard),blocks=new Set();
  for(const key of ['outcome','waiting','next'])if(before[key]!==after[key])blocks.add(key);
  if(JSON.stringify([previousCard.mail_preview,previousCard.mail_from,previousCard.mail_to,previousCard.mail_subject,previousCard.mail_status,previousCard.details])!==JSON.stringify([nextCard.mail_preview,nextCard.mail_from,nextCard.mail_to,nextCard.mail_subject,nextCard.mail_status,nextCard.details]))blocks.add('mail');
  if(resultSignature(previousCard)!==resultSignature(nextCard))blocks.add('results');
  if(blocks.size)updatedBlocks.set(nextCard.id,blocks);
 }
}
function renderIntakeHealth(){
 const intake=$('#intake-health'),health=data.intake_health;intake.hidden=!health;intake.textContent=health?.message||'';intake.className=health?.state==='warning'?'notice':'hint';
 const due=health?.pending_dispatch_due_at,date=new Date(due*1000);
 if(health?.state==='info'&&health.pending>0&&health.active_batches===0&&typeof due==='number'&&Number.isFinite(due)&&due>Date.now()/1000&&!Number.isNaN(date.getTime())){
  const time=document.createElement('time');time.dateTime=date.toISOString();time.textContent=date.toLocaleString(window.cuntrolI18n.locale(),{dateStyle:'medium',timeStyle:'short'});
  intake.append(' '+(window.cuntrolI18n.language==='en'?'Earliest processing':'Früheste Bearbeitung')+': ',time,'.');
 }
}
function applySnapshot(fresh){
 if(!fresh||!Array.isArray(fresh.cards))throw apiError('Der Arbeitsraum konnte noch nicht gelesen werden.',200,'invalid_response');
 const previousData=data,previousRevision=selectedRevision,wasHidden=$('#workspace').hidden;
 if(fresh.instance_id===data.instance_id&&Number.isFinite(fresh.version)&&Number.isFinite(data.version)&&fresh.version<data.version)return;
 const changed=fresh.instance_id!==data.instance_id||fresh.version!==data.version,previous=data.cards.find(c=>c.id===selected);
 fresh.cards=canonicalProjectCards(fresh.cards);
 try{
 if(changed)noteMeaningfulCardUpdates(data.cards,fresh.cards,wasHidden);else updatedBlocks.clear();
 data=fresh;
 renderIntakeHealth();
 const autonomy=$('#autonomy-health');autonomy.hidden=data.autonomy_health?.state!=='warning';autonomy.textContent=data.autonomy_health?.message||'';
 $('#workspace').hidden=false;if(data.user?.owner!==false){window.machineTelemetry?.start();window.usageTelemetry?.start();}$('#pair-device').hidden=!data.pairing_enabled;$('#devices-open').hidden=false;$('#login').hidden=true;$('#workspace-title').textContent=data.title;$('#demo').hidden=!data.demo;$('#source-error').hidden=!data.source_error&&!data.thread_error&&!data.paperclip_projection_health;$('#source-error').textContent=data.source_error||data.thread_error||data.paperclip_projection_health?.message||'';
 if(changed){
  if(resumeView){$('#search').value=resumeView.search||'';const option=document.createElement('option');option.value=resumeView.project||'';$('#project-filter').append(option);$('#project-filter').value=option.value;}
  const current=data.cards.find(c=>c.id===selected),removed=$('#detail').open&&(!current||Boolean(previous?.archived)!==Boolean(current.archived));
  render();
  if(removed)closeDialog($('#detail'));
  if($('#detail').open&&current)renderDetail(current);
  updatedBlocks.clear();
  if(removed){$('#board').focus({preventScroll:true});notify(!current?'Die Karte wurde entfernt. Dein Entwurf bleibt gespeichert.':current.archived?'Die Karte wurde archiviert. Dein Entwurf bleibt gespeichert.':'Die Karte wurde wiederhergestellt. Dein Entwurf bleibt gespeichert.');}
  if(resumeView){window.scrollTo(resumeView.scrollX||0,resumeView.scrollY||0);resumeView=null;}
 }
 noteFrontendVersion(fresh.frontend_version);
 }catch(error){
  // Keep the last good data version eligible for the next render, including a
  // retry of the exact same snapshot after a transient rendering failure.
  data=previousData;selectedRevision=previousRevision;$('#workspace').hidden=wasHidden;
  updatedBlocks.clear();
  if(wasHidden){window.machineTelemetry?.stop();window.usageTelemetry?.stop();}
  else try{render();const previousCard=data.cards.find(c=>c.id===selected);if($('#detail').open&&previousCard)renderDetail(previousCard);}catch{}
  throw error;
 }
}
function refresh(){
 refreshQueued=true;
 if(refreshPromise)return refreshPromise;
 refreshPromise=(async()=>{
  while(refreshQueued){refreshQueued=false;applySnapshot(await api('snapshot'));connectionRecovered();}
  if(!stream||stream.readyState===EventSource.CLOSED)connect();
 })().catch(error=>{if(error.status===401)requireSession(error);else recoverConnection();throw error;}).finally(()=>{refreshPromise=null;$('#retry-connection').disabled=false;});
 return refreshPromise;
}
function connectionStatus(live,label){$('#connection').classList.toggle('live',live);$('#connection').title=label;$('#connection').setAttribute('aria-label',label);$('#connection-label').textContent=label;}
function requireSession(error){
 sessionRequired=true;clearTimeout(recoveryTimer);recoveryTimer=null;stream?.close();stream=null;window.machineTelemetry?.stop();window.usageTelemetry?.stop();
 if($('#detail').open)closeDialog($('#detail'));
 $('#workspace').hidden=true;$('#login').hidden=false;$('#connection-recovery').hidden=true;
 connectionStatus(false,'Privater Zugang erforderlich');
 if(error?.code==='invalid_access_token'){$('#login-error').textContent='Der Zugangsschlüssel ist nicht gültig.';$('#login-error').hidden=false;}
}
function recoverConnection(){
 connectionStatus(false,'Verbindung wird wiederhergestellt');$('#connection-recovery').hidden=false;
 $('#recovery-message').textContent=$('#workspace').hidden?'Verbindung wird wiederhergestellt. Dein Arbeitsraum wird automatisch geladen.':'Verbindung wird wiederhergestellt. Der letzte Stand und deine Entwürfe bleiben erhalten.';
 if(recoveryTimer||sessionRequired||document.hidden)return;
 const delay=[2000,4000,8000,15000][Math.min(recoveryAttempt++,3)];
 recoveryTimer=setTimeout(()=>{recoveryTimer=null;resync();},delay);
}
function connectionRecovered(){
 sessionRequired=false;recoveryAttempt=0;clearTimeout(recoveryTimer);recoveryTimer=null;$('#connection-recovery').hidden=true;$('#login-error').hidden=true;
 connectionStatus(stream?.readyState===EventSource.OPEN,stream?.readyState===EventSource.OPEN?'Verbunden':'Aktueller Stand geladen');
}
function resync(force=false){if(document.hidden||(sessionRequired&&!force))return;refresh().catch(()=>{});}
function connect(){
 stream?.close();stream=new EventSource('/api/events');
 stream.onopen=()=>{if(!$('#connection-recovery').hidden)return resync();connectionStatus(true,'Verbunden');resync();};
 stream.onmessage=()=>resync();stream.onerror=()=>{recoverConnection();resync();};
}
// Deterministic read-only recovery covers a sleeping tab or a silent SSE proxy gap.
for(const event of ['online','focus','pageshow'])window.addEventListener(event,()=>resync(true));
document.addEventListener('visibilitychange',()=>resync(true));
$('#retry-connection').onclick=()=>{$('#retry-connection').disabled=true;resync(true);};
setInterval(resync,15000);
// Search: every word must appear in title, project, text, next step, source, id, mail or results (cardfilter.js).
// `source`: the cards to filter; "Für mich" passes its archived part separately (forMeSplit).
function baseFiltered(source=scopedCards()){const terms=searchTerms($('#search').value),project=$('#project-filter').value;return filterPriority(source,priorityFilter).filter(c=>(!project||c.project===project)&&matchesSearch(cockpitSearchText(c),terms));}
const filtersActive=()=>Boolean($('#search').value.trim()||$('#project-filter').value||priorityFilter!=='all');
function filterStatus(cards,filter=statusFilter){
 if(filter==='attention')return attentionCards(cards);
 if(filter==='working')return cards.filter(isWorking);
 if(filter==='waiting')return cards.filter(c=>(isOpen(c)||hasRuntimeRequest(c))&&isWaiting(c));
 if(filter==='unread')return cards.filter(c=>c.unread);
 return cards;
}
function visibleBase(){const cards=baseFiltered();return view==='mindmap'?cards.filter(graphVisibleCard):view==='inbox'?cards.filter(c=>!c.id?.startsWith('paperclip-issue-')&&!passiveExpired(c)):cards;}
function filtered(){return filterStatus(visibleBase());}
function renderStatusFilters(){
 const base=visibleBase();
 const focused=document.activeElement?.closest('#metrics button[data-status-filter]')?.dataset.statusFilter;
 $('#metrics').innerHTML=Object.entries(statusFilters).map(([key,label])=>`<button type="button" class="metric ${key==='attention'?'attention':''}" data-status-filter="${key}" aria-pressed="${statusFilter===key}" title="${key==='all'?'Statusfilter aufheben':label+' im gewählten Bereich anzeigen'}"><span>${label}</span>${key==='all'?'':`<b>${filterStatus(base,key).filter(c=>key!=='attention'||!isLowPriority(c)).length}</b>`}</button>`).join('');
 if(focused)$('#metrics [data-status-filter="'+focused+'"]')?.focus({preventScroll:true});
}
const copyKey = text => String(text||'').toLocaleLowerCase('de').replace(/[\s.,;:!?–—-]+/g,' ').trim();
const expandedCardSteps=new Set();
function cardStep(c,text,field='next'){
 if(text.length<=1000)return esc(text);
 const prefix=text.slice(0,420),boundary=prefix.lastIndexOf(' '),preview=prefix.slice(0,boundary>300?boundary:420)+' …';
 const key=field==='next'?c.id:JSON.stringify([c.id,field]),expand=field==='waiting'?'Vollständigen Wartegrund anzeigen':'Vollständigen nächsten Schritt anzeigen',collapse=field==='waiting'?'Wartegrund einklappen':'Nächsten Schritt einklappen';
 return `<details class="card-long-step" data-card-step="${esc(key)}" ${expandedCardSteps.has(key)?'open':''}><summary><span class="step-preview">${esc(preview)}</span><span class="hint step-expand">${expand}</span><span class="hint step-collapse">${collapse}</span></summary><p>${esc(text)}</p></details>`;
}
function cardText(c){
 const parts=cardTextParts(c),highlight=updatedBlocks.get(c.id)||new Set(),flash=key=>highlight.has(key)?' card-update-highlight':'';
 return `${parts.outcome?`<p class="summary${flash('outcome')}">${esc(parts.outcome)}</p>`:''}${parts.waiting?`<div class="waiting${flash('waiting')}"><strong>Worauf es wartet</strong>${cardStep(c,parts.waiting,'waiting')}</div>`:''}${parts.next?`<div class="next${flash('next')}"><strong>Nächster Schritt</strong>${cardStep(c,parts.next)}</div>`:''}`;
}
document.addEventListener('toggle',event=>{const step=event.target;if(!step.matches?.('details[data-card-step]'))return;if(step.open)expandedCardSteps.add(step.dataset.cardStep);else expandedCardSteps.delete(step.dataset.cardStep);},true);
// A card that needs Veit already says so ("Braucht dich"): a wait that names only him is left out.
// Same rule as ownerOnlyWait in android/core/src/main/kotlin/lol/cuntrol/core/Waiting.kt.
const ownerNames=new Set(['veit','veit nachtmann','owner','project owner','du','dich','dir']);
function ownerOnlyWait(c){const w=String(c.waiting_on||'').trim();return c.needs_owner===true&&(ownerNames.has(w.replace(/\.+$/,'').toLowerCase())||(/^deine (antwort|entscheidung|freigabe)\b/i.test(w)&&w.length<=100&&!/[.!?]\s+\S/.test(w)));}
// A short notify question is its own title: the summary under it would say the same again.
function repeatsTitle(c){return !!c.title&&copyKey(c.outcome)===copyKey(c.title);}
function cardTextParts(c){
 const waiting=ownerOnlyWait(c)?'':String(c.waiting_on||'').trim();
 const next=copyKey(c.next)===copyKey(waiting)?'':String(c.next||'').trim();
 const repeated=new Set([waiting,next].filter(Boolean).flatMap(t=>[t,...t.split(/(?<=[.!?])\s+/)]).map(copyKey));
 // Sentences repeated by the next step or wait are left out per line, so the writer's line breaks and paragraphs stay.
 const outcome=repeatsTitle(c)?'':String(c.outcome||'').replace(/\r\n?/g,'\n').split('\n').map(line=>line.split(/(?<=[.!?])[ \t]+/).filter(t=>!repeated.has(copyKey(t))).join(' ').trimEnd()).join('\n').replace(/\n{3,}/g,'\n\n').trim();
 return {outcome,waiting,next};
}
function sourceLink(c,compact=false){
 if(!c.source_url||c.id?.startsWith('paperclip-'))return '';
 let gmail=false;try{gmail=new URL(c.source_url).hostname==='mail.google.com';}catch{return '';}
 const label=window.cuntrolI18n.t(gmail?'gmailOpen':'sourceOpen');
 return `<a class="source-link${compact?' compact':''}" href="${esc(c.source_url)}" target="_blank" rel="noopener noreferrer" aria-label="${esc(c.title)}: ${esc(label)}">${esc(label)} ↗</a>`;
}
function mailPreview(c,detail=false){
 if(!c.mail_preview)return '';
 const flash=updatedBlocks.get(c.id)?.has('mail')?' card-update-highlight':'';
 const structured=c.mail_from&&c.mail_to&&c.mail_subject&&c.mail_status,status=structured?(uiText('mailStatus'+c.mail_status[0].toUpperCase()+c.mail_status.slice(1))||c.mail_status):'';
 const metadata=structured?`<dl><div><dt>${esc(uiText('mailFrom'))}</dt><dd>${esc(c.mail_from)}</dd></div><div><dt>${esc(uiText('mailTo'))}</dt><dd>${esc(c.mail_to)}</dd></div><div><dt>${esc(uiText('mailSubject'))}</dt><dd>${esc(c.mail_subject)}</dd></div><div><dt>${esc(uiText('mailStatus'))}</dt><dd><span class="mail-status status-${esc(c.mail_status)}">${esc(status)}</span></dd></div></dl>`:'';
 return `<section class="mail-preview${structured?' structured-mail':''}${detail?' detail-mail-preview':''}" aria-label="${esc(uiText(structured?'mailDraft':'mailContent'))}"><strong>${esc(uiText(structured?'mailDraft':'mailContent'))}</strong>${metadata}<p class="mail-body ${flash.trim()}">${esc(c.mail_preview)}</p></section>`;
}
function paperclipDetailLinks(text,source){
 let html='',offset=0;
 for(const match of text.matchAll(/\[([^\]\n]{1,500})\]\(([^()\s]{1,2000})\)/g)){
  html+=esc(text.slice(offset,match.index));
  let href='';
  try{
   const base=new URL(source),url=new URL(match[2],base);
   if(url.protocol==='https:'&&!url.username&&!url.password&&(!match[2].startsWith('/')||url.origin===base.origin))href=url.href;
  }catch{}
  html+=href?`<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${esc(match[1])} ↗</a>`:esc(match[0]);
  offset=match.index+match[0].length;
 }
 return html+esc(text.slice(offset));
}
// The card shows a preview: separator rules and blank lines would eat its few lines (a mail began with
// a row of dashes and showed one sentence, 29.11.). The detail keeps the text as written.
function previewText(text){return String(text||'').split('\n').filter(l=>!/^\s*[-*=_~#.·•]{4,}\s*$/.test(l)&&l.trim()).join('\n');}
function recordDetails(c,detail=false){
 if(!c.details||c.mail_status)return '';
 const flash=updatedBlocks.get(c.id)?.has('mail')?' card-update-highlight':'';
 const body=detail&&c.id?.startsWith('paperclip-attention-issue_thread_interaction-')&&c.paperclip_confirmation?paperclipDetailLinks(c.details,c.source_url):esc(detail?c.details:previewText(c.details));
 return `<section class="record-details${detail?' detail-record-details':''}" aria-label="${esc(uiText('details'))}"><strong>${esc(uiText('details'))}</strong><p class="${flash.trim()}">${body}</p></section>`;
}
function directActions(c){
 const actions=isOpen(c)&&!ownerUnavailable(c)?c.actions||[]:[],result=c.action_results?.[0];
 const status={queued:'Ergebnis wartet auf Verbindung',pending:'Ergebnis wird dem Chat mitgeteilt',sending:'Ergebnis wird dem Chat mitgeteilt',delivered:'Ergebnis im Chat angekommen',blocked:'Ergebnis gespeichert; der Chat ist nicht erreichbar.',unknown:'Chat-Zustellung unbestätigt. Es wird nicht automatisch erneut gesendet.',skipped:'Ergebnis gespeichert; keine Chat-Mitteilung vorgesehen.'};
 return `<div class="direct-actions" aria-label="Direktaktionen" ${!actions.length&&!result?'hidden':''}>${actions.map(a=>a.kind==='open_task'?`<a class="direct-action" href="${esc(a.url)}" aria-label="${esc(a.label)} in Codex auf diesem Gerät">${esc(a.label)} ↗</a>`:`<button type="button" class="direct-action" data-id="${esc(c.id)}" data-action="${esc(a.id)}" ${actionRequests.has(actionKey(c.id,a.id))||(a.kind==='unlock_bitwarden'&&data.local_action?.state==='running')?'disabled':''}>${esc(a.label)} ↗</button>`).join('')}${!result&&actions.some(a=>a.kind==='unlock_bitwarden')?`<span class="hint">${esc(data.local_action?.message||'Öffnet den nativen Dialog auf deinem Desktop — ohne KI-Aufruf.')}${data.local_action?.at?' · '+timeTag(data.local_action.at):''}</span>`:''}${result?`<section class="receipt action-result hint ${esc(result.delivery_state)}" data-event-id="${esc(result.event_id)}" aria-live="polite"><strong>${esc(result.label||'Aktionsergebnis')}</strong>${result.at?' · '+timeTag(result.at):''}<p>${esc(result.message)}</p>${status[result.delivery_state]?`<p class="action-delivery">${esc(status[result.delivery_state])}</p>`:''}${result.delivery_state==='blocked'&&!ownerUnavailable(c)?`<button type="button" data-id="${esc(c.id)}" data-action-retry="${esc(result.event_id)}" ${actionDeliveryRequests.has(result.event_id)?'disabled':''}>Ergebnis erneut zustellen</button>`:''}</section>`:''}</div>`;
}
function actionKey(id,action){return JSON.stringify([id,action]);}
function updateActionButtons(){document.querySelectorAll('button[data-action]').forEach(button=>{const c=data.cards.find(c=>c.id===button.dataset.id),a=c?.actions?.find(a=>a.id===button.dataset.action);button.disabled=!c||!isOpen(c)||!a||actionRequests.has(actionKey(c.id,a.id))||(a.kind==='unlock_bitwarden'&&data.local_action?.state==='running');});}
async function retryActionResult(id,eventId){
 const c=data.cards.find(c=>c.id===id),result=c?.action_results?.find(result=>result.event_id===eventId);
 if(!c||result?.delivery_state!=='blocked'||actionDeliveryRequests.has(eventId))return;
 actionDeliveryRequests.add(eventId);
 const update=()=>document.querySelectorAll('button[data-action-retry]').forEach(button=>{button.disabled=actionDeliveryRequests.has(button.dataset.actionRetry);});update();
 try{const response=await api('action-retry',{card:id,revision:c.revision,event_id:eventId});notify(response.message||'Ergebnis wird dem Chat mitgeteilt');await refresh();}
 catch(e){notify(e.message);}
 finally{actionDeliveryRequests.delete(eventId);update();}
}
async function runDirectAction(id,action){
 const c=data.cards.find(c=>c.id===id),a=c?.actions?.find(a=>a.id===action),key=actionKey(id,action);
 if(!c||!isOpen(c)||!a||actionRequests.has(key)||(a.kind==='unlock_bitwarden'&&data.local_action?.state==='running'))return;
 const body={card:id,revision:c.revision,action,id:crypto.randomUUID()};
 actionRequests.add(key);updateActionButtons();
 // Open during the click gesture. A blank handle lets us detach opener without
 // mistaking the null return from the noopener feature for a blocked popup.
 if(a.kind==='open_url'){
  let popup;
  body.opened=false;
  try{popup=window.open('about:blank','_blank');if(popup){popup.opener=null;const meta=popup.document.createElement('meta');meta.name='referrer';meta.content='no-referrer';popup.document.head.append(meta);popup.location.href=a.url;body.opened=true;}}
  catch{try{popup?.close();}catch{} }
 }
 try{const r=await api('action',body);notify(r.message);await refresh();}
 catch(e){notify(e.message);}
 finally{actionRequests.delete(key);updateActionButtons();}
}
function replyDeliveryAvailable(c){return c?.reply_delivery?.available??Boolean(data.demo||c?.id?.startsWith('paperclip-')||(c?.thread_id&&data.delivery_enabled));}
function replyDeliveryWarning(c){return !c.source_error&&!ownerUnavailable(c)&&c.needs_owner&&!replyDeliveryAvailable(c)?`<p class="reply-delivery-warning hint" role="status">${esc(c.reply_delivery?.message||'Direkte Antworten sind für diese Karte noch nicht eingerichtet.')}</p>`:'';}
function cardChoices(c){
 if(answerOffer(c))return cardAnswer(c);
 if(c.id?.startsWith('paperclip-'))return '';
 const available=actionableChoices(c);if(!isOpen(c)||ownerUnavailable(c)||hasRuntimeRequest(c)||answerWasSubmitted(c)||!(c.thread_id||data.demo)||!available.length)return '';
 const choices=orderedChoices(available).map(choice=>choiceButton(choice,`title="Diese Antwort sofort senden" ${sending||!replyDeliveryAvailable(c)?'disabled':''} data-id="${esc(c.id)}"`,'card-choice'));
 return `<div class="choices choice-row card-choices" aria-label="Antwortvorschläge">${choices.slice(0,3).join('')}${choices.length>3?`<details><summary>Weitere ${choices.length-3} Antworten</summary><div class="choices choice-row">${choices.slice(3).join('')}</div></details>`:''}</div>`;
}
function cardAnswerReceipt(c){
 const answer=c.replies?.[0];if(!answer)return '';
 const text=String(answer.body||'');
 return `<div class="card-answer-receipt ${esc(answer.state)}" role="status"><strong>Deine Antwort · ${esc(deliveryLabel(c,answer.state))}</strong><p><span aria-hidden="true">☑</span> ${esc(text.length>250?text.slice(0,249)+'…':text)}</p>${answer.revision!==c.revision?'<small>Antwort auf den vorherigen Kartenstand</small>':''}</div>`;
}
// Answers on every card. The server publishes what a card can take (answer_offer,
// cuntrol/card_answers.py): route, choices with ids and free text. A choice is sent
// by its id, so a tap means the same here, in the app and in the desktop notifier.
function answerOffer(c){const o=c?.answer_offer;return o&&typeof o==='object'&&Array.isArray(o.choices)?o:null;}
function deliveryLabel(c,state){return (state==='delivered'&&answerOffer(c)?.delivered_label)||delivery[state]||state;}
function canAnswerOnCard(c){return !!answerOffer(c)&&isOpen(c)&&!ownerUnavailable(c)&&!hasRuntimeRequest(c)&&!answerWasSubmitted(c)&&!c.source_error&&replyDeliveryAvailable(c)&&!unresolvedNativeReply(c);}
const cardDrafts=new Map();
function offerChoiceButton(c,choice,extraClass=''){const icon={positive:'✓',neutral:'•',negative:'×'}[choice.tone]||'•';return `<button type="button" class="choice-button ${esc(choice.tone||'neutral')} offer-choice ${extraClass}" data-id="${esc(c.id)}" data-offer-choice="${esc(choice.id)}" ${choice.confirm?'data-confirm="true"':''} title="${choice.confirm?'Fragt vor dem Senden nach':'Diese Antwort sofort senden'}" ${sending?'disabled':''}><span class="choice-symbol" aria-hidden="true">${icon}</span><span>${esc(choice.label)}</span>${choice.confirm?'<small class="choice-confirm-mark" title="mit Rückfrage">?</small>':''}</button>`;}
function cardAnswer(c){
 const o=answerOffer(c);if(!c.needs_owner||!canAnswerOnCard(c))return '';
 const choices=o.choices.map(choice=>offerChoiceButton(c,choice,'card-offer-choice'));
 const row=choices.length?`<div class="choices choice-row card-choices" aria-label="Antwortvorschläge">${choices.slice(0,3).join('')}${choices.length>3?`<details><summary>Weitere ${choices.length-3} Antworten</summary><div class="choices choice-row">${choices.slice(3).join('')}</div></details>`:''}</div>`:'';
 const draft=cardDrafts.get(c.id)||'';
 // Without free text the note is the only place that says what the choices do.
 const note=!o.free_text&&o.note&&choices.length?`<p class="hint card-answer-note">${esc(o.note)}</p>`:'';
 const form=o.free_text?`<details class="card-reply"${draft?' open':''}><summary>${choices.length?'Andere Antwort schreiben':'Antwort schreiben'}</summary><form class="card-reply-form" data-card-reply="${esc(c.id)}"><textarea name="text" rows="3" maxlength="8000" placeholder="${esc(o.placeholder)}" aria-label="${esc(c.title)}: Antwort an ${esc(o.target)}">${esc(draft)}</textarea><p class="hint">${esc(o.note)}</p><button type="submit" class="primary" ${sending?'disabled':''}>Senden ↗</button></form></details>`:'';
 return row||form?`<div class="card-answer">${row}${note}${form}</div>`:'';
}
// `extra`: text typed in the detail; it becomes the reason or addition to the choice.
function sendOfferChoice(id,choiceId,extra=''){
 const c=data.cards.find(c=>c.id===id),o=answerOffer(c),choice=o?.choices.find(x=>x.id===choiceId);
 if(!c||!choice||!canAnswerOnCard(c))return;
 extra=String(extra||'').trim();
 if(choice.confirm&&!confirm(`„${choice.label}“ an ${o.target} senden?${extra?`\n\nMit deinem Text: ${extra.slice(0,300)}`:''}\n\n${c.title}`))return;
 sendAnswer(c.id,c.revision,extra||choice.label,false,null,null,choice.id).then(()=>{if(extra&&selected===c.id&&answerWasSubmitted(data.cards.find(x=>x.id===c.id))){$('#reply').value='';sessionStorage.removeItem('draft:'+c.id);}});
}
function forgetCardDraft(id){cardDrafts.delete(id);sessionStorage.removeItem('carddraft:'+id);}
$('#board').addEventListener('click',e=>{const b=e.target.closest('button[data-offer-choice]');if(b){e.stopPropagation();sendOfferChoice(b.dataset.id,b.dataset.offerChoice);}});
$('#board').addEventListener('submit',e=>{const form=e.target.closest('form[data-card-reply]');if(!form)return;e.preventDefault();const c=data.cards.find(c=>c.id===form.dataset.cardReply),text=form.elements.text.value.trim();if(!c||!text||!canAnswerOnCard(c))return;sendAnswer(c.id,c.revision,text,false).then(()=>{if(answerWasSubmitted(data.cards.find(x=>x.id===c.id)))forgetCardDraft(c.id);});});
$('#board').addEventListener('input',e=>{const form=e.target.closest('form[data-card-reply]');if(!form)return;cardDrafts.set(form.dataset.cardReply,e.target.value);sessionStorage.setItem('carddraft:'+form.dataset.cardReply,e.target.value);});
$('#board').addEventListener('keydown',e=>{if(e.key!=='Enter'||!(e.ctrlKey||e.metaKey)||e.isComposing)return;const form=e.target.closest('form[data-card-reply]');if(form){e.preventDefault();form.requestSubmit();}});
// The board is re-rendered on every update: keep a half-written card answer and its cursor.
for(let i=0;i<sessionStorage.length;i++){const key=sessionStorage.key(i);if(key?.startsWith('carddraft:'))cardDrafts.set(key.slice(10),sessionStorage.getItem(key));}
let cardFocus=null;
document.addEventListener('selectionchange',()=>{const el=document.activeElement,form=el?.closest?.('#board form[data-card-reply]');if(form&&el.name==='text')cardFocus={id:form.dataset.cardReply,start:el.selectionStart,end:el.selectionEnd};});
$('#board').addEventListener('focusout',e=>{if(e.target.closest?.('form[data-card-reply]')&&e.relatedTarget)cardFocus=null;});
new MutationObserver(()=>{if(!cardFocus||(document.activeElement&&document.activeElement!==document.body))return;const form=[...$('#board').querySelectorAll('form[data-card-reply]')].find(f=>f.dataset.cardReply===cardFocus.id);if(!form)return;form.closest('details').open=true;const area=form.elements.text;area.focus({preventScroll:true});area.setSelectionRange(cardFocus.start,cardFocus.end);}).observe($('#board'),{childList:true,subtree:true});
function detailOfferChoices(c){
 // In the detail the card's own choices fill the answer field; the other server choices act at once.
 const o=answerOffer(c);if(!o||!canAnswerOnCard(c)||!c.needs_owner||paperclipForm(c))return '';
 return o.choices.filter(choice=>!choice.id.startsWith('own:')).map(choice=>offerChoiceButton(c,choice,'detail-offer-choice')).join('');
}
function sourceWarning(c){return c.source_error?`<p class="source-warning" role="status">${esc(c.source_error)} Dieser Stand ist möglicherweise veraltet; Antworten warten auf aktuelle Daten.</p>`:'';}
// Ported to the Android app (android/core/.../PaperclipForm.kt, Attention.paperclipFormOpen) and cuntrol/questions.py:
// keep the gate, the receipt texts and the response shape in step; the server checks both against validate_response.
function paperclipForm(c){
 if(c.source_error||!replyDeliveryAvailable(c)||!c.id?.startsWith('paperclip-attention-')||!c.needs_owner)return '';
 const unresolved=unresolvedNativeReply(c);
 if(unresolved)return `<div data-native-reply-hold role="status"><p>${unresolved.state==='unknown'?'Die Zustellung deiner früheren Antwort ist noch ungeklärt. Eine zweite Antwort geht erst, wenn sie geklärt ist.':'Deine frühere Antwort wartet noch auf bestätigte Zustellung.'} Eine Aktualisierung der Karte ist keine neue Rückfrage.</p>${sourceLink(c)}</div>`;
 if(answerWasSubmitted(c))return '';
 const confirmation=c.paperclip_confirmation,questions=c.paperclip_questions;
 if(confirmation)return `<form class="paperclip-answer" data-paperclip-form="confirmation"><h3>Deine Entscheidung</h3><p>${esc(confirmation.prompt)}</p>${recordDetails(c,true)}<label class="paperclip-reason">Andere Entscheidung oder Begründung<textarea name="reason" rows="3" maxlength="3000" placeholder="Falls du eine andere Option möchtest, beschreibe sie hier."></textarea></label><p class="paperclip-error error" role="alert" hidden></p><div class="paperclip-answer-actions"><button type="button" class="choice-button positive" data-paperclip-decision="accept">✓ ${esc(confirmation.accept)}</button><button type="button" class="choice-button negative" data-paperclip-decision="reject">× ${esc(confirmation.reject)}</button></div></form>`;
 if(!Array.isArray(questions)||!questions.length)return '';
 return `<form class="paperclip-answer" data-paperclip-form="questions"><h3>Deine Antwort</h3>${questions.map((q,index)=>`<fieldset data-question="${index}"><legend>${esc(q.prompt)}${q.required?' *':''}</legend>${q.help_text?`<p class="hint">${esc(q.help_text)}</p>`:''}${q.options.map((option,optionIndex)=>`<label class="paperclip-option"><input type="${q.selection_mode==='multiple'?'checkbox':'radio'}" name="paperclip-q-${index}" value="${optionIndex}"><span>${esc(option.label)}</span></label>${option.free_text?`<textarea data-option-text="${optionIndex}" rows="2" maxlength="2000" aria-label="Angaben zu ${esc(option.label)}" placeholder="Details eintragen"></textarea>`:''}`).join('')}${q.allow_other?`<label class="paperclip-other">Sonstiges<textarea data-other rows="2" maxlength="2000" placeholder="Eigene Antwort"></textarea></label>`:''}</fieldset>`).join('')}<p class="paperclip-error error" role="alert" hidden></p><button type="submit" class="primary">Antwort senden</button></form>`;
}
function choiceTone(choice){
 const text=String(choice||'').trim();
 if(/^(nein\b|no\b|noch nicht\b|not now\b|nicht\b|ablehnen\b|decline\b|abbrechen\b|cancel\b|stoppen\b|stop\b)|\b(?:brauche|benötige|nutze|möchte|will|need|use|want)\b.{0,48}\b(?:nicht|not)\b/i.test(text))return 'negative';
 if(/^(ja\b|yes\b|ok(?:ay)?\b|bestätig|confirm|freigeben|approve|genehmigen|sende|send\b|weiter|proceed|bezahlen|pay\b)|^ich\s+(?:brauche|benötige|nutze|möchte|will)\b|^i\s+(?:need|use|want)\b/i.test(text))return 'positive';
 return 'neutral';
}
function orderedChoices(choices){const rank={positive:0,neutral:1,negative:2};return [...choices].sort((a,b)=>rank[choiceTone(a)]-rank[choiceTone(b)]);}
function choiceButton(choice,attributes='',extraClass=''){const tone=choiceTone(choice),icon={positive:'✓',neutral:'•',negative:'×'}[tone];return `<button type="button" class="choice-button ${tone} ${extraClass}" ${attributes} data-choice="${esc(choice)}"><span class="choice-symbol" aria-hidden="true">${icon}</span><span>${esc(choice)}</span></button>`;}
function linkedWorkStatus(c){
 if(c.visibility!=='private'||c.id?.startsWith('paperclip-')||!c.paperclip_issue_id||c.status==='Done')return '';
 const target=data.cards.find(x=>x.id==='paperclip-issue-'+c.paperclip_issue_id&&x.visibility==='private');
 let message='Zugehöriger Vorgang nicht im aktuellen Datenstand.';
 if(target){
  if(target.source_error)message='Vorgangsstand derzeit nicht aktuell. Letzter bekannter Stand:';
  else if(target.status==='Done')message='Vorgang beendet; der Ausgang dieser Meldung ist noch offen.';
  else if(target.paperclip_execution==='running')message='Vorgang wird gerade bearbeitet.';
  else if(target.status==='BLOCKER'||target.status==='Failed')message='Vorgang blockiert; aktuell keine laufende Bearbeitung.';
  else if(target.paperclip_execution==='unknown')message='Ausführung des Vorgangs derzeit nicht bestätigt.';
  else message='Vorgang offen; aktuell keine laufende Bearbeitung.';
 }
 return `<div class="dependency-links linked-work-status"><strong>${esc(message)}</strong>${target?`<button type="button" class="open dependency-link" data-id="${esc(target.id)}">${esc(target.title)}</button>`:''}</div>`;
}
function dependencyLinks(c){
 const visible=new Map(scopedCards().map(x=>[x.id,x]));
 const before=(c.depends_on||[]).map(id=>visible.get(id)).filter(Boolean);
 const after=scopedCards().filter(x=>(x.depends_on||[]).includes(c.id));
 const links=(items,label)=>items.length?`<div class="dependency-links"><strong>${label}</strong>${items.map(x=>`<button class="open dependency-link" data-id="${esc(x.id)}">${x.status==='Done'?'✓':'→'} ${esc(x.title)}</button>`).join('')}</div>`:'';
 return links(before,'Braucht zuerst')+links(after,'Danach geht weiter');
}
function attentionGroups(all){
 // Priority "Egal" stays out of the way: folded below, unless that is the filter.
 const {main:cards,low}=priorityFilter==='low'?{main:all,low:[]}:splitLowPriority(all);
 const groups=dependencyGroups(scopedCards().filter(isOpen));
 const ordered=[],used=new Set();
 for(const component of groups){const needs=cards.filter(c=>component.some(x=>x.id===c.id));if(!needs.length)continue;
  if(component.length>1){ordered.push(`<section class="blocker-group"><div class="section-label">Gemeinsames Hindernis <small>${component.length} verbundene Aufgaben</small></div><div class="grid">${needs.map(card).join('')}</div></section>`);needs.forEach(c=>used.add(c.id));}
 }
 const rest=cards.filter(c=>!used.has(c.id));return ordered.join('')+(rest.length?group('Hier braucht es einen nächsten Schritt',rest):'')+lowFold(low);
}
function lowFold(cards){if(!cards.length)return '';return `<details class="low-fold"${lowFoldOpen?' open':''}><summary class="section-label">Egal <small>${cards.length} mit niedriger Priorität · nicht gezählt, kein Push</small></summary><div class="grid">${cards.map(card).join('')}</div></details>`;}
// The owner's priority for one card. Choosing the source's level removes the hand-set value.
function priorityOptions(c){const source=c.priority_source||sourcePriority(c),current=cardPriority(c);return PRIORITY_LEVELS.map(level=>`<option value="${level}"${level===current?' selected':''}>${priorityLabels[level]}${level===source?' (Quelle)':''}</option>`).join('');}
function priorityPicker(c){if(!isOpen(c)||c.archived)return '';return `<select class="priority-select card-priority priority-${cardPriority(c)}" data-card-priority="${esc(c.id)}" aria-label="${esc(c.title)}: Priorität" title="Priorität${c.priority_manual?' · von Hand gesetzt':''}" ${prioritySaving.has(c.id)?'disabled':''}>${priorityOptions(c)}</select>`;}
const prioritySaving=new Set();
async function setPriority(id,level,undo=false){
 const c=data.cards.find(c=>c.id===id);if(!c||prioritySaving.has(id)||!PRIORITY_LEVELS.includes(level))return;
 const before=cardPriority(c);if(before===level&&!undo)return;
 prioritySaving.add(id);
 try{
  await api('priority',{card:id,revision:c.revision,priority:level});
  c.priority=level;c.priority_manual=level===(c.priority_source||sourcePriority(c))?null:level;
  render();if(selected===id&&$('#detail').open)renderPriorityDetail(c);
  if(!undo)notify(`Priorität: ${priorityLabels[level]}${level==='low'?' · liegt jetzt eingeklappt unten':''}.`,{label:window.cuntrolI18n.t('undo'),run:()=>setPriority(id,before,true)});
  refresh().catch(e=>notify(e.message));
 }catch(e){notify(e.message);render();}
 finally{prioritySaving.delete(id);}
}
function renderPriorityDetail(c){const select=$('#priority-detail');if(!select)return;select.hidden=!isOpen(c)||c.archived;select.innerHTML=priorityOptions(c);select.className='priority-select priority-'+cardPriority(c);select.title='Priorität'+(c.priority_manual?' · von Hand gesetzt':'');select.disabled=prioritySaving.has(c.id);}
const fileSize=n=>n>=1048576?`${(n/1048576).toFixed(1).replace('.',',')} MB`:`${Math.max(1,Math.round(n/1024))} KB`;
// Pictures and videos to approve play right on the card, by the type the server checked (never by name).
const filePicture=a=>a?.type==='file'&&/^image\/(png|jpeg|webp|gif)$/.test(a.mime||'');
const fileVideo=a=>a?.type==='file'&&/^video\/(mp4|webm|quicktime)$/.test(a.mime||'');
const isMedia=a=>['image','video'].includes(a?.type)||filePicture(a)||fileVideo(a);
function fileContent(a){
 const pic=filePicture(a),video=fileVideo(a);
 const media=pic?`<figure class="result-image"><a href="${esc(a.url)}" target="_blank" rel="noopener"><img src="${esc(a.url)}" alt="${esc(a.name)}" loading="lazy" decoding="async"></a></figure>`
  :video?`<figure class="result-video"><video controls playsinline preload="metadata" aria-label="${esc(a.name)}"><source src="${esc(a.url)}" type="${esc(a.mime==='video/quicktime'?'video/mp4':a.mime)}"><source src="${esc(a.url)}" type="${esc(a.mime)}">Dieser Browser spielt das Video nicht ab. Über „Video öffnen“ geht es im Player.</video></figure>`:'';
 return `${media}<a class="result-file" href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.mime==='application/pdf'?'PDF':pic?'Bild':video?'Video':'Datei')} öffnen: ${esc(a.name)} <small>${fileSize(Number(a.size)||0)}</small> ↗</a>`;
}
function resultContent(a,preview=false){
 if(a.type==='image')return `<figure class="result-image"><img src="${esc(a.url)}" width="${Number(a.width)||1}" height="${Number(a.height)||1}" alt="${esc(a.alt)}" loading="lazy" decoding="async">${a.caption?`<figcaption>${esc(a.caption)}</figcaption>`:''}</figure>`;
 if(a.type==='video')return `<figure class="result-video"><video controls playsinline preload="metadata" aria-label="${esc(a.alt)}"><source src="${esc(a.url)}" type="video/mp4">Dein Browser kann dieses MP4-Video nicht wiedergeben.</video>${a.caption?`<figcaption>${esc(a.caption)}</figcaption>`:''}</figure>`;
 if(a.type==='file')return fileContent(a);
 if(a.type==='metrics')return `<dl class="result-metrics">${(preview?a.items.slice(0,3):a.items).map(i=>`<div><dt>${esc(i.label)}</dt><dd>${esc(i.value)}</dd>${i.detail?`<p>${esc(i.detail)}</p>`:''}</div>`).join('')}</dl>`;
 if(a.type==='table')return `<div class="result-table" tabindex="0" role="region" aria-label="${esc(a.title)} – seitlich scrollbar"><table><thead><tr>${a.columns.map(c=>`<th scope="col">${esc(c)}</th>`).join('')}</tr></thead><tbody>${(preview?a.rows.slice(0,3):a.rows).map(row=>`<tr>${row.map(v=>`<td>${esc(v)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
 return '';
}
function cardResults(c,preview=false){
 const all=(c.attachments||[]).filter(a=>['image','video','file','metrics','table'].includes(a.type));if(!all.length)return '';
 // The list card shows every picture and video to approve (up to four); other results stay one tap away.
 const media=all.filter(isMedia),items=preview?(media.length?media.slice(0,4):all.slice(0,1)):all;
 const flash=updatedBlocks.get(c.id)?.has('results')?' card-update-highlight':'';
 return `<section class="${preview?'card-results-preview':'card-results'}${flash}" aria-label="Ergebnisse">${items.map(a=>`<section class="result-block"><h3>${esc(a.title||(a.type==='video'?'Video':a.type==='file'?'Datei':'Bild'))}</h3>${resultContent(a,preview)}${a.caption&&!['image','video'].includes(a.type)?`<p class="result-caption">${esc(a.caption)}</p>`:''}${!preview&&a.sources?.length?`<div class="result-sources"><span>Quellen</span>${a.sources.map(source=>`<a href="${esc(source.url)}" target="_blank" rel="noopener noreferrer">${esc(source.label)} ↗</a>`).join('')}</div>`:''}</section>`).join('')}${preview?`<button class="open results-open" data-id="${esc(c.id)}">${all.length} ${all.length===1?'Ergebnis':'Ergebnisse'} ansehen ↗</button>`:''}</section>`;
}
function codexRuntimeMarkup(c){
 const r=codexRuntime(c);if(!r)return '';
 const bound=r.content_scope==='card',result=bound?r.result:null,files=Array.isArray(result?.files)?result.files:[],plan=bound?r.plan||[]:[],error=bound?r.error:null;
 const activity=bound&&r.activity?.kind!=='reasoning'?r.activity?.text:'',distinctActivity=activity&&String(activity).trim()!==String(result?.text||'').trim();
 const link=c.thread_id?`<a class="hint" href="codex://threads/${encodeURIComponent(c.thread_id)}">Aufgabe öffnen ↗</a>`:'';
 const hasContent=distinctActivity||plan.length||result?.text||files.length||error?.message;
 if(!hasContent)return `<section class="codex-runtime codex-runtime-compact" aria-label="Zuständige Codex-Aufgabe">${runtimeLine(c)}${link}</section>`;
 return `<section class="codex-runtime" aria-label="Rückmeldung zu dieser Karte"><div class="codex-runtime-heading"><h3>Rückmeldung zu dieser Karte</h3>${link}</div>${runtimeLine(c)}${distinctActivity?`<div class="codex-activity"><h4>Letzte Aktivität</h4><p>${esc(activity)}</p>${r.last_activity_at?timeTag(r.last_activity_at):''}</div>`:''}${plan.length?`<div class="codex-plan"><h4>Plan</h4><ol>${plan.map(step=>`<li data-plan-status="${esc(step.status)}">${symbolSVG(step.status==='completed'?'result':step.status==='in_progress'?'waiting':'task')}<span>${esc(step.step)}</span><small>${esc({completed:'Erledigt',in_progress:'Aktuell',pending:'Geplant'}[step.status]||step.status)}</small></li>`).join('')}</ol></div>`:''}${result?.text||files.length?`<section class="codex-result"><h4>Codex-Antwort auf die zugeordnete Anweisung</h4>${result?.text?`<div class="codex-result-text">${esc(result.text)}</div>`:''}${files.length?`<ul class="codex-files">${files.map(file=>`<li>${esc(typeof file==='string'?file:file.path||file.name||file.title||'Dateiverweis')}</li>`).join('')}</ul><p class="hint">Dateien in der zuständigen Codex-Aufgabe öffnen.</p>`:''}</section>`:''}${error?.message?`<section class="codex-error" role="status"><h4>${error.will_retry?'Codex versucht es erneut':'Codex hat einen Fehler gemeldet'}</h4><p>${esc(error.message)}</p></section>`:''}</section>`;
}
const requestKey=(c,q)=>JSON.stringify([c.thread_id||c.id,q.id,q.revision]);
function requestReceipt(c,q){const local=codexRequestSends.get(requestKey(c,q));if(local?.state!=='sending'&&['accepted','delivered'].includes(q.response?.state))return q.response;return local||q.response;}
function nativeReceiptMarkup(response){
 if(!response)return '';
 const label={sending:'Wird an Codex übergeben …',queued:'Wartet auf Verbindung',accepted:'Von Codex angenommen',delivered:'Von Codex angenommen',unknown:'Bestätigung unklar',failed:'Nicht angenommen',blocked:'Nicht angenommen'}[response.state]||'Antwortstatus';
 return `<div class="receipt codex-request-receipt ${esc(response.state)}" role="status"><strong>${esc(label)}</strong>${response.message?`<p>${esc(response.message)}</p>`:''}${['accepted','delivered'].includes(response.state)?'<p class="hint">Die Antwort ist angekommen. Das Ergebnis folgt in der Codex-Aufgabe.</p>':response.state==='unknown'?'<p class="hint">Bitte in Codex prüfen. Es wird nicht erneut gesendet.</p>':''}</div>`;
}
function codexRequestForm(c,q){
 const form=document.createElement('form'),formId='codex-answer-'+crypto.randomUUID();form.className='codex-request';form.dataset.requestId=q.id;form.dataset.requestRevision=q.revision;form.dataset.requestKey=requestKey(c,q);
 const fields=q.kind==='user_input'?(q.questions||[]).map((question,index)=>`<fieldset><legend>${esc(question.question)}</legend>${question.header&&question.header!==question.question?`<p class="hint">${esc(question.header)}</p>`:''}${(question.options||[]).map(option=>`<label class="codex-option"><input type="radio" name="question-${index}" data-question-option="${esc(question.id)}" value="${esc(option.label)}"><span><b>${esc(option.label)}</b>${option.description?`<small>${esc(option.description)}</small>`:''}</span></label>`).join('')}<label class="codex-answer-label" for="${formId}-${index}">${question.options?.length?'Eigene Antwort oder Ergänzung':'Deine Antwort'}</label>${question.isSecret?`<input id="${formId}-${index}" type="password" autocomplete="off" data-question-id="${esc(question.id)}" aria-label="${esc(question.question)}">`:`<textarea id="${formId}-${index}" rows="2" data-question-id="${esc(question.id)}" aria-label="${esc(question.question)}"></textarea>`}</fieldset>`).join(''):'';
 const canRespond=q.can_respond&&q.kind!=='unsupported';
 form.innerHTML=`<h4>${esc(q.title||'Rückfrage von Codex')}</h4>${q.details?`<p class="codex-request-details">${esc(q.details)}</p>`:''}${fields}<p class="codex-request-error error" role="alert" hidden></p><div class="codex-request-actions">${!canRespond?'<p class="hint">Diese Anfrage bitte direkt in Codex bearbeiten.</p>':q.kind==='user_input'?'<button type="submit" class="primary">Antwort an Codex senden</button>':(q.choices||[]).map(choice=>`<button type="button" data-native-decision="${esc(choice.value)}">${esc(choice.label)}</button>`).join('')}</div><div class="codex-request-response"></div>`;
 return form;
}
function renderCodexRequests(c){
 const region=$('#detail-body [data-detail-block="codex-requests"]'),ownerRegion=$('#detail-body [data-detail-block="owner-requests"]');if(!region||!ownerRegion)return;
 const r=codexRuntime(c),cardRequests=cardCodexRequests(c),ownerRequests=ownerCodexRequests(c),kept=new Set([...cardRequests,...ownerRequests].map(q=>requestKey(c,q)));
 const past=[...codexRequestSends].filter(([key,response])=>response.card===c.id&&!kept.has(key));
 let ownerDetails=ownerRegion.querySelector('.codex-owner-requests');
 if(ownerRequests.length||past.some(([,response])=>response.request_scope==='owner')){
  if(!ownerDetails){ownerDetails=document.createElement('details');ownerDetails.className='codex-owner-requests';ownerDetails.dataset.detailSection='owner-requests';ownerDetails.innerHTML='<summary>Weitere Rückfragen der zuständigen Codex-Aufgabe</summary><p class="hint codex-owner-scope">Nicht dieser Karte zugeordnet</p><div class="codex-owner-request-forms"></div>';ownerRegion.append(ownerDetails);}
 }else if(ownerDetails){const focused=ownerDetails.contains(document.activeElement);ownerDetails.remove();ownerDetails=null;if(focused)$('#close-detail').focus({preventScroll:true});}
 const sync=(host,requests,requestScope)=>{
  if(!host)return;
  for(const q of requests){
   const key=requestKey(c,q);let form=[...$('#detail-body').querySelectorAll('.codex-request')].find(el=>el.dataset.requestKey===key);
   if(!form)form=codexRequestForm(c,q);
   if(form.parentElement!==host)host.append(form);
   form.dataset.requestScope=requestScope;
   const response=requestReceipt(c,q),disabled=!q.can_respond||r?.stale||ownerUnavailable(c)||['sending','queued','accepted','delivered','unknown'].includes(response?.state);
   form.querySelectorAll('input,textarea,button').forEach(control=>control.disabled=disabled);
   const html=nativeReceiptMarkup(response),receipt=form.querySelector('.codex-request-response');if(receipt.innerHTML!==html)receipt.innerHTML=html;
  }
  let receipts=host.querySelector(':scope > .codex-request-receipts');if(!receipts){receipts=document.createElement('div');receipts.className='codex-request-receipts';host.append(receipts);}
  const html=past.filter(([,response])=>(response.request_scope||'card')===requestScope).map(([,response])=>nativeReceiptMarkup(response)).join('');if(receipts.innerHTML!==html)receipts.innerHTML=html;
 };
 sync(region,cardRequests,'card');sync(ownerDetails?.querySelector('.codex-owner-request-forms'),ownerRequests,'owner');
 for(const form of $('#detail-body').querySelectorAll('.codex-request'))if(!kept.has(form.dataset.requestKey)){
  const focused=form.contains(document.activeElement);form.remove();if(focused)$('#close-detail').focus({preventScroll:true});
 }
}
async function sendCodexRequest(form,decision=null){
 const c=data.cards.find(c=>c.id===selected),q=[...cardCodexRequests(c),...ownerCodexRequests(c)].find(q=>q.id===form.dataset.requestId&&q.revision===form.dataset.requestRevision);
 if(!c||!q||!q.can_respond||c.codex.stale||ownerUnavailable(c))return;
 const key=requestKey(c,q),previous=requestReceipt(c,q);if(['sending','queued','accepted','delivered','unknown'].includes(previous?.state))return;
 let answer;
 if(q.kind==='user_input'){
  answer={answers:{}};
  for(const question of q.questions||[]){
   const checked=[...form.querySelectorAll('[data-question-option]:checked')].filter(input=>input.dataset.questionOption===question.id).map(input=>input.value),text=[...form.querySelectorAll('[data-question-id]')].find(input=>input.dataset.questionId===question.id)?.value.trim();
   if(text)checked.push(text);
   if(!checked.length){const error=form.querySelector('.codex-request-error');error.textContent='Bitte alle Fragen beantworten.';error.hidden=false;return;}
   answer.answers[question.id]=checked;
  }
 }else{
  if(!(q.choices||[]).some(choice=>choice.value===decision))return;
  answer={decision};
 }
 const id=crypto.randomUUID(),request_scope=form.dataset.requestScope||'card';codexRequestSends.set(key,{id,card:c.id,request_scope,state:'sending'});renderCodexRequests(c);
 try{
  const response=await api('codex-request',{card:c.id,revision:c.revision,id,request_id:q.id,request_revision:q.revision,answer});
  codexRequestSends.set(key,{...response,id,card:c.id,request_scope});await refresh().catch(()=>connectionStatus(false,'Verbindung unterbrochen'));
 }catch(error){codexRequestSends.set(key,{id,card:c.id,request_scope,state:'unknown',message:error.message});}
 finally{if(selected===c.id&&$('#detail').open)renderCodexRequests(data.cards.find(card=>card.id===c.id)||c);}
}
function archiveButton(c){if(ownerUnavailable(c))return '<span class="hint">Aufgabe in Codex archiviert</span>';const label=c.archived?'Wiederherstellen':'Archivieren';return `<button type="button" class="quiet card-archive" data-card-archive="${esc(c.id)}" data-archived="${!c.archived}" title="${label}" aria-label="${esc(c.title)}: ${label}" ${archiving.has(c.id)?'disabled':''}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9v11h16V9M3 4h18v5H3Z"/><path d="${c.archived?'m9 15 3-3 3 3M12 12v6':'M9 13h6'}"/></svg></button>`;}
function card(c){
 const answered=isAnswered(c),pending=answerIsPending(c),needs=(isAttention(c)&&!answered&&!pending)||hasRuntimeRequest(c);
 const masterWork=c.goal_primary?uiText(goalWorkKeys[c.goal.work_state]):'',badge=masterWork|| (isWorking(c)?'In Arbeit':pending?'Wartet auf Zustellung':codexRuntime(c)?labels[c.status]||c.status:answered?'Beantwortet':needs?(c.needs_owner?'Braucht dich':'Blockiert'):c.unread?'Neu':labels[c.status]);
 const progress=view==='inbox'?passiveProgress(c):null,passive=progress!==null;
 const step=passive?passiveStep(progress):null;
 return `<article class="card ${needs?'needs':''} ${c.unread?'new':''} ${isDueCritical(c)?'today-critical':''} ${isWorking(c)?'working':''} ${passive?`passive-aging passive-age-${step}`:''}" data-card-id="${esc(c.id)}"${passive?` data-passive-since="${new Date(c.verified_at).getTime()}" data-passive-step="${step}"`:''}>${workingIndicator(c)}<div class="card-top"><span class="project">${esc(c.project)}${c.visibility==='private'&&data.user?.owner!==false?' · PRIVAT':''}${data.user?.owner!==false&&c.area&&c.area!=='projekte'?` · <span class="area-tag" title="Nur für Veit sichtbar">${c.area==='auravia'?'AURAVIA':'VEIT'}</span>`:''}</span><span class="badge ${needs?'warn':c.unread?'new':''}"${codexRuntime(c)?` title="Projektstand: ${esc(badge)}"`:''}>${esc(badge)}</span></div>${urgencyBadge(c)}<h2>${esc(c.title)}</h2>${runtimeLine(c)}${deadline(c)}${linkedWorkStatus(c)}${cardText(c)}${mailPreview(c)}${recordDetails(c)}${cardResults(c,true)}${dependencyLinks(c)}${directActions(c)}${cardChoices(c)}${replyDeliveryWarning(c)}${sourceWarning(c)}${c.parked?.state==='parked'?`<p class="hint parked-note">Zurückgestellt: ${esc(c.parked.reason||'lange unverändert')}</p>`:''}${cardAnswerReceipt(c)}<div class="card-foot">${timeTag(c.verified_at)}<div class="card-actions">${priorityPicker(c)}${sourceLink(c,true)}${c.id?.startsWith('paperclip-')?'':archiveButton(c)}${c.unread?`<button class="quiet seen" data-id="${esc(c.id)}" aria-label="${esc(c.title)} als gesehen markieren">Gesehen</button>`:''}${c.chat&&!c.archived?`<button class="open-chat" data-id="${esc(c.id)}">Auf srv0 öffnen</button>`:''}<button class="open" data-id="${esc(c.id)}" data-focus-reply="${needs}">${c.id?.startsWith('paperclip-attention-')&&needs?'Ansehen & antworten':c.id?.startsWith('paperclip-')?'Details':hasRuntimeRequest(c)?'Codex-Anfrage ansehen':needs?'Ansehen & antworten':'Ansehen'} ↗</button></div></div></article>`;
}
function empty(title,text){return `<div class="empty"><b>${esc(title)}</b>${esc(text)}</div>`;}
function group(title,cards,note=''){return `<div class="section-label">${esc(title)} <small>${cards.length} ${esc(note)}</small></div><div class="grid">${cards.map(card).join('')}</div>`;}
const goalStatusKeys={active:'goalActive',paused:'goalPaused',blocked:'goalBlocked',usage_limited:'goalUsageLimited',budget_limited:'goalBudgetLimited',complete:'goalComplete',missing:'goalMissing'};
const goalWorkKeys={running:'workRunning',idle:'workIdle',not_started:'workNotStarted',stopped:'workStopped',limited:'workLimited',paused:'workPaused',blocked:'workBlocked',complete:'workComplete',no_goal:'workNoGoal'};
const uiText=key=>window.cuntrolI18n.t(key);
function masterGroups(cards){
 const groups=new Map();for(const c of cards){if(!c.goal||!c.thread_id)continue;if(!groups.has(c.thread_id))groups.set(c.thread_id,[]);groups.get(c.thread_id).push(c);}
 return [...groups.values()].filter(items=>items.some(c=>c.kind==='Project')||!data.cards.some(c=>c.thread_id===items[0].thread_id&&c.kind==='Project'&&!c.archived)).map(items=>{
  const byTime=(a,b)=>String(b.verified_at||'').localeCompare(String(a.verified_at||''));
  const projects=items.filter(c=>c.kind==='Project').sort((a,b)=>Number(isOpen(b))-Number(isOpen(a))||byTime(a,b));
  const representative=items.find(c=>c.goal_primary)||projects[0]||[...items].sort((a,b)=>Number(isOpen(b))-Number(isOpen(a))||byTime(a,b))[0];
  const executable=[...items].filter(c=>isOpen(c)&&c.kind!=='Mail').sort((a,b)=>Number(b.status==='In Progress')-Number(a.status==='In Progress')||Number(b.kind!=='Project')-Number(a.kind!=='Project')||byTime(a,b));
  const nextCard=executable[0]||representative;
  const childDependencies=items.filter(c=>c.kind!=='Project'&&isOpen(c)&&c.waiting_on);
  const dependencies=(childDependencies.length?childDependencies:items.filter(c=>isOpen(c)&&c.waiting_on)).sort((a,b)=>urgencyRank(b)-urgencyRank(a)||byTime(a,b));
  return {items,representative,nextCard,dependencies,goal:representative.goal};
 }).sort((a,b)=>Number(b.goal.work_state==='running')-Number(a.goal.work_state==='running')||a.representative.project.localeCompare(b.representative.project));
}
function masterCard(group){
 const {representative:c,nextCard,dependencies,goal}=group,turn=goal.current_turn,result=goal.last_result;
 const workLabel=uiText(goalWorkKeys[goal.work_state])||goal.work_state;
 const workTime=goal.work_state==='running'&&turn?.started_at?` ${timeTag(turn.started_at)}`:goal.actual_start_at?` · ${esc(uiText('firstStart'))} ${timeTag(goal.actual_start_at)}`:'';
 const resultBlock=result?.text?`<section><h3>${esc(uiText('lastResult'))} ${timeTag(result.completed_at)}</h3><p class="master-result">${esc(result.text)}</p></section>`:`<section><h3>${esc(uiText('lastResult'))}</h3><p class="hint">${esc(uiText('noResult'))}</p></section>`;
 const nextText=goal.next_action||nextCard?.next||'',nextSource=goal.next_action?c:nextCard;
 const next=nextText?`<section><h3>${esc(uiText('nextExecutable'))}</h3><p>${esc(nextText)}</p>${nextSource?`<button class="open master-open" data-id="${esc(nextSource.id)}">${esc(uiText('openOwnerCard'))}</button>`:''}</section>`:`<section><h3>${esc(uiText('nextExecutable'))}</h3><p class="hint">${esc(uiText('noNext'))}</p></section>`;
 const dependencyList=dependencies.length?`<details class="master-dependencies"><summary>${esc(uiText('partialDependencies'))} · ${dependencies.length}</summary>${dependencies.map(item=>`<button class="open master-dependency" data-id="${esc(item.id)}"><strong>${esc(item.title)}</strong><span>${esc(item.waiting_on)}</span></button>`).join('')}</details>`:`<p class="master-clear">${esc(uiText('noDependencies'))}</p>`;
 const objectiveHeading=goal.objective_source==='native'?uiText('currentGoal'):uiText('assignedGoal');
 return `<article class="master-card ${goal.work_state==='running'?'working':''}" data-master-thread="${esc(c.thread_id)}">${goal.work_state==='running'?workingIndicator({...c,kind:'Project'}):''}<div class="master-head"><div><span class="project">${esc(goal.project_key||c.project)}</span><h2>${esc(goal.name||c.title)}</h2></div><div class="master-badges"><span class="badge goal-${esc(goal.status)}">${esc(uiText(goalStatusKeys[goal.status])||goal.status)}</span><span class="badge work-${esc(goal.work_state)}">${esc(workLabel)}</span></div></div><p class="master-work-evidence">${esc(workLabel)}${workTime}</p><section><h3>${esc(objectiveHeading)}</h3><p class="master-objective">${esc(goal.objective||uiText('noAssignedGoal'))}</p></section>${resultBlock}${next}${dependencyList}</article>`;
}
function renderMasters(cards){const groups=masterGroups(cards),warning=data.goal_error?`<div class="notice">${esc(data.goal_error)}</div>`:'';return warning+(groups.length?`<div class="section-label">${esc(uiText('masterHeading'))} <small>${groups.length} ${esc(uiText('nativeGoals'))}</small></div><div class="master-grid">${groups.map(masterCard).join('')}</div>`:'');}
// A snapshot arriving while a priority picker is open would rebuild the board under it; wait for it to close.
let renderPending=false;
function render(){if(document.activeElement?.matches?.('#board [data-card-priority]')){renderPending=true;return;}renderPending=false;const now=performance.now(),telegramView=view==='telegram',deploymentsView=view==='deployments',orchestratorView=view==='orchestrator',specialView=telegramView||deploymentsView||orchestratorView;document.documentElement.style.setProperty('--working-spin-delay',`${-(now%800)}ms`);document.documentElement.style.setProperty('--working-orbit-delay',`${-(now%5000)}ms`);$('#workspace').classList.toggle('graph-view',view==='mindmap');$('#workspace').classList.toggle('telegram-view',telegramView);$('#workspace').classList.toggle('deployments-view',deploymentsView);disposeGraph?.();disposeGraph=null;$('#nav-count').textContent=forMeSplit(data.cards.filter(c=>inScope(c))).now.filter(c=>!isLowPriority(c)).length;$('#metrics').hidden=view==='archived'||specialView;
 $('#machine-telemetry').hidden=view==='mindmap'||telegramView||orchestratorView;
 const project=$('#project-filter').value;const names=[...new Set(scopedCards().map(c=>c.project))].sort();$('#project-filter').innerHTML='<option value="">Alle Projekte</option>'+names.map(n=>`<option value="${esc(n)}">${esc(n)}</option>`).join('');$('#project-filter').value=names.includes(project)?project:'';renderStatusFilters();
 const cards=filtered().sort((a,b)=>urgencyRank(b)-urgencyRank(a)||Number(b.unread)-Number(a.unread)||String(b.verified_at).localeCompare(String(a.verified_at)));$('#result-count').textContent=`${cards.length} Meldungen${statusFilter!=='all'?' · '+statusFilters[statusFilter]:''}`;
   const titles={mindmap:'Graph',answered:'Beantwortet',inbox:'Für mich',kanban:'Alle Aufgaben',projects:'Projekte',telegram:'Telegram-Gruppen',deployments:'Deployments',orchestrator:'Orchestrator',changes:'Neue Meldungen',archived:'Archiv'};$('#view-title').textContent=view==='inbox'&&statusFilter!=='all'?statusFilters[statusFilter]:titles[view];document.querySelectorAll('[data-view]').forEach(b=>{b.classList.toggle('active',b.dataset.view===view);b.setAttribute('aria-current',b.dataset.view===view?'page':'false');});
  $('.page-heading').hidden=specialView;$('.scope-filter-bar').hidden=specialView;$('#board').hidden=specialView;$('#telegram-board').hidden=!telegramView;$('#deployments-board').hidden=!deploymentsView;$('#orchestrator-board').hidden=!orchestratorView;$('#source-error').hidden=specialView||(!data.source_error&&!data.thread_error);
  $('#nav-orchestrator').hidden=!data.orchestrator_enabled;
  if(telegramView){window.telegramGroups?.mount($('#telegram-board'),data.telegram_groups||[],data.telegram_runtime||{},[...new Set(data.cards.map(c=>c.project).filter(Boolean))],data.telegram_deleted_drafts||[]);return;}
  if(deploymentsView){window.cuntrolDeployments?.mount($('#deployments-board'));return;}
  if(orchestratorView){window.cuntrolOrchestrator?.mount($('#orchestrator-board'),data.cards);return;}
 const member=data.user?.owner===false;document.body.classList.toggle('member',member);$('#area-filter').hidden=member;$('.scope-bar').hidden=member;if(member&&scope!=='all'){scope='all';saveLocation(true);}$('#scope-private').hidden=!data.cards.some(c=>c.visibility==='private');document.querySelectorAll('[data-scope]').forEach(b=>{b.setAttribute('aria-pressed',String(b.dataset.scope===scope));const items=forMeSplit(data.cards.filter(c=>inScope(c,b.dataset.scope))).now,count=items.filter(c=>!isLowPriority(c)).length,critical=items.filter(isDueCritical).length;const badge=b.querySelector('.scope-count');badge.hidden=!count;badge.textContent=count;const title=count+' offene Blocker, Entscheidungen oder kritische Fristen';badge.setAttribute('aria-label',title);b.title=title;const urgent=b.querySelector('.scope-critical-count');urgent.hidden=!critical;urgent.textContent=critical+' heute kritisch';});
 if(view==='inbox'&&statusFilter!=='all'){$('#board').innerHTML=cards.length?(statusFilter==='attention'?attentionGroups(cards):group(statusFilters[statusFilter],cards)):empty('Keine passenden Meldungen.','Wähle einen anderen Status oder Bereich.');}
 else if(view==='inbox'){const split=forMeSplit(cards,baseFiltered(data.cards.filter(c=>inScope(c)&&c.archived)));$('#board').innerHTML=(split.now.length?attentionGroups(split.now):filtersActive()&&!split.later.length&&!split.archived.length?empty('Keine passenden Meldungen.','Passe Suche, Projekt oder Priorität an.'):empty('Gerade keine Aufgaben für dich.',split.later.length||split.archived.length?'Gesehenes und Archiviertes liegt unten unter „Für später“.':'Projektmeldungen findest du unter Neue Meldungen und in den Projektansichten.'))+laterSection(split);}
 else if(view==='kanban'){$('#board').innerHTML=`<div class="kanban">${Object.keys(labels).map(status=>{const items=cards.filter(c=>c.status===status);return `<section class="lane"><div class="lane-title"><span>${esc(labels[status])}</span><span>${items.length}</span></div>${items.map(card).join('')||'<p class="hint">Keine Aufgaben</p>'}</section>`;}).join('')}</div>`;}
 else if(view==='mindmap'){$('#board').innerHTML=mindmap(cards);if(cards.length)disposeGraph=mountGraph($('#board .graph-container'),cards,id=>openDetail(id,true),project=>{$('#project-filter').value=project;navigate('kanban');},scope+'|'+$('#project-filter').value+'|'+$('#search').value+'|'+statusFilter);}
 else if(view==='answered'){const items=cards.filter(isAnswered);$('#board').innerHTML=items.length?group('Antwort zugestellt',items):empty('Noch keine zugestellten Antworten.','Nach bestätigtem Versand findest du die Karte hier.');}
 else if(view==='archived'){$('#board').innerHTML=cards.length?group('Archiv',cards.sort((a,b)=>(b.archived_at||0)-(a.archived_at||0))):empty('Das Archiv ist leer.','');}
 else if(view==='changes'){const items=cards.filter(c=>c.unread);$('#board').innerHTML=items.length?group('Noch nicht gesehen',items):empty('Du bist auf dem aktuellen Stand.','Neue Projektmeldungen werden automatisch angezeigt.');}
 else{const masterOverview=renderMasters(visibleBase());const projectRows=names.map(name=>{const items=cards.filter(c=>c.project===name);if(!items.length)return '';return `<button class="project-row" data-project="${esc(name)}"><span><b>${esc(name)}</b><small>${items.filter(isOpen).length} offene Aufgaben</small></span><span class="counts">${attentionCards(items).length} brauchen Aufmerksamkeit<br>${items.filter(c=>c.unread).length} neu ↗</span></button>`;}).join('');$('#board').innerHTML=masterOverview+(projectRows?`<div class="section-label">${esc(uiText('tasksByProject'))}</div>${projectRows}`:'');}
}
function mindmap(cards){if(!cards.length)return empty('Keine passenden Aufgaben.','Passe die Filter an.');return `<div class="graph-container"><div class="graph-controls"><button data-graph="out" aria-label="Graph verkleinern">−</button><span class="graph-zoom">100%</span><button data-graph="in" aria-label="Graph vergrößern">+</button><button data-graph="reset">Zentrieren</button><button data-graph="expand" aria-pressed="false">Große Ansicht</button></div><svg viewBox="0 0 1000 660" aria-label="Interaktives Projektnetz"><g class="graph-layer"></g></svg><div class="graph-legend" aria-label="Legende"><span>${symbolSVG('project')}Großer Knoten: Projekt</span><span>${symbolSVG('question')}Rückfrage / Entscheidung</span><span>${symbolSVG('action')}Freigabe / deine Aktion</span><span>${symbolSVG('waiting')}Wartet</span><span>${symbolSVG('result')}Ergebnis</span><span><i class="legend-membership" aria-hidden="true"></i>Pfeil: gehört zum Projekt</span><span><i class="legend-parent-arrow" aria-hidden="true"></i>Beschrifteter Pfeil: Hauptprojekt → Unteraufgabe</span><span><i class="legend-arrow" aria-hidden="true"></i>Gestrichelter Pfeil: Voraussetzung → Folgeaufgabe</span><span><i class="legend-blocker" aria-hidden="true"></i>Rot: blockiert oder heute kritisch</span><span><i class="legend-working" aria-hidden="true"></i>Ring: Codex arbeitet</span></div><div class="graph-footer"><span class="graph-selection">${cards.length} Meldungen · ${statusFilter==='all'&&!$('#search').value&&!$('#project-filter').value?'Agenten: nur offene Fragen an dich':'Gefilterte Ansicht · Agenten: nur offene Fragen an dich'}</span><button class="graph-show-project" hidden>Projekt öffnen</button></div></div>`;}


async function undoSeen(id){
 const c=data.cards.find(card=>card.id===id);
 if(!c){notify(window.cuntrolI18n.t('seenUndoUnavailable'));return;}
 if(c.unread){notify(window.cuntrolI18n.t('seenUndone'));return;}
 try{await api('seen',{card:id,revision:c.revision,seen:false});await refresh();notify(window.cuntrolI18n.t('seenUndone'));}
 catch(e){await refresh();const current=data.cards.find(card=>card.id===id);notify(current?.unread?window.cuntrolI18n.t('seenUndone'):e.message);}
}
async function openChat(id){const c=data.cards.find(c=>c.id===id);if(!c)return;try{const r=await api('open-chat',{card:id,revision:c.revision});notify(r.message);}catch(e){notify(e.message);}}
async function seen(id){const c=data.cards.find(c=>c.id===id);try{await api('seen',{card:id,revision:c.revision,seen:true});await refresh();notify(window.cuntrolI18n.t('seenMarked'),{label:window.cuntrolI18n.t('undo'),run:()=>undoSeen(id)});}catch(e){notify(e.message);await refresh();}}
function focusReplyInput(){
 const reply=$('#reply'), dialog=$('#detail');
 reply.focus({preventScroll:true});
 reply.setSelectionRange(reply.value.length,reply.value.length);
 reply.scrollTop=reply.scrollHeight;
 // Keep the composer ready to type while showing the context at the top.
 dialog.scrollTop=0;
}
// Patch the open card independently from its composer: source updates must not
// discard a draft, reset a send ID, close evidence, or move keyboard focus.
const detailMarkup=new Map();
const detailFocusKey=el=>{if(!el)return null;const attrs=['id','href','data-action','data-id','data-reply','data-action-retry','aria-label'].map(name=>el.getAttribute(name));return JSON.stringify([el.tagName,...attrs,attrs.some(Boolean)?null:el.textContent]);};
function renderDetail(c){
 const dialog=$('#detail'),scrollTop=dialog.scrollTop;
 if(!sending&&!$('#reply').value.trim())selectedRevision=c.revision;
 $('#archive-detail').textContent=ownerUnavailable(c)?'In Codex archiviert':c.archived?'Wiederherstellen':'Archivieren';
 $('#archive-detail').dataset.archived=String(!c.archived);$('#archive-detail').disabled=archiving.has(c.id)||ownerUnavailable(c);
 renderPriorityDetail(c);
 $('#detail-project').textContent=c.project+(c.visibility==='private'&&data.user?.owner!==false?' · Nur für dich':'');
 const displayed=c.goal_primary?(uiText(goalWorkKeys[c.goal.work_state])||c.goal.work_state):(isWorking(c)?'In Arbeit':labels[c.status]);
 const status=`<span class="badge ${isAttention(c)?'warn':''}" title="Projektstand">${codexRuntime(c)?'Projektstand: ':''}${esc(displayed)}</span>${workingIndicator(c)}`;
 if($('#detail-status').innerHTML!==status)$('#detail-status').innerHTML=status;
 const changed=updatedBlocks.get(c.id)||new Set(),flash=key=>changed.has(key)?' card-update-highlight':'';
 const ownerForm=paperclipForm(c),showSummary=(!ownerForm||c.outcome!==c.paperclip_confirmation?.prompt)&&!repeatsTitle(c);
 const template=document.createElement('template');template.innerHTML=`<div data-detail-block="heading">${urgencyBadge(c)}<h2>${esc(c.title)}</h2>${deadline(c)}</div><div data-detail-block="summary">${sourceWarning(c)}${replyDeliveryWarning(c)}${showSummary?`${codexRuntime(c)?'<h3>Projektmeldung</h3>':''}<p class="detail-summary${flash('outcome')}">${esc(c.outcome)}</p>`:''}</div><div data-detail-block="linked-work">${linkedWorkStatus(c)}</div><div data-detail-block="owner-requests">${ownerForm}</div><div data-detail-block="mail">${mailPreview(c,true)}${ownerForm&&c.paperclip_confirmation?'':recordDetails(c,true)}</div><div data-detail-block="results">${cardResults(c)}</div><div data-detail-block="next"><div class="next${flash('next')}"><strong>Was als Nächstes ansteht</strong>${esc(c.next||'Noch kein nächster Schritt angegeben.')}</div></div><div data-detail-block="waiting">${c.waiting_on&&!ownerOnlyWait(c)?`<h3>Worauf es wartet</h3><p class="${flash('waiting').trim()}">${esc(c.waiting_on)}</p>`:''}</div><div data-detail-block="codex-requests"></div><div data-detail-block="runtime">${codexRuntimeMarkup(c)}</div><div data-detail-block="actions">${directActions(c)}</div><div data-detail-block="dependencies">${dependencyLinks(c)}</div><div data-detail-block="meta"><p class="meta">Stand: ${timeTag(c.verified_at)} · ${esc(c.source)}</p></div><div data-detail-block="history">${c.unread&&c.changes.length>1?`<h3>Seit deinem letzten Check</h3><div class="history">${c.changes.map(h=>`<p><span class="meta">${timeTag(h.at)}</span><br>${esc(h.summary)}</p>`).join('')}</div>`:''}</div><div data-detail-block="replies">${c.replies.length?`<h3>Deine Antworten</h3>${c.replies.map(r=>`<div class="receipt ${esc(r.state)}"><strong>${esc(deliveryLabel(c,r.state))}</strong> <span class="meta">${timeTag(r.at)}</span><p>${esc(r.body)}</p>${r.progress?`<p class="reply-progress" data-progress="${esc(r.progress.state)}">${esc(r.progress.label)}</p>`:''}<p class="hint">${r.state==='delivered'&&!r.progress?(answerOffer(c)?.route==='notify'?esc(r.receipt):c.id?.startsWith('paperclip-')?(r.paperclip_response?'Deine Entscheidung ist übernommen. Der weitere Aufgabenstand folgt nach der Synchronisierung.':'Deine Antwort ist als Kommentar beim Agenten angekommen. Der neue Aufgabenstand folgt nach der Synchronisierung.'):'Der Arbeitsauftrag ist angekommen. Das Ergebnis folgt als neue Projektmeldung.'):esc(r.receipt)}</p>${r.state==='blocked'&&r.revision===c.revision&&r.id===c.replies.find(x=>x.revision===c.revision)?.id?`<button type="button" class="retry-reply" ${sending||c.source_error||!replyDeliveryAvailable(c)?'disabled':''} data-reply="${esc(r.id)}">Erneut zustellen</button>`:''}</div>`).join('')}`:''}</div><div data-detail-block="original">${c.original?`<details data-detail-section="original"><summary class="hint">Original-Projektmeldung</summary><p>${esc(c.original.outcome)}</p><p>${esc(c.original.next)}</p>${c.original.waiting_on?`<p>${esc(c.original.waiting_on)}</p>`:''}</details>`:''}</div><div data-detail-block="evidence"><details data-detail-section="evidence"><summary class="hint">Herkunft und Nachweis</summary><p class="meta">${esc(c.evidence||'Kein zusätzlicher Nachweis hinterlegt.')}</p>${sourceLink(c)}${c.thread_id?`<a class="hint" href="codex://threads/${encodeURIComponent(c.thread_id)}">Zuständige Aufgabe in Codex öffnen ↗</a>`:''}</details></div>`;
 for(const fresh of template.content.children){
  const key=fresh.dataset.detailBlock,html=fresh.innerHTML,old=$('#detail-body [data-detail-block="'+key+'"]');
  if(old&&(key==='codex-requests'||(key==='owner-requests'&&old.querySelector('.paperclip-answer')&&detailMarkup.get('owner-requests-revision')===`${c.revision}|${Boolean(c.source_error)}`&&!answerWasSubmitted(c))||detailMarkup.get(key)===html))continue;
  const focusKey=old?.contains(document.activeElement)?detailFocusKey(document.activeElement):null;
  const expanded=new Set([...old?.querySelectorAll('details[open]')||[]].map(d=>d.dataset.detailSection||d.querySelector('summary')?.textContent));
  fresh.querySelectorAll('details').forEach(d=>d.open=expanded.has(d.dataset.detailSection||d.querySelector('summary')?.textContent));
  const replacement=fresh.cloneNode(true);
  if(old)old.replaceWith(replacement);else $(['history','replies','original','evidence'].includes(key)?'#detail-secondary':'#detail-primary').append(replacement);
  if(focusKey){const target=[...replacement.querySelectorAll('button,a,summary,[tabindex]')].find(el=>detailFocusKey(el)===focusKey);(target||$('#close-detail')).focus({preventScroll:true});}
  detailMarkup.set(key,html);
  if(key==='owner-requests')detailMarkup.set('owner-requests-revision',`${c.revision}|${Boolean(c.source_error)}`);
 }
 renderCodexRequests(c);
 const choices=orderedChoices(hasRuntimeRequest(c)?[]:actionableChoices(c)).map(choice=>choiceButton(choice,!replyDeliveryAvailable(c)?'disabled':'')).join('')+detailOfferChoices(c);
 if($('#choices').innerHTML!==choices){const focused=document.activeElement?.closest('#choices [data-choice]')?.dataset.choice;$('#choices').innerHTML=choices;if(focused)[...$('#choices').children].find(b=>b.dataset.choice===focused)?.focus({preventScroll:true});}
 $('#reply-form').hidden=Boolean(c.source_error)||ownerUnavailable(c)||(!answerOffer(c)&&!c.id?.startsWith('paperclip-')&&!c.thread_id&&!data.demo);
 const route=answerOffer(c)?.route;
 $('label[for="reply"]').textContent=hasRuntimeRequest(c)?'Weitere Anweisung an die zuständige Aufgabe':route==='notify'?'Deine Antwort an die fragende Session':route==='paperclip_issue'?'Kommentar an das Ticket':route==='paperclip_approval'?'Kommentar zur Freigabe':c.id?.startsWith('paperclip-')?'Freitext-Antwort an den Agenten':'Deine Antwort oder nächste Anweisung';
 $('#reply').placeholder=answerOffer(c)?.placeholder||'Was soll als Nächstes passieren?';$('#reply').title=answerOffer(c)?.note||'';
 $('#send').disabled=sending||Boolean(unresolvedNativeReply(c))||!replyDeliveryAvailable(c);
 $('#detail-update').hidden=selectedRevision===c.revision;
 $('#detail').classList.toggle('has-results',!!c.attachments?.length);
 dialog.scrollTop=scrollTop;
}
function openDetail(id,focusReply=false){
 const c=data.cards.find(c=>c.id===id);if(!c)return;
 selected=id;selectedRevision=c.revision;messageId=null;sentText=null;
 $('#reply').value=sessionStorage.getItem('draft:'+id)||'';$('#reply-error').hidden=true;
 detailMarkup.clear();$('#detail-primary').replaceChildren();$('#detail-secondary').replaceChildren();renderDetail(c);
 $('#detail').showModal();$('#detail').scrollTop=0;
 if(focusReply){const native=$('[data-detail-block="owner-requests"] input:not(:disabled),[data-detail-block="owner-requests"] textarea:not(:disabled),[data-detail-block="owner-requests"] button:not(:disabled),[data-detail-block="codex-requests"] input:not(:disabled),[data-detail-block="codex-requests"] textarea:not(:disabled),[data-detail-block="codex-requests"] button:not(:disabled)');if(native)native.focus({preventScroll:true});else if(!$('#reply-form').hidden)focusReplyInput();}
}
$('#use-current-detail').onclick=()=>{const c=data.cards.find(c=>c.id===selected);if(!c||sending)return;selectedRevision=c.revision;messageId=null;sentText=null;$('#detail-update').hidden=true;$('#reply-error').hidden=true;$('#reply').focus({preventScroll:true});};
$('#board').addEventListener('click',e=>{const b=e.target.closest('button');if(!b)return;if(b.dataset.actionRetry){retryActionResult(b.dataset.id,b.dataset.actionRetry);}else if(b.dataset.action){runDirectAction(b.dataset.id,b.dataset.action);}else if(b.classList.contains('card-choice')){const c=data.cards.find(c=>c.id===b.dataset.id);if(c)sendAnswer(c.id,c.revision,b.dataset.choice,false);}else if(b.classList.contains('seen'))seen(b.dataset.id);else if(b.classList.contains('open-chat'))openChat(b.dataset.id);else if(b.classList.contains('open'))openDetail(b.dataset.id,b.dataset.focusReply==='true');else if(b.dataset.project){$('#project-filter').value=b.dataset.project;navigate('kanban');}});
document.querySelectorAll('[data-view]').forEach(b=>b.onclick=()=>{$('#more-nav').open=false;navigate(b.dataset.view);});['#search','#project-filter'].forEach(s=>$(s).addEventListener('input',render));$('#close-detail').onclick=()=>closeDialog($('#detail'));$('#detail').addEventListener('click',e=>{if(e.target===$('#detail')){const r=$('#detail').getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)closeDialog($('#detail'));}});$('#choices').onclick=e=>{const b=e.target.closest('[data-choice]');if(b){$('#reply').value=b.dataset.choice;$('#reply').dispatchEvent(new Event('input'));$('#reply').focus();}};$('#reply').oninput=()=>{if(selected)sessionStorage.setItem('draft:'+selected,$('#reply').value);};
// Explicit Escape handling also works when the reply field has focus in Chromium variants.
function closeDialog(dialog){if(dialog.id==='detail'&&selected)sessionStorage.setItem('draft:'+selected,$('#reply').value);const previous=restoringDialogFocus;restoringDialogFocus=true;try{dialog.close();}finally{restoringDialogFocus=previous;}if(dialog.id==='pair-dialog')$('#pair-link').value='';}
document.addEventListener('keydown',e=>{
 if(e.key!=='Escape'||e.isComposing)return;
 const dialog=[...document.querySelectorAll('dialog[open]')].at(-1);
 if(dialog){e.preventDefault();e.stopPropagation();closeDialog(dialog);}
 else if($('.graph-container.expanded')){e.preventDefault();$('.graph-container [data-graph="expand"]').click();}
},true);
document.querySelectorAll('dialog').forEach(dialog=>dialog.addEventListener('cancel',e=>{e.preventDefault();closeDialog(dialog);}));
$('#reply-form').addEventListener('keydown',e=>{
 if(e.key!=='Enter'||!(e.ctrlKey||e.metaKey)||e.altKey||e.isComposing)return;
 e.preventDefault();
 if(e.repeat||sending||$('#send').disabled||$('#reply-form').hidden)return;
 $('#reply-form').requestSubmit($('#send'));
});
async function sendAnswer(id,revision,text,fromForm=true,retryId=null,paperclipResponse=null,choice=null){
 if(sending)return;
 const target=data.cards.find(c=>c.id===id);
 if(!target||!replyDeliveryAvailable(target)){notify(target?.reply_delivery?.message||'Für diese Karte ist noch keine Zustellung eingerichtet.');return;}
 text=text.trim();if(!text){notify('Bitte eine Antwort eingeben.');return;}
 sending=true;notify('Antwort wird zugestellt …');$('#send').disabled=true;$('#send').textContent='Wird zugestellt …';$('#reply-error').hidden=true;
 document.querySelectorAll('.card-choice,.retry-reply,.offer-choice,.card-reply-form button').forEach(b=>b.disabled=true);
 const draft=sessionStorage.getItem('draft:'+id);
 let rid=retryId||crypto.randomUUID();
 if(fromForm){if(text!==sentText){messageId=rid;sentText=text;}else if(messageId){rid=messageId;}}
 try{
  await api('reply',{card:id,revision,text,id:rid,...(paperclipResponse?{paperclip_response:paperclipResponse}:{}),...(choice?{choice}:{})});await refresh();
  const c=data.cards.find(c=>c.id===id),receipt=c?.replies.find(r=>r.id===rid);
  const confirmed=receipt?.state==='delivered'||(data.demo&&receipt?.state==='demo');
  if(confirmed){
   if(fromForm&&sessionStorage.getItem('draft:'+id)===draft)sessionStorage.removeItem('draft:'+id);
   if(selected===id&&$('#detail').open)closeDialog($('#detail'));
  }else if(fromForm&&selected===id){
   if(c)renderDetail(c);
  }
  notify(receipt?.state?deliveryLabel(c,receipt.state):'Antwort gespeichert.');
 }catch(err){
  if(paperclipResponse)await refresh().catch(()=>{});
  if(fromForm&&selected===id){$('#reply-error').textContent=err.message;$('#reply-error').hidden=false;}
  notify(err.message);
 }finally{
  sending=false;$('#send').disabled=Boolean(unresolvedNativeReply(data.cards.find(c=>c.id===selected)))||!replyDeliveryAvailable(data.cards.find(c=>c.id===selected));$('#send').textContent='Antwort senden ↗';
  document.querySelectorAll('.card-choice').forEach(b=>b.disabled=!replyDeliveryAvailable(data.cards.find(c=>c.id===b.dataset.id)));
  document.querySelectorAll('.offer-choice,.card-reply-form button').forEach(b=>{const id=b.dataset.id||b.closest('form')?.dataset.cardReply;b.disabled=!canAnswerOnCard(data.cards.find(c=>c.id===id));});
  document.querySelectorAll('.retry-reply').forEach(b=>b.disabled=!replyDeliveryAvailable(data.cards.find(c=>c.id===selected)));
 }
}
$('#reply-form').onsubmit=e=>{e.preventDefault();sendAnswer(selected,selectedRevision,$('#reply').value);};
function submitPaperclipForm(form,submitter){
 const c=data.cards.find(card=>card.id===selected),error=form.querySelector('.paperclip-error');
 if(!c||!error||sending)return;
 error.hidden=true;let answer='',response;
 if(form.dataset.paperclipForm==='confirmation'){
  const confirmation=c.paperclip_confirmation,reason=form.elements.reason.value.trim();
  if(!confirmation)return;
  if(!['accept','reject'].includes(submitter?.dataset?.paperclipDecision))return;
  if(submitter.dataset.paperclipDecision==='reject'){
   if(confirmation.reject_requires_reason&&!reason){error.textContent='Bitte beschreibe die andere Entscheidung.';error.hidden=false;form.elements.reason.focus();return;}
   answer=`${confirmation.prompt}\nAntwort: ${confirmation.reject}${reason?'\nBegründung / Alternative: '+reason:''}`;
  }else answer=`${confirmation.prompt}\nAntwort: ${confirmation.accept}`;
  response={decision:submitter.dataset.paperclipDecision,reason:submitter.dataset.paperclipDecision==='reject'?reason:''};
 }else{
  const lines=[],answers=[];
  for(const [index,question] of (c.paperclip_questions||[]).entries()){
   const selections=[];
   const field=form.querySelector(`[data-question="${index}"]`),picked=[...field.querySelectorAll('input:checked')].map(input=>{
    const option=question.options[Number(input.value)],extra=field.querySelector(`[data-option-text="${input.value}"]`)?.value.trim();
    if(option.free_text&&!extra)return null;
    selections.push({option:Number(input.value),text:extra||''});
    return option.label+(extra?': '+extra:'');
   });
   if(picked.includes(null)){error.textContent='Bitte ergänze die Angaben zur gewählten Option.';error.hidden=false;field.scrollIntoView({block:'nearest'});return;}
   const other=field.querySelector('[data-other]')?.value.trim();if(other)picked.push(other);
   if(question.required&&!picked.length){error.textContent='Bitte beantworte alle Pflichtfragen.';error.hidden=false;field.scrollIntoView({block:'nearest'});return;}
   if(picked.length)lines.push(`${question.prompt}\nAntwort: ${picked.join('; ')}`);
   answers.push({selections,other:other||''});
  }
  answer=lines.join('\n\n');response={answers};
 }
 if(!answer||answer.length>8000){error.textContent='Die Antwort muss zwischen 1 und 8000 Zeichen enthalten.';error.hidden=false;return;}
 sendAnswer(c.id,c.revision,answer,false,null,response);
}
$('#choices').addEventListener('click',e=>{const b=e.target.closest('button[data-offer-choice]');if(b){e.preventDefault();e.stopPropagation();sendOfferChoice(b.dataset.id,b.dataset.offerChoice,$('#reply').value);}},true);
$('#detail-body').addEventListener('submit',e=>{const paperclip=e.target.closest('.paperclip-answer');if(paperclip){e.preventDefault();submitPaperclipForm(paperclip,e.submitter);return;}const form=e.target.closest('.codex-request');if(form){e.preventDefault();sendCodexRequest(form);}});
$('#detail-body').addEventListener('click',e=>{const button=e.target.closest('[data-paperclip-decision]');if(button)submitPaperclipForm(button.closest('.paperclip-answer'),button);});
$('#detail-body').addEventListener('click',e=>{const native=e.target.closest('[data-native-decision]');if(native){sendCodexRequest(native.closest('.codex-request'),native.dataset.nativeDecision);return;}const dep=e.target.closest('.dependency-link');if(dep){openDetail(dep.dataset.id);return;}const retry=e.target.closest('button[data-action-retry]');if(retry){retryActionResult(retry.dataset.id,retry.dataset.actionRetry);return;}const action=e.target.closest('button[data-action]');if(action){runDirectAction(action.dataset.id,action.dataset.action);return;}const b=e.target.closest('.retry-reply');if(!b)return;const c=data.cards.find(c=>c.id===selected),r=c?.replies.find(r=>r.id===b.dataset.reply);if(r?.state==='blocked'&&r.revision===c.revision)sendAnswer(c.id,c.revision,r.body,false,r.id,r.paperclip_response);});

function applyTheme(theme, persist=false){const dark=theme!=='light';document.body.classList.toggle('dark',dark);$('#theme').setAttribute('aria-pressed',String(dark));$('#theme-label').textContent=dark?'Violett':'Hell';$('#theme').title=dark?'Zum hellen Design wechseln':'Zum dunkelvioletten Design wechseln';if(persist){try{localStorage.setItem('cuntrol-theme',dark?'dark':'light');}catch{}}}
let savedTheme='dark';try{savedTheme=localStorage.getItem('cuntrol-theme')||'dark';}catch{}
applyTheme(savedTheme);
$('#theme').onclick=()=>applyTheme(document.body.classList.contains('dark')?'light':'dark',true);
// An explicit choice applies to every operational animation.  "Auto" still
// follows the system preference; a user who turns indicators on expects the
// card, graph, and spinner to agree.
const motionPreference=matchMedia('(prefers-reduced-motion: reduce)');
let workMotion='auto';try{workMotion=localStorage.getItem('cuntrol-work-motion')||'auto';}catch{}
function applyWorkMotion(choice,persist=false){workMotion=choice;const enabled=choice==='on'||(choice!=='off'&&!motionPreference.matches);document.body.dataset.workMotion=enabled?'on':'off';const label='Arbeitsanzeigen: '+(enabled?'an':'aus');$('#motion-label').textContent=label;$('#motion-toggle').setAttribute('aria-label',label);$('#motion-toggle').title=label;$('#motion-toggle').setAttribute('aria-pressed',String(enabled));if(persist){try{localStorage.setItem('cuntrol-work-motion',choice);}catch{}}}
const requestedMotion=new URLSearchParams(location.search).get('motion');
if(requestedMotion==='on'||requestedMotion==='off'){applyWorkMotion(requestedMotion,true);const url=new URL(location.href);url.searchParams.delete('motion');history.replaceState(null,'',url);}else applyWorkMotion(workMotion);
motionPreference.addEventListener('change',()=>{if(workMotion==='auto')applyWorkMotion('auto');});
$('#motion-toggle').onclick=()=>applyWorkMotion(document.body.dataset.workMotion==='on'?'off':'on',true);
async function login(token){await api('session',{token});sessionRequired=false;$('#access').value='';await refresh();}
$('#login-form').onsubmit=async e=>{
 e.preventDefault();const button=$('#login-form button');button.disabled=true;$('#login-error').hidden=true;
 try{await login($('#access').value);}
 catch(error){
  if(error.status===401)requireSession(error);
  else{sessionRequired=false;$('#login-error').textContent='Der Arbeitsraum ist gerade nicht erreichbar. Die Verbindung wird erneut geprüft.';$('#login-error').hidden=false;recoverConnection();}
 }finally{button.disabled=false;}
};
(async()=>{
 const token=new URLSearchParams(location.hash.slice(1)).get('token');if(token){const clean=new URL(location.href);clean.hash='';history.replaceState(null,'',clean);}saveLocation(true);
 try{if(token)await login(token);else await refresh();}
 catch(error){if(error.status===401)requireSession(error);else{sessionRequired=false;recoverConnection();}}
})();

$('#pair-device').onclick=async()=>{
 $('#pair-device').disabled=true;
 try{const r=await api('pair',{});$('#pair-link').value=r.url;$('#pair-status').textContent='Auf dem anderen Gerät öffnen. Nach der Anmeldung bleibt dieser Browser verbunden.';$('#pair-dialog').showModal();}
 catch(e){notify(e.message);}
 finally{$('#pair-device').disabled=false;}
};
$('#close-pair').onclick=()=>{$('#pair-dialog').close();$('#pair-link').value='';};
$('#copy-pair').onclick=async()=>{try{await navigator.clipboard.writeText($('#pair-link').value);$('#pair-status').textContent='Kopiert. Öffne den Link jetzt auf dem anderen Gerät.';}catch{$('#pair-link').focus();$('#pair-link').select();$('#pair-status').textContent='Bitte den markierten Link kopieren.';}};

// Signed-in devices (cuntrol/devices.py): each one can be signed out on its own; the owner also
// sees and signs out members' devices, locks a member out completely and ends the shared login from before.
// A destructive button asks once more by changing its label; the second click within 5 s acts.
function confirmClick(button,label,act){
 if(button.dataset.armed){delete button.dataset.armed;button.textContent=button.dataset.label;return act();}
 button.dataset.label=button.textContent;button.dataset.armed='1';button.textContent=label;
 setTimeout(()=>{if(button.isConnected&&button.dataset.armed){delete button.dataset.armed;button.textContent=button.dataset.label;}},5000);
}
const deviceVia={'Zugangsschlüssel':'mit Zugangsschlüssel','Gerätelink':'per Gerätelink','Einladung':'per Einladung','Startlink':'per Startlink','übernommen':'aus alter Anmeldung übernommen'};
function renderDevices(r){
 const owner=data.user?.owner!==false,people=[{id:'owner',name:owner?'Veit':(data.user?.name||'Ich')},...(r.members||[])];
 if(!owner)people[0]={id:data.user?.id,name:data.user?.name||'Ich'};
 $('#devices-list').innerHTML=people.map(person=>{
  const rows=r.devices.filter(d=>d.user===person.id);
  const lock=owner&&person.id!=='owner'?`<button type="button" class="danger" data-lock-member="${esc(person.id)}">${esc(person.name)} komplett sperren</button>`:'';
  return `<section class="device-person"><h3>${esc(person.name)}${owner&&person.id!=='owner'?' <small>Mitglied</small>':''}</h3>${rows.length?`<ul class="device-list">${rows.map(d=>`<li><div><b>${esc(d.label)}</b>${d.current?' <span class="badge new">dieses Gerät</span>':''}<small>${esc(deviceVia[d.via]||d.via||'angemeldet')} · zuletzt aktiv ${esc(relativeTime(new Date(d.last_seen*1000).toISOString()))}</small></div><button type="button" data-revoke-device="${esc(d.id)}">Abmelden</button></li>`).join('')}</ul>`:'<p class="hint">Kein Gerät angemeldet.</p>'}${lock}</section>`;
 }).join('');
 const legacy=Object.entries(r.legacy||{});
 $('#devices-legacy').innerHTML=owner?`<section class="device-person"><h3>Alte gemeinsame Anmeldung</h3><p class="hint">${legacy.length?`Seit dem letzten Neustart noch benutzt von: ${legacy.map(([uid,at])=>esc((people.find(p=>p.id===uid)||{name:uid}).name)+' ('+esc(relativeTime(new Date(at*1000).toISOString()))+')').join(', ')}. Geräte mit der alten Anmeldung erscheinen hier, sobald sie sich einmal melden.`:'Seit dem letzten Neustart hat sich kein Gerät mehr mit der alten gemeinsamen Anmeldung gemeldet.'} Beenden meldet alle Geräte ab, die noch nicht in der Liste stehen.</p><button type="button" class="danger" id="end-legacy">Alte Anmeldung beenden</button></section>`:'';
}
async function loadDevices(){try{renderDevices(await api('devices'));}catch(e){$('#devices-list').innerHTML=`<p class="error">${esc(e.message)}</p>`;}}
$('#devices-open').onclick=async()=>{$('#devices-list').innerHTML='<p class="hint">Lädt …</p>';$('#devices-legacy').innerHTML='';$('#devices-dialog').showModal();await loadDevices();};
$('#close-devices').onclick=()=>$('#devices-dialog').close();
$('#devices-dialog').addEventListener('click',event=>{
 const button=event.target.closest('button');if(!button)return;
 const run=async(path,body,done)=>{button.disabled=true;try{const r=await api(path,body);if(done)done(r);else renderDevices(r);}catch(e){notify(e.message);}finally{button.disabled=false;}};
 if(button.dataset.revokeDevice){
  const here=button.closest('li')?.querySelector('.badge');
  confirmClick(button,here?'Dich hier abmelden?':'Wirklich abmelden?',()=>run('devices/revoke',{id:button.dataset.revokeDevice},here?()=>location.reload():null));
 }else if(button.dataset.lockMember){
  confirmClick(button,'Alle Geräte, Schlüssel und Einladungen sperren?',()=>run('devices/revoke-member',{user:button.dataset.lockMember},r=>{renderDevices(r);notify(`${r.revoked.devices} Gerät(e) abgemeldet. Neuer Zugang nur mit neuer Einladung.`);}));
 }else if(button.id==='end-legacy'){
  confirmClick(button,'Wirklich beenden?',()=>run('devices/end-legacy',{},r=>{renderDevices(r);notify('Alte Anmeldung beendet. Dieses Gerät bleibt angemeldet.');}));
 }else if(button.id==='logout-here'){
  confirmClick(button,'Wirklich abmelden?',()=>run('logout',{},()=>location.reload()));
 }
});

if('serviceWorker' in navigator)navigator.serviceWorker.register('/sw.js').catch(()=>{});

document.querySelectorAll('[data-scope]').forEach(b=>b.onclick=()=>{$('#project-filter').value='';$('#search').value='';navigate(view,b.dataset.scope);});

$('#metrics').addEventListener('click',event=>{const button=event.target.closest('button[data-status-filter]');if(button)selectStatus(button.dataset.statusFilter);});

// Mouse exit closes the secondary menu; keyboard focus keeps its labels available.
$('.sidebar').addEventListener('pointerleave',()=>{if(matchMedia('(min-width:741px) and (hover:hover)').matches&&!$('.sidebar').querySelector(':focus-visible'))$('#more-nav').open=false;});
$('.sidebar').addEventListener('focusout',event=>{if(!$('.sidebar').contains(event.relatedTarget))$('#more-nav').open=false;});
document.addEventListener('keydown',event=>{if(event.key==='Escape'&&$('#more-nav').open){$('#more-nav').open=false;$('#more-nav summary').focus();}});

async function archiveCard(id,archived,expected=null){
 const c=data.cards.find(c=>c.id===id);if(!c||ownerUnavailable(c)||archiving.has(id))return;
 archiving.add(id);document.querySelectorAll('[data-card-archive]').forEach(b=>{if(b.dataset.cardArchive===id)b.disabled=true;});if(selected===id)$('#archive-detail').disabled=true;
 try{
  await api('archive',{card:id,revision:expected||c.revision,archived});
  c.archived=archived;c.archived_at=archived?Date.now()/1000:null;
  if(selected===id&&$('#detail').open)closeDialog($('#detail'));
  render();$('#board').focus({preventScroll:true});notify(archived?'Archiviert. Unter Mehr → Archiv wiederherstellbar.':'Wiederhergestellt.');
  refresh().catch(e=>notify(e.message));
 }catch(e){notify(e.message);}
 finally{archiving.delete(id);document.querySelectorAll('[data-card-archive]').forEach(b=>{if(b.dataset.cardArchive===id)b.disabled=false;});if(selected===id)$('#archive-detail').disabled=false;}
}
// Live updates redraw the board: remember whether "Für später" and its archive are open ("toggle" does not bubble).
$('#board').addEventListener('toggle',event=>{const key=event.target.dataset?.forLater;if(key)forLater[key]=event.target.open;},true);
$('#board').addEventListener('click',event=>{const button=event.target.closest('[data-card-archive]');if(button)archiveCard(button.dataset.cardArchive,button.dataset.archived==='true');});
$('#board').addEventListener('change',event=>{const select=event.target.closest('[data-card-priority]');if(select){select.blur();setPriority(select.dataset.cardPriority,select.value);}});
$('#board').addEventListener('focusout',event=>{if(renderPending&&event.target.matches?.('[data-card-priority]'))setTimeout(()=>{if(renderPending)render();});});
$('#board').addEventListener('toggle',event=>{if(event.target.classList?.contains('low-fold'))lowFoldOpen=event.target.open;},true);
$('#priority-detail').addEventListener('change',event=>{if(selected)setPriority(selected,event.target.value);});
$('#area-filter').addEventListener('input',event=>{areaFilter=AREAS.includes(event.target.value)?event.target.value:'all';saveLocation(true);render();});
$('#priority-filter').addEventListener('input',event=>{priorityFilter=PRIORITY_LEVELS.includes(event.target.value)?event.target.value:'all';saveLocation(true);render();});
$('#archive-detail').onclick=()=>archiveCard(selected,$('#archive-detail').dataset.archived==='true',data.cards.find(c=>c.id===selected)?.revision);
window.addEventListener('cuntrol:languagechange',()=>{relativeFormat=new Intl.RelativeTimeFormat(window.cuntrolI18n.locale(),{numeric:'auto'});render();renderIntakeHealth();if(selected&&$('#detail').open){const current=data.cards.find(card=>card.id===selected);if(current)renderDetail(current);}window.cuntrolI18n.localize();});

// Posteingang: owner questions from Claude chats and Phantasia, served under /inbox/.
(() => {
  const link = document.getElementById('nav-inbox');
  if (!link) return;
  const badge = document.getElementById('nav-inbox-count');
  async function update() {
    try {
      const res = await fetch('/inbox/api/count', {credentials: 'same-origin'});
      if (res.status === 404 || res.status === 403) { link.hidden = true; return; }  // 403: a member (Luka)
      if (!res.ok) return;
      const c = await res.json();
      badge.textContent = c.open;
      badge.hidden = !c.open;
      link.title = `Posteingang: ${c.alarm ? c.alarm + ' Störungen, ' : ''}${c.support} Support-Entscheidungen, ${c.todo ? c.todo + ' To-dos, ' : ''}${c.claude} Claude-Fragen offen`;
    } catch (_) { /* offline: keep the last count */ }
  }
  update();
  setInterval(() => { if (!document.hidden) update(); }, 30000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) update(); });
})();
