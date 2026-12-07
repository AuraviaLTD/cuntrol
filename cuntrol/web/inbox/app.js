'use strict';
// Inbox page: open owner questions as cards. No framework; untrusted text only via textContent.
const $ = id => document.getElementById(id);
let state = null, view = 'open', busy = new Set(), armed = null, query = '';
// Typed text and open sections survive every redraw (the page refreshes itself).
const drafts = new Map(), opened = new Set();

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === false || v == null) continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const c of children.flat()) if (c != null && c !== false) el.append(c instanceof Node ? c : String(c));
  return el;
}

function ago(iso) {
  if (!iso) return '';
  const s = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
  if (s < 90) return 'gerade eben';
  if (s < 5400) return `vor ${Math.round(s / 60)} Min.`;
  if (s < 129600) return `vor ${Math.round(s / 3600)} Std.`;
  return `vor ${Math.round(s / 86400)} Tagen`;
}

function toast(text) {
  const t = $('toast');
  t.textContent = text; t.hidden = false;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => { t.hidden = true; }, 4500);
}

async function api(path, body, retried = false) {
  const opts = body === undefined ? {credentials: 'same-origin'} : {
    method: 'POST', credentials: 'same-origin',
    headers: {'Content-Type': 'application/json', 'X-Inbox-CSRF': state ? state.csrf : '', 'X-Cuntrol-CSRF': state ? state.csrf : ''}, body: JSON.stringify(body)};
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  if (res.status === 401) { showLogin(); throw new Error(data.error || 'Bitte anmelden.'); }
  if (res.status === 403 && data.code === 'csrf_expired') {
    // The server restarted since the page last refreshed (it skips refreshes while you type).
    // It refused before doing anything, so fetch the new token and send the same request once more.
    if (body !== undefined && !retried) {
      const fresh = await api('api/state').catch(() => null);
      if (fresh && fresh.csrf) { state = fresh; return api(path, body, true); }
    }
    await load();
    throw new Error('Nicht gesendet: Die Verbindung wurde gerade erneuert. Bitte noch einmal senden.');
  }
  if (!res.ok) throw new Error(data.error || `Fehler ${res.status}`);
  return data;
}

function showLogin() { $('login').hidden = false; $('main').hidden = true; }

async function load() {
  try {
    state = await api('api/state');
  } catch (e) { if (!$('login').hidden) return; $('summary').textContent = e.message; return; }
  $('login').hidden = true; $('main').hidden = false;
  render();
  setupPush();
}

function isOpen(c) { return c.needs_owner && !c.dismissed && !(c.sent && ['saved', 'unknown', 'closed', 'sending'].includes(c.sent.result)); }
// Search (cardfilter.js): every word must appear in question, customer, case (C123), chat, project or answer.
function inView(c) { return inTab(c) && (!query.trim() || matchesSearch(inboxSearchText(c), query)); }
function inTab(c) {
  if (c.kind === 'Project') return false;
  if (c.type === 'sms_wait') {  // information only: never counted, never pushed
    if (view === 'hidden') return c.dismissed;
    return !c.dismissed && (view === 'done' ? c.status === 'Done' : c.status !== 'Done');
  }
  if (view === 'hidden') return c.dismissed;
  if (view === 'done') return !c.dismissed && !isOpen(c);
  return isOpen(c);
}

function render() {
  const cards = state.cards;
  const support = cards.filter(c => c.type === 'phantasia');
  const claude = cards.filter(c => c.type === 'claude');
  const alarms = cards.filter(c => c.type === 'alarm');
  const todos = cards.filter(c => c.type === 'todo');
  const openSupport = support.filter(isOpen).length, openClaude = claude.filter(isOpen).length;
  const openAlarms = alarms.filter(isOpen).length, openTodos = todos.filter(isOpen).length;
  $('summary').textContent = [
    openAlarms ? `${openAlarms} Störung${openAlarms === 1 ? '' : 'en'}` : null,
    `${openSupport} Support-Entscheidung${openSupport === 1 ? '' : 'en'}`,
    openTodos ? `${openTodos} To-do${openTodos === 1 ? '' : 's'}` : null,
    `${openClaude} Claude-Frage${openClaude === 1 ? '' : 'n'} offen`].filter(Boolean).join(' · ');
  const total = openAlarms + openSupport + openTodos + openClaude;
  document.title = (total ? `(${total}) ` : '') + 'Posteingang';
  const f = state.feeder;
  const banner = $('feeder');
  if (!f) { banner.hidden = false; banner.textContent = 'Der Feeder hat noch nichts geschrieben.'; }
  else if (f.errors && f.errors.length) { banner.hidden = false; banner.textContent = 'Achtung: ' + f.errors.join(' · '); }
  else if (Date.now() - Date.parse(f.at) > 10 * 60 * 1000) { banner.hidden = false; banner.textContent = `Letzte Aktualisierung ${ago(f.at)}. Der Feeder läuft vielleicht nicht.`; }
  else banner.hidden = true;

  const main = $('main');
  const active = document.activeElement;
  const typing = active && active.dataset && active.dataset.draft
    ? {key: active.dataset.draft, start: active.selectionStart, end: active.selectionEnd} : null;
  main.replaceChildren();
  const byAge = (a, b) => Date.parse(a.asked_at) - Date.parse(b.asked_at);
  const al = alarms.filter(inView).sort(byAge);
  if (al.length) main.append(h('h2', {}, 'Störungen im Support'), ...al.map(alarmCard));
  const s = support.filter(inView).sort(byAge);
  if (s.length) main.append(h('h2', {}, 'NEBULITE Support'), ...s.map(supportCard));
  const td = todos.filter(inView).sort(byAge);
  if (td.length) main.append(h('h2', {}, 'Zu erledigen'), ...td.map(todoCard));
  const sw = cards.filter(c => c.type === 'sms_wait').filter(inView).sort(byAge);
  if (sw.length) main.append(h('h2', {}, 'Wartet auf SMS'), ...sw.map(smsCard));
  const byChat = new Map();
  for (const c of claude.filter(inView)) {
    if (!byChat.has(c.chat)) byChat.set(c.chat, []);
    byChat.get(c.chat).push(c);
  }
  const parents = new Map(cards.filter(c => c.type === 'claude-chat').map(c => [c.chat, c]));
  const chats = [...byChat.entries()].sort((a, b) => Math.max(...b[1].map(c => Date.parse(c.asked_at))) - Math.max(...a[1].map(c => Date.parse(c.asked_at))));
  if (chats.length) main.append(h('h2', {}, 'Claude-Chats'), ...chats.map(([chat, list]) => chatGroup(parents.get(chat), list)));
  if (!al.length && !s.length && !td.length && !sw.length && !chats.length) main.append(h('p', {class: 'empty'}, query.trim() ? `Keine Treffer für „${query.trim()}“.` : view === 'open' ? 'Nichts offen. 🎉' : 'Hier ist nichts.'));
  if (typing) {
    const field = main.querySelector(`[data-draft="${CSS.escape(typing.key)}"]`);
    if (field) { field.focus(); field.setSelectionRange(typing.start, typing.end); }
  } else focusHash();
}

function cardShell(c, ...body) {
  return h('article', {class: 'card' + (c.urgency === 'urgent' ? ' urgent' : c.urgency === 'critical' ? ' critical' : '') + (isOpen(c) ? '' : ' closed'), id: 'card-' + c.id}, ...body);
}

function result(c) {
  if (!c.sent) return null;
  return h('p', {class: 'result ' + (c.sent.result === 'saved' ? 'ok' : c.sent.result === 'failed' ? 'error' : 'warn')},
    `${c.sent.answer} — ${c.sent.message || 'wird gesendet …'}`);
}

function supportCard(c) {
  const options = (c.options || []).map((o, i) => {
    const key = c.id + ':' + i;
    const label = (armed === key ? 'Senden: ' : '') + `${i + 1}) ${o}` + (i === c.recommended ? ' ★' : '');
    return h('button', {type: 'button', class: 'option' + (i === c.recommended ? ' rec' : '') + (armed === key ? ' armed' : ''),
      disabled: !isOpen(c) || busy.has(c.id), onclick: () => choose(c, i, key)}, label);
  });
  const text = h('textarea', {rows: 3, maxlength: 2000, placeholder: 'Eigene Anweisung an Phantasia …', 'data-draft': c.id});
  text.value = drafts.get(c.id) || '';
  text.addEventListener('input', () => { if (text.value) drafts.set(c.id, text.value); else drafts.delete(c.id); });
  const own = keepOpen(h('details', {class: 'own'}, h('summary', {}, 'Eigene Anweisung'), text,
    h('button', {type: 'button', disabled: !isOpen(c) || busy.has(c.id), onclick: () => send(c, {text: text.value})}, 'Anweisung senden')),
    'own:' + c.id, drafts.has(c.id));
  return cardShell(c,
    h('div', {class: 'meta'}, h('strong', {}, `C${c.case}`), ` · ${c.customer || ''}`, h('span', {class: 'muted'}, ` · ${ago(c.asked_at)}`)),
    h('p', {class: 'question'}, c.question || c.title),
    isOpen(c) ? h('div', {class: 'options'}, options) : null,
    isOpen(c) ? own : null,
    result(c),
    c.previous_answer ? h('p', {class: 'result muted'}, `Deine Antwort davor: ${c.previous_answer}`) : null,
    c.answered_at && !c.sent ? h('p', {class: 'result ok'}, `Entschieden ${ago(c.answered_at)}.`) : null,
    h('div', {class: 'links'},
      c.case_url ? h('a', {href: c.case_url, target: '_blank', rel: 'noreferrer'}, 'Fall in Chatwoot') : null,
      c.page_url ? h('a', {href: c.page_url, target: '_blank', rel: 'noreferrer'}, 'Entscheidungsseite') : null,
      dismissButton(c)));
}

function alarmCard(c) {
  return cardShell(c,
    h('div', {class: 'meta'}, h('strong', {}, 'Störung'), h('span', {class: 'muted'}, ` · seit ${ago(c.asked_at)}`)),
    h('p', {class: 'question'}, c.title),
    h('p', {class: 'muted'}, isOpen(c) ? c.outcome : `Behoben ${ago(c.answered_at)}.`),
    h('div', {class: 'links'}, dismissButton(c)));
}

function todoCard(c) {
  return cardShell(c,
    h('div', {class: 'meta'}, h('strong', {}, `C${c.case}`), ` · ${c.customer || ''}`,
      c.todo_kind ? h('span', {class: 'chip'}, c.todo_kind) : null, h('span', {class: 'muted'}, ` · ${ago(c.asked_at)}`)),
    h('p', {class: 'question'}, c.title),
    c.answer ? h('p', {class: 'result ok'}, `Entschieden: ${c.answer}`) : null,
    !isOpen(c) && c.answered_at ? h('p', {class: 'result ok'}, `Erledigt ${ago(c.answered_at)}.`) : null,
    h('div', {class: 'links'},
      c.case_url ? h('a', {href: c.case_url, target: '_blank', rel: 'noreferrer'}, 'Fall in Chatwoot') : null,
      dismissButton(c)));
}

function smsCard(c) {
  return h('article', {class: 'card info', id: 'card-' + c.id},
    h('div', {class: 'meta'}, h('strong', {}, `C${c.case}`), ` · ${c.customer || ''}`, h('span', {class: 'muted'}, ` · ${ago(c.asked_at)}`)),
    h('p', {class: 'question'}, c.title),
    c.outcome && c.outcome !== c.title ? h('details', {class: 'recap'}, h('summary', {}, 'An SMS gemeldet'), h('p', {}, c.outcome)) : null,
    h('p', {class: 'muted'}, c.status === 'Done' ? `Von SMS bestätigt ${ago(c.answered_at)}.` : 'Wartet auf die Bestätigung von SMS.'),
    h('div', {class: 'links'},
      c.case_url ? h('a', {href: c.case_url, target: '_blank', rel: 'noreferrer'}, 'Fall in Chatwoot') : null,
      dismissButton(c)));
}

function chatGroup(parent, list) {
  const first = list[0];
  return h('section', {class: 'chat'},
    h('div', {class: 'chat-head'},
      h('h3', {}, first.chat_title || first.project),
      h('span', {class: 'muted'}, `${first.project} · ${ago(parent ? parent.last_activity : first.asked_at)}`)),
    parent && parent.outcome ? keepOpen(h('details', {class: 'recap'}, h('summary', {}, 'Letzter Stand'), h('p', {}, parent.outcome)), 'recap:' + first.chat) : null,
    ...list.sort((a, b) => Date.parse(b.asked_at) - Date.parse(a.asked_at)).map(claudeCard));
}

function claudeCard(c) {
  // A chat that waits through the Cuntrol Stop hook takes the answer here and wakes up with it.
  const answerable = isOpen(c) && c.answerable;
  const options = answerable ? (c.options || []).map((o, i) => {
    const key = c.id + ':' + i;
    return h('button', {type: 'button', class: 'option' + (armed === key ? ' armed' : ''), disabled: busy.has(c.id),
      onclick: () => choose(c, i, key)}, (armed === key ? 'Senden: ' : '') + o);
  }) : [];
  let own = null;
  if (answerable) {
    const text = h('textarea', {rows: 3, maxlength: 4000, placeholder: 'Deine Antwort an den Chat …', 'data-draft': c.id});
    text.value = drafts.get(c.id) || '';
    text.addEventListener('input', () => { if (text.value) drafts.set(c.id, text.value); else drafts.delete(c.id); });
    own = h('div', {class: 'own'}, text,
      h('button', {type: 'button', class: 'primary', disabled: busy.has(c.id), onclick: () => send(c, {text: text.value})}, 'Antwort senden'));
  }
  return cardShell(c,
    h('p', {class: 'question'}, c.title),
    h('div', {class: 'meta muted'}, `gefragt ${ago(c.asked_at)}`),
    options.length ? h('div', {class: 'options'}, options)
      : (c.options || []).length ? h('div', {class: 'chips'}, c.options.map(o => h('span', {class: 'chip'}, o))) : null,
    own,
    answerable ? h('p', {class: 'muted'}, 'Geht an den Chat auf srv0: Wartet er, wacht er damit auf; arbeitet er gerade, bekommt er sie danach; ist er beendet, läuft er damit weiter.') : null,
    isOpen(c) && c.answer_note ? h('p', {class: 'muted'}, c.answer_note) : null,
    result(c),
    !isOpen(c) && c.answer && !c.sent ? h('p', {class: 'result ok'}, `Antwort: ${c.answer}`) : null,
    h('div', {class: 'links'},
      h('button', {type: 'button', class: answerable ? '' : 'primary', disabled: busy.has(c.id), onclick: () => openChat(c)}, 'Auf srv0 öffnen'),
      dismissButton(c)));
}

function keepOpen(details, key, force = false) {
  details.open = force || opened.has(key);
  details.addEventListener('toggle', () => { if (details.open) opened.add(key); else opened.delete(key); });
  return details;
}

function dismissButton(c) {
  return h('button', {type: 'button', class: 'quiet', onclick: () => dismiss(c)}, c.dismissed ? 'Wieder anzeigen' : 'Ausblenden');
}

function choose(c, i, key) {
  if (armed !== key) { armed = key; render(); setTimeout(() => { if (armed === key) { armed = null; render(); } }, 5000); return; }
  armed = null;
  send(c, {option: i});
}

async function send(c, answer) {
  if (answer.text !== undefined && !answer.text.trim()) return toast(c.type === 'claude' ? 'Bitte zuerst eine Antwort schreiben.' : 'Bitte zuerst eine Anweisung schreiben.');
  busy.add(c.id); render();
  try {
    const r = await api('api/answer', {id: c.id, instance: c.instance_key, ...answer});
    if (r.result === 'saved' || r.result === 'unknown' || r.result === 'closed') drafts.delete(c.id);
    toast(r.message);
  } catch (e) { toast(e.message); }
  busy.delete(c.id);
  await load();
}

async function openChat(c) {
  busy.add(c.id); render();
  try { toast((await api('api/open', {id: c.id})).message); } catch (e) { toast(e.message); }
  busy.delete(c.id); render();
}

async function dismiss(c) {
  try { await api('api/dismiss', {id: c.id, instance: c.instance_key, undo: c.dismissed}); } catch (e) { toast(e.message); }
  await load();
}

function focusHash() {
  const id = decodeURIComponent(location.hash.slice(1));
  if (!id) return;
  const el = document.getElementById('card-' + id);
  if (el) { el.scrollIntoView({block: 'center'}); el.classList.add('focus'); setTimeout(() => el.classList.remove('focus'), 2500); }
}

// ---------------------------------------------------------------- push

function b64ToBytes(b64) {
  const s = atob((b64 + '='.repeat((4 - b64.length % 4) % 4)).replace(/-/g, '+').replace(/_/g, '/'));
  return Uint8Array.from(s, ch => ch.charCodeAt(0));
}

async function registration() {
  return navigator.serviceWorker.register('sw.js', {scope: './'});
}

async function setupPush() {
  const box = $('push');
  if (!state.push.available || !('serviceWorker' in navigator) || !('PushManager' in window) || !window.isSecureContext) { box.hidden = true; return; }
  box.hidden = false;
  const reg = await registration();
  const sub = await reg.pushManager.getSubscription();
  $('push-toggle').textContent = sub ? 'Benachrichtigungen aus' : 'Benachrichtigungen aktivieren';
  $('push-test').hidden = !sub;
  if (sub) api('api/push/subscribe', {subscription: sub.toJSON()}).catch(() => {});
}

async function togglePush() {
  try {
    const reg = await registration();
    const existing = await reg.pushManager.getSubscription();
    if (existing) {
      await api('api/push/unsubscribe', {endpoint: existing.endpoint});
      await existing.unsubscribe();
      toast('Benachrichtigungen auf diesem Gerät sind aus.');
    } else {
      if (await Notification.requestPermission() !== 'granted') return toast('Benachrichtigungen sind im Browser nicht erlaubt.');
      const sub = await reg.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: b64ToBytes(state.push.key)});
      await api('api/push/subscribe', {subscription: sub.toJSON()});
      toast('Benachrichtigungen sind an. Neue Fragen kommen ab jetzt.');
    }
  } catch (e) { toast('Push: ' + e.message); }
  setupPush();
}

// ---------------------------------------------------------------- wiring

document.addEventListener('DOMContentLoaded', () => {
  for (const b of document.querySelectorAll('.tabs button')) b.addEventListener('click', () => {
    view = b.dataset.view;
    for (const o of document.querySelectorAll('.tabs button')) o.setAttribute('aria-pressed', String(o === b));
    if (state) render();
  });
  $('search').addEventListener('input', () => { query = $('search').value; render(); });
  $('push-toggle').addEventListener('click', togglePush);
  $('push-test').addEventListener('click', async () => { try { toast((await api('api/push/test', {})).message); } catch (e) { toast(e.message); } });
  $('login-form').addEventListener('submit', async ev => {
    ev.preventDefault();
    try { await api('api/session', {token: $('login-token').value}); $('login-error').hidden = true; await load(); }
    catch (e) { $('login-error').textContent = e.message; $('login-error').hidden = false; }
  });
  if ('serviceWorker' in navigator) navigator.serviceWorker.addEventListener('message', ev => {
    if (ev.data && ev.data.type === 'open') { location.hash = new URL(ev.data.url).hash; load(); }
  });
  window.addEventListener('hashchange', focusHash);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) load(); });
  // Never redraw under the cursor: skip the refresh while a field has focus.
  const editing = () => { const a = document.activeElement; return a && (a.tagName === 'TEXTAREA' || a.tagName === 'INPUT'); };
  setInterval(() => { if (!document.hidden && !busy.size && !armed && !editing()) load(); }, 20000);
  load();
});
