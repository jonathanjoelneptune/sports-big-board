'use strict';
// Shows have their own playback surface. A full broadcast, chapter or
// collection never acquires the score or queue position of a game.
(() => {
  const root=document.getElementById('shows');
  const catalog=window.SBB_HOSTED_CATALOG;
  root.innerHTML=`
    <div id="show-kinds" role="group" aria-label="Programming">
      <button data-show-kind="studio">Studio</button>
      <button data-show-kind="commentary">Commentary</button>
      <button data-show-kind="top">Top plays</button>
    </div>
    <div id="show-browser">
      <div id="show-notice"><p role="status"></p><button hidden>Retry</button></div>
      <div id="show-list"></div>
      <a href="../../index.html#commentary" target="_blank" rel="noopener">Browse all commentary</a>
    </div>
    <div id="show-screen" hidden></div>`;
  const browser=root.querySelector('#show-browser'), screen=root.querySelector('#show-screen');
  const list=root.querySelector('#show-list'), status=root.querySelector('[role=status]');
  const retry=root.querySelector('#show-notice button'), filters=root.querySelectorAll('[data-show-kind]');
  const topCache=new Map();
  const externalIcon=()=>document.querySelector('#link svg').cloneNode(true);
  browser.querySelector('a').append(externalIcon());
  let kind='studio',controller;
  const youtube=id=>typeof id==='string'&&/^[A-Za-z0-9_-]{11}$/.test(id);
  const external=item=>'https://www.youtube.com/watch?v='+item.id+(item.clip?'&t='+item.clip.startSeconds+'s':'');
  function youtubeLink(item){
    const link=make('a','Open on YouTube');
    link.append(externalIcon());
    link.href=external(item);
    link.target='_blank';link.rel='noopener noreferrer';
    link.onclick=()=>{
      window.pauseForShow();
      if(screen.contains(link))screen.querySelector('iframe')?.remove();
    };
    return link;
  }
  function hosted(data,section){
    if(!data.ready&&!data.episodes.length)throw Error('Still indexing');
    const shows=[];
    for(const episode of data.episodes){
      if(!youtube(episode.youtubeId))continue;
      const base={episode,id:episode.youtubeId,source:episode.program||episode.source};
      if(section==='studio'){
        if(!episode.standalone)shows.push({...base,title:episode.title||base.source,date:episode.date,
          league:episode.league,seconds:episode.durationSeconds});
      }else for(const clip of episode.chapters){
        if(!clip.away||!clip.home||episode.standalone&&!catalog.isApproved(episode,clip))continue;
        shows.push({...base,clip,title:clip.away+' vs '+clip.home,league:clip.league,
          date:clip.date,seconds:clip.endSeconds-clip.startSeconds});
      }
    }
    return shows;
  }
  // Only open the daily Top Plays feed on demand. Avoid forced discovery
  // and never treat a game clip or a mismatched date as a roundup.
  async function topPlays(date,roundup,refresh,signal){
    const path=roundup?'/api/history/roundups?date='+date+'&league=ALL':'/api/programming/top-plays?date='+date;
    const cached=topCache.get(path);
    if(!refresh&&cached?.until>Date.now())return cached.items;
    const response=await fetch(path,{signal,priority:'low'});
    if(!response.ok)throw Error('Programs unavailable');
    const data=await response.json(), rows=roundup?data.playable:data.data;
    if(!data.ok||data.date!==date||!Array.isArray(rows))throw Error('Incomplete program list');
    const items=[];
    for(const row of rows){
      if(row?.verifiedPlayable!==true||row.externalOnly||row.hostedEpisode||row.hostedChapter)continue;
      if(roundup){
        if(row.mediaScope!=='DAY_LEAGUE'||row.collectionPeriodKey!==date||
          !['TOP_PLAYS','BEST_GOALS','BEST_SAVES'].includes(row.collectionKind))continue;
      }else if(row.topPlaysDate!==date)continue;
      const id=row.youtubeId,url=id?'':directURL(row.mediaUrl);
      if(!youtube(id)&&!url)continue;
      items.push({id,url,date,title:row.title||'Top plays',league:row.competitionId||row.league,
        source:row.sourceLabel||row.source,seconds:row.durationSeconds||row.duration});
    }
    if(!signal.aborted){
      topCache.set(path,{items,until:Date.now()+300000});
      if(topCache.size>8)topCache.delete(topCache.keys().next().value);
    }
    return items;
  }
  function approved(item){
    if(!item.episode)return true;
    return (!item.clip||item.clip.narrationVerified===true)&&catalog.isApproved(item.episode,item.clip);
  }
  function stop(){
    const video=screen.querySelector('video');
    if(video){video.pause();video.removeAttribute('src');video.load()}
    screen.replaceChildren();
    screen.hidden=true;browser.hidden=false;
  }
  function watch(item,trigger){
    // The hosted catalog expires while the drawer is open. A stale button
    // must never start an unapproved episode or lose its segment bounds.
    if(!approved(item)){load(true);return}
    window.pauseForShow();
    const back=make('button','‹ Back to shows');
    back.id='show-back';
    back.onclick=()=>{stop();trigger.focus({preventScroll:true})};
    const heading=make('h3',item.title);
    screen.replaceChildren(back,heading);
    browser.hidden=true;screen.hidden=false;
    back.focus({preventScroll:true});
    if(item.id){
      const frame=document.createElement('iframe');
      const query=new URLSearchParams({autoplay:1,playsinline:1,rel:0});
      if(item.clip){
        query.set('start',item.clip.startSeconds);
        query.set('end',item.clip.endSeconds);
      }
      frame.title=item.title;
      frame.allow='autoplay; encrypted-media; fullscreen; picture-in-picture';
      frame.referrerPolicy='strict-origin-when-cross-origin';
      frame.src='https://www.youtube.com/embed/'+item.id+'?'+query;
      screen.append(frame,youtubeLink(item));
    }else{
      const video=document.createElement('video');
      video.controls=true;video.playsInline=true;video.volume=v.volume;video.muted=v.muted;
      video.setAttribute('aria-label',item.title);
      const message=make('p','');
      message.setAttribute('role','status');
      const again=make('button','Retry');
      again.hidden=true;again.onclick=()=>{stop();watch(item,trigger)};
      video.onerror=()=>{message.textContent='Video unavailable.';again.hidden=false};
      screen.append(video,message,again);
      video.src=item.url;
      video.play().catch(()=>{if(!video.error)message.textContent='Press Play to start.'});
    }
  }
  function row(item,playable){
    const action=playable?make('button',''):youtubeLink(item);
    action.className=playable?'show-play':'show-external';
    const info=make('span',''), label=make('small','');
    const metadata=[item.league!=='ALL'&&item.league,item.source!==item.title&&item.source,pretty(item.date),
      item.seconds>0&&duration(item.seconds)].filter(Boolean);
    label.textContent=metadata.join(' · ');
    if(item.clip&&playable)label.prepend(make('b','Gold · '));
    info.append(label,make('strong',item.title));
    if(playable){
      action.innerHTML=icon(playMark);
      action.onclick=()=>watch(item,action);
      action.setAttribute('aria-label','Play '+item.title+', '+label.textContent);
    }
    action.prepend(info);
    return action;
  }
  async function load(refresh=false){
    stop();
    controller?.abort();
    controller=new AbortController();
    const request=controller;
    const section=kind;
    for(const button of filters)button.setAttribute('aria-pressed',String(kind===button.dataset.showKind));
    list.replaceChildren();
    browser.scrollTop=0;
    status.textContent='Loading shows…';retry.hidden=true;
    const tasks=section==='top'
      ? [day(),day(-1)].flatMap(date=>[true,false].map(type=>topPlays(date,type,refresh,request.signal)))
      : ['day','week'].map(async period=>hosted(await catalog.list('',period,'ALL',{refresh}),section));
    const timer=section==='top'?setTimeout(()=>request.abort(),14000):null;
    // Show each source as it lands. Keep existing row nodes and keyboard
    // focus intact while the other source catches up or times out.
    const seen=new Map();
    const results=await Promise.allSettled(tasks.map(async task=>{
      const items=await task;
      if(request!==controller)return;
      for(const item of items){
        const key=(item.id||item.url)+(item.clip?'@'+item.clip.startSeconds:'');
        if(seen.has(key))continue;
        const playable=approved(item),entry=row(item,playable);
        entry.dataset.rank=Number(playable)+item.date;
        seen.set(key,entry);
      }
      const sorted=Array.from(seen.values()).sort((a,b)=>b.dataset.rank.localeCompare(a.dataset.rank));
      let next=null;
      for(const entry of sorted.reverse()){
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
    if(kind===button.dataset.showKind){stop();return}
    kind=button.dataset.showKind;
    load();
  });
  retry.onclick=()=>load(true);
  browser.querySelector('a').onclick=()=>window.pauseForShow();
  window.PocketShows=Object.freeze({
    open:()=>load(),close(){controller?.abort();controller=null;stop()}
  });
})();
