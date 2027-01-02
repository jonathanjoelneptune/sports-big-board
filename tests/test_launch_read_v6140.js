'use strict';
const assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const read=p=>fs.readFileSync(path.join(__dirname,'..',p),'utf8');
const html=read('index.html');
const boot=html.match(/<script id="sbbLaunchSnapshot">([\s\S]+?)<\/script>/)[1];
assert.ok(html.indexOf('src="config.js')<html.indexOf(boot)&&html.indexOf(boot)<html.indexOf('src="app.js'));
const pad=n=>String(n).padStart(2,'0'),now=new Date();
const today=[now.getFullYear(),pad(now.getMonth()+1),pad(now.getDate())].join('-');
const data=date=>({date,generatedAt:Date.now()/1000,ok:true,scoreRowsByLeague:{MLB:[{id:1}]},eventPlans:{}});
async function page(mode){
  let calls=0,aborted=false;
  const ctx=vm.createContext({window:null,SBB_DATE_TRANSITIONS:{},document:{title:'Board',readyState:'loading',hidden:mode==='hidden',addEventListener(){},
    getElementById(){return null;},createElement(){return {};},head:{appendChild(){}}},addEventListener(){},navigator:{},console,AbortController,URL,performance,
    localDateISO:()=>today,scoreBrowseDate:today,Date,location:new URL('https://example.com'),
    SBB_CONFIG:{apiBase:'https://api.example.com/'},SBB_API:{url:path=>'https://api.example.com'+path},
    setTimeout(){},setInterval(){},clearTimeout(){},
    fetch:async(url,init)=>{
      calls++;
      assert.equal(url,'https://api.example.com/api/ribbon-snapshot?date='+today);
      if(calls===1&&mode!=='hidden'){
        assert.equal(init.priority,'high');
        if(mode==='offline')throw Error('network');
        if(mode==='cancel')return new Promise((_,reject)=>init.signal.addEventListener('abort',()=>{
          aborted=true;reject(Error('aborted'));
        }));
        if(mode==='pending')return new Response('{}',{status:202});
        if(mode==='wrong')return new Response(JSON.stringify(data('2020-01-01')));
      }
      return new Response(JSON.stringify(data(today)));
    }});
  ctx.window=ctx;
  vm.runInContext(boot,ctx);
  assert.equal(calls,mode==='hidden'?0:1);
  if(mode==='stale')ctx.SBB_LAUNCH_SNAPSHOT.at-=50000;
  vm.runInContext(read('architecture/virtual-ribbon-v520.js'),ctx);
  const ribbon=ctx.SBB_VIRTUAL_RIBBON;
  const requests=[1,2].map(()=>ribbon.fetchSnapshot(today,{apply:false}));
  if(mode==='cancel')ribbon.cancelExcept('2026-02-01');
  for(const r of await Promise.all(requests)){
    if(mode==='cancel'){assert.ok(aborted);assert.equal(r,null);}
    else assert.equal(r.date,today);
  }
  assert.equal(calls,['ready','hidden','cancel'].includes(mode)?1:2);
  assert.ok(!ctx.SBB_LAUNCH_SNAPSHOT);
}
(async()=>{
  for(const mode of ['ready','hidden','pending','stale','wrong','offline','cancel'])await page(mode);
  console.log('PASS early launch shares one exact-day request, respects cancellation and recovers offline or stale scores');
})().catch(e=>{console.error(e);process.exitCode=1;});
