'use strict';
// Search and priority for card lists, shared by the cockpit (app.js) and the
// inbox page (inbox/app.js). Pure functions without DOM, so tests/cardfilter.cjs
// runs them in node. Keep in step with cuntrol/priority.py and the Android ports
// (core/Search.kt, core/Attention.kt).

// Three levels. A source's urgency maps onto them: critical and urgent are
// "Dringend", low is "Egal", anything else "Normal". The cockpit sends the
// result as `priority` (the owner's hand-set value wins); older data has only
// `urgency`.
const PRIORITY_LEVELS=['urgent','normal','low'];
const priorityLabels={urgent:'Dringend',normal:'Normal',low:'Egal'};
function sourcePriority(c){const u=c?.urgency;return u==='urgent'||u==='critical'?'urgent':u==='low'?'low':'normal';}
function cardPriority(c){return PRIORITY_LEVELS.includes(c?.priority)?c.priority:sourcePriority(c);}
function isLowPriority(c){return cardPriority(c)==='low';}
function filterPriority(cards,level){return PRIORITY_LEVELS.includes(level)?cards.filter(c=>cardPriority(c)===level):cards;}
// "Für mich" keeps low cards out of the way: they go into a folded group below.
function splitLowPriority(cards){const main=[],low=[];for(const c of cards)(isLowPriority(c)?low:main).push(c);return {main,low};}

// Case, accents and ß do not matter: "ruckerstattung" finds "Rückerstattung".
function searchNormalize(value){return String(value??'').toLocaleLowerCase('de').replace(/ß/g,'ss').normalize('NFD').replace(/[̀-ͯ]/g,'');}
function searchTerms(query){return searchNormalize(query).split(/\s+/).filter(Boolean);}
// Every word of the query must appear somewhere in the card's text, in any order.
function matchesSearch(text,query){
 const terms=Array.isArray(query)?query:searchTerms(query);if(!terms.length)return true;
 const haystack=searchNormalize((Array.isArray(text)?text:[text]).filter(v=>v!=null&&v!=='').join(' \u0000 '));
 return terms.every(term=>haystack.includes(term));
}
function attachmentSearchText(a){return [a?.title,a?.caption,...(a?.rows||[]).flat(),...(a?.items||[]).map(i=>[i?.label,i?.value,i?.detail].join(' '))].join(' ');}
// The id says where a card comes from (gmail:, paperclip-, notify-, task:);
// `source` names the feed ("Meldungen an Veit").
function cockpitSearchText(c){
 return [c.id,c.title,c.project,c.source,c.outcome,c.next,c.waiting_on,c.details,c.mail_subject,c.mail_from,c.mail_to,c.mail_preview,
  priorityLabels[cardPriority(c)],...(c.attachments||[]).map(attachmentSearchText)];
}
const inboxTypeLabels={phantasia:'NEBULITE Support',claude:'Claude',alarm:'Störung Support',todo:'To-do',sms_wait:'Wartet auf SMS','claude-chat':'Claude-Chat'};
function inboxSearchText(c){
 return [c.id,c.title,c.project,c.outcome,c.next,c.question,c.customer,c.chat_title,c.chat,Number.isInteger(c.case)?'C'+c.case:'',
  c.answer,c.todo_kind,inboxTypeLabels[c.type]||c.type,...(c.options||[])];
}
if(typeof module!=='undefined')module.exports={PRIORITY_LEVELS,priorityLabels,sourcePriority,cardPriority,isLowPriority,filterPriority,splitLowPriority,searchNormalize,searchTerms,matchesSearch,cockpitSearchText,inboxSearchText};
