'use strict';
(() => {
 const panel=document.querySelector('#machine-telemetry'),rows=document.querySelector('#machine-rows'),sync=document.querySelector('#machine-sync'),workspace=document.querySelector('#workspace'),clusterPanel=document.querySelector('#cluster-overview'),clusterBody=document.querySelector('#cluster-overview-body');
 const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const number=(value,digits=2)=>value.toLocaleString('de-DE',{minimumFractionDigits:digits,maximumFractionDigits:digits});
 const known=value=>typeof value==='number'&&Number.isFinite(value)&&value>=0;
 const unavailable=label=>`<span class="machine-missing" aria-label="${escape(label)} nicht verfügbar" title="${escape(label)} nicht verfügbar">—</span>`;
 const statuses={ok:'Aktuell',partial:'Teilweise',unavailable:'Nicht erreichbar',stale:'Veraltet'};
 let active=false,timer=null,request=null,interval=15000,last=null,generation=0;
 const visible=()=>!workspace.hidden&&!document.hidden;

 function frequency(machine,state){
  if(!known(machine.cpu_mhz))return unavailable('CPU-Takt');
  const value=machine.cpu_mhz>=1000?`${number(machine.cpu_mhz/1000)} GHz`:`${number(machine.cpu_mhz,0)} MHz`;
  const reported=machine.cpu_mhz_kind==='reported';
  return `<span>${value}</span><small title="${reported?'Vom System gemeldeter CPU-Takt; kein aktueller Messwert':'CPU-Takt zum angegebenen Messzeitpunkt, ungefährer Mittelwert über die logischen Kerne'}">${reported?'Gemeldet':state==='stale'?'Ø letzte Messung':'Ø aktuell'}</small>`;
 }
 function load(machine){
  const values=machine.load;
  const hasLoad=Array.isArray(values)&&values.length===3&&values.every(known);
  const value=hasLoad?values.map(v=>number(v)).join(' / '):unavailable('Systemlast');
  return `${value}<small>${Number.isInteger(machine.cpu_cores)&&machine.cpu_cores>0?`${machine.cpu_cores} logische Kerne`:'Kernanzahl nicht verfügbar'}</small>`;
 }
 function cpuUsage(machine){
  if(!known(machine.cpu_percent))return unavailable('CPU-Auslastung');
  const percent=Math.min(100,machine.cpu_percent),text=`${number(percent,1)} %`;
  return `<span>${text}</span><meter min="0" max="100" value="${percent}" aria-label="CPU-Auslastung: ${text}" title="${text}"></meter>`;
 }
 function usage(value,label){
  if(label==='Swap'&&known(value?.total_bytes)&&value.total_bytes===0)return '<span class="machine-off" title="Kein Swap eingerichtet">Aus</span>';
  if(!known(value?.used_bytes)||!known(value?.total_bytes)||!value.total_bytes)return unavailable(label);
  const text=`${number(value.used_bytes/1073741824)} / ${number(value.total_bytes/1073741824)} GiB`;
  return `<span>${text}</span><meter min="0" max="${value.total_bytes}" value="${Math.min(value.used_bytes,value.total_bytes)}" aria-label="${escape(label)}: ${text}" title="${text}"></meter>`;
 }
 function row(machine,offline){
  const observed=machine.observed_at?new Date(machine.observed_at):null,validTime=observed&&!Number.isNaN(observed.getTime());
  const aged=validTime&&Date.now()-observed.getTime()>Math.max(60000,interval*3);
  const state=(offline&&validTime)||aged?'stale':offline?'unavailable':Object.hasOwn(statuses,machine.state)?machine.state:'unavailable';
  const stamp=validTime?`<time datetime="${observed.toISOString()}" title="${escape(observed.toLocaleString('de-DE',{dateStyle:'full',timeStyle:'long'}))}">${observed.toLocaleTimeString('de-DE',{hour:'2-digit',minute:'2-digit',second:'2-digit'})}</time>`:'<span title="Noch kein Messzeitpunkt verfügbar">—</span>';
  return `<tr data-machine-id="${escape(machine.id)}" data-machine-state="${state}"><th scope="row"><span class="machine-name" title="${escape(machine.name)}">${escape(machine.name)}</span><span class="machine-meta"><span class="machine-role">${machine.role==='local'?'Lokal':'Cluster'}</span><span class="machine-state" title="${escape(machine.unavailable_reason||statuses[state])}">${statuses[state]}</span>${stamp}</span></th><td data-measure="cpu">${frequency(machine,state)}</td><td data-measure="temperature">${known(machine.temperature_c)?`${number(machine.temperature_c,1)} °C`:unavailable('CPU-Temperatur')}</td><td data-measure="cpu-usage">${cpuUsage(machine)}</td><td data-measure="load">${load(machine)}</td><td data-measure="memory">${usage(machine.memory,'RAM')}</td><td data-measure="swap">${usage(machine.swap,'Swap')}</td></tr>`;
 }
 function clusterMetric(label,value,detail,percent=null){
  const measured=known(percent),bounded=measured?Math.min(100,percent):0;
  return `<div class="cluster-metric"><span>${escape(label)}</span><strong>${value}</strong>${detail?`<small>${escape(detail)}</small>`:''}${measured?`<meter min="0" max="100" value="${bounded}" aria-label="${escape(label)}: ${number(percent,1)} Prozent" title="${number(percent,1)} %"></meter>`:''}</div>`;
 }
 function nodeMetrics(machine){
  if(!machine)return '<p class="cluster-metrics-missing">Noch keine Auslastungsmessung.</p>';
  const cpu=known(machine.cpu_percent)?clusterMetric('CPU',`${number(machine.cpu_percent,1)} %`,Number.isInteger(machine.cpu_cores)?`${machine.cpu_cores} Kerne`:null,machine.cpu_percent):clusterMetric('CPU',unavailable('CPU-Auslastung'),'');
  const memory=machine.memory,hasMemory=known(memory?.used_bytes)&&known(memory?.total_bytes)&&memory.total_bytes>0;
  const ram=hasMemory?clusterMetric('RAM',`${number(memory.used_bytes/1073741824)} / ${number(memory.total_bytes/1073741824)} GiB`,`${number(memory.used_bytes/memory.total_bytes*100,1)} % belegt`,memory.used_bytes/memory.total_bytes*100):clusterMetric('RAM',unavailable('RAM'),'');
  const hasLoad=Array.isArray(machine.load)&&machine.load.length===3&&machine.load.every(known);
  const load=hasLoad?clusterMetric('Last 1 / 5 / 15',machine.load.map(value=>number(value)).join(' / '),Number.isInteger(machine.cpu_cores)?`${machine.cpu_cores} Kerne`:null):clusterMetric('Last 1 / 5 / 15',unavailable('Systemlast'),'');
  const swap=known(machine.swap?.total_bytes)&&machine.swap.total_bytes===0?clusterMetric('Swap','Aus','Kein Swap eingerichtet'):known(machine.swap?.used_bytes)&&known(machine.swap?.total_bytes)&&machine.swap.total_bytes>0?clusterMetric('Swap',`${number(machine.swap.used_bytes/1073741824)} / ${number(machine.swap.total_bytes/1073741824)} GiB`,`${number(machine.swap.used_bytes/machine.swap.total_bytes*100,1)} % belegt`,machine.swap.used_bytes/machine.swap.total_bytes*100):clusterMetric('Swap',unavailable('Swap'),'');
  return `<div class="cluster-metrics">${cpu}${ram}${load}${swap}</div>`;
 }
 function clusterOverview(cluster,machines){
  if(!cluster||!Array.isArray(cluster.nodes)){clusterPanel.hidden=true;clusterBody.replaceChildren();return;}
  const check=(label,ok)=>`<span class="cluster-check ${ok===true?'ok':ok===false?'bad':'unknown'}">${ok===true?'✓':ok===false?'!':'—'} ${escape(label)}</span>`;
  const machineById=new Map(machines.map(machine=>[machine.id,machine]));
  const nodes=cluster.nodes.map(node=>`<article class="cluster-node" data-cluster-node="${escape(node.id)}"><div class="cluster-node-heading"><div><h3>${escape(node.name)}</h3><p>${escape(node.id)}</p></div><span class="machine-state">${escape(statuses[machineById.get(node.id)?.state]||'Nicht erreichbar')}</span></div>${nodeMetrics(machineById.get(node.id))}<div class="cluster-checks">${check('Ready',node.ready)}${check('Disk',node.disk_pressure===false)}${check('Memory',node.memory_pressure===false)}${check('PID',node.pid_pressure===false)}${check('Schedulable',node.schedulable)}</div></article>`).join('');
  const workloads=['ok','partial'].includes(cluster.workload_state)?cluster.workloads.map(item=>`<tr><td>${escape(item.node_name)}</td><td>${escape(item.namespace)}</td><td>${escape(item.pod)}</td><td>${escape(item.container)}</td><td>${item.ready?'✓':'!'}</td><td>${item.restarts}</td></tr>`).join('')||'<tr><td colspan="6">Keine laufenden Container.</td></tr>': '<tr><td colspan="6">Containerliste ist mit dem vorhandenen Cluster-Lesezugang nicht verfügbar.</td></tr>';
  const workloadNote=cluster.workload_state==='partial'?'<p class="cluster-workload-note">Die Liste ist aus Performancegründen gekürzt.</p>':'';
  clusterBody.innerHTML=`<div class="cluster-nodes">${nodes}</div><div class="cluster-workloads"><h3>Laufende Container</h3>${workloadNote}<div class="machine-scroll" tabindex="0"><table><thead><tr><th>Knoten</th><th>Namespace</th><th>Pod</th><th>Container</th><th>Ready</th><th>Restarts</th></tr></thead><tbody>${workloads}</tbody></table></div></div>`;
  clusterPanel.hidden=false;
 }
 function render(payload,offline=false){
  if(payload?.enabled===false){panel.hidden=true;rows.replaceChildren();return;}
  const machines=Array.isArray(payload?.machines)?payload.machines:[];
  const sorted=machines.map((machine,index)=>({machine,index})).sort((a,b)=>Number(a.machine.role!=='local')-Number(b.machine.role!=='local')||a.index-b.index);
  rows.innerHTML=sorted.map(({machine})=>row(machine,offline)).join('')||`<tr><td colspan="7" class="machine-empty">${offline?'Messwerte derzeit nicht erreichbar.':'Keine Maschinen konfiguriert.'}</td></tr>`;
  clusterOverview(offline?null:payload?.cluster,machines);
  sync.textContent=offline?'Verbindung unterbrochen · letzte Messung':`Alle ${number(interval/1000,0)} Sekunden`;
  panel.hidden=false;
 }
 function schedule(){clearTimeout(timer);if(active&&visible())timer=setTimeout(refresh,interval);}
 async function refresh(){
  if(!active||!visible())return;
  if(request)return request.promise;
  clearTimeout(timer);
  const current={controller:new AbortController(),generation};request=current;
  current.timeout=setTimeout(()=>{current.timedOut=true;current.controller.abort();},9000);
  current.promise=(async()=>{
   try{
    const response=await fetch('/api/machines',{credentials:'same-origin',cache:'no-store',signal:current.controller.signal});
    if(response.status===401||response.status===403){stop();return;}
    if(!response.ok)throw Error('Machine readings unavailable');
    const payload=await response.json();
    if(!active||generation!==current.generation||!visible())return;
    interval=known(payload.interval_seconds)&&payload.interval_seconds>0?Math.max(15000,payload.interval_seconds*1000):15000;
    last=payload;render(payload);
   }catch(error){if((error.name!=='AbortError'||current.timedOut)&&active&&generation===current.generation&&visible())render(last,true);}
   finally{clearTimeout(current.timeout);if(request===current){request=null;schedule();}}
  })();
  return current.promise;
 }
 function start(){if(active||workspace.hidden)return;active=true;generation++;if(visible())return refresh();}
 function stop(){active=false;generation++;clearTimeout(timer);timer=null;request?.controller.abort();request=null;last=null;panel.hidden=true;rows.replaceChildren();sync.textContent='';}
 document.addEventListener('visibilitychange',()=>{if(!active)return;if(visible())refresh();else{clearTimeout(timer);request?.controller.abort();}});
 window.machineTelemetry={start,stop,refresh};
})();
