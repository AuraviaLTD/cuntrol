'use strict';
(()=>{
 const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const time=value=>{if(!value)return '—';const date=typeof value==='number'?new Date(value*1000):new Date(value);return Number.isNaN(date.getTime())?'—':date.toLocaleString(undefined,{dateStyle:'medium',timeStyle:'short'});};
 const bytes=value=>Number.isFinite(value)?new Intl.NumberFormat(undefined,{style:'unit',unit:'gigabyte',maximumFractionDigits:1}).format(value/1024/1024/1024):'—';
 const short=value=>value?esc(String(value).slice(0,12)):'—';
 const state=value=>`<span class="deployment-state state-${esc(value||'unknown')}">${esc(value||'unbekannt')}</span>`;
 let cache=null, loading=null;
 async function load(force=false){
  if(!force&&cache)return cache;
  if(!loading)loading=window.cuntrolApi('deployments').then(data=>(cache=data,data)).finally(()=>loading=null);
  return loading;
 }
 function link(url,label,cls=''){return url?`<a class="${cls}" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(label)} <span aria-hidden="true">↗</span></a>`:`<span class="deployment-unavailable">${esc(label)}</span>`;}
 function host(host){
  if(!host)return '';
  const memory=host.memory||{},swap=host.swap||{},disk=host.disk||{};
  return `<section class="deployment-host"><div><span class="deployment-eyebrow">${host.source==='cuntrol_host'?'Cuntrol-Host · Build-VPS-Metriken noch nicht angebunden':'Build VPS'}</span><h2>${esc(host.name||'Host')}</h2><p>Live-Sample ${esc(time(host.observed_at))}</p></div><dl><div><dt>CPU</dt><dd>${esc(host.cpu_cores||'—')} Kerne</dd></div><div><dt>Last</dt><dd>${esc((host.load||[]).map(v=>Number(v).toFixed(2)).join(' / ')||'—')}</dd></div><div><dt>RAM frei</dt><dd>${esc(bytes(memory.available_bytes))} / ${esc(bytes(memory.total_bytes))}</dd></div><div><dt>Swap belegt</dt><dd>${esc(bytes(swap.used_bytes))} / ${esc(bytes(swap.total_bytes))}</dd></div><div><dt>Disk frei</dt><dd>${esc(bytes(disk.free_bytes))} / ${esc(bytes(disk.total_bytes))}</dd></div></dl></section>`;
 }
 function environment(repo,env){
  const pipeline=env.pipeline, deployed=env.deployed, agent=env.agent;
  const deployment=deployed?`<div class="environment-fact"><span>Live</span><b>${short(deployed.commit)} ${deployed.github?link(deployed.github,'GitHub','deployment-link'):''}</b><small>${esc(time(deployed.deployed_at))}${deployed.healthy===true?' · Healthcheck ok':''}</small></div>`:`<div class="environment-fact no-evidence"><span>Live</span><b>Kein Receipt</b><small>CI-Erfolg ist kein Live-Nachweis.</small></div>`;
  const pipelineBlock=pipeline?`<div class="environment-fact"><span>Pipeline</span><b>${link(pipeline.link,'#'+pipeline.number,'deployment-link')} ${state(pipeline.status)}</b><small>${short(pipeline.commit)} · ${esc(time(pipeline.started||pipeline.created))}</small></div>`:`<div class="environment-fact no-evidence"><span>Pipeline</span><b>Keine Pipeline</b><small>Für diesen Branch nicht gefunden.</small></div>`;
  const agentBlock=agent?`<div class="environment-agent">Agent ${state(agent.state)}${agent.detail?` · ${esc(agent.detail)}`:''}</div>`:'';
  const stop=pipeline&&['running','pending','created','blocked'].includes(pipeline.status)?`<button class="deployment-stop" data-stop-repository="${esc(repo.id)}" data-stop-pipeline="${esc(pipeline.number)}">Pipeline stoppen</button>`:'';
  return `<section class="environment-row"><header><div class="environment-name"><span class="deployment-eyebrow">${esc(env.name)}</span><div class="environment-branch"><span>Branch</span><code title="${esc(env.branch||'—')}">${esc(env.branch||'—')}</code></div></div><div class="environment-links">${link(env.url,'Umgebung öffnen','deployment-link')}${pipeline?.link?link(pipeline.link,'Woodpecker','deployment-link'):''}</div><div class="environment-controls">${stop}<span class="rollback-gate">Rollback: ${esc(env.rollback?.reason||'nicht verfügbar')}</span></div></header><div class="environment-facts">${deployment}${pipelineBlock}</div>${agentBlock}</section>`;
 }
 function project(repo){
  const environments=repo.environments||[];
  const body=environments.length?environments.map(env=>environment(repo,env)).join(''):`<p class="deployment-no-evidence">Woodpecker ist aktiv, aber es gibt noch keine deklarierte Umgebung oder Live-URL.</p>`;
  return `<article class="deployment-project"><header><div><span class="deployment-eyebrow">Projekt</span><h3>${esc(repo.name)}</h3><p>${environments.length?`${environments.length} ${environments.length===1?'Umgebung':'Umgebungen'}`:'Keine Umgebung konfiguriert'}</p></div>${link(repo.github,'GitHub','deployment-link')}</header><div class="environment-list">${body}</div></article>`;
 }
 function queue(rows){
  return `<section class="deployment-queue"><header><div><span class="deployment-eyebrow">Build-Queue</span><h2>${rows.length?rows.length+' aktiv':'Keine aktive Pipeline'}</h2></div></header>${rows.length?`<div class="deployment-table" tabindex="0" role="region" aria-label="Aktive Build-Queue"><table><thead><tr><th>Projekt</th><th>Pipeline</th><th>Branch</th><th>Commit</th><th>Status</th><th>Start</th></tr></thead><tbody>${rows.map(row=>`<tr><td>${esc(row.repository)}</td><td>${link(row.link,'#'+row.number,'deployment-link')}</td><td><code>${esc(row.branch||'—')}</code></td><td>${short(row.commit)}</td><td>${state(row.status)}</td><td>${esc(time(row.created))}</td></tr>`).join('')}</tbody></table></div>`:'<p class="deployment-empty">Woodpecker meldet derzeit keine wartende oder laufende Pipeline.</p>'}</section>`;
 }
 function agents(rows){
  return `<section class="deployment-agents"><span class="deployment-eyebrow">Ausführende Agents</span><h2>${rows.length?rows.length+' registriert':'Keine Agenteninformation'}</h2>${rows.length?`<ul>${rows.map(a=>`<li>${state(a.status||'unknown')} <b>${esc(a.name||a.hostname||a.id||'Agent')}</b><span>Kapazität ${esc(a.capacity??'—')}</span></li>`).join('')}</ul>`:'<p class="deployment-empty">Woodpecker hat keine Agenten-Daten bereitgestellt.</p>'}</section>`;
 }
 function render(root,data){
  if(!data.enabled){root.innerHTML='<div class="deployment-empty-state"><h2>Deployments noch nicht angebunden</h2><p>Für diesen Cuntrol-Arbeitsraum fehlt die private Woodpecker-Konfiguration.</p></div>';return;}
  if(data.state!=='ok'){root.innerHTML=`<div class="deployment-empty-state"><h2>Woodpecker ist gerade nicht erreichbar</h2><p>${esc(data.error||'Bitte den Build VPS und die Tunnel-Verbindung prüfen.')}</p><button type="button" data-deploy-refresh>Erneut prüfen</button></div>`;return;}
  root.innerHTML=`<div class="deployment-page-head"><div><span class="deployment-eyebrow">Build &amp; Release</span><h1>Deployments</h1><p>Live-Umgebung, Pipeline und Deployment-Receipt sind getrennt ausgewiesen.</p></div><button type="button" data-deploy-refresh>Aktualisieren</button></div><section class="deployment-projects"><header><span class="deployment-eyebrow">Projekte &amp; Umgebungen</span><h2>${data.projects.length} Projekte</h2></header><div class="deployment-project-list">${data.projects.map(project).join('')}</div></section>${queue(data.queue||[])}${host(data.build_host)}${agents(data.agents||[])}`;
 }
 async function refresh(root,force=false){
  root.setAttribute('aria-busy','true');
  try{render(root,await load(force));}catch(error){root.innerHTML=`<div class="deployment-empty-state"><h2>Deployments konnten nicht geladen werden</h2><p>${esc(error.message)}</p><button type="button" data-deploy-refresh>Erneut prüfen</button></div>`;}finally{root.removeAttribute('aria-busy');}
 }
 function mount(root){
  if(!root)return;
  refresh(root);
  root.onclick=async event=>{
   const refreshButton=event.target.closest('[data-deploy-refresh]');
   if(refreshButton){cache=null;await refresh(root,true);return;}
   const stop=event.target.closest('[data-stop-pipeline]');
   if(!stop)return;
   const confirmation=window.prompt('Zum Abbrechen dieser laufenden Pipeline STOP eingeben.');
   if(confirmation===null)return;
   stop.disabled=true;
   try{const result=await window.cuntrolApi('deployments/control',{repository_id:Number(stop.dataset.stopRepository),pipeline_number:Number(stop.dataset.stopPipeline),confirmation});window.notify?.(result.message);cache=null;await refresh(root,true);}catch(error){window.notify?.(error.message);stop.disabled=false;}
  };
 }
 window.cuntrolDeployments={mount};
})();
