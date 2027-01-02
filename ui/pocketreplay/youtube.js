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
    let player,frame,observer,ready=false,closed=false,entered=false;
    let visible=false,wantsPlay=true,waiting=true,pendingSeek=null;
    let initTimer,watchdog,clock,state,correctUntil=0,lastTime=0;
    let volume=Math.round(clamp(options.volume??1,1)*100),muted=!!options.muted,audioUntil=0;

    function destroy(){
      if(closed)return;
      closed=true;
      clearTimeout(initTimer);
      clearTimeout(watchdog);
      clearInterval(clock);
      observer?.disconnect();
      document.removeEventListener('visibilitychange',tryStart);
      try{player?.destroy()}catch(_){}
      frame?.remove();
    }
    function fail(code){
      if(closed)return;
      destroy();
      onError?.(code);
    }
    function guard(){
      clearTimeout(watchdog);
      watchdog=setTimeout(()=>fail('timeout'),18000);
    }
    function notify(next){
      if(closed||state===next)return;
      state=next;
      if(next==='buffering')guard();
      else clearTimeout(watchdog);
      onState?.(next);
    }
    function writeAudio(){
      if(!ready||closed)return;
      // Give postMessage time to apply a command before sampling native controls.
      audioUntil=Date.now()+500;
      if(muted||correctUntil)player.mute();
      player.setVolume(volume);
      if(!muted&&!correctUntil)player.unMute();
    }
    function setAudio(level,silent){
      if(!Number.isFinite(level)||closed)return;
      volume=Math.round(clamp(level,1)*100);
      muted=!!silent;
      writeAudio();
    }
    function seek(seconds){
      if(closed||!Number.isFinite(seconds))return;
      if(!ready){pendingSeek=seconds;return}
      const limit=end??player.getDuration();
      const offset=clamp(seconds,limit>start?Math.max(0,limit-start-.05):Infinity);
      player.seekTo(start+offset,true);
    }
    function tryStart(){
      if(closed||!ready||!wantsPlay||!waiting||document.hidden||!visible)return;
      waiting=false;
      guard();
      if(pendingSeek!==null){seek(pendingSeek);pendingSeek=null}
      player.playVideo();
    }
    function play(){
      if(closed||state==='playing'&&wantsPlay)return;
      wantsPlay=waiting=true;
      tryStart();
    }
    function pause(){
      if(closed)return;
      wantsPlay=waiting=false;
      if(ready)player.pauseVideo();
      notify('paused');
    }
    function complete(duration){
      destroy();
      if(duration>0)onTime?.(duration,duration);
      onState?.('ended');
    }

    // Calling seekTo drops YouTube's endSeconds constraint. Also check the
    // real clock after native seeks, not just the app's chapter slider.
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
      if(code===0&&entered){
        if(end!==null&&Math.max(lastTime,t||0)<end-1)return fail('bounds');
        return complete(duration);
      }
      if(!Number.isFinite(t))return;
      if(entered&&end!==null&&t>=end)return complete(duration);
      if(code===1&&(t<start||(end!==null&&t>=end))){
        if(!correctUntil){
          correctUntil=Date.now()+2000;
          player.mute();
          player.seekTo(start,true);
        }else if(Date.now()>=correctUntil)fail('bounds');
        return;
      }
      if(code===1){
        if(correctUntil){correctUntil=0;writeAudio()}
        entered=true;
        wantsPlay=true;
        waiting=false;
        notify('playing');
      }
      if(closed)return;
      if(entered&&(code===1||code===2)){
        lastTime=t;
        onTime?.(clamp(t-start,duration||Infinity),duration);
      }
      if(!closed&&!correctUntil&&Date.now()>=audioUntil){
        const level=player.getVolume(), silent=player.isMuted();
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
        writeAudio();
        clock=setInterval(()=>{
          if(closed)return;
          try{sample(player.getPlayerState())}catch(_){fail('api')}
        },end===null?250:100);
        tryStart();
      },
      onError:event=>fail(event.data||'api'),
      onAutoplayBlocked(){
        wantsPlay=waiting=false;
        notify('blocked');
      },
      onStateChange(event){
        if(closed||!ready)return;
        if(event.data===3)notify('buffering');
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
      const params=new URLSearchParams({enablejsapi:1,origin:location.origin,controls:1,playsinline:1,rel:0,start});
      if(end!==null)params.set('end',end);
      frame=document.createElement('iframe');
      frame.id='pocket-youtube-'+(++serial);
      frame.title=options.title||'YouTube video';
      frame.referrerPolicy='strict-origin-when-cross-origin';
      frame.allow='autoplay; encrypted-media; fullscreen; picture-in-picture';
      frame.allowFullscreen=true;
      frame.src='https://www.youtube.com/embed/'+id+'?'+params;
      container.replaceChildren(frame);
      // Only initiate scripted playback with the player in view.
      observer=new IntersectionObserver(entries=>{
        visible=entries[entries.length-1].intersectionRatio>.5;
        tryStart();
      },{threshold:[.5,.51,1]});
      observer.observe(frame);
      document.addEventListener('visibilitychange',tryStart);
      initTimer=setTimeout(()=>fail('timeout'),18000);
      player=new yt.Player(frame,{events});
    }
    queueMicrotask(()=>mount().catch(()=>fail('api')));
    return Object.freeze({play,pause,seek,setAudio,destroy});
  }
  window.PocketTube=Object.freeze({create});
})();
