"""Non-promoting smoke test of the official player on a public board page.

No media is downloaded to disk or relayed. Clock checks alone cannot verify
who narrated the segment or whether it contains the outcome.
"""
import os
from playwright.sync_api import sync_playwright

ORIGIN = 'https://jonathanjoelneptune.github.io/sports-big-board/media-audit-probe.html'
TESTS = [('M-4_Dk5Gcg0', 55, 161), ('OC25pRgsEsw', 345, 607), ('sLwd7GY7wnA', 324, 448), ('bs-jrOS0wls', 0, 20)]
SCRIPT = """
async ([id,start,end])=>{
    const tag=document.createElement('script');
    if(!window.YT?.Player) {
      const ok=await new Promise(resolve=>{
        window.onYouTubeIframeAPIReady=()=>resolve(true);
        tag.src='https://www.youtube.com/iframe_api';document.head.append(tag);
        setTimeout(()=>resolve(false),10000);
      });
      if(!ok)return 'API_UNAVAILABLE';
    }
    const host=document.createElement('div'); document.body.replaceChildren(host);
    return new Promise(resolve=>{
      let player,tick,watchdog,phase=0,first=null;
      function finish(msg){
        clearInterval(tick);clearTimeout(watchdog);
        try{player?.destroy()}catch(_){}
        resolve(msg);
      }
      function sample(){
        if(!player?.getCurrentTime)return;
        const t=player.getCurrentTime(),state=player.getPlayerState();
        if(state===1 && t>=start-0.3 && t<end){
          if(first===null){
            if(t>start+1.5)return finish('INCORRECT_START');
            first=t;
          }else if(!phase && t-first>=2){
            phase=1; player.seekTo(end-3,true);
          }else if(phase && t>=end-3.5)phase=2;
        }
        if(t>=end-0.1 && phase===2){
          player.pauseVideo();
          finish(t<=end+0.5?'START_ADVANCE_STOP':'LATE_STOP');
        }
      }
      watchdog=setTimeout(()=>finish('NO_PROOF_'+phase),22000);
      player=new YT.Player(host,{width:640,height:360,playerVars:{origin:location.origin,playsinline:1},
        events:{
          onReady:e=>{e.target.mute();e.target.loadVideoById({videoId:id,startSeconds:start,endSeconds:end});tick=setInterval(sample,100);},
          onError:e=>finish('PLAYER_ERROR_'+e.data),
          onAutoplayBlocked:()=>finish('AUTOPLAY_BLOCKED')
        }});
    })
}
"""


if __name__ == '__main__':
    with sync_playwright() as p:
        proxy = os.getenv('SBB_TEST_PROXY')
        browser = p.chromium.launch(executable_path=os.environ['SBB_CHROME_PATH'],
                                    proxy=dict(server=proxy) if proxy else None)
        for vid, start, end in TESTS:
            page = browser.new_page(ignore_https_errors=bool(proxy))
            try:
                page.goto(ORIGIN, timeout=16000, wait_until='domcontentloaded')
                print('Embed probe', vid, page.evaluate(SCRIPT,[vid,start,end]), flush=True)
            except Exception as error:
                print('Embed probe', vid, 'UNAVAILABLE', type(error).__name__, flush=True)
            finally:
                page.close()
        browser.close()
