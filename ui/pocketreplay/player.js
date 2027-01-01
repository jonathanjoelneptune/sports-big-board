'use strict';
// This window owns only its own video. The board's date snapshots remain the
// authority for schedules, event identity and playable game assignments.
const $=id=>document.getElementById(id);
const v=document.querySelector('video'),range=$('scrub'),desk=$('desk');
const api=window.SBB_CONFIG.apiBase;
const icon=body=>'<svg viewBox="0 0 24 24" aria-hidden="true">'+body+'</svg>';
const duration=t=>Math.floor(t/60)+':'+String(Math.floor(t%60)).padStart(2,'0');
const make=(tag,text)=>{const el=document.createElement(tag);el.textContent=text;return el};
const queue=$('queue'),list=$('list');
const playMark='<path d="m6 3 14 9-14 9z"/>';
function day(offset=0){
  const d=new Date();
  d.setDate(d.getDate()+offset);
  return [d.getFullYear(),String(d.getMonth()+1).padStart(2,'0'),String(d.getDate()).padStart(2,'0')].join('-');
}
const pretty=date=>new Date(date+'T12:00:00').toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'});
let games=[],rows=[],pos=-1,idle,loading=false,serial=0,watchdog,requested=null,requestId=0,rowsDate='',refreshTimer,selectedByUser=false;
function directURL(value){
  try{
    const u=new URL(value);
    if(u.protocol==='https:'&&/\.(mp4|webm)$/i.test(u.pathname)&&!u.username&&!u.password)return u.href;
  }catch(_){}
  return '';
}
function readDay(data,date){
  if(!data?.ok||data.pending||data.date!==date||!data.scoreRowsByLeague)throw Error('Scores are still updating.');
  const list=[];
  for(const [league,matches] of Object.entries(data.scoreRowsByLeague)){
    if(!Array.isArray(matches))continue;
    for(const m of matches){
      const id=String(m?.eventId||m?.matchId||m?.id||'');
      if(!id)continue;
      const key=league+':'+id,plan=data.eventPlans?.[key],p=plan?.primary;
      const final=(m.completed===true||m.state?.completed===true)&&m.state?.completed!==false&&m.completed!==false;
      const scheduled=m.state?.status==='pre';
      const g={date,key,id,league,final,live:m.state?.status==='in',
        awayLogo:m.awayTeam?.logo,homeLogo:m.homeTeam?.logo,
        away:m.awayTeam?.name||m.awayTeam?.abbreviation||'Away',
        home:m.homeTeam?.name||m.homeTeam?.abbreviation||'Home',
        x:scheduled?'':String(m.awayTeam?.score??m.score?.awayScore??''),
        y:scheduled?'':String(m.homeTeam?.score??m.score?.homeScore??''),
        status:String(m.state?.description||m.status?.type?.description||(final?'Final':'Scheduled'))};
      // Exclude shows, collections and unbounded third-party embeds.
      if(final&&plan?.databaseAuthority&&plan.date===date&&plan.league===league&&plan.canonicalEventKey===key&&
         plan.catalogPlayableCount>0&&p?.verifiedPlayable&&!p.externalOnly&&!p.hostedEpisode&&!p.hostedChapter&&
         !p.youtubeId&&p.mediaScope==='GAME'&&p.canonicalEventKey===key&&String(p.scoreEventId||p.eventId||p.matchId)===id){
        g.url=directURL(p.mediaUrl);
        g.time=Number(p.durationSeconds||p.duration)||0;
        g.img=/^https:\/\//i.test(p.thumbnail)?p.thumbnail:'';
        g.source=p.sourceLabel||p.provider||p.source||league;
        g.tier=({BLUE:'Highlights',GREEN:'Recap',PURPLE:'Extended',EXTENDED:'Extended',GOLD:'Commentary'})[plan.catalogTier]||'Recap';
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
},{root:$('queue'),rootMargin:'0px 0px 96px'});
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
function markCurrent(){
  const current=games[pos];
  for(const row of $('rows').querySelectorAll('.match')){
    const selected=rowsDate===current?.date&&row.dataset.key===current.key;
    row.setAttribute('aria-current',String(selected));
    const action=row.querySelector('strong');
    if(action)action.lastChild.textContent=selected?'Current':action.dataset.label;
  }
}
function drawRows(){
  const container=$('rows'),focusKey=document.activeElement?.dataset.key;
  crests.disconnect();
  const fragment=document.createDocumentFragment();
  let league='',restore;
  for(const g of rows){
    if(g.league!==league){
      league=g.league;
      fragment.append(make('h3',league));
    }
    const row=document.createElement('button');
    row.className='match';row.disabled=!g.url;row.dataset.key=g.key;
    const summary=make('span',''),status=make('span',g.status);
    summary.className='summary';
    if(g.live){status.className='live';status.textContent='Live · '+g.status}
    summary.append(status);
    if(g.url){
      const action=make('strong','');
      action.dataset.label=g.time>0?duration(g.time):'Play';
      action.innerHTML=icon(playMark);
      action.append(document.createTextNode(action.dataset.label));
      summary.append(action);
      row.title='Play '+g.tier.toLowerCase()+' · '+g.source;
      row.setAttribute('aria-label',[g.away,g.x,g.home,g.y,g.status,row.title,action.dataset.label].join(' '));
    }else if(g.final)summary.append(make('span','No recap'));
    const awayWins=g.final&&+g.x>+g.y,homeWins=g.final&&+g.y>+g.x;
    const awayScore=make('span',g.x),homeScore=make('span',g.y);
    awayScore.className=awayWins?'score winner':'score';
    homeScore.className=homeWins?'score winner':'score';
    row.append(team(g.away,g.awayLogo,awayWins),awayScore,team(g.home,g.homeLogo,homeWins),homeScore,summary);
    row.onclick=e=>{
      selectedByUser=true;
      games=rows.filter(x=>x.url);
      select(games.indexOf(g));
      // Mouse and touch selections resume player shortcuts, including Space.
      drawer(false,e.detail?desk:list);
    };
    if(focusKey===g.key)restore=row;
    fragment.appendChild(row);
  }
  container.replaceChildren(fragment);
  markCurrent();
  if(focusKey)(restore&&!restore.disabled?restore:container).focus({preventScroll:true});
}
function scheduleRefresh(){
  clearTimeout(refreshTimer);
  if(!document.hidden&&rowsDate===day()&&(!$('queue').hidden||!games.length))
    refreshTimer=setTimeout(()=>loadDay(day()),60000);
}
async function loadDay(date,initial=false){
  if(!/^\d{4}-\d{2}-\d{2}$/.test(date))return;
  const seq=++requestId;
  requested?.abort();clearTimeout(refreshTimer);
  const controller=requested=new AbortController(),timeout=setTimeout(()=>controller.abort(),22000);
  if($('day').value!==date)$('day').value=date;
  $('today').setAttribute('aria-pressed',String(date===day()));
  $('yesterday').setAttribute('aria-pressed',String(date===day(-1)));
  if(date!==rowsDate){rows=[];drawRows();$('rows').scrollTop=0}
  rowsDate=date;
  $('status').textContent='Loading '+pretty(date)+'…';
  if(!games.length)$('notice').textContent='Finding recaps…';
  try{
    const r=await fetch(api+'/api/ribbon-snapshot?date='+date,{signal:controller.signal,cache:'no-store',priority:'high'});
    if(!r.ok||r.status===202)throw Error('Scores are still updating.');
    const data=await r.json();
    if(seq!==requestId)return;
    rows=readDay(data,date);
    const playable=rows.filter(g=>g.url);
    $('status').textContent=rows.length
      ? rows.length+(rows.length===1?' game':' games')+' · '+playable.length+' ready to play'
      : 'No games for '+pretty(date)+'. Choose another date.';
    drawRows();
    // Browsing or refreshing scores must never interrupt the current video.
    if(!games.length&&playable.length&&!selectedByUser){
      games=playable;select(0,true);
    }
  }catch(err){
    if(seq!==requestId)return;
    $('status').textContent='Could not update '+pretty(date)+'. Try Refresh.';
  }finally{
    clearTimeout(timeout);
    if(seq===requestId){
      if(!games.length&&initial&&date===day()&&!selectedByUser)void loadDay(day(-1),true);
      else{
        if(!games.length){
          $('notice').textContent='Open Games to find a recap.';
          if(initial)drawer(true);
        }
        scheduleRefresh();
      }
    }
  }
}
let scrubbing=false;
function reveal(){
  desk.classList.remove('clean');clearTimeout(idle);
  if(!v.paused&&queue.hidden&&!loading)idle=setTimeout(()=>{
    if(!v.paused&&queue.hidden&&!scrubbing&&!desk.querySelector(':focus-visible'))desk.classList.add('clean');
  },2600);
}
function drawer(on,returnFocus=list){
  if(on===queue.open)return;
  list.setAttribute('aria-expanded',String(on));
  if(on){
    queue.hidden=false;
    queue.showModal();
  }else{
    queue.close();
    queue.hidden=true;
    returnFocus.focus({preventScroll:true});
  }
  reveal();scheduleRefresh();
}
queue.oncancel=e=>{e.preventDefault();drawer(false)};
queue.onclick=e=>{if(e.target===queue)drawer(false)};
function ui(){
  const playing=!v.paused;
  $('play').innerHTML=icon(playing?'<path d="M6 4h4v16H6zM14 4h4v16h-4z"/>':playMark);
  const label=games.length?(playing?'Pause':'Play'):'Browse games';
  $('play').title=label+' (Space)';
  $('play').setAttribute('aria-label',label);
  $('prev').disabled=$('next').disabled=games.length<2;
  $('mute').title=(v.muted?'Unmute':'Mute')+' (M)';
  $('mute').innerHTML=icon('<path d="M3 9h4l5-4v14l-5-4H3z"/>'+(v.muted?'<path d="m16 9 6 6m0-6-6 6"/>':'<path d="M16 8q4 4 0 8m3-11q7 7 0 14"/>'));
  $('mute').append(make('span',v.muted?'Muted':'Sound on'));
  $('mute').setAttribute('aria-pressed',!v.muted);
  reveal();
}
function clock(){
  const total=Number.isFinite(v.duration)?v.duration:games[pos]?.time||0;
  const t=v.currentTime||0;
  const seekable=v.seekable;
  range.disabled=!total||!seekable.length||seekable.end(seekable.length-1)<=0;
  range.setAttribute('aria-valuetext',duration(t)+' of '+duration(total));
  range.max=total||1;range.value=t;range.style.setProperty('--percent',Math.min(100,t/(total||1)*100)+'%');
  $('at').textContent=duration(t);$('end').textContent=duration(total);
}
function fail(){
  clearTimeout(watchdog);loading=false;v.pause();ui();
  $('notice').textContent='Recap unavailable. Press Play to retry or choose another game.';
}
function play(){
  if(!games.length){drawer(true);return}
  const own=++serial;
  if(!v.hasAttribute('src')||v.error)v.src=games[pos].url;
  loading=true;$('notice').textContent='Loading recap…';
  clearTimeout(watchdog);
  watchdog=setTimeout(()=>{if(own===serial&&loading)fail()},20000);
  v.play().catch(err=>{
    if(own!==serial||err.name==='AbortError')return;
    if(err.name==='NotAllowedError'){pause();$('notice').textContent='Press Play to start.'}
    else fail();
  });
}
function pause(){
  serial++;clearTimeout(watchdog);loading=false;v.pause();$('notice').textContent='';ui();
}
function toggle(){if(v.paused)play();else pause()}
function select(n,start=true){
  if(!games.length)return;
  pos=(n+games.length)%games.length;
  const g=games[pos];pause();v.removeAttribute('src');v.load();
  $('cover').style.opacity=1;
  if(g.img)$('cover').src=g.img;else $('cover').removeAttribute('src');
  $('title').replaceChildren(document.createTextNode(g.away+' '),make('span','at'),document.createTextNode(' '+g.home));
  const date=make('time',pretty(g.date));
  date.dateTime=g.date;
  $('tag').replaceChildren(make('b',g.league),make('span',(g.source===g.league?'':g.source+' ')+g.tier),date);
  $('count').textContent=(pos+1)+' of '+games.length;
  markCurrent();
  clock();if(start)play();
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
v.muted=true;
v.onplaying=()=>{
  clearTimeout(watchdog);loading=false;$('cover').style.opacity=0;$('notice').textContent='';ui();
};
v.onwaiting=()=>{
  if(!v.paused){
    loading=true;$('notice').textContent='Buffering…';reveal();
    clearTimeout(watchdog);watchdog=setTimeout(()=>{if(loading)fail()},20000);
  }
};
v.onpause=()=>{clock();ui()};
v.onplay=ui;v.ontimeupdate=clock;v.onloadedmetadata=clock;v.oncanplay=clock;
v.onended=()=>{if(pos+1<games.length)select(pos+1);else select(0,false)};
v.onerror=()=>{if(v.hasAttribute('src')&&v.error)fail()};
$('cover').onerror=()=>{$('cover').style.opacity=0};
$('list').onclick=()=>drawer(true);$('close').onclick=()=>drawer(false);
$('next').onclick=()=>select(pos+1);$('prev').onclick=()=>select(pos-1);$('play').onclick=toggle;
$('mute').onclick=()=>{v.muted=!v.muted;ui()};
$('day').onchange=()=>{
  if($('day').value)void loadDay($('day').value);
  else $('day').value=rowsDate;
};
$('today').onclick=()=>loadDay(day());$('yesterday').onclick=()=>loadDay(day(-1));
$('retry').onclick=()=>loadDay(rowsDate||day());
document.onvisibilitychange=scheduleRefresh;
range.oninput=()=>{if(v.readyState)v.currentTime=+range.value;reveal()};
range.onpointerdown=()=>{scrubbing=true};
document.onpointerup=document.onpointercancel=()=>{if(scrubbing){scrubbing=false;reveal()}};
desk.onpointermove=e=>{if(e.pointerType!=='touch')reveal()};
desk.onfocusin=reveal;
desk.onclick=e=>{
  if(e.target.closest('button,dialog,input,a'))return;
  if(desk.classList.contains('clean')&&e.pointerType==='touch')reveal();
  else toggle();
};
document.onkeydown=e=>{
  if(e.altKey||e.ctrlKey||e.metaKey||e.repeat||e.target===$('day'))return;
  if(e.code==='Tab')reveal();
  if(queue.open){
    if(e.code==='KeyG'){e.preventDefault();drawer(false)}
    return;
  }
  if(e.target===range&&e.key.startsWith('Arrow'))return;
  if(e.code==='Space'&&e.target.closest('button'))return;
  const action={Space:toggle,ArrowRight:()=>$('next').click(),ArrowLeft:()=>$('prev').click(),
    KeyM:()=>$('mute').click(),KeyG:()=>drawer(true),KeyF:fullscreen}[e.code];
  if(action){e.preventDefault();action();reveal()}
};
ui();clock();void loadDay(day(),true);
