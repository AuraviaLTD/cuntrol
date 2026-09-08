'use strict';
const graphCameras=new Map(),surfacedBlockers=new Map();
// Only recorded dependencies create cross-project edges. An owner is not a dependency.
function graphModel(cards){
 const nodes=[],edges=[],aliases=new Map();
 const projects=[...new Set(dependencyGroups(cards).flat().map(c=>c.project))];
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
 return {nodes,edges};
}
function dependencyGroups(cards){
 const byId=new Map(cards.map(c=>[c.id,c])),adj=new Map(cards.map(c=>[c.id,new Set()]));
 for(const c of cards)for(const id of Array.isArray(c.depends_on)?c.depends_on:[]){if(byId.has(id)){adj.get(c.id).add(id);adj.get(id).add(c.id);}}
 const seen=new Set(),groups=[];
 for(const c of cards){if(seen.has(c.id))continue;const group=[],queue=[c.id];seen.add(c.id);while(queue.length){const id=queue.shift();group.push(byId.get(id));for(const next of adj.get(id))if(!seen.has(next)){seen.add(next);queue.push(next);}}groups.push(group);}
 return groups;
}
function layoutGraphNodes(nodes,width,height){
 const projects=nodes.filter(n=>n.kind==='project'),gap=8,aspect=Math.max(1,width/Math.max(180,height-100));
 if(!projects.length)return;
 const rect=(n,x=n.x,y=n.y)=>({left:x+n.box.x,top:y+n.box.y,right:x+n.box.x+n.box.width,bottom:y+n.box.y+n.box.height});
 const overlaps=(a,b)=>a.left<b.right+gap-.02&&a.right+gap-.02>b.left&&a.top<b.bottom+gap-.02&&a.bottom+gap-.02>b.top;
 // Reserve every hub and its label first. Increase the true circle only until those boxes fit.
 let radius=projects.length>1?32:0;
 for(;;){
  projects.forEach((p,i)=>{const angle=i/projects.length*Math.PI*2-Math.PI/2;p.x=radius*Math.cos(angle);p.y=radius*Math.sin(angle);});
  const boxes=projects.map(p=>rect(p));
  if(!boxes.some((a,i)=>boxes.slice(i+1).some(b=>overlaps(a,b))))break;
  radius+=8;
 }
 const placed=projects.map(p=>rect(p));
 let area={left:Math.min(...placed.map(b=>b.left)),top:Math.min(...placed.map(b=>b.top)),right:Math.max(...placed.map(b=>b.right)),bottom:Math.max(...placed.map(b=>b.bottom))};
 const groups=projects.map(p=>({hub:p,tasks:nodes.filter(n=>n.project===p.project&&n!==p).sort((a,b)=>b.box.height*b.box.width-a.box.height*a.box.width)}));
 // Round-robin placement gives each project's nearby space a turn; large labels go first.
 const count=Math.max(0,...groups.map(g=>g.tasks.length));
 for(let turn=0;turn<count;turn++)for(const {hub,tasks}of groups){
  const n=tasks[turn];if(!n)continue;
  const w=n.box.width,h=n.box.height,ox=hub.x+n.box.x,oy=hub.y+n.box.y,xs=[ox],ys=[oy];
  for(const b of placed){xs.push(b.left-w-gap,b.right+gap,(b.left+b.right-w)/2);ys.push(b.top-h-gap,b.bottom+gap,(b.top+b.bottom-h)/2);}
  const nearest=(values,origin)=>[...new Set(values.map(v=>Math.round(v*100)/100))].sort((a,b)=>Math.abs(a-origin)-Math.abs(b-origin)).slice(0,28);
  const candidatesX=[...nearest(xs,ox),area.left-w-gap,area.right+gap,area.left,area.right-w];
  const candidatesY=[...nearest(ys,oy),area.top,area.bottom-h,area.top-h-gap,area.bottom+gap];
  let best=null;
  for(const left of candidatesX)for(const top of candidatesY){
   const box={left,top,right:left+w,bottom:top+h};if(placed.some(b=>overlaps(box,b)))continue;
   const next={left:Math.min(area.left,left),top:Math.min(area.top,top),right:Math.max(area.right,box.right),bottom:Math.max(area.bottom,box.bottom)};
   // Use free horizontal space before making a shallow viewport's overview smaller.
   const extent=Math.max((next.right-next.left)/aspect,next.bottom-next.top),distance=Math.hypot(left-ox,top-oy);
   const score=extent*32+distance;
   if(!best||score<best.score)best={box,area:next,score};
  }
  // The explicit outer-edge candidates always provide a collision-free fallback.
  n.x=best.box.left-n.box.x;n.y=best.box.top-n.box.y;placed.push(best.box);area=best.area;
 }
}
function mountGraph(container,cards,onOpen,onProject,cameraKey='default'){
 const NS='http://www.w3.org/2000/svg',svg=container.querySelector('svg'),layer=container.querySelector('.graph-layer');
 const {nodes,edges}=graphModel(cards),byId=new Map(nodes.map(n=>[n.id,n]));
 let zoom=graphCameras.get(cameraKey)?.zoom||1,pan=graphCameras.get(cameraKey)?.pan||{x:0,y:0},drag=null,focused=null;
 function element(name,attrs,parent){const el=document.createElementNS(NS,name);for(const[k,v]of Object.entries(attrs))el.setAttribute(k,v);parent.append(el);return el;}
 const defs=element('defs',{},svg),marker=element('marker',{id:'dependency-arrow',viewBox:'0 0 10 10',refX:9,refY:5,markerWidth:7,markerHeight:7,orient:'auto-start-reverse'},defs);element('path',{d:'M 0 0 L 10 5 L 0 10 z',fill:'context-stroke'},marker);
 const projects=nodes.filter(n=>n.kind==='project');
 edges.forEach(e=>{const blocked=byId.get(e.a).card?.status==='BLOCKER'||byId.get(e.b).card?.status==='BLOCKER';e.el=element('path',{class:'graph-edge '+e.kind+(blocked&&e.kind==='dependency'?' blocked':''),'data-from':e.a,'data-to':e.b,...(e.kind==='dependency'?{'marker-end':'url(#dependency-arrow)'}:{})},layer);const t=element('title',{},e.el);t.textContent=e.kind==='dependency'?'Erst '+byId.get(e.a).label+', dann '+byId.get(e.b).label:'Gehört zu '+byId.get(e.a).label;});
 nodes.forEach(n=>{
  const signalKey=JSON.stringify([n.card?.status,n.card?.needs_owner,n.card?.waiting_on,n.card?.choices]);
  if(n.card&&n.card.status!=='BLOCKER'&&!n.card.needs_owner)surfacedBlockers.delete(n.card.id);
  const signal=n.card&&(n.card.status==='BLOCKER'||n.card.needs_owner)&&n.card.unread&&surfacedBlockers.get(n.card.id)!==signalKey;
  if(signal)surfacedBlockers.set(n.card.id,signalKey);
  n.el=element('g',{class:'graph-node '+n.kind+(n.card?.status==='BLOCKER'?' blocked':'')+(n.card?.status==='In Progress'?' working':'')+(signal?' new-blocker':''),tabindex:0,role:'button','aria-label':n.label,'data-node':n.id},layer);
  n.r=n.kind==='project'?11:7;
  element('circle',{r:n.r,class:'node-surface'},n.el);
  element('circle',{r:22,class:'graph-hit'},n.el);
  if(n.card?.status==='In Progress'){const spinner=element('g',{class:'graph-working-indicator','aria-label':'In Arbeit'},n.el);element('circle',{r:n.r+5,pathLength:100,class:'working-spinner'},spinner);}
  const text=element('text',{y:n.r+17,'text-anchor':'middle'},n.el);
  // Compact, always-visible labels; full titles remain available to focus, hover and details.
  const label=n.label.length>52?n.label.slice(0,50)+'…':n.label,words=label.match(/\S{1,26}(?:\s|$)|\S{1,26}/g)||[label];let lines=[''];
  for(const raw of words){const word=raw.trim();if((lines.at(-1)+' '+word).trim().length>26)lines.push(word);else lines[lines.length-1]=(lines.at(-1)+' '+word).trim();}
  lines.forEach((line,i)=>{const span=element('tspan',{x:0,dy:i?15:0},text);span.textContent=line;});
  const status=n.card?({'BLOCKER':'Blockiert','Waiting':'Wartet','In Progress':'In Arbeit','Done':'Erledigt','To-Do':'Als Nächstes'}[n.card.status]||''):'';
  const title=element('title',{},n.el);title.textContent=n.label+(status?' · '+status:'')+(n.card?.waiting_on?' — '+n.card.waiting_on:'');
  n.el.setAttribute('aria-label',n.label+(status?' · '+status:''));
  const box=n.el.getBBox();n.box={x:box.x-5,y:box.y-5,width:box.width+10,height:box.height+10};
  n.el.addEventListener('pointerenter',()=>highlight(n.id));n.el.addEventListener('pointerleave',()=>highlight(focused));
  n.el.addEventListener('focus',()=>{if(n.el.matches(':focus-visible')){fitted=false;zoom=Math.max(1,zoom);pan={x:(svg.clientWidth||1000)/2-n.x*zoom,y:140-n.y*zoom};draw();}});
  n.el.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();activate(n);}});
 });
 // Static measured placement keeps hub angles fixed and labels apart without force jitter.
 layoutGraphNodes(nodes,svg.clientWidth||1000,svg.clientHeight||660);
 let fitted=graphCameras.get(cameraKey)?.fitted??true;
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
 function highlight(id){const neighbors=new Set(id?[id]:[]);edges.forEach(e=>{const linked=e.a===id||e.b===id;e.el.classList.toggle('selected',linked);if(linked){neighbors.add(e.a);neighbors.add(e.b);}});nodes.forEach(n=>n.el.classList.toggle('near',neighbors.has(n.id)));}
 function activate(n){if(n.card){onOpen(n.card.id);return;}focused=n.id;highlight(n.id);container.querySelector('.graph-selection').textContent=n.label;const button=container.querySelector('.graph-show-project');button.hidden=false;button.onclick=()=>onProject(n.project);}
 function draw(){svg.setAttribute('viewBox',`0 0 ${svg.clientWidth||1000} ${svg.clientHeight||660}`);layer.setAttribute('transform',`translate(${pan.x} ${pan.y}) scale(${zoom})`);nodes.forEach(n=>n.el.setAttribute('transform',`translate(${n.x} ${n.y})`));edges.forEach(e=>{const a=byId.get(e.a),b=byId.get(e.b),dx=b.x-a.x,dy=b.y-a.y,d=Math.hypot(dx,dy)||1;const ax=a.x+dx/d*(a.r+3),ay=a.y+dy/d*(a.r+3),bx=b.x-dx/d*(b.r+5),by=b.y-dy/d*(b.r+5);e.el.setAttribute('d',`M${ax},${ay} L${bx},${by}`);});container.querySelector('.graph-zoom').textContent=Math.round(zoom*100)+'%';}
 function point(e){const p=new DOMPoint(e.clientX,e.clientY).matrixTransform(svg.getScreenCTM().inverse());return{x:p.x,y:p.y};}
 function scaleAt(f,p={x:(svg.clientWidth||1000)/2,y:(svg.clientHeight||660)/2}){fitted=false;const next=Math.max(.08,Math.min(3,zoom*f));pan={x:p.x-(p.x-pan.x)*next/zoom,y:p.y-(p.y-pan.y)*next/zoom};zoom=next;draw();}
 svg.addEventListener('wheel',e=>{e.preventDefault();scaleAt(Math.exp(-e.deltaY*.0015),point(e));},{passive:false});
 const pointers=new Map();let pinch=null;
 svg.addEventListener('pointerdown',e=>{pointers.set(e.pointerId,point(e));svg.setPointerCapture(e.pointerId);if(pointers.size===2){const[a,b]=[...pointers.values()];pinch=Math.hypot(a.x-b.x,a.y-b.y);drag=null;return;}const el=e.target.closest('[data-node]');drag={node:el?byId.get(el.dataset.node):null,start:point(e),last:point(e),moved:0};});
 svg.addEventListener('pointermove',e=>{if(!pointers.has(e.pointerId))return;const p=point(e);pointers.set(e.pointerId,p);if(pointers.size===2){const[a,b]=[...pointers.values()],distance=Math.hypot(a.x-b.x,a.y-b.y);if(pinch)scaleAt(distance/pinch,{x:(a.x+b.x)/2,y:(a.y+b.y)/2});pinch=distance;return;}if(!drag)return;const dx=p.x-drag.last.x,dy=p.y-drag.last.y;drag.moved+=Math.hypot(dx,dy);fitted=false;if(drag.node){drag.node.x+=dx/zoom;drag.node.y+=dy/zoom;drag.node.vx=drag.node.vy=0;}else{pan.x+=dx;pan.y+=dy;}drag.last=p;draw();});
 svg.addEventListener('pointerup',e=>{pointers.delete(e.pointerId);if(drag?.node&&drag.moved<5)activate(drag.node);drag=null;pinch=null;});
 svg.addEventListener('pointercancel',e=>{pointers.delete(e.pointerId);drag=null;pinch=null;});
 container.querySelector('[data-graph="in"]').onclick=()=>scaleAt(1.25);
 container.querySelector('[data-graph="out"]').onclick=()=>scaleAt(.8);
 container.querySelector('[data-graph="reset"]').onclick=()=>{fitted=true;fit();focused=null;highlight(null);draw();};
 const resizeObserver=new ResizeObserver(()=>{if(fitted)fit();draw();});resizeObserver.observe(svg);if(fitted)fit();draw();
 return()=>{resizeObserver.disconnect();graphCameras.set(cameraKey,{zoom,pan:{...pan},fitted});if(graphCameras.size>50)graphCameras.delete(graphCameras.keys().next().value);};
}
