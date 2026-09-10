'use strict';
(() => {
 const panel=document.querySelector('#usage-panel'),summary=document.querySelector('#usage-summary'),coverage=document.querySelector('#usage-coverage'),sync=document.querySelector('#usage-sync'),alert=document.querySelector('#usage-alert'),history=document.querySelector('#usage-history-content'),workspace=document.querySelector('#workspace');
 const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const copy={de:{accounts:'Konten beobachtet',current:'Aktiv',unknown:'Unbekannt',remaining:'verbleibend',reset:'Reset',credits:'Reset-Credits',expires:'Ablauf',coverage:'Abdeckung',attribution:'Zuordnung',events:'Ereignisse',reserve:'Reserve',configured:'konfiguriert, nicht technisch reserviert',runtime:'Aktive Runtime',policy:'Regel',resetPolicy:'Reset-Regel',switchPolicy:'Kontowechsel',resetAuthorized:'Ein Reset ist freigegeben',resetCompleted:'Freigegebener Reset ausgeführt',resetAccount:'Freigegebenes Konto',resetThreshold:'Auslöser bei höchstens',authorizationUntil:'Freigabe gültig bis',monitor:'Cuntrol zeigt Status und Freigabe nur an; Ausführung und Ledger gehören dem Usage-Watchdog.',stale:'Nutzungsdaten sind veraltet.',offline:'Nutzungsdaten sind derzeit nicht erreichbar.',missingAccount:'Das zweite erwartete Konto wurde noch nicht beobachtet.',models:'Nach Modell',projects:'Nach Projekt',noHistory:'Für diesen Zeitraum liegen keine Token-Messwerte vor.',unattributed:'Nicht zugeordnet',tokens:'Token',output:'Ausgabe',cached:'Cache',sourceAggregate:'Nur Konto-Tagesaggregate; Modell- und Projektzuordnung fehlen noch.',fresh:'Aktuell',partial:'Teilweise',errors:'Hinweise'},en:{accounts:'accounts observed',current:'Active',unknown:'Unknown',remaining:'remaining',reset:'Reset',credits:'reset credits',expires:'Expires',coverage:'Coverage',attribution:'Attribution',events:'Events',reserve:'Reserve',configured:'configured, not technically enforced',runtime:'Active runtime',policy:'Policy',resetPolicy:'Reset policy',switchPolicy:'Account switch',resetAuthorized:'One reset is authorized',resetCompleted:'Authorized reset completed',resetAccount:'Authorized account',resetThreshold:'Triggers at or below',authorizationUntil:'Authorization valid until',monitor:'Cuntrol only displays status and authorization; execution and ledger belong to the usage watchdog.',stale:'Usage data is stale.',offline:'Usage data is currently unavailable.',missingAccount:'The second expected account has not been observed yet.',models:'By model',projects:'By project',noHistory:'No token measurements are available for this period.',unattributed:'Unattributed',tokens:'tokens',output:'Output',cached:'Cache',sourceAggregate:'Only account-level daily aggregates are available; model and project attribution is still missing.',fresh:'Current',partial:'Partial',errors:'Notes'}};
 const language=()=>window.cuntrolI18n?.language==='en'?'en':'de',t=key=>copy[language()][key]||key,locale=()=>language()==='de'?'de-DE':'en-GB';
 const number=value=>typeof value==='number'&&Number.isFinite(value)?value.toLocaleString(locale()):'—';
 const compact=value=>typeof value==='number'&&Number.isFinite(value)?new Intl.NumberFormat(locale(),{notation:'compact',maximumFractionDigits:1}).format(value):'—';
 const date=value=>{const parsed=value?new Date(value):null;return parsed&&!Number.isNaN(parsed.getTime())?parsed:null;};
 const exact=value=>date(value)?.toLocaleString(locale(),{dateStyle:'full',timeStyle:'long'})||t('unknown');
 function relative(value){const parsed=date(value);if(!parsed)return t('unknown');const seconds=(parsed-Date.now())/1000,abs=Math.abs(seconds);let unit='second',amount=seconds;if(abs>=86400){unit='day';amount=seconds/86400;}else if(abs>=3600){unit='hour';amount=seconds/3600;}else if(abs>=60){unit='minute';amount=seconds/60;}return new Intl.RelativeTimeFormat(locale(),{numeric:'auto'}).format(Math.round(amount),unit);}
 const stateLabel=value=>({fresh:t('fresh'),current:t('fresh'),ok:t('fresh'),observed:t('fresh'),partial:t('partial'),stale:language()==='de'?'Veraltet':'Stale',unknown:t('unknown'),unavailable:language()==='de'?'Nicht erreichbar':'Unavailable',missing:language()==='de'?'Fehlt':'Missing',known_account_and_unknown_historical:language()==='de'?'Konto bekannt · ältere Daten teils unklar':'Account known · some older data unclear',armed_no_trigger:language()==='de'?'Bereit · Schwelle noch nicht erreicht':'Armed · threshold not reached',completed:language()==='de'?'Ausgeführt':'Completed',consumed:language()==='de'?'Ausgeführt':'Completed',expired:language()==='de'?'Freigabe abgelaufen':'Authorization expired',unsupported_no_safe_activation:language()==='de'?'Nicht verfügbar':'Unavailable','reset-first':language()==='de'?'Erst Reset, dann Kontowechsel':'Reset first, then account switch'})[value]||String(value||t('unknown')).replaceAll('_',' ');
 let active=false,timer=null,request=null,last=null,interval=30000,range='7d',generation=0;
 const visible=()=>!workspace.hidden&&!document.hidden;

 function bucket(item){
  const remaining=typeof item.remaining_percent==='number'?Math.max(0,Math.min(100,item.remaining_percent)):null;
  const label=[item.limit_id,item.window].filter(Boolean).join(' · ');
  return `<div class="usage-bucket"><div><strong>${escape(label||t('unknown'))}</strong><span>${remaining===null?'—':number(remaining)+' %'} ${t('remaining')}</span></div><meter min="0" max="100" value="${remaining??0}" aria-label="${escape(label)}: ${remaining===null?t('unknown'):number(remaining)+' % '+t('remaining')}"></meter><small>${t('reset')}: <time datetime="${escape(item.resets_at||'')}" title="${escape(exact(item.resets_at))}">${escape(relative(item.resets_at))}</time></small></div>`;
 }
 function account(item,policy){
  const provider=item.provider_snapshot||{},credit=provider.reset_credits||{},creditRows=Array.isArray(credit.credits)?credit.credits:[],nearest=creditRows.map(c=>c.expires_at).filter(Boolean).sort()[0];
  const current=policy.active_account_ref===item.account_ref;
  return `<article class="usage-account${current?' active':''}" data-account="${escape(item.account_ref)}"><header><div><h3>${escape(item.account_ref)}</h3><span>${stateLabel(provider.state)}</span></div>${current?`<b>${t('current')}</b>`:''}</header><div class="usage-buckets">${(provider.buckets||[]).map(bucket).join('')||`<p class="usage-empty">${t('unknown')}</p>`}</div><div class="usage-credit"><strong>${number(credit.available_count)} ${t('credits')}</strong>${nearest?`<span>${t('expires')}: <time datetime="${escape(nearest)}" title="${escape(exact(nearest))}">${escape(relative(nearest))}</time></span>`:''}</div></article>`;
 }
 function chart(title,items){
  if(!items.length)return `<section class="usage-chart"><h3>${title}</h3><p class="usage-empty">${t('noHistory')}</p></section>`;
  const max=Math.max(...items.map(item=>item.total),1);
  return `<section class="usage-chart"><h3>${title}</h3>${items.slice(0,12).map(item=>`<div class="usage-bar-row"><div class="usage-bar-label"><strong title="${escape(item.label)}">${escape(item.label)}</strong><span>${compact(item.total)} ${t('tokens')}</span></div><div class="usage-bar-track"><i style="width:${Math.max(1,item.total/max*100).toFixed(2)}%"></i></div><small>${t('output')}: ${compact(item.output)} · ${t('cached')}: ${compact(item.cached)}${item.partial?' · '+t('partial'):''}</small></div>`).join('')}</section>`;
 }
 function resetAuthorization(policy){
  const deadline=date(policy.authorization_expires_at),used=policy.resets_consumed??0,allowance=policy.reset_allowance,completed=typeof allowance==='number'&&used>=allowance;
  if(!deadline||typeof allowance!=='number')return '';
  const threshold=typeof policy.trigger_remaining_percent==='number'?`${t('resetThreshold')} ${number(policy.trigger_remaining_percent)} %`:'';
  const account=policy.authorized_account_ref?`${t('resetAccount')}: ${policy.authorized_account_ref}`:'';
  return `<div class="usage-authorization ${completed?'completed':deadline<Date.now()?'expired':'armed'}"><strong>${completed?t('resetCompleted'):t('resetAuthorized')}</strong><span>${escape(account)}</span><span>${escape(threshold)}</span><span>${t('authorizationUntil')}: <time datetime="${escape(policy.authorization_expires_at)}" title="${escape(exact(policy.authorization_expires_at))}">${escape(relative(policy.authorization_expires_at))}</time></span></div>`;
 }
 function renderHistory(payload){
  const cutoff=Date.now()-({'24h':24*3600e3,'7d':7*86400e3,'30d':30*86400e3}[range]||7*86400e3);
  const buckets=(payload.history?.buckets||[]).filter(item=>date(item.end_at)?.getTime()>=cutoff);
  const aggregate=key=>{const values=new Map();for(const item of buckets){const label=item[key]&&item[key]!=='Unattributed'?item[key]:t('unattributed'),total=item.total_tokens??((item.input_tokens??0)+(item.output_tokens??0)),old=values.get(label)||{label,total:0,output:0,cached:0,partial:false};old.total+=total||0;old.output+=item.output_tokens||0;old.cached+=item.cached_input_tokens||0;old.partial ||= item.attribution_state!=='observed'&&item.attribution_state!=='attributed';values.set(label,old);}return [...values.values()].sort((a,b)=>b.total-a.total||a.label.localeCompare(b.label));};
  const models=aggregate('model'),projects=aggregate('project'),onlyAggregate=buckets.length&&models.every(item=>item.label===t('unattributed'))&&projects.every(item=>item.label===t('unattributed'));
  history.innerHTML=(onlyAggregate?`<p class="usage-note">${t('sourceAggregate')}</p>`:'')+`<div class="usage-charts">${chart(t('models'),models)}${chart(t('projects'),projects)}</div>`;
  document.querySelectorAll('[data-usage-range]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.usageRange===range)));
 }
 function render(payload,offline=false){
  if(payload?.enabled===false){panel.hidden=true;return;}
  const policy=payload?.policy||{},observed=payload?.coverage?.accounts_observed,expected=payload?.coverage?.accounts_expected;
  coverage.textContent=`${number(observed)} / ${number(expected)} ${t('accounts')} · ${t('attribution')}: ${stateLabel(payload?.coverage?.attribution)}`;
  const problems=[];if(offline||payload?.state==='unavailable')problems.push(t('offline'));else if(payload?.freshness?.state==='stale')problems.push(t('stale'));if(typeof expected==='number'&&typeof observed==='number'&&observed<expected)problems.push(t('missingAccount'));const otherErrors=(payload?.errors||[]).filter(item=>item.code!=='profile_not_observed');if(otherErrors.length)problems.push(`${t('errors')}: ${otherErrors.map(item=>item.code).join(', ')}`);
  alert.hidden=!problems.length;alert.textContent=problems.join(' ');
  const reserve=typeof policy.reserve_percent==='number'?`${number(policy.reserve_percent)} % ${t('configured')}`:t('unknown');
  const resetUsage=typeof policy.reset_allowance==='number'?` · ${number(policy.resets_consumed??0)} / ${number(policy.reset_allowance)}`:'';
  summary.innerHTML=`${resetAuthorization(policy)}<div class="usage-policy"><span><strong>${t('runtime')}</strong>${escape(policy.active_runtime||t('unknown'))}</span><span><strong>${t('reserve')}</strong>${reserve}</span><span><strong>${t('policy')}</strong>${escape(stateLabel(policy.mode))}</span><span><strong>${t('resetPolicy')}</strong>${escape(stateLabel(policy.reset_state))}${resetUsage}</span><span><strong>${t('switchPolicy')}</strong>${escape(stateLabel(policy.switch_state))}</span><p>${t('monitor')}</p></div><div class="usage-accounts">${(payload?.accounts||[]).map(item=>account(item,policy)).join('')||`<p class="usage-empty">${t('offline')}</p>`}</div>`;
  sync.innerHTML=payload?.freshness?.observed_at?`<span>${stateLabel(payload.freshness.state)}</span> · <time datetime="${escape(payload.freshness.observed_at)}" title="${escape(exact(payload.freshness.observed_at))}">${escape(relative(payload.freshness.observed_at))}</time>`:stateLabel('unknown');
  renderHistory(payload||{});panel.hidden=false;
 }
 function schedule(){clearTimeout(timer);if(active&&visible())timer=setTimeout(refresh,interval);}
 async function refresh(){
  if(!active||!visible())return;if(request)return request.promise;clearTimeout(timer);
  const current={controller:new AbortController(),generation};request=current;current.timeout=setTimeout(()=>{current.timedOut=true;current.controller.abort();},9000);
  current.promise=(async()=>{try{const response=await fetch('/api/usage',{credentials:'same-origin',cache:'no-store',signal:current.controller.signal});if(response.status===401||response.status===403){stop();return;}if(!response.ok)throw Error('Usage unavailable');const payload=await response.json();if(!active||generation!==current.generation||!visible())return;interval=Math.max(30000,Math.min(300000,(payload.interval_seconds||30)*1000));last=payload;render(payload);}catch(error){if((error.name!=='AbortError'||current.timedOut)&&active&&generation===current.generation&&visible())render(last||{enabled:true,state:'unavailable'},true);}finally{clearTimeout(current.timeout);if(request===current){request=null;schedule();}}})();return current.promise;
 }
 function start(){if(active||workspace.hidden)return;active=true;generation++;if(visible())return refresh();}
 function stop(){active=false;generation++;clearTimeout(timer);timer=null;request?.controller.abort();request=null;last=null;panel.hidden=true;}
 panel.addEventListener('click',event=>{const button=event.target.closest('[data-usage-range]');if(!button)return;range=button.dataset.usageRange;renderHistory(last||{});});
 document.addEventListener('visibilitychange',()=>{if(!active)return;if(visible())refresh();else{clearTimeout(timer);request?.controller.abort();}});
 window.addEventListener('cuntrol:languagechange',()=>{if(last)render(last);});
 window.usageTelemetry={start,stop,refresh};
})();
