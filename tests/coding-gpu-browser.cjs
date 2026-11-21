// Synthetic browser acceptance: all coding APIs, IDE and notifications mocked.
// No real GPU/order/extension/inference/OS notification is dispatched.
const { chromium } = require('/home/veit/git/FanClave/node_modules/playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
(async () => {
 const origin=process.env.CODING_TEST_ORIGIN || 'http://127.0.0.1:18882';
 const ideOrigin=new URL(origin).protocol==='https:' ? `https://${new URL(origin).hostname}:9443/` : 'http://127.0.0.1:18946/';
 const browser = await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || '/home/veit/.cache/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-linux64/chrome-headless-shell'});
 try {
  const context = await browser.newContext({viewport:{width:1440,height:1100},colorScheme:'light'});
  await context.addInitScript(() => {
   window.__notifications=[];
   class FakeNotification {static permission='default';static async requestPermission(){return this.permission='granted';}}
   window.Notification=FakeNotification;
   Object.defineProperty(navigator,'serviceWorker',{value:{register:async()=>{},ready:Promise.resolve({showNotification:async(title,options)=>{window.__notifications.push({title,...options});}})}});
  });
  let state={state:'idle',ready:false}, starts=0, extendsCount=0, ideCalls=0;
  // HTTPS domain fixtures use the actual source assets, with no real DNS or
  // provider requests. API routes below take precedence over this static route.
  if(origin.startsWith('https:')) await context.route(origin+'/**',r=>{
   const name=new URL(r.request().url()).pathname.slice(1);
   const file=({'coding-gpu':'coding-gpu.html','coding-gpu-wait':'coding-gpu-wait.html'})[name] || name;
   if(!/^[\w.-]+$/.test(file)) return r.fulfill({status:404,body:''});
   const mime=file.endsWith('.js')?'text/javascript':file.endsWith('.css')?'text/css':'text/html';
   return r.fulfill({contentType:mime,body:fs.readFileSync(path.resolve(__dirname,'../cuntrol/web',file))});
  });
  await context.route(ideOrigin+'**',r=>r.fulfill({contentType:'text/html',body:'<title>Synthetic IDE</title><h1>OpenCode fixture</h1>'}));
  await context.route('**/api/coding-gpu**',async route=>{
   const req=route.request(),action=new URL(req.url()).pathname.split('/').at(-1);let data;
   if(req.method()==='GET')data={status:state,csrf:'fixture'};
   else {
    assert.equal(req.headers()['x-cuntrol-csrf'],'fixture');const body=req.postDataJSON();
    if(action==='quote')data={id:'fixture-offer',max_usd_hour:5.31,gpu_usd_hour:5.29,storage_usd_hour:.01945,minutes:60,license:'https://huggingface.co/Qwen/Qwen3-Coder-Next-FP8'};
    else if(action==='start'){assert.equal(body.quote_id,'fixture-offer');assert.equal(body.max_usd_hour,5.31);starts++;state={state:'running',pod_id:'fixture-one',ready:false,can_extend:true,max_usd_hour:5.31,started:Date.now()/1000,deadline:Date.now()/1000+3600};data=state;}
    else if(action==='extend'){assert.equal(body.minutes,15);assert.equal(body.expected_deadline,state.deadline);assert.equal(body.expected_pod_id,state.pod_id);assert.equal(body.max_usd_hour,5.31);extendsCount++;state={...state,deadline:state.deadline+900};data=state;}
    else if(action==='ide'){assert.equal(body.directory,'/home/veit/git');ideCalls++;data={url:'http://127.0.0.1:18946/'};}
    else if(action==='chat')data={answer:'<script>must remain plain text</script>\n```rust\nfn main() {}\n```'};
    else if(action==='stop'){state={...state,state:'stopped',ready:false,can_extend:false};data=state;}
    else throw Error('Unexpected synthetic API '+action);
   }
   await route.fulfill({json:data});
  });
  const page=await context.newPage(),errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.goto(origin+'/coding-gpu');
  await page.locator('#notifications').click();
  await page.getByRole('button',{name:'Benachrichtigungen ausschalten'}).waitFor();
  await page.locator('#quote-button').click();await page.getByRole('button',{name:'Für max. $5.31/h starten',exact:true}).waitFor();assert.equal(starts,0);
  const waitingPromise=page.waitForEvent('popup');await page.locator('#start').click();const waiting=await waitingPromise;await waiting.waitForURL('**/coding-gpu-wait');
  await waiting.getByRole('heading',{name:'Das Modell startet.'}).waitFor();assert.equal(starts,1);assert.equal(ideCalls,0);
  await page.locator('#extend-minutes').selectOption('15');await page.locator('#extend').click();await page.waitForFunction(()=>!document.getElementById('extend').disabled);assert.equal(extendsCount,1);
  assert.match(await page.locator('#extend-estimate').textContent(),/Sekundengenau/);
  state={...state,ready:true};await page.evaluate(()=>refresh());await waiting.waitForURL(ideOrigin);
  await page.waitForFunction(()=>window.__notifications.length===1);assert.equal(ideCalls,1);
  await page.evaluate(()=>refresh());assert.equal(await page.evaluate(()=>window.__notifications.length),1);assert.equal(ideCalls,1);
  await page.locator('#prompt').fill('Write Rust');await page.locator('#send').click();await page.getByText('<script>must remain plain text</script>',{exact:false}).waitFor();assert.equal(await page.locator('#conversation script').count(),0);
  await page.reload();await page.getByText('Modell bereit',{exact:true}).waitFor();await page.evaluate(()=>refresh());assert.equal(await page.evaluate(()=>window.__notifications.length),0);assert.equal(ideCalls,1);
  fs.mkdirSync(path.resolve(__dirname,'../output'),{recursive:true});
  await page.screenshot({path:path.resolve(__dirname,'../output/coding-gpu-active-light.png'),fullPage:true});
  await page.emulateMedia({colorScheme:'dark'});await page.setViewportSize({width:390,height:844});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await page.screenshot({path:path.resolve(__dirname,'../output/coding-gpu-active-mobile-dark.png'),fullPage:true});
  await page.emulateMedia({colorScheme:'light'});await page.setViewportSize({width:1440,height:1100});
  // Blocked popup: IDE still has an explicit usable link; no repeated opening.
  await page.evaluate(()=>{window.open=()=>null;});await page.locator('#ide').click();await page.locator('#ide-ready-link').waitFor({state:'visible'});assert.equal(ideCalls,2);assert.equal(await page.locator('#ide-ready-link').getAttribute('href'),ideOrigin);
  await page.evaluate(()=>{Notification.permission='denied';});await page.evaluate(()=>refresh());assert(await page.locator('#notifications').isDisabled());
  await page.locator('#stop').click();await page.getByText('Gestoppt',{exact:true}).waitFor();assert(await page.locator('#send').isDisabled());assert(await page.locator('#extension').isHidden());
  fs.mkdirSync(path.resolve(__dirname,'../output'),{recursive:true});await page.screenshot({path:path.resolve(__dirname,'../output/coding-gpu-light.png'),fullPage:true});
  await page.emulateMedia({colorScheme:'dark'});assert.equal(await page.evaluate(()=>getComputedStyle(document.body).backgroundColor),'rgb(14, 21, 23)');await page.setViewportSize({width:390,height:844});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));await page.screenshot({path:path.resolve(__dirname,'../output/coding-gpu-mobile-dark.png'),fullPage:true});
  assert.deepEqual(errors,[]);await waiting.close();console.log('Passed: fractional extension, delayed readiness notification once across refresh/reload, denied permission, reserved IDE tab and blocked-popup link, safe chat, stop, system theme/mobile. Real provider writes: 0.');
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exit(1);});
