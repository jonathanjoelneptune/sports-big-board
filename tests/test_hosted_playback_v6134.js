'use strict';
// Real catalog, chapter clock, score selector, app iframe bridge and fallback.
// Deterministic player callbacks and an in-memory schedule replace network I/O.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const read=p=>fs.readFileSync(path.resolve(__dirname,'..',p),'utf8');
const app=read('app.js'),noop=()=>{},day='2026-11-02';
const media={league:'NBA',date:day,verifiedPlayable:true,verifiedUntil:new Date(Date.now()+3600000).toISOString()};
const chapter=(id,start,end)=>({...media,canonicalEventKey:'NBA:'+id,eventId:id,away:'Road',home:'Home',
  narrationVerified:true,startSeconds:start,endSeconds:end});
const m={id:'123',competitionId:'NBA',date:day,status:'Final'},other={...m,id:'456'};
const show={...media,period:'day',program:'Night',youtubeId:'official123',title:'Tonight',verifiedPlayable:false,
  chapters:[chapter('123',30,60),chapter('456',60,91),{...chapter('789',92,122),narrationVerified:false}]};
const full={...media,period:'day',youtubeId:'official234',title:'Evening',chapters:[]};
const recap={...media,matchId:'123',id:'quick',youtubeId:'ordinary123',overview:true,programType:'recap'};
const ticks=new Set(),tunes=[],loads=[],seeks=[],finished=[],selected=[],releases=[];
let time=30,code=1,videoId='';
const player={getVideoData:()=>({video_id:videoId}),getPlayerState:()=>code,getCurrentTime:()=>time,
  mute:noop,unMute:noop,pauseVideo(){code=2;},playVideo(){code=1;},
  seekTo(t){time=t;seeks.push(t);},loadVideoById(params){loads.push({...params});videoId=params.videoId;}};
const env={
  console,Date,URLSearchParams,performance,addEventListener:noop,document:{addEventListener:noop},queueMicrotask,
  setInterval(fn){ticks.add(fn);return fn;},clearInterval(fn){ticks.delete(fn);},setTimeout:noop,
  apiJsonTimed:async()=>({ok:true,ready:true,episodes:[show,full]}),scoreMatchesForDate:()=>[m,other],
  sportsBigBoardStarted:true,sbbPlaybackAllowed:()=>true,FORCE_BLUE_TEST:false,playbackSelectionToken:1,
  currentIndex:0,activeSlot:'A',players:{A:player},slotMedia:{A:'youtube'},playerReady:{A:true},
  slotAssignment:{},slotEpoch:{},startupMutedSlots:{},videoReady:{},launchRequested:{},transitionInFlight:false,
  manualPauseRequested:false,mediaInteractionUnlocked:true,visibilityResumeWanted:false,manualRecapAlternate:null,
  standbyIndex:0,userPlaybackSession:null,PROGRAM:[],isContextItem:()=>false,isNativeItem:x=>!!x.mediaUrl,
  clip:i=>env.PROGRAM[i],clearPlaybackRecovery:noop,ensurePlaybackSessionTracksAssignment:noop,setPlaybackUi:noop,
  setPlaybackDiag:noop,armPlaybackStartupRecovery:noop,waitForFirstPlayback:noop,renderQueue:noop,
  SBB_CURATED_BROWSE:{releaseCuratedQueue:reason=>releases.push(reason)},
  activatePlaybackDateContext:noop,showBumper:noop,scoreMediaAirReady:x=>!!x.verifiedPlayable,
  runtimeMediaUsable:x=>!!x.verifiedPlayable,preferGameOverviews:x=>x,expandMediaVersions:x=>x,
  isFinal:x=>x.status==='Final',scoreMediaReadiness:()=>({disposition:'EMBED_READY'}),
  attachRecapAlternates:(x,list)=>({...x,recapAlternates:list.filter(y=>y.id!==x.id)}),
  isFullRecapCandidate:x=>!!x?.overview,isExtendedRecap:()=>false,
  roundupMediaForScoreDate:()=>[{...recap,mediaScope:'DAY_LEAGUE'}],
  playGameHighlights:async(...args)=>{selected.push(args);return true;},
  tuneProgramIndexV5:i=>{tunes.push(env.PROGRAM[i]);return true;},
  advanceAfterCompletedItem:()=>finished.push(env.PROGRAM[0].id),markRuntimeMediaFailed:()=>assert.fail('must not poison the episode'),
  fetch:()=>Promise.resolve(),SBB_MEDIA_RESOLVER:{resolveBest:()=>({primary:recap,ranked:[recap]})}
};
env.window=env;vm.createContext(env);
for(const src of ['hosted-catalog','hosted-playback','playback-transports','media-classifier']){
  vm.runInContext(read('architecture/'+src+'.js'),env);
}
for(const name of ['scorePlanCandidateIndex','providerForItem','playbackItemKey','claimSlot','slotClaimIsCurrent','hostedGameChoices','scoreCardPlaybackSelection',
  'startAssignedPlayback','retryActivePlaybackFromGesture','loadHostedVideo','hostedPlayerError','handleHostedFailure',
  'playbackExternalSourceUrl','tryScoreMediaFallback']){
  const pos=app.indexOf('function '+name+'(');assert(pos>=0,name);
  vm.runInContext(app.slice(pos,app.indexOf('\n}',pos)+2),env);
}
vm.runInContext(app.slice(app.indexOf('let hostedSelectionId='),app.indexOf('function gameLabel(m)')),env);
const hp=env.SBB_HOSTED_PLAYER,cat=env.SBB_HOSTED_CATALOG;
const tick=()=>[...ticks].forEach(fn=>fn());
async function start(item){
  env.PROGRAM=[item];const epoch=env.claimSlot('A',item,'active');
  await env.startAssignedPlayback('A',item,{epoch});
  return env.slotAssignment.A.hosted;
}
(async()=>{
  const {episodes:[e,f]}=await cat.list(day,'day');
  const [a,b,c]=e.chapters;
  assert.equal(await hp.play(e),false,'whole program may be link-only independently');
  assert.equal(await hp.play(e,a),true,'explicit chapter before automatic day warm');
  const manual=selected[0][3].hostedChapter;
  assert.equal(env.scoreCardPlaybackSelection(m,[recap],manual).primary.id,manual.id);
  assert.equal(hp.build(e,a,other),null);
  assert.equal(hp.build(e,{...a,endSeconds:61},m),null);
  assert.equal(hp.build(e,{...a,startSeconds:-3},m),null);
  assert.equal(hp.build(e,c,{...m,id:'789'}),null);
  assert.equal(env.SBB_MEDIA_CLASSIFIER.commentary({recapTier:'gold',commentaryLikely:true}),false);
  assert.equal(env.SBB_MEDIA_CLASSIFIER.commentary({...manual,endSeconds:600}),false);
  await cat.warm(day);
  const dup={...recap,id:'unbounded',youtubeId:e.youtubeId};
  const plan=env.scoreCardPlaybackSelection(m,[dup,recap]),first=plan.primary;
  assert.equal(plan.ranked.length,2);
  assert.equal(plan.ranked[1].id,'quick');
  assert.equal(env.SBB_MEDIA_CLASSIFIER.tier(first),'gold');
  assert.equal(env.scoreCardPlaybackSelection({...m,status:'In Progress'},[recap]).primary.id,recap.id);
  assert.equal(hp.forGame({...m,date:'2026-11-04'}).length,0);
  assert.equal(hp.forGame({...m,canonicalEventKey:'NBA:999'}).length,0);
  const second=hp.forGame(other)[0];
  assert.notEqual(env.playbackItemKey(first),env.playbackItemKey(second));
  assert.notEqual(env.SBB_PLAYBACK_TRANSPORTS.playbackKey(first),env.SBB_PLAYBACK_TRANSPORTS.playbackKey(second));
  const old=await start(first);
  assert.deepEqual(loads[0],{videoId:e.youtubeId,startSeconds:30,endSeconds:60});
  assert.equal(old.state(1),true);
  env.playbackRecovery={slot:'A'};env.retryActivePlaybackFromGesture();
  assert.deepEqual(loads[1],loads[0],'retry preserved bounds');
  assert.equal(ticks.size,1);assert.equal(old.state(0),false);
  const current=env.slotAssignment.A.hosted;
  current.state(1);time=11;tick();assert.deepEqual(seeks,[30]);
  tick();time=66;tick();current.state(0);
  assert.equal(finished.length,1);assert.equal(ticks.size,0);assert.equal(code,2);
  const next=await start(second);
  assert.deepEqual(loads[2],{videoId:e.youtubeId,startSeconds:60,endSeconds:91});
  next.state(0);assert.equal(finished.length,1,'ignore old ENDED on the same video');
  time=61;next.state(1);time=91;code=0;next.state(0);tick();
  assert.equal(finished.length,2);assert.equal(ticks.size,0);
  const dropped=await start(first);env.claimSlot('A',recap,'active');dropped.state(0);assert.equal(ticks.size,0);
  env.userPlaybackSession={source:'score',match:m,fallbackItems:[first,dup,recap],failedMediaKeys:new Set()};
  await start(first);
  videoId='';assert(env.hostedPlayerError('A',player,'YouTube error 150'));
  await Promise.resolve();assert.equal(tunes.at(-1).id,recap.id);assert.equal(ticks.size,0);
  assert.equal(hp.forGame(m).length,0,'temporarily skip blocked video');
  assert.equal(await hp.play(f),true);
  assert.deepEqual(releases,['hosted roundup','hosted roundup'],'only verified selections release the curated queue');
  const episode=tunes.at(-1);
  assert.equal(episode.mediaScope,'DAY_LEAGUE');assert.equal(episode.eventId,undefined);
  await start(episode);assert.deepEqual(loads.at(-1),{videoId:f.youtubeId,startSeconds:0});
  assert(env.hostedPlayerError('A',player,'YouTube autoplay blocked'));
  assert.equal(tunes.at(-1).id,recap.id);
  await start(recap);assert.deepEqual(loads.at(-1),{videoId:recap.youtubeId,startSeconds:0});
  assert.equal(ticks.size,0);
  console.log('PASS bounded hosted playback, score fallback, identity, manual program and ordinary playback');
})().catch(err=>{console.error(err);process.exitCode=1;});
