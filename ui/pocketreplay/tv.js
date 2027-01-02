'use strict';
// TV reuses the single active player. Refreshes only change future selections.
// A game is one slot even if both a direct recap and a chapter are available.
(() => {
  let enabled=preference('tv','false')==='true',waiting=false,owner,timer,loadingGuide=false;
  let recent=[],programs=[],archive=[],current=null,offline=false;
  const past=[],skip=new Set(),failedUntil=new Map();
  const key=item=>item.key?item.date+'|'+item.key:item.clipId;
  const title=item=>item.key?item.away+' at '+item.home:item.title;
  const active=()=>stage()&&!stage().inGameQueue?stage().item:games[pos];
  const category=item=>{
    if(item.key){
      if(item.date<day(-1))return 5;
      if(PocketLife.favorite(item))return 0;
      if(nightlyFor(item)||item.tier==='Commentary')return 1;
      return 2;
    }
    return item.kind==='top'?3:4;
  };
  const order=(a,b)=>category(a)-category(b)||b.date.localeCompare(a.date)||
    Number(!!b.gold)-Number(!!a.gold);
  function available(item){
    const id=key(item);
    if(skip.has(id)||failedUntil.get(id)>Date.now()||current&&key(current)===id)return false;
    if(item.key)return playableGame(item)&&!seenGame(item);
    if(!PocketShows.allowed(item)||watched(item))return false;
    // Never follow a game with its chapter a second time, or a full roundup
    // consisting of material already played in the same broadcast.
    if(item.clip){
      const match=recent.find(g=>g.key===item.clip.canonicalEventKey&&g.date===item.date);
      if(match&&(playableGame(match)||seenGame(match)))return false;
      if(item.date<day(-1)||!match)return false;
    }
    if(item.id){
      if(current?.id===item.id&&!current.key&&(!item.clip||!current.clip))return false;
      const seen=watchedSet(item.date);
      if(seen.has('show:'+item.id)||!item.clip&&[...seen].some(k=>k.startsWith('show:'+item.id+'@')))return false;
      if(!item.clip&&item.episode?.chapters.some(c=>recent.some(g=>g.key===c.canonicalEventKey&&g.date===c.date&&
        (seenGame(g)||playableGame(g)))))return false;
    }
    return true;
  }
  function waitingText(){
    return offline?'Could not refresh TV. Retrying automatically.':'PocketReplay TV is caught up. Checking for new videos automatically.';
  }
  function guide(){
    const result=[],added=new Set();
    for(const item of [...recent,...programs,...archive].filter(available).sort(order)){
      const id=key(item);
      if(added.has(id))continue;
      added.add(id);result.push(item);
    }
    return result;
  }
  function paint(){
    if($('tvPane').hidden)return;
    const button=$('tvSwitch');
    button.textContent=enabled?'Stop TV':'Play TV';
    button.setAttribute('aria-pressed',String(enabled));
    $('tvStatus').textContent=!enabled?'Favorites and commentary first, then highlights, top plays, shows and earlier games.':
      waiting?(loadingGuide?'Finding unwatched videos…':waitingText()):
      'Now playing · '+(active()?title(active()):'PocketReplay TV');
    const view=$('tvList');
    view.replaceChildren();
    if(!enabled)return;
    const items=guide().slice(0,5);
    if(!items.length)return;
    view.append(make('h3','Up next'));
    for(const item of items){
      const button=make('button','');
      button.append(make('span',title(item)),make('small',item.key?item.league:item.source||'Show'));
      button.onclick=()=>{if(enabled&&available(item)){rememberCurrent();playItem(item);drawer(false,desk)}};
      view.append(button);
    }
  }
  function rememberCurrent(){
    const item=active();
    if(!item||waiting)return;
    skip.add(key(item));
    past.push(item);
    if(past.length>32)past.shift();
  }
  function playItem(item){
    waiting=false;
    current=item;
    selectedByUser=true;
    cancelBoundary();
    if(item.key){
      queueLeague='';
      games=rankGames([...recent,...archive].filter(g=>g.date===item.date&&playableGame(g)));
      if(!games.includes(item))games.unshift(item);
      select(games.indexOf(item));
    }else{
      PocketStage.start([item],0,false,'embed');
    }
    paint();
  }
  function advance(){
    if(!enabled||!waiting){paint();return}
    const item=guide()[0];
    if(item)playItem(item);
    else if(!loadingGuide){
      $('notice').textContent=waitingText();
      reveal();
    }
    paint();
  }
  async function slate(date,signal,withGold=false){
    const items=await fetchSlate(date,signal);
    if(withGold&&items.length){
      // Keep TV startup bounded if the separate commentary index is slow.
      await Promise.race([PocketShows.gold(items,signal).catch(()=>{}),
        new Promise(done=>setTimeout(done,1800))]);
    }
    return items;
  }
  async function refresh(){
    if(!enabled||loadingGuide)return;
    clearTimeout(timer);
    loadingGuide=true;
    const request=owner=new AbortController();
    const signal=AbortSignal.any([request.signal,AbortSignal.timeout(25000)]);
    const valid=()=>owner===request&&enabled;
    const date=day();
    paint();
    try{
      const today=slate(date,signal,true);
      const previous=slate(shiftDay(date,-1),signal,true);
      const results=await Promise.allSettled([today,previous]);
      if(!valid())return;
      offline=results.every(r=>r.status==='rejected');
      recent=results.flatMap((r,i)=>r.value||recent.filter(g=>g.date===shiftDay(date,-i)));
      if(results[0].value){
        window.PocketTicker?.scores(results[0].value,date);
        if(!requested&&(!rowsDate||rowsDate===date))void loadDay(date,false,results[0].value);
      }
      advance();
      // The next tier is fetched in the background, never on every clip.
      const shows=await PocketShows.programming(signal).catch(()=>null);
      if(!valid())return;
      if(shows)programs=shows;
      advance();
      if(!guide().length&&!signal.aborted){
        const older=[];
        for(let i=2;i<=7;i++){
          const daily=await slate(shiftDay(date,-i),signal).catch(()=>[]);
          if(!valid()||signal.aborted)return;
          older.push(...daily);
          archive=older.slice();
          if(archive.some(available))break;
        }
      }
    }finally{
      if(valid()){
        loadingGuide=false;
        advance();
        timer=setTimeout(refresh,PocketLife.gaming?240000:120000);
      }
    }
  }
  function move(direction=1,failure=false){
    if(!enabled)return;
    if(direction<0){
      const item=past.pop();
      if(item){skip.delete(key(item));playItem(item)}
      return;
    }
    if(!failure)rememberCurrent();
    PocketLife.finished();
    stage()?.leave();
    pause();
    waiting=true;
    current=null;
    if(!guide().length&&!loadingGuide)void refresh();
    advance();
    ui();
  }
  function start(resumed=false){
    enabled=true;
    save('tv',true);
    scheduleRefresh();
    selectedByUser=true;
    if(!resumed){
      stage()?.leave();
      pause();
      PocketLife.finished();
      $('notice').textContent='Finding your TV lineup…';
    }
    waiting=!resumed;
    current=resumed?active():null;
    ui();
    void refresh();
  }
  function stop(){
    enabled=false;save('tv',false);
    clearTimeout(timer);
    owner?.abort();owner=null;loadingGuide=false;
    recent=[];programs=[];archive=[];past.length=0;skip.clear();failedUntil.clear();
    current=null;
    if(waiting){
      $('notice').textContent='';
      if(!games.length)selectedByUser=false;
    }
    waiting=false;
    scheduleRefresh();ui();paint();
  }
  $('tvSwitch').onclick=()=>{
    if(enabled){stop();return}
    drawer(false,desk);
    start();
  };
  window.PocketTV=Object.freeze({
    get enabled(){return enabled},get previous(){return !!past.length},
    get waiting(){return waiting},
    start,stop,move,paint,
    next(){return guide()[0]},
    omit(item){skip.add(key(item));paint()},
    manual(){
      if(!enabled)return;
      waiting=false;
      current=active();
      paint();
    },
    failed(){
      if(!enabled)return false;
      const item=active();
      if(item)failedUntil.set(key(item),Date.now()+900000);
      move(1,true);
      return true;
    }
  });
})();
