'use strict';
// Keep the paused game element and its queue intact. Only one show source
// owns the transport, including while a provider or fallback is loading.
(() => {
  const video=$('showVideo'),tube=$('tube'),surface=$('show-stage');
  const notice=$('notice'),actions=$('showActions'),external=actions.querySelector('a');
  const back=$('returnGame'),retry=$('retryShow'),other=$('otherShow'),instead=$('instead');
  let items=[],index=-1,request,source,player,timer,attempt=0;
  let state='idle',time=0,total=0,resumeAfterDialog=false,confirmed=false,finishedDay=false;
  let slowTimer,substitute;
  const visible=()=>!desk.querySelector('dialog[open]');
  const canPlay=()=>state==='playing'||state==='buffering';
  function next(){
    return items.findIndex((entry,i)=>i>index&&!watched(entry)&&PocketShows.allowed(entry));
  }
  function transition(value,message=''){
    state=value;
    notice.textContent=message;
    ui();
  }
  function release(){
    ++attempt;
    clearTimeout(timer);
    clearTimeout(slowTimer);slowTimer=null;
    player?.destroy();
    player=null;
    if(video.hasAttribute('src')){
      video.pause();
      video.removeAttribute('src');
      video.load();
    }
    desk.classList.remove('embedded');
    video.hidden=tube.hidden=true;
    source=null;
    actions.hidden=true;
    instead.hidden=true;
    instead.onclick=null;
    external.hidden=true;
    external.removeAttribute('href');
    delete surface.dataset.playback;
  }
  function leave(){
    request?.abort();
    release();
    state='idle';
    items=[];index=-1;
    resumeAfterDialog=false;
    surface.hidden=back.hidden=true;
    desk.classList.remove('showing');
    notice.textContent='';
    $('title').textContent=$('tag').textContent=$('count').textContent='';
    if(games[pos])paintGame(games[pos]);
    ui();clock();
  }
  back.onclick=()=>{
    leave();
    desk.focus({preventScroll:true});
    if(games[pos]&&finishedDay)caughtUp();
    else if(games[pos])play();
    else drawer(true);
  };
  function describe(item){
    $('title').textContent=item.title;
    const date=make('time',pretty(item.date));
    date.dateTime=item.date;
    const genre={studio:'Studio',top:'Top plays',commentary:'Commentary',daily:'Roundup'}[item.kind];
    $('tag').replaceChildren(make('b',genre),make('span',[item.league!=='ALL'&&item.league,item.source].filter(Boolean).join(' · ')),date);
    $('count').textContent=(index+1)+' of '+items.length;
    $('stats').hidden=true;
    back.textContent=games[pos]?'Return to game':'Browse games';
    back.hidden=false;
    total=Number(item.seconds)||0;
    time=0;
    clock();
  }
  function start(lineup,position){
    if(!lineup[position])return;
    if(index<0){finishedDay=!$('finish').hidden;pause()}
    resumeAfterDialog=false;
    if(queue.open)drawer(false,desk);
    items=lineup;
    surface.hidden=false;
    desk.classList.add('showing');
    begin(position);
    markCurrent();
  }
  function step(direction){
    const position=direction<0?index-1:next();
    if(position>=0)begin(position);
  }
  function begin(position,refresh=false){
    request?.abort();
    request=new AbortController();
    substitute=null;
    release();
    index=position;
    const item=items[index];
    describe(item);
    if(refresh)PocketShows.forgetFailure(item);
    transition('checking','Checking playback…');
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
    if(replacements.length)launch(replacements.shift(),replacements);
    else unavailable(owner,item,error,!!same||!item.episode);
  }
  // Fetch a fallback only after a slow start or refusal. Share that single
  // lookup across provider attempts and drop it on any queue change.
  async function findSubstitute(item,signal){
    const lookup=new AbortController(),deadline=setTimeout(()=>lookup.abort(),8000);
    const cancel=()=>lookup.abort();
    signal.addEventListener('abort',cancel,{once:true});
    try{return await PocketShows.substitute(item,lookup.signal)}
    catch(_){return null}
    finally{
      clearTimeout(deadline);
      signal.removeEventListener('abort',cancel);
    }
  }
  async function offerSubstitute(item,signal){
    const own=attempt;
    const alt=await (substitute??=findSubstitute(item,signal));
    if(!alt||signal.aborted||own!==attempt||!['unavailable','buffering'].includes(state))return;
    if(state==='buffering')retry.hidden=other.hidden=true;
    instead.textContent=alt.label;
    instead.onclick=alt.play;
    instead.hidden=actions.hidden=false;
  }
  async function unavailable(owner,item,error,listed){
    const {signal}=owner;
    const issue=error===153?'YouTube couldn’t identify this player.':
      error==='timeout'?'The video didn’t start in time.':
      error==='api'?'The player didn’t respond.':
      error==='bounds'?'This segment couldn’t play within its time limits.':
      'This show can’t play here right now.';
    transition('unavailable',issue);
    other.hidden=next()<0;
    retry.hidden=false;
    actions.hidden=false;
    await offerSubstitute(item,signal);
    if(signal.aborted)return;
    if(item.id&&listed){
      external.href='https://www.youtube.com/watch?v='+item.id+(item.clip?'&t='+item.clip.startSeconds+'s':'');
      external.hidden=false;
    }
  }
  function complete(){
    if(!source)return;
    const finished=source;
    release();
    if(confirmed)setWatched(finished.date,[finished],true);
    const following=next();
    if(following>=0){begin(following);return}
    retry.hidden=other.hidden=true;
    actions.hidden=false;
    instead.textContent='Browse shows';
    instead.onclick=()=>drawer(true,null,true);
    instead.hidden=false;
    transition('ended','End of this lineup. Press Play to replay.');
    clock();
  }
  function launch(item,replacements=null){
    const own=++attempt;
    const live=()=>own===attempt;
    source=item;
    describe(item);
    confirmed=false;
    surface.dataset.playback='starting';
    transition('buffering',item.physical===items[index].physical?'Loading show…':'Trying another source…');
    function offerWhileLoading(){
      if(!item.id||!['studio','commentary'].includes(item.kind))return;
      if(substitute)void offerSubstitute(items[index],request.signal);
      else if(!slowTimer)slowTimer=setTimeout(()=>{
        slowTimer=null;
        if(live()&&state==='buffering')void offerSubstitute(items[index],request.signal);
      },4000);
    }
    offerWhileLoading();
    function fail(code){
      if(!live())return;
      PocketShows.rememberFailure(item,code);
      release();
      transition('checking','Looking for another source…');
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
      if(!confirmed&&state==='playing'&&t>0){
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
      if(value==='buffering')offerWhileLoading();
      else{
        clearTimeout(slowTimer);slowTimer=null;
        actions.hidden=true;
      }
      if(value==='playing'||value==='paused'){clearTimeout(timer);clock()}
      transition(value,value==='blocked'?'Press Play to start.':value==='buffering'?'Buffering…':'');
    }
    if(item.id){
      tube.hidden=false;
      desk.classList.add('embedded');
      player=PocketTube.create(tube,{
        id:item.id,title:item.title,start:item.clip?.startSeconds||0,end:item.clip?.endSeconds??null,
        volume:v.volume,muted:v.muted,onTime:update,onState:change,onError:fail,
        onAudio(level,silent){
          if(!live())return;
          if(level>0){v.volume=level;loudness=Math.round(level*100);save('volume',loudness)}
          v.muted=silent||!level;
          audioUI();
        }
      });
      if(!visible()){resumeAfterDialog=true;player.pause()}
    }else{
      const events=new AbortController();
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
        destroy:()=>events.abort()
      };
      video.playbackRate=1;
      video.hidden=false;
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
    else if(player)player.play();
    else if(state==='ended'||state==='unavailable')begin(index,true);
  }
  // The hosted player must never be obscured by an app dialog while playing.
  new MutationObserver(()=>{
    if(index<0)return;
    if(!visible()){
      if(canPlay()){resumeAfterDialog=true;stop()}
    }else if(resumeAfterDialog){
      resumeAfterDialog=false;
      player?.play();
    }
  }).observe(desk,{attributes:true,attributeFilter:['open'],subtree:true});
  retry.onclick=()=>begin(index,true);
  other.onclick=()=>step(1);
  window.PocketStage=Object.freeze({
    start,leave,toggle,step,
    get active(){return index>=0},
    get paused(){return !canPlay()},
    get time(){return time},
    get duration(){return total},
    get seekable(){return !!player&&!!total},
    get hasNext(){return next()>=0},
    get hasPrevious(){return index>0},
    get video(){return source?.url?video:null},
    seek:t=>player?.seek(t),setAudio:(level,silent)=>player?.setAudio(level,silent)
  });
})();
