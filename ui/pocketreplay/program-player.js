'use strict';
// Keep the paused game element and its queue intact. Only one show source
// owns the transport, including while a provider or fallback is loading.
(() => {
  const video=$('showVideo'),tube=$('tube'),surface=$('show-stage');
  const notice=$('notice'),actions=$('showActions'),external=actions.querySelector('a');
  const back=$('returnGame'),retry=$('retryShow'),other=$('otherShow'),alternate=$('switchPlayer'),browseShows=$('browsePrograms');
  let items=[],index=-1,request,source,player,timer,attempt=0;
  let state='idle',time=0,total=0,resumeAfterDialog=false,confirmed=false,finishedDay=false;
  const openWindow=$('openShowWindow'),copy=$('copyPlayback');
  const browseESPN=$('browseESPN'),dismissSignIn=$('dismissSignIn');
  const desktop=window.PocketDesktop;
  if(desktop){
    browseESPN.onclick=()=>PocketShows.browseESPN();
    dismissSignIn.onclick=()=>{
      actions.hidden=browseESPN.hidden=dismissSignIn.hidden=true;
      notice.textContent='';
      back.focus({preventScroll:true});
    };
    const watch=make('button','Watch page');
    watch.id='useWatch';
    watch.title='Play the same episode on the YouTube page inside PocketReplay';
    watch.onclick=()=>openWindow.click();
    $('returnGame').before(watch);
  }
  let diagnostic='',windowAt=0;
  let privacy=false;
  let method,chapters=[],chapter,game,scoreView,slate;
  let queueGame=null,parked=null,resumeAt=0,recovered=false;
  const offset=at=>Number.isFinite(at)&&at>0?at:0;
  // Full episodes have an absolute clock. Single-game playback reports
  // elapsed time from its chapter start. Never infer a game in an unmarked gap.
  function syncScore(force=false){
    if(!source||!chapters.length)return;
    const at=time+(source.clip?.startSeconds||0);
    const clip=chapters.find(c=>at>=c.startSeconds&&at<c.endSeconds);
    if(!force&&chapter===clip)return;
    chapter=clip;
    game=clip?(queueGame||(slate?PocketShows.matchGame(slate,clip):null)):null;
    $('stats').hidden=!game;
    $('title').textContent=game?game.away+' '+game.x+' at '+game.home+' '+game.y:source.title;
    markCurrent(!!game);
  }
  function followEpisode(item){
    const episode=(item.original||item).episode;
    // A game queue can also supply a verified Gold chapter from a
    // different program. Scope the drawer and controls to that one game.
    chapters=queueGame&&item.clip&&item.clip.canonicalEventKey===queueGame.key?[item.clip]:
      PocketShows.nightlyChapters(episode);
    if(item.clip)chapters=chapters.filter(c=>c===item.clip);
    if(!chapters.length)return;
    // Games owns the browsed date and league. Its active queue can be
    // yesterday's even while the ribbon is showing today's live scores.
    if(queueGame){syncScore(true);return}
    if(!scoreView)scoreView={date:rowsDate,league:leagueFilter};
    if(leagueFilter&&leagueFilter!=='NBA'){
      leagueFilter='NBA';
      syncLeagues();
      drawRows();
    }
    scoreView.showDate=item.date;
    scoreView.showLeague=leagueFilter;
    if(rowsDate!==item.date)void loadDay(item.date);
    else slate=rows;
    syncScore(true);
  }
  const split=matchMedia('(min-width: 520px) and (min-height: 200px), (min-width: 200px) and (min-height: 400px)');
  const visible=()=>!desk.querySelector('dialog[open]')||!!((chapters.length||queueGame)&&source?.id&&split.matches);
  const canPlay=()=>state==='playing'||state==='buffering';
  function next(){
    return items.findIndex((entry,i)=>i>index&&!watched(entry)&&PocketShows.allowed(entry));
  }
  function skipNext(){
    const following=next();
    if(following<0)return false;
    items.splice(following,1);
    $('count').textContent=(index+1)+' of '+items.length;
    other.hidden=next()<0;
    ui();
    window.PocketLife?.change?.();
    return true;
  }
  function transition(value,message=''){
    state=value;
    notice.textContent=message;
    ui();
  }
  // A single local snapshot. No account, browser profile, URLs or history.
  function details(item,reason){
    if(!item.id)return;
    const range=item.clip?' '+item.clip.startSeconds+'-'+item.clip.endSeconds+'s':'';
    diagnostic=[desktop?'PocketReplay Desktop '+desktop.version:'PocketReplay 0.6.1',item.id+range,privacy?'alternate':'standard',reason].join(' | ');
    copy.textContent='Copy details';
    copy.hidden=false;
  }
  copy.onclick=async()=>{
    const message=diagnostic;
    if(!message)return;
    try{
      await navigator.clipboard.writeText(message);
      if(message===diagnostic)copy.textContent='Copied';
    }catch(_){
      if(message===diagnostic)notice.textContent=message;
    }
  };
  function release(){
    ++attempt;
    desktop?.close();
    clearTimeout(timer);
    player?.destroy();
    player=null;
    if(video.hasAttribute('src')){
      video.pause();
      video.removeAttribute('src');
      video.load();
    }
    desk.classList.remove('embedded');
    delete video.dataset.espn;
    if(desktop){
      $('useWatch').textContent='Watch page';
      $('useWatch').title='Play the same episode on the YouTube page inside PocketReplay';
    }
    video.hidden=tube.hidden=true;
    source=null;
    chapters=[];
    chapter=game=slate=null;
    $('stats').hidden=true;
    markCurrent();
    actions.hidden=true;
    diagnostic='';
    copy.hidden=true;
    openWindow.hidden=browseShows.hidden=alternate.hidden=retry.hidden=other.hidden=true;
    browseESPN.hidden=dismissSignIn.hidden=true;
    external.hidden=true;
    external.removeAttribute('href');
    delete surface.dataset.playback;
  }
  function leave(restore=false){
    request?.abort();
    release();
    state='idle';
    confirmed=false;
    items=[];index=-1;
    queueGame=parked=null;
    resumeAt=0;
    if(restore&&scoreView&&rowsDate===scoreView.showDate&&leagueFilter===scoreView.showLeague){
      leagueFilter=scoreView.league;
      if(rowsDate!==scoreView.date)void loadDay(scoreView.date);
      else{syncLeagues();drawRows()}
    }
    scoreView=null;
    resumeAfterDialog=false;
    surface.hidden=back.hidden=true;
    desk.classList.remove('showing');
    notice.textContent='';
    $('title').textContent=$('tag').textContent=$('count').textContent='';
    if(games[pos])paintGame(games[pos]);
    ui();clock();
    window.PocketLife?.change?.();
  }
  back.onclick=()=>{
    if(queueGame){
      if(queueGame.url)regularRecap();
      else drawer(true);
      return;
    }
    const resume=parked;
    leave(true);
    desk.focus({preventScroll:true});
    if(games[pos]&&finishedDay)caughtUp();
    else if(resume&&resume.g===games[pos]&&nightlyFor(resume.g)?.clipId===resume.clipId){
      startGame(resume.g,nightlyFor(resume.g),resume.time);
    }
    else if(games[pos])play();
    else drawer(true);
  };
  function describe(item,at=0){
    $('title').textContent=item.title;
    const date=make('time',pretty(item.date));
    date.dateTime=item.date;
    const genre={studio:'Studio',top:'Top plays',commentary:'Commentary',espn:'ESPN',highlight:'Highlights'}[item.kind];
    const label=item.source==='NBA Nightly Recap'?item.source:[item.league!=='ALL'&&item.league,item.source].filter(Boolean).join(' · ');
    $('tag').replaceChildren(make('b',item.gold?'Gold':genre),make('span',label),date);
    $('count').textContent=queueGame?(pos+1)+' of '+games.length:(index+1)+' of '+items.length;
    $('stats').hidden=!queueGame;
    back.textContent=queueGame?(queueGame.url?'Regular recap':'Games'):games[pos]?'Return to game':'Browse games';
    back.hidden=false;
    total=Number(item.seconds)||0;
    time=total&&at>=total?0:at;
    clock();
  }
  function startGame(g,item,at=0){
    start([item],0,false,'embed',g,at);
  }
  function regularRecap(){
    if(!queueGame?.url||games[pos]!==queueGame)return false;
    leave();
    play(true);
    return true;
  }
  function start(lineup,position,inWindow=false,playback=$('desktopMethod')?.value,owner=null,at=0){
    if(!lineup[position])return;
    if(queueGame&&!owner)parked={g:queueGame,clipId:items[index].clipId,time};
    queueGame=owner;
    method=playback;
    if(index<0){finishedDay=!$('finish').hidden;pause()}
    resumeAfterDialog=false;
    if(queue.open&&!owner)drawer(false,desk);
    items=lineup.slice();
    surface.hidden=false;
    desk.classList.add('showing');
    if(inWindow&&items[position].id){
      index=position;
      showWindow(items[index],false,offset(at));
    }else begin(position,false,at);
    markCurrent();
  }
  function stepShow(direction){
    const position=direction<0?index-1:next();
    if(position>=0)begin(position);
  }
  function begin(position,refresh=false,at=0){
    recovered=false;
    resumeAt=offset(at);
    if(desktop&&!refresh&&items[position].id&&method==='watch'){
      index=position;
      showWindow(items[index],false,resumeAt);
      return;
    }
    request?.abort();
    request=new AbortController();
    privacy=false;
    release();
    confirmed=false;
    index=position;
    const item=items[index];
    describe(item,resumeAt);
    transition('checking','Checking playback…');
    window.PocketLife?.change?.();
    if(!refresh&&PocketShows.allowed(item)&&Date.now()<item.refreshAt)launch(item);
    else resolve(request,item,refresh);
  }
  // At most one lookup and two distinct replacements per queue entry.
  // Never broaden a failed chapter to the full broadcast or another game.
  async function resolve(owner,item,refresh=false,error=null){
    const {signal}=owner;
    let options;
    try{options=await PocketShows.candidates(item,signal,refresh)}
    catch(_){/* Keep Retry available on temporary network errors. */}
    if(signal.aborted)return;
    const same=options?.same;
    if(!error&&same&&PocketShows.allowed(same)){
      items[index]=same;
      launch(same);
      return;
    }
    const replacements=options?.alternatives.slice(0,2)||[];
    if(replacements.length){
      // Different edits have different clocks, even for the same game.
      resumeAt=0;
      launch(replacements.shift(),replacements);
    }
    else unavailable(owner,item,error,!!same||!item.episode);
  }
  // The official watch page is top-level, never framed or scripted. The
  // original game and queue stay here. A handoff cannot prove completion.
  function showWindow(item,reopen=false,from=source===item&&confirmed?time:0){
    const resume=Math.floor(from);
    const at=reopen?windowAt:(item.clip?.startSeconds||0)+resume;
    windowAt=at;
    const opened=!desktop&&PocketShowWindow.open(item.id,at);
    request?.abort();
    release();
    privacy=false;
    items[index]=item;
    describe(item);
    window.PocketLife?.change?.();
    if(desktop){
      $('useWatch').textContent='Reload';
      $('useWatch').title='Reload this YouTube episode at the selected starting point';
      const own=attempt;
      const report=status=>{
        if(own!==attempt)return;
        const signIn=status==='signin',error=status!=='ready'&&!signIn;
        actions.hidden=!error&&!signIn;
        browseESPN.hidden=dismissSignIn.hidden=!signIn;
        openWindow.hidden=!error;
        openWindow.textContent='Reload watch page';
        retry.hidden=!error||!PocketShows.allowed(item);
        retry.textContent='Use in-app player';
        transition('window',signIn?'PocketReplay can’t sign in to YouTube. Episodes that require sign-in won’t play here.':
          error?'YouTube could not open this episode here.':'');
      };
      transition('window','Loading YouTube in PocketReplay…');
      if(!desktop.open(item.id,at,report))report('failed');
      clock();
      return;
    }
    watchLink(item,at);
    openWindow.textContent=opened?'Reopen show window':'Open show window';
    retry.hidden=!PocketShows.allowed(item);
    retry.textContent='Play in app';
    actions.hidden=false;
    transition('window',opened?'Show window opened. Close it to return to PocketReplay.':
      'Allow pop-ups for PocketReplay, then open the show window again.');
    clock();
  }
  openWindow.onclick=()=>showWindow(source||items[index],state==='window');
  function watchLink(item,at=item.clip?.startSeconds||0){
    if(!item.id)return;
    openWindow.hidden=false;
    openWindow.textContent=desktop?'Use watch page':'Open show window';
    if(desktop)return;
    external.href=PocketShowWindow.url(item.id,at);
    external.hidden=false;
  }
  function unavailable(owner,item,error,listed){
    if(owner.signal.aborted)return;
    if(canPlay()||state==='checking'){
      if(regularRecap()||window.PocketLife?.showFailed?.(item,queueGame,error||'unavailable'))return;
    }
    const denied=[101,150].includes(error)||item.episode?.playback?.status==='blocked';
    const issue=item.espnId?'This ESPN segment is unavailable. Retry or select another segment.':
      denied?'The publisher only allows this video on YouTube.':
      error===100?'This video is private or unavailable.':
      error===153?'YouTube couldn’t identify this player (153).':
      error===5?'YouTube reported a video player error (5).':
      error==='ready'?'YouTube didn’t finish loading the player.':
      error==='timeout'?'The video didn’t start in time.':
      error==='stalled'?'The video stopped playing. Press Retry to resume.':
      error==='api'?'Couldn’t connect to the YouTube player.':
      error==='bounds'?'This segment couldn’t play within its time limits.':
      !listed?'Couldn’t verify this show.':'This show can’t play here right now.';
    transition('unavailable',issue);
    if(error)details(item,'player error '+error);
    retry.textContent='Retry show';
    retry.hidden=denied||error===100;
    other.hidden=next()<0;
    if(listed&&error!==100)watchLink(item);
    alternate.hidden=!(listed&&item.id&&PocketShows.allowed(item)&&[5,'ready','empty'].includes(error));
    actions.hidden=false;
    clock();
  }
  function recover(message){
    notice.textContent=message;
    surface.dataset.playback='stalled';
    retry.textContent='Retry show';
    retry.hidden=false;
    alternate.hidden=!PocketShows.allowed(source);
    alternate.textContent=privacy?'Try standard player':'Try alternate player';
    watchLink(source);
    actions.hidden=false;
    reveal(controls);
  }
  function complete(){
    if(!source)return;
    const finished=source;
    if(confirmed)setWatched(finished.date,[finished],true);
    if(window.PocketLife?.showEnded?.(finished,queueGame,confirmed,total))return;
    if(queueGame){leave();step(1);return}
    release();
    const following=next();
    if(following>=0){begin(following);return}
    retry.hidden=other.hidden=true;
    actions.hidden=false;
    browseShows.hidden=false;
    transition('ended','End of this lineup. Press Play to replay.');
    clock();
  }
  function launch(item,replacements=null){
    const own=++attempt;
    const live=()=>own===attempt;
    source=item;
    describe(item,resumeAt);
    const startAt=time;
    resumeAt=0;
    followEpisode(item);
    confirmed=false;
    surface.dataset.playback='starting';
    transition('buffering',item.physical===items[index].physical?'Loading show…':'Trying another source…');
    function fail(code){
      if(!live())return;
      // One recovery per selection, even if a replacement also fails.
      // Re-resolve expiring direct URLs. Keep the chapter-relative clock
      // only for the exact same cut. Never retry an embed denial.
      if(!recovered&&canPlay()&&[5,'api','ready','media','timeout','stalled'].includes(code)){
        recovered=true;
        resumeAt=offset(time);
        release();
        transition('checking','Reconnecting…');
        if(item.id&&PocketShows.allowed(item))launch(item,replacements);
        else resolve(request,item,true);
        return;
      }
      PocketShows.rememberFailure(item,code);
      if(!canPlay()){
        release();
        unavailable(request,item,code,true);
        return;
      }
      if(regularRecap())return;
      // An on-device eligibility check can turn into an explicit refusal.
      // Auto keeps that exact episode in this window. A manual embed test
      // must still report the refusal rather than silently changing modes.
      if(desktop&&item.id&&[101,150].includes(code)&&method==='auto'){
        showWindow(item);
        return;
      }
      release();
      if(item.espnId){unavailable(request,item,code,true);return}
      if(item.id&&![100,101,150].includes(code)){
        unavailable(request,item,code,true);
        return;
      }
      transition('checking','Checking for another copy of this show…');
      if(!replacements){resolve(request,items[index],false,code);return}
      while(replacements.length){
        const alt=replacements.shift();
        if(PocketShows.allowed(alt)){launch(alt,replacements);return}
      }
      unavailable(request,items[index],code,true);
    }
    let lastPaint=-Infinity;
    function update(t,length){
      if(!live())return;
      if(length>0&&Number.isFinite(length))total=length;
      time=t;
      syncScore();
      if(!item.id&&!confirmed&&state==='playing'&&t>0){
        confirmed=true;
        surface.dataset.playback='playing';
      }
      // Bounds checks run more frequently than the visible time display.
      if(Math.abs(t-lastPaint)>=.25||t===total){tickClock();lastPaint=t}
    }
    function change(value){
      if(!live())return;
      if(value==='ended'){complete();return}
      if(value==='playing'&&!visible()){
        resumeAfterDialog=true;
        stop();
        return;
      }
      // PLAYING can precede the first frame. Keep recovery controls until
      // the clock moves, even when YouTube changes state during a stall.
      const pending=surface.dataset.playback==='stalled'&&(value==='buffering'||value==='playing');
      if(!pending)actions.hidden=true;
      if(value==='playing'||value==='paused'){clearTimeout(timer);clock()}
      transition(value,value==='blocked'?'Press Play to start.':pending?notice.textContent:value==='buffering'?'Buffering…':'');
    }
    if(item.id){
      tube.hidden=false;
      desk.classList.add('embedded');
      player=PocketTube.create(tube,{
        id:item.id,title:item.title,privacy,appControls:!!(chapters.length||queueGame),
        start:item.clip?.startSeconds||0,end:item.clip?.endSeconds??null,
        volume:v.volume,muted:v.muted,onTime:update,onState:change,onError:fail,
        onProgress(){
          if(!live())return;
          confirmed=true;
          surface.dataset.playback='playing';
          actions.hidden=true;
          notice.textContent='';
          syncChrome();
        },
        onSlow({code,loaded,advanced,clock,secondsWithoutProgress,loads,playRequested}){
          if(!live())return;
          if(!advanced&&regularRecap())return;
          const label=privacy?'Alternate player':'YouTube';
          const name=({'-1':'unstarted',1:'playing',2:'paused',3:'buffering',5:'cued'})[code]||'unknown';
          const loadedText=loaded===null?'unknown':(loaded*100).toFixed(2)+'%';
          details(item,[name+' ('+code+')','clock '+(Number.isFinite(clock)?clock.toFixed(2)+'s':'unknown'),
            'peak loaded '+loadedText,secondsWithoutProgress+'s without progress',
            'loads '+loads,'extra play '+(playRequested?'yes':'no')].join(' | '));
          recover(label+(advanced?' · Playback stalled.':code===3&&loaded===0?
            ' · Buffering, no video data reported.':' · Waiting for video to start.'));
        },
        onAudio(level,silent){
          if(!live())return;
          if(level>0){v.volume=level;loudness=Math.round(level*100);save('volume',loudness)}
          v.muted=silent||!level;
          audioUI();
        }
      });
      if(startAt)player.seek(startAt);
      if(!visible()){resumeAfterDialog=true;player.pause()}
    }else{
      const events=new AbortController();
      const stopMonitoring=monitorProgress(video,()=>fail('stalled'));
      const on=(event,handler)=>video.addEventListener(event,handler,{signal:events.signal});
      player={
        play(){
          clearTimeout(timer);
          timer=watchBuffer(video,()=>fail('timeout'));
          video.play().catch(e=>{
            if(!live()||e.name==='AbortError')return;
            if(e.name==='NotAllowedError')change('blocked');
            else fail('media');
          });
        },
        pause:()=>video.pause(),seek:t=>{video.currentTime=t},
        setAudio(level,silent){video.volume=level;video.muted=silent},
        destroy(){stopMonitoring();events.abort()}
      };
      video.playbackRate=1;
      video.hidden=false;
      if(item.espnId)video.dataset.espn=String(item.espnId);
      video.setAttribute('aria-label',item.title);
      player.setAudio(v.volume,v.muted);
      on('playing',()=>change('playing'));
      on('pause',()=>{if(video.paused&&!video.ended)change('paused')});
      on('waiting',()=>{
        if(video.paused)return;
        change('buffering');
        clearTimeout(timer);
        timer=watchBuffer(video,()=>fail('timeout'));
      });
      on('error',()=>{if(video.error)fail('media')});
      on('loadedmetadata',()=>{
        if(item.original&&(!Number.isFinite(video.duration)||Math.abs(video.duration-item.original.seconds)>5)){
          fail('bounds');
          return;
        }
        if(startAt>0&&startAt<video.duration)video.currentTime=startAt;
      });
      on('ended',()=>{if(video.ended)change('ended')});
      for(const event of ['timeupdate','loadedmetadata','seeked'])on(event,()=>update(video.currentTime,video.duration));
      video.src=item.url;
      if(visible())player.play();
      else{resumeAfterDialog=true;change('paused')}
    }
  }
  function stop(){player?.pause()}
  function toggle(){
    if(canPlay())stop();
    else if(player?.retry&&state==='blocked')retryCurrent();
    else if(player)player.play();
    else if(state==='window')showWindow(items[index],true);
    else if(state==='unavailable'&&retry.hidden){
      if(!openWindow.hidden)openWindow.focus({preventScroll:true});
    }
    else if(state==='ended'||state==='unavailable')begin(index,true,state==='ended'?0:time);
  }
  // Keep game chapters playing in the separate visible pane. Pause a covered
  // player, and never start playback just because a paused dialog closed.
  function syncDialog(){
    if(index<0)return;
    if(!visible()){
      if(canPlay()){resumeAfterDialog=true;stop()}
    }else if(resumeAfterDialog){
      resumeAfterDialog=false;
      player?.play();
    }
  }
  split.addEventListener('change',syncDialog);
  new MutationObserver(syncDialog).observe(desk,{attributes:true,attributeFilter:['open'],subtree:true});
  function retryCurrent(){
    if(player?.retry&&source&&PocketShows.allowed(source)){
      actions.hidden=true;
      surface.dataset.playback='starting';
      transition('buffering','Retrying this show…');
      player.retry();
    }else begin(index,true,time);
  }
  retry.onclick=retryCurrent;
  browseShows.onclick=()=>drawer(true,null,true);
  external.onclick=()=>{if(player)stop()};
  alternate.onclick=()=>{
    const item=source||items[index];
    if(!item?.id||!PocketShows.allowed(item)){begin(index,true);return}
    const position=confirmed?time:0;
    release();
    privacy=!privacy;
    launch(item);
    if(position)player.seek(position);
  };
  other.onclick=()=>stepShow(1);
  window.PocketStage=Object.freeze({
    start,startGame,leave,toggle,step:stepShow,skipNext,
    get state(){return state},
    get item(){return source||items[index]||null},
    get lineup(){return items.slice()},
    get position(){return index},
    get nextItem(){return items[next()]||null},
    get confirmed(){return confirmed},
    get inGameQueue(){return !!queueGame},
    get game(){return queueGame||game},
    refreshScores(){
      if(chapters.length&&source?.date===rowsDate){slate=rows;syncScore(true)}
    },
    get active(){return index>=0},
    get paused(){return !canPlay()},
    get time(){return time},
    get duration(){return total},
    get seekable(){return !!player&&!!total},
    get hasNext(){return next()>=0},
    get hasPrevious(){return index>0},
    get video(){return source?.url?video:null},
    seek(t){
      if(!player||!Number.isFinite(t))return;
      player.seek(Math.max(0,Math.min(t,total||Infinity)));
    },
    setAudio:(level,silent)=>player?.setAudio(level,silent)
  });
})();
