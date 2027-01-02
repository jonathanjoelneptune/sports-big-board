/* Only the reviewed catalog can issue bounded game clips. The iframe or
   native element owns delivery. Never save a chapter as a full game video. */
(() => {
  'use strict';
  const issued=Symbol('reviewed hosted media');
  const blocked=new Map();
  const catalog=()=>window.SBB_HOSTED_CATALOG;
  const upper=v=>String(v||'').toUpperCase();
  const name=v=>String(v?.displayName||v?.name||v?.abbreviation||v||'');
  const videoId=v=>/^[\w-]{11}$/.test(String(v||''));
  const physical=e=>e.youtubeId||e.mediaId;
  const sameProgram=(a,b)=>!!(a&&b&&((a.youtubeId&&a.youtubeId===b.youtubeId)||
    (a.mediaId&&a.mediaId===b.mediaId)||(a.mediaUrl&&a.mediaUrl===b.mediaUrl)));
  const validRange=c=>Number.isSafeInteger(c?.startSeconds)&&Number.isSafeInteger(c?.endSeconds)&&
    c.startSeconds>=0&&c.endSeconds>c.startSeconds;
  const matches=(match,c)=>catalog()?.matches?.(match,c)===true;
  function approved(e,c=null){
    if(!e||(!c&&e.verifiedPlayable!==true)||!e.league||!e.date)return false;
    if(e.provider==='MLB'){
      if(e.channelId!=='MLB'||e.league!=='MLB'||!e.mediaId||e.youtubeId||!/^https:\/\/[^#]+$/.test(e.mediaUrl)||
         (c&&(c.mediaId!==e.mediaId||c.youtubeId||c.endSeconds>e.durationSeconds)))return false;
    }else if(!videoId(e.youtubeId)||e.mediaUrl)return false;
    if(c&&(c.verifiedPlayable!==true||c.narrationVerified!==true||!validRange(c)))return false;
    return catalog()?.isApproved?.(e,c)===true;
  }
  function key(item){
    const proof=item?.[issued];
    if(!proof||!item.verifiedPlayable)return '';
    const {chapter:c,episode:e}=proof;
    const native=e.provider==='MLB';
    if(item.youtubeId!==e.youtubeId||item.mediaUrl!==e.mediaUrl||
       (native&&(item.provider!=='MLB'||item.channelId!==e.channelId||item.transport!=='DIRECT_VIDEO'||item.mediaId!==e.mediaId)))return '';
    const source=native?'direct:mlb:'+e.mediaId:'youtube:'+e.youtubeId;
    if(!c)return item.hostedEpisode&&!item.hostedChapter&&item.mediaScope===(e.period==='week'?'WEEK_LEAGUE':'DAY_LEAGUE')&&
      !item.eventId&&!item.canonicalEventKey?source:'';
    if(!item.hostedChapter||item.hostedEpisode||item.narrationVerified!==true||item.canonicalEventKey!==c.canonicalEventKey||
       item.date!==c.date||item.league!==c.league||item.scoreEventId!==c.eventId||
       item.eventId!==c.eventId||item.gameDate!==c.date||item.competitionId!==c.league||item.mediaScope!=='GAME'||
       item.startSeconds!==c.startSeconds||item.endSeconds!==c.endSeconds||!validRange(item))return '';
    return source+':'+c.date+':'+c.canonicalEventKey+':'+c.startSeconds+'-'+c.endSeconds;
  }
  function isChapter(item){return !!item?.hostedChapter&&!!key(item);}
  function eligible(item){
    const proof=item?.[issued];
    return !!key(item)&&approved(proof.episode,proof.chapter)&&!(blocked.get(physical(item))>Date.now());
  }
  function reject(item,reason=''){
    if(!key(item))return;
    // A temporary startup problem need not suppress every other chapter
    // from the same show for the full publisher-refusal cooldown.
    const temporary = /autoplay blocked|error 5\b|startup|first frame|timed? ?out/i.test(reason);
    blocked.set(physical(item),Date.now()+(temporary?30000:300000));
    for(const [id,until] of blocked)if(until<=Date.now())blocked.delete(id);
  }
  function build(e,c=null,match=null){
    if(!approved(e,c)||(c&&(!matches(match,c)||!catalog().isFinal(match))))return null;
    const date=c?.date||e.date,league=upper(c?.league||e.league);
    const transport=e.provider==='MLB'
      ? {mediaId:e.mediaId,mediaUrl:e.mediaUrl,provider:'MLB',channelId:'MLB',transport:'DIRECT_VIDEO',
         externalUrl:e.url,thumbnail:e.thumbnail}
      : {youtubeId:e.youtubeId,provider:'YOUTUBE',transport:'YOUTUBE_EMBED',
         externalUrl:'https://www.youtube.com/watch?v='+e.youtubeId+(c?'&t='+c.startSeconds+'s':'')};
    const item={...transport,verifiedPlayable:true,
      source:e.source,sourceLabel:e.program||e.source,date,gameDate:date,league,competitionId:league,
      subtitle:e.program||e.source,[issued]:Object.freeze({episode:e,chapter:c})};
    if(!c)return {...item,hostedEpisode:true,id:'hosted:'+physical(e),title:e.title||e.program,
      mediaScope:e.period==='week'?'WEEK_LEAGUE':'DAY_LEAGUE',collectionPeriodKey:date,
      collectionKind:e.period==='week'?'WEEKLY_RECAP':'DAILY_RECAP',displayTier:'silver'};
    const away=match.awayTeam||match.away||c.away,home=match.homeTeam||match.home||c.home;
    return {...item,hostedChapter:true,narrationVerified:true,mediaScope:'GAME',overview:true,programType:'recap',
      id:['chapter',physical(e),c.date,c.canonicalEventKey,c.startSeconds,c.endSeconds].join(':'),
      eventId:c.eventId,scoreEventId:c.eventId,matchId:match.matchId||match.id||c.eventId,gamePk:match.gamePk,
      canonicalEventKey:c.canonicalEventKey,awayTeam:away,homeTeam:home,
      title:name(away)+' at '+name(home)+' • Game recap',recapTier:'gold',mediaObjective:'COMMENTARY',
      startSeconds:c.startSeconds,endSeconds:c.endSeconds,durationSeconds:c.endSeconds-c.startSeconds};
  }
  function forGame(match){
    return (catalog()?.forGame?.(match)||[]).map(({episode,chapter})=>chapter&&build(episode,chapter,match))
      .filter(item=>item&&!(blocked.get(physical(item))>Date.now()));
  }
  function loadParams(item){
    if(!item?.youtubeId||!eligible(item))throw new Error('Hosted media is no longer verified');
    const params={videoId:item.youtubeId,startSeconds:0};
    if(isChapter(item))Object.assign(params,{startSeconds:item.startSeconds,endSeconds:item.endSeconds});
    return params;
  }
  // Media fragments provide the browser's first boundary. Some engines
  // ignore them, and controls can seek outside them. Verify the actual media
  // clock before showing or unmuting a frame, including after a seek.
  function watchNative(item,video,source,current,complete,fail,recovered){
    if(!source||!item?.mediaUrl||!eligible(item))throw new Error('Native program is no longer verified');
    const {episode,chapter}=item[issued];
    const fragment=chapter?'#t='+chapter.startSeconds+','+chapter.endSeconds:'';
    if(source!==episode.mediaUrl+fragment)throw new Error('Native program source mismatch');
    const review=catalog().trackReview(episode,chapter);
    const events=['loadedmetadata','seeking','seeked','timeupdate','volumechange'];
    let closed=false,entered=false,correctingUntil=0,restoreAudio=false,timer=null,awaitingStart=false;
    function conceal(){
      if(!video.muted){restoreAudio=true;video.muted=true;}
      video.style.visibility='hidden';
    }
    function stop(){
      if(closed)return;
      closed=true;review.stop();
      clearInterval(timer);
      for(const type of events)video.removeEventListener(type,check);
      video.style.visibility='';
    }
    function silence(){
      video.muted=true;
      video.pause();
    }
    function rejectClock(message){
      conceal();silence();
      try{fail(new Error(message));}finally{stop();}
      return false;
    }
    function state(type){
      if(closed)return false;
      if(!current()){stop();silence();return false;}
      const now=Date.now(),t=video.currentTime;
      if(!key(item)||review.revoked()||!(Date.parse((chapter||episode).verifiedUntil)>now)||
         (chapter&&!catalog().stillReviewed(episode,chapter)))
        return rejectClock('Native program review expired or revoked');
      // currentSrc still describes the outgoing clip until the new element
      // has metadata. The src attribute changes immediately.
      if(video.getAttribute('src')!==source||video.readyState&&video.currentSrc&&video.currentSrc.split('#',1)[0]!==episode.mediaUrl)
        return rejectClock('Native program source changed');
      if(type==='playing')awaitingStart=true;
      if(!video.readyState)return false;
      if(chapter){
        const {startSeconds:start,endSeconds:end}=chapter;
        if(!Number.isFinite(t)||Number.isFinite(video.duration)&&video.duration<end-.05)
          return rejectClock('Invalid native chapter clock');
        // A media-fragment end normally emits pause, not ended. Allow
        // 40 ms of clock rounding only for that event. Keep the finished
        // movie covered until another assignment replaces it.
        if(entered&&(t>=end&&!video.seeking||type==='pause'&&t>=end-.04)){
          stop();conceal();silence();complete();return false;
        }
        if(type==='ended')return rejectClock('Native chapter ended early');
        if(t<start||t>=end||video.seeking){
          conceal();
          if(correctingUntil&&now>=correctingUntil)return rejectClock('Native chapter seek failed');
          if(!video.seeking&&!correctingUntil){
            correctingUntil=now+3000;
            try{video.currentTime=start;}catch(_){return rejectClock('Native chapter seek rejected');}
          }
          return false;
        }
      }else if(type==='ended'){
        stop();silence();complete();return false;
      }
      correctingUntil=0;
      if(type==='playing'){entered=true;awaitingStart=false;}
      else if(awaitingStart&&!video.paused&&video.readyState>=3){
        awaitingStart=false;recovered?.();
      }
      if(entered){
        video.style.visibility='';
        if(restoreAudio&&!video.paused){restoreAudio=false;video.muted=false;}
      }
      return entered;
    }
    function check(event){state(event?.type);}
    video.muted=true;
    if(chapter)conceal();
    for(const type of events)video.addEventListener(type,check);
    // Covers seeks without a new playing event and revocation while paused.
    timer=setInterval(check,chapter?60:500);
    return {stop,state,closed:()=>closed,ready:()=>entered&&!closed&&!correctingUntil&&!video.seeking};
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
    build,loadParams,watch,watchNative,sameProgram,reject});
})();
