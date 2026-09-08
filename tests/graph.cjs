const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const ctx={};vm.createContext(ctx);vm.runInContext(fs.readFileSync('worksignal/web/graph.js','utf8'),ctx);
const cards=[
 {id:'master:a',kind:'Project',project:'A',title:'A master',thread_id:'shared'},
 {id:'task:a',project:'A',title:'A task',thread_id:'shared',depends_on:['task:b','task:b','missing']},
 {id:'task:b',project:'B',title:'B task',thread_id:'shared'},
 {id:'task:c',project:'C',title:'Unrelated',thread_id:'shared'}
];const m=ctx.graphModel(cards);
assert.equal(m.nodes.filter(n=>n.project==='A').length,2);
assert.equal(m.nodes.find(n=>n.id==='project:A').card.id,'master:a');
assert.equal(m.edges.filter(e=>e.kind==='dependency').length,1);
assert.equal(m.edges.find(e=>e.kind==='dependency').a,'card:task:b');
assert.equal(m.edges.find(e=>e.kind==='dependency').b,'card:task:a');
assert.equal(m.edges.filter(e=>e.kind==='owner').length,0);
assert.equal(m.edges.filter(e=>e.kind==='dependency'&&(e.a==='card:task:c'||e.b==='card:task:c')).length,0);
assert.equal(ctx.dependencyGroups(cards).find(g=>g.some(c=>c.id==='task:a')).length,2);
const cycle=[{id:'a',depends_on:['b']},{id:'b',depends_on:['a']}];assert.equal(ctx.dependencyGroups(cycle).length,1);
assert.equal(ctx.graphModel(cards.filter(c=>c.id!=='task:b')).edges.filter(e=>e.kind==='dependency').length,0);
console.log('Graph: merged master, explicit directed and deduplicated dependencies, no shared-owner links, cycles, hidden target isolation passed');
