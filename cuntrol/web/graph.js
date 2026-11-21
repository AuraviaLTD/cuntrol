'use strict';
const graphCameras=new Map(),surfacedBlockers=new Map();
let restoringDialogFocus=false;
// Project names are presentation, not card identity. Normalize only browser
// snapshots: source revisions, receipts, owners and visibility remain untouched.
const projectName=value=>String(value??'').normalize('NFKC').trim().replace(/\s+/g,' ');
const projectKey=value=>projectName(value).toLowerCase();
function graphVisibleCard(card){
 // Paperclip's human attention records are authoritative; an agent blocker or
 // an unanswered task is not by itself a question for a person.
 const paperclip=card.id?.startsWith('paperclip-')||card.paperclip_issue_id;
 return !paperclip||(card.needs_owner===true&&card.status!=='Done');
}
function canonicalProjectCards(cards){
 const publicCards=cards.filter(c=>c.visibility!=='private'),publicKeys=new Set(publicCards.map(c=>projectKey(c.project)));
 function aliasesFor(masters,knownMasters){
  const aliases=new Map(),masterKeys=new Set(knownMasters.map(c=>projectKey(c.project)));
  // Explicit project IDs resolve source slugs; prefixes and owners never do.
  for(const c of masters){
   if(!String(c.id).startsWith('project:'))continue;
   const alias=projectKey(c.id.slice('project:'.length)),key=projectKey(c.project);
   if(!alias||!key||alias===key||masterKeys.has(alias))continue;
   if(!aliases.has(alias))aliases.set(alias,new Set());aliases.get(alias).add(key);
  }
  return aliases;
 }
 const masters=cards.filter(c=>c.kind==='Project'),publicMasters=masters.filter(c=>c.visibility!=='private');
 const publicAliases=aliasesFor(publicMasters,publicMasters),privateAliases=aliasesFor(masters.filter(c=>c.visibility==='private'),masters);
 const identity=c=>{
  const key=projectKey(c.project);
  // Private metadata must never rename or regroup team cards, even in a combined snapshot.
  const targets=publicAliases.get(key)||(c.visibility==='private'&&!publicKeys.has(key)?privateAliases.get(key):null);
  return targets?.size===1?[...targets][0]:key;
 };
 const groups=new Map();
 for(const c of cards){const key=identity(c);if(!groups.has(key))groups.set(key,[]);groups.get(key).push(c);}
 const labels=new Map();
 for(const [key,items] of groups){
  // Prefer the project record's spelling; deterministic fallbacks keep labels
  // stable when input order or status changes. A private item cannot rename a team master.
  const ranked=[...items].sort((a,b)=>Number(a.visibility==='private')-Number(b.visibility==='private')||Number(b.kind==='Project')-Number(a.kind==='Project')||String(a.id).localeCompare(String(b.id)));
  labels.set(key,projectName(ranked[0].project));
 }
 return cards.map(c=>{const project=labels.get(identity(c));return project===c.project?c:{...c,project};});
}
// Only explicit parent/dependency metadata creates directed edges. An owner is
// neither project structure nor a dependency.
function graphModel(cards){
 const nodes=[],edges=[],aliases=new Map(),cardsById=new Map(cards.map(c=>[c.id,c]));
 // Spread busy projects around the circle, keeping placement stable across unread updates.
 const ranked=[...new Set(cards.map(c=>c.project))].sort((a,b)=>cards.filter(c=>c.project===b).length-cards.filter(c=>c.project===a).length||a.localeCompare(b));
 const projects=Array(ranked.length).fill(null);
 const slots=ranked.map((_,i)=>i).sort((a,b)=>Math.abs(Math.cos(b/ranked.length*Math.PI*2))-Math.abs(Math.cos(a/ranked.length*Math.PI*2))||a-b);
 ranked.forEach((project,i)=>{projects[slots[i]]=project;});
 for(const project of projects){
  const items=cards.filter(c=>c.project===project), masters=items.filter(c=>c.kind==='Project');
  const master=masters.length===1?masters[0]:null;
  const node={id:'project:'+project,project,label:project,kind:'project',card:master};
  nodes.push(node); if(master)aliases.set(master.id,node.id);
  for(const c of items){if(c===master)continue;const id='card:'+c.id;nodes.push({id,project,label:c.title,kind:'task',card:c});aliases.set(c.id,id);edges.push({a:node.id,b:id,kind:'project'});}
 }
 for(const c of cards)for(const id of Array.isArray(c.depends_on)?c.depends_on:[]){
  const a=aliases.get(id),b=aliases.get(c.id);
  if(a&&b&&a!==b&&!edges.some(e=>e.kind==='dependency'&&e.a===a&&e.b===b))edges.push({a,b,kind:'dependency'});
 }
 for(const c of cards){
  const parent=cardsById.get(c.parent_id),a=aliases.get(c.parent_id),b=aliases.get(c.id);
  // Parent links are explicit project structure. Missing/filtered parents,
  // cross-scope links and ordinary task-to-task relations stay invisible.
  if(!parent||parent.kind!=='Project'||parent.visibility!==c.visibility||parent.project!==c.project||!a||!b||a===b)continue;
  const membership=edges.find(e=>e.kind==='project'&&e.a===a&&e.b===b);
  if(membership)membership.kind='parent';
  else if(!edges.some(e=>e.kind==='parent'&&e.a===a&&e.b===b))edges.push({a,b,kind:'parent'});
 }
 // A task with an explicit predecessor is reached from that predecessor. Do
 // not also draw a second project-to-task line that visually invents another
 // origin. Explicit parent structure remains visible alongside dependencies.
 const dependencyTargets=new Set(edges.filter(e=>e.kind==='dependency').map(e=>e.b));
 return {nodes,edges:edges.filter(e=>e.kind!=='project'||!dependencyTargets.has(e.b))};
}
function dependencyGroups(cards){
 const byId=new Map(cards.map(c=>[c.id,c])),adj=new Map(cards.map(c=>[c.id,new Set()]));
 for(const c of cards)for(const id of Array.isArray(c.depends_on)?c.depends_on:[]){if(byId.has(id)){adj.get(c.id).add(id);adj.get(id).add(c.id);}}
 const seen=new Set(),groups=[];
 for(const c of cards){if(seen.has(c.id))continue;const group=[],queue=[c.id];seen.add(c.id);while(queue.length){const id=queue.shift();group.push(byId.get(id));for(const next of adj.get(id))if(!seen.has(next)){seen.add(next);queue.push(next);}}groups.push(group);}
 return groups;
}
function layoutGraphNodes(nodes,width,height){
 const tau=Math.PI*2,gap=12,projects=nodes.filter(n=>n.kind==='project');
 if(!projects.length)return;
 const groups=projects.map(hub=>({hub,tasks:nodes.filter(n=>n.kind==='task'&&n.project===hub.project).sort((a,b)=>a.id.localeCompare(b.id))}));
 const bounds=items=>({left:Math.min(...items.map(i=>i.x+i.box.x)),right:Math.max(...items.map(i=>i.x+i.box.x+i.box.width)),top:Math.min(...items.map(i=>i.y+i.box.y)),bottom:Math.max(...items.map(i=>i.y+i.box.y+i.box.height))});
 // A project is an indivisible subtree. Pack its upright labels locally before placing its hub.
 function subtree(group,maxColumns,left){
  const boxFor=n=>{const b=n.baseBox||n.box;return n.kind==='task'&&n.baseBox&&left?{...b,x:-b.x-b.width}:{...b};};
  const hubBox=boxFor(group.hub),items=[{node:group.hub,x:0,y:0,box:hubBox}],tasks=group.tasks;
  if(tasks.length){
   const boxes=tasks.map(boxFor),cellWidth=Math.max(...boxes.map(b=>b.width)),cellHeight=Math.max(...boxes.map(b=>b.height)),rows=Math.ceil(tasks.length/maxColumns);
   tasks.forEach((node,index)=>{
    const box=boxes[index],column=Math.floor(index/rows),row=index%rows,rowsHere=Math.min(rows,tasks.length-column*rows);
    const edge=left?hubBox.x-gap-column*(cellWidth+gap):hubBox.x+hubBox.width+gap+column*(cellWidth+gap);
    items.push({node,box,x:left?edge-box.x-box.width:edge-box.x,y:(row-(rowsHere-1)/2)*(cellHeight+gap)-box.y-box.height/2});
   });
  }
  return {group,items,left,bounds:bounds(items)};
 }
 let winner;
 // Compare a bounded number of compact fan depths against the actual viewport.
 // Weight on each half-circle is the measured height of whole subtrees, not a fixed angle per hub.
 for(let maxColumns=1;maxColumns<=Math.min(12,Math.max(1,...groups.map(g=>g.tasks.length)));maxColumns++){
  const ranked=groups.map(g=>subtree(g,maxColumns,false)).sort((a,b)=>(b.bounds.bottom-b.bounds.top)-(a.bounds.bottom-a.bounds.top)||a.group.hub.id.localeCompare(b.group.hub.id));
  const sides=[[],[]],heights=[0,0];
  for(const plan of ranked){const side=heights[0]<=heights[1]?0:1;sides[side].push(plan);heights[side]+=plan.bounds.bottom-plan.bounds.top+gap;}
  const plans=[];
  sides.forEach((side,index)=>{
   // Place the largest groups around the equator, small groups toward the circle's poles.
   const ordered=[];side.forEach((plan,i)=>i%2?ordered.push(plan):ordered.unshift(plan));
   let top=-(heights[index]-gap)/2;
   for(const original of ordered){const plan=index===0&&groups.length>1?subtree(original.group,maxColumns,true):original;plan.y=top-plan.bounds.top;top+=plan.bounds.bottom-plan.bounds.top+gap;plans.push(plan);}
  });
  // A central gutter keeps opposing project labels and their complete child groups apart.
  const gutter=Math.max(...plans.map(p=>Math.max(-p.items[0].box.x,p.items[0].box.x+p.items[0].box.width)))+gap;
  const radius=groups.length===1?0:Math.max(...plans.map(p=>Math.hypot(p.y,gutter)));
  for(const p of plans){if(groups.length===1)p.y=0;p.x=(p.left?-1:1)*Math.sqrt(Math.max(0,radius*radius-p.y*p.y));}
  const world=plans.flatMap(p=>p.items.map(i=>({...i,x:i.x+p.x,y:i.y+p.y}))),area=bounds(world);
  const score=Math.max((area.right-area.left)/Math.max(200,width-32),(area.bottom-area.top)/Math.max(180,height-100));
  if(!winner||score<winner.score-1e-8)winner={plans,radius,score};
 }
 const ordered=winner.plans.map(p=>({...p,angle:(Math.atan2(p.y,p.x)+tau)%tau})).sort((a,b)=>a.angle-b.angle);
 ordered.forEach((p,index)=>{
  const prev=ordered[(index+ordered.length-1)%ordered.length],next=ordered[(index+1)%ordered.length];
  const sectorStart=ordered.length===1?-Math.PI:(p.angle+prev.angle-(index===0?tau:0))/2;
  const sectorEnd=ordered.length===1?Math.PI:(p.angle+next.angle+(index===ordered.length-1?tau:0))/2;
  p.group.hub.layout={radius:winner.radius,angle:p.angle,sectorStart,sectorEnd,childCount:p.group.tasks.length};
  for(const item of p.items)Object.assign(item.node,{x:p.x+item.x,y:p.y+item.y,box:item.box,angle:p.angle,labelSide:p.left?'left':'right'});
 });
}
function mountGraph(container,cards,onOpen,onProject,cameraKey='default'){
 const NS='http://www.w3.org/2000/svg',svg=container.querySelector('svg'),layer=container.querySelector('.graph-layer');
 // Measure labels in CSS-pixel units from the start, before any camera transform.
 svg.setAttribute('viewBox',`0 0 ${svg.clientWidth||1000} ${svg.clientHeight||660}`);
 const {nodes,edges}=graphModel(cards),byId=new Map(nodes.map(n=>[n.id,n]));
 let zoom=graphCameras.get(cameraKey)?.zoom||1,pan=graphCameras.get(cameraKey)?.pan||{x:0,y:0},drag=null,focused=null;
 function element(name,attrs,parent){const el=document.createElementNS(NS,name);for(const[k,v]of Object.entries(attrs))el.setAttribute(k,v);parent.append(el);return el;}
 const defs=element('defs',{},svg),marker=element('marker',{id:'dependency-arrow',viewBox:'0 0 10 10',refX:9,refY:5,markerWidth:7,markerHeight:7,orient:'auto-start-reverse'},defs);element('path',{d:'M 0 0 L 10 5 L 0 10 z',fill:'context-stroke'},marker);
 const projects=nodes.filter(n=>n.kind==='project');
 // Reserve red for blocked/critical work, so the legend remains unambiguous.
 const projectHues=[255,175,210,135,285,195,235,155,270,185,220,115];
 const colors=new Map(projects.map((p,i)=>[p.project,`hsl(${projectHues[i%projectHues.length]} 62% 65%)`]));
 edges.forEach(e=>{const blocked=byId.get(e.a).card?.status==='BLOCKER'||byId.get(e.b).card?.status==='BLOCKER',arrow=['dependency','parent','project'].includes(e.kind);e.el=element('path',{class:'graph-edge '+e.kind+(blocked&&e.kind==='dependency'?' blocked':''),'data-from':e.a,'data-to':e.b,...(arrow?{'marker-end':'url(#dependency-arrow)'}:{})},layer);if(e.kind==='project'||e.kind==='parent')e.el.style.setProperty('--project-color',colors.get(byId.get(e.a).project));const t=element('title',{},e.el);t.textContent=e.kind==='dependency'?'Erst '+byId.get(e.a).label+', dann '+byId.get(e.b).label:e.kind==='parent'?'Projekt '+byId.get(e.a).label+' enthält Aufgabe '+byId.get(e.b).label:'Gehört zu '+byId.get(e.a).label;if(e.kind==='parent'){e.label=element('text',{class:'graph-edge-label','text-anchor':'middle','aria-hidden':'true'},layer);e.label.textContent='Projekt → Aufgabe';}});
 nodes.forEach(n=>{
  const signalKey=JSON.stringify([n.card?.status,n.card?.needs_owner,n.card?.waiting_on,n.card?.choices]);
  if(n.card&&n.card.status!=='BLOCKER'&&!n.card.needs_owner)surfacedBlockers.delete(n.card.id);
  const signal=n.card&&(n.card.status==='BLOCKER'||n.card.needs_owner)&&n.card.unread&&surfacedBlockers.get(n.card.id)!==signalKey;
  if(signal)surfacedBlockers.set(n.card.id,signalKey);
  const working=n.card&&isWorking(n.card),active=n.card&&hasActiveWork(n.card),symbol=nodeSymbol(n.card,n.kind==='project');
  n.el=element('g',{class:'graph-node '+n.kind+(n.card?.status==='BLOCKER'&&!active?' blocked':'')+(n.card&&isDueCritical(n.card)&&!active?' today-critical':'')+(working?' working':'')+(signal&&!active?' new-blocker':''),tabindex:0,role:'button','aria-label':n.label,'data-node':n.id,'data-project':n.project,'data-symbol':symbol,'data-codex-state':runtimeState(n.card)||'untracked'},layer);
  n.el.style.setProperty('--project-color',colors.get(n.project));
  n.r=n.kind==='project'?15:11;
  element('circle',{r:n.r,class:'node-surface'},n.el);
  element('circle',{r:22,class:'graph-hit'},n.el);
  element('path',{d:symbolPaths[symbol]||symbolPaths.task,class:'node-symbol graph-node-symbol','aria-hidden':true,transform:n.kind==='project'?'scale(1.5)':'scale(1.2)'},n.el);
  if(working){
   // Each ring has its own viewport. Its rotation center remains the node's
   // center in Chromium/Vivaldi regardless of the surrounding graph transform.
   const extent=n.r+8,spinner=element('svg',{x:-extent,y:-extent,width:extent*2,height:extent*2,viewBox:`0 0 ${extent*2} ${extent*2}`,class:'graph-working-indicator','aria-label':codexRuntime(n.card)?'Zuständige Aufgabe arbeitet':'In Arbeit laut letzter Projektmeldung'},n.el);
   spinner.style.width=spinner.style.height=`${extent*2}px`;
   element('circle',{cx:extent,cy:extent,r:n.r+5,pathLength:100,class:'working-spinner'},spinner);
  }
  const center=n.kind==='project',left=false;
  const labelX=center?0:(left?-n.r-11:n.r+11);
  const text=element('text',{'text-anchor':center?'middle':left?'end':'start'},n.el);
  // Two compact lines beside task points, with full titles on focus and in the card.
  const short=n.kind==='task'&&n.label.toLowerCase().startsWith(n.project.toLowerCase())?n.label.slice(n.project.length).replace(/^[\s:–—-]+/,'')||n.label:n.label;
  const label=short.length>48?short.slice(0,46)+'…':short,words=label.match(/\S{1,25}(?:\s|$)|\S{1,25}/g)||[label];let lines=[''];
  for(const raw of words){const word=raw.trim();if((lines.at(-1)+' '+word).trim().length>25)lines.push(word);else lines[lines.length-1]=(lines.at(-1)+' '+word).trim();}
  if(lines.length>2)lines=[lines[0],lines.slice(1).join(' ').slice(0,25)+'…'];
  text.setAttribute('y',center?-n.r-12-(lines.length-1)*14:(lines.length===1?4:-3));
  lines.forEach((line,i)=>{const span=element('tspan',{x:labelX,dy:i?14:0},text);span.textContent=line;});
  const textBox=text.getBBox();
  const labelHit=element('rect',{x:textBox.x-4,y:textBox.y-3,width:textBox.width+8,height:textBox.height+6,rx:4,class:'graph-label-hit'},n.el);n.el.insertBefore(labelHit,text);
  const status=n.card?(n.card.goal_primary?(uiText(goalWorkKeys[n.card.goal.work_state])||n.card.goal.work_state):({'BLOCKER':'Blockiert','Waiting':'Wartet','In Progress':'In Arbeit','Done':'Erledigt','Failed':'Fehlgeschlagen','To-Do':'Als Nächstes'}[n.card.status]||'')):'';
  const runtimeText=runtimeLabel(n.card),description=n.label+' · '+symbolLabels[symbol]+(status?' · Projektstand: '+status:'')+(runtimeText?' · '+runtimeText:'')+(n.card&&isDueCritical(n.card)?' · Heute kritisch':n.card?.urgency==='critical'?' · Kritisch':n.card?.urgency==='urgent'?' · Dringend':'');
  const title=element('title',{},n.el);title.textContent=description+(n.card?.waiting_on?' — '+n.card.waiting_on:'');
  n.el.setAttribute('aria-label',description);
  const box=n.el.getBBox(),boxLeft=Math.floor(box.x)-5,boxTop=Math.floor(box.y)-5;
  // Outward pixel rounding absorbs SVG font-metric jitter across viewport scales.
  n.box={x:boxLeft,y:boxTop,width:Math.ceil(box.x+box.width)+5-boxLeft,height:Math.ceil(box.y+box.height)+5-boxTop};n.baseBox={...n.box};
  n.alignLabel=()=>{if(n.kind==='project')return;const left=n.labelSide==='left';text.setAttribute('text-anchor',left?'end':'start');text.querySelectorAll('tspan').forEach(span=>span.setAttribute('x',left?-n.r-11:n.r+11));labelHit.setAttribute('x',left?-textBox.x-textBox.width-4:textBox.x-4);};
  n.el.addEventListener('pointerenter',()=>highlight(n.id));n.el.addEventListener('pointerleave',()=>highlight(focused));
  n.el.addEventListener('focus',()=>{if(!restoringDialogFocus&&n.el.matches(':focus-visible')){fitted=false;zoom=Math.max(1,zoom);pan={x:(svg.clientWidth||1000)/2-n.x*zoom,y:140-n.y*zoom};draw();}});
  n.el.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();activate(n);}});
 });
 let fitted=graphCameras.get(cameraKey)?.fitted??true;
 let layoutWidth=graphCameras.get(cameraKey)?.layoutWidth||svg.clientWidth||1000,layoutHeight=graphCameras.get(cameraKey)?.layoutHeight||svg.clientHeight||660;
 function arrange(width=svg.clientWidth||1000,height=svg.clientHeight||660){
  layoutGraphNodes(nodes,width,height);layoutWidth=width;layoutHeight=height;
  nodes.forEach(n=>{n.alignLabel();if(n.layout)for(const[key,value]of Object.entries({'layout-radius':n.layout.radius,'layout-angle':n.layout.angle,'sector-start':n.layout.sectorStart,'sector-end':n.layout.sectorEnd,'child-count':n.layout.childCount}))n.el.setAttribute('data-'+key,value);});
 }
 if(fitted)arrange();else arrange(layoutWidth,layoutHeight);
 function fit(){
  const width=svg.clientWidth||1000,height=svg.clientHeight||660,top=container.querySelector('.graph-controls').offsetHeight+28;
  const left=Math.min(...nodes.map(n=>n.x+n.box.x)),right=Math.max(...nodes.map(n=>n.x+n.box.x+n.box.width));
  const minY=Math.min(...nodes.map(n=>n.y+n.box.y)),maxY=Math.max(...nodes.map(n=>n.y+n.box.y+n.box.height));
  zoom=Math.min(1,(width-32)/(right-left||1),(height-top-20)/(maxY-minY||1));
  pan={x:width/2-(left+right)/2*zoom,y:top+(height-top-20)/2-(minY+maxY)/2*zoom};
 }
 const jump=document.createElement('select');jump.setAttribute('aria-label','Projekt im Netz finden');
 const option=document.createElement('option');option.textContent='Zu Projekt …';option.value='';jump.append(option);
 for(const p of projects){const o=document.createElement('option');o.value=p.id;o.textContent=p.label;jump.append(o);}
 container.querySelector('.graph-controls').append(jump);
 jump.onchange=()=>{const n=byId.get(jump.value);if(n){fitted=false;zoom=Math.max(1,zoom);pan={x:(svg.clientWidth||1000)/2-n.x*zoom,y:140-n.y*zoom};highlight(n.id);draw();}};
 function highlight(id){const neighbors=new Set(id?[id]:[]);edges.forEach(e=>{const linked=e.a===id||e.b===id;e.el.classList.toggle('selected',linked);e.label?.classList.toggle('selected',linked);if(linked){neighbors.add(e.a);neighbors.add(e.b);}});nodes.forEach(n=>n.el.classList.toggle('near',neighbors.has(n.id)));layer.classList.toggle('has-highlight',!!id);}
 function activate(n){if(n.card){onOpen(n.card.id);return;}focused=n.id;highlight(n.id);container.querySelector('.graph-selection').textContent=n.label;const button=container.querySelector('.graph-show-project');button.hidden=false;button.onclick=()=>onProject(n.project);}
 function draw(){
  svg.setAttribute('viewBox',`0 0 ${svg.clientWidth||1000} ${svg.clientHeight||660}`);layer.setAttribute('transform',`translate(${pan.x} ${pan.y}) scale(${zoom})`);
  nodes.forEach(n=>n.el.setAttribute('transform',`translate(${n.x} ${n.y})`));
  const families=new Map(projects.map(p=>{const children=nodes.filter(n=>n.kind==='task'&&n.project===p.project);return[p.id,{count:children.length,top:Math.min(...children.map(n=>n.y+n.box.y))-5,bottom:Math.max(...children.map(n=>n.y+n.box.y+n.box.height))+5}];}));
  edges.forEach(e=>{
   const a=byId.get(e.a),b=byId.get(e.b),dx=b.x-a.x,dy=b.y-a.y,d=Math.hypot(dx,dy)||1;
   if((e.kind==='project'||e.kind==='parent')&&families.get(a.id)?.count){
    const side=dx<0?-1:1,family=families.get(a.id),trunk=a.x+(side<0?a.box.x-6:a.box.x+a.box.width+6),branch=b.x-side*(b.r+18),corridor=b.y<a.y?family.top:family.bottom;
    // Shared branches run in the gaps around the group, never through another child's label.
    e.el.setAttribute('d',`M${a.x+side*(a.r+3)},${a.y} H${trunk} V${corridor} H${branch} V${b.y} H${b.x-side*(b.r+4)}`);
   }else if(e.kind==='dependency'||e.kind==='parent'){
    const side=dx<0?-1:1,startX=a.x+side*(a.r+4),endSide=b.x<a.x?1:-1,endX=b.x+endSide*(b.r+6),midX=(startX+endX)/2;
    if(Math.abs(a.y-b.y)<2){const laneY=a.y+(a.id.localeCompare(b.id)<0?-24:24);e.el.setAttribute('d',`M${startX},${a.y} H${midX} V${laneY} H${endX} V${b.y}`);}
    else e.el.setAttribute('d',`M${startX},${a.y} H${midX} V${b.y} H${endX}`);
   }else{
    const ax=a.x+dx/d*(a.r+3),ay=a.y+dy/d*(a.r+3),bx=b.x-dx/d*(b.r+5),by=b.y-dy/d*(b.r+5);e.el.setAttribute('d',`M${ax},${ay} L${bx},${by}`);
   }
   if(e.label){const point=e.el.getPointAtLength(e.el.getTotalLength()/2);e.label.setAttribute('x',point.x);e.label.setAttribute('y',point.y-6);}
  });
  container.querySelector('.graph-zoom').textContent=Math.round(zoom*100)+'%';
 }
 function point(e){const p=new DOMPoint(e.clientX,e.clientY).matrixTransform(svg.getScreenCTM().inverse());return{x:p.x,y:p.y};}
 function scaleAt(f,p={x:(svg.clientWidth||1000)/2,y:(svg.clientHeight||660)/2}){fitted=false;const next=Math.max(.08,Math.min(3,zoom*f));pan={x:p.x-(p.x-pan.x)*next/zoom,y:p.y-(p.y-pan.y)*next/zoom};zoom=next;draw();}
 svg.addEventListener('wheel',e=>{
  e.preventDefault();
  const unitX=e.deltaMode===1?16:e.deltaMode===2?svg.clientWidth:1,unitY=e.deltaMode===1?16:e.deltaMode===2?svg.clientHeight:1;
  let dx=e.deltaX*unitX,dy=e.deltaY*unitY;
  // Trackpad pinch arrives as Ctrl+wheel; ordinary scrolling moves the canvas.
  if(e.ctrlKey){scaleAt(Math.exp(-dy*.003),point(e));return;}
  if(e.shiftKey&&!dx){dx=e.deltaY*unitX;dy=0;}
  const origin=point({clientX:0,clientY:0}),offset=point({clientX:dx,clientY:dy});
  fitted=false;pan.x-=offset.x-origin.x;pan.y-=offset.y-origin.y;draw();
 },{passive:false});
 const pointers=new Map();let pinch=null;
 svg.addEventListener('pointerdown',e=>{pointers.set(e.pointerId,point(e));svg.setPointerCapture(e.pointerId);if(pointers.size===2){const[a,b]=[...pointers.values()];pinch={distance:Math.hypot(a.x-b.x,a.y-b.y),center:{x:(a.x+b.x)/2,y:(a.y+b.y)/2}};drag=null;return;}const el=e.target.closest('[data-node]');drag={node:el?byId.get(el.dataset.node):null,start:point(e),last:point(e),moved:0};});
 svg.addEventListener('pointermove',e=>{if(!pointers.has(e.pointerId))return;const p=point(e);pointers.set(e.pointerId,p);if(pointers.size===2){const[a,b]=[...pointers.values()],distance=Math.hypot(a.x-b.x,a.y-b.y),center={x:(a.x+b.x)/2,y:(a.y+b.y)/2};if(pinch?.distance&&distance){pan.x+=center.x-pinch.center.x;pan.y+=center.y-pinch.center.y;scaleAt((distance/pinch.distance)**2,center);}pinch={distance,center};return;}if(!drag)return;const dx=p.x-drag.last.x,dy=p.y-drag.last.y;drag.moved+=Math.hypot(dx,dy);fitted=false;if(drag.node){drag.node.x+=dx/zoom;drag.node.y+=dy/zoom;drag.node.vx=drag.node.vy=0;}else{pan.x+=dx;pan.y+=dy;}drag.last=p;draw();});
 svg.addEventListener('pointerup',e=>{pointers.delete(e.pointerId);if(drag?.node&&drag.moved<5)activate(drag.node);drag=null;pinch=null;});
 svg.addEventListener('pointercancel',e=>{pointers.delete(e.pointerId);drag=null;pinch=null;});
 container.querySelector('[data-graph="in"]').onclick=()=>scaleAt(1.25);
 container.querySelector('[data-graph="out"]').onclick=()=>scaleAt(.8);
 container.querySelector('[data-graph="reset"]').onclick=()=>{fitted=true;arrange();fit();focused=null;highlight(null);draw();};
 const expand=container.querySelector('[data-graph="expand"]');
 expand.onclick=()=>{const expanded=container.classList.toggle('expanded');expand.setAttribute('aria-pressed',String(expanded));expand.textContent=expanded?'Große Ansicht schließen':'Große Ansicht';fitted=true;};
 const resizeObserver=new ResizeObserver(()=>{if(fitted){if(svg.clientWidth!==layoutWidth||svg.clientHeight!==layoutHeight){arrange();layoutWidth=svg.clientWidth;layoutHeight=svg.clientHeight;}fit();}draw();});resizeObserver.observe(svg);if(fitted)fit();draw();
 return()=>{resizeObserver.disconnect();graphCameras.set(cameraKey,{zoom,pan:{...pan},fitted,layoutWidth,layoutHeight});if(graphCameras.size>50)graphCameras.delete(graphCameras.keys().next().value);};
}
