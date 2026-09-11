// Isolated browser regression: all machine readings are synthetic, no remote probe.
const {chromium}=require('playwright');
const fs=require('node:fs');
const os=require('node:os');
const path=require('node:path');
const {spawn}=require('node:child_process');
const root=path.resolve(__dirname,'..'),state=fs.mkdtempSync(path.join(os.tmpdir(),'cuntrol-machines-'));
const port=Number(process.env.CUNTROL_TEST_PORT||18993);
const server=spawn('python3',['-m','cuntrol.server','--config','examples/demo.json','--state',state,'--port',String(port)],{cwd:root,stdio:['ignore','pipe','pipe']});
const ready=new Promise((resolve,reject)=>{const timeout=setTimeout(()=>reject(Error('Server startup timeout')),10000);server.stdout.once('data',()=>{clearTimeout(timeout);resolve();});server.once('exit',code=>{clearTimeout(timeout);reject(Error('Server exited: '+code));});});
let browser;
(async()=>{
 await ready;
 browser=await chromium.launch({headless:true,...(process.env.CUNTROL_CHROME?{executablePath:process.env.CUNTROL_CHROME}:{})});
 const page=await browser.newPage({viewport:{width:1440,height:1040}}),errors=[];
 page.on('pageerror',error=>errors.push(error.message));
 const gib=1073741824,observed=new Date().toISOString();
 const unavailable={id:'unavailable',name:'Cluster offline',role:'cluster',state:'unavailable',observed_at:null,cpu_mhz:null,cpu_cores:null,temperature_c:null,load:null,memory:null,swap:null,unavailable_reason:'Messquelle nicht erreichbar'};
 const partial={id:'partial',name:'Cluster 1',role:'cluster',state:'partial',observed_at:observed,cpu_mhz:2300,cpu_mhz_kind:'reported',cpu_cores:4,cpu_percent:26.5,temperature_c:null,load:null,memory:{used_bytes:10*gib,total_bytes:16*gib},swap:{used_bytes:gib,total_bytes:4*gib},unavailable_reason:'Virtuelle Maschine ohne Temperatursensor und Lastdurchschnitt'};
 const local={id:'nuc',name:'NUC',role:'local',state:'ok',observed_at:observed,cpu_mhz:2450,cpu_mhz_kind:'current',cpu_cores:8,cpu_percent:18.5,temperature_c:56.25,load:[1.25,0.5,0],memory:{used_bytes:8*gib,total_bytes:32*gib},swap:{used_bytes:0,total_bytes:0},unavailable_reason:null};
 const stale={id:'stale',name:'Cluster 2',role:'cluster',state:'stale',observed_at:observed,cpu_mhz:850,cpu_cores:2,cpu_percent:72,temperature_c:41,load:[4,3,2],memory:null,swap:null,unavailable_reason:'Messung veraltet'};
 const fixture={enabled:true,interval_seconds:15,machines:[unavailable,partial,local,stale],cluster:{nodes:[{id:'partial',name:'Talos · Control plane',ready:true,disk_pressure:false,memory_pressure:false,pid_pressure:false,schedulable:true},{id:'stale',name:'Talos · Worker',ready:true,disk_pressure:false,memory_pressure:false,pid_pressure:false,schedulable:true}],workload_state:'ok',workloads:[]}};
 let reads=0,mode='ok';
 await page.route('**/api/machines',route=>{reads++;if(mode==='hanging')return;if(mode==='offline')return route.abort('failed');if(mode==='unauthorized')return route.fulfill({status:401,json:{error:'Authentication required'}});return route.fulfill({json:fixture});});
 await page.goto(`http://127.0.0.1:${port}/`);
 await page.locator('#login').waitFor({state:'visible'});
 await page.evaluate(()=>machineTelemetry.start());
 if(reads||await page.locator('#machine-telemetry').isVisible())throw Error('Machine telemetry starts before authentication');
 await page.locator('#access').fill(fs.readFileSync(path.join(state,'access-token'),'utf8').trim());
 await page.getByRole('button',{name:'Arbeitsraum öffnen'}).click();
 await page.locator('#machine-rows tr[data-machine-id="nuc"]').waitFor();
 const row=id=>page.locator(`#machine-rows tr[data-machine-id="${id}"]`);
 const order=await page.locator('#machine-rows tr').evaluateAll(rows=>rows.map(row=>row.dataset.machineId));
 if(JSON.stringify(order)!==JSON.stringify(['nuc','unavailable','partial','stale']))throw Error('Local NUC is not first, with cluster machines below');
 if(!await page.locator('#workspace').evaluate(workspace=>workspace.firstElementChild.id==='machine-telemetry'))throw Error('Machine panel is not at the top of the authenticated workspace');
 if(await page.locator('.machine-table thead th[scope="col"]').count()!==7||await page.locator('.machine-table tbody th[scope="row"]').count()!==4)throw Error('Machine overview lacks table headers');
 const expectText=async(locator,text)=>{if(!(await locator.innerText()).includes(text))throw Error(`Missing machine value: ${text}`);};
 await expectText(row('nuc').locator('[data-measure="cpu"]'),'2,45 GHz');
 await expectText(row('nuc').locator('[data-measure="cpu"]'),'Ø aktuell');
 await expectText(row('nuc').locator('[data-measure="temperature"]'),'56,3 °C');
 await expectText(row('nuc').locator('[data-measure="cpu-usage"]'),'18,5 %');
 const cpuMeter=await row('nuc').locator('[data-measure="cpu-usage"] meter').evaluate(m=>({value:m.value,max:m.max,label:m.getAttribute('aria-label')}));
 if(cpuMeter.value!==18.5||cpuMeter.max!==100||!cpuMeter.label.includes('CPU-Auslastung'))throw Error('CPU utilization meter lacks truthful accessible values');
 await expectText(row('nuc').locator('[data-measure="load"]'),'1,25 / 0,50 / 0,00');
 await expectText(row('nuc').locator('[data-measure="load"]'),'8 logische Kerne');
 await expectText(row('nuc').locator('[data-measure="memory"]'),'8,00 / 32,00 GiB');
 await expectText(row('nuc').locator('[data-measure="swap"]'),'Aus');
 if(await row('nuc').locator('[data-measure="swap"] meter').count())throw Error('Disabled swap rendered a capacity meter');
 const meter=await row('nuc').locator('[data-measure="memory"] meter').evaluate(m=>({value:m.value,max:m.max,label:m.getAttribute('aria-label')}));
 if(meter.value!==8*gib||meter.max!==32*gib||!meter.label.includes('RAM'))throw Error('RAM capacity meter lacks truthful accessible values');
 await expectText(row('partial').locator('[data-measure="cpu"]'),'Gemeldet');
 if(!await row('partial').locator('[data-measure="cpu"] small').getAttribute('title').then(t=>t.includes('kein aktueller Messwert')))throw Error('Reported CPU clock claims a current average');
 await expectText(row('partial').locator('[data-measure="cpu-usage"]'),'26,5 %');
 if(await row('partial').locator('[data-measure="load"] .machine-missing').innerText()!=='—')throw Error('CPU utilization masquerades as a load average');
 await expectText(row('partial').locator('[data-measure="swap"]'),'1,00 / 4,00 GiB');
 await page.locator('#cluster-overview summary').click();
 const clusterNode=id=>page.locator(`[data-cluster-node="${id}"]`);
 await expectText(clusterNode('partial'),'26,5 %');
 await expectText(clusterNode('partial'),'10,00 / 16,00 GiB');
 await expectText(clusterNode('partial'),'1,00 / 4,00 GiB');
 await expectText(clusterNode('stale'),'4,00 / 3,00 / 2,00');
 if(await clusterNode('partial').locator('.cluster-metric meter').count()!==3)throw Error('Expanded cluster node lacks CPU, RAM or swap utilization bars');
 if(await clusterNode('partial').locator('.cluster-check').count()!==5)throw Error('Expanded utilization replaced node health checks');
 if(process.env.CUNTROL_FOCUSED_CLUSTER==='1'){
  if(errors.length)throw Error(errors.join('; '));
  console.log(JSON.stringify({passed:true,checks:['expanded node CPU, RAM, swap and 1/5/15 load','health checks retained'],pageErrors:errors}));
  return;
 }
 await expectText(row('stale').locator('[data-measure="cpu"]'),'850 MHz');
 if(await row('stale').getAttribute('data-machine-state')!=='stale')throw Error('Stale measurement lacks its visible status');
 for(const measure of ['cpu','temperature','cpu-usage','load','memory','swap']){
  if(await row('unavailable').locator(`[data-measure="${measure}"] .machine-missing`).innerText()!=='—')throw Error(`Unavailable ${measure} is displayed as a number`);
 }
 if(await row('unavailable').locator('time').count())throw Error('Unavailable machine invents an observation timestamp');
 const time=row('nuc').locator('time');
 if(await time.getAttribute('datetime')!==new Date(observed).toISOString()||!await time.getAttribute('title').then(title=>title.includes(String(new Date(observed).getFullYear()))))throw Error('Machine timestamp lacks its exact date tooltip');
 const beforePolling=reads;await page.evaluate(()=>{machineTelemetry.start();machineTelemetry.start();});
 if(reads!==beforePolling)throw Error('Repeated authenticated refresh creates extra pollers');
 await page.waitForResponse(response=>response.url().endsWith('/api/machines'));
 if(reads!==beforePolling+1)throw Error('Telemetry does not poll once per configured interval');
 await page.evaluate(()=>machineTelemetry.refresh());

 // Isolated refresh updates values without replacing the board, graph, or open composer.
 await page.getByRole('button',{name:'Graph',exact:true}).click();
 await page.locator('.graph-node').first().waitFor();
 await page.locator('[data-graph="in"]').click();
 const graph=await page.evaluate(()=>{window.__machineGraph=document.querySelector('.graph-container');window.__machineBoard=document.querySelector('#board');const rect=window.__machineGraph.getBoundingClientRect();return {nodes:[...document.querySelectorAll('.graph-node')].map(n=>n.getAttribute('transform')),camera:document.querySelector('.graph-layer').getAttribute('transform'),rect:{x:rect.x,y:rect.y,width:rect.width,height:rect.height}};});
 local.cpu_mhz=3210;local.temperature_c=60;local.memory.used_bytes=9*gib;
 await page.evaluate(()=>machineTelemetry.refresh());
 const after=await page.evaluate(()=>{const rect=document.querySelector('.graph-container').getBoundingClientRect();return {same:window.__machineGraph===document.querySelector('.graph-container')&&window.__machineBoard===document.querySelector('#board'),nodes:[...document.querySelectorAll('.graph-node')].map(n=>n.getAttribute('transform')),camera:document.querySelector('.graph-layer').getAttribute('transform'),rect:{x:rect.x,y:rect.y,width:rect.width,height:rect.height}};});
 if(!after.same||JSON.stringify(graph.nodes)!==JSON.stringify(after.nodes)||graph.camera!==after.camera||JSON.stringify(graph.rect)!==JSON.stringify(after.rect))throw Error('Telemetry update replaced or reflowed the graph');
 await expectText(row('nuc').locator('[data-measure="cpu"]'),'3,21 GHz');
 await page.getByRole('button',{name:'Für mich'}).click();
 await page.locator('#board .card .open').first().click();
 await page.locator('#reply').fill('Entwurf bleibt bei Maschinenupdates erhalten');
 await page.evaluate(()=>{window.__machineReply=document.querySelector('#reply');window.__machineDetail=document.querySelector('#detail-body');});
 local.temperature_c=61;await page.evaluate(()=>machineTelemetry.refresh());
 if(await page.locator('#reply').inputValue()!=='Entwurf bleibt bei Maschinenupdates erhalten'||!await page.evaluate(()=>document.querySelector('#reply')===window.__machineReply&&document.querySelector('#detail-body')===window.__machineDetail&&document.activeElement===window.__machineReply))throw Error('Telemetry update disrupted a card draft or focus');
 await page.locator('#reply').press('Escape');
 for(const view of ['kanban','projects','answered','changes','mindmap','inbox']){
  await page.evaluate(view=>navigate(view),view);
  if(!await page.locator('#machine-telemetry').isVisible())throw Error(`Machine panel disappears in ${view}`);
 }
 fs.mkdirSync(path.join(root,'output'),{recursive:true});
 const backgrounds=[];
 for(const dark of [true,false]){
  await page.evaluate(dark=>document.body.classList.toggle('dark',dark),dark);
  backgrounds.push(await page.locator('#machine-telemetry').evaluate(panel=>getComputedStyle(panel).backgroundColor));
  await page.screenshot({path:path.join(root,`output/machines-${dark?'dark':'light'}.png`),fullPage:true});
 }
 if(backgrounds[0]===backgrounds[1])throw Error('Machine panel ignores the selected theme');
 await page.setViewportSize({width:375,height:812});
 if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error('Machine table overflows the mobile page');
 const machineScroll=page.locator('#machine-telemetry > .machine-scroll');
 const mobile=await machineScroll.evaluate(scroll=>({scrolls:scroll.scrollWidth>scroll.clientWidth,heights:[...scroll.querySelectorAll('tbody tr')].map(row=>row.getBoundingClientRect().height)}));
 if(!mobile.scrolls||mobile.heights.some(height=>height>80)||await page.locator('#machine-rows tr').count()!==4)throw Error('Mobile machines became tall stacked cards');
 await machineScroll.evaluate(scroll=>{scroll.scrollLeft=scroll.scrollWidth;});
 if(!await machineScroll.evaluate(scroll=>scroll.scrollLeft>0))throw Error('Machine table cannot scroll independently');
 if(!await row('nuc').locator('th').evaluate(th=>Math.abs(th.getBoundingClientRect().left-document.querySelector('#machine-telemetry > .machine-scroll').getBoundingClientRect().left)<2))throw Error('Machine name disappears while reading right-hand metrics on mobile');
 await page.screenshot({path:path.join(root,'output/machines-mobile.png'),fullPage:true});

 local.observed_at=new Date(Date.now()-120000).toISOString();await page.evaluate(()=>machineTelemetry.refresh());
 if(await row('nuc').getAttribute('data-machine-state')!=='stale')throw Error('Old API measurement is labeled current');
 local.observed_at=observed;await page.evaluate(()=>machineTelemetry.refresh());
 mode='hanging';const timeoutStarted=Date.now();await page.evaluate(()=>machineTelemetry.refresh());
 if(Date.now()-timeoutStarted>12000||await row('nuc').getAttribute('data-machine-state')!=='stale')throw Error('Hung telemetry request does not time out with a stale cached reading');
 mode='offline';await page.evaluate(()=>machineTelemetry.refresh());
 await expectText(page.locator('#machine-sync'),'Verbindung unterbrochen');
 if(await row('nuc').getAttribute('data-machine-state')!=='stale'||await row('nuc').locator('time').getAttribute('datetime')!==new Date(observed).toISOString())throw Error('Offline reading looks fresh or loses its original observation time');
 await expectText(row('nuc').locator('[data-measure="cpu"]'),'3,21 GHz');
 await expectText(row('nuc').locator('[data-measure="cpu"]'),'Ø letzte Messung');
 mode='ok';fixture.enabled=false;fixture.machines=[];await page.evaluate(()=>machineTelemetry.refresh());
 if(await page.locator('#machine-telemetry').isVisible()||await page.locator('#machine-rows tr').count())throw Error('Disabled machine telemetry shows fabricated readings');
 fixture.enabled=true;fixture.machines=[local];await page.evaluate(()=>machineTelemetry.refresh());
 mode='unauthorized';await page.evaluate(()=>machineTelemetry.refresh());
 const stoppedReads=reads;await page.evaluate(()=>machineTelemetry.refresh());
 if(await page.locator('#machine-telemetry').isVisible()||reads!==stoppedReads)throw Error('Telemetry remains visible or keeps polling after authentication failure');
 if(errors.length)throw Error(errors.join('; '));
 console.log(JSON.stringify({passed:true,checks:['authenticated independent polling','NUC first and one semantic row per machine','current and reported clock, temperature, 1/5/15 load, GiB meters','missing versus zero swap and separately labeled CPU utilization','stale/offline and exact timestamps','all views, dark/light, compact mobile scrolling','graph identity/camera/layout and draft/focus preserved','disabled and unauthorized cleanup'],pageErrors:errors}));
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{
 await browser?.close();
 if(server.exitCode===null){const stopped=new Promise(resolve=>server.once('exit',resolve));server.kill('SIGTERM');await stopped;}
 fs.rmSync(state,{recursive:true,force:true});
});
