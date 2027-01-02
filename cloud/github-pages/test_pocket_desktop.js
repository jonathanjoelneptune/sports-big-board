'use strict';
// SBB_CHROME=/path/to/chromium node cloud/github-pages/test_pocket_desktop.js .pages-dist
// Offline browser regression. Only the direct fixture decodes real video.
// The YouTube API and WinForms host are doubles, not proof of live NBA delivery.
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const {execFileSync}=require('node:child_process');
const {chromium}=require('playwright');
const root=path.resolve(process.argv[2]||'.pages-dist');
const base='https://board.test/sports-big-board/',entry=base+'ui/pocketreplay/';
const headers={'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'*'};
const media=seconds=>execFileSync('ffmpeg',['-loglevel','error','-f','lavfi','-i',
  'color=c=0x244e65:s=320x180:r=12','-t',String(seconds),'-an','-c:v','libvpx','-deadline','realtime','-f','webm','pipe:1']);
const show=media(4),game=media(45);
const daily='https://video.test/nightly.webm',recap='https://video.test/game.webm';

function episode(day,youtubeId,durationSeconds,status){
  const date='2026-12-'+day;
  const playback={status,reason:status==='blocked'?'embedding_disabled':'publisher_allows_embed',
    checkedAt:new Date(Date.now()-60000).toISOString(),expiresAt:new Date(Date.now()+3600000).toISOString()};
  return {youtubeId,date,period:'day',league:'NBA',program:'NBA Nightly Recap',durationSeconds,playback,
    title:"NBA's Nightly Recap | December "+day+', 2026',chapters:[]};
}
const allowed=episode(12,'bs-jrOS0wls',4,'eligible'); // shortened to match the direct fixture
const blocked=episode(31,'tVmwC-ORBSs',1505,'blocked');
blocked.chapters.push({date:blocked.date,league:'NBA',eventId:'1',canonicalEventKey:'NBA:1',
  away:'Denver Nuggets',home:'Minnesota Timberwolves',startSeconds:153,endSeconds:289,playback:blocked.playback});
const direct={date:allowed.date,league:'NBA',competitionId:'NBA',mediaScope:'DAY_LEAGUE',collectionKind:'DAILY_RECAP',
  collectionPeriodKey:allowed.date,sourceLabel:'NBA',youtubeId:allowed.youtubeId,title:allowed.title,
  verifiedPlayable:true,verifiedUntil:allowed.playback.expiresAt,durationSeconds:allowed.durationSeconds,mediaUrl:daily};

function installBridge(){
  if(window!==top)return;
  const listeners=[];
  window.hostMessages=[];
  window.hostReply=data=>listeners.forEach(fn=>fn({data}));
  window.chrome??={};
  window.chrome.webview={
    postMessage(message){hostMessages.push(message)},
    addEventListener(type,fn){if(type==='message')listeners.push(fn)}
  };
}
function installYouTube(){
  window.YT={Player:class {
    constructor(frame,{events}){
      this.events=events;this.state=-1;this.time=0;window.mockPlayer=this;
      queueMicrotask(()=>events.onReady({target:this}));
    }
    change(data){this.state=data;this.events.onStateChange({target:this,data})}
    loadVideoById(request){this.request=request;this.id=request.videoId;this.time=request.startSeconds;this.playVideo()}
    playVideo(){this.change(1)}
    pauseVideo(){this.change(2)}
    getPlayerState(){return this.state}
    getCurrentTime(){return this.time}
    getDuration(){return this.id==='VLoOXjgOePA'?1399:4}
    getVideoLoadedFraction(){return 1}
    seekTo(t){this.time=t}
    setVolume(v){this.volume=v}
    getVolume(){return this.volume}
    mute(){this.muted=true}
    unMute(){this.muted=false}
    isMuted(){return this.muted}
    destroy(){this.closed=true}
  }};
  window.onYouTubeIframeAPIReady();
}

(async()=>{
  const browser=await chromium.launch({executablePath:process.env.SBB_CHROME||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1280,height:680},timezoneId:'America/Los_Angeles',hasTouch:true});
    const errors=[],lookups=[],popups=[],mediaRequests=[],embeds=[];
    const studio='https://espnmedia-cdn.akamaized.net/espn/media/test/firsttake.mp4';
    let directAvailable=false,feeds=0,failStudio=false;
    page.setDefaultTimeout(7000);
    page.on('pageerror',error=>{errors.push(error.message);console.error(error.message)});
    page.context().on('page',other=>popups.push(other.url()));
    await page.context().route('**/*',async route=>{
      const url=new URL(route.request().url()),p=url.pathname,date=url.searchParams.get('date');
      const json=data=>route.fulfill({json:data,headers});
      if(url.href.startsWith(base)){
        const file=path.resolve(root,p.slice('/sports-big-board/'.length)+(p.endsWith('/')?'index.html':''));
        if(file.startsWith(root+path.sep)&&fs.existsSync(file))return route.fulfill({path:file});
        return route.abort();
      }
      if(url.href==='https://www.youtube.com/iframe_api')
        return route.fulfill({contentType:'application/javascript',body:'('+installYouTube.toString()+')()'});
      if(url.hostname==='www.youtube.com'&&p.startsWith('/embed/')){
        embeds.push(p);
        return route.fulfill({contentType:'text/html',body:'<body>Player</body>'});
      }
      if(url.hostname==='video.test'){
        mediaRequests.push(url.href);
        if(url.href!==daily&&url.href!==recap)return route.abort();
        return route.fulfill({headers,contentType:'video/webm',body:url.href===daily?show:game});
      }
      if(url.hostname==='now.core.api.espn.com'){
        feeds++;
        const stamp=new Date(Date.now()-10000).toISOString();
        return json({headlines:[{video:[{
          id:12345678,source:'espn',duration:74,headline:'First Take studio analysis',originalPublishDate:stamp,
          premium:false,syndicatable:true,deviceRestrictions:{type:'whitelist',devices:['desktop']},
          timeRestrictions:{embargoDate:stamp,expirationDate:new Date(Date.now()+3600000).toISOString()},
          categories:[{type:'series',description:'First Take'}],links:{source:{href:studio}}
        }]}]});
      }
      if(url.href===studio){
        if(failStudio)return route.abort();
        return route.fulfill({headers,contentType:'video/webm',body:show});
      }
      if(p==='/api/ribbon-snapshot')return json({ok:true,date,scoreRowsByLeague:{NBA:[
        {eventId:'1',state:{status:'post',completed:true,description:'Final'},awayTeam:'Nuggets',homeTeam:'Timberwolves'}]},
        eventPlans:{'NBA:1':{date,league:'NBA',canonicalEventKey:'NBA:1',databaseAuthority:true,catalogPlayableCount:1,
          catalogTier:'GREEN',primary:{verifiedPlayable:true,mediaScope:'GAME',canonicalEventKey:'NBA:1',
            scoreEventId:'1',mediaUrl:recap,durationSeconds:45}}}});
      if(p==='/api/hosted-roundups')return json({ok:true,ready:true,episodes:[allowed,blocked]});
      if(p==='/api/history/roundups'){
        lookups.push([date,url.searchParams.get('league')]);
        const invalid='https://video.test/wrong.webm';
        const playable=[{...direct,mediaUrl:invalid,mediaScope:'GAME'},{...direct,mediaUrl:invalid,verifiedPlayable:false},
          {...direct,mediaUrl:invalid,collectionPeriodKey:blocked.date},{...direct,mediaUrl:invalid,youtubeId:blocked.youtubeId},
          {...direct,mediaUrl:invalid,collectionKind:'TOP_PLAYS'},{...direct,mediaUrl:invalid,verifiedUntil:'2000-01-01'},
          {...direct,mediaUrl:'https://www.youtube.com/file.mp4'},{...direct,mediaUrl:null}];
        if(directAvailable)playable.push(direct);
        return json({ok:true,date,playable});
      }
      if(p==='/api/ticker/edition'){
        const stamp=new Date().toISOString();
        return json({schemaVersion:11,checkedAt:stamp,generatedAt:stamp,
          leagues:[{league:'NBA',items:[{headline:'Overtime in Denver',occurredAt:stamp}]}]});
      }
      return route.abort();
    });
    const $=selector=>page.locator(selector);
    const playing=()=>page.waitForFunction(()=>v.currentSrc==='https://video.test/game.webm'&&!v.paused&&v.currentTime>.1);
    const noEscape=async()=>{
      assert.deepEqual(popups,[]);
      assert(['0.7.0','0.7.1','0.7.2','0.7.3','0.7.4','1.0.0'].some(v=>page.url()===entry+'?desktop='+v));
      assert.equal(await $('a[target="_blank"]:visible').count(),0);
    };
    const choose=async(method,item,chapter=false)=>{
      await page.mouse.move(260,240);
      await $('#programs').click();
      await $('[data-show-kind=nightly]').click();
      await $('#desktopMethod').selectOption(method);
      const row=$('button[data-video="'+item.youtubeId+'"]'+(chapter?':not([data-full])':'[data-full]'));
      const group=$('#show-list details').filter({has:row});
      await group.waitFor();
      if(!await group.evaluate(el=>el.open))await group.locator('summary').click();
      await noEscape();
      await row.click();
    };
    const back=async()=>{
      await noEscape();
      await $('#returnGame').click();
      await playing();
    };
    // A query string cannot turn an ordinary browser into a privileged desktop host.
    await page.goto(entry+'?desktop=0.7.3');
    assert(!await page.evaluate(()=>!!window.PocketDesktop));
    await page.addInitScript(installBridge);
    await page.goto(entry);
    assert(!await page.evaluate(()=>!!window.PocketDesktop));
    await page.goto(entry+'?desktop=0.7.2');
    await playing();
    assert.equal(await page.evaluate(()=>PocketDesktop.version),'0.7.2');

    await choose('direct',allowed);
    await $('#show-notice p[data-direct=missing]').waitFor();
    assert.equal(await $('#show-list [data-video]:not([data-full])').count(),0,'direct mode must not offer chapters');
    assert.deepEqual(lookups,[[allowed.date,'NBA']]);
    assert(await $('#queue').isVisible());
    assert.deepEqual(await page.evaluate(()=>hostMessages.filter(m=>m.startsWith('watch|'))),[]);
    assert.deepEqual(embeds,[]);
    assert(mediaRequests.every(url=>url===recap),'no substitute recap or mismatched daily file');
    directAvailable=true;
    await page.reload();
    await playing();
    await choose('direct',allowed);
    await page.waitForFunction(url=>{
      const video=document.querySelector('#showVideo');
      return video.currentSrc===url&&!video.paused&&video.currentTime>.1&&video.getVideoPlaybackQuality().totalVideoFrames>0;
    },daily);
    assert(await page.evaluate(()=>v.paused&&!queue.open));
    assert(mediaRequests.every(url=>url===recap||url===daily));
    await back();

    await choose('embed',allowed);
    await page.waitForFunction(()=>window.mockPlayer?.state===1);
    const src=new URL(await $('#tube iframe').getAttribute('src'));
    assert.equal(src.origin,'https://www.youtube.com');
    assert.equal(src.pathname,'/embed/'+allowed.youtubeId);
    assert.equal(src.searchParams.get('controls'),'0');
    assert.equal(src.searchParams.get('origin'),new URL(base).origin);
    assert(await page.evaluate(()=>v.paused&&!queue.open));
    await $('#play').click();
    await $('#volume').fill('32');
    await $('#scrub').fill('2');
    assert.deepEqual(await page.evaluate(()=>[mockPlayer.state,mockPlayer.volume,mockPlayer.time]),[2,32,2]);
    await $('#play').click();
    await page.evaluate(()=>{mockPlayer.time=2.5});
    await page.waitForFunction(()=>PocketStage.time===2.5);

    // The native watch control is a sibling of the app WebView. Verify that its
    // requested rectangle follows the stage and disappears behind the drawer.
    const box=async(id,hidden=false)=>page.waitForFunction(({id,hidden})=>{
      const last=hostMessages.filter(m=>m.startsWith('box|'+id+'|')).at(-1);
      if(!last)return false;
      const values=last.split('|').slice(2).map(Number);
      if(hidden)return values[2]===0&&values[3]===0;
      const {x,y,width,height}=document.querySelector('#show-stage').getBoundingClientRect();
      const expected=[x,y,width,height,innerWidth,innerHeight];
      return values.length===6&&width>200&&height>200&&values.every((v,i)=>Math.abs(v-expected[i])<=1);
    },{id,hidden});
    async function watch(method,item,seconds,previous){
      const before=await page.evaluate(()=>hostMessages.length);
      if(method==='handoff')await $('#useWatch').click();
      else await choose(method,item,seconds>0);
      await page.waitForFunction(n=>hostMessages.slice(n).some(m=>m.startsWith('watch|')),before);
      const messages=await page.evaluate(n=>hostMessages.slice(n).filter(m=>m.startsWith('watch|')),before);
      assert.equal(messages.length,1);
      const id=messages[0].split('|')[1];
      assert.match(id,/^\d+$/);
      assert.equal(messages[0],['watch',id,item.youtubeId,seconds].join('|'));
      await page.evaluate(id=>hostReply('state|'+id+'|ready'),id);
      await box(id);
      assert(await page.evaluate(()=>v.paused&&!queue.open&&!document.querySelector('#tube iframe')));
      // Only the legacy host sends the old unavailable notice in this test.
      if(method==='watch'&&await page.evaluate(()=>PocketDesktop.version==='0.7.2')){
        assert.equal(await page.evaluate(()=>preference('showMethod','auto')),'watch');
        await page.evaluate(id=>hostReply('state|'+id+'|signin'),id);
        assert.match(await $('#notice').innerText(),/can’t sign in to YouTube/);
        assert(await $('#notice').isVisible());
        assert(await $('#retryShow').isHidden());
        assert(await $('#openShowWindow').isHidden());
        assert(await $('#returnGame').isVisible());
        await page.setViewportSize({width:853,height:453});
        await box(id);
        assert(await page.evaluate(()=>desk.scrollHeight<=desk.clientHeight&&desk.scrollWidth<=desk.clientWidth),
          'sign-in notice and ticker fit the scaled half display');
        await page.setViewportSize({width:1280,height:680});
        await $('#dismissSignIn').click();
        assert(await $('#showActions').isHidden());
        assert.equal(await $('#notice').textContent(),'');
        assert.equal(feeds,0);
        await page.evaluate(id=>hostReply('state|'+id+'|signin'),id);
        await page.evaluate(id=>hostReply('state|'+id+'|ready'),id);
        assert(await $('#browseESPN').isHidden());
      }
      if(previous){
        assert.notEqual(previous,id);
        await page.evaluate(token=>hostReply('state|'+token+'|failed'),previous);
        assert(await $('#showActions').isHidden(),'stale failures cannot interrupt a newer episode');
      }
      if(method==='watch'&&await page.evaluate(()=>PocketDesktop.version==='0.7.4')){
        const before=(await $('#show-stage').boundingBox()).height;
        await page.mouse.move(600,280);
        await page.waitForFunction(h=>$('show-stage').clientHeight>h+110,before);
        await box(id);
        await $('#wakeControls').tap();
        await $('#returnGame').waitFor();
        await box(id);
      }
      await noEscape();
      await page.setViewportSize({width:1024,height:544});
      await box(id);
      await $('#programs').click();
      await box(id,true);
      await $('#close').click();
      await box(id);
      await page.setViewportSize({width:1280,height:680});
      await box(id);
      await back();
      await page.waitForFunction(id=>hostMessages.includes('close|'+id),id);
      return id;
    }
    const handoff=await watch('handoff',allowed,2);
    assert(await page.evaluate(()=>mockPlayer.closed));
    const first=await watch('watch',allowed,0,handoff);
    await watch('auto',blocked,153,first);
    await choose('embed',blocked);
    assert.match(await $('#show-notice p').innerText(),/publisher requires the Watch page/i);
    assert(await $('#queue').isVisible(),'publisher restrictions block manual embed');
    assert.deepEqual(embeds,['/embed/'+allowed.youtubeId]);
    await $('#close').click();
    await choose('auto',allowed);
    await page.waitForFunction(()=>window.mockPlayer?.state===1&&!mockPlayer.closed);
    const count=await page.evaluate(()=>hostMessages.length);
    await page.evaluate(()=>mockPlayer.events.onError({target:mockPlayer,data:101}));
    const routed=await page.evaluate(n=>hostMessages.slice(n).filter(m=>m.startsWith('watch|')),count);
    assert.equal(routed.length,1);
    assert.deepEqual(routed[0].split('|').slice(2),[allowed.youtubeId,'0']);
    assert(await page.evaluate(()=>mockPlayer.closed&&!document.querySelector('#tube iframe')));
    const activeId=routed[0].split('|')[1];
    await page.evaluate(id=>hostReply('state|'+id+'|signin'),activeId);
    await box(activeId);
    assert.equal(feeds,0,'no ESPN requests until ESPN is selected');
    assert.equal(await $('#title').textContent(),allowed.title);
    await $('#browseESPN').click();
    await box(activeId,true);
    assert.equal(await $('[data-show-kind=espn]').getAttribute('aria-pressed'),'true');
    const segment=$('#show-list button[data-espn="12345678"][data-series="First Take"]');
    await segment.waitFor();
    assert.equal(feeds,4);
    assert(await $('#desktopMethod').isHidden());
    assert(await page.evaluate(id=>!hostMessages.includes('close|'+id)&&v.paused&&
      !document.querySelector('#showVideo').hasAttribute('src'),activeId),'browsing must not switch shows');
    await $('#close').click();
    await box(activeId);
    assert.equal(await $('#title').textContent(),allowed.title);
    await back();
    assert(await $('#browseESPN').isHidden());
    await $('#programs').click();
    await $('[data-show-kind=espn]').click();
    await segment.waitFor();
    const previous=await page.evaluate(()=>hostMessages.filter(m=>m.startsWith('watch|')).length);
    failStudio=true;
    await segment.click();
    await $('#retryShow').waitFor();
    assert.match(await $('#notice').innerText(),/ESPN segment is unavailable/);
    failStudio=false;
    await $('#retryShow').click();
    await page.waitForFunction(url=>{
      const video=document.querySelector('#showVideo');
      return video.dataset.espn==='12345678'&&video.currentSrc===url&&!video.paused&&video.currentTime>.1&&
        video.getVideoPlaybackQuality().totalVideoFrames>0;
    },studio);
    assert(await page.evaluate(()=>v.paused&&!queue.open&&!document.querySelector('#tube iframe')));
    assert.equal(await page.evaluate(()=>hostMessages.filter(m=>m.startsWith('watch|')).length),previous);
    await back();
    await $('#programs').click();
    await $('[data-show-kind=nightly]').click();
    await $('#desktopMethod').selectOption('watch');
    await $('#desktopMethod').selectOption('direct');
    await noEscape();
    await page.goto(entry+'?desktop=0.7.1');
    await playing();
    await $('#programs').click();
    assert.equal(await $('#desktopMethod').inputValue(),'watch','last regular mode persists between launches');
    assert.equal(await page.evaluate(()=>PocketDesktop.version),'0.7.1');
    await page.goto(entry+'?desktop=0.7.0');
    await playing();
    assert.equal(await page.evaluate(()=>PocketDesktop.version),'0.7.0');
    await page.goto(entry+'?desktop=0.7.3');
    await playing();
    assert.equal(await page.evaluate(()=>PocketDesktop.version),'0.7.3');
    await watch('watch',allowed,0);
    await page.goto(entry+'?desktop=0.7.4');
    await playing();
    assert.equal(await page.evaluate(()=>PocketDesktop.version),'0.7.4');
    await watch('watch',allowed,0);
    // A saved Watch page preference must not hijack a score click. Two
    // Jan 1 chapters and an unmarked tail use the real episode offsets.
    const date='2027-01-01',id='VLoOXjgOePA',playback={...allowed.playback,status:'device'};
    const firstGame='401910238',secondGame='401910237';
    const clip=(eventId,away,home,startSeconds,endSeconds)=>({date,league:'NBA',playback,
      eventId,canonicalEventKey:'NBA:'+eventId,away,home,startSeconds,endSeconds});
    const chapters=[
      {...clip(firstGame,'Philadelphia 76ers','Milwaukee Bucks',0,195),
        narrationVerified:true,verifiedPlayable:true,verifiedUntil:playback.expiresAt},
      clip(secondGame,'LA Clippers','Toronto Raptors',195,396),
      clip('3','In progress','Live',400,450),clip('4','Collision','A',470,500),
      clip('5','Collision','B',480,510),{...clip('6','Wrong date','Away',530,580),date:'2026-12-31'},
      clip('7','Wrong key','Home',600,625),clip('8','Duplicate','Event',640,700)
    ];
    const channelId='UCWJ2lWNubArHWmf3FIHbfcQ';
    const nightly={...allowed,date,playback,chapters,channelId,youtubeId:id,durationSeconds:1399,title:'Jan 1 NBA Nightly Recap'};
    Object.assign(chapters[1],{channelId,youtubeId:id,hostedChapter:true,reviewUntil:playback.expiresAt});
    const finals=chapters.map(({eventId,away,home})=>({eventId,date:'2027-01-02T02:00Z',
      state:{status:eventId==='3'?'in':'post',completed:true},awayTeam:away,homeTeam:home,
      canonicalEventKey:eventId==='7'?'NBA:wrong':'NBA:'+eventId,awayScore:95,homeScore:130}));
    finals.push(finals.at(-1));
    const reports=[];
    let queries=0;
    await page.route('**/api/hosted-roundups?*',route=>{
      queries++;
      return route.fulfill({headers,json:{ok:true,ready:true,episodes:[nightly,blocked]}});
    });
    await page.route('**/api/ribbon-snapshot?date='+date,route=>route.fulfill({headers,
      json:{ok:true,date,scoreRowsByLeague:{NBA:finals}}}));
    await page.route('**/api/events/**',route=>{
      reports.push(new URL(route.request().url()).pathname);
      return route.fulfill({headers,json:{data:{eventId:secondGame,scoreboard:{periods:[{num:1,away:21,home:22}]}}}});
    });
    await page.reload();
    await playing();
    await page.evaluate(day=>loadDay(day),date);
    const badge=key=>$('#cards [data-key="NBA:'+key+'"] .nightly-play');
    await badge(secondGame).waitFor();
    assert.equal(await $('#cards .nightly-play').count(),2,'reject wrong dates, live games, overlaps and ambiguous matches');
    assert.equal(await badge(firstGame).textContent(),'Gold');
    assert.equal(await badge(secondGame).textContent(),'Nightly');
    assert.equal(queries,2,'one bounded lookup per NBA date');
    // A review saved on this device applies only to the reviewed time range.
    const review=JSON.stringify([id,channelId,1399,'NBA:'+secondGame,date,195,396]);
    await page.evaluate(id=>{
      localStorage.setItem('sbb:chapter-reviews:v1',JSON.stringify([{id,at:Date.now(),until:Date.now()+60000}]));
      dispatchEvent(new StorageEvent('storage',{key:'sbb:chapter-reviews:v1'}));
    },review);
    await badge(secondGame).filter({hasText:'Gold'}).waitFor();
    await page.evaluate(()=>{
      localStorage.removeItem('sbb:chapter-reviews:v1');
      dispatchEvent(new StorageEvent('storage',{key:'sbb:chapter-reviews:v1'}));
    });
    await badge(secondGame).filter({hasText:'Nightly'}).waitFor();
    assert.equal(await page.evaluate(()=>preference('showMethod','auto')),'watch');
    await badge(secondGame).click();
    await page.waitForFunction(()=>window.mockPlayer?.state===1);
    assert.deepEqual(await page.evaluate(()=>mockPlayer.request),{videoId:id,startSeconds:195,endSeconds:396});
    const current=()=>$('#cards [aria-current=true]').getAttribute('data-key');
    assert.equal(await current(),'NBA:'+secondGame);
    assert.equal(await $('#end').textContent(),'3:21');
    assert(await $('#ticker').isVisible()&&await $('#ribbon').isVisible()&&await $('#stats').isVisible());
    await $('#volume').fill('42');
    await $('#scrub').fill('20');
    await page.waitForFunction(()=>PocketStage.time===20);
    assert.deepEqual(await page.evaluate(()=>[mockPlayer.volume,mockPlayer.time]),[42,215]);
    await page.keyboard.press('b');
    await $('#game-body table').waitFor();
    assert(await $('#tube iframe').isVisible()&&await page.evaluate(()=>mockPlayer.state===1),
      'box score keeps Nightly playing');
    assert(reports.includes('/api/events/NBA/'+secondGame+'/game-center'));
    await page.keyboard.press('b');
    await page.waitForFunction(()=>mockPlayer.state===1);
    await page.evaluate(()=>{mockPlayer.time=216});
    await page.waitForFunction(()=>$('show-stage').dataset.playback==='playing');
    // Mouse movement inside a YouTube frame never reaches the parent.
    // Both bars must give back their own space and stay independently reachable.
    const frame=$('#tube iframe'),frameBefore=await frame.getAttribute('id');
    const heightBefore=(await frame.boundingBox()).height;
    const idlePicture=()=>page.waitForFunction(()=>!$('ribbon').offsetHeight&&
      document.querySelector('.chrome').offsetHeight<=1&&$('wakeControls').offsetHeight>0&&
      $('wakeScores').offsetHeight>0,null,{timeout:2600});
    await page.mouse.move(650,280);
    await idlePicture();
    assert((await frame.boundingBox()).height>heightBefore+110);
    assert.equal(await $('#scores').getAttribute('aria-pressed'),'true');
    assert(await $('#ticker').isVisible());
    await page.mouse.move(420,4);
    await page.waitForTimeout(1550);
    assert(await $('#ribbon').isVisible()&&await $('#play').isHidden());
    await page.mouse.move(650,280);
    const edge=await $('#wakeControls').boundingBox();
    await page.mouse.move(640,edge.y+edge.height/2);
    await $('#volume').hover();
    await page.waitForTimeout(1550);
    assert(await $('#play').isVisible()&&await $('#ribbon').isHidden());
    await page.evaluate(()=>{mockPlayer.time=217});
    await page.mouse.move(650,280);
    await idlePicture();
    await $('#wakeControls').tap();
    await $('#play').tap();
    await page.waitForTimeout(1450);
    assert(await $('#play').isVisible()&&await page.evaluate(()=>mockPlayer.state===2));
    await $('#play').tap();
    await page.evaluate(()=>{mockPlayer.time=218});
    await idlePicture();
    await $('#wakeScores').tap();
    assert(await $('#ribbon').isVisible());
    assert.equal(await frame.getAttribute('id'),frameBefore);
    assert.equal(await page.evaluate(()=>mockPlayer.state),1);
    await page.evaluate(()=>{mockPlayer.time=396});
    await page.waitForFunction(()=>mockPlayer.closed&&!$('browsePrograms').hidden);
    assert.deepEqual(await page.evaluate(d=>[...watchedSet(d)].filter(v=>v.startsWith('show:')),date),['show:'+id+'@195-396']);
    await back();
    await page.evaluate(day=>loadDay(day),blocked.date);
    await $('#programs').click();
    await $('[data-show-kind=nightly]').click();
    assert.equal(await $('#desktopMethod').inputValue(),'embed');
    assert.equal(await $('#cards .nightly-play').count(),0,'blocked dates do not advertise embedded play');
    await $('[data-video="'+id+'"][data-full]').click();
    await page.waitForFunction(d=>rowsDate===d&&PocketStage?.game&&mockPlayer.state===1&&!mockPlayer.closed,date);
    assert.equal(await current(),'NBA:'+firstGame);
    await $('#scrub').fill('195');
    await page.waitForFunction(k=>PocketStage.game?.id===k,secondGame);
    assert.equal(await current(),'NBA:'+secondGame);
    await $('#scrub').fill('397');
    await page.waitForFunction(()=>!PocketStage.game&&$('stats').hidden);
    assert.equal(await $('#cards [aria-current=true]').count(),0);
    await $('#scrub').fill('25');
    await page.waitForFunction(k=>PocketStage.game?.id===k,firstGame);
    await back();
    assert.equal(await page.evaluate(()=>rowsDate),blocked.date);
    await page.evaluate(day=>loadDay(day),date);
    await $('#list').click();
    await $('#rows [data-key="NBA:'+secondGame+'"] .nightly-play').click();
    await page.waitForFunction(()=>!mockPlayer.closed&&mockPlayer.time===195);
    await page.evaluate(()=>mockPlayer.events.onError({data:150}));
    await $('#openShowWindow').waitFor();
    await $('#play').click();
    assert(await page.evaluate(()=>!document.querySelector('#tube iframe')&&v.paused&&
      !hostMessages.some(message=>message.startsWith('watch|'))),'publisher refusal cannot switch modes or substitute a game');
    await back();

    // Test a fresh launch independently of the earlier unfinished video.
    await page.keyboard.press('g');await $('#optionsTab').click();
    await $('#remember').uncheck();await $('#close').click();
    // Test startup and the regular game queue with one linked direct recap,
    // one chapter-only game and a final without a valid chapter.
    await page.clock.setFixedTime(new Date('2027-01-01T20:00:00Z'));
    Object.assign(playback,{checkedAt:'2027-01-01T19:50:00Z',expiresAt:'2027-01-02T19:50:00Z'});
    const plan=eventId=>({date,league:'NBA',canonicalEventKey:'NBA:'+eventId,databaseAuthority:true,
      catalogPlayableCount:1,primary:{verifiedPlayable:true,mediaScope:'GAME',canonicalEventKey:'NBA:'+eventId,
        scoreEventId:eventId,mediaUrl:recap,durationSeconds:45}});
    await page.route('**/api/ribbon-snapshot?date='+date,route=>route.fulfill({headers,
      json:{ok:true,date,scoreRowsByLeague:{NBA:finals},eventPlans:{['NBA:'+firstGame]:plan(firstGame),'NBA:4':plan('4')}}}));
    const inGame=key=>page.waitForFunction(eventId=>window.mockPlayer?.state===1&&!mockPlayer.closed&&
      PocketStage.inGameQueue&&PocketStage.game.id===eventId&&games[pos].id===eventId&&v.paused,key);
    await page.evaluate(d=>localStorage.removeItem('pocket.watched.v1.'+d),date);
    await page.reload();
    await inGame(firstGame);
    assert.deepEqual(await page.evaluate(()=>mockPlayer.request),{videoId:id,startSeconds:0,endSeconds:195});
    assert.equal(await $('#next').getAttribute('aria-label'),'Next game');
    assert.equal(await $('#returnGame').innerText(),'Regular recap');
    const frameId=await $('#tube iframe').getAttribute('id');
    await $('#list').click();
    await $('#rows [data-key="NBA:'+secondGame+'"] .game-stats').click();
    await $('#game-body table').waitFor();
    assert(await page.evaluate(()=>mockPlayer.state===1&&queue.open&&$('details').open));
    await page.keyboard.press('b');
    await $('#close').click();
    assert.equal(await $('#tube iframe').getAttribute('id'),frameId);
    await page.evaluate(()=>{mockPlayer.time=.6});
    await page.waitForFunction(()=>$('show-stage').dataset.playback==='playing');
    await page.evaluate(()=>{mockPlayer.time=195});
    await inGame(secondGame);
    assert.deepEqual(await page.evaluate(()=>mockPlayer.request),{videoId:id,startSeconds:195,endSeconds:396});
    await page.reload();
    await inGame(secondGame);
    await $('#prev').click();
    await inGame(firstGame);
    await $('#next').click();
    await inGame(secondGame);
    await $('#next').click();
    await playing();
    assert.equal(await current(),'NBA:4');
    await $('#cards [data-key="NBA:'+firstGame+'"] .score-action').click();
    await inGame(firstGame);
    await $('#returnGame').click();
    await playing();
    assert.equal(await current(),'NBA:'+firstGame);
    await $('#list').click();
    await $('#restartDay').click();
    await inGame(firstGame);
    assert.equal(await page.evaluate(()=>seenGame(games[pos])),false);
    await page.evaluate(()=>mockPlayer.events.onError({data:150}));
    await playing();
    assert.equal(await current(),'NBA:'+firstGame);
    assert(await page.evaluate(()=>!hostMessages.some(m=>m.startsWith('watch|'))),'no automatic Watch page');
    assert.deepEqual(errors,[]);
    await noEscape();
    console.log('PASS PocketReplay Desktop browser regression: direct fixture, exact match, embedded controls, native watch messages, chapter offsets, bounds, drawer, ESPN playback and retry, saved mode, sign-in notice, return and no new window');
  }finally{await browser.close()}
})().catch(error=>{console.error(error);process.exitCode=1});
