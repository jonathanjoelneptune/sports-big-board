'use strict';
// Offline test of the production catalog, player clock and subscription lifecycle.
// node cloud/github-pages/test_gold_guard.js [built-pages-directory]
const assert=require('node:assert/strict');
const path=require('node:path'),fs=require('node:fs'),vm=require('node:vm');
const root=path.resolve(process.argv[2]||path.join(__dirname,'../..'));
const day='2026-12-31',league='NBA',youtubeId='official123';
const game={league,eventId:'23',canonicalEventKey:'NBA:23',date:day,completed:true};
let now=Date.parse('2027-01-01T12:00:00Z'),requests=0;
const chapter={...game,startSeconds:15,endSeconds:255,verifiedPlayable:true,
  narrationVerified:true,verifiedUntil:new Date(now+3600000).toISOString()};
const episode={league,date:day,period:'day',youtubeId,chapters:[chapter]};
const ready={ok:true,ready:true,episodes:[episode]};
const empty={...ready,episodes:[]};
let response=ready;
const ticks=new Set();
const env={URLSearchParams,setTimeout,Date:class extends Date{static now(){return now;}},
  document:{addEventListener(){}},addEventListener(){},
  apiJsonTimed:async()=>{requests++;return response;},
  setInterval(fn){ticks.add(fn);return fn;},clearInterval(fn){ticks.delete(fn);}};
env.window=env;
vm.createContext(env);
for(const name of ['hosted-catalog','hosted-playback']){
  vm.runInContext(fs.readFileSync(path.join(root,'architecture',name+'.js'),'utf8'),env);
}
const catalog=env.SBB_HOSTED_CATALOG,hp=env.SBB_HOSTED_PLAYER;
const tick=()=>[...ticks].forEach(fn=>fn());
const refresh=(data,period='game',date=day,sport='ALL')=>{
  response=data;
  return catalog.list(date,period,sport,{refresh:true});
};
async function start(){
  await refresh(ready);
  const [item]=hp.forGame(game);
  assert.equal(hp.eligible(item),true);
  const state={id:youtubeId,time:20,failed:0,done:0,paused:false,muted:false};
  const player={getVideoData:()=>({video_id:state.id}),getPlayerState:()=>1,
    getCurrentTime:()=>state.time,mute(){state.muted=true;},pauseVideo(){state.paused=true;}};
  const guard=hp.watch(item,player,()=>true,()=>state.done++,()=>state.failed++);
  assert(guard.state(1));
  return {guard,state,item};
}
function failsClosed({guard,state}){
  tick();tick();
  assert(guard.closed()&&state.muted&&state.paused);
  assert.equal(state.failed,1);
  assert.equal(state.done,0);
  assert.equal(ticks.size,0);
}
(async()=>{
  const long=await start();
  const initialRequests=requests;
  now+=135000;
  long.state.time+=135;
  tick();
  assert.equal(hp.eligible(long.item),false,'a new tune would require fresh evidence');
  assert(long.guard.ready(),'menu expiration alone must not interrupt an admitted chapter');
  assert.equal(requests,initialRequests);
  await refresh(empty,'game','2027-01-01');
  await refresh(empty,'game',day,'NFL');
  await refresh(empty,'day','');
  await refresh({...empty,ready:false});
  tick();assert(long.guard.ready(),'unrelated or incomplete snapshots cannot revoke the clip');
  await refresh(empty);
  failsClosed(long);

  const changed=await start();
  changed.state.id='replaced456';
  failsClosed(changed);

  const withdrawn=await start();
  await refresh({...ready,episodes:[{...episode,chapters:[{...chapter,narrationVerified:false}]}]},'day');
  assert(!hp.eligible(withdrawn.item));
  failsClosed(withdrawn);

  const bounds=await start();
  await refresh({...ready,episodes:[{...episode,chapters:[{...chapter,endSeconds:240}]}]});
  failsClosed(bounds);

  const current=await start();
  let release;
  const older=refresh(new Promise(resolve=>{release=resolve;}),'day');
  await refresh(ready);
  release(empty);await older;
  tick();assert(current.guard.ready(),'a stale response must not overrule newer evidence');
  current.state.time=chapter.endSeconds;
  tick();assert.equal(current.state.done,1);
  await refresh(empty);tick();assert.equal(current.state.failed,0);
  assert.equal(ticks.size,0);
  const notices=[];
  env.scoreBrowseDate='2027-01-01';
  env.CustomEvent=class{constructor(type,{detail}){this.type=type;this.detail=detail;}};
  env.dispatchEvent=event=>notices.push([event.type,event.detail.day]);
  response=ready;
  await catalog.warm(day,true);
  await catalog.warm(day,true);
  assert.deepEqual(notices,[['sbb:hosted-chapters',day]],'notify the playing date even while browsing a different day');
  console.log('PASS Gold chapter revocation, video identity, retained long clips and stale responses');
})().catch(err=>{console.error(err);process.exitCode=1;});
