// Real widget and HTTP against synthetic profiles only; never reaches a provider.
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const fs=require('node:fs'),path=require('node:path'),http=require('node:http');
const web=path.resolve(__dirname,'../cuntrol/web'),posts=[],errors=[];
const now=new Date(),future=new Date(now.getTime()+86400000).toISOString();
const make=(i,remaining=1,credits=2)=>({account_ref:'account-'+i,runtime_ref:'profile-'+i,identity_state:'observed',profile_state:'active',provider_snapshot:{state:'observed',observed_at:now.toISOString(),buckets:[{limit_id:'codex',window:'primary',state:'observed',remaining_percent:remaining,resets_at:future}],reset_credits:{available_count:credits}}});
const accounts=Array.from({length:12},(_,i)=>make(i+1,i===0?50:1,i===1?0:2));
accounts[3].provider_snapshot.observed_at=new Date(now.getTime()-121000).toISOString();
accounts[2].provider_snapshot.buckets[0].remaining_percent=90;
accounts[2].provider_snapshot.buckets.push({...accounts[2].provider_snapshot.buckets[0],window:'secondary',remaining_percent:0.5});
accounts[5].provider_snapshot.observed_at=future;
accounts[6].provider_snapshot.buckets[0].resets_at=new Date(now.getTime()-1000).toISOString();
accounts[7].provider_snapshot.reset_credits.available_count=0.5;
const payload={enabled:true,state:'ok',interval_seconds:300,freshness:{state:'fresh',observed_at:now.toISOString()},coverage:{accounts_expected:12,accounts_observed:12},policy:{account_policies:[{runtime_ref:'profile-3',account_ref:'account-3',reset_state:'reset_confirmation_required',switch_state:'unsupported_no_safe_activation',switch_candidates:[{runtime_ref:'profile-1',account_ref:'account-1',remaining_percent:50}]}]},accounts,history:{buckets:[]}};
const control={enabled:true,switch_ready:false,switch_reason:'App und Worker benötigen noch ihre Konto-Aktivierung.',profiles:accounts.map(a=>({ref:a.runtime_ref}))};
let rejectFirst=true;
const server=http.createServer(async(req,res)=>{
 const pathname=new URL(req.url,'http://127.0.0.1').pathname;
 const json=(value,status=200)=>{res.writeHead(status,{'Content-Type':'application/json'});res.end(JSON.stringify(value));};
 if(pathname==='/api/usage')return json(payload);
 if(pathname==='/api/usage/control'){
  if(req.method==='GET')return json(control);
  let raw='';for await(const chunk of req)raw+=chunk;
  const body=JSON.parse(raw);posts.push(body);
  if(body.action==='confirm_reset'&&rejectFirst){rejectFirst=false;return json({error:'Synthetisch: Verbindung unterbrochen.'},500);}
  if(body.action==='add_profile'){control.profiles.push({ref:body.ref});return json({ok:true,state:'registered',ref:body.ref});}
  if(body.action==='activate'){control.profiles.forEach(p=>p.active=p.ref===body.ref);control.activation={state:'active',from_ref:control.active_ref,to_ref:body.ref,reason:''};control.active_ref=body.ref;return json({ok:true,state:'active',action_id:body.action_id,to_ref:body.ref});}
  return json({ok:true,state:'confirmed',action_id:body.action_id});
 }
 if(pathname==='/usage.js'||pathname==='/style.css'){
  res.writeHead(200,{'Content-Type':pathname.endsWith('.js')?'text/javascript; charset=utf-8':'text/css; charset=utf-8'});return res.end(fs.readFileSync(path.join(web,pathname.slice(1))));
 }
 if(pathname==='/'){
  res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'});return res.end(`<!doctype html><html lang="de"><head><link rel="stylesheet" href="/style.css"></head><body><main id="workspace"><section id="usage-panel"><div id="usage-compact"></div><div id="usage-coverage"></div><div id="usage-alert"></div><div id="usage-summary"></div><div id="usage-sync"></div><div id="usage-history-content"></div></section></main><script>window.cuntrolApi=async(path,body)=>{const r=await fetch('/api/'+path,{method:body?'POST':'GET',headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});const value=await r.json();if(!r.ok)throw Error(value.error);return value;};</script><script src="/usage.js"></script><script>usageTelemetry.start();</script></body></html>`);
 }
 res.writeHead(404);res.end();
});
let browser,debugPage;
(async()=>{
 await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
 browser=await chromium.launch({headless:true,...(process.env.CUNTROL_CHROME?{executablePath:process.env.CUNTROL_CHROME}:{})});
 const page=debugPage=await browser.newPage({viewport:{width:1280,height:960}});
 page.on('pageerror',error=>errors.push(error.message));
 await page.goto('http://127.0.0.1:'+server.address().port);
 await page.locator('[data-usage-reset="account-12"]').waitFor();
 assert.equal(await page.locator('[data-usage-reset]').count(),12);
 for(const i of [1,2,4,6,7,8])assert.equal(await page.locator(`[data-usage-reset="account-${i}"]`).isDisabled(),true);
 assert.equal(await page.locator('[data-usage-reset="account-3"]').isEnabled(),true);
 assert.equal(await page.locator('.usage-compact-account').nth(2).locator('b').innerText(),'0,5 %');
 assert.match(await page.locator('#usage-controls').innerText(),/App und Worker benötigen noch ihre Konto-Aktivierung/);
 assert.equal(await page.locator('button').filter({hasText:/wechsel/i}).count(),0);
 assert.match(await page.locator('[data-account="account-3"]').innerText(),/profile-1 \(50 %\)/);
 await page.locator('[data-usage-reset="account-3"]').click();
 await page.getByRole('alert').filter({hasText:'Synthetisch: Verbindung unterbrochen.'}).waitFor();
 await page.locator('[data-usage-reset="account-3"]').click();
 await page.locator('[data-control-message]').filter({hasText:'Bestätigt – Ausführung wird geprüft.'}).waitFor();
 assert.equal(posts.length,2);assert.equal(posts[0].action_id,posts[1].action_id);
 assert.equal(posts[1].confirm_one_credit,true);assert.equal(posts[1].runtime_ref,'profile-3');assert.equal(posts[1].account_ref,'account-3');
 assert.match(posts[1].action_id,/^[0-9a-f-]{36}$/);
 assert.equal(await page.locator('[data-usage-reset="account-3"]').isDisabled(),true);
 assert.doesNotMatch(await page.locator('#usage-panel').innerText(),/Reset ausgeführt|Reset completed/);
 await page.getByLabel('Profilname',{exact:true}).fill('konto-13');
 await page.getByLabel('Vollständiger Codex-Profilordner',{exact:true}).fill('/synthetic/codex-profile-13');
 await page.evaluate(()=>usageTelemetry.refresh());
 assert.equal(await page.getByLabel('Profilname',{exact:true}).inputValue(),'konto-13');
 await page.getByRole('button',{name:'Konto einbinden',exact:true}).click();
 await page.locator('[data-control-message]').filter({hasText:'Konto eingebunden.'}).waitFor();
 assert.equal(posts[2].action,'add_profile');assert.equal(posts[2].codex_home,'/synthetic/codex-profile-13');
 assert.equal(await page.locator('input[type=password]').count(),0);
 Object.assign(control,{switch_ready:true,switch_reason:'',auto_switch:true,active_ref:'profile-3'});control.profiles.forEach(p=>p.active=p.ref==='profile-3');
 await page.evaluate(()=>usageTelemetry.refresh());
 await page.locator('[data-control-heading]').filter({hasText:'Kontowechsel bereit'}).waitFor();
 assert.match(await page.locator('[data-control-reason]').innerText(),/Aktives Profil: profile-3 · wechselt bei erschöpftem Konto automatisch/);
 assert.equal(await page.locator('[data-usage-activate="profile-3"]').count(),0);
 await page.locator('[data-usage-activate="profile-1"]').click();
 await page.locator('[data-control-message]').filter({hasText:'Konto gewechselt.'}).waitFor();
 const switchPost=posts.at(-1);assert.equal(switchPost.action,'activate');assert.equal(switchPost.ref,'profile-1');assert.match(switchPost.action_id,/^[0-9a-f-]{36}$/);
 assert.match(await page.locator('[data-control-reason]').innerText(),/profile-3 → profile-1 \(abgeschlossen\)/);
 await page.setViewportSize({width:390,height:844});
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
 assert.deepEqual(errors,[]);
 if(process.env.CUNTROL_SCREENSHOT)await page.screenshot({path:process.env.CUNTROL_SCREENSHOT,fullPage:true});
 console.log(JSON.stringify({passed:true,checks:['12 accounts','fresh 1 percent eligibility','same-id retry','one-credit consent','no false reset completion','profile registration','form survives polling','switch blocker visible','owner switch','mobile layout'],pageErrors:errors}));
})().catch(async error=>{console.error(error);console.error(JSON.stringify({posts,errors,control:debugPage?await debugPage.locator('#usage-controls').innerText():null}));process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();await new Promise(resolve=>server.close(resolve));});
