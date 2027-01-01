'use strict';
// Exercise the real catalog, classifications, game resolver, score/ribbon selection,
// explicit show -> game dispatch, date queue and iframe clock without network I/O.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const read=p=>fs.readFileSync(path.resolve(__dirname,'..',p),'utf8'),app=read('app.js');
const leagues=['NBA','NFL','NHL','MLB','EPL','MLS','NCAAF'];
const day='2026-12-30',published='2026-12-31',id='svpNight001',noop=()=>{};
let now=Date.parse(published+'T15:00Z'),local='',requests=0,actions=[],rendered=0;
const until=new Date(now+600000).toISOString(),proof={verifiedPlayable:true,verifiedUntil:until};
const games=leagues.map((league,i)=>({league,date:day,status:'Final',away:'Away',home:'Home',
  ...(league==='MLB'?{gamePk:i+20}:{eventId:String(i+20)})}));
const chapters=games.map(({league},i)=>({league,date:day,eventId:String(i+20),canonicalEventKey:league+':'+(i+20),
  startSeconds:10+i*30,endSeconds:28+i*30,...proof,narrationVerified:true}));
const candidate={...chapters[0],verifiedPlayable:false,narrationVerified:false};
const episode={youtubeId:id,program:'SportsCenter with Scott Van Pelt',title:'Highlights',source:'ESPN',date:published,
  league:'ALL',period:'day',durationSeconds:220,verifiedPlayable:false,chapters:[
    candidate,...chapters.slice(1),{...candidate,endSeconds:221},{...candidate,league:'ALL',canonicalEventKey:'ALL:20'},
    {...candidate,youtubeId:'otherShow01'},{...candidate,startSeconds:1.5}]};
const silver={id:'silver',league:'NBA',gameDate:day,mediaScope:'DAY_LEAGUE',youtubeId:id,verifiedPlayable:true};
const duplicate={...games[0],id:'unbounded',youtubeId:id,mediaScope:'GAME',verifiedPlayable:true};
const green={...duplicate,id:'green',youtubeId:'quickRecap1',title:'Game recap',overview:true};
let rows=games,snapshot=[],ordinary=[duplicate,green,silver];
const ticks=new Set(),tick=()=>[...ticks].forEach(fn=>fn());
const env={console:{...console,info:noop},addEventListener:noop,URLSearchParams,performance,document:{addEventListener:noop},
  Date:class extends Date{static now(){return now;}},setInterval(fn){ticks.add(fn);return fn;},clearInterval(fn){ticks.delete(fn);},
  scoreBrowseDate:day,scoreRibbonLeagueFilter:'ALL',scoreMatchesForDate:()=>rows,scoreMediaForDate:()=>[],localDateISO:()=>published,
  SBB_CHAPTER_REVIEW:{until:(e,c)=>e.youtubeId===id&&c.canonicalEventKey==='NBA:20'?local:''},
  apiJsonTimed:async url=>{
    if(url.includes('ribbon-snapshot'))return {ok:true,date:day,scoreRowsByLeague:{NBA:snapshot}};
    ++requests;return {ok:true,ready:true,episodes:[episode]};
  },
  renderScoresFromMatchesCombined(){rendered++;},ROUNDUPS_BY_DATE:new Map([[day,[silver,duplicate]]]),
  GENERAL_PROGRAM:[],PROGRAM:[],currentIndex:0,standbyIndex:0,manualPauseRequested:false,visibilityResumeWanted:false,
  playbackSelectionToken:1,sportsBigBoardStarted:true,FORCE_BLUE_TEST:false,sbbPlaybackAllowed:()=>true,
  TRANSIENT_UNPLAYABLE_MEDIA:new Map(),RUNTIME_UNPLAYABLE_MEDIA:new Set(),isNativeItem:x=>!!x?.mediaUrl,
  isContextItem:()=>false,isFinal:x=>x.status==='Final',isTopPlaysItem:()=>false,clip:i=>env.PROGRAM[i],
  scoreRibbonImportance:()=>1,scoreRibbonStableGameKey:g=>g.league+':'+(g.eventId||g.gamePk),
  isExtendedRecap:()=>false,preferGameOverviews:x=>x,expandMediaVersions:x=>x,externalMediaItemsForGame:()=>[],
  scoreCardPlayableItems:g=>g.league==='NBA'?ordinary:[],scoreCardPlayableItemsForIntent:async g=>({items:env.scoreCardPlayableItems(g)}),
  attachRecapAlternates:(x,list)=>({...x,recapAlternates:list.filter(y=>y.id!==x.id)}),scoreIntentCurrent:()=>true,
  beginScoreClickTrace:noop,markScoreClickStage:noop,rememberScoreMediaPreflight:noop,rememberRecentScoreMedia:noop,
  isScoreMediaPrimed:()=>false,activatePlaybackDateContext:noop,beginScorePlaybackSession:x=>{env.session=x;},
  providerForItem:()=> 'YOUTUBE',gameLabel:()=> 'Away at Home',setFeedNote:noop,showBumper:noop,
  fetch:async()=>({}),tuneProgramIndexV5:i=>actions.push(env.PROGRAM[i])};
env.window=env;vm.createContext(env);
for(const script of ['hosted-catalog','hosted-playback','playback-transports','media-classifier','media-scope','media-manifest','media-resolver']){
  vm.runInContext(read('architecture/'+script+'.js'),env);
}
for(const name of ['scoreEventDate','roundupDate','roundupLeague','roundupMediaForScoreDate','hostedGameChoices','scoreCardPlaybackSelection',
  'playbackItemKey','playbackExternalSourceUrl','scoreMediaAirReady','runtimeMediaUsable','scoreMediaReadiness','readinessState','isFullRecapCandidate',
  'scoreHighlightTypeForItem','highlightType','scoreCardAvailability','programForScoreDate','sameCanonicalGame','sameGameProgramItem',
  'isGoldRecap','playGameHighlights','resolveScoreIntentMediaPlan','scoreSelectionItemsForCandidate','curatedScoreClickItems']){
  let start=app.indexOf('function '+name+'(');assert(start>=0,name);
  if(app.slice(start-6,start)==='async ')start-=6;
  const line=app.indexOf('\n',start),end=app[line-1]==='}'?line:app.indexOf('\n}',line)+2;
  vm.runInContext(app.slice(start,end),env);
}
vm.runInContext(app.slice(app.indexOf('let hostedSelectionId='),app.indexOf('function gameLabel(m)')),env);
const hp=env.SBB_HOSTED_PLAYER,cat=env.SBB_HOSTED_CATALOG,manifest=env.SBB_MEDIA_MANIFEST;
(async()=>{
  manifest.ingest(games[0],[duplicate]);assert.equal(manifest.list(games[0]).length,1);
  await cat.warm(day);
  assert.equal(manifest.list(games[0]).length,0,'earlier unbounded game asset suppressed after catalog discovery');
  assert.equal(env.runtimeMediaUsable(duplicate),false);
  assert.equal(env.runtimeMediaUsable({...duplicate,id,youtubeId:''}),false);
  assert.equal(env.runtimeMediaUsable({...duplicate,displayTier:'silver'}),false);
  assert.equal(env.roundupMediaForScoreDate(day).length,1,'independently approved Silver collection survives');
  assert.equal(env.roundupMediaForScoreDate(day)[0].id,'silver');
  assert.equal(env.scoreCardAvailability(games[0]).type,'recap','no automatic promotion from Silver');
  assert.equal(hp.forGame(games[0]).length,0);
  local=until;
  await cat.warm(day,true);
  assert.equal(requests,2);assert.equal(rendered,2);
  const [show]=(await cat.list(day,'game')).episodes;
  assert.equal(show.chapters.length,7);
  const [first]=show.chapters;
  assert.equal(first.localReview,true);assert.equal(candidate.verifiedPlayable,false);
  assert.equal(hp.build(show),null,'local review cannot approve the whole episode');
  for(const game of games){
    const [item]=hp.forGame(game);
    assert.equal(item.league,game.league);assert.equal(item.gameDate,day);
    assert.equal(env.scoreCardAvailability(game).type,'gold');
    assert.equal(env.scoreCardAvailability(game).availability.gold,true);
    assert.equal(hp.loadParams(item).startSeconds,chapters[leagues.indexOf(game.league)].startSeconds);
    assert.equal(hp.build(show,first,{...game,status:'In Progress'}),null);
  }
  const queue=env.programForScoreDate(day);
  assert.equal(queue.length,7);assert.equal(new Set(queue.map(hp.key)).size,7);
  assert(queue.every(hp.isChapter));assert.equal(queue[0].hostedFallbacks.length,1);
  assert.equal(queue[0].hostedFallbacks[0].youtubeId,green.youtubeId);
  assert.equal(env.playbackExternalSourceUrl(queue[0]),'','no open-ended watch page as game recovery');
  assert.equal(env.sameGameProgramItem(queue[0],queue[1]),false);
  assert.equal(env.sameCanonicalGame(queue[0],{...green,date:published}),false);
  assert.equal(env.sameCanonicalGame(queue[0],{...green,scoreEventId:'different'}),false);
  assert.equal(env.sameCanonicalGame(queue[0],green),true);
  manifest.ingest(games[0],[queue[0],duplicate,silver]);manifest.markPlaying(games[0],queue[0]);
  assert.equal(manifest.get(games[0]).assets.length,1);
  assert.equal(manifest.list(games[0])[0].id,'green');
  assert.equal(await hp.play(show,first),true);
  assert.equal(actions.at(-1).id,queue[0].id);assert.equal(env.session.playbackDate,day);
  assert.equal(env.session.match,games[0]);assert.equal(env.PROGRAM.length,1);
  assert.equal(await hp.play(show,show.chapters[3]),true,'MLB gamePk without a separate eventId');
  assert.equal(actions.at(-1).id,queue[3].id);
  assert.equal(hp.build(show,{...first,youtubeId:'otherShow01'},games[0]),null);
  assert.equal(hp.build(show,first,{...games[0],date:published}),null);
  assert.equal(hp.build(show,first,{...games[0],league:'EPL'}),null);
  assert.equal(hp.isChapter({...queue[0],gameDate:published}),false);
  assert.throws(()=>hp.loadParams(JSON.parse(JSON.stringify(queue[0]))));
  assert.throws(()=>hp.loadParams({...queue[0],endSeconds:150}));
  rows=[];snapshot=[{...games[0],date:published}];assert.equal(await hp.play(show,first),false);
  snapshot=[{...games[0],league:'NFL'}];assert.equal(await hp.play(show,first),false);
  snapshot=[{...games[0],status:'Postponed'}];assert.equal(await hp.play(show,first),false);
  snapshot=[games[0]];assert.equal(await hp.play(show,first),true);
  rows=[games[0],games[0]];assert.equal(await hp.play(show,first),false);
  rows=games;
  // Simulate the same iframe moving between games, losing its time reading,
  // ignoring a back-seek and refusing to emit a new PLAYING after recovery.
  let time=0,muted=false,paused=false,done=0,failed=0,recovered=0,seeks=[];
  const player={getCurrentTime:()=>time,getPlayerState:()=>paused?2:1,isMuted:()=>muted,
    mute(){muted=true;},unMute(){muted=false;},pauseVideo(){paused=true;},seekTo:t=>seeks.push(t)};
  const start=()=>hp.watch(queue[0],player,()=>true,()=>done++,()=>failed++,()=>recovered++);
  const a=start();assert.equal(a.state(1),false);assert(muted);assert.deepEqual(seeks,[10]);
  time=10;tick();assert(a.ready());assert.equal(recovered,1);assert(!muted);
  time=8;tick();assert(muted);assert(!a.ready());time=11;tick();assert(!muted);
  time=28;tick();a.state(0);assert(paused&&muted);assert.equal(done,1);assert.equal(ticks.size,0);
  paused=false;time=11;const b=start();assert(b.state(1));time=0;tick();now+=1501;tick();
  assert(paused&&muted&&b.closed());assert.equal(failed,1);assert.equal(done,1);
  paused=false;time=NaN;const c=start();assert.equal(c.state(1),false);now+=1501;tick();
  assert(paused&&muted&&c.closed());assert.equal(failed,2);assert.equal(ticks.size,0);
  time=10;paused=false;const d=start();assert(d.state(1));
  local='';
  assert.equal(cat.isApproved(show,first),false,'undo takes effect before a network refresh');
  assert.equal(hp.eligible(queue[0]),false);assert.equal(hp.forGame(games[0]).length,0);
  assert.equal(await hp.play(show,first),false);assert.throws(()=>hp.loadParams(queue[0]));
  tick();assert(d.closed()&&paused&&muted);assert.equal(ticks.size,0);
  await cat.warm(day,true);assert.equal(hp.eligible(queue[0]),false);
  assert.equal(env.scoreCardAvailability(games[0]).type,'recap');
  assert.equal(await hp.play(show,first),false);
  assert.equal(hp.forGame(games[1]).length,1,'other approved games remain available');
  console.log('PASS mixed-show Gold, local approvals, seven leagues, Silver isolation, score dispatch, date queue and clock guard');
})().catch(err=>{console.error(err);process.exitCode=1;});
