'use strict';
// ESPN browsing, requested playback and TV fetch metadata. Each segment
// plays at the publisher URL. No video downloads, relays or substitutions.
(() => {
  const feeds=['football/nfl','basketball/nba','baseball/mlb','football/college-football'];
  const series=new Set(['First Take','Get Up!','Get Up','The Pat McAfee Show','NFL Live',
    'SportsCenter','SportsCenter with Scott Van Pelt','Baseball Tonight with Buster Olney',
    'Baseball Tonight','ESPN College Gameday','College GameDay','NBA Today','NFL Countdown',
    'Sunday NFL Countdown','Monday Night Countdown','Pardon the Interruption','The Hoop Collective',
    'Around the Horn','NFL Primetime','NBA Countdown','ESPN FC','NHL Power Play','First Draft']);
  let cache=null;
  const dayMs=86400000;
  function match(video,now=Date.now()){
    if(!video||video.source!=='espn'||!Number.isSafeInteger(video.id)||video.id<=0||
       video.syndicatable!==true||video.premium!==false||video.geoRestrictions||
       video.revoked||video.disabled||video.externalOnly||video.embedBlocked||
       video.deviceRestrictions?.type!=='whitelist'||!Array.isArray(video.deviceRestrictions.devices)||
       !video.deviceRestrictions.devices.includes('desktop')||!Array.isArray(video.categories)||
       typeof video.headline!=='string'||!video.headline.trim()||
       !Number.isSafeInteger(video.duration)||video.duration<15)return null;
    const source=video.categories.find(c=>c?.type==='series'&&series.has(c.description))?.description;
    const published=Date.parse(video.originalPublishDate);
    const start=Date.parse(video.timeRestrictions?.embargoDate);
    const until=Date.parse(video.timeRestrictions?.expirationDate);
    if(!source||!(start<=now&&now<until&&published<=now&&published>=now-45*dayMs))return null;
    const href=video.links?.source?.href;
    if(typeof href!=='string')return null;
    let url;
    try{url=new URL(href)}catch(_){return null}
    if(url.origin!=='https://espnmedia-cdn.akamaized.net'||url.username||url.password||
       !/^\/espn\/media\/[\w.\/-]+\.mp4$/i.test(url.pathname))return null;
    const league=video.categories.find(c=>c?.type==='league')?.league?.abbreviation;
    const id='espn:'+video.id;
    return {kind:'espn',espnId:video.id,source,title:video.headline.trim(),seconds:video.duration,
      description:typeof video.description==='string'?video.description.slice(0,1200):'',
      league:/^[A-Z0-9]{2,8}$/.test(league||'')?league:'ESPN',published,
      date:new Date(published).toISOString().slice(0,10),url:url.href,
      physical:id,clipId:'show:'+id,until,refreshAt:Math.min(now+5*60000,until)};
  }
  async function list(signal,refresh=false){
    signal.throwIfAborted();
    if(!refresh&&cache?.expires>Date.now())return cache.data;
    const limit=AbortSignal.any([signal,AbortSignal.timeout(11000)]);
    const results=await Promise.allSettled(feeds.map(async league=>{
      const request='https://now.core.api.espn.com/v1/sports/'+league+'/news?limit=50';
      const response=await fetch(request,{signal:limit,credentials:'omit',priority:'low',
        cache:refresh?'reload':'default',redirect:'error'});
      if(!response.ok)throw Error('ESPN feed unavailable');
      const data=await response.json();
      if(!Array.isArray(data?.headlines))throw Error('ESPN feed unavailable');
      return data.headlines.flatMap(row=>Array.isArray(row?.video)?row.video:[]);
    }));
    signal.throwIfAborted();
    const now=Date.now(),seen=new Map();
    for(const feed of results){
      for(const video of feed.value||[]){
        const item=match(video,now);
        if(item&&!seen.has(item.espnId))seen.set(item.espnId,item);
      }
    }
    const items=[...seen.values()].sort((a,b)=>b.published-a.published||b.espnId-a.espnId);
    const partial=results.some(r=>r.status==='rejected');
    const data={items,partial};
    if(items.length)cache={expires:Math.min(now+(partial?30000:180000),...items.map(i=>i.until)),data};
    else cache=null;
    return data;
  }
  window.PocketESPN=Object.freeze({list,match});
})();
