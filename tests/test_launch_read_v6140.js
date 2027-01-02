'use strict';
const assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const read=p=>fs.readFileSync(path.join(__dirname,'..',p),'utf8');
const html=read('index.html');
const boot=html.match(/<script id="sbbLaunchSnapshot">([\s\S]+?)<\/script>/)[1];
const prepare=html.match(/<script id="sbbOpeningVideo">([\s\S]+?)<\/script>/)[1];
assert.ok(html.indexOf('src="config.js')<html.indexOf(boot)&&html.indexOf(boot)<html.indexOf('src="app.js'));
const pad=n=>String(n).padStart(2,'0'),now=new Date();
const today=[now.getFullYear(),pad(now.getMonth()+1),pad(now.getDate())].join('-');
const data=date=>({date,generatedAt:Date.now()/1000,ok:true,scoreRowsByLeague:{MLB:[{id:1}]},eventPlans:{}});
function checkNativeWindow(){
  const source=read('app.js');
  const fn=source.slice(source.indexOf('function nativePlaybackUrl('),source.indexOf('function nativeEl('));
  const url=vm.runInNewContext(fn+';nativePlaybackUrl',{window:{
    SBB_PLAYBACK_TRANSPORTS:{transportForAsset:()=> 'DIRECT_VIDEO'},
    SBB_HOSTED_PLAYER:{eligible:()=>true}
  }});
  const x={provider:'ESPN',mediaScope:'GAME',eventId:'123',date:today,mediaUrl:'https://espnmedia-cdn.akamaized.net/example.mp4'};
  assert.equal(url(x),'/api/media?url='+encodeURIComponent(x.mediaUrl)+'&eventId=123&date='+today+'&window=1');
  for(const patch of [{provider:'OTHER'},{mediaScope:'WEEK_LEAGUE'},{eventId:''},{youtubeId:'abcde123456'},
                      {mediaUrl:'https://espnmedia-cdn.akamaized.net.example.org/clip.mp4'}])
    assert.equal(url({...x,...patch}).includes('window=1'),false);
  assert.equal(url({...x,mediaUrl:'/api/media?url=existing'}),'/api/media?url=existing');
  const chapter={...x,hostedChapter:true,startSeconds:15,endSeconds:42};
  assert.equal(url(chapter),'');
  assert.equal(url(chapter,true),x.mediaUrl+'#t=15,42');
}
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
async function prelaunch(mode){
  const video={hasAttribute(){return !!this.src;},setAttribute(key,value){this[key]=value;}};
  const key='NBA:123',primary={date:today,canonicalEventKey:key,scoreEventId:'123',eventId:'123',duration:45,
    verifiedPlayable:true,nativeValidated:true,mediaScope:'GAME',provider:'ESPN',recapTier:'green',
    mediaUrl:'https://espnmedia-cdn.akamaized.net/example.mp4'};
  const plan={date:today,league:'NBA',canonicalEventKey:key,catalogPlayableCount:1,databaseAuthority:true,
    event:{id:'123',state:{completed:true}},eventId:'123',primary};
  const payload={...data(today),eventPlans:{[key]:plan}};
  const ctx=vm.createContext({window:null,document:{createElement:()=>video},location:new URL('https://board.test'),
    URLSearchParams,AbortController,Date,setTimeout(){},navigator:{connection:{}},
    sessionStorage:{getItem:()=>mode==='watched'?'["NBA:event:123"]':null},
    SBB_LAUNCH_SNAPSHOT:{url:'https://api.test/api/ribbon-snapshot?date='+today,at:Date.now(),
      result:Promise.resolve(payload),controller:new AbortController(),date:today}});
  ctx.window=ctx;
  if(mode==='hidden')ctx.document.hidden=true;
  if(mode==='stale')ctx.SBB_LAUNCH_SNAPSHOT.at-=20000;
  if(mode==='cancelled')ctx.SBB_LAUNCH_SNAPSHOT.controller.abort();
  if(mode==='started')ctx.SBB_START={started:true};
  if(mode==='commentary')ctx.location.hash='#commentary';
  if(mode==='search')ctx.SBB_RESOURCE_MODE='search';
  if(mode==='save')ctx.navigator.connection.saveData=true;
  if(mode==='wrong')primary.scoreEventId='321';
  if(mode==='live')plan.event.state.completed=false;
  if(mode==='show')primary.hostedChapter=true;
  if(mode==='other')primary.mediaUrl='https://espnmedia-cdn.akamaized.net.example.org/movie.mp4';
  vm.runInContext(prepare,ctx);
  await new Promise(resolve=>setImmediate(resolve));
  if(mode==='ready'){
    assert.ok(video.muted);
    assert.equal(video.src,'https://api.test/api/media?url='+encodeURIComponent(primary.mediaUrl)+'&eventId=123&date='+today+'&window=1');
  }else assert.equal(video.src,undefined,mode);
}
(async()=>{
  checkNativeWindow();
  for(const mode of ['ready','hidden','pending','stale','wrong','offline','cancel'])await page(mode);
  for(const mode of ['ready','hidden','stale','cancelled','started','commentary','search','save','wrong','live','show','other','watched'])await prelaunch(mode);
  console.log('PASS early launch shares one exact-day request, respects cancellation and recovers offline or stale scores');
})().catch(e=>{console.error(e);process.exitCode=1;});
