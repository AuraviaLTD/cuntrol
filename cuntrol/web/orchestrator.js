'use strict';
(()=>{
 const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const time=value=>{if(!value)return '—';const date=typeof value==='number'?new Date(value*1000):new Date(value);return Number.isNaN(date.getTime())?'—':date.toLocaleString(undefined,{dateStyle:'medium',timeStyle:'short'});};
 const PLATFORMS={codex:'Codex Desktop',opencode:'opencode'};
 // Queued work is shown in its own column, so an empty lane never hides a
 // package that simply has nowhere to run.
 const HOLDING='__queue__';
 const NO_PROJECT='Ohne Projekt';
 let cache=null,loading=null,openLane=null,frameLane=null,observer=null,knownCards=[];
 let grouping=localStorage.getItem('cuntrol:lane-grouping')==='lane'?'lane':'project';

 async function load(force=false){
  if(!force&&cache)return cache;
  if(!loading)loading=window.cuntrolApi('orchestrator').then(data=>(cache=data,data)).finally(()=>loading=null);
  return loading;
 }

 function gauge(lane){
  const capacity=lane.capacity||{},percent=capacity.remaining_percent;
  const known=typeof percent==='number';
  const circumference=2*Math.PI*16,filled=known?Math.max(0,Math.min(100,percent))/100:1;
  // A lane without a measurable quota shows a full ring in its state colour;
  // the number is never invented, only the state is drawn.
  return `<svg class="lane-gauge" viewBox="0 0 40 40" role="img" aria-label="${esc(capacity.label||'')}${known?`, ${Math.round(percent)} Prozent`:''}">
   <circle class="lane-gauge-track" cx="20" cy="20" r="16"></circle>
   <circle class="lane-gauge-value" cx="20" cy="20" r="16" stroke-dasharray="${(circumference*filled).toFixed(2)} ${circumference.toFixed(2)}" transform="rotate(-90 20 20)"></circle>
   <text class="lane-gauge-text" x="20" y="20" text-anchor="middle" dominant-baseline="central">${known?Math.round(percent)+'%':'·'}</text>
  </svg>`;
 }

 function packagePill(item){
  const dispatch=(item.dispatches||[]).at(-1)||{};
  const attempts=item.attempts>1?`<span class="lane-attempts" title="Zustellversuche">${item.attempts}×</span>`:'';
  const reconcile=item.state==='needs_reconcile'?`<div class="lane-reconcile">
    <p>${esc(item.note||'Die Zustellung wurde nicht bestätigt.')}</p>
    <div class="lane-reconcile-actions">
     <button type="button" class="quiet" data-reconcile="resume" data-package="${esc(item.id)}">Es lief nichts — neu einplanen</button>
     <button type="button" class="quiet" data-reconcile="completed" data-package="${esc(item.id)}">War erledigt</button>
    </div></div>`:'';
  return `<article class="lane-package" data-state="${esc(item.state)}">
   <div class="lane-package-head"><h3>${esc(item.title)}</h3>${attempts}</div>
   <p class="lane-package-target" title="Arbeitsziel">${esc(item.target)}</p>
   <p class="lane-package-state">${esc(item.label||item.state)}${dispatch.at?` · ${esc(time(dispatch.at))}`:''}</p>
   ${item.note&&item.state!=='needs_reconcile'?`<p class="lane-package-note">${esc(item.note)}</p>`:''}
   ${reconcile}
  </article>`;
 }

 function column(lane,packages){
  const capacity=lane.capacity||{};
  const embeddable=lane.platform==='opencode';
  const open=embeddable?`<button type="button" class="quiet lane-open" data-open-lane="${esc(lane.id)}" aria-pressed="${frameLane===lane.id}">${frameLane===lane.id?'Oberfläche schließen':'Oberfläche öffnen'}</button>`:'';
  return `<section class="lane-column" data-lane="${esc(lane.id)}" data-capacity="${esc(capacity.state||'unknown')}">
   <div class="lane-head">
    ${gauge(lane)}
    <div class="lane-identity">
     <h2>${esc(lane.label)}</h2>
     ${(()=>{const detail=lane.model||PLATFORMS[lane.platform]||lane.platform;
       return detail===lane.label?'':`<p class="lane-platform">${esc(detail)}</p>`;})()}
     <p class="lane-capacity-label"><span class="lane-dot"></span>${esc(capacity.label||'')}</p>
     <p class="lane-reason">${esc(capacity.reason||'')}</p>
    </div>
    ${open}
   </div>
   <div class="lane-packages">${packages.map(packagePill).join('')||'<p class="hint">Keine Arbeit auf dieser Lane.</p>'}</div>
  </section>`;
 }

 function holdingColumn(packages){
  return `<section class="lane-column lane-holding" data-lane="${HOLDING}" data-capacity="queue">
   <div class="lane-head">
    <div class="lane-identity">
     <h2>Warteschlange</h2>
     <p class="lane-platform">Noch keiner Lane zugeteilt</p>
     <p class="lane-reason">Pakete wandern automatisch auf die erste Lane mit freiem Kontingent.</p>
    </div>
   </div>
   <div class="lane-packages">${packages.map(packagePill).join('')||'<p class="hint">Nichts wartet.</p>'}</div>
  </section>`;
 }

 // Capacity stays visible in both groupings: it is the reason work moves.
 function capacityStrip(lanes){
  return `<div class="lane-capacity-strip">${lanes.map(lane=>`
   <div class="lane-capacity-item" data-capacity="${esc(lane.capacity.state)}" title="${esc(lane.capacity.reason||'')}">
    ${gauge(lane)}
    <div><strong>${esc(lane.label)}</strong>
     <span><span class="lane-dot"></span>${esc(lane.capacity.label||'')}</span></div>
    ${lane.platform==='opencode'?`<button type="button" class="quiet lane-open" data-open-lane="${esc(lane.id)}" aria-pressed="${frameLane===lane.id}">${frameLane===lane.id?'Schließen':'Öffnen'}</button>`:''}
   </div>`).join('')}</div>`;
 }

 function laneChip(lanes,id){
  if(!id)return '<span class="lane-chip" data-capacity="queue">Noch keine Lane</span>';
  const lane=lanes.find(l=>l.id===id);
  return `<span class="lane-chip" data-capacity="${esc(lane?lane.capacity.state:'unknown')}">${esc(lane?lane.label:id)}</span>`;
 }

 // The hierarchy the owner actually thinks in: project, then the target that
 // may hold only one writer, then the packages competing for it.
 function hierarchy(packages,lanes){
  const active=packages.filter(p=>p.state!=='done'&&p.state!=='failed');
  if(!active.length)return `<div class="lane-empty">Noch keine Arbeitspakete. Lege oben eins an.</div>`;
  const projects=new Map();
  for(const item of active){
   const key=(item.project||'').trim()||NO_PROJECT;
   if(!projects.has(key))projects.set(key,new Map());
   const targets=projects.get(key);
   if(!targets.has(item.target))targets.set(item.target,[]);
   targets.get(item.target).push(item);
  }
  const ordered=[...projects.entries()].sort((a,b)=>a[0]===NO_PROJECT?1:b[0]===NO_PROJECT?-1:a[0].localeCompare(b[0]));
  return `<div class="lane-tree">${ordered.map(([project,targets])=>{
   const count=[...targets.values()].reduce((sum,items)=>sum+items.length,0);
   const attention=[...targets.values()].flat().filter(p=>p.state==='needs_reconcile'||p.state==='blocked').length;
   return `<details class="lane-project" open>
    <summary><span class="lane-tree-name">${esc(project)}</span>
     <span class="lane-tree-meta">${count} Paket${count===1?'':'e'}${attention?` · ${attention} brauchen dich`:''}</span></summary>
    ${[...targets.entries()].sort((a,b)=>a[0].localeCompare(b[0])).map(([target,items])=>{
      // One writer per target: a second package here is waiting by design.
      const holder=items.find(p=>p.state==='running'||p.state==='dispatched');
      return `<div class="lane-target">
       <div class="lane-target-head"><span class="lane-target-name" title="Arbeitsziel">${esc(target)}</span>
        ${items.length>1?`<span class="lane-target-note">${holder?'einer arbeitet, der Rest wartet':'wartet'}</span>`:''}</div>
       <ul class="lane-tree-packages">${items.map(p=>`<li data-state="${esc(p.state)}">
         <div class="lane-tree-row"><span class="lane-tree-title">${esc(p.title)}</span>${laneChip(lanes,p.lane)}</div>
         <span class="lane-tree-state">${esc(p.label||p.state)}${p.attempts>1?` · ${p.attempts} Versuche`:''}</span>
         ${p.state==='needs_reconcile'?`<div class="lane-reconcile">
           <p>${esc(p.note||'Die Zustellung wurde nicht bestätigt.')}</p>
           <div class="lane-reconcile-actions">
            <button type="button" class="quiet" data-reconcile="resume" data-package="${esc(p.id)}">Es lief nichts — neu einplanen</button>
            <button type="button" class="quiet" data-reconcile="completed" data-package="${esc(p.id)}">War erledigt</button>
           </div></div>`:p.note?`<span class="lane-tree-note">${esc(p.note)}</span>`:''}
        </li>`).join('')}</ul>
      </div>`;}).join('')}
   </details>`;}).join('')}</div>`;
 }

 function groupingSwitch(){
  return `<div class="lane-grouping" role="group" aria-label="Gruppierung">
   <button type="button" data-grouping="project" aria-pressed="${grouping==='project'}">Nach Projekt</button>
   <button type="button" data-grouping="lane" aria-pressed="${grouping==='lane'}">Nach Lane</button>
  </div>`;
 }

 // A lane that still asks must not do it invisibly: an unanswered question
 // stops the package, so it belongs in the cockpit, not only in the lane UI.
 function pendingRequests(list,lanes){
  if(!list||!list.length)return '';
  return `<div class="notice lane-requests" role="alert">
   <strong>${list.length} offene Rückfrage${list.length===1?'':'n'} einer Lane</strong>
   <ul>${list.map(r=>`<li>
    <span class="lane-request-kind">${esc(r.kind==='permission'?'Freigabe':'Frage')}</span>
    ${esc(r.title||'Ohne Titel')}
    <span class="lane-request-lane">${esc((lanes.find(l=>l.id===r.lane)||{}).label||r.lane)}</span>
    ${r.detail?`<span class="lane-request-detail">${esc(r.detail.slice(0,300))}</span>`:''}
   </li>`).join('')}</ul>
   <p class="hint">In der Lane-Oberfläche beantworten. Dauerhafte Freigaben gehören in <code>permissions</code> der Lane-Konfiguration.</p>
  </div>`;
 }

 function instances(list){
  // What is actually running, including servers no lane uses. Failover should
  // be checkable against reality, not against the configuration alone.
  if(!list||!list.length)return '';
  const rows=list.map(i=>{
   const state=i.locked?'Gesperrt':i.healthy?(i.used?'Von einer Lane genutzt':'Läuft, ungenutzt'):'Antwortet nicht';
   const note=i.locked?'Mit eigenem Passwort geschützt — Cuntrol nutzt sie nicht.':'';
   return `<li data-used="${i.used?'1':'0'}" data-locked="${i.locked?'1':'0'}">
    <strong>Port ${esc(i.port)}${i.lane?` · ${esc(i.lane)}`:''}</strong>
    <span>${esc(state)}${i.version?` · v${esc(i.version)}`:''}${typeof i.busy_sessions==='number'?` · ${i.busy_sessions} aktiv`:''}</span>
    ${i.directory?`<span>${esc(i.directory)}</span>`:''}
    ${i.providers&&i.providers.length?`<span>${esc(i.providers.join(', '))}</span>`:''}
    ${note?`<span>${esc(note)}</span>`:''}</li>`;
  }).join('');
  return `<details class="lane-instances"><summary>Laufende opencode-Instanzen <small>${list.length}</small></summary>
   <ul>${rows}</ul>
   <p class="hint">Cuntrol übernimmt eine laufende Instanz, statt einen zweiten Server auf dasselbe Profil zu starten.</p></details>`;
 }

 function finished(packages){
  // Finished work leaves the lanes but must not vanish without a trace: the
  // owner still needs to see which lane produced which outcome.
  const items=packages.filter(p=>p.state==='done'||p.state==='failed')
   .sort((a,b)=>(b.updated||0)-(a.updated||0)).slice(0,8);
  if(!items.length)return '';
  return `<details class="lane-finished"><summary>Zuletzt abgeschlossen <small>${items.length}</small></summary>
   <ul>${items.map(p=>`<li data-state="${esc(p.state)}"><strong>${esc(p.title)}</strong>
    <span>${esc(p.state==='done'?'Abgeschlossen':'Fehlgeschlagen')} · ${esc(p.lane||'—')} · ${esc(time(p.updated))}</span>
    ${p.note?`<span class="lane-package-note">${esc(p.note)}</span>`:''}</li>`).join('')}</ul></details>`;
 }

 function decisionBanner(decisions){
  const failovers=decisions.filter(d=>d.action==='failover');
  const blocked=decisions.filter(d=>d.action==='block');
  if(!failovers.length&&!blocked.length)return '';
  const items=failovers.map(d=>`<li><strong>Übergabe geplant:</strong> ${esc(d.previous)} → ${esc(d.lane)}. ${esc(d.reason||'')}</li>`)
   .concat(blocked.map(d=>`<li><strong>Wartet:</strong> ${esc(d.reason||'')}</li>`));
  return `<div class="notice lane-decisions" role="status"><ul>${items.join('')}</ul></div>`;
 }

 function syncFrame(host,data){
  // The embedded interface keeps its own state, so it is never rebuilt by a
  // routine snapshot update; only an actual lane change replaces the frame.
  const origin=frameLane?(data.origins||{})[frameLane]:null;
  if(host.dataset.lane===(frameLane||''))return;
  host.dataset.lane=frameLane||'';
  if(!frameLane){host.innerHTML='';return;}
  if(!origin){host.innerHTML='<div class="notice">Für diese Lane ist noch keine Oberfläche erreichbar.</div>';return;}
  const lane=(data.lanes||[]).find(l=>l.id===frameLane);
  // The lane interface runs on a loopback origin this cockpit owns and
  // authenticates; the lane password never reaches the browser.
  host.innerHTML=`<section class="lane-frame-wrap">
   <div class="lane-frame-head"><h2>${esc(lane?lane.label:frameLane)} · opencode</h2>
    <a class="quiet" href="${esc(origin)}" target="_blank" rel="noopener noreferrer">In eigenem Tab öffnen ↗</a></div>
   <iframe class="lane-frame" src="${esc(origin)}" title="opencode-Oberfläche der Lane ${esc(frameLane)}"
    referrerpolicy="no-referrer"></iframe>
  </section>`;
 }

 function submitForm(lanes){
  return `<details class="lane-submit"><summary>Neues Arbeitspaket</summary>
   <form id="lane-package-form">
    <label for="lane-title">Titel</label>
    <input id="lane-title" name="title" maxlength="200" required placeholder="Was soll erledigt werden?">
    <label for="lane-project">Projekt <small>ordnet das Paket in die Übersicht ein</small></label>
    <input id="lane-project" name="project" maxlength="200" list="lane-project-options" placeholder="z. B. NEBULITE">
    <datalist id="lane-project-options">${[...new Set(knownCards.map(c=>c.project).filter(Boolean))].sort()
      .map(p=>`<option value="${esc(p)}"></option>`).join('')}</datalist>
    <label for="lane-target">Arbeitsziel <small>Checkout, Board oder Codex-Aufgabe</small></label>
    <input id="lane-target" name="target" maxlength="200" required placeholder="z. B. /home/veit/git/projekt">
    <label for="lane-instruction">Auftrag</label>
    <textarea id="lane-instruction" name="instruction" rows="4" maxlength="8000" required placeholder="Konkrete Aufgabe, Abnahmekriterium und Grenze."></textarea>
    <label for="lane-capability">Zugriff</label>
    <select id="lane-capability" name="capability">
     <option value="write">Darf ändern</option>
     <option value="read">Nur lesen und berichten</option>
    </select>
    <p class="hint">Genau ein Ziel wird gleichzeitig von einer Lane bearbeitet. Bei erschöpftem Kontingent übernimmt automatisch die nächste Lane.</p>
    <p class="error" id="lane-package-error" role="alert" hidden></p>
    <button class="primary" type="submit">Paket einplanen</button>
   </form></details>`;
 }

 function arrows(root){
  const svg=root.querySelector('.lane-arrows');
  if(!svg)return;
  const columns=root.querySelector('.lane-columns');
  if(!columns)return;
  const box=columns.getBoundingClientRect();
  svg.setAttribute('viewBox',`0 0 ${Math.max(1,box.width)} ${Math.max(1,box.height)}`);
  svg.style.width=box.width+'px';svg.style.height=box.height+'px';
  const paths=[...svg.querySelectorAll('path[data-from]')];
  for(const path of paths){
   const from=columns.querySelector(`.lane-column[data-lane="${CSS.escape(path.dataset.from)}"] .lane-head`);
   const to=columns.querySelector(`.lane-column[data-lane="${CSS.escape(path.dataset.to)}"] .lane-head`);
   if(!from||!to){path.removeAttribute('d');continue;}
   const a=from.getBoundingClientRect(),b=to.getBoundingClientRect();
   const start={x:a.left+a.width/2-box.left,y:a.bottom-box.top-6};
   const end={x:b.left+b.width/2-box.left,y:b.bottom-box.top-6};
   const lift=Math.min(70,Math.max(28,Math.abs(end.x-start.x)/3));
   path.setAttribute('d',`M${start.x},${start.y} C${start.x},${start.y+lift} ${end.x},${end.y+lift} ${end.x},${end.y}`);
  }
 }

 function render(root,data){
  const lanes=data.lanes||[],packages=data.packages||[],decisions=data.decisions||[];
  if(!root.querySelector('.lane-main')){
   root.innerHTML='<div class="lane-main"></div><div class="lane-frame-host"></div>';
  }
  const main=root.querySelector('.lane-main'),host=root.querySelector('.lane-frame-host');
  if(!data.enabled){
   main.innerHTML='<div class="notice">Für diesen Arbeitsraum sind keine Lanes eingerichtet. Ergänze <code>orchestrator.lanes</code> in der privaten Konfiguration.</div>';
   host.innerHTML='';host.dataset.lane='';
   return;
  }
  const byLane=new Map(lanes.map(l=>[l.id,[]]));
  const queued=[];
  for(const item of packages){
   if(item.state==='done'||item.state==='failed')continue;
   if(item.lane&&byLane.has(item.lane))byLane.get(item.lane).push(item);
   else queued.push(item);
  }
  const failovers=decisions.filter(d=>d.action==='failover'&&d.previous);
  const arrowPaths=failovers.map(d=>`<path data-from="${esc(d.previous)}" data-to="${esc(d.lane)}" marker-end="url(#lane-arrow)"></path>`).join('');
  const openDetails=main.querySelector('.lane-submit')?.open;
  const body=grouping==='lane'
   ?`<div class="lane-flow">
      <div class="lane-columns">${holdingColumn(queued)}${lanes.map(lane=>column(lane,byLane.get(lane.id)||[])).join('')}</div>
      <svg class="lane-arrows" aria-hidden="true"><defs><marker id="lane-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0 0 L10 5 L0 10 z" fill="context-stroke"></path></marker></defs>${arrowPaths}</svg>
     </div>`
   :hierarchy(packages,lanes);
  main.innerHTML=`${pendingRequests(data.requests,lanes)}
   ${decisionBanner(decisions)}
   ${capacityStrip(lanes)}
   ${submitForm(lanes)}
   ${groupingSwitch()}
   ${body}
   ${instances(data.instances)}
   ${finished(packages)}`;
  if(openDetails)main.querySelector('.lane-submit').open=true;
  syncFrame(host,data);
  observer?.disconnect();
  observer=null;
  const columns=root.querySelector('.lane-columns');
  if(columns){
   requestAnimationFrame(()=>arrows(root));
   observer=new ResizeObserver(()=>arrows(root));
   observer.observe(columns);
  }
 }

 async function refresh(root,force=false){
  try{render(root,await load(force));}
  catch(error){root.innerHTML=`<div class="notice" role="alert">${esc(error.message||'Der Lane-Stand ist nicht abrufbar.')}</div>`;}
 }

 function mount(root,cards){
  if(Array.isArray(cards))knownCards=cards;
  if(root.dataset.mounted!=='1'){
   root.dataset.mounted='1';
   root.addEventListener('click',async event=>{
    const open=event.target.closest('[data-open-lane]');
    if(open){frameLane=frameLane===open.dataset.openLane?null:open.dataset.openLane;if(cache)render(root,cache);return;}
    const group=event.target.closest('[data-grouping]');
    if(group){grouping=group.dataset.grouping;localStorage.setItem('cuntrol:lane-grouping',grouping);if(cache)render(root,cache);return;}
    const reconcile=event.target.closest('[data-reconcile]');
    if(reconcile){
     reconcile.disabled=true;
     try{
      await window.cuntrolApi('orchestrator',{action:'reconcile',package:reconcile.dataset.package,outcome:reconcile.dataset.reconcile});
      cache=null;await refresh(root,true);
     }catch(error){window.notify?.(error.message);reconcile.disabled=false;}
    }
   });
   root.addEventListener('submit',async event=>{
    const form=event.target.closest('#lane-package-form');
    if(!form)return;
    event.preventDefault();
    const error=form.querySelector('#lane-package-error');
    error.hidden=true;
    const button=form.querySelector('button[type="submit"]');
    button.disabled=true;
    try{
     await window.cuntrolApi('orchestrator',{action:'submit',id:crypto.randomUUID(),
      title:form.title.value,target:form.target.value,instruction:form.instruction.value,
      capability:form.capability.value,project:form.project.value});
     form.reset();cache=null;await refresh(root,true);
    }catch(failure){error.textContent=failure.message;error.hidden=false;}
    finally{button.disabled=false;}
   });
  }
  refresh(root,true);
 }

 window.cuntrolOrchestrator={mount,invalidate(){cache=null;}};
})();
