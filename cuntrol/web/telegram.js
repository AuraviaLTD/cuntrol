'use strict';
(()=>{
 const keys=['read_messages','reply_in_group','proactive_messages','direct_messages','system_commands','shell_commands','network_access','plugin_app_access','filesystem_read','filesystem_write','external_writes','deployments','payments'];
 const presets={readonly:['read_messages','reply_in_group'],code:['read_messages','reply_in_group','shell_commands','filesystem_read','filesystem_write'],saas:['read_messages','reply_in_group','proactive_messages','direct_messages','shell_commands','network_access','filesystem_read','filesystem_write','external_writes','deployments']};
 const labels={
  de:{title:'Telegram-Gruppen',newDraft:'Neuer Entwurf',name:'Gruppenname',members:'Mitglieder',membersHelp:'Eine Person pro Zeile: Name | Owner/Member | @Benutzername | numerische Nutzer-ID (optional). Großschreibung und fehlendes @ werden beim Speichern korrigiert.',bot:'Bot',botName:'Bot-Anzeigename',botUser:'Bot-Benutzername',projects:'Erlaubte Projekte',projectsHelp:'Ein exakter Projektname pro Zeile.',trigger:'Auslöser',respondBots:'Auf andere Bots reagieren',retention:'Aufbewahrung',hours:'Stunden',capabilities:'Berechtigungen',notes:'Notizen',save:'Entwurf speichern',saved:'Entwurf gespeichert.',history:'Änderungsverlauf',revision:'Revision',empty:'Noch keine Gruppe gespeichert.',draft:'Entwurf',private:'Privat',active:'Aktiv',pending:'Noch nicht aktiv',desired:'gewünscht',effective:'aktiv',external:'Telegram-Verbindung und Laufzeit',botMismatch:'Dieser Entwurf nennt einen anderen Bot als den eingerichteten Cuntrol-Bot.',notRunning:'Der Cuntrol-Bot-Empfänger läuft noch nicht.',addBot:'Bot in Telegram-Gruppe hinzufügen',linkHelp:'Telegram öffnet die Gruppenauswahl. Nur der verifizierte Owner kann diese Richtlinie verbinden.',identityPending:'Gruppe gefunden; numerische Mitglieder-Identitäten fehlen.',profilePending:'Gruppe verifiziert; für die gewünschten Rechte fehlt ein freigegebenes Gruppenprofil.',ready:'Gruppe und Laufzeitprofil verifiziert.',presetTitle:'Szenario wählen',presetHelp:'Ein Szenario ändert nur die Kästchen. Rechte werden dadurch nicht aktiviert.',readonly:'Nur Projektstatus',saas:'SaaS mit App Deployment',draftSaved:'Lokaler Entwurf bleibt bei Fehlern und nach Neuladen erhalten.',triggerModes:{disabled:'Deaktiviert',mention_only:'Nur @Erwähnung',reply_to_bot:'Nur Antwort auf Bot',all_messages:'Alle Nachrichten'},retentionModes:{none:'Kein Gesprächsverlauf (Job nur bis Abschluss)',hours:'Befristet speichern'},caps:{read_messages:'Gruppennachrichten lesen',reply_in_group:'In Gruppe antworten',proactive_messages:'Proaktiv schreiben',direct_messages:'Direktnachrichten',system_commands:'Systembefehle',shell_commands:'Shell-Befehle',network_access:'Netzwerkzugriff',plugin_app_access:'Plugins und Apps',filesystem_read:'Dateien lesen',filesystem_write:'Dateien ändern',external_writes:'Externe Änderungen',deployments:'Deployments',payments:'Zahlungen'},examples:{proactive_messages:'Status ohne vorherige Frage; braucht einen geregelten Auslöser.',filesystem_write:'Bearbeitet Dateien des freigegebenen Projekts.',external_writes:'Ändert entfernte Dienste oder APIs.',deployments:'Kann Auslieferungen anstoßen; Projektregeln gelten zusätzlich.',payments:'Kann Geld bewegen; derzeit ohne Gruppenprofil.'}},
  en:{title:'Telegram groups',newDraft:'New draft',name:'Group name',members:'Members',membersHelp:'One per line: Name | Owner/Member | @username | numeric user ID (optional). Case and missing @ are normalized on save.',bot:'Bot',botName:'Bot display name',botUser:'Bot username',projects:'Allowed projects',projectsHelp:'One exact project name per line.',trigger:'Trigger',respondBots:'Reply to bots',retention:'Retention',hours:'Hours',capabilities:'Permissions',notes:'Notes',save:'Save draft',saved:'Draft saved.',history:'Audit history',revision:'Revision',empty:'No group saved yet.',draft:'Draft',private:'Private',active:'Active',pending:'Not active yet',desired:'requested',effective:'active',external:'Telegram connection and runtime',botMismatch:'This draft names a different bot from the configured Cuntrol bot.',notRunning:'The Cuntrol bot receiver is not running yet.',addBot:'Add bot to Telegram group',linkHelp:'Telegram opens the group picker. Only the verified owner can bind this policy.',identityPending:'Group found; numeric member identities are missing.',profilePending:'Group verified; requested permissions lack an approved group profile.',ready:'Group and runtime profile verified.',presetTitle:'Choose a scenario',presetHelp:'A scenario only changes checkboxes. It does not activate permissions.',readonly:'Project status only',saas:'SaaS mit App Deployment',draftSaved:'The local draft survives errors and reloads.',triggerModes:{disabled:'Disabled',mention_only:'@mention only',reply_to_bot:'Reply to bot only',all_messages:'All messages'},retentionModes:{none:'No conversation history (job until completion)',hours:'Time limited'},caps:{read_messages:'Read group messages',reply_in_group:'Reply in group',proactive_messages:'Proactive messages',direct_messages:'Direct messages',system_commands:'System commands',shell_commands:'Shell commands',network_access:'Network access',plugin_app_access:'Plugins and apps',filesystem_read:'Read files',filesystem_write:'Edit files',external_writes:'External changes',deployments:'Deployments',payments:'Payments'},examples:{proactive_messages:'Status without a prior question; needs a governed trigger.',filesystem_write:'Edits files in the approved project.',external_writes:'Changes remote services or APIs.',deployments:'Can start a release; project rules still apply.',payments:'Can move money; no group profile exists.'}}
 };
 Object.assign(labels.de.examples,{read_messages:'Liest Texte der gebundenen privaten Gruppe.',reply_in_group:'Antwortet nach einer @Erwähnung in derselben Gruppe.',direct_messages:'Sendet private Nachrichten statt Gruppenantworten.',system_commands:'Ändert Host-Dienste oder Systemkonfiguration.',shell_commands:'Führt etwa npm test im erlaubten Projekt aus.',network_access:'Ruft Netzwerkziele aus dem Projektprozess auf.',plugin_app_access:'Verwendet verbundene Apps oder Plugins.',filesystem_read:'Liest Quellcode des freigegebenen Projekts.',external_writes:'Erstellt etwa einen GitHub-PR oder ändert API-Daten.',deployments:'Startet ein Deployment; Projektfreigaben gelten zusätzlich.'});
 Object.assign(labels.en.examples,{read_messages:'Reads text in the bound private group.',reply_in_group:'Replies after an @mention in the same group.',direct_messages:'Sends private messages instead of group replies.',system_commands:'Changes host services or system configuration.',shell_commands:'Runs commands such as npm test in the allowed project.',network_access:'Accesses network targets from the project process.',plugin_app_access:'Uses connected apps or plugins.',filesystem_read:'Reads source code in the approved project.',external_writes:'Creates a GitHub PR or changes API records.',deployments:'Starts a deployment; project gates still apply.'});
 Object.assign(labels.de.examples,{proactive_messages:'Meldet Start, Fehler und verifizierte Owner-Ergebnisse aus bestehenden Aufträgen; keine freien Posts.',direct_messages:'Nur dein eigener Status: /dm-status nach privatem /start beim Bot. Keine fremden Empfänger.',network_access:'Nur /health: feste öffentliche Enchant-Web/API-Ziele über einen Broker; kein freies Netz im Modell.',external_writes:'Nur /projekt-pr SHA und /app-kandidat SHA: geprüfter Auftrag an Enchant_Owner.',deployments:'Nur /deploy web|api|worker SHA an Enchant_Owner. Erfolg erst nach konkretem Laufzeitbeleg.'});
 Object.assign(labels.en.examples,{proactive_messages:'Reports job start, failure and verified owner results; no arbitrary posts.',direct_messages:'Your own status only: /dm-status after a private /start with the bot.',network_access:'Only /health: fixed public Enchant web/API checks through a broker; model network remains disabled.',external_writes:'Only /projekt-pr SHA and /app-kandidat SHA: scoped handoff to Enchant_Owner.',deployments:'Only /deploy web|api|worker SHA to Enchant_Owner. Success requires runtime evidence.'});
 Object.assign(labels.de.examples,{network_access:'Enchant_Owner nutzt die vorhandenen Projektzugänge für Recherche, APIs, CI und Releases.',external_writes:'In normaler Sprache: Enchant-PR erstellen, App bauen oder eine eingerichtete Store-Veröffentlichung ausführen.',deployments:'Enchant-Web, API und Worker deployen; der Projektverantwortliche ermittelt Commit und Ziel und prüft den laufenden Release.'});
 Object.assign(labels.en.examples,{network_access:'Enchant_Owner uses existing project access for research, APIs, CI and releases.',external_writes:'Ask naturally to create an Enchant PR, build an app or publish through an existing store workflow.',deployments:'Deploy Enchant web, API and workers; the project owner resolves source and target and verifies the running release.'});
 labels.de.governorHelp='Der Governor läuft auf srv0. Er prüft Gruppenmitglieder und aktuelle Rechte vor Arbeit und Versand. Im SaaS-Profil arbeitet Enchant_Owner mit dem vorhandenen Projektzugang. Nur an den Bot gerichtete Nachrichten und Anhänge werden als fortlaufendes privates Projektgespräch beim Projekt-Agenten gespeichert; übrige Gruppennachrichten nicht.';
 labels.en.governorHelp='The governor runs on srv0. It checks membership and current policy before work and delivery. The SaaS profile uses Enchant_Owner and existing project access. Only bot-addressed messages and attachments become a persistent private project conversation with the project agent; other group messages do not.';
 labels.de.commandsHelp='SaaS-Beispiele (SHA = vollständiger 40-stelliger Commit):';
 labels.en.commandsHelp='SaaS examples (SHA = full 40-character commit):';
 labels.de.askHelp='Schreibe zuerst deine Nachricht und setze @cuntrol_bot danach; am Anfang öffnet Telegram Desktop wegen aktiviertem Inline-Modus die Bot-Suche. Fotos/Screenshots mit Erwähnung in der Bildunterschrift oder als Antwort senden. Alternativ:';labels.en.askHelp='Write your message first and put @cuntrol_bot afterwards; at the start Telegram Desktop opens the bot’s inline search. Send photos/screenshots with a mention in the caption or as a reply. Alternatively:';labels.de.askExample='deine Frage oder Aufgabe';labels.en.askExample='your question or task';
 labels.de.code='Code ändern und testen';labels.en.code='Edit code and test';labels.de.notConnected='Noch keine Telegram-Gruppe verbunden';labels.en.notConnected='No Telegram group connected yet';
 Object.assign(labels.de,{connect:'Entwurf verbinden',connectTitle:'Bestehende Telegram-Gruppe verbinden',connectHelp:'Wähle eine erkannte private Gruppe oder trage ihre negative Gruppen-ID / einen direkten Telegram-Web-Link ein. Der Bot und alle ausgewählten Mitglieder müssen bereits in der Gruppe sein. Verbinden prüft Telegram und sendet keine Nachricht.',candidates:'Erkannte private Gruppen',chooseCandidate:'Gruppe wählen …',noCandidates:'Noch keine Gruppe erkannt. Eine bestehende Gruppe kann trotzdem über ihre ID verbunden werden.',chatReference:'Gruppen-ID oder Telegram-Web-Link',connectNow:'Gruppe prüfen und verbinden',saveConnect:'Änderungen speichern und verbinden',unsavedConnect:'Deine aktuellen Eingaben werden zuerst gespeichert. Anschließend wird genau dieser Stand verbunden.',closeConnect:'Schließen',connectSuccess:'Telegram-Gruppe und Berechtigungen sind verbunden.',connectPending:'Die Gruppe wurde gefunden. Die oben angezeigten offenen Prüfungen fehlen noch.',runtimeMissing:'Der Telegram-Laufzeitdienst ist noch nicht eingerichtet.',workerMissing:'Der Gruppen-Worker läuft noch nicht.',saveFirst:'Der neue Entwurf wird vor dem Verbinden gespeichert.',connectionStale:'Die gespeicherte Richtlinie wurde inzwischen geändert. Deine Eingaben bleiben erhalten; vor dem Verbinden müssen sie mit dem aktuellen Stand abgeglichen werden.'});
 Object.assign(labels.en,{connect:'Connect draft',connectTitle:'Connect an existing Telegram group',connectHelp:'Choose an observed private group or enter its negative group ID / a direct Telegram Web link. The bot and all selected members must already be in the group. Connecting checks Telegram and sends no message.',candidates:'Observed private groups',chooseCandidate:'Choose a group …',noCandidates:'No group observed yet. You can still connect an existing group using its ID.',chatReference:'Group ID or Telegram Web link',connectNow:'Verify and connect group',saveConnect:'Save changes and connect',unsavedConnect:'Your current inputs will be saved first. That exact policy will then be connected.',closeConnect:'Close',connectSuccess:'Telegram group and permissions are connected.',connectPending:'The group was found. The checks shown above still need to be completed.',runtimeMissing:'The Telegram runtime is not configured yet.',workerMissing:'The group worker is not running yet.',saveFirst:'The new draft will be saved before connecting.',connectionStale:'The saved policy has changed. Your inputs are preserved; reconcile them with the current version before connecting.'});
 const state={root:null,groups:[],deleted:[],runtime:{},projects:[],selected:null,drafts:new Map(),dirty:false,saving:false,timer:null,connectOpen:false,connectReference:'',connecting:false,connectError:'',connectMessage:'',membersMessage:'',loadingMembers:false};
 const storageKey='cuntrol:telegram-drafts:v1';
 const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const t=()=>labels[window.cuntrolI18n?.locale?.().startsWith('en')?'en':'de'];
 const blank=()=>({id:crypto.randomUUID(),name:'',members:[],members_text:'',bot:{name:state.runtime.bot_username?'Cuntrol':'',username:state.runtime.bot_username?'@'+state.runtime.bot_username:''},project_allowlist:[],trigger:{mode:'mention_only',respond_to_bots:false},retention:{mode:'none',hours:0},capabilities:Object.fromEntries(keys.map(k=>[k,false])),notes:'',revision:null,audit:[]});
 const current=()=>{const group=state.drafts.get(state.selected)||state.groups.find(g=>g.id===state.selected)||blank();return {...group,id:group.id||state.selected};};
 const memberText=g=>g.members_text??(g.members||[]).map(m=>`${m.name} | ${m.role} | ${m.telegram_username||''} | ${m.telegram_user_id||''}`).join('\n');
 const options=(items,value)=>Object.entries(items).map(([k,label])=>`<option value="${esc(k)}"${value===k?' selected':''}>${esc(label)}</option>`).join('');
 const projectOptions=g=>{
  const current=g.project_allowlist?.[0]||'';
  const names=[...new Set([...state.projects,current].filter(Boolean))].sort((a,b)=>a.localeCompare(b));
  return `<option value="">${esc(t().chooseProject)}</option>`+names.map(name=>`<option value="${esc(name)}"${name===current?' selected':''}>${esc(name)}</option>`).join('');
 };
 const capabilityHelp=(g,key)=>{
  const c=t();
  if(g.project_allowlist?.[0]==='enchant.art')return c.examples[key]||'';
  if(['network_access','external_writes','deployments'].includes(key))return c.profileNotAvailable;
  return c.examples[key]||'';
 };
 Object.assign(labels.de,{profileNotAvailable:'Für dieses Projekt ist noch kein geprüfter Broker eingerichtet. Dieses Recht bleibt bis dahin inaktiv.',genericGovernorHelp:'Der Governor prüft Gruppenmitglieder und Rechte vor Arbeit und Versand. Für dieses Projekt fehlt derzeit ein geprüfter SaaS-Broker; die gewünschten Rechte bleiben inaktiv.',genericCommandsHelp:'Befehle für dieses Projekt sind noch nicht freigegeben.',deleteDraft:'Entwurf löschen',deletedDrafts:'Gelöschte Entwürfe',restoreDraft:'Wiederherstellen'});
 Object.assign(labels.en,{profileNotAvailable:'No reviewed broker is configured for this project yet. This permission remains inactive.',genericGovernorHelp:'The governor checks group members and permissions before work and delivery. This project has no reviewed SaaS broker yet; requested permissions remain inactive.',genericCommandsHelp:'Commands for this project are not approved yet.',deleteDraft:'Delete draft',deletedDrafts:'Deleted drafts',restoreDraft:'Restore'});
 function persist(){try{sessionStorage.setItem(storageKey,JSON.stringify({selected:state.selected,drafts:[...state.drafts]}));}catch{}}
 function restore(){try{const saved=JSON.parse(sessionStorage.getItem(storageKey)||'{}');if(Array.isArray(saved.drafts))state.drafts=new Map(saved.drafts.filter(([id,g])=>typeof id==='string'&&g&&typeof g==='object'));if(typeof saved.selected==='string')state.selected=saved.selected;}catch{}}
 function formValue(form){
  const members=JSON.parse(form.elements.members.value||'[]');
  return{id:form.elements.id.value,name:form.elements.name.value,members,bot:{name:form.elements.bot_name.value,username:form.elements.bot_username.value},project_allowlist:form.elements.projects.value.split('\n').map(s=>s.trim()).filter(Boolean),trigger:{mode:form.elements.trigger_mode.value,respond_to_bots:form.elements.respond_to_bots.checked},retention:{mode:form.elements.retention_mode.value,hours:Number(form.elements.retention_hours.value)||0},capabilities:Object.fromEntries(keys.map(k=>[k,form.elements['cap-'+k].checked])),notes:form.elements.notes.value,revision:current().revision,audit:current().audit||[],active_capabilities:current().active_capabilities||[],runtime_issues:current().runtime_issues||[]};
 }
 function remember(form){state.drafts.set(state.selected,formValue(form));state.dirty=true;persist();const g=current();form.querySelector('[data-cap-count]').textContent=`${keys.filter(k=>g.capabilities[k]).length} ${t().desired} · ${g.active_capabilities?.length||0} ${t().effective}`;form.querySelector('.telegram-save-state').textContent=t().draftSaved;form.elements.retention_hours.disabled=form.elements.retention_mode.value!=='hours';refreshConnection();}
 Object.assign(labels.de,{membersHelp:'Mitglieder aus der ausgewählten Telegram-Gruppe laden. Die Rollen gelten nur in Cuntrol und ändern keine Telegram-Adminrechte.',loadMembers:'Mitglieder aus Telegram laden',roleLabel:'Rolle in Cuntrol',fixedOwner:'Owner · fest',membersUnbound:'Gruppe verbinden oder im Verbindungsdialog auswählen, um Mitglieder zu laden.',memberFallback:'Fehlende Person über Nutzer-ID finden',checkMember:'Nutzer-ID prüfen',membersComplete:'Mitglieder vollständig geprüft und in den Entwurf übernommen.',membersIncomplete:'Die Mitgliederliste ist unvollständig und wurde nicht übernommen. Fehlende Personen können den Bot in der Gruppe erwähnen oder hier über ihre numerische Nutzer-ID geprüft werden.',membersCount:'bekannte Personen',memberId:'Positive Telegram-Nutzer-ID'});
 Object.assign(labels.en,{membersHelp:'Load members from the selected Telegram group. Roles apply only inside Cuntrol; they do not change Telegram admin privileges.',loadMembers:'Load members from Telegram',roleLabel:'Role in Cuntrol',fixedOwner:'Owner · fixed',membersUnbound:'Connect or select a group in the connection panel to load members.',memberFallback:'Find a missing person by user ID',checkMember:'Check user ID',membersComplete:'All members were verified and imported into the draft.',membersIncomplete:'The member list is incomplete and was not imported. Missing people can mention the bot in the group or be checked here using their numeric user ID.',membersCount:'known people',memberId:'Positive Telegram user ID'});
 Object.assign(labels.de,{chooseProject:'Projekt auswählen …',projectHelp:'Ein vorhandenes Projekt auswählen; der Name wird exakt übernommen.',memberUsername:'Telegram-Benutzername',addMember:'Person eintragen',removeMember:'Entfernen',memberPending:'ID noch nicht von Telegram bestätigt',membersIncomplete:'Die bekannten Mitglieder wurden übernommen. Fehlende Person mit @Benutzername eintragen; sobald sie den Bot in der Gruppe erwähnt, kann Cuntrol ihre ID prüfen.',retention:'Speicherung in Cuntrol',retentionHelp:'Cuntrol speichert die Anfrage nur bis zum Abschluss. Im SaaS-Profil führt der Projekt-Owner zusätzlich den beauftragten Projektverlauf beim Projekt-Agenten; diese Einstellung löscht ihn nicht.',retentionModes:{none:'Keine lokale Chatkopie (unterstützt)',hours:'Lokale Chatkopie für Stunden (noch nicht unterstützt)'}});
 Object.assign(labels.en,{chooseProject:'Select project …',projectHelp:'Choose an existing project; its exact name is used.',memberUsername:'Telegram username',addMember:'Add person',removeMember:'Remove',memberPending:'ID not yet verified by Telegram',membersIncomplete:'Known members were imported. Add the missing person by @username; once they mention the bot in the group, Cuntrol can verify their ID.',retention:'Storage in Cuntrol',retentionHelp:'Cuntrol keeps the request only until completion. In the SaaS profile, the project owner also keeps the commissioned project conversation with the project agent; this setting does not delete it.',retentionModes:{none:'No local chat copy (supported)',hours:'Local chat copy for hours (not yet supported)'}});
 function policyMembers(g){
  const saved=state.groups.find(row=>row.id===g.id),ids=saved?.provider_verification?.bound_member_ids||[];
  return (g.members||[]).map(member=>{
   if(member.telegram_user_id)return member;
   const index=(saved?.members||[]).findIndex(row=>row.telegram_username&&row.telegram_username.toLowerCase()===member.telegram_username?.toLowerCase());
   return index>=0&&ids.length===saved.members.length?{...member,telegram_user_id:String(ids[index])}:member;
  });
 }
 function memberRows(members){
  const c=t();
  return (members||[]).map((member,index)=>{
   const fixed=String(member.telegram_user_id||'')===String(state.runtime.owner_id||'');
   return `<div class="telegram-member-row"><div><b>${esc(member.name)}</b><small>${esc([member.provider_name&&member.provider_name!==member.name?member.provider_name:'',member.telegram_username,member.telegram_user_id||c.memberPending].filter(Boolean).join(' · '))}</small></div><div class="telegram-member-roles" aria-label="${esc(c.roleLabel+' '+member.name)}">${fixed?`<b>${esc(c.fixedOwner)}</b>`:['owner','member'].map(role=>`<button type="button" data-member-index="${index}" data-member-role="${role}" aria-pressed="${member.role===role}">${role==='owner'?'Owner':'Member'}</button>`).join('')}${member.role==='owner'?'':`<button type="button" data-member-remove="${index}">${esc(c.removeMember)}</button>`}</div></div>`;
  }).join('')||`<p class="hint">${esc(c.membersUnbound)}</p>`;
 }
 function bindMemberRows(form){
  form.querySelectorAll('[data-member-role]').forEach(button=>button.onclick=()=>{
   const members=JSON.parse(form.elements.members.value||'[]'),member=members[Number(button.dataset.memberIndex)];
   if(!member)return;
   member.role=String(member.telegram_user_id)===String(state.runtime.owner_id)?'owner':button.dataset.memberRole;
   form.elements.members.value=JSON.stringify(members);remember(form);
   form.querySelector('[data-member-editor]').innerHTML=memberRows(members);bindMemberRows(form);
  });
  form.querySelectorAll('[data-member-remove]').forEach(button=>button.onclick=()=>{
   const members=JSON.parse(form.elements.members.value||'[]');members.splice(Number(button.dataset.memberRemove),1);
   form.elements.members.value=JSON.stringify(members);remember(form);
   form.querySelector('[data-member-editor]').innerHTML=memberRows(members);bindMemberRows(form);
  });
 }
 async function loadMembers(form,extraIds=[]){
  if(state.loadingMembers)return;
  const live=liveGroup(),reference=state.connectReference||live.telegram_chat_id;
  const message=form.querySelector('.telegram-members-feedback');
  if(!reference){state.connectOpen=true;state.membersMessage=t().membersUnbound;message.textContent=state.membersMessage;renderPanel();refreshConnection();return;}
  state.loadingMembers=true;form.querySelector('.telegram-members-load').disabled=true;
  try{
   const payload={chat_reference:reference,extra_user_ids:extraIds};if(live.revision){payload.id=live.id;payload.expected_revision=live.revision;}
   const report=await window.cuntrolApi('telegram-groups/members',payload);
   state.runtime.owner_id=report.primary_owner_id;
   const before=JSON.parse(form.elements.members.value||'[]');
   const members=report.members.map(member=>{
    const old=before.find(row=>(row.telegram_user_id&&row.telegram_user_id===member.telegram_user_id)||
     (row.telegram_username&&row.telegram_username.toLowerCase()===member.telegram_username?.toLowerCase()));
    return {...member,...(old?{name:old.name,role:old.role}:{}),...(String(member.telegram_user_id)===String(report.primary_owner_id)?{role:'owner'}:{})};
   });
   if(!report.complete)members.push(...before.filter(row=>!members.some(member=>
    (row.telegram_user_id&&row.telegram_user_id===member.telegram_user_id)||
    (row.telegram_username&&row.telegram_username.toLowerCase()===member.telegram_username?.toLowerCase()))));
   form.elements.members.value=JSON.stringify(members);form.querySelector('[data-member-editor]').innerHTML=memberRows(members);bindMemberRows(form);remember(form);
   state.membersMessage=report.complete?t().membersComplete:
    `${report.members.length} / ${report.member_count-1} ${t().membersCount}. ${t().membersIncomplete}`;
  }catch(error){state.membersMessage=error.message;}finally{state.loadingMembers=false;form.querySelector('.telegram-members-load').disabled=false;message.textContent=state.membersMessage;}
 }
 const liveGroup=()=>state.groups.find(g=>g.id===state.selected)||current();
 const bindingText=g=>g.active_state==='active'?t().ready:g.binding_state==='pending_identity'?t().identityPending:g.binding_state==='pending_profile'?t().profilePending:g.binding_state==='unbound'||!g.binding_state?t().notConnected:t().pending;
 function connectionIssues(){
  const g=current(),c=t(),r=state.runtime,issues=[];
  if(!r.enabled)issues.push(c.runtimeMissing);
  if(g.bot?.username?.replace(/^@/,'').toLowerCase()!==r.bot_username?.toLowerCase())issues.push(c.botMismatch);
  if(!r.receiver_seen_at||Date.now()/1000-r.receiver_seen_at>=30)issues.push(c.notRunning);
  if(!r.worker_seen_at||Date.now()/1000-r.worker_seen_at>=30)issues.push(c.workerMissing);
  const saved=state.groups.find(item=>item.id===state.selected);
  if(state.drafts.has(state.selected)&&saved&&g.revision!==saved.revision)issues.push(c.connectionStale);
  return issues;
 }
 function connectionHTML(){
  const c=t(),g=current(),live=liveGroup(),r=state.runtime,desired=keys.filter(k=>g.capabilities?.[k]).length,active=live.active_capabilities?.length||0;
  const running=r.receiver_seen_at&&Date.now()/1000-r.receiver_seen_at<30,worker=r.worker_seen_at&&Date.now()/1000-r.worker_seen_at<30;
  const governor=`Governor: ${r.host||'—'} · ${r.receiver_service||'cuntrol-telegram-receiver.service'} ${running?'läuft':'aus'} · ${r.worker_service||'cuntrol-telegram-worker.service'} ${worker?'läuft':'aus'} · Profil ${r.supported_profile||'nicht geladen'}`;
  const rejection=r.last_rejection;
  const problems=[...connectionIssues(),...(live.runtime_issues||[]),
   ...(rejection?.group_id===live.id&&Date.now()/1000-rejection.at<3600?[rejection.reason]:[])];
  const connected=live.telegram_chat_id?`<p>${esc(live.provider_verification?.title||live.name)} · <code>${esc(live.telegram_chat_id)}</code></p>`:'';
  const enchant=g.project_allowlist?.[0]==='enchant.art';
  const commandHelp=enchant?`<details><summary>${esc(c.commandsHelp)}</summary><p><code>/health@cuntrol_bot</code><br><code>/dm_status@cuntrol_bot</code><br><code>/projekt_pr@cuntrol_bot SHA</code><br><code>/deploy@cuntrol_bot web SHA</code><br><code>/app_kandidat@cuntrol_bot SHA</code></p></details>`:`<p>${esc(c.genericCommandsHelp)}</p>`;
  return `<b>${esc(c.external)}</b><p role="status">${esc(bindingText(live))} · ${desired} ${esc(c.desired)} · ${active} ${esc(c.effective)}</p>${connected}<small>${esc(governor)}</small><p>${esc(enchant?c.governorHelp:c.genericGovernorHelp)}</p><p class="telegram-addressing-help">${esc(c.askHelp)} <code>/ask@${esc(r.bot_username||'cuntrol_bot')} ${esc(c.askExample)}</code></p>${commandHelp}${problems.length?`<ul>${problems.map(p=>`<li>${esc(p)}</li>`).join('')}</ul>`:''}<div class="telegram-connect-actions"><button type="button" class="primary telegram-connect-open" aria-expanded="${state.connectOpen}">${esc(c.connect)}</button></div>`;
 }
 function candidateOptions(){return `<option value="">${esc(t().chooseCandidate)}</option>`+(state.runtime.candidates||[]).map(item=>`<option value="${esc(item.chat_id)}"${String(item.chat_id)===state.connectReference?' selected':''}>${esc(item.title)} · ${esc(item.chat_id)}</option>`).join('');}
 function panelHTML(){
  if(!state.connectOpen)return '';
  const c=t(),g=current(),r=state.runtime,match=g.bot?.username?.replace(/^@/,'').toLowerCase()===r.bot_username?.toLowerCase();
  const link=g.revision&&match&&r.bot_username?`<a class="telegram-add-bot" href="https://t.me/${encodeURIComponent(r.bot_username)}?startgroup=c_${g.id.replaceAll('-','')}" target="_blank" rel="noopener noreferrer">${esc(c.addBot)} ↗</a>`:'';
  return `<h3>${esc(c.connectTitle)}</h3><p>${esc(c.connectHelp)}</p><label>${esc(c.candidates)}<select data-telegram-candidate>${candidateOptions()}</select></label>${!(r.candidates||[]).length?`<small>${esc(c.noCandidates)}</small>`:''}<label>${esc(c.chatReference)}<input data-telegram-reference value="${esc(state.connectReference)}" placeholder="${esc(c.chatReference)}" autocomplete="off"></label><p class="telegram-connect-reason"></p><p class="telegram-connect-error" role="alert">${esc(state.connectError)}</p><p class="telegram-connect-message" role="status">${esc(state.connectMessage)}</p><div class="telegram-connect-actions"><button type="button" class="primary telegram-connect-submit"></button><button type="button" class="telegram-connect-close">${esc(c.closeConnect)}</button>${link}</div>`;
 }
 function refreshConnection(){
  if(!state.root)return;
  const summary=state.root.querySelector('.telegram-connection-summary');if(!summary)return;
  const html=connectionHTML(),detailsOpen=summary.querySelector('details')?.open,focusedConnect=summary.querySelector('.telegram-connect-open')===document.activeElement;
  if(summary.innerHTML!==html){summary.innerHTML=html;if(detailsOpen&&summary.querySelector('details'))summary.querySelector('details').open=true;if(focusedConnect)summary.querySelector('.telegram-connect-open')?.focus({preventScroll:true});}
  summary.querySelector('.telegram-connect-open').onclick=()=>{state.connectOpen=true;state.connectError='';state.connectMessage='';if(!state.connectReference)state.connectReference=String(liveGroup().telegram_chat_id||'');renderPanel();refreshConnection();};
  const status=state.root.querySelector('.telegram-policy-status');
  if(status){const live=liveGroup(),g=current(),c=t();status.innerHTML=`<span>${esc(live.active_state==='active'?c.active:c.draft)}</span><span>${esc(c.private)}</span><span>${esc(bindingText(live))}</span><span data-cap-count>${keys.filter(k=>g.capabilities?.[k]).length} ${esc(c.desired)} · ${live.active_capabilities?.length||0} ${esc(c.effective)}</span>`;}
  updatePanel();
 }
 function updatePanel(){
  const panel=state.root?.querySelector('.telegram-connect-panel');if(!state.connectOpen||!panel)return;
  const issues=connectionIssues(),unsaved=state.drafts.has(state.selected)||!current().revision;
  panel.querySelector('.telegram-connect-reason').textContent=issues.length?issues.join(' '):unsaved?t().unsavedConnect:'';
  const button=panel.querySelector('.telegram-connect-submit');button.textContent=unsaved?t().saveConnect:t().connectNow;button.disabled=state.connecting||state.saving||issues.length>0;
  const select=panel.querySelector('[data-telegram-candidate]');if(select!==document.activeElement)select.innerHTML=candidateOptions();
 }
 function renderPanel(){
  const panel=state.root.querySelector('.telegram-connect-panel');panel.innerHTML=panelHTML();panel.hidden=!state.connectOpen;
  if(!state.connectOpen)return;
  panel.querySelector('[data-telegram-reference]').oninput=event=>{state.connectReference=event.target.value;};
  panel.querySelector('[data-telegram-candidate]').onchange=event=>{if(event.target.value){state.connectReference=event.target.value;panel.querySelector('[data-telegram-reference]').value=state.connectReference;}};
  panel.querySelector('.telegram-connect-close').onclick=()=>{state.connectOpen=false;renderPanel();refreshConnection();};
  panel.querySelector('.telegram-connect-submit').onclick=async()=>{
   if(state.connecting||state.saving)return;
   state.connectError='';state.connectMessage='';
   if(!state.connectReference.trim()){state.connectError=t().chatReference;renderPanel();updatePanel();return;}
   state.connecting=true;updatePanel();
   try{
    let g=state.groups.find(item=>item.id===state.selected);
    if(state.drafts.has(state.selected)||!g)g=await saveDraft(state.root.querySelector('.telegram-policy-form'),false);
    const response=await window.cuntrolApi('telegram-groups/connect',{id:g.id,expected_revision:g.revision,chat_reference:state.connectReference.trim()});
    state.groups=[response.group,...state.groups.filter(item=>item.id!==response.group.id)];state.runtime=response.runtime||state.runtime;
    state.connectMessage=response.group.active_state==='active'?t().connectSuccess:bindingText(response.group);
   }catch(error){state.connectError=error.message;}finally{state.connecting=false;renderPanel();refreshConnection();}
  };
  updatePanel();
 }
 async function saveDraft(form,reconnect=true){
  const draft=formValue(form);
  const expected_revision=draft.revision;for(const key of ['members_text','audit','active_capabilities','runtime_issues','revision'])delete draft[key];
  const response=await window.cuntrolApi('telegram-groups',{group:draft,expected_revision});
  const previous=state.groups.find(g=>g.id===response.group.id);
  state.groups=[response.group,...state.groups.filter(g=>g.id!==response.group.id)];state.selected=response.group.id;state.drafts.delete(response.group.id);state.dirty=false;persist();
  if(reconnect&&previous?.telegram_chat_id&&response.group.active_state!=='active'){
   const rebound=await window.cuntrolApi('telegram-groups/connect',{id:response.group.id,expected_revision:response.group.revision,chat_reference:previous.telegram_chat_id});
   state.groups=[rebound.group,...state.groups.filter(g=>g.id!==rebound.group.id)];state.runtime=rebound.runtime||state.runtime;return rebound.group;
  }
  return response.group;
 }
 function render(){
  if(!state.root)return;const c=t(),g=current(),desired=keys.filter(k=>g.capabilities?.[k]).length,active=g.active_capabilities?.length||0;
  const binding=bindingText(liveGroup());
  const deleted=state.deleted.length?`<details class="telegram-deleted"><summary>${esc(c.deletedDrafts)} · ${state.deleted.length}</summary>${state.deleted.map(item=>`<div><span>${esc(item.name)}</span><button type="button" data-restore-id="${esc(item.id)}">${esc(c.restoreDraft)}</button></div>`).join('')}</details>`:'';
  const list=state.groups.map(item=>`<button type="button" class="telegram-group-item" data-group-id="${esc(item.id)}" aria-pressed="${item.id===state.selected}"><b>${esc(item.name)}</b><span>${esc(item.active_state==='active'?c.active:c.draft)} · ${esc(item.project_allowlist.join(', '))}</span></button>`).join('');
  const caps=keys.map(k=>`<label class="telegram-capability"><input type="checkbox" name="cap-${esc(k)}"${g.capabilities?.[k]?' checked':''}><span><b>${esc(c.caps[k])}</b><small>${esc(capabilityHelp(g,k))}</small></span></label>`).join('');
  const audit=(g.audit||[]).map(a=>`<li><b>${esc(c.revision)} ${esc(a.revision)}</b><time>${esc(new Date(a.at*1000).toLocaleString(window.cuntrolI18n?.locale?.()||'de'))}</time></li>`).join('');
  state.root.innerHTML=`<div class="telegram-page"><header class="telegram-page-head"><div><span class="eyebrow">${esc(c.private)}</span><h2>${esc(c.title)}</h2></div><button type="button" class="telegram-new">${esc(c.newDraft)}</button></header><div class="telegram-layout"><nav class="telegram-group-list" aria-label="${esc(c.title)}">${list||`<p class="hint">${esc(c.empty)}</p>`}${deleted}</nav><form class="telegram-policy-form" novalidate><input type="hidden" name="id" value="${esc(g.id)}"><div class="telegram-policy-status"><span>${esc(g.active_state==='active'?c.active:c.draft)}</span><span>${esc(c.private)}</span><span>${esc(binding)}</span><span data-cap-count>${desired} ${esc(c.desired)} · ${active} ${esc(c.effective)}</span></div><label>${esc(c.name)}<input name="name" required maxlength="160" value="${esc(g.name)}"></label><fieldset class="telegram-members"><legend>${esc(c.members)}</legend><input type="hidden" name="members" value="${esc(JSON.stringify(policyMembers(g)))}"><small>${esc(c.membersHelp)}</small><b>${esc(c.roleLabel)}</b><div data-member-editor>${memberRows(policyMembers(g))}</div><div class="telegram-add-member"><label>${esc(c.memberUsername)}<input data-member-username placeholder="@username" autocomplete="off"></label><button type="button" class="telegram-member-add">${esc(c.addMember)}</button></div><button type="button" class="telegram-members-load">${esc(c.loadMembers)}</button><p class="telegram-members-feedback" role="status">${esc(state.membersMessage)}</p><details data-member-fallback><summary>${esc(c.memberFallback)}</summary><label>${esc(c.memberId)}<input data-add-member-id inputmode="numeric" autocomplete="off"></label><button type="button" class="telegram-member-check">${esc(c.checkMember)}</button></details><small>${esc(g.bot?.name||c.bot)} · ${esc(g.bot?.username)} · Bot</small></fieldset><fieldset class="telegram-two"><legend>${esc(c.bot)}</legend><label>${esc(c.botName)}<input name="bot_name" required maxlength="120" value="${esc(g.bot?.name)}"></label><label>${esc(c.botUser)}<input name="bot_username" maxlength="40" value="${esc(g.bot?.username)}"></label></fieldset><label>${esc(c.projects)}<select name="projects" required>${projectOptions(g)}</select><small>${esc(c.projectHelp)}</small></label><fieldset class="telegram-two"><legend>${esc(c.trigger)}</legend><label>${esc(c.trigger)}<select name="trigger_mode">${options(c.triggerModes,g.trigger?.mode)}</select></label><label class="telegram-inline-check"><input type="checkbox" name="respond_to_bots"${g.trigger?.respond_to_bots?' checked':''}>${esc(c.respondBots)}</label></fieldset><fieldset class="telegram-retention"><legend>${esc(c.retention)}</legend><select name="retention_mode"><option value="none"${g.retention?.mode!=='hours'?' selected':''}>${esc(c.retentionModes.none)}</option><option value="hours"${g.retention?.mode==='hours'?' selected':' disabled'}>${esc(c.retentionModes.hours)}</option></select><small class="telegram-retention-help">${esc(c.retentionHelp)}</small><label>${esc(c.hours)}<input name="retention_hours" type="number" min="0" max="8760" step="1" value="${Number(g.retention?.hours)||0}"${g.retention?.mode!=='hours'?' disabled':''}></label></fieldset><fieldset class="telegram-presets"><legend>${esc(c.presetTitle)}</legend><p>${esc(c.presetHelp)}</p><div><button type="button" data-preset="readonly">${esc(c.readonly)}</button><button type="button" data-preset="code">${esc(c.code)}</button><button type="button" data-preset="saas">${esc(c.saas)}</button></div></fieldset><fieldset><legend>${esc(c.capabilities)} <small>${desired} ${esc(c.desired)} · ${active} ${esc(c.effective)}</small></legend><div class="telegram-capability-grid">${caps}</div></fieldset><label>${esc(c.notes)}<textarea name="notes" rows="3" maxlength="3000">${esc(g.notes)}</textarea></label><p class="telegram-form-error" role="alert" hidden></p><div class="telegram-form-actions"><button class="primary" type="submit"${state.saving?' disabled':''}>${esc(c.save)}</button><span class="telegram-save-state" role="status">${state.drafts.has(state.selected)?esc(c.draftSaved):''}</span>${!liveGroup().telegram_chat_id?`<button type="button" class="telegram-delete-draft">${esc(c.deleteDraft)}</button>`:''}</div>${audit?`<details class="telegram-audit"><summary>${esc(c.history)} · ${g.audit.length}</summary><ol>${audit}</ol></details>`:''}</form></div><div class="telegram-enforcement" role="note"><div class="telegram-connection-summary">${connectionHTML()}</div><div class="telegram-connect-panel" hidden></div></div></div>`;
  bind();renderPanel();refreshConnection();
 }
 function bind(){
  const form=state.root.querySelector('form');
  state.root.querySelector('.telegram-new').onclick=()=>{if(form&&state.dirty)remember(form);const g=blank();state.selected=g.id;state.connectOpen=false;state.connectReference='';state.drafts.set(g.id,g);state.dirty=true;persist();render();state.root.querySelector('[name=name]').focus();};
  state.root.querySelectorAll('[data-group-id]').forEach(button=>button.onclick=()=>{if(form&&state.selected&&state.dirty)remember(form);state.selected=button.dataset.groupId;state.connectOpen=false;state.connectReference='';state.connectError='';state.connectMessage='';state.dirty=state.drafts.has(state.selected);persist();render();});
  state.root.querySelectorAll('[data-restore-id]').forEach(button=>button.onclick=async()=>{
   button.disabled=true;
   try{const result=await window.cuntrolApi('telegram-groups/restore-draft',{id:button.dataset.restoreId});
    state.deleted=state.deleted.filter(item=>item.id!==result.group.id);
    state.groups=[result.group,...state.groups];state.selected=result.group.id;state.dirty=false;persist();render();
   }catch(error){button.disabled=false;window.notify?.(error.message);}
  });
  form.addEventListener('input',event=>{if(!event.target.closest('[data-member-fallback]'))remember(form);});form.addEventListener('change',event=>{if(!event.target.closest('[data-member-fallback]'))remember(form);});
  bindMemberRows(form);form.querySelector('.telegram-members-load').onclick=()=>loadMembers(form);
  form.querySelector('.telegram-member-add').onclick=()=>{
   const input=form.querySelector('[data-member-username]'),raw=input.value.trim(),username='@'+raw.replace(/^@/,'');
   const message=form.querySelector('.telegram-members-feedback');
   if(!/^@[A-Za-z0-9_]{5,32}$/.test(username)){message.textContent=t().memberUsername+' (@username, 5–32 Zeichen).';return;}
   const members=JSON.parse(form.elements.members.value||'[]');
   if(members.some(member=>member.telegram_username?.toLowerCase()===username.toLowerCase())){message.textContent=username+' ist bereits eingetragen.';return;}
   members.push({name:username.slice(1),role:'member',telegram_username:username,telegram_user_id:''});
   form.elements.members.value=JSON.stringify(members);input.value='';remember(form);
   form.querySelector('[data-member-editor]').innerHTML=memberRows(members);bindMemberRows(form);
   message.textContent=t().memberPending;
  };
  form.querySelector('.telegram-member-check').onclick=()=>{const value=form.querySelector('[data-add-member-id]').value.trim();if(!/^[1-9][0-9]{0,15}$/.test(value)||!Number.isSafeInteger(Number(value))){form.querySelector('.telegram-members-feedback').textContent=t().memberId;return;}loadMembers(form,[Number(value)]);};
  form.querySelectorAll('[data-preset]').forEach(button=>button.onclick=()=>{for(const k of keys)form.elements['cap-'+k].checked=presets[button.dataset.preset].includes(k);remember(form);render();});
  const deleteButton=form.querySelector('.telegram-delete-draft');
  if(deleteButton)deleteButton.onclick=async()=>{
   const group=current();
   if(liveGroup().telegram_chat_id)return;
   deleteButton.disabled=true;
   try{
    if(group.revision)await window.cuntrolApi('telegram-groups/delete-draft',{id:state.selected,expected_revision:group.revision});
    state.groups=state.groups.filter(item=>item.id!==state.selected);if(group.revision)state.deleted=[{id:state.selected,name:group.name},...state.deleted];state.drafts.delete(state.selected);
    state.selected=state.groups[0]?.id||null;
    if(!state.selected){const blankGroup=blank();state.selected=blankGroup.id;state.drafts.set(blankGroup.id,blankGroup);}
    state.connectOpen=false;state.dirty=state.drafts.has(state.selected);persist();render();
   }catch(error){form.querySelector('.telegram-form-error').textContent=error.message;form.querySelector('.telegram-form-error').hidden=false;deleteButton.disabled=false;}
  };
  form.addEventListener('submit',async event=>{event.preventDefault();if(state.saving)return;const error=form.querySelector('.telegram-form-error');error.hidden=true;state.saving=true;form.querySelector('[type=submit]').disabled=true;try{await saveDraft(form);render();state.root.querySelector('.telegram-save-state').textContent=t().saved;}catch(reason){error.textContent=reason.message;error.hidden=false;if(/Mitglied|member/i.test(reason.message))form.querySelector('.telegram-members-load').focus();}finally{state.saving=false;const button=state.root?.querySelector('.telegram-policy-form [type=submit]');if(button)button.disabled=false;}});
 }
 function mount(root,groups,runtime,projects,deleted){state.root=root;state.groups=Array.isArray(groups)?groups:[];state.deleted=Array.isArray(deleted)?deleted:[];state.runtime=runtime||{};state.projects=Array.isArray(projects)?projects:[];if(!state.selected)restore();if(!state.selected||(!state.groups.some(g=>g.id===state.selected)&&!state.drafts.has(state.selected))){if(state.groups[0])state.selected=state.groups[0].id;else{const g=blank();state.selected=g.id;state.drafts.set(g.id,g);persist();}}state.dirty=state.drafts.has(state.selected);if(!root.querySelector('form')||(!state.dirty&&!root.contains(document.activeElement)))render();else refreshConnection();if(!state.timer)state.timer=setInterval(async()=>{if(!state.root||state.root.hidden)return;try{const fresh=await window.cuntrolApi('telegram-groups');state.groups=fresh.groups||[];state.deleted=fresh.deleted_drafts||[];state.runtime=fresh.runtime||{};if(!state.dirty&&!state.root.contains(document.activeElement))render();else refreshConnection();}catch{}},5000);}
 window.addEventListener('cuntrol:languagechange',()=>{if(state.root){const form=state.root.querySelector('form');if(form&&state.selected&&state.dirty)remember(form);render();}});
 window.telegramGroups={mount};
})();
