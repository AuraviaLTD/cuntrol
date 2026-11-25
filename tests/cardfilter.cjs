// Search and priority rules of the web cockpit and the inbox page (cuntrol/web/cardfilter.js).
// Run: node tests/cardfilter.cjs. The same rules: cuntrol/priority.py, android core/Search.kt.
const assert = require('node:assert/strict');
const f = require('../cuntrol/web/cardfilter.js');

// Old urgency values map onto three levels; the cockpit's priority (hand-set) wins.
assert.deepEqual(['critical', 'urgent', 'normal', undefined, 'low', 'bogus'].map(u => f.sourcePriority({urgency: u})),
  ['urgent', 'urgent', 'normal', 'normal', 'low', 'normal']);
assert.equal(f.cardPriority({urgency: 'critical', priority: 'low'}), 'low');
assert.equal(f.cardPriority({urgency: 'critical', priority: 'nonsense'}), 'urgent');
assert.equal(f.cardPriority({}), 'normal');
assert.equal(f.priorityLabels.low, 'Egal');

const cards = [
  {id: 'gmail:pascal-refund', title: 'Rückerstattung für Pascal prüfen', project: 'NEBULITE', source: 'Private Mailtriage und Assistenz',
    outcome: 'Kunde wartet', next: 'Stripe öffnen', mail_subject: 'Refund request', urgency: 'urgent'},
  {id: 'notify-helio-1', title: 'Migration ok?', project: 'helio-web', source: 'Meldungen an Veit', next: 'Im Chat antworten',
    attachments: [{type: 'metrics', title: 'Kennzahlen', items: [{label: 'Straße', value: '12'}]}]},
  {id: 'paperclip-attention-x', title: 'Connect OpenAI', project: 'Infrastructure', urgency: 'low'},
];
const find = (q, list = cards) => list.filter(c => f.matchesSearch(f.cockpitSearchText(c), q)).map(c => c.id);

// Every word must appear, in any order; case, accents and ß do not matter.
assert.deepEqual(find('ruckerstattung PASCAL'), ['gmail:pascal-refund']);
assert.deepEqual(find('pascal paypal'), []);
assert.deepEqual(find('strasse'), ['notify-helio-1'], 'attachment text and ß → ss');
// Source, id prefix and mail fields are searchable.
assert.deepEqual(find('mailtriage'), ['gmail:pascal-refund']);
assert.deepEqual(find('meldungen an veit'), ['notify-helio-1']);
assert.deepEqual(find('paperclip'), ['paperclip-attention-x']);
assert.deepEqual(find('refund request'), ['gmail:pascal-refund']);
// The priority's name finds its cards.
assert.deepEqual(find('egal'), ['paperclip-attention-x']);
assert.deepEqual(find('  '), cards.map(c => c.id), 'an empty query keeps everything');

// Priority filter and the "Für mich" fold.
assert.deepEqual(f.filterPriority(cards, 'low').map(c => c.id), ['paperclip-attention-x']);
assert.deepEqual(f.filterPriority(cards, 'all').length, 3);
const {main, low} = f.splitLowPriority(cards);
assert.deepEqual(main.map(c => c.id), ['gmail:pascal-refund', 'notify-helio-1']);
assert.deepEqual(low.map(c => c.id), ['paperclip-attention-x']);

// Inbox page: case number, customer, chat and type.
const inbox = [
  {id: 'phantasia:7:q1', type: 'phantasia', case: 7, customer: 'Kim', question: 'Rabatt geben?', options: ['Ja', 'Nein']},
  {id: 'claude:local_x:toolu_1', type: 'claude', title: 'Soll ich deployen?', project: 'helio', chat_title: 'HELIO Deploy'},
];
const inboxFind = q => inbox.filter(c => f.matchesSearch(f.inboxSearchText(c), q)).map(c => c.id);
assert.deepEqual(inboxFind('c7'), ['phantasia:7:q1']);
assert.deepEqual(inboxFind('kim rabatt'), ['phantasia:7:q1']);
assert.deepEqual(inboxFind('nebulite support'), ['phantasia:7:q1']);
assert.deepEqual(inboxFind('helio deploy'), ['claude:local_x:toolu_1']);
console.log('cardfilter ok');
