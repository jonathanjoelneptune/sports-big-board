'use strict';
// The official iframe owns media delivery and its controls. Only load the
// API after a show is selected. A failed script must not poison later retries.
(() => {
  let loading,serial=0;
  function api(){
    if(window.YT?.Player)return Promise.resolve(window.YT);
    if(loading)return loading;
    loading=new Promise((resolve,reject)=>{
      const script=document.createElement('script');
      const previous=window.onYouTubeIframeAPIReady;
      const timeout=setTimeout(failed,12000);
      function release(){
        clearTimeout(timeout);
        script.onerror=null;
        if(window.onYouTubeIframeAPIReady===ready)window.onYouTubeIframeAPIReady=previous;
      }
      function failed(){
        release();
        script.remove();
        loading=null;
        reject(new Error('YouTube API unavailable'));
      }
      function ready(){
        if(window.YT?.Player){release();resolve(window.YT)}
        else failed();
        previous?.();
      }
      window.onYouTubeIframeAPIReady=ready;
      script.src='https://www.youtube.com/iframe_api';
      script.referrerPolicy='strict-origin-when-cross-origin';
      script.onerror=failed;
      document.head.appendChild(script);
    });
    return loading;
  }

  const clamp=(value,high)=>Math.min(high,Math.max(0,value));
  function create(container,options){
    const {id,start=0,end=null,onTime,onError,onAudio,onState}=options;
    let player,frame,observer,ready=false,closed=false,visible=false;
    let wantsPlay=true,waiting=true,reload=true,pendingSeek=null;
    let initTimer,clock,state,correctUntil=0,lastTime=start,sampled=null;
    let entered=false,advanced=false,startup=true,slow=false,progressAt=0,clockAt=0,loaded=0;
    let pendingStart=0,playRequested=false,loads=0,sampleAt=0;
    let volume=Math.round(clamp(options.volume??1,1)*100),muted=!!options.muted,audioUntil=0;
    const host=options.privacy?'https://www.youtube-nocookie.com':'https://www.youtube.com';

    function destroy(){
      if(closed)return;
      closed=true;
      clearTimeout(initTimer);
      clearInterval(clock);
      observer?.disconnect();
      document.removeEventListener('visibilitychange',visibility);
      try{player?.destroy()}catch(_){}
      frame?.remove();
    }
    function fail(code){
      if(closed)return;
      destroy();
      onError?.(code);
    }
    function notify(next){
      if(closed||state===next)return;
      state=next;
      onState?.(next);
    }
    function writeAudio(){
      if(!ready||closed)return;
      audioUntil=Date.now()+650;
      const silent=muted||startup||!!correctUntil;
      if(silent)player.mute();
      player.setVolume(volume);
      if(!silent)player.unMute();
    }
    function setAudio(level,silent){
      if(!Number.isFinite(level)||closed)return;
      volume=Math.round(clamp(level,1)*100);
      muted=!!silent;
      writeAudio();
    }
    function offset(seconds){
      const limit=end??player.getDuration();
      return start+clamp(seconds,limit>start?Math.max(0,limit-start-.05):Infinity);
    }
    function seek(seconds){
      if(closed||!Number.isFinite(seconds))return;
      if(!ready||reload){pendingSeek=seconds;return}
      sampled=null;
      clockAt=progressAt=Date.now();
      player.seekTo(offset(seconds),true);
    }
    function visibility(){
      sampleAt=clockAt=progressAt=Date.now();
      sampled=null;
      tryStart();
    }
    function tryStart(){
      if(closed||!ready||!wantsPlay||!waiting||document.hidden||!visible)return;
      waiting=false;
      sampleAt=clockAt=progressAt=Date.now();
      pendingStart=0;
      slow=false;
      try{
        if(reload){
          // Muted launch and a bounded load also work when the original click
          // preceded API readiness. A retry here stays in the click handler.
          startup=true;
          advanced=false;
          reload=false;
          loads++;
          playRequested=false;
          pendingStart=clockAt+2500;
          sampled=null;correctUntil=0;loaded=0;
          writeAudio();
          const startSeconds=offset(pendingSeek??(lastTime-start));
          pendingSeek=null;
          const request={videoId:id,startSeconds};
          if(end!==null)request.endSeconds=end;
          notify('buffering');
          player.loadVideoById(request);
        }else{
          if(pendingSeek!==null){seek(pendingSeek);pendingSeek=null}
          player.playVideo();
        }
      }catch(_){fail('api')}
    }
    function play(){
      if(closed||state==='playing'&&wantsPlay&&!slow)return;
      wantsPlay=waiting=true;
      tryStart();
    }
    function retry(){
      if(closed)return;
      reload=wantsPlay=waiting=true;
      tryStart();
    }
    function pause(){
      if(closed)return;
      wantsPlay=waiting=slow=false;
      if(ready)player.pauseVideo();
      notify('paused');
    }
    function complete(duration){
      if(!advanced)return fail('empty');
      destroy();
      if(duration>0)onTime?.(duration,duration);
      onState?.('ended');
    }

    // Buffering is not a rejection. Leave the official controls mounted.
    // A positive clock by itself can be a chapter's start or a seek.
    function checkProgress(code,t){
      if(!wantsPlay||waiting||document.hidden||!visible)return;
      const now=Date.now();
      // A sleep/wake, a hidden window or a heavily delayed timer isn't
      // evidence of a stalled stream. Require continuous observations.
      if(now<sampleAt||now-sampleAt>3500){
        sampled=null;
        clockAt=progressAt=now;
      }
      sampleAt=now;
      const fraction=Number(player.getVideoLoadedFraction?.());
      // Some ready players stay unstarted or cued after loadVideoById.
      // Ask once to play that same load before reporting a stall.
      if(code!==-1&&code!==5||fraction>0)pendingStart=0;
      if(pendingStart&&now>=pendingStart){
        pendingStart=0;
        playRequested=true;
        player.playVideo();
        return;
      }
      if(code===1&&sampled!==null&&t>sampled&&t-sampled<3){
        clockAt=progressAt=now;
        if(!advanced||slow){
          advanced=true;slow=false;
          options.onProgress?.();
        }
      }
      sampled=code===1?t:null;
      if(fraction>loaded){loaded=fraction;progressAt=now}
      if(!slow&&(now-progressAt>=8000||now-clockAt>=16000)){
        slow=true;
        options.onSlow?.({code,loaded:Number.isFinite(fraction)?loaded:null,advanced,
          clock:t,secondsWithoutProgress:Math.floor((now-clockAt)/1000),loads,playRequested});
      }
      // Retain recovery controls for a slow start. Only a prolonged lack
      // of both clock and download progress warrants reloading the source.
      if(!closed&&slow&&now-progressAt>=15000)fail('stalled');
    }
    function sample(code){
      if(!ready||closed)return;
      const actual=player.getVideoUrl?.();
      if(actual){
        const current=new URL(actual,location.origin).searchParams.get('v');
        if(current&&current!==id)return fail('source');
      }
      const t=player.getCurrentTime();
      const total=player.getDuration();
      const duration=Math.max(0,(end??total)-start)||0;
      if(code===0&&entered&&!startup){
        if(end!==null&&Math.max(lastTime,t||0)<end-1)return fail('bounds');
        return complete(duration);
      }
      if(!Number.isFinite(t)){checkProgress(code,NaN);return}
      if(entered&&!startup&&end!==null&&t>=end)return complete(duration);
      // YouTube seekTo clears endSeconds. Enforce the chapter after both
      // native and PocketReplay seeks, including keyframes before its start.
      if(code===1&&(t<start||(end!==null&&t>=end))){
        if(!correctUntil){
          correctUntil=Date.now()+4000;
          player.mute();
          player.seekTo(start,true);
        }else if(Date.now()>=correctUntil)fail('bounds');
        return;
      }
      if(code===1){
        entered=wantsPlay=true;
        waiting=false;
        if(startup||correctUntil){startup=false;correctUntil=0;writeAudio()}
        notify('playing');
      }
      if(closed)return;
      checkProgress(code,t);
      if(entered&&!startup&&(code===1||code===2)){
        lastTime=t;
        onTime?.(clamp(t-start,duration||Infinity),duration);
      }
      if(!closed&&!startup&&!correctUntil&&Date.now()>=audioUntil){
        const level=player.getVolume(),silent=player.isMuted();
        if(Number.isFinite(level)&&typeof silent==='boolean'&&(level!==volume||silent!==muted)){
          volume=level;muted=silent;
          onAudio?.(volume/100,muted);
        }
      }
    }
    const events={
      onReady(event){
        if(closed||ready)return;
        player=event.target;
        ready=true;
        clearTimeout(initTimer);
        clock=setInterval(()=>{
          if(closed)return;
          try{sample(player.getPlayerState())}catch(_){fail('api')}
        },end===null?250:100);
        tryStart();
      },
      onError:event=>fail(event.data||'api'),
      onAutoplayBlocked(){
        pendingStart=0;
        wantsPlay=waiting=false;
        notify('blocked');
      },
      onStateChange(event){
        if(closed||!ready)return;
        if(event.data===3&&wantsPlay)notify('buffering');
        if(event.data===2&&state!=='blocked'){
          wantsPlay=waiting=false;
          notify('paused');
        }
        sample(event.data);
      }
    };
    async function mount(){
      if(closed)return;
      if(typeof id!=='string'||!/^[\w-]{11}$/.test(id)||!Number.isSafeInteger(start)||start<0||
         end!==null&&(!Number.isSafeInteger(end)||end<=start))return fail('bounds');
      const yt=await api();
      if(closed)return;
      const params=new URLSearchParams({enablejsapi:1,origin:location.origin,controls:window.PocketDesktop||options.appControls?0:1,playsinline:1,rel:0,start});
      if(end!==null)params.set('end',end);
      frame=document.createElement('iframe');
      frame.id='pocket-youtube-'+(++serial);
      frame.title=options.title||'YouTube video';
      frame.referrerPolicy='strict-origin-when-cross-origin';
      frame.allow='autoplay; encrypted-media; fullscreen; picture-in-picture';
      frame.allowFullscreen=true;
      frame.src=host+'/embed/'+id+'?'+params;
      container.replaceChildren(frame);
      observer=new IntersectionObserver(entries=>{
        const next=entries[entries.length-1].intersectionRatio>.5;
        if(visible!==next){visible=next;visibility()}
      },{threshold:[.5,.51,1]});
      observer.observe(frame);
      document.addEventListener('visibilitychange',visibility);
      initTimer=setTimeout(()=>fail('ready'),20000);
      player=new yt.Player(frame,{host,events});
    }
    queueMicrotask(()=>mount().catch(()=>fail('api')));
    return Object.freeze({play,pause,retry,seek,setAudio,destroy});
  }
  window.PocketTube=Object.freeze({create});
})();
