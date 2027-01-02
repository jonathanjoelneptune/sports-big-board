'use strict';
// Store identities and elapsed seconds only. Resolve fresh, eligible media on
// launch, including the specific chapter and the remaining order of the queue.
(() => {
  const tv=PocketTV,up=$('upNext');
  function read(key,fallback){
    try{return JSON.parse(preference(key,'null'))??fallback}catch(_){return fallback}
  }
  const write=(key,value)=>save(key,JSON.stringify(value));
  const validDate=d=>typeof d==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(d);
  const validRef=r=>r&&validDate(r.date)&&typeof r.id==='string'&&
    ['game','commentary','studio','top','espn'].includes(r.kind);
  const array=(key,valid)=>{const a=read(key,[]);return Array.isArray(a)?a.filter(valid):[]};
  let favorites=array('favorites',t=>t&&['name','league','short'].every(k=>typeof t[k]==='string'));
  let saved=array('later',validRef);
  const memory='resume.v1';
  let revision=0,lastWrite=0,clickTimer,tap=null,saving=false,noticeTimer;
  const optionNames=['remember','previewNext','hoverBox','gaming','keys','topmost','placement'];
  const defaults={remember:true,previewNext:true,hoverBox:true,gaming:false,keys:false,topmost:false,placement:'auto'};
  const options=read('settings',{});
  const config={...defaults};
  for(const name of optionNames){
    const input=$(name);
    if(typeof options[name]===typeof defaults[name])config[name]=options[name];
    if(name==='placement')input.value=config[name];
    else input.checked=config[name];
    input.onchange=()=>{
      config[name]=name==='placement'?input.value:input.checked;
      write('settings',config);
      if(!config.remember)finished();
      apply();updateNext();
    };
  }
  $('windowsOptions').hidden=!window.PocketDesktop?.configure;
  window.addEventListener('pocket-desktop-status',event=>{$('nativeStatus').textContent=event.detail});
  function apply(){
    desk.classList.toggle('gaming',config.gaming);
    desk.classList.toggle('edge-enabled',config.hoverBox);
    window.PocketDesktop?.configure?.(config);
    scheduleRefresh();
  }
  const matches=(a,b)=>a.league===b.league&&a.name===b.name;
  const favorite=g=>favorites.some(t=>t.league===g.league&&[g.away,g.home].includes(t.name));
  const rank=slate=>favorites.length?slate.sort((a,b)=>Number(favorite(b))-Number(favorite(a))):slate;
  function toggleTeam(team){
    const i=favorites.findIndex(t=>matches(t,team));
    if(i===-1)favorites.push(team);
    else favorites.splice(i,1);
    write('favorites',favorites);
    window.PocketTicker?.reapply();
    if(pos>=0&&!tv.enabled)games.splice(pos+1,games.length,...rank(games.slice(pos+1)));
    updateNext();paintLibrary();tv.paint();
  }
  const title=item=>item.key?item.away+' at '+item.home:item.title;
  function ref(item){
    return {date:item.date,id:item.key||item.clipId,kind:item.key?'game':item.kind,
      period:item.episode?.period,league:item.league,title:title(item)};
  }
  function current(){
    const source=stage();
    return source&&!source.inGameQueue?source.item:games[pos];
  }
  const equal=(a,b)=>a.id===b.id&&a.date===b.date;
  const isSaved=r=>saved.some(i=>equal(i,r));
  function toggleSaved(r){
    if(isSaved(r))saved=saved.filter(i=>!equal(i,r));
    else saved.unshift(r);
    write('later',saved);
    paintLibrary();
    for(const button of document.querySelectorAll('[data-later]')){
      if(button.dataset.later===r.date+r.id)setSaved(button,r);
    }
  }
  function setSaved(button,r){
    const yes=isSaved(r);
    button.setAttribute('aria-pressed',String(yes));
    button.title=(yes?'Remove from Watch later':'Watch later')+' · '+r.title;
    button.setAttribute('aria-label',button.title);
  }
  function bookmark(item){
    const button=make('button',''),r=ref(item);
    button.dataset.later=r.date+r.id;
    button.innerHTML=icon('<path d="M6 4h12v17l-6-4-6 4z"/>');
    button.onclick=()=>toggleSaved(r);
    setSaved(button,r);
    return button;
  }
  function saveCurrent(){
    const item=current();
    if(!item)return;
    const r=ref(item);
    toggleSaved(r);
    $('count').textContent=isSaved(r)?'Saved for later':'Removed from Watch later';
    if(!document.hidden){
      clearTimeout(noticeTimer);
      noticeTimer=setTimeout(()=>{
        if(current()===item)$('count').textContent=stage()&&!stage().inGameQueue?
          (stage().position+1)+' of '+stage().lineup.length:(pos+1)+' of '+games.length;
      },1800);
    }
  }
  function gameTools(entry,g){
    entry.append(bookmark(g));
  }
  function showTools(action,item){
    const row=make('div','');
    row.className='show-row';
    row.append(action,bookmark(item));
    return row;
  }
  function hidePanes(){
    for(const name of ['tv','options']){
      $(name+'Pane').hidden=true;
      $(name+'Tab').setAttribute('aria-pressed','false');
    }
  }
  function pane(name){
    if(!queue.open)drawer(true);
    PocketShows.close();
    hidePanes();
    $('schedule').hidden=$('shows').hidden=true;
    for(const tab of [$('gamesTab'),$('showsTab')])tab.setAttribute('aria-pressed','false');
    $(name+'Tab').setAttribute('aria-pressed','true');
    $(name+'Pane').hidden=false;
    if(name==='tv'){paintLibrary();tv.paint()}
    else window.PocketTicker?.settings($('tickerOptions'));
  }
  function openTV(){pane('tv')}
  $('tvTab').onclick=openTV;
  $('optionsTab').onclick=()=>pane('options');
  function paintLibrary(){
    if($('tvPane').hidden)return;
    const list=$('laterList'),teams=$('teamList');
    list.replaceChildren();teams.replaceChildren();
    if(!saved.length)list.append(make('p','Use the bookmark beside a game or show, or press W while watching.'));
    for(const item of saved){
      const row=make('div',''),play=make('button',''),remove=make('button','×');
      play.append(make('span',item.title),make('small',pretty(item.date)));
      play.onclick=async()=>{
        if(saving)return;
        saving=true;
        const id=revision;
        const label=play.lastChild;
        label.textContent='Checking…';
        try{
          const found=await lookup(item);
          if(!found||!queue.open||$('tvPane').hidden||id!==revision||!play.isConnected)return;
          drawer(false,desk);
          launch(found,0);
        }catch(_){}
        finally{saving=false;label.textContent='Unavailable · Try again'}
      };
      remove.setAttribute('aria-label','Remove '+item.title+' from Watch later');
      remove.onclick=()=>toggleSaved(item);
      row.append(play,remove);list.append(row);
    }
    const teamsById=new Map();
    for(const t of favorites)teamsById.set(t.league+t.name,t);
    for(const g of visibleGames()){
      for(const side of ['Away','Home']){
        const name=g[side.toLowerCase()],short=g['short'+side];
        teamsById.set(g.league+name,{name,short,league:g.league});
      }
    }
    teams.append(make('p','Choose teams from the date and league shown in Games. Favorites play first.'));
    for(const t of teamsById.values()){
      const button=make('button',t.name);
      button.prepend(make('small',t.league));
      button.setAttribute('aria-pressed',String(favorites.some(f=>matches(f,t))));
      button.onclick=()=>{
        toggleTeam(t);
        [...teams.querySelectorAll('button')].find(b=>b.textContent===button.textContent)?.focus({preventScroll:true});
      };
      teams.append(button);
    }
  }

  function finished(){write(memory,null)}
  function checkpoint(force=false){
    if(!config.remember||tv.waiting||boundary||!$('finish').hidden||desk.classList.contains('watch-pane'))return;
    const s=stage(),item=current(),time=s?s.time:v.currentTime,total=s?s.duration:v.duration;
    if(!item||!Number.isFinite(time)||time<1||!Number.isFinite(total)||time>=total-.35||
       (s?!s.confirmed||!s.seekable:!v.currentSrc||v.ended||v.error))return;
    if(!force&&(paused()&&lastWrite||Date.now()-lastWrite<4000))return;
    lastWrite=Date.now();
    const lineup=item.key?games:s.lineup;
    if(!s&&alternate)return; // A different cut cannot share the original clock.
    write(memory,{...ref(item),time,leagueFilter:queueLeague,media:s?s.item.clipId:item.clipId,
      order:lineup.map(x=>x.key||x.clipId),position:item.key?pos:s.position});
  }
  async function lookup(r){
    if(!validRef(r))return null;
    const signal=AbortSignal.timeout(16000);
    const slate=r.kind==='game'?await fetchSlate(r.date,signal):await PocketShows.listing({...r,clipId:r.id},signal);
    if(tv.enabled&&r.kind==='game'&&r.media?.startsWith('show:')&&!slate.some(g=>nightlyFor(g)?.clipId===r.media))
      await PocketShows.gold(slate,signal).catch(()=>{});
    const playable=slate.filter(x=>r.kind==='game'?playableGame(x)&&(!r.leagueFilter||x.league===r.leagueFilter):PocketShows.allowed(x));
    const byId=new Map(playable.map(x=>[x.key||x.clipId,x]));
    const item=byId.get(r.id);
    if(!item||item.date!==r.date)return null;
    const order=Array.isArray(r.order)?[...new Set(r.order)].map(id=>byId.get(id)).filter(Boolean):playable;
    if(!order.includes(item))order.unshift(item);
    return {item,order,slate,r};
  }
  function launch({item,order,slate,r},time){
    selectedByUser=true;
    if(item.key){
      queueLeague=r.leagueFilter||'';
      leagueFilter=queueLeague;
      games=order;
      const direct=!!item.url&&r.media===item.clipId;
      const same=direct||nightlyFor(item)?.clipId===r.media;
      void loadDay(item.date,false,slate);
      select(games.indexOf(item),true,same?time:0,direct);
    }else{
      PocketStage.start(order,order.indexOf(item),false,'embed',null,time);
    }
    tv.manual();
  }
  async function boot(){
    const r=config.remember&&read(memory,null);
    if(tv.enabled){
      // Resume only the same recent, eligible game inside the new TV guide.
      // A manually selected show or an old channel must not take over startup.
      tv.start(validRef(r)&&r.kind==='game'&&r.date>=day(-1)&&Number.isFinite(r.time)&&r.time>0?r:null);
      return;
    }
    if(validRef(r)&&Number.isFinite(r.time)&&r.time>0){
      const start=revision;
      selectedByUser=true;
      $('notice').textContent='Resuming…';
      const found=await lookup(r).catch(()=>null);
      if(revision!==start||tv.waiting)return;
      if(found&&!(found.item.key?seenGame(found.item):watched(found.item))){
        launch(found,r.time);
        if(!found.item.key&&!rowsDate)void loadDay(day());
        return;
      }
      finished();
      selectedByUser=false;
    }
    await loadDay(day(),true);
  }
  function change(){
    revision++;
    lastWrite=0;
    clearTimeout(clickTimer);tap=null;
    up.hidden=true;
    if(tv.enabled&&!tv.waiting)tv.paint();
  }
  // A restored game starts only after matching the active media identity.
  window.addEventListener('pagehide',()=>checkpoint(true));
  for(const video of [v,$('showVideo')]){
    for(const name of ['pause','seeked'])video.addEventListener(name,()=>checkpoint(true));
  }
  document.addEventListener('visibilitychange',()=>{if(document.hidden)checkpoint(true)});
  function next(){
    if(tv.enabled)return tv.next();
    if(stage()&&!stage().inGameQueue)return stage().nextItem;
    return games.slice(pos+1).find(g=>playableGame(g)&&!seenGame(g));
  }
  function updateNext(){
    const s=stage(),remaining=s?s.duration-s.time:v.duration-v.currentTime;
    let item;
    if(config.previewNext&&!desk.classList.contains('clean')&&!paused()&&!loading&&remaining>0&&remaining<=5&&
       !desk.querySelector('dialog[open]')&&!desk.classList.contains('watch-pane'))item=next();
    if(item&&up.item!==item)up.querySelector('strong').textContent=title(item);
    up.item=item;
    if(up.hidden===!!item)up.hidden=!item;
  }
  $('skipNext').onclick=()=>{
    const item=up.item;
    const pending=next();
    if(item&&(item===pending||tv.enabled&&item.key&&item.key===pending?.key&&item.date===pending.date)){
      if(tv.enabled)tv.omit(item);
      else if(item.key){
        skippedGames.add(item.date+item.key);
        games.splice(games.indexOf(item),1);
        $('count').textContent=(pos+1)+' of '+games.length;
      }else stage()?.skipNext();
      checkpoint(true);
    }
    updateNext();
  };
  function skip(seconds){
    if(desk.classList.contains('watch-pane'))return;
    if(stage()){
      if(stage().seekable)stage().seek(stage().time+seconds);
    }else if(v.readyState&&Number.isFinite(v.duration)){
      v.currentTime=Math.max(0,Math.min(v.duration-.1,v.currentTime+seconds));
    }
    reveal(controls);
  }
  for(const [id,delta] of [['at',-10],['end',10]]){
    const field=$(id);
    field.title=delta<0?'Replay 10 seconds (J)':'Forward 10 seconds (L)';
    field.setAttribute('role','button');
    field.tabIndex=0;
    field.onclick=e=>{e.stopPropagation();skip(delta)};
    field.onkeydown=e=>{if(['Enter',' '].includes(e.key)){e.preventDefault();skip(delta)}};
  }
  function videoTap(e,wake){
    if(!e.detail||desk.classList.contains('embedded')||e.target.closest('.top,.feedback,.transport'))return false;
    const side=e.clientX<innerWidth*.4?-1:e.clientX>innerWidth*.6?1:0;
    if(!side)return false;
    if(tap&&tap.side===side&&performance.now()-tap.at<320){
      clearTimeout(clickTimer);tap=null;skip(10*side);return true;
    }
    clearTimeout(clickTimer);
    tap={side,at:performance.now()};
    const showOnly=wake&&e.pointerType==='touch';
    if(showOnly)reveal();
    clickTimer=setTimeout(()=>{tap=null;if(!showOnly)toggle()},320);
    return true;
  }
  function poll(){
    if(!document.hidden){updateNext();checkpoint()}
    setTimeout(poll,document.hidden?4000:config.gaming?750:450);
  }
  window.PocketLife=Object.freeze({
    boot,hidePanes,gameTools,showTools,openTV,saveCurrent,rank,favorite,favorites:()=>favorites.slice(),
    change,skip,videoTap,finished,get gaming(){return config.gaming},
    showEnded(item,game,confirmed,total){finished();if(tv.enabled){if(confirmed)tv.complete(total);else tv.failed();return true}return false},
    showFailed(){return tv.failed()}
  });
  apply();
  poll();
})();
