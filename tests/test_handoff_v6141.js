'use strict';
// Run production handoffs with a deterministic clock and no provider traffic.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const read=file=>fs.readFileSync(path.resolve(__dirname,'..',file),'utf8');
const app=read('app.js');
{
  // The drawer installs the live Next handler after the core controls.
  // The same row selected as a card must retain its precise media choice.
  const ui=read('ui/up-next-experience-v5217.js'),button={},tunes=[];
  const env={window:{},$:()=>button,state:{},manualRecapAlternate:null,userPlaybackSession:null,
    bumperMode:'auto',showBumper(){},cancelUserPlaybackSession(){},
    visibleQueueEntries:()=>[{idx:1,item:{id:'queued'}}],
    tuneProgramIndexV5:(i,options)=>tunes.push([i,options.manualNext])};
  vm.createContext(env);
  for(const name of ['canonicalProgramEntries','tuneEntry','repairNextButton','jumpTo']){
    const code=name==='jumpTo'?app:ui,start=code.indexOf('function '+name+'(');
    assert(start>=0);
    const close=code===ui?'\n  }':'\n}';
    vm.runInContext(code.slice(start,code.indexOf(close,start)+close.length),env);
  }
  env.repairNextButton();button.onclick();
  env.tuneEntry(env.canonicalProgramEntries(1)[0]);
  env.userPlaybackSession={source:'score'};button.onclick();
  assert.deepEqual(tunes,[[1,true],[1,false],[1,false]]);
}
function transition(){
  const calls=[],timers=[],env={
    window:{},performance:{now:()=>env.now},now:0,PROGRAM:[{id:'last'},{id:'next'},{id:'other'}],
    activeSlot:'A',currentIndex:0,slotAssignment:{A:{role:'active',key:'last'}},warming:{},videoReady:{},
    transitionInFlight:true,playbackSelectionToken:1,sportsBigBoardStarted:true,manualPauseRequested:false,
    playbackItemKey:x=>x.id,clip:i=>env.PROGRAM[i],readinessState:()=>'',isGamePlayed:x=>x.played,
    standbyRejected:x=>!!x.failed,runtimeMediaUsable:()=>true,isContextItem:()=>false,
    clearStandbyProbe(){},pauseSlot(slot){assert.equal(slot,'B');},
    hideBumper(){},showBumper(){},setFeedNote(){calls.push('unavailable');},
    prepareStandby(slot,i,options){
      assert(options.transitionCritical);
      const key=env.PROGRAM[i].id;
      calls.push('prepare '+key);
      env.warming[slot]=true;env.videoReady[slot]=false;
      env.slotAssignment[slot]={role:'standby',key,programIndex:i};
      return true;
    },
    promotePreparedV5:(slot,i)=>calls.push('play '+env.PROGRAM[i].id),
    tuneProgramIndexV5:i=>calls.push('guard '+env.PROGRAM[i].id),
    setTimeout:f=>timers.push(f),
  };
  vm.createContext(env);
  vm.runInContext(app.match(/const STANDBY_TRANSITION_MAX_WAIT_MS=\d+;/)[0],env);
  for(const name of ['nextReadinessCandidateIndex','performSwapWhenReady']){
    const start=app.indexOf('function '+name+'(');
    assert(start>=0);
    vm.runInContext(app.slice(start,app.indexOf('\n}',start)+2),env);
  }
  const tick=(time=60)=>{env.now+=time;timers.shift()();};
  const ready=()=>{env.videoReady.B=true;env.warming.B=false;};
  const start=()=>env.performSwapWhenReady('B',1,0);
  return {env,start,calls,timers,tick,ready};
}
{
  const {env,start,calls,tick,ready,timers}=transition();
  // The outgoing decoder might still have videoReady=true from an earlier swap.
  env.videoReady.B=true;env.slotAssignment.B={role:'active',key:'last'};
  start();env.PROGRAM[1].failed=true;env.warming.B=false;tick();
  for(let i=0;i<30;i++)tick();
  env.PROGRAM.splice(1,1);ready();tick();
  assert.deepEqual(calls,['prepare next','prepare other','play other']);
  assert.equal(timers.length,0);
}
for(const interrupt of [
  s=>{s.manualPauseRequested=true;},s=>{s.playbackSelectionToken++;},
  s=>{s.slotAssignment.A={role:'active',key:'new user selection'};},
  s=>{s.slotAssignment.B.role='score-probe';},s=>{s.activeSlot='B';}
]){
  const {env,start,calls,tick,ready,timers}=transition();
  start();ready();interrupt(env);tick();
  assert.deepEqual(calls,['prepare next']);assert.equal(timers.length,0);
}
{
  const {env,start,calls,tick,timers}=transition();
  start();env.PROGRAM[1].failed=true;tick(8000);tick(4000);
  assert.deepEqual(calls,['prepare next','prepare other','unavailable']);
  assert(!env.transitionInFlight&&!env.warming.B);assert.equal(timers.length,0);
}
{
  const {env,start,calls}=transition();
  env.PROGRAM[1].failed=true;env.PROGRAM[2].hostedChapter=true;
  start();assert.deepEqual(calls,['guard other']);
}
{
  // A moving frame counter or clock is enough to rule out a frozen decoder.
  let at=1,run,frames=1;
  const v={currentTime:0,playbackRate:1,readyState:4,getVideoPlaybackQuality:()=>({totalVideoFrames:frames})};
  const session={sessionId:'demo',selectionId:1,mediaKey:'clip',slot:'A',transport:'DIRECT_VIDEO',state:'playing'};
  const errors=[],env={document:{hidden:false},activeSlot:'A',manualPauseRequested:false,
    transitionInFlight:false,slotAssignment:{A:{role:'active',key:'clip'}},nativeEl:()=>v,
    handlePlaybackFailure:(slot,error)=>errors.push([slot,error.message]),
    setInterval:f=>{run=f;},performance:{now:()=>at},
    SBB_PLAYBACK_SESSION:{snapshot:()=>session,subscribe:f=>f(session)}};
  env.window=env;
  vm.runInNewContext(read('architecture/playback-progress-watchdog-v5310.js'),env);
  function ticks(count){for(let i=0;i<count;i++){at+=250;run();}}
  ticks(1);v.currentTime=1;ticks(30);
  for(const [obj,key] of [[v,'paused'],[env,'manualPauseRequested'],[v,'seeking'],[env.document,'hidden'],
     [env.slotAssignment.A,'hosted'],[env,'transitionInFlight']]){
    obj[key]=true;ticks(40);obj[key]=false;ticks(30);
  }
  at+=30000;ticks(30);frames++;ticks(30);v.currentTime+=.1;ticks(30);
  assert.deepEqual(errors,[]);
  ticks(60);assert.equal(errors.length,1);assert.equal(errors[0][0],'A');
  assert.match(errors[0][1],/LOCAL_NO_PROGRESS/);
}
console.log('PASS finite handoffs, stale promotions, score and pause ownership, hosted bounds, frozen clock and frame detection');
