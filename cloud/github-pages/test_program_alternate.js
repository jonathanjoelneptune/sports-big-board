'use strict';
// Real channel failure controller, event filtering, muted probe and A/B
// promotion. Supply a controllable media clock instead of remote video.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const root=path.resolve(process.argv[2]||path.join(__dirname,'../..'));
const read=p=>fs.readFileSync(path.join(root,p),'utf8'),app=read('app.js');
const noop=()=>{},flush=()=>new Promise(resolve=>setImmediate(resolve));
const date='2027-01-01',key='NHL:1';
const game={canonicalEventKey:key,gameDate:date,competitionId:'NHL',eventId:'1',mediaScope:'GAME',verifiedPlayable:true};
const primary={...game,id:'goal',mediaUrl:'video-a'};
const alternative={...game,id:'recap',overview:true,mediaUrl:'video-b'};
function fixture(){
  const plan={date,league:'NHL',eventId:'1',canonicalEventKey:key,event:{status:'Final'},databaseAuthority:true,
    playable:[primary,{...game,id:'shot',mediaUrl:'video-c'},alternative]};
  const tunes=[],marks=[],loads=[],starts=[],waits=[],ticks=[];
  let now=0;
  const session={selectionId:1,transactionId:'tx'};
  const media=()=>({readyState:0,currentTime:0,networkState:2,paused:false,src:'',classList:{remove:noop},
    pause(){this.paused=true;},play(){this.paused=false;return Promise.resolve();},
    getAttribute(){return this.src;},setAttribute(k,v){this[k]=v;},removeAttribute(){this.src='';},
    load(){if(this.src)loads.push(this.src);}});
  const videos={A:media(),B:media()};videos.A.src=primary.mediaUrl;
  const env={console:{warn:noop},queueMicrotask,performance:{now:()=>now},document:{querySelectorAll:()=>[],addEventListener:noop},
    setTimeout(fn,ms){if(ms===65)ticks.push(fn);},clearTimeout:noop,addEventListener:noop,
    SBB_VIRTUAL_RIBBON:{peekSnapshot:()=>({eventPlans:{[key]:plan}})},
    SBB_PLAYBACK_SESSION:{snapshot:()=>({...session})},SBB_PLAYBACK_ORCHESTRATOR:{snapshot:()=>({...session})},
    SBB_TRANSITION_BUMPER_V5319:{nativeStartupPending:()=>true},catalogPlanForScoreGame:noop,
    SBB_PLAYBACK_READINESS:{eligible:x=>!x.quarantined},TRANSIENT_UNPLAYABLE_MEDIA:new Map(),RUNTIME_UNPLAYABLE_MEDIA:new Set(),
    sportsBigBoardStarted:true,userPlaybackSession:null,manualPauseRequested:false,playbackSelectionToken:1,
    activeSlot:'A',slotAssignment:{},slotEpoch:{},slotMedia:{A:'native'},currentIndex:0,
    PROGRAM:[primary,{...primary,eventId:'2',canonicalEventKey:'NHL:2',mediaUrl:'other-game'}],
    clip:i=>env.PROGRAM[i],nativeEl:s=>videos[s],nativePlaybackUrl:x=>x.mediaUrl,otherSlot:s=>s==='A'?'B':'A',
    isNativeItem:x=>!!x.mediaUrl&&!x.youtubeId,isContextItem:()=>false,currentSlotPlaying:()=>false,
    SCORE_MEDIA_SESSION_HOT_KEYS:new Set(),SCORE_MEDIA_PREFLIGHT_WAIT_MS:7000,STANDBY_MIN_PROGRESS_SECONDS:.1,
    readinessState:noop,preparedNativeEntryForItem:noop,scoreMediaPrimeState:{queued:new Set()},nativePrimeKey:x=>x.mediaUrl,
    primeScoreIntent:noop,rememberScoreMediaPreflight:noop,clearStandbyProbe:noop,standbyDeferredTimer:{},
    warmTimer:{},warming:{},videoReady:{},launchRequested:{},contextTimer:{},players:{},ultimatePlaybackMetrics:{warmReady:0},
    nativeBufferedAhead:()=>3,ytHost:noop,contextEl:noop,updateDiagnostics:noop,takePreparedNativeEntry:noop,
    markRuntimeMediaFailed:x=>marks.push(x.id),clearPlaybackRecovery:noop,clearPlaybackStartupRecovery:noop,
    clearPlaybackBufferRecovery:noop,setVideoLoadingOverlay:noop,handleHostedFailure:()=>false,
    setPlaybackUi:noop,showBumper:noop,setPlaybackDiag:noop,nativeErrorText:noop,playbackSessionDescriptor:noop,
    renderQueue:noop,renderMetadata:noop,recordPlaybackPromotion:noop,syncGameCenterToActivePlayback:noop,
    setScorePlaybackDate:noop,isTopPlaysItem:()=>false,preflightUpcomingProgram:noop,pauseSlot:noop,$:noop,
    nextVisibleQueueIndex:()=>1,waitForFirstPlayback:(s,o)=>waits.push(o),
    startAssignedPlayback(s,x){starts.push(x.id);return Promise.resolve(true);},
    tuneProgramIndexV5(i,o){tunes.push(i);if(o.programFallback)return env.SBB_PLAYBACK_CONTROLLER.tuneProgramIndex(i,o);}
  };
  env.window=env;vm.createContext(env);
  for(const script of ['hosted-catalog','media-scope','playback-transports'])vm.runInContext(read('architecture/'+script+'.js'),env);
  for(const name of ['armPendingNextAlternate','programAlternate','tryProgramAlternate','handlePlaybackFailure','scoreEventDate','isFullRecapCandidate',
    'mediaMatchesScoreGame','playbackItemKey','playbackFailureIsAssetSpecific','runtimeMediaUsable','scoreMediaReadiness','scoreMediaAirReady',
    'scoreIntentCurrent','configureSlotForItem','noteHotStandbyReady','claimSlot','promoteSlotClaim',
    'slotClaimIsCurrent','activeAssignmentMatchesCurrent']){
    const start=app.indexOf('function '+name+'(');assert(start>=0,name);
    vm.runInContext(app.slice(start,app.indexOf('\n}',start)+2),env);
  }
  vm.runInContext(app.match(/function roundupLeague\(item\)\{.*\}/)[0],env);
  vm.runInContext(app.slice(app.indexOf('async function waitForScoreMediaHot('),app.indexOf('function playbackItemKey(')),env);
  vm.runInContext(app.slice(app.indexOf('const PlaybackController='),app.indexOf('try{window.SBB_PLAYBACK_ORCHESTRATOR?.bindAdapter')),env);
  env.claimSlot('A',primary,'active');
  const fail=()=>env.handlePlaybackFailure(env.activeSlot,new Error('Native video did not start'),false);
  async function finish(ok=true){
    if(ok){videos.B.currentTime=.5;videos.B.readyState=4;}else now=7001;
    ticks.shift()();await flush();
  }
  return {env,plan,session,tunes,marks,loads,starts,waits,fail,finish};
}

(async()=>{
  const f=fixture();
  await f.env.SBB_PLAYBACK_CONTROLLER.tuneProgramIndex(0,{reason:'launch screen play',userInitiated:true});
  f.waits[0].onTimeout();f.fail();
  assert.deepEqual(f.loads,['video-b'],'one muted probe, no repeat load of primary');
  assert.deepEqual(f.starts,['goal']);assert.deepEqual(f.tunes,[]);
  await f.finish();
  assert.deepEqual(f.tunes,[0]);assert.equal(f.env.activeSlot,'B');
  assert.deepEqual(f.starts,['goal','recap']);assert.deepEqual(f.marks,['goal']);
  assert.deepEqual(f.loads,['video-b'],'promote the decoder that proved progress');
  f.fail();await flush();
  assert.deepEqual(f.tunes,[0,1],'a second failure skips once without cycling back');
  const timed=fixture();timed.fail();timed.fail();await timed.finish(false);
  assert.deepEqual(timed.tunes,[1]);assert.deepEqual(timed.marks,['goal']);
  const score=fixture();score.session.transport='PENDING';score.fail();
  assert.deepEqual(score.loads,[],'an uncommitted score selection already owns standby');
  assert.deepEqual(score.marks,[]);
  for(const change of [s=>s.env.manualPauseRequested=true,s=>s.env.playbackSelectionToken++,
    s=>s.env.claimSlot('A',primary,'active'),s=>s.session.transactionId='new',s=>s.session.firstFrameAt=123]){
    const s=fixture();s.fail();change(s);await s.finish();
    assert.deepEqual(s.tunes,[]);assert.deepEqual(s.marks,[]);assert.equal(s.env.PROGRAM[0],primary);
  }
  const r=fixture();
  for(const bad of [{canonicalEventKey:'NHL:3'},{competitionId:'NBA'},{gameDate:'2026-12-31'},{eventId:'3'},
    {mediaScope:'DAY_LEAGUE'},{verifiedPlayable:false},{externalOnly:true},{quarantined:true},
    {hostedChapter:true},{hostedEpisode:true},{__sbbCuratedOverride:true},{mediaUrl:'video-a'}]){
    r.plan.playable=[primary,{...alternative,...bad}];
    assert.equal(r.env.programAlternate(primary),null,JSON.stringify(bad));
  }
  r.fail();r.env.manualPauseRequested=true;await flush();
  assert.deepEqual(r.tunes,[],'a pause cancels a queued skip');
  const stalled=fixture();
  Object.assign(stalled.session,{firstFrameAt:111,state:'buffering'});
  stalled.fail();await stalled.finish();
  assert.deepEqual(stalled.starts,['recap'],'confirmed midstream stall can use another proven asset');
  const expired=fixture();
  Object.assign(expired.session,{firstFrameAt:111,state:'playing'});
  expired.env.nativeEl('A').error={code:4};
  expired.fail();await expired.finish();
  assert.deepEqual(expired.starts,['recap'],'an expired stream can fail after first frame');
  for(const change of [s=>s.session.state='playing',s=>s.env.nativeEl('A').currentTime=3,s=>s.env.manualPauseRequested=true]){
    const s=fixture();
    Object.assign(s.session,{firstFrameAt:111,state:'buffering'});
    s.fail();change(s);await s.finish();
    assert.deepEqual(s.starts,[]);assert.deepEqual(s.marks,[],'cancel stale midstream recovery');
  }
  const pending=fixture(),env=pending.env;
  env.configureSlotForItem('B',env.PROGRAM[1],false);
  env.warming.B=true;
  await env.SBB_PLAYBACK_CONTROLLER.tuneProgramIndex(1,{userInitiated:true});
  assert.equal(env.activeSlot,'B');
  assert.deepEqual(pending.loads,['other-game'],'adopt the exact pending request once');

  function slowNext(){
    const s=fixture(),e=s.env,timers=[],normal=e.setTimeout;
    e.PROGRAM[0]={...primary,overview:true};
    e.slotAssignment.A.claimedAt=-7100;
    Object.assign(e,{manualRecapAlternate:null,STANDBY_WARM_TIMEOUT_MS:8000,
      recapTier:x=>x.overview?'green':'blue',
      setTimeout(fn,ms){if(ms===65)normal(fn,ms);else timers.push({fn,ms});}});
    // Past session history cannot substitute for current decoder proof.
    e.SCORE_MEDIA_SESSION_HOT_KEYS.add(e.playbackItemKey(alternative));
    e.armPendingNextAlternate('A',e.PROGRAM[0],1);
    assert.equal(timers[0].ms,900,'credit time already spent warming before Next');
    return {...s,check:timers[0].fn};
  }
  const slow=slowNext();slow.check();
  assert.deepEqual(slow.loads,['video-b'],'prefer another recap to a single highlight');
  assert.deepEqual(slow.tunes,[],'do not cut away before decoder proof');
  await slow.finish();
  assert.deepEqual(slow.starts,['recap']);assert.deepEqual(slow.marks,[],'keep the primary eligible');
  const timeout=slowNext();timeout.check();await timeout.finish(false);
  assert.deepEqual(timeout.tunes,[],'a missed speculative probe does not reject the primary');
  assert.deepEqual(timeout.marks,[]);
  for(const change of [s=>s.env.manualPauseRequested=true,s=>s.env.playbackSelectionToken++,
      s=>s.env.userPlaybackSession={source:'score'},s=>s.env.document.hidden=true,
      s=>s.env.nativeEl('A').readyState=1]){
    const early=slowNext();change(early);early.check();
    assert.deepEqual(early.loads,[]);
    const during=slowNext();during.check();change(during);await during.finish();
    assert.deepEqual(during.tunes,[]);assert.deepEqual(during.marks,[]);
  }
  const restricted=slowNext();
  restricted.plan.playable=[primary,{...alternative,hostedChapter:true},{...alternative,youtubeId:'embedded'}];
  restricted.check();assert.deepEqual(restricted.loads,[]);assert.deepEqual(restricted.tunes,[]);

  const g=fixture(),e=g.env,stages=[];
  Object.assign(e,{navigator:{connection:{}},backgroundWarmAllowed:()=>true,activePlaybackRunwaySeconds:()=>7,
    STANDBY_ACTIVE_RUNWAY_SECONDS:5,standbyRejected:()=>false,isGamePlayed:()=>false,
    sameGameProgramItem:(a,b)=>a.eventId===b.eventId,rawNativeMediaUrl:x=>x.mediaUrl,AbortSignal,
    fetch:async(url,opts)=>stages.push({url,body:JSON.parse(opts.body)})});
  g.session.state='playing';
  e.PROGRAM.push({...primary,id:'later',mediaUrl:'later',eventId:'3',canonicalEventKey:'NHL:3'});
  e.claimSlot('B',e.PROGRAM[1],'standby');
  vm.runInContext(app.slice(app.indexOf('const nextProgramStage='),app.indexOf('function playbackFailureIsAssetSpecific')),e);
  e.preflightUpcomingProgram();
  e.videoReady.B=true;e.navigator.connection.saveData=true;e.preflightUpcomingProgram();
  e.navigator.connection.saveData=false;e.activePlaybackRunwaySeconds=()=>1;e.preflightUpcomingProgram();
  assert.equal(stages.length,0,'wait for exact proof, healthy active playback and unrestricted data');
  e.activePlaybackRunwaySeconds=()=>7;
  e.preflightUpcomingProgram();await flush();e.preflightUpcomingProgram();
  assert.equal(stages.length,1);
  assert.equal(stages[0].url,'/api/media/prepare');
  assert.equal(stages[0].body.items.length,1);
  assert.equal(stages[0].body.items[0].priorityClass,'NEXT_PROGRAM');
  assert.equal(stages[0].body.items[0].url,'later');
  assert.deepEqual(g.loads,[],'the second upcoming clip never creates another local decoder');
  console.log('PASS one exact-game fallback, muted proof, decoder reuse, no duplicate or stale recovery');
})().catch(e=>{console.error(e);process.exitCode=1;});
