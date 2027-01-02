/* One bounded, read-only view of episode and chapter reviews. Dates refer to games,
   never the browser's conversion of the publisher's upload timestamp. */
(()=>{
  'use strict';
  const cache=new Map(), inFlight=new Map(), activeReviews=new Set();
  const knownShows=new Set();
  const isProgram=id=>knownShows.has(id);
  const leagues=new Set(['NBA','NFL','NHL','MLB','EPL','MLS','NCAAF']);
  const collectionScopes=new Set(['DAY_LEAGUE','WEEK_LEAGUE','ROUND_LEAGUE','SEASON_LEAGUE']);
  // A Silver listing can still launch the original show. Its full-length
  // asset must never enter a game's queue, even before chapter discovery.
  const collection=item=>item?.mediaScope?collectionScopes.has(item.mediaScope):
    item?.displayTier==='silver'||item?.collectionTier==='silver';
  const physicalId=item=>item?.youtubeId||(!item?.mediaUrl&&item?.id);
  const isWholeProgram=item=>!!item&&!item.hostedChapter&&
    (!!item.hostedEpisode||isProgram(physicalId(item))||collection(item));
  const unboundedGame=item=>isProgram(physicalId(item))&&!item.hostedChapter&&!item.hostedEpisode&&!collection(item);
  const dayPattern=/^\d{4}-\d{2}-\d{2}$/, vidPattern=/^[A-Za-z0-9_-]{11}$/;
  const age=120000;
  let serial=0;
  const hostedDate=m=>String(m?.scheduledGameDate||m?.__sbbDate||m?.gameDate||m?.date||'').slice(0,10);
  const leagueOf=m=>String(m?.competitionId||m?.__sbbLeague||m?.league||'').toUpperCase();
  const playable=row=>row?.verifiedPlayable===true&&Date.parse(row.verifiedUntil)>Date.now();
  const stillReviewed=(episode,chapter)=>!chapter?.localReview||
    Date.parse(window.SBB_CHAPTER_REVIEW?.until?.(episode,chapter))>Date.now();
  function matches(m,c){
    const lg=leagueOf(m);
    if(!leagues.has(lg)||c?.league!==lg||!c.eventId||c.canonicalEventKey!==lg+':'+c.eventId||
      !dayPattern.test(c.date)||hostedDate(m)!==c.date)return false;
    if(m.canonicalEventKey)return m.canonicalEventKey===c.canonicalEventKey;
    // Follow HistoryRepository.event_id_for. An incidental lower-priority ID
    // (e.g. an asset ID or another provider's ID) cannot override the event.
    const id=[m.scoreEventId,m.matchId,m.espnEventId,m.gamePk,m.canonicalEventId,m.eventId,m.id,m.gameCenterEventId]
      .find(v=>v!=null&&v!=='');
    return id!=null&&String(id)===String(c.eventId);
  }
  function isFinal(m){
    const flags=[m.completed,m.state?.completed,m.status?.type?.completed];
    if(flags.includes(false))return false;
    const text=[m.state?.description,m.state?.status,m.state?.report,m.status?.type?.name,m.status?.type?.description,m.status].join(' ');
    return !/postpon|cancel|suspend|abandon|scheduled|in progress|delayed|pregame|halftime|\b(?:pre|live|in)\b/i.test(text)&&
      (flags.includes(true)||/\b(final|completed|finished)\b/i.test(text));
  }
  function normalize(raw){
    if(!raw||!vidPattern.test(raw.youtubeId)||(raw.league!=='ALL'&&!leagues.has(raw.league))||
       !['day','week'].includes(raw.period)||!dayPattern.test(raw.date))return null;
    // A game package may also be a normal Green or Purple choice. Only
    // quarantine full programs that could run on into another matchup.
    if(raw.standalone!==true)knownShows.add(raw.youtubeId);
    if(knownShows.size>256)knownShows.delete(knownShows.values().next().value);
    const url='https://www.youtube.com/watch?v='+raw.youtubeId, chapters=[];
    for(let c of Array.isArray(raw.chapters)?raw.chapters:[]){
      if(!c||!c.eventId||!leagues.has(c.league)||(raw.league!=='ALL'&&c.league!==raw.league)||
        (c.youtubeId!=null&&c.youtubeId!==raw.youtubeId)||!dayPattern.test(c.date)||
        c.canonicalEventKey!==c.league+':'+c.eventId||!Number.isSafeInteger(c.startSeconds)||
        !Number.isSafeInteger(c.endSeconds)||c.startSeconds<0||c.endSeconds<=c.startSeconds||
        (raw.durationSeconds>0&&c.endSeconds>raw.durationSeconds))continue;
      const localUntil=window.SBB_CHAPTER_REVIEW?.until?.(raw,c);
      if((!playable(c)||c.narrationVerified!==true)&&Date.parse(localUntil)>Date.now()){
        c={...c,verifiedPlayable:true,verifiedUntil:localUntil,narrationVerified:true,localReview:true};
      }
      chapters.push(Object.freeze({...c,youtubeId:raw.youtubeId,url:url+'&t='+c.startSeconds+'s',
        verifiedPlayable:playable(c)&&c.narrationVerified===true}));
    }
    return Object.freeze({...raw,url,chapters:Object.freeze(chapters),verifiedPlayable:playable(raw)});
  }
  // A cold board also loads scores and the first video. Queueing time is
  // part of fetch's deadline. Allow one transient retry within a single budget.
  async function read(path,priority='high'){
    const deadline=Date.now()+22000;
    for(let attempt=0;attempt<2;attempt++){
      const remaining=deadline-Date.now();
      if(remaining<500)throw Error('Catalog timeout');
      try{
        let data;
        if(typeof apiJsonTimed==='function')data=await apiJsonTimed(path,remaining,{priority});
        else{
          const res=await fetch(path,{cache:'no-store',priority,signal:AbortSignal.timeout(remaining)});
          if(!res.ok)throw Object.assign(Error('Hosted programs unavailable'),{status:res.status});
          data=await res.json();
        }
        if(attempt||data?.ready!==false||!path.startsWith('/api/hosted-roundups')||
           !data.ok||data.episodes?.length||Date.now()+1800>=deadline)return data;
      }catch(error){
        const transient=error?.name==='TypeError'||[408,500,502,503,504].includes(error?.status);
        if(attempt||!transient||Date.now()+1800>=deadline)throw error;
      }
      await new Promise(resolve=>setTimeout(resolve,700));
    }
  }
  function list(date='',period='day',league='ALL',{refresh=false,background=false}={}){
    if((date&&!dayPattern.test(date))||!['day','week','game'].includes(period)||
      (league!=='ALL'&&!leagues.has(league))||(!date&&period==='game'))
      return Promise.reject(new Error('Invalid program filters'));
    const key=[period,date,league].join('/'), saved=cache.get(key);
    if(inFlight.has(key))return inFlight.get(key);
    if(!refresh&&saved&&saved.until>Date.now())return Promise.resolve(saved.payload);
    const seq=++serial;
    const promise=read('/api/hosted-roundups?'+new URLSearchParams({date,period,league}),background?'low':'high').then(data=>{
      if(data?.ok!==true||!Array.isArray(data.episodes))throw new Error('Invalid program response');
      const episodes=Object.freeze(data.episodes.map(normalize).filter(Boolean));
      const payload=Object.freeze({...data,episodes});
      cache.delete(key);
      const entry={seq,period,date,league,payload,until:Date.now()+(data.ready?age:3000)};
      cache.set(key,entry);
      if(data.ready)for(const review of activeReviews)review(entry);
      while(cache.size>24)cache.delete(cache.keys().next().value);
      return payload;
    }).finally(()=>inFlight.delete(key));
    inFlight.set(key,promise);
    return promise;
  }
  // Only a matching response can change a review. Recent shows are capped,
  // so an episode missing from that list is not evidence of revocation.
  function decision(entry,e,c){
    if(!entry.payload.ready||!['ALL',c?.league||e.league].includes(entry.league))return null;
    if(entry.period==='game'&&(!c||entry.date!==c.date))return null;
    const episode=entry.payload.episodes.find(x=>x.youtubeId===e.youtubeId&&x.league===e.league&&x.date===e.date&&x.period===e.period);
    if(!episode)return entry.period==='game'||entry.period===e.period&&entry.date===e.date?false:null;
    const current=c?episode.chapters.find(x=>x.canonicalEventKey===c.canonicalEventKey&&x.date===c.date&&
      x.startSeconds===c.startSeconds&&x.endSeconds===c.endSeconds):episode;
    return playable(current)&&(!c||current.narrationVerified===true&&stillReviewed(episode,current));
  }
  function latestDecision(e,c){
    let seq=-1,allowed=false;
    for(const entry of cache.values()){
      if(entry.until<=Date.now()||entry.seq<=seq)continue;
      const result=decision(entry,e,c);
      if(result!==null){seq=entry.seq;allowed=result;}
    }
    return {seq,allowed};
  }
  // Never trust a media object restored from a generic queue or stale DOM button.
  function isApproved(e,c=null){
    if(!e||!playable(c||e)||c&&(c.narrationVerified!==true||c.youtubeId!==e.youtubeId||
      (e.league!=='ALL'&&c.league!==e.league)||c.canonicalEventKey!==c.league+':'+c.eventId))return false;
    return latestDecision(e,c).allowed;
  }
  // Once admitted, an active chapter may outlast the two-minute menu cache.
  // Observe only newer responses. Never scan the catalog on player clock ticks.
  function trackReview(e,c){
    let {seq,allowed}=latestDecision(e,c);
    function update(entry){
      if(entry.seq<=seq||!allowed)return;
      const result=decision(entry,e,c);
      if(result!==null){seq=entry.seq;allowed=result;}
    }
    activeReviews.add(update);
    return {revoked:()=>!allowed,stop:()=>activeReviews.delete(update)};
  }
  function forGame(m){
    if(!m||!isFinal(m))return [];
    const day=hostedDate(m),result=[],seen=new Set();
    const row=cache.get('game/'+day+'/ALL');
    if(!row?.payload.ready||row.until<=Date.now())return result;
    for(const episode of row.payload.episodes)for(const chapter of episode.chapters){
      if(!matches(m,chapter)||!isApproved(episode,chapter)
        ||seen.has(episode.youtubeId))continue;
      result.push({episode,chapter});seen.add(episode.youtubeId);
    }
    return result;
  }
  async function matchFor(chapter){
    if(!chapter?.eventId||!dayPattern.test(chapter.date)||!leagues.has(chapter.league)||
       chapter.canonicalEventKey!==chapter.league+':'+chapter.eventId)return null;
    const find=rows=>(rows||[]).filter(m=>matches(m,chapter));
    const unique=rows=>rows.length===1&&isFinal(rows[0])?rows[0]:null;
    const current=typeof scoreMatchesForDate==='function'?find(scoreMatchesForDate(chapter.date)):[];
    if(current.length)return unique(current);
    const data=await read('/api/ribbon-snapshot?date='+chapter.date);
    if(!data?.ok||data.date!==chapter.date)return null;
    return unique(find((data.scoreRowsByLeague?.[chapter.league]||[]).map(m=>({
      ...m,__sbbLeague:leagueOf(m)||chapter.league,__sbbDate:m.__sbbDate||m.gameDate||
        (dayPattern.test(m.date)?m.date:chapter.date)}))));
  }
  function signature(payload){
    return (payload?.episodes||[]).flatMap(e=>e.chapters.filter(c=>c.verifiedPlayable)
      .map(c=>[e.youtubeId,c.canonicalEventKey,c.startSeconds,c.endSeconds].join(':'))).sort().join('|');
  }
  async function warm(day,refresh=false,background=false){
    if(!dayPattern.test(day))return;
    const before=signature(cache.get('game/'+day+'/ALL')?.payload);
    try{
      const payload=await list(day,'game','ALL',{refresh,background});
      if(before!==signature(payload)){
        if(typeof window.dispatchEvent==='function'&&typeof CustomEvent==='function')
          window.dispatchEvent(new CustomEvent('sbb:hosted-chapters',{detail:{day}}));
        if(typeof scoreBrowseDate!=='undefined'&&day===scoreBrowseDate&&
          typeof renderScoresFromMatchesCombined==='function')renderScoresFromMatchesCombined(false);
      }
    }catch(_){ /* Show the previously verified standard media if discovery is offline. */ }
  }
  window.SBB_HOSTED_CATALOG=Object.freeze({list,warm,forGame,matchFor,matches,isApproved,isProgram,isWholeProgram,unboundedGame,isFinal,stillReviewed,trackReview});
  function idleWarm(refresh=false){
    if(document.hidden||typeof scoreBrowseDate==='undefined')return;
    const days=new Set([scoreBrowseDate]);
    if(typeof localDateISO==='function'&&typeof scoreMatchesForDate==='function'){
      for(const date of [localDateISO(0),localDateISO(-1)]){
        if(!days.has(date)&&scoreMatchesForDate(date).some(isFinal))days.add(date);
      }
    }
    for(const date of days)warm(date,refresh===true,true);
  }
  window.addEventListener('load',()=>{setTimeout(idleWarm,3200);setInterval(()=>idleWarm(true),age-15000);},{once:true});
  document.addEventListener('visibilitychange',idleWarm);
})();
