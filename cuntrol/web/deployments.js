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
  return `<section class="deployment-host"><div><span class="deployment-eyebrow">Build VPS</span><h2>${esc(host.name||'Build VPS')}</h2><p>Live-Sample ${esc(time(host.observed_at))}</p></div><dl><div><dt>CPU</dt><dd>${esc(host.cpu_cores||'—')} Kerne</dd></div><div><dt>Last</dt><dd>${esc((host.load||[]).map(v=>Number(v).toFixed(2)).join(' / ')||'—')}</dd></div><div><dt>RAM frei</dt><dd>${esc(bytes(memory.available_bytes))} / ${esc(bytes(memory.total_bytes))}</dd></div><div><dt>Swap belegt</dt><dd>${esc(bytes(swap.used_bytes))} / ${esc(bytes(swap.total_bytes))}</dd></div><div><dt>Disk frei</dt><dd>${esc(bytes(disk.free_bytes))} / ${esc(bytes(disk.total_bytes))}</dd></div></dl></section>`;
 }
 function environment(repo,env){
  const pipeline=env.pipeline, deployed=env.deployed, agent=env.agent;
  const deployment=deployed?`<dl class="deployment-facts"><div><dt>Ausgeliefert</dt><dd>${short(deployed.commit)} ${deployed.github?link(deployed.github,'GitHub','deployment-link'):''}</dd></div><div><dt>Bestätigt</dt><dd>${esc(time(deployed.deployed_at))}${deployed.healthy===true?' · Healthcheck ok':''}</dd></div></dl>`:`<p class="deployment-no-evidence">Noch kein Deployment-Receipt. Ein erfolgreicher CI-Lauf wird deshalb nicht als live angezeigt.</p>`;
  const pipelineBlock=pipeline?`<dl class="deployment-facts"><div><dt>Letzte Pipeline</dt><dd>${link(pipeline.link,'#'+pipeline.number,'deployment-link')} ${state(pipeline.status)}</dd></div><div><dt>Commit</dt><dd>${short(pipeline.commit)}</dd></div><div><dt>Gestartet</dt><dd>${esc(time(pipeline.started||pipeline.created))}</dd></div></dl>`:`<p class="deployment-no-evidence">Keine Pipeline für diesen Branch gefunden.</p>`;
  const agentBlock=agent?`<p class="deployment-agent">Deployment-Agent ${state(agent.state)}${agent.detail?` · ${esc(agent.detail)}`:''}</p>`:'';
  const stop=pipeline&&['running','pending','created','blocked'].includes(pipeline.status)?`<button class="deployment-stop" data-stop-repository="${esc(repo.id)}" data-stop-pipeline="${esc(pipeline.number)}">Pipeline stoppen</button>`:'';
  return `<article class="environment-card"><header><div><span class="deployment-eyebrow">${esc(env.name)}</span><h3>${esc(repo.name)}</h3><p>Branch <code>${esc(env.branch||'—')}</code></p></div><div class="environment-links">${link(env.url,'Umgebung öffnen','deployment-link')}${pipeline?.link?link(pipeline.link,'Woodpecker','deployment-link'):''}</div></header>${deployment}${pipelineBlock}${agentBlock}<footer>${stop}<span class="rollback-gate">Rollback: ${esc(env.rollback?.reason||'nicht verfügbar')}</span></footer></article>`;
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
  root.innerHTML=`<div class="deployment-page-head"><div><span class="deployment-eyebrow">Build &amp; Release</span><h1>Deployments</h1><p>Live-Umgebung, Pipeline und Deployment-Receipt sind getrennt ausgewiesen.</p></div><button type="button" data-deploy-refresh>Aktualisieren</button></div>${host(data.build_host)}${queue(data.queue||[])}<section class="deployment-projects"><span class="deployment-eyebrow">Umgebungen</span><h2>${data.projects.length} Projekte</h2><div class="environment-grid">${data.projects.flatMap(repo=>repo.environments?.length?repo.environments.map(env=>environment(repo,env)):[`<article class="environment-card"><header><div><span class="deployment-eyebrow">${esc(repo.name)}</span><h3>Keine Umgebung konfiguriert</h3></div>${link(repo.github,'GitHub','deployment-link')}</header><p class="deployment-no-evidence">Woodpecker ist aktiv, aber es gibt noch keine deklarierte Umgebung oder Live-URL.</p></article>`]).join('')}</div></section>${agents(data.agents||[])}`;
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
