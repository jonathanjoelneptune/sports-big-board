'use strict';
// Run the actual first-frame wait, transition timer and progress guard on a
// deterministic clock. No external media, browser, or wall-clock delays.
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const root = path.resolve(process.argv[2] || path.join(__dirname,'../..'));
const read = name => fs.readFileSync(path.join(root,name),'utf8');
const app = read('app.js');
const wait = app.slice(app.indexOf('function waitForFirstPlayback('),app.indexOf('let playbackRecovery = null;'));

function fixture({launch=false,networkState=2}={}) {
  let clock=0, serial=0, click, retries=0;
  const timers=new Map(), failures=[];
  function schedule(fn,ms,interval=0){
    timers.set(++serial,{fn,at:clock+ms,interval});
    return serial;
  }
  function advance(until){
    for(;;){
      const next=[...timers].sort((a,b)=>a[1].at-b[1].at)[0];
      if(!next || next[1].at>until)break;
      const [id,t]=next;
      clock=t.at;
      if(t.interval)t.at+=t.interval;
      else timers.delete(id);
      t.fn();
    }
    clock=until;
  }
  const media={networkState,readyState:0,currentTime:0,paused:false,ended:false,play(){retries++;}};
  const button={dataset:{},addEventListener:(type,fn)=>{click=fn;}};
  const view={loading:false,bumper:false};
  const ctx={
    window:null,Date:class extends Date {static now(){return 100000+clock;}},performance:{now:()=>clock},
    setTimeout:(fn,ms=0)=>schedule(fn,ms),setInterval:(fn,ms)=>schedule(fn,ms,ms),
    clearTimeout:id=>timers.delete(id),clearInterval:id=>timers.delete(id),
    document:{documentElement:{dataset:{}},getElementById:id=>id==='launchPlayBtn'?button:null},
    SBB_START:{started:true},currentIndex:0,clip:()=>({id:'game1'}),activeSlot:'A',slotMedia:{A:'native'},
    slotAssignment:{A:{epoch:1}},nativeEl:()=>media,nativeEventMatchesClaim:()=>true,
    activeAssignmentMatchesCurrent:()=>true, slotClaimIsCurrent:(slot,epoch)=>ctx.slotAssignment[slot].epoch===epoch,
    adapterForSlot:()=>({isPlaying:()=>!media.paused && media.readyState>=2}),
    hideBumper:()=>{view.bumper=false;},showBumper:()=>{view.bumper=true;},
    setVideoLoadingOverlay:visible=>{view.loading=visible;},
    manualPauseRequested:false,playbackRecovery:null,confirmContextPlayback:()=>false,
    clearPlaybackStartupRecovery(){},clearPlaybackRecovery(){},launchRequested:{},userPlaybackSession:null,
    $:()=>null,swapRequestedAt:0,bumperMinMs:0,bumperShownAt:0,
    handlePlaybackFailure(slot,err){failures.push([slot,err.message]);ctx.SBB_PLAYBACK_SESSION.fail(err);ctx.playbackRecovery={slot};}
  };
  ctx.window=ctx;
  vm.createContext(ctx);
  for(const name of ['playback-session','playback-progress-watchdog-v5310','playback-transition-bumper-v5319']){
    vm.runInContext(read('architecture/'+name+'.js'),ctx);
  }
  vm.runInContext(wait,ctx);
  if(launch)click();
  const session=ctx.SBB_PLAYBACK_SESSION;
  session.select({mediaKey:'game1',slot:'A',provider:'DIRECT_VIDEO'});
  session.transition('starting');
  ctx.waitForFirstPlayback('A',{timeoutMs:12000});
  return {ctx,media,advance,failures,session,view,retries:()=>retries};
}

for(const launch of [false,true]){
  const f=fixture({launch});
  f.advance(6000);
  f.media.readyState=1; // metadata arrived, no decoded frame
  f.advance(14500);
  assert.equal(f.view.bumper,false,'release the big transition card');
  assert.equal(f.view.loading,true,'show the smaller loading indicator');
  assert.equal(f.retries(),0,'no extra play command on a loading stream');
  assert.deepEqual(f.failures,[]);
  f.media.readyState=3;f.media.currentTime=.6;
  f.session.transition('playing');
  f.advance(25000);
  assert.deepEqual(f.failures,[],'a late frame cancels delayed recovery');
  assert.equal(f.view.loading,false);
}
const stalled=fixture({launch:true});
stalled.advance(19999);
assert.deepEqual(stalled.failures,[]);
stalled.advance(26000);
assert.equal(stalled.failures.length,1,'one bounded fallback for a stuck stream');
const idle=fixture({networkState:1});
idle.advance(11000);
assert.equal(idle.failures.length,1,'an idle stream does not receive network grace');
const paused=fixture();
paused.advance(10400);
paused.ctx.manualPauseRequested=true;
paused.media.paused=true;
paused.session.transition('paused');
paused.advance(27000);
assert.deepEqual(paused.failures,[]);
assert.equal(paused.retries(),0);
const switched=fixture();
switched.advance(14900);
switched.ctx.slotAssignment.A={epoch:2};
switched.session.select({mediaKey:'game2',slot:'A',provider:'DIRECT_VIDEO'});
switched.advance(21500);
assert.deepEqual(switched.failures,[],'the old timer cannot reject the new selection');
console.log('PASS delayed native first frame, one bounded fallback, manual pause and selection replacement');

// Score refreshes must leave the same next video's byte-range request alone.
{
  const noop=()=>{};
  let loads=0, deferrals=0;
  const video={src:'',readyState:0,networkState:0,currentTime:0,muted:true,
    classList:{remove:noop},getAttribute(){return this.src;},setAttribute(k,v){this[k]=v;},
    addEventListener:noop,load(){loads++;this.networkState=2;},pause:noop};
  const env={performance,activeSlot:'A',initialized:false,sportsBigBoardStarted:true,
    manualPauseRequested:false,slotMedia:{A:'native'},slotAssignment:{A:{role:'active'}},slotEpoch:{},
    PROGRAM:[{id:'active'},{id:'first'},{id:'second'}],clip:i=>env.PROGRAM[i],sbbResourceMode:()=> 'playback',
    SBB_PLAYBACK_SESSION:{snapshot:()=>({state:env.initialized?'playing':'starting'})},
    activePlaybackRunwaySeconds:()=>10,STANDBY_ACTIVE_RUNWAY_SECONDS:3,standbyDeferredTimer:{},standbyIndex:0,
    runtimeMediaUsable:()=>true,standbyRejected:()=>false,isNativeItem:()=>true,isContextItem:()=>false,
    videoReady:{},warming:{},warmTimer:{},launchRequested:{},contextTimer:{},players:{},nativeEl:()=>video,
    nativePlaybackUrl:x=>x.id,playbackItemKey:x=>x.id,ytHost:noop,contextEl:noop,
    clearStandbyProbe:noop,renderQueue:noop,updateDiagnostics:noop,armStandbyDeadline:noop,deferStandbyWithoutPenalty:()=>deferrals++};
  env.window=env;
  vm.createContext(env);
  for(const name of ['backgroundWarmAllowed','prepareStandby','claimSlot','configureSlotForItem']){
    const start=app.indexOf('function '+name+'(');
    assert(start>0);
    vm.runInContext(app.slice(start,app.indexOf('\n}',start)+2),env);
  }
  env.prepareStandby('B',1);
  assert.equal(deferrals,1);
  assert.equal(loads,0);
  env.initialized=true;
  for(let i=0;i<20;i++)env.prepareStandby('B',1);
  assert.equal(loads,1);
  env.warming.B=false;env.videoReady.B=true;video.readyState=4;
  env.prepareStandby('B',1);
  assert.equal(loads,1);
  video.readyState=0;
  env.prepareStandby('B',2);
  assert.equal(loads,2);
  console.log('PASS first video priority and standby reuse through repeated score refreshes');
}
