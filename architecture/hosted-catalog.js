/* One bounded, read-only view of episode and chapter reviews. Dates refer to games,
   never the browser's conversion of the publisher's upload timestamp. */
(()=>{
  'use strict';
  const cache=new Map(), inFlight=new Map();
  const knownShows=new Set();
  const isProgram=id=>knownShows.has(id);
  const dayPattern=/^\d{4}-\d{2}-\d{2}$/, vidPattern=/^[A-Za-z0-9_-]{11}$/;
  const age=120000;
  let serial=0;
  const hostedDate=m=>String(m?.scheduledGameDate||m?.__sbbDate||m?.gameDate||m?.date||'').slice(0,10);
  const leagueOf=m=>String(m?.competitionId||m?.__sbbLeague||m?.league||'').toUpperCase();
  const playable=row=>row?.verifiedPlayable===true&&Date.parse(row.verifiedUntil)>Date.now();
  function identity(m,key){
    const lg=leagueOf(m);
    if(!['NBA','NFL'].includes(lg)||!key.startsWith(lg+':'))return false;
    if(m.canonicalEventKey)return m.canonicalEventKey===key;
    return [m.espnEventId,m.eventId,m.scoreEventId,m.matchId,m.id,m.gameCenterEventId]
      .some(id=>id!=null&&lg+':'+id===key);
  }
  function isFinal(m){
    const flags=[m.completed,m.state?.completed,m.status?.type?.completed];
    if(flags.includes(false))return false;
    const text=[m.state?.description,m.state?.status,m.state?.report,m.status?.type?.name,m.status?.type?.description,m.status].join(' ');
    return !/postpon|cancel|suspend|abandon|scheduled|in progress|delayed|pregame|halftime|\b(?:pre|live|in)\b/i.test(text)&&
      (flags.includes(true)||/\b(final|completed|finished)\b/i.test(text));
  }
  function normalize(raw){
    if(!raw||!vidPattern.test(raw.youtubeId)||!['NBA','NFL'].includes(raw.league)||
       !['day','week'].includes(raw.period)||!dayPattern.test(raw.date))return null;
    knownShows.add(raw.youtubeId);
    if(knownShows.size>256)knownShows.delete(knownShows.values().next().value);
    const url='https://www.youtube.com/watch?v='+raw.youtubeId, chapters=[];
    for(const c of Array.isArray(raw.chapters)?raw.chapters:[]){
      if(!c||!c.eventId||c.league!==raw.league||!dayPattern.test(c.date)||
        c.canonicalEventKey!==c.league+':'+c.eventId||!Number.isInteger(c.startSeconds)||
        !Number.isInteger(c.endSeconds)||c.startSeconds<0||c.endSeconds<=c.startSeconds)continue;
      chapters.push(Object.freeze({...c,url:url+'&t='+c.startSeconds+'s',
        verifiedPlayable:playable(c)&&c.narrationVerified===true}));
    }
    return Object.freeze({...raw,url,chapters:Object.freeze(chapters),verifiedPlayable:playable(raw)});
  }
  async function read(path){
    if(typeof apiJsonTimed==='function')return await apiJsonTimed(path,9000);
    const res=await fetch(path,{cache:'no-store',signal:AbortSignal.timeout(9000)});
    if(!res.ok)throw new Error('Hosted programs unavailable');
    return res.json();
  }
  function list(date='',period='day',league='ALL',{refresh=false}={}){
    if((date&&!dayPattern.test(date))||!['day','week','game'].includes(period)||
      !['ALL','NBA','NFL'].includes(league)||(!date&&period==='game'))
      return Promise.reject(new Error('Invalid program filters'));
    const key=[period,date,league].join('/'), saved=cache.get(key);
    if(inFlight.has(key))return inFlight.get(key);
    if(!refresh&&saved&&saved.until>Date.now())return Promise.resolve(saved.payload);
    const seq=++serial;
    const promise=read('/api/hosted-roundups?'+new URLSearchParams({date,period,league})).then(data=>{
      if(data?.ok!==true||!Array.isArray(data.episodes))throw new Error('Invalid program response');
      const episodes=Object.freeze(data.episodes.map(normalize).filter(Boolean));
      const payload=Object.freeze({...data,episodes});
      cache.delete(key);
      cache.set(key,{seq,period,date,league,payload,until:Date.now()+(data.ready?age:3000)});
      while(cache.size>24)cache.delete(cache.keys().next().value);
      return payload;
    }).finally(()=>inFlight.delete(key));
    inFlight.set(key,promise);
    return promise;
  }
  // Resolve against the newest matching response. Never trust a media object
  // restored from a generic queue, localStorage or a stale DOM button.
  function isApproved(e,c=null){
    if(!e||!playable(c||e)||c&&(c.narrationVerified!==true||c.league!==e.league))return false;
    let best=-1, allowed=false;
    for(const entry of cache.values()){
      if(entry.until<=Date.now()||entry.seq<=best||!entry.payload.ready||
          !['ALL',e.league].includes(entry.league))continue;
      if(entry.period==='game'&&(!c||entry.date!==c.date))continue;
      const episode=entry.payload.episodes.find(x=>x.youtubeId===e.youtubeId&&x.league===e.league&&x.date===e.date);
      if(!episode){
        if(entry.period==='game'||entry.period===e.period&&entry.date===e.date){best=entry.seq; allowed=false;}
        continue;
      }
      best=entry.seq;
      const current=c?episode.chapters.find(x=>x.canonicalEventKey===c.canonicalEventKey&&x.date===c.date&&
        x.startSeconds===c.startSeconds&&x.endSeconds===c.endSeconds):episode;
      allowed=playable(current)&&(!c||current.narrationVerified===true);
    }
    return allowed;
  }
  function forGame(m){
    if(!m||!isFinal(m))return [];
    const day=hostedDate(m),result=[],seen=new Set();
    const row=cache.get('game/'+day+'/ALL');
    if(!row||row.until<=Date.now())return result;
    for(const episode of row.payload.episodes)for(const chapter of episode.chapters){
      if(day!==chapter.date||!identity(m,chapter.canonicalEventKey)||!isApproved(episode,chapter)
        ||seen.has(episode.youtubeId))continue;
      result.push({episode,chapter});seen.add(episode.youtubeId);
    }
    return result;
  }
  async function matchFor(chapter){
    if(!chapter||!dayPattern.test(chapter.date)||!['NBA','NFL'].includes(chapter.league)||
       chapter.canonicalEventKey!==chapter.league+':'+chapter.eventId)return null;
    function find(rows){
      const candidates=(rows||[]).filter(m=>identity(m,chapter.canonicalEventKey)&&
        hostedDate(m)===chapter.date&&isFinal(m));
      return candidates.length===1?candidates[0]:null;
    }
    const current=typeof scoreMatchesForDate==='function'?find(scoreMatchesForDate(chapter.date)):null;
    if(current)return current;
    const data=await read('/api/ribbon-snapshot?date='+chapter.date);
    if(!data?.ok||data.date!==chapter.date)return null;
    return find((data.scoreRowsByLeague?.[chapter.league]||[]).map(m=>({...m,
      __sbbLeague:chapter.league,__sbbDate:chapter.date})));
  }
  function signature(payload){
    return (payload?.episodes||[]).flatMap(e=>e.chapters.filter(c=>c.verifiedPlayable)
      .map(c=>[e.youtubeId,c.canonicalEventKey,c.startSeconds,c.endSeconds].join(':'))).sort().join('|');
  }
  async function warm(day,refresh=false){
    if(!dayPattern.test(day))return;
    const before=signature(cache.get('game/'+day+'/ALL')?.payload);
    try{
      const payload=await list(day,'game','ALL',{refresh});
      if(before!==signature(payload)&&typeof scoreBrowseDate!=='undefined'&&day===scoreBrowseDate&&
        typeof renderScoresFromMatchesCombined==='function')renderScoresFromMatchesCombined(false);
    }catch(_){ /* Show the previously verified standard media if discovery is offline. */ }
  }
  window.SBB_HOSTED_CATALOG=Object.freeze({list,warm,forGame,matchFor,isApproved,isProgram,isFinal});
  function idleWarm(refresh=false){
    if(!document.hidden&&typeof scoreBrowseDate!=='undefined')warm(scoreBrowseDate,refresh===true);
  }
  window.addEventListener('load',()=>{setTimeout(idleWarm,3200);setInterval(()=>idleWarm(true),age-15000);},{once:true});
  document.addEventListener('visibilitychange',idleWarm);
})();
