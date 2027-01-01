'use strict';
// This window owns only its own video. The board's date snapshots remain the
// authority for schedules, event identity and playable game assignments.
const $=id=>document.getElementById(id);
const v=document.querySelector('video'),range=$('scrub'),desk=$('desk');
const api=window.SBB_CONFIG.apiBase;
const icon=body=>'<svg viewBox="0 0 24 24" aria-hidden="true">'+body+'</svg>';
const duration=t=>Math.floor(t/60)+':'+String(Math.floor(t%60)).padStart(2,'0');
const make=(tag,text)=>{const el=document.createElement(tag);el.textContent=text;return el};
const line=(a,b)=>{const el=make('span',a);el.append(document.createElement('br'),document.createTextNode(b));return el};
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
      const g={date,key,id,league,away:m.awayTeam?.name||m.awayTeam?.abbreviation||'Away',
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
function drawRows(){
  const fragment=document.createDocumentFragment();
  for(const g of rows){
    const row=document.createElement('button');
    row.className='match';row.disabled=!g.url;row.dataset.key=g.key;
    row.setAttribute('aria-current',g.key===games[pos]?.key?'true':'false');
    const names=line(g.away,g.home);
    names.append(document.createElement('br'),make('small',g.status+(g.url?' · '+g.tier+' · '+duration(g.time):'')));
    const score=line(g.x,g.y);score.style.textAlign='right';
    row.append(make('b',g.league),names,score);
    row.onclick=()=>{
      selectedByUser=true;
      games=rows.filter(x=>x.url);
      select(games.indexOf(g));
    };
    fragment.appendChild(row);
  }
  $('rows').replaceChildren(fragment);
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
  const controller=requested=new AbortController(),timeout=setTimeout(()=>controller.abort(),11000);
  $('day').value=date;
  if(date!==rowsDate){rows=[];drawRows()}
  rowsDate=date;
  $('status').textContent='Loading '+pretty(date)+'…';
  if(!games.length)$('notice').textContent='Finding recaps…';
  try{
    const r=await fetch(api+'/api/ribbon-snapshot?date='+date,{signal:controller.signal,cache:'no-store'});
    if(!r.ok||r.status===202)throw Error('Scores are still updating.');
    const data=await r.json();
    if(seq!==requestId)return;
    rows=readDay(data,date);
    const playable=rows.filter(g=>g.url);
    $('status').textContent=rows.length+' games · '+playable.length+' ready to play · '+pretty(date);
    drawRows();
    // Browsing or refreshing scores must never interrupt the current video.
    if(!games.length&&playable.length&&!selectedByUser){
      games=playable;select(0,true);
    }else if(!games.length&&!initial){
      $('notice').textContent='Choose a game from Scores or try a different day.';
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
          $('notice').textContent='Choose a game or try a different day.';
          drawer(true);
        }
        scheduleRefresh();
      }
    }
  }
}
function reveal(){
  desk.classList.remove('clean');clearTimeout(idle);
  if(!v.paused&&$('queue').hidden&&!loading)idle=setTimeout(()=>{if(!v.paused&&$('queue').hidden)desk.classList.add('clean')},2600);
}
function drawer(on){
  $('queue').hidden=!on;$('list').setAttribute('aria-expanded',on);reveal();
  scheduleRefresh(); if(on)$('close').focus({preventScroll:true});
  else $('list').focus({preventScroll:true});
}
function ui(){
  const playing=!v.paused;
  $('play').innerHTML=icon(playing?'<path d="M6 4h4v16H6zM14 4h4v16h-4z"/>':'<path d="m6 3 14 9-14 9z"/>');
  $('play').setAttribute('aria-label',playing?'Pause':'Play');
  $('mute').innerHTML=icon('<path d="M3 9h4l5-4v14l-5-4H3z"/>'+(v.muted?'<path d="m16 9 6 6m0-6-6 6"/>':'<path d="M16 8q4 4 0 8m3-11q7 7 0 14"/>'))+(v.muted?'Muted':'Sound on');
  $('mute').setAttribute('aria-pressed',!v.muted);
  reveal();
}
function clock(){
  const total=Number.isFinite(v.duration)?v.duration:games[pos]?.time||0;
  const t=v.currentTime||0;
  range.max=total;range.value=t;range.style.setProperty('--percent',Math.min(100,t/(total||1)*100)+'%');
  $('at').textContent=duration(t);$('end').textContent=duration(total);
}
function fail(){
  clearTimeout(watchdog);loading=false;v.pause();ui();
  $('notice').textContent='This video is unavailable. Try the next game or open Scores.';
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
  $('tag').textContent=[g.league,g.source+' '+g.tier,pretty(g.date)].join('  /  ');
  $('count').textContent=(pos+1)+' of '+games.length;
  for(const row of $('rows').children)row.setAttribute('aria-current',row.dataset.key===g.key?'true':'false');
  if(!$('queue').hidden)drawer(false);
  clock();if(start)play();
}
function fullscreen(){
  if(document.fullscreenElement)document.exitFullscreen().catch(()=>{});
  else desk.requestFullscreen?.().catch(()=>{});
}
$('full').onclick=fullscreen;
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
v.onpause=ui;v.onplay=ui;v.ontimeupdate=clock;v.onloadedmetadata=clock;
v.onended=()=>{if(pos+1<games.length)select(pos+1);else select(0,false)};
v.onerror=()=>{if(v.hasAttribute('src')&&v.error)fail()};
$('cover').onerror=()=>{$('cover').style.opacity=0};
$('list').onclick=()=>drawer(true);$('close').onclick=()=>drawer(false);
$('next').onclick=()=>select(pos+1);$('prev').onclick=()=>select(pos-1);$('play').onclick=toggle;
$('mute').onclick=()=>{v.muted=!v.muted;ui()};
$('day').onchange=()=>loadDay($('day').value);
$('today').onclick=()=>loadDay(day());$('yesterday').onclick=()=>loadDay(day(-1));
$('retry').onclick=()=>loadDay(rowsDate||day());
document.onvisibilitychange=scheduleRefresh;
range.oninput=()=>{if(v.readyState)v.currentTime=+range.value;reveal()};
desk.onpointermove=reveal;
desk.onfocusin=reveal;
desk.onclick=e=>{
  if(e.target.closest('button,aside,input,a'))return;
  if(!$('queue').hidden)drawer(false);else if(desk.classList.contains('clean')&&e.pointerType==='touch')reveal();else toggle()
};
document.onkeydown=e=>{
  if(e.altKey||e.ctrlKey||e.metaKey||e.repeat||(e.target===$('day')&&e.code!=='Escape'))return;
  if(e.target===range&&e.key.startsWith('Arrow'))return;
  const action={Space:toggle,ArrowRight:()=>$('next').click(),ArrowLeft:()=>$('prev').click(),
    KeyM:()=>$('mute').click(),KeyG:()=>drawer($('queue').hidden),KeyF:fullscreen,
    Escape:()=>drawer(false)}[e.code];
  if(action){e.preventDefault();action();reveal()}
};
ui();clock();void loadDay(day(),true);
