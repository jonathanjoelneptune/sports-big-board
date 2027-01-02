'use strict';
// TV owns the next selection only. Scores, skips and new editorial rankings
// never replace the active player. A fresh Desktop session always starts here.
(() => {
  const desktopTV=window.PocketDesktop?.version==='1.4.0';
  let enabled=desktopTV||preference('tv','false')==='true',waiting=false,owner,timer,loadingGuide=false;
  let recent=[],programs=[],archive=[],current=null,offline=false,resume=null;
  const past=[],skip=new Set(),failedUntil=new Map(),turns=new Map();
  const air={game:0,narrated:0,top:0,news:0,last:''};
  const key=item=>item.key?item.date+'|'+item.key:item.clipId;
  const title=item=>item.key?item.away+' at '+item.home:item.title;
  const active=()=>stage()&&!stage().inGameQueue?stage().item:games[pos];
  const available=item=>!skip.has(key(item))&&!(failedUntil.get(key(item))>Date.now());
  const different=item=>!current||key(current)!==key(item);
  let lastGame=null,guideDate='';
  function waitingText(){
    return offline?'Could not refresh TV. Retrying automatically.':'Waiting for game highlights. Checking automatically.';
  }
  function guide(){
    // Recheck expiring rights at selection. Refreshes preserve session turns
    // by event ID, even when a publisher rotates its signed URLs.
    const fresh=[],replay=[];
    for(const g of recent.concat(archive)){
      if(!available(g))continue;
      const played=turns.get(key(g))||0;
      const seen=seenGame(g)||played>0;
      const cut=PocketCuts.pick(g,seen?played||1:0);
      if(!cut)continue;
      if(!seen&&different(g))fresh.push(cut);
      else replay.push(cut);
    }
    let pool=fresh;
    if(!pool.length&&replay.length){
      const latest=replay.reduce((date,g)=>g.date>date?g.date:date,'');
      pool=replay.filter(g=>g.date===latest);
      if(pool.some(different))pool=pool.filter(different);
      if(pool.length>1&&lastGame&&!current?.key)pool=pool.filter(g=>key(g)!==key(lastGame));
      const count=g=>turns.get(key(g))||0;
      const fewest=Math.min(...pool.map(count));
      pool=pool.filter(g=>count(g)===fewest);
    }
    const projected={...air};
    if(current?.key){
      const seconds=stage()?.duration||v.duration||current.time;
      if(Number.isFinite(seconds)){
        projected.game+=seconds;
        if(stage()?.item?.clip)projected.narrated+=seconds;
        projected.last='game';
      }
    }else if(current)projected.last=current.tvKind||'manual';
    const lineup=PocketDirector.order(pool,current?.league||lastGame?.league,projected);
    // A single-game slate can replay after completion. Do not advertise
    // the currently playing game as its own next item.
    if(current)while(lineup.length&&!different(lineup[0]))lineup.shift();
    const extra=PocketDirector.insert(projected,programs.filter(item=>available(item)&&different(item)&&
      PocketShows.allowed(item)&&!watched(item)&&(item.tvKind==='top'?PocketNews.top(item):PocketNews.news(item))));
    if(extra&&lineup[0]&&(!fresh.length||!PocketDirector.rating(lineup[0]).priority))lineup.unshift(extra);
    return lineup;
  }
  function paint(){
    if($('tvPane').hidden)return;
    const button=$('tvSwitch');
    button.textContent=enabled?'Stop TV':'Play TV';
    button.setAttribute('aria-pressed',String(enabled));
    $('tvStatus').textContent=!enabled?'Ranked game highlights, top plays and brief news updates.':
      waiting?(loadingGuide?'Finding game highlights…':waitingText()):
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
      button.onclick=()=>{
        const next=guide().find(x=>key(x)===key(item));
        if(enabled&&next){rememberCurrent(true);playItem(next);drawer(false,desk)}
      };
      view.append(button);
    }
  }
  function rememberCurrent(skipped=false){
    if(!current||waiting)return;
    if(skipped)skip.add(key(current));
    past.push(current);
    if(past.length>32)past.shift();
  }
  function playItem(item,at=0){
    waiting=false;
    current=item;
    selectedByUser=true;
    cancelBoundary();
    if(item.key){
      queueLeague='';
      games=rankGames([...recent,...archive].filter(g=>g.date===item.date&&g.key!==item.key&&playableGame(g)));
      games.unshift(item);
      if(item.tvProgram){
        select(0,false);
        PocketStage.startGame(item,item.tvProgram,at);
      }else select(0,true,at,true);
    }else PocketStage.start([item],0,false,'embed');
    paint();
  }
  function advance(){
    if(!enabled||!waiting){paint();return}
    if(resume){
      const r=resume;
      resume=null;
      const g=recent.find(g=>g.key===r.id&&g.date===r.date&&!seenGame(g));
      const cut=g&&PocketCuts.pick(g,0,r.media);
      if(cut&&(cut.tvProgram?.clipId||cut.clipId)===r.media){
        playItem(cut,r.time);
        return;
      }
    }
    const item=guide()[0];
    if(item)playItem(item);
    else if(!loadingGuide){
      $('notice').textContent=waitingText();
      reveal(controls);
    }
    paint();
  }
  async function slate(date,signal,withGold=false){
    const items=await fetchSlate(date,signal);
    if(withGold&&items.length){
      await Promise.race([PocketShows.gold(items,signal).catch(()=>{}),
        new Promise(done=>setTimeout(done,1500))]);
    }
    return items;
  }
  async function refresh(){
    if(!enabled||loadingGuide)return;
    clearTimeout(timer);
    owner?.abort();
    loadingGuide=true;
    const request=owner=new AbortController();
    const signal=AbortSignal.any([request.signal,AbortSignal.timeout(25000)]);
    const valid=()=>owner===request&&enabled;
    const date=day();
    paint();
    try{
      const results=await Promise.allSettled([slate(date,signal,true),slate(shiftDay(date,-1),signal,true)]);
      if(!valid())return;
      offline=results.every(r=>r.status==='rejected');
      recent=results.flatMap((r,i)=>r.value||recent.filter(g=>g.date===shiftDay(date,-i)));
      if(results[0].value){
        window.PocketTicker?.scores(results[0].value,date);
        if(!requested&&(!rowsDate||rowsDate===date||rowsDate===guideDate&&!queue.open))
          void loadDay(date,false,results[0].value);
        guideDate=date;
      }
      const eligible=recent.filter(g=>PocketCuts.pick(g));
      const ranking=PocketDirector.rank(eligible,request.signal,()=>{if(valid())paint()});
      // Give a warm cache a short chance at the opening pick. A pending
      // response only updates future selections, never the running clock.
      if(waiting)await Promise.race([ranking,new Promise(done=>setTimeout(done,200))]);
      if(!valid())return;
      if(eligible.length||archive[0]?.date<day(-7))archive=[];
      advance();
      const extras=PocketShows.programming(signal).then(items=>{if(valid()){programs=items;paint()}}).catch(()=>{});
      if(!eligible.length&&!signal.aborted){
        for(let i=2;i<=7;i++){
          const daily=await slate(shiftDay(date,-i),signal,true).catch(()=>[]);
          if(!valid()||signal.aborted)return;
          if(!daily.some(g=>PocketCuts.pick(g)))continue;
          archive=daily;
          advance();
          break;
        }
      }
      await extras;
    }finally{
      if(valid()){
        loadingGuide=false;
        advance();
        timer=setTimeout(refresh,PocketLife.gaming?240000:120000);
      }
    }
  }
  function move(direction=1,reason='skip'){
    if(!enabled)return;
    if(direction<0){
      while(past.length){
        const item=past.pop();
        const game=item.key&&[...recent,...archive].find(g=>key(g)===key(item));
        const cut=game?PocketCuts.pick(game,0,item.tvProgram?.clipId||item.clipId):
          !item.key&&PocketShows.allowed(item)&&item;
        if(cut){skip.delete(key(item));playItem(cut);return}
      }
      return;
    }
    if(reason!=='failed')rememberCurrent(reason==='skip');
    PocketLife.finished();
    stage()?.leave();
    pause();
    waiting=true;
    current=null;
    if(!guide().length&&!loadingGuide)void refresh();
    advance();
    ui();
  }
  function complete(seconds){
    if(!enabled)return;
    const k=current?.key?'game':current?.tvKind;
    if(k){
      const elapsed=Number.isFinite(seconds)&&seconds>0?seconds:Number(current.seconds)||0;
      air[k]+=elapsed;
      if(k==='game'&&stage()?.item?.clip)air.narrated+=elapsed;
      air.last=k;
    }
    if(current?.key){
      const next=PocketCuts.following(current);
      if(next){playItem(next);return}
      setWatched(current.date,[gameMarker(current)],true);
      lastGame=current;
      turns.set(key(current),(turns.get(key(current))||0)+1);
    }
    move(1,'ended');
  }
  function start(checkpoint=null){
    enabled=true;
    if(!desktopTV)save('tv',true);
    scheduleRefresh();
    selectedByUser=true;
    stage()?.leave();
    pause();
    resume=checkpoint;
    if(!resume)PocketLife.finished();
    $('notice').textContent='Finding your TV lineup…';
    waiting=true;
    current=null;
    ui();
    void refresh();
  }
  function stop(){
    enabled=false;
    if(!desktopTV)save('tv',false);
    clearTimeout(timer);
    owner?.abort();owner=null;loadingGuide=false;
    recent=[];programs=[];archive=[];past.length=0;skip.clear();failedUntil.clear();turns.clear();
    Object.assign(air,{game:0,narrated:0,top:0,news:0,last:''});
    current=lastGame=resume=null;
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
    start,stop,move,complete,paint,
    next(){return current?.remaining?.length?null:guide()[0]},
    omit(item){skip.add(key(item));paint()},
    manual(){
      if(!enabled)return;
      resume=null;
      waiting=false;
      current=active();
      paint();
    },
    failed(){
      if(!enabled)return false;
      if(current)failedUntil.set(key(current),Date.now()+900000);
      move(1,'failed');
      return true;
    }
  });
})();
