const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const ctx={};vm.createContext(ctx);vm.runInContext(fs.readFileSync('cuntrol/web/graph.js','utf8'),ctx);
const cards=[
 {id:'master:a',kind:'Project',project:'A',title:'A master',thread_id:'shared',visibility:'team'},
 {id:'task:a',project:'A',title:'A task',thread_id:'shared',parent_id:'master:a',visibility:'team',depends_on:['task:b','task:b','missing']},
 {id:'task:b',project:'B',title:'B task',thread_id:'shared'},
 {id:'task:c',project:'C',title:'Unrelated',thread_id:'shared'}
];const m=ctx.graphModel(cards);
assert.equal(m.nodes.filter(n=>n.project==='A').length,2);
assert.equal(m.nodes.find(n=>n.id==='project:A').card.id,'master:a');
assert.equal(m.edges.filter(e=>e.kind==='dependency').length,1);
assert.equal(m.edges.find(e=>e.kind==='dependency').a,'card:task:b');
assert.equal(m.edges.find(e=>e.kind==='dependency').b,'card:task:a');
assert.equal(m.edges.filter(e=>e.kind==='owner').length,0);
assert.equal(m.edges.filter(e=>e.kind==='parent').length,1);
assert.deepEqual({...m.edges.find(e=>e.kind==='parent')},{a:'project:A',b:'card:task:a',kind:'parent'});
assert.equal(m.edges.filter(e=>e.kind==='dependency'&&(e.a==='card:task:c'||e.b==='card:task:c')).length,0);
assert.equal(ctx.dependencyGroups(cards).find(g=>g.some(c=>c.id==='task:a')).length,2);
const cycle=[{id:'a',depends_on:['b']},{id:'b',depends_on:['a']}];assert.equal(ctx.dependencyGroups(cycle).length,1);
assert.equal(ctx.graphModel(cards.filter(c=>c.id!=='task:b')).edges.filter(e=>e.kind==='dependency').length,0);
assert.equal(ctx.graphModel(cards.map(c=>c.id==='task:a'?{...c,visibility:'private'}:c)).edges.filter(e=>e.kind==='parent').length,0);
assert.equal(ctx.graphModel(cards.map(c=>c.id==='task:a'?{...c,parent_id:'task:b'}:c)).edges.filter(e=>e.kind==='parent').length,0);
const chained=ctx.graphModel([{id:'step:first',project:'Chain',title:'First'},{id:'step:next',project:'Chain',title:'Next',depends_on:['step:first']}]);
assert.deepEqual({...chained.edges.find(e=>e.kind==='dependency')},{a:'card:step:first',b:'card:step:next',kind:'dependency'});
assert.equal(chained.edges.some(e=>e.kind==='project'&&e.b==='card:step:next'),false,'A dependent task keeps a second line from the project');
assert.equal(chained.edges.some(e=>e.kind==='project'&&e.b==='card:step:first'),true,'The dependency origin lost its project membership');

// Fit a circle independently of node weights: an unequal angular layout has no centroid at its center.
function circumcircle(points){
 let triple=null,area=0;
 for(let i=0;i<points.length;i++)for(let j=i+1;j<points.length;j++)for(let k=j+1;k<points.length;k++){
  const [a,b,c]=[points[i],points[j],points[k]],cross=Math.abs((b.x-a.x)*(c.y-a.y)-(b.y-a.y)*(c.x-a.x));
  if(cross>area){area=cross;triple=[a,b,c];}
 }
 assert.ok(triple&&area>1e-6,'Project hubs must not collapse onto one point or line');
 const [a,b,c]=triple,d=2*(a.x*(b.y-c.y)+b.x*(c.y-a.y)+c.x*(a.y-b.y));
 const aa=a.x*a.x+a.y*a.y,bb=b.x*b.x+b.y*b.y,cc=c.x*c.x+c.y*c.y;
 const center={x:(aa*(b.y-c.y)+bb*(c.y-a.y)+cc*(a.y-b.y))/d,y:(aa*(c.x-b.x)+bb*(a.x-c.x)+cc*(b.x-a.x))/d};
 return {...center,radius:Math.hypot(a.x-center.x,a.y-center.y)};
}
function layoutFixture(counts){
 const items=[];
 counts.forEach((count,p)=>{
  items.push({id:`hub:${p}`,kind:'Project',project:`Weighted ${p}`,title:`Project ${p}`,status:'In Progress',unread:false});
  for(let i=0;i<count;i++)items.push({id:`child:${p}:${i}`,kind:'Execution',project:`Weighted ${p}`,title:`Task ${i}`,status:i%3?'To-Do':'BLOCKER',unread:false});
 });
 return items;
}
function measuredLayout(items,width=1200,height=740){
 const model=ctx.graphModel(items);
 for(const node of model.nodes){
  const i=Number(node.id.split(':').at(-1))||0;
  node.r=node.kind==='project'?13:6;
  node.box=node.kind==='project'?{x:-58,y:-22,width:116,height:50}:{x:-19,y:-19,width:180+(i%3)*20,height:44+(i%2)*14};
 }
 ctx.layoutGraphNodes(model.nodes,width,height);
 return model.nodes;
}
const positions=nodes=>nodes.map(n=>({id:n.id,x:n.x,y:n.y})).sort((a,b)=>a.id.localeCompare(b.id));
function assertMeasuredLayout(nodes,context){
 for(const node of nodes)assert.ok(Number.isFinite(node.x)&&Number.isFinite(node.y),`${context}: ${node.id} has no finite placement`);
 const hubs=nodes.filter(n=>n.kind==='project'),circle=circumcircle(hubs);
 for(const hub of hubs)assert.ok(Math.abs(Math.hypot(hub.x-circle.x,hub.y-circle.y)-circle.radius)<Math.max(1,circle.radius)*1e-6,`${context}: ${hub.id} is not on the common circle`);
 const angles=hubs.map(h=>Math.atan2(h.y-circle.y,h.x-circle.x)).sort((a,b)=>a-b);
 const gaps=angles.map((a,i)=>angles[(i+1)%angles.length]+(i===angles.length-1?Math.PI*2:0)-a);
 assert.ok(Math.max(...gaps)-Math.min(...gaps)>.01,`${context}: unequal groups still have forced equal angular gaps`);
 let sectors=0;const groupBoxes=[];
 const corners=node=>[[node.box.x,node.box.y],[node.box.x+node.box.width,node.box.y],[node.box.x,node.box.y+node.box.height],[node.box.x+node.box.width,node.box.y+node.box.height]].map(([x,y])=>({x:node.x+x,y:node.y+y}));
 for(const hub of hubs){
  const layout=hub.layout,members=nodes.filter(n=>n.project===hub.project),children=members.filter(n=>n!==hub);
  assert.ok(layout&&layout.sectorEnd>layout.sectorStart,`${context}: ${hub.id} lacks a positive sector`);
  assert.equal(layout.childCount,children.length,`${context}: child count differs from group membership`);
  assert.ok(layout.angle>layout.sectorStart&&layout.angle<layout.sectorEnd,`${context}: hub lies outside its sector`);
  assert.ok(Math.abs(layout.radius-circle.radius)<Math.max(1,circle.radius)*1e-6,`${context}: metadata differs from actual circle`);
  sectors+=layout.sectorEnd-layout.sectorStart;
  const points=members.flatMap(corners);groupBoxes.push({id:hub.id,left:Math.min(...points.map(p=>p.x)),top:Math.min(...points.map(p=>p.y)),right:Math.max(...points.map(p=>p.x)),bottom:Math.max(...points.map(p=>p.y))});
  const right=hub.x>=circle.x,hubEdge=right?Math.max(...corners(hub).map(p=>p.x)):Math.min(...corners(hub).map(p=>p.x));
  for(const child of children){const edge=right?Math.min(...corners(child).map(p=>p.x)):Math.max(...corners(child).map(p=>p.x));assert.ok(right?edge>=hubEdge-1e-6:edge<=hubEdge+1e-6,`${context}: ${child.id} does not stay behind its hub on the assigned half-circle`);}
 }
 for(let i=0;i<groupBoxes.length;i++)for(let j=i+1;j<groupBoxes.length;j++){
  const a=groupBoxes[i],b=groupBoxes[j],x=Math.min(a.right,b.right)-Math.max(a.left,b.left),y=Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top);
  assert.ok(x<=1e-6||y<=1e-6,`${context}: project hulls ${a.id} and ${b.id} overlap`);
 }
 assert.ok(Math.abs(sectors-Math.PI*2)<1e-6,`${context}: project sectors do not partition a full circle`);
 const ordered=hubs.map(h=>h.layout).sort((a,b)=>a.sectorStart-b.sectorStart);
 for(let i=1;i<ordered.length;i++)assert.ok(Math.abs(ordered[i].sectorStart-ordered[i-1].sectorEnd)<1e-6,`${context}: adjacent project sectors overlap or leave a gap`);
 for(let i=0;i<nodes.length;i++)for(let j=i+1;j<nodes.length;j++){
  const a=nodes[i],b=nodes[j],x=Math.min(a.x+a.box.x+a.box.width,b.x+b.box.x+b.box.width)-Math.max(a.x+a.box.x,b.x+b.box.x),y=Math.min(a.y+a.box.y+a.box.height,b.y+b.box.y+b.box.height)-Math.max(a.y+a.box.y,b.y+b.box.y);
  assert.ok(x<=1e-6||y<=1e-6,`${context}: ${a.id} overlaps ${b.id}`);
 }
}
for(const counts of [[0,1,3,8,18],[0,1,2,3,40]]){
 const items=layoutFixture(counts),nodes=measuredLayout(items),context=counts.join('/');
 assert.equal(nodes.length,counts.reduce((a,b)=>a+b,0)+counts.length);
 assertMeasuredLayout(nodes,context);
 assert.deepEqual(positions(measuredLayout([...items].reverse())),positions(nodes),`${context}: input order changes placement`);
 const statuses=items.map((c,i)=>({...c,unread:!c.unread,status:i%2?'In Progress':'Waiting'}));
 assert.deepEqual(positions(measuredLayout(statuses)),positions(nodes),`${context}: status or unread changes placement`);
}
// Filtered scopes with zero, one or two projects need no three-point circle fit.
assert.equal(measuredLayout([]).length,0);
for(const counts of [[0],[8],[0,1],[1,40]]){
 const nodes=measuredLayout(layoutFixture(counts));
 for(const node of nodes)assert.ok(Number.isFinite(node.x)&&Number.isFinite(node.y),'Sparse layout must remain finite');
 const hubs=nodes.filter(n=>n.kind==='project');
 for(const hub of hubs)assert.ok(Math.abs(Math.hypot(hub.x,hub.y)-hub.layout.radius)<1e-6,'Sparse hubs remain on their declared circle');
 if(counts.length===1){assert.equal(hubs[0].x,0);assert.equal(hubs[0].y,0);}
 for(let i=0;i<nodes.length;i++)for(let j=i+1;j<nodes.length;j++){
  const a=nodes[i],b=nodes[j];
  assert.ok(Math.min(a.x+a.box.x+a.box.width,b.x+b.box.x+b.box.width)<=Math.max(a.x+a.box.x,b.x+b.box.x)||Math.min(a.y+a.box.y+a.box.height,b.y+b.box.y+b.box.height)<=Math.max(a.y+a.box.y,b.y+b.box.y),'Sparse node boxes remain separate');
 }
}
console.log('Graph: explicit dependencies, merged masters, weighted circles, no overlaps and deterministic shuffled/status layouts passed');
