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
function mountGraph(container,cards,onOpen,onProject,cameraKey='default'){
 const NS='http://www.w3.org/2000/svg',svg=container.querySelector('svg'),layer=container.querySelector('.graph-layer');
 const {nodes,edges}=graphModel(cards),byId=new Map(nodes.map(n=>[n.id,n]));
 let zoom=graphCameras.get(cameraKey)?.zoom||1,pan=graphCameras.get(cameraKey)?.pan||{x:0,y:0},drag=null,focused=null;
 function element(name,attrs,parent){const el=document.createElementNS(NS,name);for(const[k,v]of Object.entries(attrs))el.setAttribute(k,v);parent.append(el);return el;}
 const defs=element('defs',{},svg),marker=element('marker',{id:'dependency-arrow',viewBox:'0 0 10 10',refX:9,refY:5,markerWidth:7,markerHeight:7,orient:'auto-start-reverse'},defs);element('path',{d:'M 0 0 L 10 5 L 0 10 z',fill:'context-stroke'},marker);
 const projects=nodes.filter(n=>n.kind==='project');let bottom=110;const clusters=new Map();
 projects.forEach((p,i)=>{
  const col=i%3,row=Math.floor(i/3),x=185+col*325;
  const previous=projects.slice(0,row*3);let y=110;
  for(let r=0;r<row;r++){y+=Math.max(...previous.slice(r*3,r*3+3).map(q=>nodes.filter(n=>n.project===q.project).length))*125+70;}
  const members=nodes.filter(n=>n.project===p.project);members.forEach((n,j)=>{n.x=x;n.y=y+j*125;n.r=10;});bottom=Math.max(bottom,y+members.length*125);
  const box=element('rect',{x:x-151,y:y-43,width:302,height:members.length*125,rx:22,class:'graph-cluster'},layer);
  clusters.set(p.project,box);const title=element('title',{},box);title.textContent=p.project;
 });
 // Keep a readable initial scale; pan through larger portfolios instead of shrinking every label.
 svg.setAttribute('viewBox','0 0 1000 660');
 edges.forEach(e=>{const blocked=byId.get(e.a).card?.status==='BLOCKER'||byId.get(e.b).card?.status==='BLOCKER';e.el=element('path',{class:'graph-edge '+e.kind+(blocked&&e.kind==='dependency'?' blocked':''),'data-from':e.a,'data-to':e.b,...(e.kind==='dependency'?{'marker-end':'url(#dependency-arrow)'}:{})},layer);const t=element('title',{},e.el);t.textContent=e.kind==='dependency'?'Erst '+byId.get(e.a).label+', dann '+byId.get(e.b).label:'Gehört zu '+byId.get(e.a).label;});
 nodes.forEach(n=>{
  const signalKey=JSON.stringify([n.card?.status,n.card?.needs_owner,n.card?.waiting_on,n.card?.choices]);
  if(n.card&&n.card.status!=='BLOCKER'&&!n.card.needs_owner)surfacedBlockers.delete(n.card.id);
  const signal=n.card&&(n.card.status==='BLOCKER'||n.card.needs_owner)&&n.card.unread&&surfacedBlockers.get(n.card.id)!==signalKey;
  if(signal)surfacedBlockers.set(n.card.id,signalKey);
  n.el=element('g',{class:'graph-node '+n.kind+(n.card?.status==='BLOCKER'?' blocked':'')+(n.card?.status==='In Progress'?' working':'')+(signal?' new-blocker':''),tabindex:0,role:'button','aria-label':n.label,'data-node':n.id},layer);
  element('rect',{x:-135,y:-30,width:270,height:102,rx:13,class:'node-surface'},n.el);
  if(n.card?.status==='In Progress'){const spinner=element('g',{transform:'translate(112 -11)',class:'graph-working-indicator','aria-label':'In Arbeit'},n.el);element('circle',{r:7,class:'working-spinner'},spinner);}
  const text=element('text',{x:-120,y:-7,'text-anchor':'start'},n.el);
  const words=n.label.match(/\S{1,27}(?:\s|$)|\S{1,27}/g)||[n.label];let lines=[''];
  for(const raw of words){const word=raw.trim();if((lines.at(-1)+' '+word).trim().length>27)lines.push(word);else lines[lines.length-1]=(lines.at(-1)+' '+word).trim();}
  // Full titles remain visible, including long titles; node height adapts below.
  lines.forEach((line,i)=>{const span=element('tspan',{x:-120,dy:i?17:0},text);span.textContent=line;});
  const height=Math.max(102,lines.length*17+44);n.height=height;n.el.querySelector('rect').setAttribute('height',height);
  const meta=element('text',{x:-120,y:height-45,class:'node-meta'},n.el);meta.textContent=n.card?({'BLOCKER':'Blockiert','Waiting':'Wartet','In Progress':'In Arbeit','Done':'Erledigt','To-Do':'Als Nächstes'}[n.card.status]||'')+(n.kind==='project'?' · Projektleitung':''):nodes.filter(t=>t.project===n.project&&t.card).length+' Aufgaben';
  n.el.addEventListener('focus',()=>{if(n.el.matches(':focus-visible')){pan={x:(svg.clientWidth||1000)/2-n.x*zoom,y:140-n.y*zoom};draw();}});
  n.el.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();activate(n);}});
 });
 // Lay out rows from measured title heights; long labels never collide with the next node.
 let rowY=110;
 for(let start=0;start<projects.length;start+=3){let rowHeight=0;
  for(const p of projects.slice(start,start+3)){let y=rowY;const members=nodes.filter(n=>n.project===p.project);
   for(const n of members){n.y=y;y+=n.height+26;}
   clusters.get(p.project).setAttribute('y',rowY-43);clusters.get(p.project).setAttribute('height',y-rowY+12);rowHeight=Math.max(rowHeight,y-rowY+70);
  }rowY+=rowHeight;
 }
 const jump=document.createElement('select');jump.setAttribute('aria-label','Projekt im Netz finden');
 const option=document.createElement('option');option.textContent='Zu Projekt …';option.value='';jump.append(option);
 for(const p of projects){const o=document.createElement('option');o.value=p.id;o.textContent=p.label;jump.append(o);}
 container.querySelector('.graph-controls').append(jump);
 jump.onchange=()=>{const n=byId.get(jump.value);if(n){pan={x:(svg.clientWidth||1000)/2-n.x*zoom,y:140-n.y*zoom};highlight(n.id);draw();}};
 function highlight(id){edges.forEach(e=>e.el.classList.toggle('selected',e.a===id||e.b===id));nodes.forEach(n=>n.el.classList.toggle('near',n.id===id));}
 function activate(n){if(n.card){onOpen(n.card.id);return;}focused=n.id;highlight(n.id);container.querySelector('.graph-selection').textContent=n.label;const button=container.querySelector('.graph-show-project');button.hidden=false;button.onclick=()=>onProject(n.project);}
 function draw(){svg.setAttribute('viewBox',`0 0 ${svg.clientWidth||1000} ${svg.clientHeight||660}`);layer.setAttribute('transform',`translate(${pan.x} ${pan.y}) scale(${zoom})`);nodes.forEach(n=>n.el.setAttribute('transform',`translate(${n.x} ${n.y})`));edges.forEach(e=>{const a=byId.get(e.a),b=byId.get(e.b);let ax=a.x,ay=a.y+a.height-30,bx=b.x,by=b.y-35;if(e.kind==='dependency'&&Math.abs(a.x-b.x)<10){ax=a.x+138;bx=b.x+140;ay=a.y+20;by=b.y+20;e.el.setAttribute('d',`M${ax},${ay} C${ax+35},${ay} ${bx+35},${by} ${bx},${by}`);}else if(e.kind==='dependency'){const right=b.x>=a.x;ax=a.x+(right?138:-138);bx=b.x+(right?-140:140);ay=a.y+20;by=b.y+20;e.el.setAttribute('d',`M${ax},${ay} C${ax+(right?35:-35)},${ay} ${bx+(right?-35:35)},${by} ${bx},${by}`);}else e.el.setAttribute('d',`M${ax},${ay} L${bx},${by}`);});container.querySelector('.graph-zoom').textContent=Math.round(zoom*100)+'%';}
 function point(e){const p=new DOMPoint(e.clientX,e.clientY).matrixTransform(svg.getScreenCTM().inverse());return{x:p.x,y:p.y};}
 function scaleAt(f,p={x:(svg.clientWidth||1000)/2,y:(svg.clientHeight||660)/2}){const next=Math.max(.35,Math.min(3,zoom*f));pan={x:p.x-(p.x-pan.x)*next/zoom,y:p.y-(p.y-pan.y)*next/zoom};zoom=next;draw();}
 svg.addEventListener('wheel',e=>{e.preventDefault();scaleAt(Math.exp(-e.deltaY*.0015),point(e));},{passive:false});
 const pointers=new Map();let pinch=null;
 svg.addEventListener('pointerdown',e=>{pointers.set(e.pointerId,point(e));svg.setPointerCapture(e.pointerId);if(pointers.size===2){const[a,b]=[...pointers.values()];pinch=Math.hypot(a.x-b.x,a.y-b.y);drag=null;return;}const el=e.target.closest('[data-node]');drag={node:el?byId.get(el.dataset.node):null,start:point(e),last:point(e),moved:0};});
 svg.addEventListener('pointermove',e=>{if(!pointers.has(e.pointerId))return;const p=point(e);pointers.set(e.pointerId,p);if(pointers.size===2){const[a,b]=[...pointers.values()],distance=Math.hypot(a.x-b.x,a.y-b.y);if(pinch)scaleAt(distance/pinch,{x:(a.x+b.x)/2,y:(a.y+b.y)/2});pinch=distance;return;}if(!drag)return;const dx=p.x-drag.last.x,dy=p.y-drag.last.y;drag.moved+=Math.hypot(dx,dy);if(drag.node){drag.node.x+=dx/zoom;drag.node.y+=dy/zoom;drag.node.vx=drag.node.vy=0;}else{pan.x+=dx;pan.y+=dy;}drag.last=p;draw();});
 svg.addEventListener('pointerup',e=>{pointers.delete(e.pointerId);if(drag?.node&&drag.moved<5)activate(drag.node);drag=null;pinch=null;});
 svg.addEventListener('pointercancel',e=>{pointers.delete(e.pointerId);drag=null;pinch=null;});
 container.querySelector('[data-graph="in"]').onclick=()=>scaleAt(1.25);
 container.querySelector('[data-graph="out"]').onclick=()=>scaleAt(.8);
 container.querySelector('[data-graph="reset"]').onclick=()=>{zoom=1;pan={x:0,y:0};focused=null;highlight(null);draw();};
 const resizeObserver=new ResizeObserver(draw);resizeObserver.observe(svg);draw();
 return()=>{resizeObserver.disconnect();graphCameras.set(cameraKey,{zoom,pan:{...pan}});if(graphCameras.size>50)graphCameras.delete(graphCameras.keys().next().value);};
}
