'use strict';
// node cloud/github-pages/test_pocket_tv.js .pages-dist
// Fixture server rotates signatures and supplies real seekable VP8. Only
// Windows messages and the external YouTube clock are simulated.
const assert=require('node:assert/strict');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const {execFileSync}=require('node:child_process');
const {chromium}=require('playwright');
const root=path.resolve(process.argv[2]||'.pages-dist');
const base='https://board.test/sports-big-board/';
const headers={'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'*'};
const folder=fs.mkdtempSync(path.join(os.tmpdir(),'pocket-tv-'));
const file=path.join(folder,'test.webm');
execFileSync('ffmpeg',['-loglevel','error','-f','lavfi','-i','color=c=0x254665:s=320x180:r=12',
  '-t','38','-an','-c:v','libvpx','-deadline','realtime',file]);
const media=fs.readFileSync(file);
fs.rmSync(folder,{recursive:true,force:true});
function host(){
  if(top!==window)return;
  window.chrome??={};
  window.messages=[];
  chrome.webview={postMessage:m=>messages.push(m),addEventListener:(type,fn)=>{window.reply=data=>fn({data})}};
}
function player(){
  window.YT={Player:class {
    constructor(frame,{events}){
      this.events=events;this.time=0;this.state=-1;window.provider=this;
      queueMicrotask(()=>events.onReady({target:this}));
    }
    getPlayerState(){return this.state}
    change(data){this.state=data;this.events.onStateChange({target:this,data})}
    loadVideoById(request){this.request=request;this.time=request.startSeconds;this.playVideo()}
    playVideo(){this.change(1)}
    pauseVideo(){this.change(2)}
    getCurrentTime(){return this.time}
    getDuration(){return 130}
    getVideoLoadedFraction(){return 1}
    seekTo(t){this.time=t}
    setVolume(){} getVolume(){return 100} isMuted(){return true} mute(){} unMute(){} destroy(){this.closed=true}
  }};
  window.onYouTubeIframeAPIReady();
}
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.SBB_CHROME||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1280,height:720},timezoneId:'America/Los_Angeles'});
    page.setDefaultTimeout(8000);
    const errors=[];
    page.on('pageerror',e=>{errors.push(e.message);console.error(e.message)});
    const today=await page.evaluate(()=>new Date().toLocaleDateString('sv-SE'));
    let keys=['1','2','3'],nightly=false,signature=0,broken=false;
    const finish=new Date(Date.now()+3600000).toISOString();
    const playback={status:'eligible',checkedAt:new Date(Date.now()-10000).toISOString(),expiresAt:finish};
    const id='fixture0001';
    const title='NBA Nightly Recap';
    const episode={youtubeId:id,program:title,league:'NBA',period:'day',title,date:today,playback,
      channelId:'UCWJ2lWNubArHWmf3FIHbfcQ',durationSeconds:130,chapters:[{league:'NBA',date:today,canonicalEventKey:'NBA:2',
        eventId:'2',startSeconds:30,endSeconds:90,away:'Denver Nuggets',home:'Phoenix Suns',playback}]};
    let attempts=0;
    await page.addInitScript(host);
    // Speed up just the idle TV refresh. Leave player and provider clocks alone.
    await page.addInitScript(()=>{
      const schedule=window.setTimeout;
      window.setTimeout=(fn,ms,...args)=>schedule(fn,ms===120000&&fn.name==='refresh'?900:ms,...args);
    });
    await page.route('**/*',route=>{
      const url=new URL(route.request().url()),date=url.searchParams.get('date'),p=url.pathname;
      const json=data=>route.fulfill({headers,json:data});
      if(url.href.startsWith(base)){
        const file=path.resolve(root,p.slice('/sports-big-board/'.length));
        if(file.startsWith(root+path.sep)&&fs.existsSync(file))return route.fulfill({path:file});
      }
      if(url.hostname==='www.youtube.com'&&p==='/iframe_api')
        return route.fulfill({contentType:'application/javascript',body:'('+player.toString()+')()'});
      if(url.hostname==='www.youtube.com')return route.fulfill({contentType:'text/html',body:'<body>Test</body>'});
      if(p==='/api/ribbon-snapshot'){
        const eventPlans={},scoreRowsByLeague={};
        for(const eventId of date===today?keys:[]){
          const league=eventId==='2'?'NBA':'MLB',key=league+':'+eventId;
          (scoreRowsByLeague[league]??=[]).push({eventId,state:{status:'post',completed:true},awayScore:5,homeScore:3,
            awayTeam:({1:'Seattle Mariners',2:'Denver Nuggets',3:'San Diego Padres'})[eventId]||'Dodgers',
            homeTeam:league==='NBA'?'Phoenix Suns':'Oakland'});
          const primary={verifiedPlayable:true,mediaScope:'GAME',canonicalEventKey:key,scoreEventId:eventId,
            mediaUrl:'https://video.test/'+eventId+'.webm?token='+signature,durationSeconds:38,mediaId:key,height:1080};
          const alternate={...primary,mediaUrl:'https://video.test/'+eventId+'-720.webm',height:720};
          eventPlans[key]={date,league,canonicalEventKey:key,databaseAuthority:true,catalogPlayableCount:2,
            catalogTier:'GREEN',primary,playable:[alternate]};
        }
        return json({ok:true,date,scoreRowsByLeague,eventPlans});
      }
      if(p==='/api/hosted-roundups')return json({ok:true,ready:true,episodes:nightly?[episode]:[]});
      if(p==='/api/history/roundups')return json({ok:true,date,playable:date!==today?[]:[{
        title:'Best plays',league:'MLB',verifiedPlayable:true,collectionPeriodKey:date,collectionKind:'TOP_PLAYS',
        mediaScope:'DAY_LEAGUE',mediaUrl:'https://video.test/best.webm',durationSeconds:38}]});
      if(p==='/api/programming/top-plays')return json({ok:true,date,data:[]});
      if(p.endsWith('/news'))return json({headlines:[]});
      if(p.startsWith('/api/events/'))return json({data:{scoreboard:{periods:[{num:1,away:1,home:2}]}}});
      if(url.hostname==='video.test'){
        if(broken&&p==='/1.webm'){attempts++;return route.fulfill({status:503,headers})}
        const from=Number(/bytes=(\d+)/.exec(route.request().headers().range||'')?.[1]||0);
        return route.fulfill({status:206,headers:{...headers,'Accept-Ranges':'bytes',
          'Content-Range':'bytes '+from+'-'+(media.length-1)+'/'+media.length},
          contentType:'video/webm',body:media.subarray(from)});
      }
      return route.abort();
    });
    const loc=s=>page.locator(s),click=s=>loc(s).click();
    const playing=key=>page.waitForFunction(key=>!stage()&&games[pos]?.key===key&&!v.paused&&v.currentTime>.1,key);
    const key=k=>page.keyboard.press(k);
    const shot=async name=>{if(process.env.SHOTS)await page.screenshot({path:path.join(process.env.SHOTS,name+'.png')})};
    await page.goto(base+'ui/pocketreplay/index.html?desktop=1.0.0');
    await playing('MLB:1');
    await page.mouse.move(1277,350);
    await loc('#details').waitFor();
    await shot('hover');
    await page.mouse.move(850,265);
    await page.waitForTimeout(350);
    assert(await loc('#details').isVisible());
    await page.mouse.move(450,310);
    await loc('#details').waitFor({state:'hidden'});
    await page.mouse.move(1277,360);await loc('#details').waitFor();
    await key('b');await page.mouse.move(430,315);await page.waitForTimeout(400);
    assert(await loc('#details').isVisible());
    await key('b');await loc('#details').waitFor({state:'hidden'});
    await page.mouse.move(1278,10);await page.waitForTimeout(360);assert(await loc('#details').isHidden());
    await page.evaluate(()=>{v.currentTime=15});await key('j');
    await page.waitForFunction(()=>!v.seeking&&v.readyState>=2&&v.currentTime>=5&&v.currentTime<8);
    await page.mouse.dblclick(1024,340);
    await page.waitForFunction(()=>v.currentTime>15);
    signature++;
    await page.reload();await playing('MLB:1');
    assert(await page.evaluate(()=>v.currentTime>=15&&v.currentSrc.endsWith('token=1')));
    assert(!(await page.evaluate(()=>preference('resume.v1',''))).includes('?token'));
    await page.evaluate(()=>{v.currentTime=33.2});
    await loc('#upNext').waitFor();
    assert.match(await loc('#upNext').innerText(),/Padres/);
    await click('#skipNext');
    assert.match(await loc('#upNext').innerText(),/Nuggets/);
    assert.equal(await page.evaluate(()=>watchedSet(day()).size),0);
    await key('g');await shot('games');
    await click('.match[data-key="MLB:3"] [data-later]');
    await click('#tvTab');
    await loc('#teamList button').filter({hasText:'Padres'}).click();
    await shot('tv');
    await click('#laterList button:first-child');await playing('MLB:3');
    await key('g');await click('#optionsTab');
    await click('#keys');await click('#topmost');
    await loc('#placement').selectOption('right');
    assert.equal(await page.evaluate(()=>messages.at(-1)),'configure|1|0|1|right|1');
    await page.evaluate(()=>reply('desktopStatus|Busy shortcut'));
    assert.equal(await loc('#nativeStatus').textContent(),'Busy shortcut');
    await shot('settings');await click('#close');
    await page.evaluate(()=>{v.currentTime=18;reply('shortcut|replay');reply('shortcut|play')});
    await page.waitForFunction(()=>v.paused&&v.currentTime>7&&v.currentTime<10);
    await page.evaluate(()=>reply('shortcut|play'));
    await playing('MLB:3');
    await key('v');await click('#tvSwitch');
    await page.waitForFunction(()=>PocketTV.enabled&&!PocketTV.waiting);
    await playing('MLB:3');
    assert.equal(await page.evaluate(()=>PocketTV.next().key),'NBA:2');
    await page.evaluate(()=>{v.currentTime=37.8});await playing('NBA:2');
    await page.evaluate(()=>{v.currentTime=37.8});await playing('MLB:1');
    // No eligible extras yet. A second pass supplies game highlights, and
    // only six completed 38-second games can fund this 38-second top reel.
    for(const game of ['NBA:2','MLB:3','MLB:1']){
      await page.evaluate(()=>{v.currentTime=37.8});await playing(game);
    }
    await page.evaluate(()=>{v.currentTime=37.8});
    await page.waitForFunction(()=>stage()?.item?.title==='Best plays'&&stage().confirmed);
    await page.evaluate(()=>{$('showVideo').currentTime=37.8});
    await playing('NBA:2');
    assert.equal(await page.evaluate(()=>watchedSet(day()).size),7);
    keys.push('4');
    await page.waitForFunction(()=>PocketTV.next()?.key==='MLB:4');
    assert.equal(await page.evaluate(()=>games[pos].key),'NBA:2');
    await page.evaluate(()=>{v.currentTime=37.8});
    await playing('MLB:4');
    await key('v');await click('#tvSwitch');await click('#close');
    await key('g');await click('#optionsTab');
    await click('#gaming');
    await page.evaluate(()=>loadDay(day()));
    assert(await page.evaluate(()=>rows.find(x=>x.id==='4').url.endsWith('4-720.webm')&&
      games[pos].url.endsWith('4.webm?token=1')),'gaming preference does not interrupt an existing clip');
    await click('#close');
    await page.evaluate(()=>{localStorage.clear();v.currentTime=0});
    nightly=true;keys=['2','1'];
    await page.goto(base+'ui/pocketreplay/index.html?desktop=1.0.0&test=nightly');
    await page.waitForFunction(()=>window.provider?.state===1);
    await page.evaluate(()=>{provider.time=42;provider.change(1);provider.time=43;provider.change(1)});
    await page.waitForFunction(()=>stage()?.confirmed&&stage().time>=13);
    await page.mouse.move(1278,358);await loc('#details').waitFor();
    await shot('nbaPeek');
    await page.mouse.move(300,380);await loc('#details').waitFor({state:'hidden'});
    assert(await page.evaluate(()=>provider.state===1&&!provider.closed));
    await page.reload();
    await page.waitForFunction(()=>window.provider?.state===1);
    assert.equal(await page.evaluate(()=>provider.request.startSeconds),43);
    await page.evaluate(()=>{localStorage.clear()});
    keys=['1'];broken=true;nightly=false;
    await page.goto(base+'ui/pocketreplay/index.html?desktop=1.0.0&test=broken');
    await page.waitForFunction(()=>!v.paused&&v.currentTime>.1&&v.currentSrc.endsWith('/1-720.webm'));
    assert.equal(attempts,2);
    // Catch even a transient flash between sources. Check the live TV order
    // without imposing an extra preference for a particular league.
    await page.addInitScript(()=>{
      if(top!==window)return;
      localStorage.clear();localStorage.setItem('pocket.tv','false');
      document.addEventListener('DOMContentLoaded',()=>{
        window.flashes=[];
        function check(value){
          if(!value.includes('clean')||!value.includes('scores-idle'))flashes.push(value);
        }
        const bars=new MutationObserver(records=>{
          for(const r of records)check(r.oldValue);
          check(desk.className);
        });
        check(desk.className);
        bars.observe(desk,{attributes:true,attributeOldValue:true,attributeFilter:['class']});
        window.stopWatching=()=>bars.disconnect();
      },{capture:true,once:true});
    });
    await page.route('**/api/history/roundups*',route=>route.fulfill({headers,json:{ok:true,
      date:new URL(route.request().url()).searchParams.get('date'),playable:[]}}));
    keys=['1','2','3','4'];nightly=true;broken=false;
    await page.goto(base+'ui/pocketreplay/index.html?desktop=1.4.0&test=idle');
    await page.waitForFunction(()=>PocketTV.enabled&&!PocketTV.waiting&&games[pos]);
    await page.mouse.move(1278,4);await page.mouse.move(4,4);
    assert(await page.evaluate(()=>messages.includes('caption|1|mouse')));
    await page.evaluate(()=>loadDay(day()));
    const played=[];
    for(let i=0;i<4;i++){
      await page.waitForFunction(()=>stage()?window.provider?.state===1:!v.paused&&v.currentTime>.1);
      const current=await page.evaluate(()=>games[pos].key);
      played.push(current);
      const chapter=current==='NBA:2';
      if(chapter){
        await page.evaluate(()=>{provider.time=85;provider.change(1);provider.time=86;provider.change(1)});
        await page.waitForFunction(()=>stage()?.confirmed&&stage().time>=56);
      }else await page.evaluate(()=>{v.currentTime=33.2});
      await page.waitForTimeout(550);
      assert(await loc('#upNext').isHidden()&&await loc('#ticker').isVisible());
      assert(await loc('#details').isHidden(),'stationary pointer cannot reopen the next game preview');
      if(!i){await page.mouse.move(1278,340);await loc('#details').waitFor()}
      if(i===3)break;
      await page.evaluate(chapter=>{
        if(chapter){provider.time=90;provider.change(1)}
        else v.currentTime=37.8;
      },chapter);
      await page.waitForFunction(key=>games[pos]?.key&&games[pos].key!==key,current);
    }
    assert.deepEqual(played.sort(),['MLB:1','MLB:3','MLB:4','NBA:2']);
    assert.deepEqual(await page.evaluate(()=>{stopWatching();return flashes}),[]);
    await page.mouse.move(1278,370);await loc('#details').waitFor();
    // The queue must vet every fallback as well as the preferred video.
    const cuts=await page.evaluate(()=>{
      const g=rows.find(g=>g.key==='MLB:1');
      const template={...g.tvCuts[0],recapTier:'green',title:'Game highlights'};
      const source=(mediaId,recapTier,durationSeconds)=>({...template,mediaId,recapTier,durationSeconds,
        mediaUrl:'https://video.test/'+mediaId+'.webm'});
      const a=source('first','blue',18),b=source('second','blue',23);
      const short=source('short','green',70),full=source('full','green',182),long=source('long','extended',560);
      const fake={...source('opinion','green',194),title:'Should the Cowboys sign George Pickens next season?'};
      const embed={...long,mediaUrl:'',youtubeId:'fixture0701',sourceAuthority:'TRUSTED_BROADCAST',embedValidated:true};
      const pick=(tvCuts,turn=0)=>PocketCuts.pick({...g,tvCuts},turn);
      const pool=[fake,a,long,short,b,full,full];
      const reel=pick([a,b]);
      return [pick(pool).url,pick(pool).alternate.mediaUrl,pick(pool,2).url,
        PocketCuts.following(reel)?.url,!!pick([fake]),pick([embed])?.tvProgram.id,
        !!pick([{...embed,embedValidated:false}]),!!pick([{...embed,verifiedUntil:'2000-01-01'}]),
        !!pick([{...embed,title:'NBA Nightly Recap'}]),!!pick([{...embed,durationSeconds:1800}])];
    });
    assert.deepEqual(cuts,['https://video.test/full.webm','https://video.test/short.webm',
      'https://video.test/long.webm','https://video.test/second.webm',false,'fixture0701',false,false,false,false]);
    assert.deepEqual(errors,[]);
    console.log('PASS TV, favorites, same-window chapters, right-edge preview and pin, resume, skip, Windows settings, direct recovery and idle transitions');
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
