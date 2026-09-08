// Isolated graph gesture regression: local script and synthetic cards, no server or API.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
let browser;
const close=(actual,expected,message)=>assert.ok(Math.abs(actual-expected)<.03,`${message}: ${actual} != ${expected}`);
(async()=>{
 browser=await chromium.launch({headless:true,...(process.env.CUNTROL_CHROME?{executablePath:process.env.CUNTROL_CHROME}:{})});
 const page=await browser.newPage({viewport:{width:1200,height:900},hasTouch:true});
 const errors=[];page.on('pageerror',error=>errors.push(error.message));
 await page.setContent(`<style>body{margin:0;padding:30px;font:14px sans-serif}.graph-container{position:relative;width:1000px}.graph-container svg{display:block;width:1000px;height:600px;touch-action:none}.graph-controls{height:32px}.graph-node text{font-size:12px}.graph-hit,.graph-label-hit{fill:transparent}.graph-node:focus{outline:none}</style><div id="graph" class="graph-container"><div class="graph-controls"><button data-graph="in">+</button><button data-graph="out">-</button><button data-graph="reset">Fit</button><button data-graph="expand">Expand</button><span class="graph-zoom"></span></div><svg><g class="graph-layer"></g></svg><span class="graph-selection"></span><button class="graph-show-project" hidden>Project</button></div>`);
 await page.evaluate(()=>{window.isDueCritical=()=>false;window.isWorking=()=>false;window.nodeSymbol=(_c,project)=>project?'project':'task';window.symbolPaths={task:'M0-4v8',project:'M-4 0h8'};window.symbolLabels={task:'Task',project:'Project'};window.runtimeState=()=>null;window.runtimeLabel=()=>'';window.opened=[];window.fixture=[
  {id:'project:alpha',kind:'Project',project:'Alpha',title:'Alpha',visibility:'team',status:'To-Do'},
  {id:'task:one',kind:'Execution',project:'Alpha',title:'First task',visibility:'team',status:'To-Do'},
  {id:'task:two',kind:'Execution',project:'Beta',title:'Second task',visibility:'team',status:'To-Do'}];});
 await page.addScriptTag({path:path.resolve(__dirname,'../cuntrol/web/graph.js')});
 await page.evaluate(()=>{window.originalGraphMarkup=document.querySelector('#graph').innerHTML;window.unmountGraph=mountGraph(document.querySelector('#graph'),fixture,id=>opened.push(id),()=>{},'gesture-test');});
 await page.waitForFunction(()=>document.querySelector('.graph-layer').getAttribute('transform'));
 const settle=()=>page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
 await settle();
 const camera=()=>page.locator('.graph-layer').evaluate(el=>{const m=el.transform.baseVal.consolidate().matrix;return{x:m.e,y:m.f,zoom:m.a};});
 const svg=page.locator('#graph>svg'),bounds=await svg.boundingBox(),anchor={x:380,y:300};
 const wheel=options=>svg.evaluate((el,{options,anchor})=>{const b=el.getBoundingClientRect(),event=new WheelEvent('wheel',{bubbles:true,cancelable:true,clientX:b.x+anchor.x,clientY:b.y+anchor.y,...options});el.dispatchEvent(event);return event.defaultPrevented;},{options,anchor});
 const assertPan=async(options,dx,dy,label)=>{const before=await camera();assert.equal(await wheel(options),true,'Graph wheel default must be prevented');const after=await camera();close(after.zoom,before.zoom,label+' zoom');close(after.x,before.x-dx,label+' x');close(after.y,before.y-dy,label+' y');};
 await assertPan({deltaX:48,deltaY:76},48,76,'Diagonal trackpad scroll');
 await assertPan({deltaY:-51},0,-51,'Ordinary vertical wheel');
 await assertPan({deltaX:-64},-64,0,'Horizontal scroll');
 await assertPan({deltaY:3,deltaMode:1},0,48,'Line wheel normalization');
 await assertPan({deltaX:.2,deltaY:.1,deltaMode:2},200,60,'Page wheel normalization');
 await assertPan({deltaY:24,shiftKey:true},24,0,'Shift wheel horizontal pan');
 // Exercise a browser-generated wheel event as well as deterministic delta modes.
 await page.mouse.move(bounds.x+anchor.x,bounds.y+anchor.y);
 let before=await camera();await page.mouse.wheel(23,41);await settle();let after=await camera();
 close(after.x,before.x-23,'Native wheel x');close(after.y,before.y-41,'Native wheel y');close(after.zoom,before.zoom,'Native wheel must not zoom');
 assert.equal(await page.evaluate(()=>window.scrollY),0,'Canvas wheel scrolled the document');

 before=await camera();await wheel({ctrlKey:true,deltaY:-80});after=await camera();
 close(after.zoom,before.zoom*Math.exp(80*.003),'Trackpad pinch zoom must run at twice the previous exponent');
 close((anchor.x-after.x)/after.zoom,(anchor.x-before.x)/before.zoom,'Wheel pinch x anchor');
 close((anchor.y-after.y)/after.zoom,(anchor.y-before.y)/before.zoom,'Wheel pinch y anchor');
 await wheel({ctrlKey:true,deltaY:80});let inverse=await camera();
 close(inverse.zoom,before.zoom,'Reverse pinch zoom');close(inverse.x,before.x,'Reverse pinch anchor x');close(inverse.y,before.y,'Reverse pinch anchor y');
 await page.locator('[data-graph="in"]').click();after=await camera();close(after.zoom,before.zoom*1.25,'Zoom button factor unchanged');
 await page.locator('[data-graph="out"]').click();after=await camera();close(after.zoom,before.zoom,'Zoom out factor unchanged');

 // Ordinary background drag must still pan and must not open a card.
 before=await camera();await page.mouse.move(bounds.x+940,bounds.y+550);await page.mouse.down();await page.mouse.move(bounds.x+972,bounds.y+572);await page.mouse.up();after=await camera();
 close(after.x,before.x+32,'Background drag x');close(after.y,before.y+22,'Background drag y');close(after.zoom,before.zoom,'Background drag zoom');
 assert.deepEqual(await page.evaluate(()=>opened),[]);
 // Camera survives the same mount/unmount path used when leaving and returning.
 const saved=await camera();await page.evaluate(()=>{unmountGraph();document.querySelector('#graph').innerHTML=originalGraphMarkup;window.unmountGraph=mountGraph(document.querySelector('#graph'),fixture,id=>opened.push(id),()=>{},'gesture-test');});await settle();
 after=await camera();close(after.x,saved.x,'Restored pan x');close(after.y,saved.y,'Restored pan y');close(after.zoom,saved.zoom,'Restored zoom');

 await page.locator('[data-graph="reset"]').click();await settle();
 const cdp=await page.context().newCDPSession(page),center={x:bounds.x+460,y:bounds.y+340};
 const touches=(radius,dx=0,dy=0)=>[{x:center.x-radius+dx,y:center.y+dy,id:1},{x:center.x+radius+dx,y:center.y+dy,id:2}];
 before=await camera();
 await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:touches(40)});
 await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:touches(50)});await settle();after=await camera();
 close(after.zoom,before.zoom*(50/40)**2,'Touch pinch zoom is doubled in logarithmic scale');
 const localCenter={x:center.x-bounds.x,y:center.y-bounds.y};
 close((localCenter.x-after.x)/after.zoom,(localCenter.x-before.x)/before.zoom,'Touch pinch x anchor');
 close((localCenter.y-after.y)/after.zoom,(localCenter.y-before.y)/before.zoom,'Touch pinch y anchor');
 const pinched=after;await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:touches(50,20,15)});await settle();after=await camera();
 close(after.zoom,pinched.zoom,'Two finger pan retains pinch zoom');close(after.x,pinched.x+20,'Two finger pan x');close(after.y,pinched.y+15,'Two finger pan y');
 await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
 await wheel({ctrlKey:true,deltaY:-1e5});close((await camera()).zoom,3,'Upper zoom bound');
 await wheel({ctrlKey:true,deltaY:1e5});close((await camera()).zoom,.08,'Lower zoom bound');
 await page.locator('[data-graph="reset"]').click();await settle();
 const node=page.locator('[data-node="card:task:one"]');await node.focus();await node.press('Enter');
 assert.deepEqual(await page.evaluate(()=>opened),['task:one'],'Keyboard node activation must remain available');
 assert.deepEqual(errors,[],'Graph gestures raised browser errors');
 console.log(JSON.stringify({passed:true,checks:['two-axis wheel pan','line/page and Shift wheel','Ctrl+wheel pinch twice speed and stable anchor','unchanged buttons and drag','camera restoration','native touch pinch twice speed and moving midpoint','zoom bounds and keyboard activation'],pageErrors:errors}));
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();});
