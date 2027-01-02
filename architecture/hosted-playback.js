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
  const validRange=c=>Number.isSafeInteger(c?.startSeconds)&&Number.isSafeInteger(c?.endSeconds)&&
    c.startSeconds>=0&&c.endSeconds>c.startSeconds;
  const matches=(match,c)=>catalog()?.matches?.(match,c)===true;
  function approved(e,c=null){
    if(!videoId(e?.youtubeId)||(!c&&e.verifiedPlayable!==true)||!e.league||!e.date)return false;
    if(c&&(c.verifiedPlayable!==true||c.narrationVerified!==true||!validRange(c)))return false;
    return catalog()?.isApproved?.(e,c)===true;
  }
  function key(item){
    const proof=item?.[issued];
    if(!proof||!item.verifiedPlayable||item.youtubeId!==proof.episode.youtubeId)return '';
    const c=proof.chapter;
    if(!c)return item.hostedEpisode&&!item.hostedChapter?'youtube:'+item.youtubeId:'';
    if(!item.hostedChapter||item.hostedEpisode||item.narrationVerified!==true||item.canonicalEventKey!==c.canonicalEventKey||
       item.date!==c.date||item.league!==c.league||item.scoreEventId!==c.eventId||
       item.eventId!==c.eventId||item.gameDate!==c.date||item.competitionId!==c.league||item.mediaScope!=='GAME'||
       item.startSeconds!==c.startSeconds||item.endSeconds!==c.endSeconds||!validRange(item))return '';
    return 'youtube:'+item.youtubeId+':'+c.date+':'+c.canonicalEventKey+':'+c.startSeconds+'-'+c.endSeconds;
  }
  function isChapter(item){return !!item?.hostedChapter&&!!key(item);}
  function eligible(item){
    const proof=item?.[issued];
    return !!key(item)&&approved(proof.episode,proof.chapter)&&!(blocked.get(item.youtubeId)>Date.now());
  }
  function reject(item,reason=''){
    if(!key(item))return;
    // A temporary startup problem need not suppress every other chapter
    // from the same show for the full publisher-refusal cooldown.
    const temporary = /autoplay blocked|error 5\b|startup|first frame|timed? ?out/i.test(reason);
    blocked.set(item.youtubeId,Date.now()+(temporary?30000:300000));
    for(const [id,until] of blocked)if(until<=Date.now())blocked.delete(id);
  }
  function build(e,c=null,match=null){
    if(!approved(e,c)||(c&&(!matches(match,c)||!catalog().isFinal(match))))return null;
    const date=c?.date||e.date,league=upper(c?.league||e.league);
    const item={youtubeId:e.youtubeId,verifiedPlayable:true,provider:'YOUTUBE',transport:'YOUTUBE_EMBED',
      source:e.source,sourceLabel:e.program||e.source,date,gameDate:date,league,competitionId:league,
      externalUrl:'https://www.youtube.com/watch?v='+e.youtubeId+(c?'&t='+c.startSeconds+'s':''),
      subtitle:e.program||e.source,[issued]:Object.freeze({episode:e,chapter:c})};
    if(!c)return {...item,hostedEpisode:true,id:'hosted:'+e.youtubeId,title:e.title||e.program,
      mediaScope:e.period==='week'?'WEEK_LEAGUE':'DAY_LEAGUE',collectionPeriodKey:date,
      collectionKind:e.period==='week'?'WEEKLY_RECAP':'DAILY_RECAP',displayTier:'silver'};
    const away=match.awayTeam||match.away||c.away,home=match.homeTeam||match.home||c.home;
    return {...item,hostedChapter:true,narrationVerified:true,mediaScope:'GAME',overview:true,programType:'recap',
      id:['chapter',e.youtubeId,c.date,c.canonicalEventKey,c.startSeconds,c.endSeconds].join(':'),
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
  function watch(item,player,current,complete,fail,recovered){
    let entered=false,closed=false,timer=null,correcting=false,deadline=0,restoreAudio=false;
    const chapter=isChapter(item);
    if(!key(item))throw new Error('Invalid hosted media');
    const review=chapter?catalog().trackReview?.(item[issued].episode,item[issued].chapter):null;
    function stop(){
      closed=true;
      review?.stop();
      if(timer!==null)clearInterval(timer);
      timer=null;
    }
    function silence(){
      try{player.mute();}catch(_){}
      try{player.pauseVideo();}catch(_){}
    }
    function finish(){
      stop(); // PAUSED/ENDED can arrive synchronously or late
      silence();
      complete();
    }
    function rejectClock(error){
      // The app owns the fallback and checks that this assignment is open.
      try{fail(error);}finally{stop();if(current())silence();}
      return false;
    }
    function state(code,poll=false){
      if(closed)return false;
      if(!current()){stop();return false;}
      if(chapter&&(!key(item)||review?.revoked()||Date.parse(item[issued].chapter.verifiedUntil)<=Date.now()||
         !catalog().stillReviewed(item[issued].episode,item[issued].chapter)))
        return rejectClock(new Error('Chapter review expired or revoked'));
      let t,actual;
      try{
        // A publisher suggestion can replace the iframe video without changing
        // our slot assignment. Its clock must never satisfy this chapter.
        actual=chapter&&player.getVideoData?.()?.video_id;
        t=player.getCurrentTime?.();
      }catch(err){return rejectClock(err);}
      if(actual&&actual!==item.youtubeId){
        if(!entered&&!deadline)return false; // previous assignment still leaving
        return rejectClock(new Error('Chapter video changed'));
      }
      if(code===0){
        if(!entered)return false; // an old chapter's delayed ENDED
        if(chapter&&(!Number.isFinite(t)||t<item.endSeconds-1)){
          if(player.getPlayerState?.()===0)return rejectClock(new Error('Chapter ended early'));
          return false;
        }
        finish();return false;
      }
      if(chapter){
        if(entered&&t>=item.endSeconds){finish();return false;}
        if(deadline&&Date.now()>=deadline&&(!Number.isFinite(t)||t<item.startSeconds||t>=item.endSeconds))
          return rejectClock(new Error('Chapter clock outside verified bounds'));
        if(code===1&&(!Number.isFinite(t)||t<item.startSeconds||t>=item.endSeconds)){
          // The iframe's controls allow a seek outside the clip. Silence it
          // until its clock returns to this chapter. A failed seek must stop.
          if(!deadline){
            deadline=Date.now()+1500;
            try{restoreAudio=player.isMuted?.()===false;player.mute();}catch(err){return rejectClock(err);}
          }
          if(!correcting&&Number.isFinite(t)){
            correcting=true;
            try{player.seekTo(item.startSeconds,true);}catch(err){return rejectClock(err);}
          }
          return false;
        }
      }
      if(code===1){
        const first=!entered;
        entered=true;correcting=false;deadline=0;
        if(restoreAudio){restoreAudio=false;try{player.unMute();}catch(_){}}
        // Some players stay PLAYING through a seek and emit no new callback.
        if(first&&poll)recovered?.();
      }
      return code!==1||entered;
    }
    if(chapter)timer=setInterval(()=>{
      if(!current()){stop();return;}
      if(!entered&&!deadline){
        if(review?.revoked())rejectClock(new Error('Chapter review revoked'));
        return; // never accept the previous iframe clock as a start
      }
      try{state(player.getPlayerState(),true);}catch(err){if(!closed)rejectClock(err);}
    },100);
    return {stop,state,ready:()=>entered&&!closed&&!deadline,closed:()=>closed};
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
