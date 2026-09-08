'use strict';
// Local deterministic graph. Edges represent project membership, recorded dependencies,
// shared task owners or an explicitly registered shared access requirement.
function mountGraph(container,cards,onOpen,onProject){
 const NS='http://www.w3.org/2000/svg';
 const svg=container.querySelector('svg'),layer=container.querySelector('.graph-layer');
 const nodes=[],edges=[],byId=new Map(),projectNames=[...new Set(cards.map(c=>c.project))].sort();
 let frame,disposed=false,ticks=0,zoom=1,pan={x:0,y:0},drag=null,focused=null;
 const reduced=matchMedia('(prefers-reduced-motion: reduce)').matches;
 const addNode=n=>{nodes.push(n);byId.set(n.id,n);return n;};
 const edge=(a,b,kind)=>{if(a!==b&&byId.has(a)&&byId.has(b)&&!edges.some(e=>(e.a===a&&e.b===b)||(e.a===b&&e.b===a)))edges.push({a,b,kind});};
 projectNames.forEach((name,i)=>{const angle=i/projectNames.length*Math.PI*2;addNode({id:'project:'+name,label:name,kind:'project',x:500+240*Math.cos(angle),y:330+215*Math.sin(angle),project:name,r:11});});
 cards.forEach((c,i)=>{const p=byId.get('project:'+c.project),angle=i*2.399;addNode({id:'card:'+c.id,card:c,label:c.title,kind:'task',x:p.x+55*Math.cos(angle),y:p.y+55*Math.sin(angle),r:c.status==='BLOCKER'?6:4.5});});
 cards.forEach(c=>{edge('project:'+c.project,'card:'+c.id,'project');(c.depends_on||[]).forEach(id=>edge('card:'+c.id,'card:'+id,'dependency'));});
 const owners=new Map();cards.forEach(c=>{if(!c.thread_id)return;const earlier=owners.get(c.thread_id);if(earlier&&earlier.project!==c.project)edge('card:'+earlier.id,'card:'+c.id,'owner');else if(!earlier)owners.set(c.thread_id,c);});
 const accessCards=cards.filter(c=>c.actions?.some(a=>a.kind==='unlock_bitwarden'));
 if(accessCards.length){addNode({id:'access:rbw',label:'Bitwarden-Zugang',kind:'access',x:500,y:330,r:9});accessCards.forEach(c=>edge('access:rbw','card:'+c.id,'access'));}
 function element(name,attrs,parent){const el=document.createElementNS(NS,name);for(const[k,v]of Object.entries(attrs))el.setAttribute(k,v);parent.append(el);return el;}
 edges.forEach(e=>{e.el=element('line',{class:'graph-edge '+e.kind},layer);const title=element('title',{},e.el);title.textContent={project:'Gehört zu diesem Projekt',dependency:'Hinterlegte Abhängigkeit',owner:'Gleiche zuständige Aufgabe',access:'Wartet auf denselben rbw-Zugang'}[e.kind];});
 nodes.forEach(n=>{n.vx=0;n.vy=0;n.el=element('g',{class:'graph-node '+n.kind+(n.card?.status==='BLOCKER'?' blocked':''),tabindex:'0',role:'button','aria-label':n.label,'data-node':n.id},layer);element('circle',{r:n.r},n.el);element('circle',{r:22,class:'graph-hit'},n.el);const text=element('text',{y:n.r+17,'text-anchor':'middle'},n.el);text.textContent=n.label.length>48?n.label.slice(0,46)+'…':n.label;const title=element('title',{},n.el);title.textContent=n.label+(n.card?.waiting_on?' — '+n.card.waiting_on:'');
  n.el.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();activate(n);}});
  n.el.addEventListener('pointerenter',()=>highlight(n.id));n.el.addEventListener('pointerleave',()=>highlight(focused));
 });
 function highlight(id){const neighbors=new Set(id?[id]:nodes.map(n=>n.id));edges.forEach(e=>{if(e.a===id)neighbors.add(e.b);if(e.b===id)neighbors.add(e.a);e.el.classList.toggle('dim',!!id&&e.a!==id&&e.b!==id);});nodes.forEach(n=>{n.el.classList.toggle('dim',!neighbors.has(n.id));n.el.classList.toggle('near',!!id&&neighbors.has(n.id));});}
 function activate(n){if(n.card){onOpen(n.card.id);return;}focused=focused===n.id?null:n.id;highlight(focused);container.querySelector('.graph-selection').textContent=n.kind==='project'?n.label+' · '+cards.filter(c=>c.project===n.project).length+' Meldungen':n.label;const button=container.querySelector('.graph-show-project');button.hidden=n.kind!=='project';button.onclick=()=>onProject(n.project);}
 function draw(){svg.classList.toggle('show-labels',zoom>=1.3);layer.setAttribute('transform',`translate(${pan.x} ${pan.y}) scale(${zoom})`);nodes.forEach(n=>n.el.setAttribute('transform',`translate(${n.x} ${n.y})`));edges.forEach(e=>{const a=byId.get(e.a),b=byId.get(e.b);e.el.setAttribute('x1',a.x);e.el.setAttribute('y1',a.y);e.el.setAttribute('x2',b.x);e.el.setAttribute('y2',b.y);});container.querySelector('.graph-zoom').textContent=Math.round(zoom*100)+'%';}
 function step(){
  const alpha=Math.max(.04,1-ticks/95);
  for(let i=0;i<nodes.length;i++){const a=nodes[i];for(let j=i+1;j<nodes.length;j++){const b=nodes[j];let dx=a.x-b.x,dy=a.y-b.y,d2=dx*dx+dy*dy+1;const force=Math.min(2,1700/d2)*alpha;a.vx+=dx/Math.sqrt(d2)*force;a.vy+=dy/Math.sqrt(d2)*force;b.vx-=dx/Math.sqrt(d2)*force;b.vy-=dy/Math.sqrt(d2)*force;}}
  edges.forEach(e=>{const a=byId.get(e.a),b=byId.get(e.b),dx=b.x-a.x,dy=b.y-a.y,d=Math.hypot(dx,dy)||1,f=(d-(e.kind==='project'?95:180))*.012*alpha;a.vx+=dx/d*f;a.vy+=dy/d*f;b.vx-=dx/d*f;b.vy-=dy/d*f;});
  nodes.forEach(n=>{if(drag?.node===n)return;n.vx=(n.vx+(500-n.x)*.0006)*.75;n.vy=(n.vy+(330-n.y)*.0006)*.75;n.x=Math.max(60,Math.min(940,n.x+n.vx));n.y=Math.max(35,Math.min(610,n.y+n.vy));});ticks++;
 }
 function animate(){if(disposed)return;step();draw();if(ticks<95)frame=requestAnimationFrame(animate);}
 function point(e){const p=new DOMPoint(e.clientX,e.clientY).matrixTransform(svg.getScreenCTM().inverse());return{x:p.x,y:p.y};}
 function scaleAt(f,p={x:500,y:330}){const next=Math.max(.35,Math.min(3,zoom*f));pan={x:p.x-(p.x-pan.x)*next/zoom,y:p.y-(p.y-pan.y)*next/zoom};zoom=next;draw();}
 svg.addEventListener('wheel',e=>{e.preventDefault();scaleAt(Math.exp(-e.deltaY*.0015),point(e));},{passive:false});
 const pointers=new Map();let pinch=null;
 svg.addEventListener('pointerdown',e=>{pointers.set(e.pointerId,point(e));svg.setPointerCapture(e.pointerId);if(pointers.size===2){const[a,b]=[...pointers.values()];pinch=Math.hypot(a.x-b.x,a.y-b.y);drag=null;return;}const el=e.target.closest('[data-node]');drag={node:el?byId.get(el.dataset.node):null,start:point(e),last:point(e),moved:0};});
 svg.addEventListener('pointermove',e=>{if(!pointers.has(e.pointerId))return;const p=point(e);pointers.set(e.pointerId,p);if(pointers.size===2){const[a,b]=[...pointers.values()],distance=Math.hypot(a.x-b.x,a.y-b.y);if(pinch)scaleAt(distance/pinch,{x:(a.x+b.x)/2,y:(a.y+b.y)/2});pinch=distance;return;}if(!drag)return;const dx=p.x-drag.last.x,dy=p.y-drag.last.y;drag.moved+=Math.hypot(dx,dy);if(drag.node){drag.node.x+=dx/zoom;drag.node.y+=dy/zoom;drag.node.vx=drag.node.vy=0;}else{pan.x+=dx;pan.y+=dy;}drag.last=p;draw();});
 svg.addEventListener('pointerup',e=>{pointers.delete(e.pointerId);if(drag?.node&&drag.moved<5)activate(drag.node);drag=null;pinch=null;});
 svg.addEventListener('pointercancel',e=>{pointers.delete(e.pointerId);drag=null;pinch=null;});
 container.querySelector('[data-graph="in"]').onclick=()=>scaleAt(1.25);
 container.querySelector('[data-graph="out"]').onclick=()=>scaleAt(.8);
 container.querySelector('[data-graph="reset"]').onclick=()=>{zoom=1;pan={x:0,y:0};focused=null;highlight(null);draw();};
 if(reduced){for(let i=0;i<95;i++)step();draw();}else animate();
 return()=>{disposed=true;cancelAnimationFrame(frame);};
}
