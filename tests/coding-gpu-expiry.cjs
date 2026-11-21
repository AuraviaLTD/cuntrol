// Real frontend code with a deterministic clock and synthetic browser APIs.
// No browser, provider call, real notification or paid operation is started.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname,'../cuntrol/web/coding-gpu.js'),'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));

function fixture({storage=new Map(), notifications=[], locks, register=async()=>{}}={}) {
 let now=1000000, state={state:'idle',ready:false}, permission='granted';
 const elements=new Map();
 const document={hidden:false,addEventListener(){},getElementById(id){
  if(!elements.has(id)) elements.set(id,{value:id==='extend-minutes'?'15':'',addEventListener(){},replaceChildren(){}});
  return elements.get(id);
 }};
 const context=vm.createContext({document,console,URL,TextEncoder,
  Date:class extends Date {static now(){return now*1000;}},
  localStorage:{getItem:key=>storage.get(key)??null,setItem:(key,value)=>storage.set(key,value)},
  navigator:{locks,serviceWorker:{register,ready:Promise.resolve({showNotification:async(title,options)=>notifications.push({title,...options})})}},
  Notification:class {static get permission(){return permission;}},
  fetch:async()=>({ok:true,json:async()=>({status:{...state},csrf:'fixture'})}),
  setInterval(){},location:{protocol:'https:',hostname:'cuntrol.lol'},
 });
 context.window=context;context.isSecureContext=true;
 vm.runInContext(source,context);
 return {context,storage,notifications,now:value=>now=value,permission:value=>permission=value,
  async status(value){state={...value};await vm.runInContext('refresh()',context);await tick();},
  async check(){await vm.runInContext('notifyExpiry(latest)',context);await tick();}};
}

(async()=>{
 const f=fixture();await tick();f.storage.set('coding-gpu-notifications','yes');
 const running={state:'running',ready:false,pod_id:'one',deadline:1000601};
 await f.status(running);assert.equal(f.notifications.length,0);
 f.now(1000001);await f.status(running);
 assert.equal(f.notifications.length,1);assert.match(f.notifications[0].title,/10 Minuten/);
 await Promise.all([f.check(),f.check()]);assert.equal(f.notifications.length,1);
 const reload=fixture({storage:f.storage,notifications:f.notifications});await tick();reload.now(1000001);
 await reload.status(running);assert.equal(f.notifications.length,1,'reload must not repeat the alert');
 f.now(1000301);await f.status(running);assert.equal(f.notifications.length,2);assert.match(f.notifications[1].title,/5 Minuten/);
 await f.check();assert.equal(f.notifications.length,2);
 // Extension creates no immediate warning and cancels the old deadline.
 const extended={...running,deadline:1001501};await f.status(extended);assert.equal(f.notifications.length,2);
 f.now(1000602);await f.status(extended);assert.equal(f.notifications.length,2,'old stop time must not alert');
 f.now(1000901);await f.status(extended);assert.equal(f.notifications.length,3);
 f.now(1001201);await f.status(extended);assert.equal(f.notifications.length,4);
 await f.status({...extended,state:'stopped'});await f.check();assert.equal(f.notifications.length,4);
 f.now(1001501);await f.status(extended);assert.equal(f.notifications.length,4,'no alert after expiry');
 await f.status({...extended,pod_id:'late',deadline:1001600});
 assert.equal(f.notifications.length,5);assert.match(f.notifications[4].title,/5 Minuten/,'late wake must not deliver both thresholds');
 f.permission('denied');await f.status({...extended,pod_id:'denied',deadline:1001600});assert.equal(f.notifications.length,5);
 f.permission('granted');f.storage.set('coding-gpu-notifications','no');
 await f.status({...extended,pod_id:'disabled',deadline:1001600});assert.equal(f.notifications.length,5);
 // Queued work must recheck current identity/deadline after another tab extends.
 let queued;
 const race=fixture({locks:{request:async(_,fn)=>{queued=fn;}}});await tick();race.storage.set('coding-gpu-notifications','yes');
 await race.status({...running,deadline:1000599});assert.equal(typeof queued,'function');
 await race.status({...running,deadline:1002000});await queued();assert.equal(race.notifications.length,0);
 // Also cancel if a stop/extension happens while service-worker registration waits.
 let release;
 const swrace=fixture({register:()=>new Promise(resolve=>{release=resolve;})});await tick();swrace.storage.set('coding-gpu-notifications','yes');
 await swrace.status({...running,deadline:1000599});
 await swrace.status({...running,state:'stopped',deadline:1000599});release();await tick();assert.equal(swrace.notifications.length,0);
 // Both readiness and deadline notification clicks reuse the existing cockpit.
 let handler,focused=0,opened=0,closed=0;
 const self={location:{origin:'https://cuntrol.lol'},addEventListener:(name,fn)=>{if(name==='notificationclick')handler=fn;},
  clients:{matchAll:async()=>[{url:'https://cuntrol.lol/coding-gpu',focus:async()=>focused++}],openWindow:async()=>opened++}};
 vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../cuntrol/web/sw.js'),'utf8'),{self,URL});
 for(const tag of ['coding-gpu-ready-one','coding-gpu-expiry-one-123-5']) {
  let pending;handler({notification:{tag,close:()=>closed++},waitUntil:promise=>pending=promise});await pending;
 }
 assert.equal(focused,2);assert.equal(opened,0);assert.equal(closed,2);
 self.clients.matchAll=async()=>[];
 let pending;handler({notification:{tag:'coding-gpu-expiry-one-456-10',close(){}},waitUntil:promise=>pending=promise});await pending;
 assert.equal(opened,1);
 console.log('Passed: 10/5 minute boundaries, poll/reload deduplication, new extension deadline, stopped/expired/disabled/denied suppression, late wake, queued and service-worker races, notification click routing. Provider writes: 0.');
})().catch(error=>{console.error(error);process.exitCode=1;});
