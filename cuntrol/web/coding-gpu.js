'use strict';
const $ = id => document.getElementById(id);
let csrf = '', offer = null, working = false, messages = [], chatPending = false, historyLoaded = false;
let latest = null, pendingIDE = null, ideOpening = false, refreshPromise = null;
const notifying = new Set();
function setting(key, fallback = '') {try {return localStorage.getItem(key) ?? fallback;} catch (_) {return fallback;}}
function store(key, value) {try {localStorage.setItem(key, value);} catch (_) {}}
const labels = {idle:'Kein Server',running:'GPU läuft',starting:'Wird gestartet',unknown:'Ausgang unklar',stop_requested:'Stopp angefordert',stopped:'Gestoppt',deleted:'Gelöscht',unavailable:'Nicht erreichbar',delete_requested:'Löschung angefordert'};
function error(message) { $('error').textContent = message || ''; $('error').hidden = !message; }
async function api(action, body = {}) {
  if (!csrf) await refresh();
  const response = await fetch('/api/coding-gpu/' + action, {method:'POST', headers:{'Content-Type':'application/json','X-Cuntrol-CSRF':csrf}, body:JSON.stringify(body)});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'Anfrage fehlgeschlagen.');
  return data;
}
function refresh() {
  if (!refreshPromise) refreshPromise = fetchStatus().finally(() => {refreshPromise=null;});
  return refreshPromise;
}
async function fetchStatus() {
  try {
    const response = await fetch('/api/coding-gpu');
    const data = await response.json();
    if (!response.ok) throw new Error('Bitte zuerst im Cuntrol-Cockpit anmelden.');
    csrf = data.csrf;
    if (!historyLoaded) {
      historyLoaded = true;
      messages = data.chat || [];
      if (messages.length) {$('conversation').replaceChildren(); for (const m of messages) message(m.role,m.content);}
    }
    const s = data.status; latest = s;
    $('state').textContent = s.ready ? 'Modell bereit' : (labels[s.state] || s.state);
    $('status').textContent = s.error || (s.ready ? 'Der Modell-Endpunkt antwortet. Du kannst die IDE öffnen oder hier chatten.' : s.state === 'running' ? 'GPU läuft. Container und Modell werden geladen; die Abrechnung läuft bereits.' : s.state === 'idle' || s.state === 'deleted' ? 'Noch keine GPU für diese Sitzung gestartet.' : s.state === 'stopped' ? 'GPU ist gestoppt. Der temporäre Modell-Cache wurde verworfen.' : 'Anbieterstatus: ' + (s.provider_status || 'noch unbestätigt') + '. Bei unklarem Start keine zweite Bestellung auslösen.');
    if (!s.ready && s.startup) $('status').textContent = 'Letzter belegter Startschritt (' + new Date(s.startup.at*1000).toLocaleTimeString('de-DE') + '): ' + s.startup.message + (s.startup.percent != null ? ' ' + s.startup.percent + ' %' : '');
    $('deadline').textContent = s.deadline && !['stopped','deleted'].includes(s.state) ? 'Geplanter automatischer Stopp: ' + new Date(s.deadline * 1000).toLocaleString('de-DE') : '';
    updateExtension(); updateNotificationButton();
    notifyReady(s); notifyExpiry(s); openPreparedIDE(s);
    $('queue-ide').disabled = !s.can_extend || s.ready || working || ideOpening;
    if (pendingIDE && !pendingIDE.awaitingStart && ['stopped','deleted','idle'].includes(s.state)) closeWaitingIDE();
    $('stop').disabled = ['idle','deleted','stopped','unavailable'].includes(s.state) || working;
    $('delete').disabled = !['stopped'].includes(s.state) || working;
    for (const id of ['ide','send','prompt']) $(id).disabled = !s.ready || working || chatPending;
    $('start').disabled = !offer || !['idle','deleted','stopped'].includes(s.state) || working;
  } catch (e) { error(e.message); }
}
async function run(work) {
  if (working) return;
  working = true; error('');
  $('extend').disabled = true; $('queue-ide').disabled = true;
  $('quote-button').disabled = true; $('start').disabled = true;
  try { if(refreshPromise)await refreshPromise; await work(); } catch (e) { error(e.message); }
  finally { working = false; $('quote-button').disabled = false; await refresh(); }
}
$('setup').addEventListener('submit', event => {event.preventDefault(); run(async () => {
  offer = null; $('quote').hidden = true;
  offer = await api('quote', {preset:new FormData($('setup')).get('preset'), minutes:Number($('minutes').value)});
  $('price').textContent = '$' + offer.max_usd_hour.toFixed(2) + ' / Stunde';
  $('estimate').textContent = 'Geschätzt bis zum geplanten Stopp: $' + (offer.max_usd_hour * offer.minutes / 60).toFixed(2) + ' für ' + offer.minutes + ' Minuten beim angezeigten Preislimit.';
  $('quote-details').textContent = 'GPU: $' + offer.gpu_usd_hour.toFixed(2) + '/h, Container-Disk: ca. $' + offer.storage_usd_hour.toFixed(3) + '/h. Sekundengenaue Abrechnung, keine vollen Stundenpakete. Angebot drei Minuten gültig.';
  $('license').href = offer.license;
  $('start').textContent = 'Für max. $' + offer.max_usd_hour.toFixed(2) + '/h starten';
  $('quote').hidden = false;
});});
$('setup').addEventListener('change', () => {offer = null; $('quote').hidden = true;});
$('start').addEventListener('click', () => {
  if (working || !offer) return;
  if ($('auto-ide').checked) prepareIDE(true);
  run(async () => {
    try {
      const s = await api('start', {quote_id:offer.id,max_usd_hour:offer.max_usd_hour});
      if (pendingIDE) {pendingIDE.awaitingStart = false; pendingIDE.podId = s.pod_id;}
      offer = null; $('quote').hidden = true;
    } catch (e) {if(pendingIDE)pendingIDE.awaitingStart=false;throw e;}
  });
});
$('stop').addEventListener('click', () => run(async () => {await api('stop');closeWaitingIDE();}));
$('delete').addEventListener('click', () => {if (confirm('Diesen gestoppten Coding-Pod endgültig löschen? Lokale Projekte und Chats bleiben erhalten.')) run(() => api('delete',{confirm_delete:true}));});
$('ide').addEventListener('click', () => {if(!working){prepareIDE(false);openPreparedIDE(latest);}});
$('queue-ide').addEventListener('click', () => {if(!working){prepareIDE(false);openPreparedIDE(latest);}});
$('close-ide').addEventListener('click', () => run(() => api('close-ide')));
function message(role, content) {
  const div = document.createElement('div'); div.className = 'message';
  const title = document.createElement('strong'); title.textContent = role === 'user' ? 'Du' : 'Coding-Modell';
  const text = document.createElement('span'); text.textContent = content;
  div.append(title,text); $('conversation').append(div); div.scrollIntoView({block:'nearest'});
}
$('chat').addEventListener('submit', event => {event.preventDefault(); if(chatPending)return;
  const content = $('prompt').value.trim(); if (!content) return;
  chatPending = true; error(''); $('send').disabled = true; $('prompt').disabled = true;
  const next = [...messages,{role:'user',content}];
  while (new TextEncoder().encode(JSON.stringify({messages:next})).length > 18000 && next.length > 1) next.splice(0,2);
  api('chat',{messages:next}).then(result => {
    if(!messages.length)$('conversation').replaceChildren();
    message('user',content); message('assistant',result.answer);
    messages = [...next,{role:'assistant',content:result.answer}].slice(-10);
    $('prompt').value = '';
  }).catch(e => error(e.message + ' Kein automatischer Neuversand.')).finally(() => {chatPending=false;refresh();});
});

function updateExtension() {
  const s = latest || {}, active = !!s.can_extend && s.deadline > Date.now()/1000;
  $('extension').hidden = !s.pod_id || ['stopped','deleted'].includes(s.state);
  $('extend').disabled = !active || working;
  const minutes = Number($('extend-minutes').value), rate = s.max_usd_hour;
  $('extend').textContent = rate ? '+' + minutes + ' Min · ca. $' + (rate*minutes/60).toFixed(2) : 'Verlängern';
  $('extend-estimate').textContent = rate && active ? 'Neuer geplanter Stopp: ' + new Date((s.deadline+minutes*60)*1000).toLocaleString('de-DE') + '. Bei $' + rate.toFixed(2) + '/h (ca. $' + (rate/60).toFixed(4) + '/Min). Sekundengenau; kein neues Stundenpaket.' : 'Keine Verlängerung möglich, sobald der Stopp begonnen hat.';
  const remaining = Math.max(0, Math.ceil((s.deadline || 0)-Date.now()/1000));
  $('remaining').textContent = s.pod_id && !['stopped','deleted'].includes(s.state) ? (remaining ? 'Seit ' + Math.floor(Math.max(0,Date.now()/1000-(s.started||Date.now()/1000))/60) + ' Min gestartet · Restlaufzeit: ' + Math.floor(remaining/60) + ' Min ' + String(remaining%60).padStart(2,'0') + ' s' : 'Abschaltzeit erreicht. Der minütliche Timer fordert den Stopp an.') : '';
}
$('extend-minutes').addEventListener('change', updateExtension);
$('extend').addEventListener('click', () => {
  const s = latest; if (!s?.can_extend || working) return;
  run(() => api('extend', {minutes:Number($('extend-minutes').value), max_usd_hour:s.max_usd_hour, expected_deadline:s.deadline, expected_pod_id:s.pod_id}));
});
function closeWaitingIDE() {
  if (pendingIDE?.tab && !pendingIDE.tab.closed) pendingIDE.tab.close();
  pendingIDE = null;
}
function prepareIDE(awaitingStart) {
  closeWaitingIDE();
  const tab = window.open('/coding-gpu-wait', '_blank');
  if (tab) tab.opener = null;
  $('ide-ready-link').hidden = true;
  pendingIDE = {tab, directory:$('directory').value, podId:awaitingStart ? null : latest?.pod_id, awaitingStart};
  $('ide-status').textContent = tab ? 'Warte-Tab geöffnet. Er wechselt bei Modellbereitschaft zu OpenCode.' : 'Der Browser blockiert den neuen Tab. Pop-ups erlauben oder später „OpenCode öffnen“ klicken.';
}
async function openPreparedIDE(s) {
  const job = pendingIDE;
  if (!s?.ready || !job || job.awaitingStart || ideOpening || job.podId && job.podId !== s.pod_id) return;
  if (job.tab?.closed) {pendingIDE=null;return;}
  ideOpening = true;
  try {
    const result = await api('ide', {directory:job.directory});
    const target = new URL(result.url);
    if (target.protocol !== 'http:' || !['127.0.0.1','localhost'].includes(target.hostname) || target.port !== '18946') throw new Error('Unerwartete IDE-Adresse.');
    // OpenCode needs its own origin root. The private HTTPS front door on
    // 9443 forwards to this same authenticated proxy; cookies share the host
    // across ports. Never send a remote browser back to its own loopback.
    if (location.protocol === 'https:') {
      target.protocol = 'https:';
      target.hostname = location.hostname;
      target.port = '9443';
    } else if (location.hostname === 'localhost') target.hostname = 'localhost';
    else if (location.hostname !== '127.0.0.1') throw new Error('Für diese Adresse fehlt der HTTPS-Zugang zur IDE.');
    if (pendingIDE === job) {
      if(job.tab&&!job.tab.closed){job.tab.location.href=target.href;$('ide-status').textContent='OpenCode ist im vorbereiteten Tab geöffnet.';}
      else {$('ide-ready-link').href=target.href;$('ide-ready-link').hidden=false;$('ide-status').textContent='OpenCode ist bereit. Über den Link öffnen; der Browser hatte den neuen Tab blockiert.';}
      pendingIDE=null;
    }
  } catch(e) {if(pendingIDE===job)closeWaitingIDE();error(e.message + ' Die GPU wurde nicht neu gestartet.');}
  finally {ideOpening=false;}
}
function updateNotificationButton() {
  const supported = 'Notification' in window && window.isSecureContext;
  const enabled = setting('coding-gpu-notifications') === 'yes';
  $('notifications').disabled = !supported || Notification.permission === 'denied';
  $('notifications').textContent = supported && Notification.permission === 'granted' && enabled ? 'Benachrichtigungen ausschalten' : 'Benachrichtigungen aktivieren';
  $('notification-status').textContent = !supported ? 'Browser-Benachrichtigungen benötigen HTTPS oder localhost.' : Notification.permission === 'denied' ? 'Benachrichtigungen sind im Browser blockiert. In den Website-Einstellungen erlauben.' : enabled && Notification.permission === 'granted' ? 'Aktiv: Modellbereitschaft sowie 10 und 5 Minuten vor dem geplanten Auto-Stopp. Verlängerungen werden berücksichtigt. Diesen Tab geöffnet lassen, auch im Hintergrund. Browser/OS können Hintergrundmeldungen verzögern.' : 'Meldungen bei Modellbereitschaft sowie 10 und 5 Minuten vor Auto-Stopp. Diesen Tab geöffnet lassen; Hintergrund ist ausreichend.';
}
$('notifications').addEventListener('click', async () => {
  try {
    if (setting('coding-gpu-notifications') === 'yes' && Notification.permission === 'granted') store('coding-gpu-notifications','no');
    else {const permission=await Notification.requestPermission();store('coding-gpu-notifications',permission==='granted'?'yes':'no');}
    updateNotificationButton();if(latest){notifyReady(latest);notifyExpiry(latest);}
  } catch (_) {$('notification-status').textContent='Benachrichtigungen konnten nicht aktiviert werden. Die Bereitschaft bleibt hier sichtbar.';}
});
async function notifyReady(s) {
  if (!s.ready || !s.pod_id || !('Notification' in window) || Notification.permission !== 'granted' || setting('coding-gpu-notifications') !== 'yes' || notifying.has(s.pod_id)) return;
  notifying.add(s.pod_id);
  const deliver = async () => {
    let sent;try {sent=JSON.parse(setting('coding-gpu-ready-notified','[]'));} catch(_){sent=[];}
    if (!Array.isArray(sent)) sent=[];
    if (sent.includes(s.pod_id)) return;
    const options = {body:'Das Coding-Modell antwortet jetzt. OpenCode oder Chat sind bereit.', tag:'coding-gpu-ready-'+s.pod_id, icon:'/icon-192.png'};
    if ('serviceWorker' in navigator) {
      await navigator.serviceWorker.register('/sw.js');
      const registration = await navigator.serviceWorker.ready;
      await registration.showNotification('Coding-Modell bereit',options);
    } else {
      const notification = new Notification('Coding-Modell bereit',options);
      notification.onclick=()=>{window.focus();notification.close();};
    }
    store('coding-gpu-ready-notified',JSON.stringify([...sent,s.pod_id].slice(-30)));
  };
  try {if(navigator.locks)await navigator.locks.request('coding-gpu-ready-notification',deliver);else await deliver();}
  catch(_) {$('notification-status').textContent='Modell bereit. Die Browser-Meldung konnte nicht zugestellt werden.';}
  finally {notifying.delete(s.pod_id);}
}
async function notifyExpiry(s) {
  const remaining = s.deadline - Date.now()/1000;
  if (!s.pod_id || !['running','starting'].includes(s.state) || !(remaining > 0 && remaining <= 600)
      || !('Notification' in window) || Notification.permission !== 'granted' || setting('coding-gpu-notifications') !== 'yes') return;
  // If a background tab wakes up late, deliver only the most urgent warning.
  // A new deadline after extension gets its own pair of warnings.
  const minutes = remaining <= 300 ? 5 : 10;
  const key = JSON.stringify([s.pod_id,s.deadline,minutes]);
  if (notifying.has(key)) return;
  notifying.add(key);
  const eligible = () => {
    const current = latest, left = current?.deadline - Date.now()/1000;
    return current?.pod_id === s.pod_id && current?.deadline === s.deadline && ['running','starting'].includes(current.state)
      && left > 0 && left <= minutes*60 && !(minutes === 10 && left <= 300)
      && Notification.permission === 'granted' && setting('coding-gpu-notifications') === 'yes';
  };
  const deliver = async () => {
    if (!eligible()) return;
    let sent;try {sent=JSON.parse(setting('coding-gpu-expiry-notified','[]'));} catch(_){sent=[];}
    if (!Array.isArray(sent)) sent=[];
    if (sent.includes(key)) return;
    const title = 'GPU: höchstens ' + minutes + ' Minuten Restlaufzeit';
    const options = {body:'Geplanter Auto-Stopp: ' + new Date(s.deadline*1000).toLocaleTimeString('de-DE') + '. Coding GPU öffnen, um bei Bedarf zu verlängern.', tag:'coding-gpu-expiry-'+s.pod_id+'-'+s.deadline+'-'+minutes, icon:'/icon-192.png'};
    if ('serviceWorker' in navigator) {
      await navigator.serviceWorker.register('/sw.js');
      const registration = await navigator.serviceWorker.ready;
      if (!eligible()) return;
      await registration.showNotification(title,options);
    } else {
      const notification = new Notification(title,options);
      notification.onclick=()=>{window.focus();notification.close();};
    }
    store('coding-gpu-expiry-notified',JSON.stringify([...sent,key].slice(-120)));
  };
  try {if(navigator.locks)await navigator.locks.request('coding-gpu-expiry-notification',deliver);else await deliver();}
  catch(_) {$('notification-status').textContent='Auto-Stopp nähert sich. Die Browser-Meldung konnte nicht zugestellt werden.';}
  finally {notifying.delete(key);}
}
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&!working)refresh();});
refresh(); setInterval(() => {if(!working)refresh();}, 15000);
setInterval(updateExtension,1000);

