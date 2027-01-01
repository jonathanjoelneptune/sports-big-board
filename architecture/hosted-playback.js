/* Only the reviewed catalog can issue bounded game clips. The official iframe
   still owns delivery, seeking and playback. Never save a chapter as the whole
   YouTube video in the generic per-game media manifest. */
(() => {
  'use strict';
  const issued=Symbol('reviewed hosted media');
  const blocked=new Map();
  const catalog=()=>window.SBB_HOSTED_CATALOG;
  const upper=v=>String(v||'').toUpperCase();
  const name=v=>String(v?.displayName||v?.name||v?.abbreviation||v||'');
  const videoId=v=>/^[\w-]{11}$/.test(String(v||''));
  const validRange=c=>Number.isFinite(c?.startSeconds)&&Number.isFinite(c?.endSeconds)&&
    c.startSeconds>=0&&c.endSeconds>c.startSeconds;
  function matches(match,c){
    if(!match||!c?.eventId||c.canonicalEventKey!==upper(c.league)+':'+c.eventId)return false;
    const league=upper(match.competitionId||match.__sbbLeague||match.league);
    const date=String(match.scheduledGameDate||match.__sbbDate||match.gameDate||match.date||'').slice(0,10);
    if(!league||league!==upper(c.league)||!date||date!==c.date)return false;
    if(match.canonicalEventKey)return match.canonicalEventKey===c.canonicalEventKey;
    return [match.scoreEventId,match.espnEventId,match.gameCenterEventId,match.eventId,match.matchId,match.id,match.gamePk]
      .some(id=>id!=null&&String(id)===String(c.eventId));
  }
  function approved(e,c=null){
    if(!videoId(e?.youtubeId)||(!c&&e.verifiedPlayable!==true)||!e.league||!e.date)return false;
    if(c&&(c.verifiedPlayable!==true||c.narrationVerified!==true||!validRange(c)||upper(c.league)!==upper(e.league)))return false;
    return catalog()?.isApproved?.(e,c)===true;
  }
  function key(item){
    const proof=item?.[issued];
    if(!proof||!item.verifiedPlayable||item.youtubeId!==proof.episode.youtubeId)return '';
    const c=proof.chapter;
    if(!c)return item.hostedEpisode?'youtube:'+item.youtubeId:'';
    if(!item.hostedChapter||item.narrationVerified!==true||item.canonicalEventKey!==c.canonicalEventKey||
       item.eventId!==c.eventId||item.gameDate!==c.date||item.competitionId!==c.league||item.mediaScope!=='GAME'||
       item.startSeconds!==c.startSeconds||item.endSeconds!==c.endSeconds||!validRange(item))return '';
    return 'youtube:'+item.youtubeId+':'+c.canonicalEventKey+':'+c.startSeconds+'-'+c.endSeconds;
  }
  function isChapter(item){return !!item?.hostedChapter&&!!key(item);}
  function eligible(item){
    const proof=item?.[issued];
    return !!key(item)&&approved(proof.episode,proof.chapter)&&!(blocked.get(item.youtubeId)>Date.now());
  }
  function reject(item){
    if(!key(item))return;
    blocked.set(item.youtubeId,Date.now()+300000);
    for(const [id,until] of blocked)if(until<=Date.now())blocked.delete(id);
  }
  function build(e,c=null,match=null){
    if(!approved(e,c)||(c&&!matches(match,c)))return null;
    const date=c?.date||e.date,league=upper(e.league);
    const item={youtubeId:e.youtubeId,verifiedPlayable:true,provider:'YOUTUBE',transport:'YOUTUBE_EMBED',
      source:e.source,sourceLabel:e.program||e.source,date,gameDate:date,league,competitionId:league,
      externalUrl:'https://www.youtube.com/watch?v='+e.youtubeId+(c?'&t='+c.startSeconds+'s':''),
      subtitle:e.program||e.source,[issued]:{episode:e,chapter:c}};
    if(!c)return {...item,hostedEpisode:true,id:'hosted:'+e.youtubeId,title:e.title||e.program,
      mediaScope:e.period==='week'?'WEEK_LEAGUE':'DAY_LEAGUE',collectionPeriodKey:date,
      collectionKind:e.period==='week'?'WEEKLY_RECAP':'DAILY_RECAP',displayTier:'silver'};
    const away=match.awayTeam||match.away||c.away,home=match.homeTeam||match.home||c.home;
    return {...item,hostedChapter:true,narrationVerified:true,mediaScope:'GAME',overview:true,programType:'recap',
      id:['chapter',e.youtubeId,c.canonicalEventKey,c.startSeconds,c.endSeconds].join(':'),
      eventId:c.eventId,scoreEventId:c.eventId,matchId:match.matchId||match.id||c.eventId,gamePk:match.gamePk,
      canonicalEventKey:c.canonicalEventKey,awayTeam:away,homeTeam:home,
      title:name(away)+' at '+name(home)+' • Game recap',recapTier:'gold',mediaObjective:'COMMENTARY',
      startSeconds:c.startSeconds,endSeconds:c.endSeconds,durationSeconds:c.endSeconds-c.startSeconds};
  }
  function forGame(match){
    return (catalog()?.forGame?.(match)||[]).map(({episode,chapter})=>chapter&&build(episode,chapter,match))
      .filter(item=>item&&!(blocked.get(item.youtubeId)>Date.now()));
  }
  function loadParams(item){
    if(!eligible(item))throw new Error('Hosted media is no longer verified');
    const params={videoId:item.youtubeId,startSeconds:0};
    if(isChapter(item))Object.assign(params,{startSeconds:item.startSeconds,endSeconds:item.endSeconds});
    return params;
  }
  // YouTube drops endSeconds after seekTo. A single clock guard is scoped to
  // this slot assignment, never just the video ID shared by multiple games.
  function watch(item,player,current,complete,fail){
    let entered=false,closed=false,timer=null,seeking=false;
    const chapter=isChapter(item);
    function stop(){
      closed=true;
      if(timer!==null)clearInterval(timer);
      timer=null;
    }
    function finish(){
      stop(); // PAUSED/ENDED can arrive synchronously or late
      try{player.mute();player.pauseVideo();}catch(_){}
      complete();
    }
    function state(code){
      if(closed)return false;
      if(!current()){stop();return false;}
      const t=Number(player.getCurrentTime?.());
      if(code===0){
        if(!entered)return false; // an old chapter's delayed ENDED
        if(chapter&&(!Number.isFinite(t)||t<item.endSeconds-1)){
          if(player.getPlayerState?.()===0)fail(new Error('Chapter ended early'));
          return false;
        }
        finish();return false;
      }
      if(chapter&&Number.isFinite(t)){
        if(entered&&t>=item.endSeconds){finish();return false;}
        if(code===1&&(t<item.startSeconds-0.25||t>=item.endSeconds)){
          if(seeking)return false;
          seeking=true;
          try{player.seekTo(item.startSeconds,true);}catch(err){fail(err);stop();}
          return false;
        }
      }
      if(code===1){entered=!chapter||Number.isFinite(t);seeking=false;}
      return code!==1||entered;
    }
    if(chapter)timer=setInterval(()=>{
      if(!current()){stop();return;}
      if(!entered&&!seeking)return; // never accept the previous iframe clock as a start
      try{state(player.getPlayerState());}catch(err){fail(err);stop();}
    },150);
    return {stop,state,ready:()=>entered&&!closed,closed:()=>closed};
  }
  let start=null;
  async function play(episode,chapter=null){
    if(!start||!approved(episode,chapter))return false;
    try{return !!(await start(episode,chapter));}
    catch(err){console.warn('[SBB] Hosted program unavailable',err);return false;}
  }
  window.SBB_HOSTED_PLAYER=Object.freeze({play,bind:fn=>{start=fn;},key,isChapter,eligible,matches,forGame,
    build,loadParams,watch,reject});
})();
