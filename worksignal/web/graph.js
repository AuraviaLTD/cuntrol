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
  if(n.card?.status==='In Progress'){const spinner=element('g',{transform:'translate(17 -15)',class:'graph-working-indicator','aria-label':'In Arbeit'},n.el);element('circle',{r:7,class:'working-spinner'},spinner);}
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
 // Restore the spatial network: project anchors with task satellites, relaxed locally.
 const layoutWidth=Math.max(900,svg.clientWidth-40),layoutHeight=Math.max(480,svg.clientHeight-100),aspect=layoutWidth/layoutHeight;
 projects.forEach((p,i)=>{
  const angle=i/projects.length*Math.PI*2-Math.PI/2;
  p.x=layoutWidth/2+layoutWidth*.38*Math.cos(angle);p.y=layoutHeight/2+layoutHeight*.32*Math.sin(angle);
  const members=nodes.filter(n=>n.project===p.project&&n!==p);
  members.forEach((n,j)=>{const a=j/members.length*Math.PI*2+angle;n.x=p.x+100*Math.cos(a);n.y=p.y+80*Math.sin(a);});
 });
 nodes.forEach(n=>{n.vx=0;n.vy=0;});
 for(let tick=0;tick<180;tick++){
  for(let i=0;i<nodes.length;i++)for(let j=i+1;j<nodes.length;j++){
   const a=nodes[i],b=nodes[j],dx=a.x-b.x,dy=a.y-b.y,d=Math.hypot(dx,dy)||1,f=100/(d*d+1);
   a.vx+=dx/d*f;a.vy+=dy/d*f;b.vx-=dx/d*f;b.vy-=dy/d*f;
  }
  edges.forEach(e=>{const a=byId.get(e.a),b=byId.get(e.b),dx=b.x-a.x,dy=b.y-a.y,d=Math.hypot(dx,dy)||1,f=(d-(e.kind==='project'?130:210))*.008;a.vx+=dx/d*f;a.vy+=dy/d*f;b.vx-=dx/d*f;b.vy-=dy/d*f;});
  nodes.forEach(n=>{n.vx=(n.vx+(layoutWidth/2-n.x)*.0005)*.65;n.vy=(n.vy+(layoutHeight/2-n.y)*.005)*.65;n.x+=n.vx;n.y+=n.vy;});
  separate();
 }
 // Final collision passes keep visible labels apart without continuous layout motion.
 for(let i=0;i<80;i++)if(!separate())break;
 function separate(){let overlaps=0;
  for(let i=0;i<nodes.length;i++)for(let j=i+1;j<nodes.length;j++){
   const a=nodes[i],b=nodes[j],dx=(a.x+a.box.x+a.box.width/2)-(b.x+b.box.x+b.box.width/2),dy=(a.y+a.box.y+a.box.height/2)-(b.y+b.box.y+b.box.height/2);
   const ox=(a.box.width+b.box.width)/2+12-Math.abs(dx),oy=(a.box.height+b.box.height)/2+12-Math.abs(dy);
   if(ox<=0||oy<=0)continue;overlaps++;
   if(ox/aspect<oy){const push=(ox/2+.1)*(dx<0?-1:1);a.x+=push;b.x-=push;}
   else{const push=(oy/2+.1)*(dy<0?-1:1);a.y+=push;b.y-=push;}
  }return overlaps;
 }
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
