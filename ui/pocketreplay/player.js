'use strict';
// This window owns only its own video. The board's date snapshots remain the
// authority for schedules, event identity and playable game assignments.
const $=id=>document.getElementById(id);
const v=document.querySelector('#desk > video'),range=$('scrub'),desk=$('desk');
const icon=body=>'<svg viewBox="0 0 24 24" aria-hidden="true">'+body+'</svg>';
const duration=t=>Math.floor(t/60)+':'+String(Math.floor(t%60)).padStart(2,'0');
const make=(tag,text)=>{const el=document.createElement(tag);el.textContent=text;return el};
const queue=$('queue'),list=$('list');
const stage=()=>window.PocketStage?.active?window.PocketStage:null;
const paused=()=>stage()?.paused??v.paused;
const playMark='<path d="m6 3 14 9-14 9z"/>';
function day(offset=0){return shiftDay(null,offset)}
function shiftDay(date,offset){
  const d=date?new Date(date+'T12:00:00'):new Date();
  d.setDate(d.getDate()+offset);
  return [d.getFullYear(),String(d.getMonth()+1).padStart(2,'0'),String(d.getDate()).padStart(2,'0')].join('-');
}
const pretty=date=>new Date(date+'T12:00:00').toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'});
let games=[],rows=[],pos=-1,loading=false,serial=0,watchdog,requested=null,requestId=0,rowsDate='',refreshTimer,selectedByUser=false;
function directURL(value){
  try{
    const u=new URL(value);
    if(u.protocol==='https:'&&/\.(mp4|webm)$/i.test(u.pathname)&&!u.username&&!u.password)return u.href;
  }catch(_){}
  return '';
}
function teamInfo(value,fallback){
  if(typeof value==='string')value={name:value};
  const name=value?.name||value?.displayName||value?.fullName||value?.abbreviation||fallback;
  return {name,short:value?.abbreviation||value?.shortName||name,logo:value?.logo,score:value?.score};
}
function readDay(data,date){
  if(!data?.ok||data.pending||data.date!==date||!data.scoreRowsByLeague)throw Error('Scores are still updating.');
  const list=[];
  for(const [league,matches] of Object.entries(data.scoreRowsByLeague)){
    if(!Array.isArray(matches))continue;
    for(const m of matches){
      const id=String(m?.eventId||m?.matchId||m?.id||m?.scoreEventId||'');
      if(!id)continue;
      const key=league+':'+id,plan=data.eventPlans?.[key];
      const state=m.state?.status||m.status?.type?.state;
      const scheduled=state==='pre',live=state==='in';
      const final=!scheduled&&!live&&(m.completed===true||m.state?.completed===true)&&m.state?.completed!==false&&m.completed!==false;
      const away=teamInfo(m.awayTeam||m.away,'Away'),home=teamInfo(m.homeTeam||m.home,'Home');
      const g={date,key,id,league,final,match:m,live,
        shortAway:away.short,shortHome:home.short,awayLogo:away.logo,homeLogo:home.logo,
        away:away.name,home:home.name,
        x:scheduled?'':String(away.score??m.awayScore??m.score?.awayScore??''),
        y:scheduled?'':String(home.score??m.homeScore??m.score?.homeScore??''),
        status:String(m.state?.description||m.status?.type?.description||(typeof m.status==='string'&&m.status)||(final?'Final':live?'In progress':'Scheduled'))};
      // An embedded primary can have a verified direct recap for the same game.
      // Never borrow another game's clip, a show, or an unbounded chapter.
      const trusted=final&&plan?.databaseAuthority&&plan.date===date&&plan.league===league&&
        plan.canonicalEventKey===key&&plan.catalogPlayableCount>0;
      const approved=trusted?[plan.primary,...(Array.isArray(plan.playable)?plan.playable:[])].filter(item=>
        item?.verifiedPlayable&&!item.externalOnly&&!item.hostedEpisode&&!item.hostedChapter&&
        item.mediaScope==='GAME'&&item.canonicalEventKey===key&&String(item.scoreEventId||item.eventId||item.matchId)===id&&
        !item.revoked&&!item.disabled&&item.runtimeCatalogState!=='FAILED'&&
        (!item.verifiedUntil||Date.parse(item.verifiedUntil)>Date.now())):[];
      const sources=approved.filter(p=>!p.youtubeId&&directURL(p.mediaUrl));
      g.tvCuts=approved;
      g.catalogTier=plan?.catalogTier;
      const first=sources[0];
      // Only switch resolutions for a verified copy of the very same media.
      const p=window.PocketLife?.gaming&&first?.mediaId&&sources.find(x=>
        x.mediaId===first.mediaId&&Number(x.height||x.videoHeight)===720)||first;
      if(p){
        g.alternate=sources.find(x=>directURL(x.mediaUrl)!==directURL(p.mediaUrl));
        g.url=directURL(p.mediaUrl);
        const media=new URL(g.url);
        g.clipId=key+'|'+media.origin+media.pathname;
        g.time=Number(p.durationSeconds||p.duration)||0;
        g.img=/^https:\/\//i.test(p.thumbnail)?p.thumbnail:'';
        g.source=p.sourceLabel||p.provider||p.source||league;
        g.tier=({BLUE:'Highlights',GREEN:'Recap',PURPLE:'Extended',EXTENDED:'Extended',GOLD:'Commentary'})[p.recapTier||p.tier||(p===plan.primary?plan.catalogTier:'')]||'Recap';
      }
      list.push(g);
    }
  }
  return list;
}
// Native lazy loading can fetch an entire day's logos on first open.
// Start only the visible rows and the next matchup below the fold.
const crests=new IntersectionObserver(entries=>{
  for(const {target,isIntersecting} of entries){
    if(!isIntersecting)continue;
    crests.unobserve(target);
    target.src=target.dataset.src;
  }
},{rootMargin:'0px 96px 96px'});
function team(name,logo,winner){
  const label=make('span',name);
  label.className=winner?'team winner':'team';
  if(/^https:\/\/a\.espncdn\.com\/i\/teamlogos\//i.test(logo)){
    const img=document.createElement('img');
    img.alt='';img.loading='lazy';img.fetchPriority='low';img.referrerPolicy='no-referrer';
    img.onerror=()=>img.remove();
    img.dataset.src=logo;
    crests.observe(img);
    label.prepend(img);
  }
  return label;
}
// Cards and the Games drawer use the same filtered slate. Only an explicit
// Play changes the active date/league queue, never a refresh or a filter.
const cards=$('cards'), ribbon=$('ribbon'), ticker=$('ticker'), volume=$('volume');
const skippedGames=new Set();
let queueLeague='',leagueFilter='', dayMessage='',lastUpdate=0;
// Date + matchup + media path distinguishes an updated clip for the same game.
// Discard query parameters so rotating CDN signatures never become history.
const historyPrefix='pocket.watched.v1.';
const watchedByDate=new Map();
function watchedSet(date){
  if(!watchedByDate.has(date)){
    let saved;
    try{saved=JSON.parse(localStorage.getItem(historyPrefix+date))}catch(_){}
    watchedByDate.set(date,new Set(Array.isArray(saved)?saved.filter(id=>typeof id==='string'):[]));
  }
  return watchedByDate.get(date);
}
function watched(g){return !!g.clipId&&watchedSet(g.date).has(g.clipId)}
const nightlyFor=g=>window.PocketShows?.chapterFor(g);
const playableGame=g=>!!(g.url||nightlyFor(g));
const gameMarker=g=>({date:g.date,key:g.key,clipId:'tv-game:'+g.key});
function seenGame(g){
  const chapter=nightlyFor(g);
  return watched(gameMarker(g))||watched(g)||!!chapter&&watched(chapter);
}
function setWatched(date,clips,done){
  const ids=watchedSet(date);
  for(const g of clips){
    if(g.date!==date||!g.clipId)continue;
    if(done)ids.add(g.clipId);else ids.delete(g.clipId);
  }
  try{
    if(ids.size)localStorage.setItem(historyPrefix+date,JSON.stringify([...ids]));
    else localStorage.removeItem(historyPrefix+date);
  }catch(_){/* Keep session history if the browser blocks storage. */}
  if(clips.some(g=>g.key||g.clip))drawRows();
}
window.addEventListener('storage',event=>{
  if(event.key===null)watchedByDate.clear();
  else if(event.key.startsWith(historyPrefix))watchedByDate.delete(event.key.slice(historyPrefix.length));
  else return;
  drawRows();
});
function restartDay(clips,league){
  if(!clips.length)return;
  skippedGames.clear();
  setWatched(clips[0].date,clips.concat(clips.map(nightlyFor).filter(Boolean),clips.map(gameMarker)),false);
  selectedByUser=true;
  queueLeague=league;
  games=clips;
  select(0);
  window.PocketTV?.manual();
  if(queue.open)drawer(false,desk);
}
$('restartDay').onclick=()=>restartDay(visibleGames().filter(playableGame),leagueFilter);
$('restartFinished').onclick=()=>restartDay(games,queueLeague);
function rankGames(slate){return window.PocketLife?.rank(slate)||slate}
function visibleGames(){
  return leagueFilter?rows.filter(g=>g.league===leagueFilter):rows;
}
function syncLeagues(){
  const leagues=[...new Set(rows.map(g=>g.league))];
  if(leagueFilter&&!leagues.includes(leagueFilter))leagues.unshift(leagueFilter);
  for(const picker of [$('league'),$('drawerLeague')]){
    picker.replaceChildren(new Option('All leagues',''),...leagues.map(l=>new Option(l,l)));
    picker.value=leagueFilter;
  }
}
function chooseLeague(e){
  leagueFilter=e.target.value;
  $('league').value=$('drawerLeague').value=leagueFilter;
  $('rows').scrollTop=cards.scrollLeft=0;
  drawRows();
}
$('league').onchange=$('drawerLeague').onchange=chooseLeague;
function openStats(g,trigger){
  window.PocketDetails.open(g,trigger);
  reveal();
}
function watch(g,e){
  const playable=rankGames(visibleGames().filter(playableGame));
  const next=playable.indexOf(g);
  if(next<0)return;
  selectedByUser=true;
  queueLeague=leagueFilter;
  skippedGames.clear();
  games=playable;
  select(next);
  window.PocketTV?.manual();
  if(queue.open)drawer(false,e.detail?desk:list);
}
function currentGame(){return stage()?stage().game:games[pos]}
function markCurrent(follow=false){
  window.PocketDetails?.sync();
  const current=currentGame();
  for(const row of document.querySelectorAll('.match,.score-card')){
    const selected=!!current&&rowsDate===current.date&&row.dataset.key===current.key;
    row.setAttribute('aria-current',String(selected));
    const action=row.querySelector('strong[data-label]');
    if(action)action.lastChild.textContent=selected?'Current':action.dataset.label;
    if(selected&&follow&&!ribbon.hidden&&row.classList.contains('score-card')){
      const card=row.getBoundingClientRect(),strip=cards.getBoundingClientRect();
      if(card.left<strip.left||card.right>strip.right)
        row.scrollIntoView({block:'nearest',inline:'center'});
    }
  }
}
function scoreEntry(g,compact){
  const entry=make('div',''),main=make('button',''),details=make('button','');
  entry.className=compact?'score-card':'match';
  entry.dataset.key=g.key;
  const matchup=g.away+' at '+g.home;
  const nightly=window.PocketShows?.scoreAction(g);
  const status=make('span',g.live?'Live · '+g.status:g.status);
  if(g.live)status.className='live';
  const summary=make('span','');
  summary.className='summary';
  if(compact)summary.append(make('b',g.league));
  summary.append(status);
  const homeWins=g.final&&g.x!==''&&g.y!==''&&+g.y>+g.x;
  const awayWins=g.final&&g.x!==''&&g.y!==''&&+g.x>+g.y;
  const awayScore=make('span',g.x),homeScore=make('span',g.y);
  awayScore.className=awayWins?'score winner':'score';
  homeScore.className=homeWins?'score winner':'score';
  main.className='score-action';
  main.append(summary,team(compact?g.shortAway:g.away,g.awayLogo,awayWins),awayScore,
    team(compact?g.shortHome:g.home,g.homeLogo,homeWins),homeScore);
  if(g.url||nightly){
    const seen=seenGame(g),seconds=nightlyFor(g)?.seconds||g.time;
    const action=make('strong','');
    action.dataset.label=compact?'':seen?'Watched':seconds>0?duration(seconds):'Play';
    action.innerHTML=icon(seen?'<path d="M2 12l3-3 5 5L19 4l3 3-12 13z"/>':playMark);
    action.append(document.createTextNode(action.dataset.label));
    if(compact)main.append(action);
    else summary.append(action);
    main.title=nightly?nightly.title:(seen?'Replay ':'Play ')+matchup+' · '+g.tier+' · '+g.source;
    main.onclick=e=>watch(g,e);
  }else{
    main.title='Game stats · '+matchup;
    main.setAttribute('aria-haspopup','dialog');
    main.onclick=()=>openStats(g,main);
  }
  main.setAttribute('aria-label',[nightly?'Play '+nightlyFor(g).source:g.url?(watched(g)?'Replay watched game':'Play'):'Game stats',g.league,g.away,g.x,g.home,g.y,status.textContent].join(' '));
  details.className='game-stats';
  details.title='Stats · '+matchup;
  details.setAttribute('aria-label',details.title);
  details.setAttribute('aria-haspopup','dialog');
  details.innerHTML=icon('<path d="M4 19h16M6 15v-4m6 4V5m6 10V8"/>');
  details.onclick=()=>openStats(g,details);
  entry.append(main,details);
  if(nightly)entry.insertBefore(nightly,details);
  if(!compact)window.PocketLife?.gameTools(entry,g);
  return entry;
}
function drawEntries(container,slate,compact){
  const active=document.activeElement;
  const focusKey=container.contains(active)&&active.closest('[data-key]')?.dataset.key;
  const fragment=document.createDocumentFragment();
  let league='',restore;
  for(const g of slate){
    if(!compact&&g.league!==league){
      league=g.league;
      fragment.append(make('h3',league));
    }
    const entry=scoreEntry(g,compact);
    if(focusKey===g.key)restore=entry.querySelector(active.classList.contains('game-stats')?'.game-stats':
      active.classList.contains('nightly-play')?'.nightly-play':'.score-action')||entry.querySelector('.score-action');
    fragment.append(entry);
  }
  if(compact&&!slate.length){
    const message=make('button',dayMessage||'No games · Choose another date');
    message.onclick=()=>drawer(true);
    fragment.append(message);
  }
  container.replaceChildren(fragment);
  if(focusKey)(restore||container).focus({preventScroll:true});
}
function drawRows(){
  const slate=visibleGames();
  if((!ribbon.hidden||queue.open&&!$('schedule').hidden)&&(!leagueFilter||leagueFilter==='NBA'))
    void window.PocketShows?.linkScores(rows);
  const ready=slate.filter(playableGame),seen=ready.filter(seenGame).length;
  $('restartDay').hidden=!seen;
  $('restartDay').title='Replay '+(leagueFilter||'all')+' recaps for '+pretty(rowsDate);
  $('status').textContent=dayMessage||(slate.length
    ? seen?(ready.length-seen)+' unwatched · '+seen+' watched'
      :slate.length+(slate.length===1?' game':' games')+' · '+ready.length+' ready to play'
    : 'No games for '+pretty(rowsDate)+'.');
  crests.disconnect();
  if(queue.open&&!$('schedule').hidden)drawEntries($('rows'),slate,false);
  if(!ribbon.hidden)drawEntries(cards,slate,true);
  markCurrent();
  updateArrows();
}
function updateArrows(){
  $('earlier').disabled=cards.scrollLeft<=1;
  $('later').disabled=cards.scrollLeft+cards.clientWidth>=cards.scrollWidth-1;
}
function scrollScores(direction){
  cards.scrollBy({left:direction*Math.max(140,cards.clientWidth-80),
    behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth'});
}
$('earlier').onclick=()=>scrollScores(-1);
$('later').onclick=()=>scrollScores(1);
cards.onscroll=updateArrows;
cards.addEventListener('wheel',e=>{
  if(e.ctrlKey||e.shiftKey||Math.abs(e.deltaX)>=Math.abs(e.deltaY)||cards.scrollWidth<=cards.clientWidth)return;
  e.preventDefault();
  cards.scrollLeft+=e.deltaY*(e.deltaMode===1?18:e.deltaMode===2?cards.clientWidth:1);
},{passive:false});
new ResizeObserver(()=>{
  updateArrows();
  if(stage()?.game&&desk.querySelector('dialog[open]'))markCurrent(true);
}).observe(cards);
$('ribbonDate').onclick=()=>drawer(true);
$('stats').onclick=()=>{
  const game=currentGame();
  if(game)openStats(game,$('stats'));
};
function scheduleRefresh(){
  clearTimeout(refreshTimer);
  if(!window.PocketTV?.enabled&&!document.hidden&&!requested&&rowsDate===day()&&(queue.open||!ribbon.hidden||!ticker.hidden||!games.length))
    refreshTimer=setTimeout(()=>loadDay(rowsDate),Math.max(1000,
      (queue.open?60000:window.PocketLife?.gaming?180000:document.hasFocus()?60000:120000)-(Date.now()-lastUpdate)));
}
// Resolve the preferred source before starting an NBA game, even if its date
// is not being browsed. Never replace a running recap with a late response.
async function prepareSlate(slate){
  const lookup=window.PocketShows?.linkScores(slate);
  if(lookup){
    let timeout;
    try{await Promise.race([lookup,new Promise(done=>{timeout=setTimeout(done,4000)})])}
    finally{clearTimeout(timeout)}
  }
  return slate;
}
async function fetchSlate(date,signal){
  // Let scores and chapter metadata travel together on startup. The catalog
  // combines simultaneous requests. No video is loaded until game selection.
  if(!games.length&&!selectedByUser&&(!leagueFilter||leagueFilter==='NBA'))
    void window.SBB_HOSTED_CATALOG?.list(date,'day','NBA',{background:true}).catch(()=>{});
  for(let attempt=0;attempt<3;attempt++){
    const r=await fetch('/api/ribbon-snapshot?date='+date,{signal,cache:'no-store',priority:'high'});
    if(!r.ok)throw Error('Scores unavailable.');
    const data=r.status===202?null:await r.json();
    if(data&&!data.pending)return prepareSlate(readDay(data,date));
    if(attempt<2)await new Promise(resolve=>setTimeout(resolve,600*(attempt+1)));
  }
  throw Error('Scores are still updating.');
}
function labelDate(date){
  $('day').value=date;
  $('today').setAttribute('aria-pressed',String(date===day()));
  $('yesterday').setAttribute('aria-pressed',String(date===day(-1)));
  $('ribbonDate').textContent=date===day()?'Today':new Date(date+'T12:00:00').toLocaleDateString('en-US',{month:'short',day:'numeric'});
}
let calendarToday=day(),midnightTimer;
function syncCalendar(){
  clearTimeout(midnightTimer);
  const now=day(),follow=rowsDate===calendarToday;
  if(now!==calendarToday){
    calendarToday=now;
    if(follow)void loadDay(now);
    else labelDate(rowsDate);
  }
  // Recompute local midnight after every rollover, including DST changes.
  const midnight=new Date();
  midnight.setHours(24,0,0,100);
  midnightTimer=setTimeout(syncCalendar,Math.max(100,midnight-Date.now()));
  scheduleRefresh();
}
async function loadDay(date,initial=false,snapshot=null){
  if(!/^\d{4}-\d{2}-\d{2}$/.test(date))return;
  const seq=++requestId;
  requested?.abort();clearTimeout(refreshTimer);
  const controller=requested=new AbortController(),timeout=setTimeout(()=>controller.abort(),22000);
  lastUpdate=Date.now();
  labelDate(date);
  if(date!==rowsDate){
    rows=[];rowsDate=date;syncLeagues();
    $('rows').scrollTop=cards.scrollLeft=0;
  }
  dayMessage='Loading '+pretty(date)+'…';
  if(!rows.length)drawRows();
  if(!games.length&&!stage())$('notice').textContent='Finding recaps…';
  try{
    try{
      const next=snapshot||await fetchSlate(date,controller.signal);
      if(seq!==requestId)return;
      rows=next;dayMessage='';
      window.PocketTicker?.scores(next,date);
      syncLeagues();
    }catch(_){
      if(seq!==requestId)return;
      dayMessage='Could not update '+pretty(date)+'. Try Refresh.';
    }
    drawRows();
    stage()?.refreshScores();
    if(!games.length&&!selectedByUser&&!stage()){
      let playable=rankGames(visibleGames().filter(playableGame));
      // Keep today's live scores visible when yesterday owns the latest recap.
      if(!playable.length&&initial&&date===day()&&!leagueFilter&&!controller.signal.aborted){
        const previous=await fetchSlate(day(-1),controller.signal).catch(()=>[]);
        if(seq!==requestId||selectedByUser||leagueFilter)return;
        playable=rankGames(previous.filter(playableGame));
      }
      if(playable.length&&!stage()){
        queueLeague=leagueFilter;
        games=playable;
        const first=games.findIndex(g=>!seenGame(g));
        if(first>=0)select(first);
        else{
          select(games.length-1,false);
          caughtUp();
        }
      }
    }
  }finally{
    clearTimeout(timeout);
    if(seq===requestId){
      requested=null;lastUpdate=Date.now();
      if(!games.length&&!stage()&&!selectedByUser){
        $('notice').textContent='Open Games to find a recap.';
        if(initial&&!selectedByUser&&!desk.querySelector('dialog[open]'))drawer(true);
      }
      scheduleRefresh();
    }
  }
}
function preference(key,fallback){
  try{return localStorage.getItem('pocket.'+key)??fallback}catch(_){return fallback}
}
function save(key,value){
  try{localStorage.setItem('pocket.'+key,String(value))}catch(_){}
}
let dragging=false,tabbing=false,touchWake=false,mouseActive=false;
const controls=desk.querySelector('.chrome'),transport=desk.querySelector('.transport');
const idleTimers=new Map();
function canFade(){
  return (!paused()||desk.classList.contains('watch-pane'))&&!loading&&!$('notice').textContent&&$('showActions').hidden&&
    !desk.querySelector('dialog[open]');
}
function armFade(panel){
  clearTimeout(idleTimers.get(panel));
  if(panel.hidden||!canFade())return;
  const scores=panel===ribbon;
  idleTimers.set(panel,setTimeout(()=>{
    if(!canFade()||panel.hidden||(!scores&&dragging))return;
    if(tabbing&&panel.contains(document.activeElement))return;
    if(!scores){
      const up=$('upNext');
      if(tabbing&&up.contains(document.activeElement)||mouseActive&&up.matches(':hover'))return;
    }
    // For direct video the chrome fills the picture. Only the transport
    // and its buttons count as hovering over the controls.
    const hit=scores||desk.classList.contains('embedded')?panel:transport;
    if(mouseActive&&(hit.matches(':hover')||!scores&&controls.querySelector('button:hover')))return;
    if(!scores)$('upNext').hidden=true;
    desk.classList.add(scores?'scores-idle':'clean');
  },1200));
}
// Keep hidden panels hidden across source changes and score refreshes.
// A paused or blocked player still needs actionable controls.
function syncChrome(){
  const state=stage()?.state;
  if(!desk.querySelector('dialog[open]')&&
     (!$('showActions').hidden||['blocked','unavailable','ended','paused'].includes(state))){
    reveal(controls);
  }else if(!desk.classList.contains('clean'))armFade(controls);
  if(!desk.classList.contains('scores-idle'))armFade(ribbon);
}
function reveal(only){
  if(only!==ribbon){
    if(desk.classList.contains('clean')){desk.classList.remove('clean');clock()}
    armFade(controls);
  }
  if(only!==controls){
    if(desk.classList.contains('scores-idle'))desk.classList.remove('scores-idle');
    armFade(ribbon);
  }
}
for(const [handle,panel] of [[$('wakeScores'),ribbon],[$('wakeControls'),controls]]){
  // Mouse movement is handled on the desk. A resize can fire pointerenter
  // against a stationary pointer when the next video mounts its iframe.
  handle.onclick=e=>{
    reveal(panel);
    if(!e.detail){
      tabbing=true;
      (panel===ribbon?cards:desk.classList.contains('watch-pane')?$('returnGame'):$('play')).focus({preventScroll:true});
    }
  };
  panel.onpointerleave=()=>armFade(panel);
}
transport.onpointerleave=$('upNext').onpointerleave=()=>armFade(controls);
function setPanel(panel,button,shown){
  panel.hidden=!shown;
  button.setAttribute('aria-pressed',String(shown));
  if(panel===ribbon){
    if(shown){drawRows();markCurrent(true)}
    else cards.replaceChildren();
    scheduleRefresh();
  }else{
    panel.dispatchEvent(new Event('ticker-visibility'));
  }
}
for(const [panel,button,defaultOn] of [[ribbon,$('scores'),innerHeight>=480&&innerWidth>=640],[ticker,$('news'),innerHeight>=460]]){
  setPanel(panel,button,preference(panel.id,String(defaultOn))==='true');
  button.onclick=()=>{
    setPanel(panel,button,panel.hidden);
    save(panel.id,!panel.hidden);
    reveal();
  };
}
let opener=list;
function browse(shows){
  window.PocketLife?.hidePanes();
  $('schedule').hidden=shows;
  $('shows').hidden=!shows;
  $('gamesTab').setAttribute('aria-pressed',String(!shows));
  $('showsTab').setAttribute('aria-pressed',String(shows));
  list.setAttribute('aria-expanded',String(!shows));
  $('programs').setAttribute('aria-expanded',String(shows));
  if(shows)window.PocketShows.open();
  else{
    window.PocketShows.close();
    drawRows();
  }
}
function drawer(on,returnFocus=opener,shows=false){
  if(on===queue.open)return;
  if(on){
    opener=shows?$('programs'):list;
    queue.hidden=false;
    queue.showModal();
    browse(shows);
  }else{
    window.PocketShows.close();
    queue.close();
    queue.hidden=true;
    list.setAttribute('aria-expanded','false');
    $('programs').setAttribute('aria-expanded','false');
    returnFocus.focus({preventScroll:true});
  }
  reveal();scheduleRefresh();
}
$('programs').onclick=()=>drawer(true,null,true);
$('gamesTab').onclick=()=>browse(false);
$('showsTab').onclick=()=>{if($('shows').hidden)browse(true)};
queue.oncancel=e=>{e.preventDefault();drawer(false)};
queue.onclick=e=>{if(e.target===queue)drawer(false)};
desk.addEventListener('close',e=>{
  tickClock();
  if(e.target.hasAttribute('data-preview'))syncChrome();
  else reveal();
},true);
let loudness=Math.min(100,Math.max(1,Number(preference('volume',100))||100));
function audioUI(){
  const value=v.muted?0:Math.round(v.volume*100);
  volume.value=value;
  volume.title='Volume · '+value+'%';
  volume.setAttribute('aria-valuetext',value+'%');
  volume.style.setProperty('--percent',value+'%');
  $('mute').title=(v.muted?'Unmute':'Mute')+' (M)';
  $('mute').setAttribute('aria-label',v.muted?'Unmute':'Mute');
  $('mute').innerHTML=icon('<path d="M3 9h4l5-4v14l-5-4H3z"/>'+(v.muted?'<path d="m16 9 6 6m0-6-6 6"/>':'<path d="M16 8q4 4 0 8m3-11q7 7 0 14"/>'));
}
function setAudio(value){
  value=Math.max(0,Math.min(100,value));
  // Zero mutes without discarding the last audible level.
  if(value>0){loudness=value;v.volume=value/100;save('volume',value)}
  v.muted=!value;
  stage()?.setAudio(v.volume,v.muted);
  audioUI();reveal(controls);
}
v.volume=loudness/100;
v.muted=true;
audioUI();
$('mute').onclick=()=>setAudio(v.muted?loudness:0);
volume.oninput=()=>setAudio(+volume.value);
function ui(){
  const show=stage()?.inGameQueue?null:stage(),playing=!paused();
  const tv=window.PocketTV?.enabled;
  $('play').innerHTML=icon(playing?'<path d="M6 4h4v16H6zM14 4h4v16h-4z"/>':playMark);
  const label=show||games.length?(playing?'Pause':'Play'):'Browse games';
  $('play').title=label+' (Space)';
  $('play').setAttribute('aria-label',label);
  $('prev').disabled=tv?!window.PocketTV.previous:show?!show.hasPrevious:!games.length;
  $('next').disabled=tv?false:show?!show.hasNext:!games.length;
  for(const [id,prefix,key] of [['prev','Previous','←'],['next','Next','→']]){
    const text=prefix+(tv?' on TV':show?' show':' game');
    $(id).setAttribute('aria-label',text);
    $(id).title=text+' ('+key+')';
  }
  syncChrome();
}
function clock(){
  const show=stage();
  const total=show?show.duration:Number.isFinite(v.duration)?v.duration:games[pos]?.time||0;
  const t=show?show.time:v.currentTime||0;
  const seekable=show?null:v.seekable;
  range.disabled=!total||(show?!show.seekable:!seekable.length||seekable.end(seekable.length-1)<=0);
  if(+range.max!==(total||1))range.max=total||1;
  const at=duration(t),end=duration(total);
  if($('at').textContent!==at||$('end').textContent!==end||!range.hasAttribute('aria-valuetext')){
    range.setAttribute('aria-valuetext',at+' of '+end);
    $('at').textContent=at;$('end').textContent=end;
  }
  range.value=t;
  range.style.setProperty('--percent',Math.min(100,t/(total||1)*100)+'%');
}
// Skip repainting a hidden seek bar. reveal() synchronizes it before display.
function tickClock(){
  if(!document.hidden&&!desk.classList.contains('clean')&&!desk.querySelector('dialog[open]'))clock();
}
// A delayed timer can run before a queued 'playing' event after heavy load.
// Only time out a stream that still has no frames or progress to play.
function watchBuffer(video,stalled){
  const at=video.currentTime;
  return setTimeout(()=>{
    if(video.ended||video.paused||video.readyState>=3||video.currentTime>at+.1)return;
    stalled();
  },20000);
}
// Repeated waiting events and a ready decoder do not prove forward progress.
function monitorProgress(video,stalled){
  let last=performance.now(),at=video.currentTime,since=last;
  function reset(){since=last=performance.now();at=video.currentTime}
  const events=['seeking','seeked','play','pause','loadstart','ended'];
  for(const name of events)video.addEventListener(name,reset);
  document.addEventListener('visibilitychange',reset);
  const timer=setInterval(()=>{
    const now=performance.now();
    if(video.paused||video.ended||document.hidden||now-last>5000||Math.abs(video.currentTime-at)>.08){reset();return}
    last=now;
    if(now-since>=15000){reset();stalled()}
  },1500);
  return ()=>{
    clearInterval(timer);
    for(const name of events)video.removeEventListener(name,reset);
    document.removeEventListener('visibilitychange',reset);
  };
}
let retries=0,pendingTime=0,alternate=false;
monitorProgress(v,()=>{if(!stage()&&v.hasAttribute('src'))fail()});
function fail(){
  if(stage()||window.PocketTV?.waiting)return;
  const g=games[pos],own=++serial;
  clearTimeout(watchdog);
  if(g?.url&&(retries===0||g.alternate&&!alternate)){
    pendingTime=v.currentTime||pendingTime;
    retries++;
    if(retries>1){
      alternate=true;
      pendingTime=0;
    }
    loading=true;
    v.pause();
    $('notice').textContent=alternate?'Trying another recap for this game…':'Reconnecting…';
    watchdog=setTimeout(()=>{
      if(own!==serial||stage()||games[pos]!==g)return;
      v.removeAttribute('src');v.load();
      play(true);
    },600);
    return;
  }
  if(window.PocketTV?.failed())return;
  retries=0;alternate=false;
  clearTimeout(watchdog);loading=false;v.pause();ui();
  $('notice').textContent='Recap unavailable. Press Play to retry or choose another game.';
  reveal(controls);
}
function play(direct=false){
  cancelBoundary();
  if(!games.length){drawer(true);return}
  const g=games[pos];
  const chapter=!direct&&!v.hasAttribute('src')&&nightlyFor(g);
  if(chapter){
    PocketStage.startGame(g,chapter);
    return;
  }
  if(!g.url){fail();return}
  const own=++serial;
  if(!v.hasAttribute('src')||v.error)v.src=alternate?directURL(g.alternate.mediaUrl):g.url;
  loading=true;$('notice').textContent='Loading recap…';
  clearTimeout(watchdog);
  watchdog=watchBuffer(v,()=>{if(own===serial&&loading&&!stage())fail()});
  v.play().catch(err=>{
    if(own!==serial||err.name==='AbortError'&&v.paused)return;
    if(err.name==='NotAllowedError'){pause();$('notice').textContent='Press Play to start.';reveal(controls)}
    else fail();
  });
}
function pause(){
  cancelBoundary();
  serial++;clearTimeout(watchdog);loading=false;v.pause();$('notice').textContent='';ui();
}
function toggle(){
  if(window.PocketTV?.waiting)PocketTV.move();
  else if(stage())stage().toggle();
  else if(v.paused)play();
  else{pause();reveal(controls)}
}
function select(n,start=true,at=0,direct=false){
  if(!games.length)return;
  stage()?.leave();
  window.PocketLife?.change();
  retries=0;pendingTime=at;alternate=false;
  pos=(n+games.length)%games.length;
  const g=games[pos];pause();v.removeAttribute('src');v.load();
  $('cover').style.opacity=1;
  if(g.img)$('cover').src=g.img;else $('cover').removeAttribute('src');
  paintGame(g);
  clock();
  if(start&&at&&!direct&&nightlyFor(g)){pendingTime=0;PocketStage.startGame(g,nightlyFor(g),at)}
  else if(start)play(direct);
}
function paintGame(g){
  $('title').replaceChildren(document.createTextNode(g.away+' '),make('span','at'),document.createTextNode(' '+g.home));
  const date=make('time',pretty(g.date));
  date.dateTime=g.date;
  $('tag').replaceChildren(make('b',g.league),make('span',(g.source===g.league?'':g.source+' ')+g.tier),date);
  $('count').textContent=(pos+1)+' of '+games.length;
  $('stats').hidden=false;
  markCurrent(true);
}
function fullscreen(){
  if(document.fullscreenElement)document.exitFullscreen().catch(()=>{});
  else desk.requestFullscreen?.().catch(()=>{});
}
$('full').onclick=fullscreen;
$('full').hidden=!document.fullscreenEnabled;
document.onfullscreenchange=()=>{
  const full=!!document.fullscreenElement;
  const label=full?'Exit fullscreen':'Fullscreen';
  $('full').setAttribute('aria-label',label);
  $('full').title=label+' (F)';
  $('full').innerHTML=icon(full?'<path d="M9 3v6H3m12-6v6h6M9 21v-6H3m12 6v-6h6"/>':'<path d="M3 9V3H9M15 3h6v6M21 15v6H15M3 15v6H9"/>');
};
v.onplaying=()=>{
  if(stage()){v.pause();return}
  clearTimeout(watchdog);loading=false;$('cover').style.opacity=0;$('notice').textContent='';ui();
};
v.onwaiting=()=>{
  if(!stage()&&!v.paused){
    loading=true;$('notice').textContent='Buffering…';
    clearTimeout(watchdog);watchdog=watchBuffer(v,()=>{if(loading&&!stage())fail()});
  }
};
v.onpause=()=>{clock();ui()};
v.onplay=ui;v.ontimeupdate=tickClock;v.onloadedmetadata=()=>{
  if(!stage()&&pendingTime>0&&Number.isFinite(v.duration)){
    if(pendingTime<v.duration-.25)v.currentTime=pendingTime;
    pendingTime=0;
  }
  clock();
};v.oncanplay=clock;
// Browsing scores does not change what Next means. Commit a new play queue
// only after the next date has a verified recap in the selected league.
let boundary=null;
function cancelBoundary(){
  boundary?.abort();
  boundary=null;
  $('finish').hidden=true;
}
function step(direction){
  if(window.PocketTV?.enabled){window.PocketTV.move(direction);return}
  if(stage()?.inGameQueue)stage().leave();
  else if(stage()){stage().step(direction);return}
  if(!games.length||boundary)return;
  let n=pos+direction;
  // Previous and explicit score selections are intentional replays.
  while(n>=0&&n<games.length&&(!playableGame(games[n])||direction>0&&seenGame(games[n])))n+=direction;
  if(n>=0&&n<games.length){select(n);return}
  void changePlaybackDay(direction);
}
function showFinish(message,retry){
  $('notice').textContent=message;
  $('restartFinished').hidden=!games.some(seenGame);
  $('finish').hidden=false;
  $('checkAgain').onclick=retry;
  reveal(controls);
}
function caughtUp(){
  showFinish(queueLeague?'Caught up on '+queueLeague+' recaps.':'You’re caught up.',()=>step(1));
}
async function changePlaybackDay(direction,browseOnly=false){
  const current=games[pos];
  const priorMessage=$('notice').textContent,priorRetry=$('checkAgain').onclick;
  pause();
  const request=boundary=new AbortController();
  const timeout=setTimeout(()=>request.abort(),22000);
  const {signal}=request;
  const allowed=g=>playableGame(g)&&(!queueLeague||g.league===queueLeague);
  const retry=()=>changePlaybackDay(direction,browseOnly);
  try{
    $('notice').textContent=direction>0?'Checking for more recaps…':'Finding earlier recaps…';
    // Late games can finish while the viewer watches an older lineup.
    if(direction>0){
      const fresh=await fetchSlate(current.date,signal);
      if(request!==boundary)return;
      const existing=new Set(games.map(g=>g.key));
      const extra=fresh.filter(g=>allowed(g)&&!seenGame(g)&&!existing.has(g.key)&&!skippedGames.has(g.date+g.key));
      if(!queue.open&&rowsDate===current.date&&!requested)loadDay(current.date,false,fresh);
      if(extra.length){
        const next=games.length;
        games.push(...extra);
        select(next);
        return;
      }
    }
    const today=day();
    let date=shiftDay(current.date,direction);
    // Use the board's cached weekly snapshots across dark days. A missing
    // date is unknown, so check it directly before skipping past it.
    while(date<=today&&request===boundary){
      signal.throwIfAborted();
      let snapshots={};
      const span=direction<0?6:Math.min(6,Math.round((Date.parse(today)-Date.parse(date))/86400000));
      if(span>0){
        const range=direction>0?'past=0&future='+span:'past='+span+'&future=0';
        const url='/api/ribbon-snapshot/bundle?center='+date+'&'+range;
        try{
          const res=await fetch(url,{signal,cache:'no-store'});
          if(res.ok)snapshots=(await res.json()).snapshots||{};
        }catch(_){signal.throwIfAborted()}
      }
      for(let i=0;i<=span;i++,date=shiftDay(date,direction)){
        signal.throwIfAborted();
        let slate;
        try{slate=await prepareSlate(readDay(snapshots[date],date))}catch(_){slate=await fetchSlate(date,signal)}
        if(request!==boundary)return;
        const playable=rankGames(slate.filter(allowed));
        const first=direction>0?playable.findIndex(g=>!seenGame(g)):playable.length-1;
        if(first<0)continue;
        if(browseOnly){
          leagueFilter=queueLeague;
          void loadDay(date,false,slate);
          drawer(true);
          showFinish(priorMessage,priorRetry);
          return;
        }
        if(!queue.open&&!requested&&(rowsDate===current.date||rowsDate===date))void loadDay(date,false,slate);
        games=playable;
        select(first);
        return;
      }
      if(direction<0){
        showFinish('No earlier recaps in the previous week.',retry);
        if(browseOnly){void loadDay(shiftDay(current.date,-1));drawer(true)}
        return;
      }
    }
    if(request===boundary)caughtUp();
  }catch(_){
    if(request===boundary)showFinish('Could not check for more recaps.',retry);
  }finally{
    clearTimeout(timeout);
    if(request===boundary)boundary=null;
  }
}
$('older').onclick=()=>changePlaybackDay(-1,true);
v.onended=()=>{
  const current=games[pos];
  if(stage()||!current||!v.ended||v.currentSrc!==(alternate?directURL(current.alternate.mediaUrl):current.url))return;
  window.PocketLife?.finished();
  setWatched(current.date,[current],true);
  if(window.PocketTV?.enabled)PocketTV.complete(v.duration);else step(1);
};
v.onerror=()=>{if(!stage()&&v.hasAttribute('src')&&v.error)fail()};
$('cover').onerror=()=>{$('cover').style.opacity=0};
$('list').onclick=()=>drawer(true);$('close').onclick=()=>drawer(false);
$('next').onclick=()=>step(1);$('prev').onclick=()=>step(-1);$('play').onclick=toggle;
$('day').onchange=()=>{
  if($('day').value)void loadDay($('day').value);
  else $('day').value=rowsDate;
};
$('today').onclick=()=>loadDay(day());$('yesterday').onclick=()=>loadDay(day(-1));
$('retry').onclick=()=>loadDay(rowsDate||day());
for(const button of document.querySelectorAll('[data-days]'))
  button.onclick=()=>loadDay(shiftDay(rowsDate||day(),Number(button.dataset.days)));
document.onvisibilitychange=()=>{syncCalendar();if(!document.hidden)tickClock()};
range.oninput=()=>{
  if(stage()){stage().seek(+range.value);reveal(controls);return}
  if(boundary||!$('finish').hidden){cancelBoundary();$('notice').textContent=''}
  if(v.readyState)v.currentTime=+range.value;
  reveal(controls);
};
desk.addEventListener('pointerdown',e=>{
  tabbing=false;
  mouseActive=e.pointerType==='mouse';
  touchWake=e.pointerType==='touch'&&(desk.classList.contains('clean')||
    desk.classList.contains('scores-idle')&&e.clientY<48);
  if(e.target===range||e.target===volume)dragging=true;
  if(e.pointerType!=='touch'||dragging)reveal(ribbon.contains(e.target)?ribbon:controls);
});
document.onpointerup=document.onpointercancel=()=>{if(dragging){dragging=false;reveal(controls)}};
desk.onpointermove=e=>{
  if(e.pointerType==='touch'||e.target.closest('dialog,#boxEdge,#ticker'))return;
  mouseActive=true;
  const top=!ribbon.hidden&&!dragging&&(ribbon.contains(e.target)||e.target===$('wakeScores')||e.clientY<=20);
  reveal(top?ribbon:controls);
};
desk.onfocusin=e=>{
  // Redrawing rows can restore focus behind the collapsed ribbon.
  if(!tabbing)return;
  if(ribbon.contains(e.target))reveal(ribbon);
  else if(controls.contains(e.target))reveal(controls);
};
desk.onclick=e=>{
  // The control may have replaced its icon while handling the click.
  // Use the original path so that click never toggles playback a second time.
  if(e.composedPath().some(node=>node.matches?.('button,dialog,input,a,select,#ticker,#ribbon,nav')))return;
  if(window.PocketLife?.videoTap(e,touchWake))return;
  if(touchWake&&e.pointerType==='touch'){touchWake=false;reveal()}
  else toggle();
};
document.onkeydown=e=>{
  if(e.altKey||e.ctrlKey||e.metaKey||e.defaultPrevented)return;
  if(e.code==='Tab'){tabbing=true;reveal();return}
  if($('details').open){
    if(e.code==='KeyB'&&!e.repeat){e.preventDefault();if(!PocketDetails.pin())$('details').close()}
    return;
  }
  if(e.target.closest('select,input[type=date]')||desk.querySelector('dialog[open]:not(#queue)'))return;
  if(queue.open){
    if((e.code==='KeyG'||e.code==='KeyV')&&!e.repeat){e.preventDefault();drawer(false)}
    return;
  }
  if(desk.classList.contains('watch-pane')&&['Space','ArrowUp','ArrowDown','KeyM','KeyB'].includes(e.code))return;
  if(e.target.closest('input')&&e.key.startsWith('Arrow'))return;
  if(e.target.closest('#cards,#keyInfoTrack')&&e.key.startsWith('Arrow'))return;
  if(e.code==='Space'&&e.target.closest('button')&&!desk.classList.contains('clean'))return;
  if(e.repeat&&!['ArrowUp','ArrowDown'].includes(e.code))return;
  const action={Space:toggle,ArrowRight:()=>$('next').click(),ArrowLeft:()=>$('prev').click(),
    ArrowUp:()=>setAudio(+volume.value+5),ArrowDown:()=>setAudio(+volume.value-5),
    KeyS:()=>$('scores').click(),KeyT:()=>$('news').click(),KeyB:()=>$('stats').click(),
    KeyJ:()=>PocketLife.skip(-10),KeyL:()=>PocketLife.skip(10),
    KeyV:()=>PocketLife.openTV(),KeyW:()=>PocketLife.saveCurrent(),
    KeyM:()=>$('mute').click(),KeyG:()=>drawer(true),KeyF:fullscreen}[e.code];
  if(action){e.preventDefault();action();reveal()}
};
// Measure the last interval while a different app had focus. Browser counters
// are per video source. Discard samples across clip changes or a hidden window.
let awaySample=null;
function nativeVideo(){return stage()?stage().video:v}
function sampleAway(){
  scheduleRefresh();
  mouseActive=false;
  armFade(ribbon);armFade(controls);
  awaySample=null;
  const video=nativeVideo();
  if(document.hidden||!video||video.paused||!video.getVideoPlaybackQuality)return;
  awaySample={video,src:video.currentSrc,quality:video.getVideoPlaybackQuality()};
}
function sampleReturn(){
  scheduleRefresh();
  const sample=awaySample;
  awaySample=null;
  if(!sample||sample.video!==nativeVideo()||sample.src!==sample.video.currentSrc)return;
  const quality=sample.video.getVideoPlaybackQuality();
  const frames=quality.totalVideoFrames-sample.quality.totalVideoFrames;
  const dropped=quality.droppedVideoFrames-sample.quality.droppedVideoFrames;
  if(frames<100||dropped<0||dropped>frames)return;
  const report=$('performance');
  report.textContent='Last background sample · '+dropped+' of '+frames+' frames dropped ('+(100*dropped/frames).toFixed(1)+'%)';
  report.hidden=false;
}
window.addEventListener('blur',sampleAway);
window.addEventListener('focus',sampleReturn);
document.addEventListener('visibilitychange',()=>{awaySample=null});
ui();clock();
document.addEventListener('DOMContentLoaded',()=>{
  if(!window.PocketTV?.enabled&&!document.documentElement.classList.contains('immersive-player'))reveal();
  if(window.PocketLife)void PocketLife.boot();
  else void loadDay(day(),true);
  syncCalendar();
},{once:true});
