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
  const sourceId=e=>e?.provider==='MLB'?e.mediaId:e?.youtubeId;
  const nativeProgram=e=>{
    if(!e||e.provider!=='MLB'||e.youtubeId||e.league!=='MLB'||e.period!=='day'||e.channelId!=='MLB'||
       e.program!=='MLB FastCast'||e.source!=='MLB.com'||e.standalone!==false||e.silver!==true||
       !Number.isSafeInteger(e.durationSeconds)||e.durationSeconds<60||e.durationSeconds>1200||
       !/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(e.mediaId)||
       !/^https:\/\/www\.mlb\.com\/video\/fastcast-[a-z]+-s-(?:news|best)-in-(?:10|15)-minutes(?:-x\d{4})?$/.test(e.url))return false;
    const path=/^https:\/\/mlb-cuts-diamond\.mlb\.com\/FORGE\/(20\d\d)\/(\1-\d\d)\/(\d\d)\/[a-f0-9]{8}(?:-[a-f0-9]{8}){2}-csvm-diamondgcp-asset_\d{3,4}x\d{3,4}_\d{2}_\d{3,5}K\.mp4$/.exec(e.mediaUrl);
    return !!path&&path[2]+'-'+path[3]===e.date;
  };
  function programUrl(raw){
    if(typeof raw!=='string'||!raw)return false;
    if(/^(?:https?:\/\/[^/]+)?\/api\/media\?/.test(raw))
      raw=new URLSearchParams(raw.slice(raw.indexOf('?')+1)).get('url')||'';
    return knownShows.has(raw.split(/[?#]/,1)[0]);
  }
  const knownProgram=item=>!!item&&(isProgram(item.youtubeId)||isProgram(item.mediaId)||isProgram(item.id)||
    programUrl(item.mediaUrl)||programUrl(item.url)||programUrl(item.sourceUrl));
  const isWholeProgram=item=>!!item&&!item.hostedChapter&&
    (!!item.hostedEpisode||knownProgram(item)||collection(item));
  const unboundedGame=item=>knownProgram(item)&&!item.hostedChapter&&!item.hostedEpisode&&!collection(item);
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
    const native=raw?.provider==='MLB';
    if(!raw||(native?!nativeProgram(raw):(!vidPattern.test(raw.youtubeId)||raw.mediaId||raw.mediaUrl))||(raw.league!=='ALL'&&!leagues.has(raw.league))||
       !['day','week'].includes(raw.period)||!dayPattern.test(raw.date))return null;
    // A game package may also be a normal Green or Purple choice. Only
    // quarantine full programs that could run on into another matchup.
    if(raw.standalone!==true)knownShows.add(sourceId(raw));
    if(native)knownShows.add(raw.mediaUrl);
    while(knownShows.size>256)knownShows.delete(knownShows.values().next().value);
    const url=native?raw.url:'https://www.youtube.com/watch?v='+raw.youtubeId, chapters=[];
    for(let c of Array.isArray(raw.chapters)?raw.chapters:[]){
      if(!c||!c.eventId||(native?(c.provider!=='MLB'||c.mediaId!==raw.mediaId||c.channelId!==raw.channelId||
        c.date!==raw.date||c.destination!=='MLB'||c.url!==url||c.youtubeId||c.mediaUrl||!raw.url.includes('-s-best-')):
        (c.provider==='MLB'||c.mediaId||c.mediaUrl))||!leagues.has(c.league)||(raw.league!=='ALL'&&c.league!==raw.league)||
        (c.youtubeId!=null&&c.youtubeId!==raw.youtubeId)||!dayPattern.test(c.date)||
        c.canonicalEventKey!==c.league+':'+c.eventId||!Number.isSafeInteger(c.startSeconds)||
        !Number.isSafeInteger(c.endSeconds)||c.startSeconds<0||c.endSeconds<=c.startSeconds||
        (raw.durationSeconds>0&&c.endSeconds>raw.durationSeconds))continue;
      const localUntil=window.SBB_CHAPTER_REVIEW?.until?.(raw,c);
      if((!playable(c)||c.narrationVerified!==true)&&Date.parse(localUntil)>Date.now()){
        c={...c,verifiedPlayable:true,verifiedUntil:localUntil,narrationVerified:true,localReview:true};
      }
      const identity=native?{url}:{youtubeId:raw.youtubeId,url:url+'&t='+c.startSeconds+'s'};
      chapters.push(Object.freeze({...c,...identity,
        verifiedPlayable:playable(c)&&c.narrationVerified===true}));
    }
    // Accept a fresh publisher seek check for the whole Silver show only.
    // Preserve the independent review state of every chapter.
    const check=raw.playback;
    const direct=native&&raw.rangeVerified===true&&check?.status==='eligible'&&
      check.reason==='publisher_range_verified'&&Date.parse(check.checkedAt)<=Date.now()&&Date.parse(check.expiresAt)>Date.now();
    const permitted=direct?{...raw,verifiedPlayable:true,verifiedUntil:check.expiresAt}:raw;
    return Object.freeze({...permitted,url,chapters:Object.freeze(chapters),verifiedPlayable:playable(permitted)});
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
  function decision(entry,e,c,preview=false){
    if(!entry.payload.ready||!['ALL',c?.league||e.league].includes(entry.league))return null;
    if(entry.period==='game'&&(!c||entry.date!==c.date))return null;
    const episode=entry.payload.episodes.find(x=>sourceId(x)===sourceId(e)&&x.league===e.league&&x.date===e.date&&x.period===e.period);
    if(!episode)return entry.period==='game'||entry.period===e.period&&entry.date===e.date?false:null;
    if(episode.channelId!==e.channelId||episode.durationSeconds!==e.durationSeconds||
       episode.mediaUrl!==e.mediaUrl||episode.provider!==e.provider||
       (episode.provider==='MLB'&&(!nativeProgram(e)||episode.url!==e.url||
        (c&&(c.channelId!==e.channelId||c.date!==e.date||c.url!==e.url||c.youtubeId||c.mediaUrl)))))return false;
    if(c&&(sourceId(c)!==sourceId(e)||c.league!==(e.league==='ALL'?c.league:e.league)||
       c.canonicalEventKey!==c.league+':'+c.eventId))return false;
    const current=c?episode.chapters.find(x=>x.canonicalEventKey===c.canonicalEventKey&&x.date===c.date&&
      x.startSeconds===c.startSeconds&&x.endSeconds===c.endSeconds):episode;
    if(preview)return !!c&&current?.channelId===c.channelId&&
      Date.parse(current?.reviewUntil)>Date.now()&&Date.parse(c.reviewUntil)>Date.now();
    return playable(current)&&(!c||current.narrationVerified===true&&stillReviewed(episode,current));
  }
  function latestDecision(e,c,preview=false){
    let seq=-1,allowed=false;
    for(const entry of cache.values()){
      if(entry.until<=Date.now()||entry.seq<=seq)continue;
      const result=decision(entry,e,c,preview);
      if(result!==null){seq=entry.seq;allowed=result;}
    }
    return {seq,allowed};
  }
  // Never trust a media object restored from a generic queue or stale DOM button.
  function isApproved(e,c=null){
    if(!e||!playable(c||e)||c&&(c.narrationVerified!==true||sourceId(c)!==sourceId(e)||
      (e.league!=='ALL'&&c.league!==e.league)||c.canonicalEventKey!==c.league+':'+c.eventId))return false;
    return latestDecision(e,c).allowed;
  }
  // Once admitted, an active chapter may outlast the two-minute menu cache.
  // Observe only newer responses. Never scan the catalog on player clock ticks.
  function trackReview(e,c,preview=false){
    let {seq,allowed}=latestDecision(e,c,preview);
    function update(entry){
      if(entry.seq<=seq||!allowed)return;
      const result=decision(entry,e,c,preview);
      if(result!==null){seq=entry.seq;allowed=result;}
    }
    activeReviews.add(update);
    return {revoked:()=>!allowed||(preview&&!(Date.parse(c?.reviewUntil)>Date.now())),stop:()=>activeReviews.delete(update)};
  }
  function forGame(m){
    if(!m||!isFinal(m))return [];
    const day=hostedDate(m),result=[],seen=new Set();
    const row=cache.get('game/'+day+'/ALL');
    if(!row?.payload.ready||row.until<=Date.now())return result;
    for(const episode of row.payload.episodes)for(const chapter of episode.chapters){
      if(!matches(m,chapter)||!isApproved(episode,chapter)
        ||seen.has(sourceId(episode)))continue;
      result.push({episode,chapter});seen.add(sourceId(episode));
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
      .map(c=>[sourceId(e),c.canonicalEventKey,c.startSeconds,c.endSeconds].join(':'))).sort().join('|');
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
  window.SBB_HOSTED_CATALOG=Object.freeze({nativeProgram,list,warm,forGame,matchFor,matches,isApproved,isProgram,isWholeProgram,unboundedGame,isFinal,stillReviewed,trackReview,
    trackPreview:(e,c)=>trackReview(e,c,true)});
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
