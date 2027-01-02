'use strict';
// Shows are discovered only when requested. Permission to load an official
// player, successful playback on this device and Gold review are independent.
(() => {
  const root=$('shows'),catalog=window.SBB_HOSTED_CATALOG;
  root.innerHTML=`
    <div id="show-kinds" role="group" aria-label="Programming">
      <button data-show-kind="studio">Studio</button>
      <button data-show-kind="commentary">Commentary</button>
      <button data-show-kind="top">Top plays</button>
    </div>
    <div id="show-browser">
      <div id="show-notice"><p role="status"></p><button hidden>Retry</button></div>
      <div id="show-list"></div>
    </div>`;
  const list=$('show-list'),status=root.querySelector('[role=status]');
  const retry=root.querySelector('#show-notice button'),filters=root.querySelectorAll('[data-show-kind]');
  const topCache=new Map(),decisions=new Map(),failed=new Map();
  let kind='studio',controller;
  const youtube=id=>typeof id==='string'&&/^[A-Za-z0-9_-]{11}$/.test(id);
  function identify(item){
    const url=item.url&&new URL(item.url);
    item.refreshAt=Date.now()+120000;
    item.physical=item.id||url.origin+url.pathname;
    item.clipId='show:'+item.physical+(item.clip?'@'+item.clip.startSeconds+'-'+item.clip.endSeconds:'');
    return item;
  }
  function permitted(value){
    const start=Date.parse(value?.checkedAt),end=Date.parse(value?.expiresAt),now=Date.now();
    return ['eligible','device'].includes(value?.status)&&start<=now&&now<end&&end-start<=86400000;
  }
  function allowed(item){
    if(failed.get(item.physical)>Date.now())return false;
    if(item.id&&decisions.has(item.id)&&!permitted(decisions.get(item.id)))return false;
    if(!item.episode)return item.until>Date.now();
    return permitted(item.episode.playback)&&(!item.clip||permitted(item.clip.playback));
  }
  function hosted(data,section){
    if(!data.ready&&!data.episodes.length)throw Error('Still indexing');
    const shows=[];
    for(const episode of data.episodes){
      const id=episode.youtubeId;
      if(!youtube(id))continue;
      decisions.set(id,episode.playback);
      if(episode.playback?.status==='revoked')continue;
      const base={episode,id,source:episode.program||episode.source,kind:section};
      if(section==='studio'){
        if(!episode.standalone)shows.push(identify({...base,title:episode.title||base.source,date:episode.date,
          league:episode.league,seconds:episode.durationSeconds}));
      }else for(const clip of episode.chapters){
        if(!clip.away||!clip.home||clip.playback?.status==='revoked')continue;
        const gold=clip.narrationVerified===true&&catalog.isApproved(episode,clip);
        if(episode.standalone&&!gold&&!clip.narrationHint)continue;
        shows.push(identify({...base,clip,gold,title:clip.away+' vs '+clip.home,league:clip.league,
          date:clip.date,seconds:clip.endSeconds-clip.startSeconds}));
      }
    }
    return shows;
  }
  async function collections(date,roundup,refresh,signal){
    const path=roundup?'/api/history/roundups?date='+date+'&league=ALL':'/api/programming/top-plays?date='+date;
    const cached=topCache.get(path);
    if(!refresh&&cached?.until>Date.now())return cached.items;
    const response=await fetch(path,{signal,priority:'low'});
    if(!response.ok)throw Error('Programs unavailable');
    const data=await response.json(),rows=roundup?data.playable:data.data;
    if(!data.ok||data.date!==date||!Array.isArray(rows))throw Error('Incomplete program list');
    const items=[],until=Date.now()+300000;
    for(const row of rows){
      if(row?.verifiedPlayable!==true||row.runtimeCatalogState==='FAILED'||row.externalOnly||row.hostedEpisode||
         row.hostedChapter||row.embedBlocked||row.revoked||row.disabled)continue;
      if(roundup){
        if(row.mediaScope!=='DAY_LEAGUE'||row.collectionPeriodKey!==date||
          !['TOP_PLAYS','BEST_GOALS','BEST_SAVES','DAILY_RECAP'].includes(row.collectionKind))continue;
      }else if(row.topPlaysDate!==date)continue;
      const id=row.youtubeId,url=id?'':directURL(row.mediaUrl);
      if(!youtube(id)&&!url)continue;
      const collection=roundup?row.collectionKind:'TOP_PLAYS';
      items.push(identify({id,url,date,roundup,collection,kind:collection==='DAILY_RECAP'?'daily':'top',
        until:row.verifiedUntil?Math.min(until,Date.parse(row.verifiedUntil)):until,
        title:row.title||'Top plays',league:row.competitionId||row.league,
        source:row.sourceLabel||row.source,seconds:row.durationSeconds||row.duration}));
    }
    if(!signal.aborted){
      topCache.set(path,{items,until});
      if(topCache.size>8)topCache.delete(topCache.keys().next().value);
    }
    return items;
  }
  // Re-read a bounded catalog on long queues. The shared cache coalesces
  // requests and expires after two minutes. Never grant access on a failed read.
  async function candidates(item,signal,refresh=false){
    let items;
    if(item.episode){
      const date=item.clip?item.date:item.episode.period==='day'?item.date:'';
      const period=item.clip?'game':item.episode.period;
      const data=await catalog.list(date,period,'ALL',{refresh});
      signal.throwIfAborted();
      items=hosted(data,item.kind).filter(other=>other.date===item.date&&other.league===item.league&&
        (item.clip?other.clip.canonicalEventKey===item.clip.canonicalEventKey:
          other.episode.period===period&&(other.id===item.id||
            item.episode.program&&other.episode.program===item.episode.program)));
    }else{
      const sources=await Promise.allSettled([true,false].map(t=>collections(item.date,t,refresh,signal)));
      signal.throwIfAborted();
      items=sources.flatMap(r=>r.value||[]).filter(other=>other.collection===item.collection&&
        other.league===item.league&&(other.physical===item.physical||item.league&&item.league!=='ALL'));
    }
    const same=items.find(other=>other.clipId===item.clipId);
    const alternatives=items.filter(other=>other.physical!==item.physical&&allowed(other)&&!watched(other));
    return {same,alternatives};
  }
  async function substitute(item,signal){
    if(item.clip){
      const slate=rowsDate===item.date&&rows.length?rows:await fetchSlate(item.date,signal);
      const g=slate.find(g=>g.url&&g.date===item.date&&g.league===item.league&&g.key===item.clip.canonicalEventKey);
      if(g)return {label:'Play game recap instead',play:()=>{
        games=slate.filter(x=>x.url&&x.league===g.league);
        selectedByUser=true;
        queueLeague=g.league;
        select(games.indexOf(g));
      }};
    }else if(item.kind==='studio'&&item.league!=='ALL'&&item.episode.period==='day'){
      const items=await collections(item.date,true,false,signal);
      const recap=items.find(x=>x.kind==='daily'&&x.league===item.league&&x.physical!==item.physical&&allowed(x));
      if(recap)return {label:'Play '+item.league+' roundup instead',play:()=>PocketStage.start([recap],0)};
    }
  }
  function row(item,items){
    const action=make('button','');
    action.className='show-play';
    const info=make('span',''),label=make('small','');
    const metadata=[item.league!=='ALL'&&item.league,item.source!==item.title&&item.source,pretty(item.date),
      item.seconds>0&&duration(item.seconds),watched(item)&&'Watched',!allowed(item)&&'Check alternatives'].filter(Boolean);
    label.textContent=metadata.join(' · ');
    if(item.gold)label.prepend(make('b','Gold · '));
    info.append(label,make('strong',item.title));
    action.innerHTML=icon(playMark);
    action.onclick=()=>PocketStage.start(items.slice(),items.indexOf(item));
    action.setAttribute('aria-label','Play '+item.title+', '+label.textContent);
    action.prepend(info);
    return action;
  }
  async function load(refresh=false){
    controller?.abort();
    controller=new AbortController();
    const request=controller,section=kind;
    for(const button of filters)button.setAttribute('aria-pressed',String(kind===button.dataset.showKind));
    list.replaceChildren();
    $('show-browser').scrollTop=0;
    status.textContent='Loading shows…';retry.hidden=true;
    const tasks=section==='top'
      ? [day(),day(-1)].flatMap(date=>[true,false].map(type=>collections(date,type,refresh,request.signal)))
      : ['day','week'].map(async period=>hosted(await catalog.list('',period,'ALL',{refresh}),section));
    const timer=section==='top'?setTimeout(()=>request.abort(),14000):null;
    const seen=new Map(),items=[];
    const results=await Promise.allSettled(tasks.map(async task=>{
      const incoming=await task;
      if(request!==controller)return;
      for(const item of incoming){
        if(item.kind!==section)continue;
        // A provider can list the same physical clip on adjacent dates.
        // Use the newer date regardless of network response order.
        if(seen.has(item.clipId)){
          const previous=items.findIndex(x=>x.clipId===item.clipId);
          if(items[previous].date>=item.date)continue;
          items.splice(previous,1);
          seen.get(item.clipId).remove();
        }
        seen.set(item.clipId,row(item,items));
        items.push(item);
      }
      items.sort((a,b)=>Number(allowed(b))-Number(allowed(a))||b.date.localeCompare(a.date)||
        Number(!!b.gold)-Number(!!a.gold));
      let next=null;
      for(const item of items.slice().reverse()){
        const entry=seen.get(item.clipId);
        if(!entry.isConnected)list.insertBefore(entry,next);
        next=entry;
      }
    }));
    clearTimeout(timer);
    if(request!==controller)return;
    const partial=results.some(r=>r.status==='rejected');
    const names={studio:'studio shows',commentary:'commentary segments',top:'top plays'};
    status.textContent=!seen.size
      ? partial?'Could not load shows.':'No recent '+names[kind]+' available.'
      : partial?'Some shows could not load.':kind==='top'?'Today and yesterday':'Recent '+names[kind];
    retry.hidden=!!seen.size&&!partial;
  }
  filters.forEach(button=>button.onclick=()=>{
    if(kind!==button.dataset.showKind){kind=button.dataset.showKind;load()}
  });
  retry.onclick=()=>load(true);
  window.PocketShows=Object.freeze({
    open:()=>load(),close(){controller?.abort();controller=null},
    allowed,candidates,substitute,
    rememberFailure(item,code){
      if([100,101,150].includes(code))failed.set(item.physical,Date.now()+900000);
    },
    forgetFailure(item){failed.delete(item.physical)}
  });
})();
