'use strict';
// Available only to the opt-in Windows host. The normal launcher and website
// never acquire desktop commands, change their player or lose their links.
(() => {
  const bridge=window.chrome?.webview;
  const version=new URLSearchParams(location.search).get('desktop');
  const immersive=version==='1.4.0',configurable=immersive||version==='1.0.0';
  if(!bridge||window.top!==window||!configurable&&!['0.7.0','0.7.1','0.7.2','0.7.3','0.7.4'].includes(version))return;
  const surface=$('show-stage');
  let current=null,serial=0,frame=0,previous='';
  function send(message){bridge.postMessage(message)}
  if(immersive){
    document.documentElement.classList.add('immersive-player');
    // Only ask Windows to show its buttons. Web content never commands an
    // actual move, minimize, maximize or close. Preserve the drawer's close
    // target and leave the center of the top edge for the score ribbon.
    const corner=e=>e.isTrusted&&e.clientY>=0&&e.clientY<=24&&
      (e.clientX<=96||e.clientX>=innerWidth-144)&&!desk.querySelector('dialog[open]')&&
      (ribbon.hidden||desk.classList.contains('scores-idle')||e.clientY<6);
    let sent=-Infinity,tapped=-Infinity;
    desk.addEventListener('pointermove',e=>{
      if(e.pointerType!=='mouse'||e.buttons||!corner(e))return;
      e.stopImmediatePropagation();
      if(performance.now()-sent<100)return;
      sent=performance.now();
      send('caption|1|mouse');
    },true);
    desk.addEventListener('pointerdown',e=>{
      if(e.button||!corner(e))return;
      e.preventDefault();e.stopImmediatePropagation();
      tapped=performance.now();
      send(e.pointerType==='mouse'?'caption|1|mouse':'caption|1|touch');
    },true);
    desk.addEventListener('click',e=>{
      if(e.detail&&performance.now()-tapped<700&&corner(e)){
        e.preventDefault();e.stopImmediatePropagation();
      }
    },true);
  }
  function layout(){
    frame=0;
    if(!current)return;
    const b=surface.getBoundingClientRect();
    const hidden=document.hidden||desk.querySelector('dialog[open]')||!b.width||!b.height;
    const r=hidden?[0,0,0,0]:[b.left,b.top,b.width,b.height].map(Math.round);
    const message=['box',current.token,...r,innerWidth,innerHeight].join('|');
    if(message!==previous){previous=message;send(message)}
  }
  function schedule(){
    if(current&&!frame)frame=requestAnimationFrame(layout);
  }
  function close(){
    if(!current)return;
    const token=current.token;
    current=null;
    cancelAnimationFrame(frame);
    frame=0;previous='';
    desk.classList.remove('watch-pane');
    send('close|'+token);
  }
  function open(id,at,report){
    if(!PocketShowWindow.url(id,at)||at>86400)return false;
    close();
    const token=++serial;
    current={token,report};
    desk.classList.add('embedded','watch-pane');
    send(['watch',token,id,at].join('|'));
    layout();
    return true;
  }
  // The native shell only owns fixed hotkeys. All playback, volume and
  // queue changes use the same handlers as the visible player.
  let keysEnabled=false;
  function configure({gaming,keys,placement,topmost}={}){
    const layout=['auto','left','right','full','free'].includes(placement)?placement:'auto';
    keysEnabled=keys===true;
    send(['configure',1,+(gaming===true),+keysEnabled,layout,+(topmost===true)].join('|'));
  }
  bridge.addEventListener('message',({data})=>{
    if(typeof data!=='string')return;
    if(configurable&&data.startsWith('desktopStatus|')){
      window.dispatchEvent(new CustomEvent('pocket-desktop-status',{detail:data.slice('desktopStatus|'.length)}));
      return;
    }
    if(!current&&keysEnabled){
      switch(data){
        case 'shortcut|play': $('play').click();break;
        case 'shortcut|prev': $('prev').click();break;
        case 'shortcut|next': $('next').click();break;
        case 'shortcut|mute': $('mute').click();break;
        case 'shortcut|up': setAudio(+volume.value+5);break;
        case 'shortcut|down': setAudio(+volume.value-5);break;
        case 'shortcut|replay': window.PocketLife?.skip(-10);break;
      }
    }
    if(!current)return;
    const [type,token,status]=data.split('|');
    if(type==='state'&&token===String(current.token)&&['ready','failed','blocked','signin'].includes(status)){
      current.report(status);
      schedule();
    }
  });
  const size=new ResizeObserver(schedule);
  for(const node of [surface,$('ribbon'),$('ticker'),desk.querySelector('.chrome')])size.observe(node);
  new MutationObserver(schedule).observe(desk,{attributes:true,attributeFilter:['open','hidden'],subtree:true});
  window.addEventListener('resize',schedule);
  desk.addEventListener('scroll',schedule,{passive:true});
  document.addEventListener('visibilitychange',()=>{if(current)layout()});
  window.addEventListener('pagehide',close);
  $('link').hidden=true;
  document.documentElement.classList.add('desktop-player');

  // A chapter, a similarly named game, or a verified YouTube link is never a
  // direct stream. Require a separately supplied, exact daily program asset.
  async function direct(item,signal){
    const e=item.episode;
    if(!e||e.league!=='NBA'||e.program!=='NBA Nightly Recap'||e.period!=='day'||item.clip||
       !item.id||!e.durationSeconds||e.playback?.status==='revoked')return null;
    const response=await fetch('/api/history/roundups?date='+e.date+'&league=NBA',{
      signal:AbortSignal.any([signal,AbortSignal.timeout(12000)]),cache:'no-store'
    });
    if(!response.ok)throw Error('Daily programs unavailable');
    const data=await response.json();
    if(!data.ok||data.date!==e.date||!Array.isArray(data.playable))throw Error('Invalid daily listing');
    for(const r of data.playable){
      if(r.collectionKind!=='DAILY_RECAP'||r.mediaScope!=='DAY_LEAGUE'||r.collectionPeriodKey!==e.date||
         (r.competitionId||r.league)!=='NBA'||r.sourceLabel!=='NBA'||r.title!==e.title||
         r.youtubeId!==item.id||r.durationSeconds!==e.durationSeconds||r.verifiedPlayable!==true||
         r.revoked||r.disabled||r.externalOnly||r.hostedChapter||r.runtimeCatalogState==='FAILED'||
         r.verifiedUntil&&!(Date.parse(r.verifiedUntil)>Date.now()))continue;
      const url=directURL(r.mediaUrl);
      if(!url||/(^|\.)(youtube\.com|googlevideo\.com|youtube-nocookie\.com|youtu\.be)$/i.test(new URL(url).hostname))continue;
      const until=Math.min(Date.now()+120000,r.verifiedUntil?Date.parse(r.verifiedUntil):Infinity);
      return {...item,episode:null,id:null,url,until,refreshAt:until,original:item,physical:url.split('?')[0]};
    }
    return null;
  }
  window.PocketDesktop=Object.freeze({open,close,direct,version,...(configurable?{configure}:{})});
})();
