'use strict';
// Drive the production launch, merge, queue and standby code. A single league
// can return one game before the foreground catalog request completes.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const app=fs.readFileSync(path.resolve(__dirname,'../app.js'),'utf8');
const today='2027-01-01',previous='2026-12-31',noop=()=>{},empty=()=>[];
const game=(id,day=today)=>({id,eventId:id,competitionId:'NHL',gameDate:day,league:'NHL',verifiedPlayable:true,
  mediaUrl:'movie-'+id,overview:true});
const current=game('one'),second=game('two'),yesterday=game('three',previous);
const tunes=[],deferred=[],played=new Set(),advanced=[],notes=[];
const env={console,Promise,PROGRAM:[],GENERAL_PROGRAM:[],currentIndex:0,standbyIndex:0,activeSlot:'A',
  slotAssignment:{},manualPauseRequested:false,playbackDateContext:null,userPlaybackSession:null,manualRecapAlternate:null,
  initialized:true,sportsBigBoardStarted:true,FORCE_BLUE_TEST:false,LEAGUES:{},scoreBrowseDate:today,
  startupLiveAutoplayDone:false,startupAutoplayAttempted:false,transitionRecoveryAttempts:0,transitionInFlight:false,
  LIVE_CANDIDATES_BY_LEAGUE:new Map(),RAPID_MLB_CANDIDATES:[],SPORTS_EVENT_CANDIDATES:[],TOP_PLAYS_CANDIDATES:[],
  localDateISO:n=>n===0?today:previous,mediaMatchesKnownGame:()=>true,isFreshProgrammingItem:()=>true,
  buildGeneratedTopPlays:empty,updateRecapCandidateRegistry:noop,requestAIProgrammingRanks:noop,
  isContextItem:()=>false,isTopPlaysItem:()=>false,isNativeItem:x=>!!x.mediaUrl,isFullRecapCandidate:x=>!!x?.overview,
  choosePrimaryRecap:rows=>rows[0],attachRecapAlternates:x=>x,collapseCanonicalGameMedia:x=>x,
  programUnitScore:()=>1,programUnitPublishedMs:()=>1,roundupMediaForScoreDate:empty,
  isGamePlayed:x=>played.has(x.eventId),markGamePlayed:x=>played.add(x.eventId),showAllCaughtUp:()=>advanced.push('done'),
  advance:()=>advanced.push(env.nextVisibleQueueIndex()),continueNewlyDiscoveredDateMedia:()=>false,
  sameGameProgramItem:(x,y)=>x.eventId===y.eventId,programGameIdentity:x=>x.eventId,playbackItemKey:x=>x?.mediaUrl,
  runtimeMediaUsable:x=>!x.failed,nativeEl:noop,standbyRejected:()=>false,backgroundWarmAllowed:()=>false,
  deferStandbyWithoutPenalty:(slot,i)=>deferred.push(i),videoReady:{},otherSlot:()=> 'B',
  setFeedNote:s=>notes.push(s),showBumper:noop,preflightUpcomingProgram:noop,renderQueue:noop,renderMetadata:noop,
  setTimeout:noop,clip:i=>env.PROGRAM[i],
  tuneProgramIndexV5(i){
    env.currentIndex=i;tunes.push(env.PROGRAM[i].mediaUrl);
    env.slotAssignment.A={key:env.PROGRAM[i].mediaUrl,role:'active'};return Promise.resolve();
  }};
env.window=env;vm.createContext(env);
for(const name of ['mergeLiveProgram','visibleQueueEntries','nextVisibleQueueIndex','manualQueueAdvance','prepareStandby',
  'advanceAfterCompletedItem','nextUnplayedIndex','reconcileActiveSlot','primeLaunchProgram']){
  const begin=app.indexOf((name==='primeLaunchProgram'?'async ':'')+'function '+name+'(');
  assert(begin>=0,name);
  vm.runInContext(app.slice(begin,app.indexOf('\n}',begin)+2),env);
}
(async()=>{
  let release;
  const pending=new Promise(resolve=>{release=resolve;});
  env.SBB_VIRTUAL_RIBBON={peekSnapshot:d=>d===previous?[yesterday]:null,fetchSnapshot:()=>pending};
  env.launchGames=rows=>rows;
  const launch=env.primeLaunchProgram();
  env.mergeLiveProgram([current],false);
  env.mergeLiveProgram([current],true);
  assert.deepEqual(tunes,['movie-one'],'the earliest useful response owns the single initial load');
  assert.equal(env.nextVisibleQueueIndex(),-1);
  assert.equal(env.prepareStandby('B',0),false,'late iframe bootstrap cannot duplicate the active media');
  assert.deepEqual(deferred,[]);
  assert.equal(env.manualQueueAdvance(),false);
  assert.equal(notes.length,1);assert.deepEqual(advanced,[],'empty Next must not pause or end the current game');
  release([current,second]);await launch;
  assert.deepEqual(tunes,['movie-one'],'late snapshots cannot restart the selected game');
  assert.deepEqual([...env.visibleQueueEntries()].map(x=>x.item.id),['two','three'],'combine both dates in the same league');
  assert(env.manualQueueAdvance());assert.deepEqual(tunes,['movie-one','movie-two']);
  env.PROGRAM=[second,{...second,id:'same-source',eventId:'other'}, {...second,id:'alternate',mediaUrl:'alternate'},
    {...current,failed:true},yesterday];env.currentIndex=0;
  assert.equal(env.nextVisibleQueueIndex(),4,'skip aliases, another recap for this game, and failed media');
  env.advanceAfterCompletedItem();assert.deepEqual(advanced,[4]);
  const firstPlay={...current,overview:false},lastPlay={...firstPlay,id:'last',mediaUrl:'last'};
  env.PROGRAM=[firstPlay,lastPlay];env.currentIndex=0;
  env.advanceAfterCompletedItem();assert.equal(advanced.at(-1),1,'a different play of the same game is valid');
  env.currentIndex=1;env.advanceAfterCompletedItem();
  assert.equal(advanced.at(-1),'done','the last play never starts the same reel again');
  assert.equal(env.nextVisibleQueueIndex(),-1);
  env.PROGRAM=[yesterday];env.currentIndex=0;
  env.sbbPlaybackAllowed=()=>true;env.enforceSingleAudibleSlot=noop;
  env.configureSlotForItem=()=>assert.fail('controller owns the active load');
  env.reconcileActiveSlot({autoplay:true});
  assert.deepEqual(tunes,['movie-one','movie-two','movie-three']);
  const ranked=['first','hot','third'].map(id=>({...game(id),canonicalEventKey:'NHL:'+id,duration:72,recapTier:'green'}));
  env.nativeEl=()=>({__sbbOpening:{key:'NHL:hot',mediaUrl:'movie-hot'}});
  env.LIVE_CANDIDATES_BY_LEAGUE.clear();
  env.PROGRAM=[];env.currentIndex=0;env.startupLiveAutoplayDone=false;
  env.mergeLiveProgram(ranked,true);
  assert.equal(tunes.at(-1),'movie-hot');
  assert.equal(env.clip(env.nextVisibleQueueIndex()).id,'first');
  env.mergeLiveProgram(ranked,false);
  assert.equal(env.clip(env.nextVisibleQueueIndex()).id,'first','refresh must preserve the initial standby');
  console.log('PASS single startup load, late queue fill, no self-promotion, manual Next and finite blue reels');
})().catch(e=>{console.error(e);process.exitCode=1;});
