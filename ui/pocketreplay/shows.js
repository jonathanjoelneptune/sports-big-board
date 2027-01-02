'use strict';
// Scores request only their day's NBA chapters. Permission to load an official
// player, successful playback on this device and Gold review are independent.
(() => {
  const root=$('shows'),catalog=window.SBB_HOSTED_CATALOG;
  root.innerHTML=`
    <div id="show-kinds" role="group" aria-label="Programming">
      <button data-show-kind="studio">Studio</button>
      <button data-show-kind="nightly">NBA Nightly</button>
      <button data-show-kind="espn" hidden>ESPN</button>
      <button data-show-kind="commentary">Commentary</button>
      <button data-show-kind="top">Top plays</button>
    </div>
    <div id="show-browser">
      <div id="show-notice"><p role="status"></p><button id="reloadShows" hidden>Retry</button>
        <button id="windowMode" aria-pressed="false" title="Open the official YouTube page in a separate window for this session">Show window</button></div>
      <div id="show-list"></div>
    </div>`;
  const list=$('show-list'),status=root.querySelector('[role=status]');
  const retry=$('reloadShows'),mode=$('windowMode'),filters=root.querySelectorAll('[data-show-kind]');
  const desktop=window.PocketDesktop,method=make('select','');
  const defaultMethod=()=>{
    const choice=preference('showMethod','auto');
    return ['watch','embed','auto'].includes(choice)?choice:'auto';
  };
  if(desktop){
    root.querySelector('[data-show-kind="espn"]').hidden=false;
    mode.hidden=true;
    method.id='desktopMethod';
    method.setAttribute('aria-label','Show playback');
    for(const [value,label] of [['auto','Auto'],['embed','In-app player'],['watch','Watch page'],['direct','Direct video']]){
      method.add(new Option(label,value));
    }
    mode.after(method);
    method.value=defaultMethod();
    method.onchange=()=>{
      if(method.value!=='direct')save('showMethod',method.value);
      load();
    };
  }
  const topCache=new Map(),decisions=new Map(),failed=new Map(),removed=new Map();
  let kind='studio',controller;
  // Only a deliberate row click opens a first-party watch window. Never
  // spawn a window from an auto-advance, an API callback or a timer.
  const denied=item=>item.episode?.playback?.status==='blocked'||failed.get(item.id)>Date.now();
  const usesWindow=item=>!!item.id&&(desktop?method.value==='watch'||method.value==='auto'&&denied(item):
    mode.getAttribute('aria-pressed')==='true'||kind!=='nightly'&&denied(item));
  const windowLabel=desktop?'Watch page':'YouTube window';
  mode.onclick=()=>{
    mode.setAttribute('aria-pressed',String(mode.getAttribute('aria-pressed')!=='true'));
    load();
  };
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
    if(failed.get(item.physical)>Date.now()||removed.get(item.physical)>Date.now())return false;
    if(item.id&&decisions.has(item.id)&&!permitted(decisions.get(item.id)))return false;
    if(!item.episode)return item.until>Date.now();
    return permitted(item.episode.playback)&&(!item.clip||permitted(item.clip.playback));
  }
  function hosted(data,section){
    if(!data.ready&&!data.episodes.length)throw Error('Still indexing');
    const shows=[];
    for(const episode of data.episodes){
      const id=episode.youtubeId;
      if(!youtube(id)||removed.get(id)>Date.now())continue;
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
  const nightlyEpisode=e=>e?.program==='NBA Nightly Recap'&&e.league==='NBA'&&
    e.period==='day'&&!e.standalone&&(!e.channelId||e.channelId==='UCWJ2lWNubArHWmf3FIHbfcQ');
  // The publisher's upload day can be a day later than the game. Only link
  // bounded, unambiguous chapters on the score slate's own game date.
  function nightlyChapters(episode){
    if(!nightlyEpisode(episode)||!(episode.durationSeconds>0))return [];
    return episode.chapters.filter(c=>c.date===episode.date&&c.league==='NBA'&&
      c.playback?.status!=='revoked'&&(!c.channelId||c.channelId===episode.channelId)&&
      !episode.chapters.some(other=>other!==c&&(other.canonicalEventKey===c.canonicalEventKey||
        other.startSeconds<c.endSeconds&&other.endSeconds>c.startSeconds)));
  }
  function matchGame(slate,clip){
    const found=slate.filter(g=>g.date===clip.date&&g.key===clip.canonicalEventKey);
    if(found.length!==1)return null;
    const g=found[0],m=g.match;
    return g.final&&catalog.isFinal(m)&&catalog.matches({...m,__sbbDate:g.date,__sbbLeague:g.league},clip)?g:null;
  }
  const linked=new WeakMap(),lookups=new WeakMap();
  function linkScores(slate,refresh=false){
    if(!slate.some(g=>g.final&&g.league==='NBA'))return;
    if(!refresh&&lookups.has(slate))return lookups.get(slate);
    const lookup=readLinks(slate,refresh);
    lookups.set(slate,lookup);
    return lookup;
  }
  async function readLinks(slate,refresh){
    const date=slate[0].date;
    let data;
    try{data=await catalog.list(date,'day','NBA',{background:true,refresh})}catch(_){return}
    if(!data.ready)return;
    const episodes=data.episodes.filter(e=>nightlyEpisode(e)&&e.date===date);
    const valid=new Set(episodes.flatMap(nightlyChapters));
    let changed=false;
    if(refresh)for(const g of slate)if(linked.delete(g))changed=true;
    for(const item of hosted({...data,episodes},'commentary')){
      if(!valid.has(item.clip)||!allowed(item))continue;
      const g=matchGame(slate,item.clip);
      if(!g||linked.has(g)&&!item.gold)continue;
      linked.set(g,item);
      changed=true;
    }
    if(changed&&rows===slate)drawRows();
  }
  window.addEventListener('sbb:gold-storage',()=>linkScores(rows,true));
  function chapterFor(g){
    const item=linked.get(g?.tvOriginal||g);
    return item&&allowed(item)&&(nightlyEpisode(item.episode)||catalog.isApproved(item.episode,item.clip))?item:null;
  }
  function scoreAction(g){
    const item=chapterFor(g);
    if(!item)return null;
    const gold=item.gold&&catalog.isApproved(item.episode,item.clip);
    const button=make('button',gold?'Gold':'Nightly');
    button.className='nightly-play';
    const label=(watched(item)?'Replay':'Play')+' '+item.source+' · '+item.title+' · '+duration(item.seconds);
    button.title=label;
    button.setAttribute('aria-label',label);
    button.onclick=()=>{
      PocketStage.start([item],0,false,'embed');
      window.PocketTV?.manual();
      desk.focus({preventScroll:true});
    };
    return button;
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
          !['TOP_PLAYS','BEST_GOALS','BEST_SAVES'].includes(row.collectionKind))continue;
      }else if(row.topPlaysDate!==date)continue;
      const id=row.youtubeId,url=id?'':directURL(row.mediaUrl);
      if(removed.get(id)>Date.now()||!youtube(id)&&!url)continue;
      const collection=roundup?row.collectionKind:'TOP_PLAYS';
      items.push(identify({id,url,date,roundup,collection,kind:'top',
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
    // A TV game with a validated standalone embed has no show collection.
    if(item.tvKind==='game'&&!item.episode)return {same:null,alternatives:[]};
    if(item.espnId){
      const result=await PocketESPN.list(signal,true);
      const same=result.items.find(v=>v.espnId===item.espnId&&v.source===item.source&&v.date===item.date);
      if(item.tvKind==='news')return {same:same&&PocketNews.news(same)?{...same,tvKind:'news'}:null,alternatives:[]};
      return {same,alternatives:[]};
    }else if(item.episode){
      const nightly=nightlyEpisode(item.episode);
      const date=item.clip||item.episode.period==='day'?item.date:'';
      const period=item.clip&&!nightly?'game':item.episode.period;
      const data=await catalog.list(date,period,nightly?'NBA':'ALL',{refresh});
      signal.throwIfAborted();
      items=hosted(data,item.kind).filter(other=>other.date===item.date&&other.league===item.league&&
        (item.clip?other.clip.canonicalEventKey===item.clip.canonicalEventKey:
          other.episode.period===period&&(other.id===item.id||
            item.episode.program&&other.episode.program===item.episode.program)));
    }else if(item.original){
      const fresh=await desktop.direct(item.original,signal);
      return {same:fresh,alternatives:[]};
    }else{
      const sources=await Promise.allSettled([true,false].map(t=>collections(item.date,t,refresh,signal)));
      signal.throwIfAborted();
      items=sources.flatMap(r=>r.value||[]).filter(other=>other.collection===item.collection&&
        other.league===item.league&&(other.physical===item.physical||item.league&&item.league!=='ALL'));
    }
    // The same game can appear on several shows. A different program is
    // never a replacement for a viewer's explicit selection.
    if(nightlyEpisode(item.episode))items=items.filter(x=>x.id===item.id&&nightlyEpisode(x.episode)&&
      x.episode.date===item.episode.date&&(!item.clip||nightlyChapters(x.episode).includes(x.clip)));
    else if(item.episode)items=items.filter(x=>x.id===item.id||
      item.episode.program&&x.episode.program===item.episode.program&&
      x.episode.period===item.episode.period&&x.episode.date===item.episode.date&&
      x.episode.channelId===item.episode.channelId);
    if(item.tvKind){
      // Recheck the same cut after refreshing an expiring URL. A different
      // edit cannot inherit either the airtime budget or the game link.
      const same=items.find(x=>x.clipId===item.clipId&&x.seconds===item.seconds&&
        (item.tvKind==='top'?PocketNews.top(x):x.clip&&x.clip.canonicalEventKey===item.clip.canonicalEventKey&&
        (nightlyEpisode(x.episode)||x.gold)&&bounded(x)));
      return {same:same?{...same,tvKind:item.tvKind}:null,alternatives:[]};
    }
    const same=items.find(other=>other.clipId===item.clipId);
    const alternatives=items.filter(other=>other.physical!==item.physical&&allowed(other)&&!watched(other));
    return {same,alternatives};
  }
  let lookup=0;
  async function choose(item,items,inWindow){
    const token=++lookup;
    if(desktop&&!item.espnId&&method.value==='direct'){
      if(item.clip){status.textContent='Choose the full episode for direct video.';return}
      const owner=controller;
      status.dataset.direct='checking';
      status.textContent='Checking for the full episode…';
      let playable,failed=false;
      try{playable=await desktop.direct(item,owner.signal)}catch(_){failed=true}
      if(token!==lookup||owner!==controller||owner.signal.aborted)return;
      if(!playable){
        status.dataset.direct=failed?'error':'missing';
        status.textContent=failed?'Could not check direct video. Try again.':
          'No direct video for this episode. Choose Auto or Watch page.';
        return;
      }
      status.dataset.direct='available';
      PocketStage.start([playable],0);
      window.PocketTV?.manual();
      return;
    }
    if(!inWindow&&denied(item)){
      status.textContent=desktop?'The publisher requires the Watch page for this episode.':
        'Embedding is disabled for this episode. Choose Show window to open it on YouTube.';
      return;
    }
    PocketStage.start(items.slice(),items.indexOf(item),inWindow);
    window.PocketTV?.manual();
  }
  function row(item,items){
    const action=make('button','');
    action.className='show-play';
    const info=make('span',''),label=make('small','');
    const inWindow=usesWindow(item);
    const about=kind==='nightly'?[item.clip?'Starts at '+duration(item.clip.startSeconds):'Full episode']:
      [item.league!=='ALL'&&item.league,item.source!==item.title&&item.source,pretty(item.date)];
    if(item.espnId){
      action.dataset.espn=String(item.espnId);
      action.dataset.series=item.source;
    }
    if(desktop&&item.id){
      action.dataset.video=item.id;
      if(!item.clip)action.dataset.full='';
    }
    const metadata=[...about,
      item.seconds>0&&duration(item.seconds),watched(item)&&'Watched',
      inWindow?windowLabel:desktop&&method.value==='direct'?'Check direct video':
      !allowed(item)&&'Check availability'].filter(Boolean);
    label.textContent=metadata.join(' · ');
    if(item.gold)label.prepend(make('b','Gold · '));
    info.append(label,make('strong',item.title));
    action.innerHTML=icon(inWindow&&!desktop?'<path d="M14 3h7v7m0-7L10 14M9 5H4v15h15v-5" fill="none" stroke="currentColor"/>':playMark);
    action.onclick=()=>choose(item,items,inWindow);
    action.setAttribute('aria-label',(inWindow&&!desktop?'Open show window for ':'Play ')+item.title+', '+label.textContent);
    action.prepend(info);
    return window.PocketLife?.showTools(action,item)||action;
  }
  // Group the league's actual show and its own bounded game segments.
  // Selecting a game queues only that broadcast's chapters, in program order.
  async function nightly(request,refresh){
    let data;
    try{data=await catalog.list('','day','ALL',{refresh})}catch(_){}
    if(controller!==request)return;
    if(!data||!data.ready&&!data.episodes.length){
      status.textContent='Could not load NBA Nightly Recap.';
      retry.hidden=false;
      return;
    }
    const episodes=hosted(data,'studio').filter(x=>x.league==='NBA'&&x.episode.program==='NBA Nightly Recap')
      .sort((a,b)=>b.date.localeCompare(a.date));
    const segments=hosted(data,'commentary');
    status.textContent=episodes.length?'NBA Nightly Recap · Full shows and games':'No recent NBA Nightly Recap available.';
    retry.hidden=!!episodes.length;
    for(const show of episodes){
      const games=segments.filter(x=>x.id===show.id&&x.date===show.date)
        .sort((a,b)=>a.clip.startSeconds-b.clip.startSeconds);
      const group=make('details',''),heading=make('summary','');
      heading.append(make('strong',pretty(show.date)),make('small',[
        games.length+(games.length===1?' game':' games'),
        usesWindow(show)?windowLabel:desktop&&method.value==='direct'?'Full episode only':
          denied(show)?'Watch page only':allowed(show)?'In app':'Check availability'
      ].join(' · ')));
      group.className='nightly';
      group.open=!list.childElementCount;
      group.append(heading,row(show,episodes));
      if(!desktop||method.value!=='direct')group.append(...games.map(game=>row(game,games)));
      list.append(group);
    }
  }
  async function load(refresh=false){
    controller?.abort();
    controller=new AbortController();
    const request=controller,section=kind;
    if(desktop){
      delete status.dataset.direct;
      method.hidden=section==='espn';
      method.options[3].hidden=section!=='nightly';
      if(section!=='nightly'&&method.value==='direct')method.value=defaultMethod();
    }
    for(const button of filters)button.setAttribute('aria-pressed',String(kind===button.dataset.showKind));
    list.replaceChildren();
    $('show-browser').scrollTop=0;
    status.textContent='Loading shows…';retry.hidden=true;
    if(desktop&&section==='espn'){
      let result;
      try{result=await PocketESPN.list(request.signal,refresh)}catch(_){}
      if(controller!==request)return;
      const clips=result?.items||[];
      for(const clip of clips)list.append(row(clip,clips));
      status.textContent=clips.length?
        clips.length+' studio '+(clips.length===1?'segment':'segments')+' · Direct video'+(result.partial?' · Partial list':''):
        result?.partial!==false?'Could not load ESPN right now.':'No eligible ESPN studio segments today.';
      retry.hidden=!!clips.length&&!result.partial;
      return;
    }
    if(section==='nightly')return nightly(request,refresh);
    const tasks=section==='top'
      ? [day(),day(-1)].flatMap(date=>[true,false].map(type=>collections(date,type,refresh,request.signal)))
      : ['day','week'].map(async period=>hosted(await catalog.list('',period,'ALL',{refresh}),section));
    const timer=section==='top'?setTimeout(()=>request.abort(),14000):null;
    const seen=new Map(),items=[];
    const results=await Promise.allSettled(tasks.map(async task=>{
      const incoming=await task;
      if(request!==controller)return;
      for(const item of incoming){
        if(item.kind!==section||removed.get(item.physical)>Date.now())continue;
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
    if(kind===button.dataset.showKind)return;
    kind=button.dataset.showKind;
    // A viewer may have saved Watch page while signing in to YouTube.
    if(desktop)method.value=kind==='nightly'?'embed':defaultMethod();
    load();
  });
  retry.onclick=()=>load(true);
  // Rebuild saved queues from publisher IDs. Never play a URL from storage.
  async function listing(ref,signal){
    if(ref.kind==='espn')return desktop?(await PocketESPN.list(signal)).items:[];
    if(ref.kind==='top'){
      const dates=Array.isArray(ref.order)?[ref.date,shiftDay(ref.date,-1)]:[ref.date];
      const groups=await Promise.allSettled(dates.flatMap(date=>[true,false].map(type=>collections(date,type,false,signal))));
      return groups.flatMap(r=>r.value||[]);
    }
    const period=ref.period==='week'?'week':'day';
    const dates=period==='week'?['']:ref.order?.length>1?[ref.date,'']:[ref.date];
    const groups=await Promise.allSettled(dates.map(async date=>
      hosted(await catalog.list(date,period,'ALL'),ref.kind)));
    signal.throwIfAborted();
    const source=groups.flatMap(r=>r.value||[]);
    if(!source.some(x=>x.clipId===ref.clipId)&&ref.kind==='commentary'){
      const extra=await catalog.list(ref.date,'game','ALL');
      source.push(...hosted(extra,'commentary'));
    }
    return source;
  }
  async function programming(signal){
    const dates=[day(),day(-1)];
    const tasks=dates.flatMap(date=>[true,false].map(type=>collections(date,type,false,signal)));
    if(desktop)tasks.push(PocketESPN.list(signal).then(r=>r.items));
    const result=await Promise.allSettled(tasks);
    signal.throwIfAborted();
    return result.flatMap(r=>r.value||[]).filter(allowed)
      .filter(x=>PocketNews.top(x)||PocketNews.news(x))
      .map(x=>({...x,tvKind:x.kind==='top'?'top':'news'}));
  }
  // TV may rank approved commentary ahead of an ordinary game source.
  // Approval never broadens a chapter to an entire episode.
  function bounded(item){
    const {episode,clip}=item;
    return clip&&episode.durationSeconds>=clip.endSeconds&&item.seconds>=15&&item.seconds<=360&&
      !episode.chapters.some(c=>c!==clip&&(c.canonicalEventKey===clip.canonicalEventKey||
        c.startSeconds<clip.endSeconds&&c.endSeconds>clip.startSeconds));
  }
  async function gold(slate,signal){
    if(!slate.some(g=>g.final))return;
    const date=slate[0].date;
    const data=await catalog.list(date,'game','ALL',{background:true});
    signal.throwIfAborted();
    for(const item of hosted(data,'commentary')){
      if(!item.gold||!allowed(item)||!bounded(item)||nightlyEpisode(item.episode))continue;
      const g=matchGame(slate,item.clip);
      if(g&&!linked.has(g))linked.set(g,item);
    }
  }
  window.PocketShows=Object.freeze({
    open:()=>load(),close(){controller?.abort();controller=null},
    browseESPN(){
      if(!desktop||queue.open)return;
      kind='espn';
      drawer(true,null,true);
      root.querySelector('[data-show-kind=espn]').focus({preventScroll:true});
    },
    allowed,bounded,candidates,linkScores,chapterFor,scoreAction,nightlyChapters,matchGame,listing,programming,gold,
    rememberFailure(item,code){
      if(code===100)removed.set(item.physical,Date.now()+900000);
      if([101,150].includes(code))failed.set(item.physical,Date.now()+900000);
      if(nightlyEpisode(item.episode)&&[100,101,150].includes(code))drawRows();
    }
  });
  if(!ribbon.hidden)void linkScores(rows);
})();
