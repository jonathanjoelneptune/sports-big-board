'use strict';
// SBB_CHROME=/path/to/chromium node cloud/github-pages/test_pocketreplay.js .pages-dist
// Exercise a built Pages tree, including the remote API bridge. No live providers.
const assert=require('node:assert/strict');
const fs=require('node:fs'), path=require('node:path');
const {execFileSync}=require('node:child_process');
const {chromium}=require('playwright');
const root=path.resolve(process.argv[2]||'.pages-dist');
const base='https://board.test/sports-big-board/';
const headers={'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'*'};
const fixture=seconds=>execFileSync('ffmpeg',['-loglevel','error','-f','lavfi','-i','color=c=0x244e65:s=320x180:r=12',
  '-t',String(seconds),'-an','-c:v','libvpx','-deadline','realtime','-f','webm','pipe:1']);

const media=fixture(50),short=fixture(1);

// Keep the real player adapter and iframe. Only YouTube's network boundary
// is mocked. Drive the clock explicitly to exercise native seeks and endings.
const iframeApi=`
window.players=[];
window.YT={Player:class {
  constructor(frame,{events}){
    const url=new URL(frame.src);
    this.id=url.pathname.split('/').pop();
    this.time=Number(url.searchParams.get('start'));
    this.events=events;this.state=-1;
    players.push(this);
    queueMicrotask(()=>events.onReady({target:this}));
  }
  change(data){this.state=data;this.events.onStateChange({target:this,data})}
  loadVideoById(request){
    this.requests??=[];
    this.requests.push({...request,muted:this.muted});
    this.id=request.videoId;
    this.time=request.startSeconds;
    this.playVideo();
  }
  getVideoLoadedFraction(){return window.loadedFraction||0}
  playVideo(){
    this.plays=(this.plays||0)+1;
    if(window.idleOnce){window.idleOnce=false;this.change(-1);return}
    if(window.slowOnce){window.slowOnce=false;this.change(3);return}
    if(this.id.startsWith('failed'))this.events.onError({target:this,data:101});
    else this.change(1);
  }
  pauseVideo(){this.change(2)}
  getPlayerState(){return this.state}
  getCurrentTime(){return this.time}
  getDuration(){return 120}
  seekTo(t){this.time=t}
  setVolume(v){this.volume=v}
  getVolume(){return this.volume}
  mute(){this.muted=true}
  unMute(){this.muted=false}
  isMuted(){return this.muted}
  destroy(){this.closed=true;this.change(0)}
}};
window.onYouTubeIframeAPIReady();`;

function slate(date){
  const scoreRowsByLeague={},eventPlans={};
  const add=(league,id,away,home,state,playable)=>{
    const key=league+':'+id;
    const event={eventId:id,state:{status:state,completed:state==='post',description:{pre:'Scheduled',in:'Q2',post:'Final'}[state]},
      awayTeam:{name:away,abbreviation:away.split(' ').pop(),score:88},
      homeTeam:{name:home,abbreviation:home.split(' ').pop(),score:90}};
    (scoreRowsByLeague[league]??=[]).push(event);
    if(!playable)return;
    const primary={verifiedPlayable:true,mediaScope:'GAME',mediaUrl:'https://video.test/'+id+'.webm',durationSeconds:50,
      canonicalEventKey:key,scoreEventId:id,provider:'ESPN'};
    eventPlans[key]={date,league,canonicalEventKey:key,databaseAuthority:true,catalogPlayableCount:1,catalogTier:'GREEN',primary};
  };
  add('NBA','1','San Antonio Spurs','Denver Nuggets','post',true);
  add('NBA','2','Boston Celtics','Chicago Bulls','in',true);
  add('NBA','3','Atlanta Hawks','Orlando Magic','pre',false);
  for(let i=4;i<14;i++)add('NFL',String(i),'Baltimore Ravens','Cincinnati Bengals','post',true);
  // An embedded game can still have a valid direct alternate. Reject the
  // tempting clip from a different game and any conflicting in-progress state.
  const fourth=eventPlans['NFL:4'];
  fourth.playable=[eventPlans['NFL:5'].primary,fourth.primary];
  fourth.primary={...fourth.primary,youtubeId:'example'};
  scoreRowsByLeague.NBA[1].state.completed=true;
  return {ok:true,date,scoreRowsByLeague,eventPlans};
}

(async()=>{
  const browser=await chromium.launch({executablePath:process.env.SBB_CHROME||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1280,height:680},timezoneId:'America/Los_Angeles'});
    const errors=[],requests=[],catalogQueries=[];
    let skipDate='',quickEnd=false,nbaOnly=false,signature='';
    const shot=async name=>{if(process.env.SHOTS)await page.screenshot({path:path.join(process.env.SHOTS,name+'.png')})};
    page.on('pageerror',error=>{errors.push(error.message);console.error(error.message)});
    page.setDefaultTimeout(5000);
    await page.context().route('https://www.youtube.com/watch?*',route=>
      route.fulfill({contentType:'text/html',body:'<title>Official watch page fixture</title>'}));
    await page.route('**/*',async route=>{
      const url=new URL(route.request().url()), p=url.pathname;
      if(url.href.startsWith(base)){
        const file=path.resolve(root,p.slice('/sports-big-board/'.length));
        if(file.startsWith(root+path.sep)&&fs.existsSync(file))return route.fulfill({path:file});
        return route.abort();
      }
      const json=data=>route.fulfill({json:data,headers});
      if(url.href==='https://www.youtube.com/iframe_api')return route.fulfill({contentType:'application/javascript',body:iframeApi});
      if(['www.youtube.com','www.youtube-nocookie.com'].includes(url.hostname)&&p.startsWith('/embed/'))return route.fulfill({contentType:'text/html',body:'<body>Player</body>'});
      if(url.hostname==='video.test')return route.fulfill({headers,contentType:'video/webm',body:quickEnd?short:media});
      if(!p.startsWith('/api/'))return route.abort();
      requests.push(p);
      const date=url.searchParams.get('date');
      if(p==='/api/ribbon-snapshot'){
        const data=slate(date);
        if(nbaOnly)delete data.scoreRowsByLeague.NFL;
        data.eventPlans['NBA:1'].primary.mediaUrl+=signature;
        if(date===skipDate)delete data.eventPlans['NBA:1'];
        return json(data);
      }
      if(p==='/api/ribbon-snapshot/bundle')return json({ok:true,snapshots:{}});
      if(p==='/api/hosted-roundups'){
        catalogQueries.push([date,url.searchParams.get('period'),url.searchParams.get('league')]);
        const playback={status:'eligible',reason:'publisher_allows_embed',
          checkedAt:new Date(Date.now()-60000).toISOString(),expiresAt:new Date(Date.now()+3600000).toISOString()};
        const episode={date:'2026-12-31',period:'day',league:'NBA',verifiedPlayable:false,playback,chapters:[]};
        const clip={date:episode.date,league:'NBA',eventId:'1',canonicalEventKey:'NBA:1',away:'Spurs',home:'Nuggets',
          verifiedPlayable:true,narrationVerified:true,verifiedUntil:playback.expiresAt,playback};
        return json({ok:true,ready:true,episodes:[
          {...episode,youtubeId:'abcdefghijk',title:'Studio recap',program:'Recap desk'},
          {...episode,youtubeId:'unavailable',title:'Blocked studio',program:'Blocked desk',
            playback:{...playback,status:'blocked',reason:'embedding_disabled'}},
          {...episode,youtubeId:'failed00001',title:'Failed studio',program:'Failed desk'},
          {...episode,youtubeId:'failedchap1',title:'First program',program:'First network',
            chapters:[{...clip,startSeconds:5,endSeconds:25}]},
          {...episode,youtubeId:'anothergame',title:'Unrelated',program:'Same league',
            chapters:[{...clip,eventId:'2',canonicalEventKey:'NBA:2',away:'Celtics',home:'Bulls',startSeconds:3,endSeconds:23}]},
          {...episode,youtubeId:'reserve0001',title:'Other program',program:'NBA Nightly Recap',
            chapters:[{...clip,startSeconds:15,endSeconds:35}]}
        ]});
      }
      if(p==='/api/history/roundups'){
        const top={verifiedPlayable:true,mediaScope:'DAY_LEAGUE',collectionPeriodKey:date,collectionKind:'TOP_PLAYS',
          title:'Top plays',league:'NBA',mediaUrl:'https://video.test/top.webm'};
        return json({ok:true,date,playable:[top,{...top,mediaUrl:'https://video.test/bad.webm',mediaScope:'GAME'}]});
      }
      if(p==='/api/programming/top-plays')return json({ok:true,date,data:[]});
      if(p==='/api/ticker/edition'){
        const stamp=new Date().toISOString();
        return json({schemaVersion:11,checkedAt:stamp,generatedAt:stamp,leagues:[{league:'NBA',items:[
          {headline:'Denver wins in overtime',occurredAt:stamp,sourceUrls:['https://sports.test/denver']},
          {headline:'Boston takes an early lead',occurredAt:stamp}]}]});
      }
      if(p.endsWith('/game-center'))return json({data:{eventId:p.split('/')[4],scoreboard:{periods:[{num:1,away:21,home:22}]},
        teamStats:[{label:'Rebounds',away:31,home:32}],playerStatSections:[{title:'Starters',columns:['Player','PTS'],rows:[['A. Example',23]]}],
        timeline:[
          {period:3,periodLabel:'3rd Quarter 0.0',description:'End of third'},
          {period:4,periodLabel:'4th Quarter 18.6',description:'Dunk'},
          {period:4,periodLabel:'4th Quarter 0.0',description:'End of Game'},
          {period:4,periodLabel:'4th Quarter 10:23',description:'Foul'}]}});
      return route.abort();
    });
    const $=selector=>page.locator(selector);
    const click=selector=>$(selector).click();
    const playing=()=>page.waitForFunction(()=>!v.paused&&v.currentTime>.1&&v.getVideoPlaybackQuality().totalVideoFrames>0);
    await page.goto(base+'ui/pocketreplay/index.html');
    await playing();
    await $('#keyInfoTrack strong').first().waitFor();
    await shot('initial');
    assert(await page.evaluate(()=>v.getBoundingClientRect().bottom<=$('ticker').getBoundingClientRect().top),
      'the video must not intercept the ticker');
    assert.equal(await $('.score-card').count(),13);
    assert.equal(await $('.score-card strong').count(),11,'live rows cannot acquire a recap');
    assert(!requests.some(p=>p.includes('game-center')));
    const initialHeight=(await $('#desk > video').boundingBox()).height;
    const waitForIdle=()=>page.waitForFunction(()=>desk.classList.contains('clean')&&
      getComputedStyle(document.querySelector('.chrome')).opacity==='0'&&v.getBoundingClientRect().top<=16,
      null,{timeout:2300});
    await page.mouse.move(640,300);
    await waitForIdle();
    assert((await $('#desk > video').boundingBox()).height>initialHeight+60,'idle scores give space back to video');
    assert.equal(await $('#scores').getAttribute('aria-pressed'),'true','auto-hide keeps Scores enabled');
    assert(await page.evaluate(()=>!v.paused&&$('ticker').getBoundingClientRect().height>0&&
      v.getBoundingClientRect().bottom<=$('ticker').getBoundingClientRect().top+1));
    await shot('clean');
    // Hold still beyond the idle delay. Hover protects only the active panel.
    await page.mouse.move(420,2);
    await page.waitForFunction(()=>v.getBoundingClientRect().top>=80);
    await page.mouse.move(420,40);
    await page.waitForTimeout(1650);
    assert(await page.evaluate(()=>v.getBoundingClientRect().top>=80&&
      getComputedStyle($('ribbon')).opacity==='1'&&getComputedStyle(document.querySelector('.chrome')).opacity==='0'),
      'hovering scores keeps only the score ribbon visible');
    await page.mouse.move(300,630);
    await $('#volume').hover();
    await page.waitForTimeout(1650);
    assert(await page.evaluate(()=>v.getBoundingClientRect().top<=16&&
      getComputedStyle(document.querySelector('.chrome')).opacity==='1'&&$('volume').matches(':hover')),
      'hovering playback controls keeps them usable while the ribbon retracts');
    await page.mouse.move(640,300);
    await waitForIdle();
    // Simulate the window focus events, including browser-reported frame
    // deltas. This tests our handling without simulating a real GPU workload.
    const sample=await page.evaluate(async()=>{
      const saved=v.getVideoPlaybackQuality;
      let totalVideoFrames=20,droppedVideoFrames=1;
      v.getVideoPlaybackQuality=()=>({totalVideoFrames,droppedVideoFrames});
      let changes=0;
      const observer=new MutationObserver(records=>changes+=records.length);
      observer.observe(document.querySelector('.chrome'),{attributes:true,childList:true,subtree:true});
      window.dispatchEvent(new Event('blur'));
      v.dispatchEvent(new Event('timeupdate'));
      await Promise.resolve();
      observer.disconnect();
      totalVideoFrames=220;droppedVideoFrames=3;
      window.dispatchEvent(new Event('focus'));
      v.getVideoPlaybackQuality=saved;
      return [changes,v.paused,$('performance').textContent,SBB_SPORTS_TICKER.snapshot().paused];
    });
    assert.deepEqual(sample,[0,false,'Last background sample · 2 of 200 frames dropped (1.0%)',false]);
    await click('#tickerMotion');
    assert.equal(await $('#tickerMotion').getAttribute('data-paused'),'true');
    await page.mouse.move(230,280);
    await $('#volume').fill('37');
    const level=()=>page.evaluate(()=>[v.muted,v.volume]);
    assert.deepEqual(await level(),[false,.37]);
    await click('#mute svg');assert.deepEqual(await level(),[true,.37]);
    assert.equal(await page.evaluate(()=>v.paused),false,'mute icon must not toggle playback');
    await click('#mute');assert.deepEqual(await level(),[false,.37]);
    await $('#volume').fill('0');await page.keyboard.press('m');
    assert.deepEqual(await level(),[false,.37]);
    await click('#stats');
    await $('#game-body table').waitFor();
    await shot('stats');
    await click('[data-view=players]');assert.match(await $('#game-body').innerText(),/A\. Example/);
    await click('[data-view=stats]');assert.match(await $('#game-body').innerText(),/Rebounds/);
    await click('[data-view=plays]');assert.match(await $('#game-body').innerText(),/Dunk/);
    assert.deepEqual(await $('#game-body li span').allTextContents(),['End of Game','Dunk','Foul','End of third']);
    await page.keyboard.press('Escape');
    await click('.score-card[data-key="NBA:2"] .score-action');
    await $('#game-body table').waitFor();
    assert(requests.includes('/api/events/NBA/2/game-center'));
    await click('#game-close');
    await click('#list');
    await shot('games');
    await click('.match[data-key="NBA:3"] .game-stats');
    await $('#game-body table').waitFor();
    await page.keyboard.press('Escape');
    assert(await $('#queue').isVisible());
    await $('#drawerLeague').selectOption('NFL');
    assert.equal(await $('#league').inputValue(),'NFL');
    await click('#yesterday');
    await page.waitForFunction(()=>rowsDate===day(-1)&&rows.length&&!requested);
    assert.equal(await page.evaluate(()=>games[pos].date===day()&&!v.paused),true);
    await click('.match[data-key="NFL:4"] .score-action');
    await playing();
    assert.equal(await $('#count').textContent(),'1 of 10');
    assert.equal(await $('#desk > video').getAttribute('src'),'https://video.test/4.webm');
    assert.deepEqual(await level(),[false,.37]);
    await click('.score-card[data-key="NFL:5"] .score-action');
    await playing();
    assert.equal(await $('#count').textContent(),'2 of 10');
    await page.keyboard.press('s');await page.keyboard.press('t');
    assert(await $('#ticker').isHidden()&&await $('#ribbon').isHidden());
    await page.mouse.move(420,2);
    assert(await $('#ribbon').isHidden()&&await $('#scores').getAttribute('aria-pressed')==='false',
      'top edge never restores explicitly disabled scores');
    await page.keyboard.press('s');await page.keyboard.press('t');
    assert.equal(requests.filter(p=>p==='/api/ticker/edition').length,1);
    await $('#league').selectOption('NBA');
    assert.equal(await $('.score-card').count(),3);
    await page.mouse.move(320,245);
    await click('#play svg');
    assert(await page.evaluate(()=>v.paused),'play icon should toggle playback exactly once');
    for(const [width,height] of [[2560,720],[1280,720],[1280,635],[1024,520],[960,505],[640,360],[390,844],[320,480]]){
      await page.setViewportSize({width,height});
      const overflow=await page.evaluate(()=>['#desk','#ribbon','.chrome','.transport','#ticker'].filter(sel=>{
        const el=document.querySelector(sel);
        return el.scrollWidth>el.clientWidth+1||el.getBoundingClientRect().right>innerWidth+1;
      }));
      await shot('w'+width+'h'+height);
      assert.deepEqual(overflow,[],'overflow at '+width+'x'+height);
      assert(await page.evaluate(()=>document.querySelector('#volume').getBoundingClientRect().right<=innerWidth));
    }
    await click('#list');await shot('narrowGames');
    await click('.match[data-key="NBA:1"] .game-stats');await $('#game-body table').waitFor();await shot('narrowStats');
    await page.reload();
    await playing();
    assert.deepEqual(await level(),[true,.37],'new launch starts muted and retains level');
    await page.keyboard.press('s');
    await page.keyboard.press('t');
    await page.reload();
    await playing();
    assert(await $('#ticker').isHidden()&&await $('#ribbon').isHidden());
    await page.keyboard.press('t');
    await $('#keyInfoTrack strong').first().waitFor();
    await page.keyboard.press('s');
    await $('.score-card').first().waitFor();
    await page.setViewportSize({width:1280,height:635});
    await page.mouse.move(546,290);
    assert.deepEqual(await $('.transport [aria-keyshortcuts]').allTextContents(),['S','B','T']);
    await page.keyboard.press('b');
    await $('#game-body table').waitFor();
    await click('#details [data-view=players]');
    await page.keyboard.press('b');
    assert(!await $('#details').isVisible(),'second B closes Game Center on any tab');
    await playing();

    // The loop tail covers a viewport, not a second copy of the full feed.
    await page.waitForFunction(()=>window.SBB_SPORTS_TICKER?.snapshot().cycleWidth>0);
    const inspectTicker=()=>page.evaluate(()=>{
      const track=document.getElementById('keyInfoTrack');
      const tails=track.querySelectorAll('.sbb-sports-ticker-prefix');
      return {
        starts:SBB_SPORTS_TICKER.snapshot().animationStarts,
        tails:tails.length,duplicates:tails[0].children.length,
        covered:tails[0].offsetWidth>=track.clientWidth,
        font:getComputedStyle(track.querySelector('strong')).fontSize,
        height:document.getElementById('ticker').offsetHeight
      };
    });
    await page.evaluate(async()=>{
      const ticker=SBB_SPORTS_TICKER;
      ticker.pause();
      await document.querySelector('.sbb-sports-ticker-conveyor').getAnimations()[0].ready;
      ticker.render(Array.from({length:30},(_,i)=>({id:i+1,league:'NBA',headline:'Headline number '+i})));
      ticker.render([{id:44,league:'NFL',headline:'Late update'},...ticker.rows()]);
    });
    const before=await inspectTicker();
    assert.equal(before.tails,1);
    assert(before.covered&&before.duplicates<10);
    assert.equal(before.font,'18px');
    assert.equal(before.height,45);
    const stable=await page.evaluate(()=>{
      const x=()=>document.querySelector('.sbb-sports-ticker-cycle').children[1].getBoundingClientRect().left;
      const first=x();
      SBB_SPORTS_TICKER.render([{id:45,league:'NHL',headline:'Final score'},...SBB_SPORTS_TICKER.rows()]);
      return Math.abs(first-document.querySelector('.sbb-sports-ticker-cycle').children[2].getBoundingClientRect().left);
    });
    assert(stable<1,'a surviving story stays in place on refresh');
    await page.setViewportSize({width:2560,height:720});
    await page.waitForFunction(()=>document.querySelector('.sbb-sports-ticker-prefix').offsetWidth>=document.getElementById('keyInfoTrack').clientWidth);
    assert.equal((await inspectTicker()).starts,before.starts+1,'resize preserves animation');
    await page.setViewportSize({width:1280,height:635});
    await page.evaluate(()=>SBB_SPORTS_TICKER.resume());
    await page.emulateMedia({reducedMotion:'reduce'});
    assert(await page.evaluate(()=>SBB_SPORTS_TICKER.snapshot().paused));
    await page.emulateMedia({reducedMotion:'no-preference'});

    assert(catalogQueries.length&&catalogQueries.every(([date,period,league])=>date&&period==='day'&&league==='NBA'),
      'only daily NBA score links are looked up before opening Shows');
    assert(!await page.evaluate(()=>!!window.YT),'score links do not load the YouTube player');
    const openShows=async()=>{
      await page.mouse.move(510,245);
      await click('#programs');
      await $('#show-list .show-play').first().waitFor();
    };
    const showRow=text=>$('#show-list .show-play').filter({hasText:text});
    const returnGame=async()=>{
      await click('#returnGame');
      await playing();
      assert.equal(await $('#desk.showing,#tube iframe').count(),0);
      assert.equal(await $('#desk > video').getAttribute('src'),'https://video.test/1.webm');
    };
    await openShows();
    assert.equal(await page.evaluate(()=>v.paused),false);
    assert.equal(await $('#show-list a').count(),0,'no direct handoff from a show row');
    await shot('shows');

    const geometry=await page.evaluate(()=>[1,1.25].flatMap(dpi=>[0,1].map(side=>{
      const screen={width:2560/dpi,height:720/dpi,availLeft:-2560/dpi,availTop:0,availHeight:680/dpi};
      return PocketShowWindow.bounds({screen,screenX:screen.availLeft+side*1280/dpi-8,
        screenY:0,outerWidth:1280/dpi+16,outerHeight:680/dpi,devicePixelRatio:dpi});
    })));
    assert.deepEqual(geometry.map(x=>[x.left,x.width,x.height]),[
      [-2560,1280,680],[-1280,1280,680],[-2048,1024,544],[-1024,1024,544]]);
    assert.equal(await page.evaluate(()=>PocketShowWindow.url('https://wrong.test',0)),'');
    const watchPopup=async(label,expected)=>{
      const [popup]=await Promise.all([page.waitForEvent('popup'),showRow(label).click()]);
      await popup.waitForURL(expected);
      assert(await popup.evaluate(()=>window.opener===null&&window.top===window.self));
      assert(await page.evaluate(()=>v.paused&&!queue.open&&!document.querySelector('#tube iframe')));
      await popup.close();
    };
    await watchPopup('Blocked studio','https://www.youtube.com/watch?v=unavailable');
    await $('#showActions a').waitFor();
    assert.match(await $('#showActions a').getAttribute('href'),/v=unavailable/);
    assert.equal(await $('#tube iframe').count(),0);
    assert(await page.evaluate(()=>!window.players),'browsing and blocked items never load the YouTube API');
    await returnGame();
    await openShows();
    await page.evaluate(()=>{window.idleOnce=true});
    await showRow('Studio recap').click();
    await page.waitForFunction(()=>window.players?.at(-1)?.state===1);
    assert.deepEqual(await page.evaluate(()=>[players.length,players[0].requests.length,players[0].plays]),
      [1,1,2],'an idle player gets one extra Play without reloading');
    assert(await $('#desk.showing #tube iframe').isVisible(),'an eligible full show plays without Gold');
    assert(await page.evaluate(()=>v.paused&&!queue.open));
    const held=await page.evaluate(()=>v.currentTime);
    const studio=new URL(await $('#tube iframe').getAttribute('src'));
    assert.equal(studio.pathname,'/embed/abcdefghijk');
    assert.equal(studio.searchParams.get('origin'),new URL(base).origin);
    assert.equal(studio.searchParams.get('controls'),'1');
    await shot('studio');
    for(const [width,height] of [[1280,635],[1024,520],[640,360],[390,844],[320,480]]){
      await page.setViewportSize({width,height});
      const fits=await page.evaluate(()=>{
        const rect=selector=>document.querySelector(selector).getBoundingClientRect();
        const frame=rect('#tube iframe');
        return frame.height>=200&&frame.width>=200&&frame.bottom<=rect('.chrome').top+1&&
          frame.top>=rect('#ribbon').bottom-1&&frame.right<=innerWidth+1&&
          rect('.chrome').bottom<=rect('#ticker').top+1;
      });
      assert(fits,'unobstructed provider player at '+width+' × '+height);
    }
    await page.setViewportSize({width:1280,height:635});
    await click('#list');
    await page.waitForFunction(()=>players.at(-1).state===2);
    const originalFrame=await $('#tube iframe').getAttribute('id');
    const checkDrawer=async name=>{
      for(const [width,height] of [[1280,635],[1024,544],[853,453],[640,360],[520,400],[390,844],[320,480]]){
        await page.setViewportSize({width,height});
        assert(await $('#tube iframe').isVisible());
        const fits=await page.evaluate(id=>{
          const frame=document.querySelector('#tube iframe').getBoundingClientRect();
          const dialog=document.getElementById(id),panel=dialog.getBoundingClientRect();
          return frame.width>=200&&frame.height>=200&&frame.left>=0&&frame.top>=0&&
            frame.bottom<=innerHeight+1&&frame.right<=innerWidth+1&&
            (frame.right<=panel.left+1||frame.bottom<=panel.top+1)&&
            dialog.scrollWidth<=dialog.clientWidth+1&&getComputedStyle(dialog,'::backdrop').backgroundColor==='rgba(0, 0, 0, 0)';
        },name);
        assert(fits,name+' leaves a visible, unobstructed player at '+width+' × '+height);
        if(width===853||width===320)await shot(name+'-embedded-'+width);
      }
      await page.setViewportSize({width:1280,height:635});
    };
    await checkDrawer('queue');
    await click('.match[data-key="NBA:1"] .game-stats');
    await $('#game-body table').waitFor();
    await checkDrawer('details');
    await page.keyboard.press('b');
    assert(await $('#queue').isVisible()&&await page.evaluate(()=>players.at(-1).state===2));
    await click('#close');
    await page.waitForFunction(()=>players.at(-1).state===1);
    assert.equal(await $('#tube iframe').getAttribute('id'),originalFrame,'nested dialogs must preserve the same player');
    await click('#play');
    await click('#list');
    await click('#close');
    assert(await page.evaluate(()=>players.at(-1).state===2),'a user-paused video stays paused');
    await returnGame();
    assert(await page.evaluate(t=>v.currentTime>=t-.05&&v.currentTime<t+1,held),'return resumes the original game in place');

    await openShows();
    await showRow('Failed studio').click();
    await $('#showActions a').waitFor();
    assert(await $('#switchPlayer').isHidden()&&await $('#retryShow').isHidden());
    assert.match(await $('#showActions a').getAttribute('href'),/v=failed00001/);
    assert(await page.evaluate(()=>players.at(-1).id==='failed00001'&&players.at(-1).closed));
    await returnGame();

    // A refusal cannot quietly replace the selected show with different
    // coverage of this matchup, or a generic game recap.
    await openShows();
    await click('[data-show-kind="commentary"]');
    await showRow('First network').click();
    await $('#showActions a').waitFor();
    assert(await page.evaluate(()=>players.at(-1).id==='failedchap1'&&players.at(-1).closed));
    assert(await $('#switchPlayer').isHidden());
    assert.equal(await $('#showActions').getByText(/game recap instead/i).count(),0);
    await returnGame();

    await openShows();
    await click('[data-show-kind="nightly"]');
    await $('#show-list .nightly[open]').waitFor();
    assert.equal(await $('#show-list .nightly[open] .show-play').count(),2);
    await shot('nightly');
    await click('#windowMode');
    await watchPopup('Spurs vs Nuggets','https://www.youtube.com/watch?v=reserve0001&t=15s');
    assert.deepEqual(await page.evaluate(()=>[...watchedSet('2026-12-31')].filter(id=>id.startsWith('show:'))),[]);
    await returnGame();
    await openShows();
    await click('#windowMode');
    await page.evaluate(()=>{window.slowOnce=true});
    await showRow('Spurs vs Nuggets').click();
    await page.waitForFunction(()=>players.at(-1).state===3);
    const attempts=await page.evaluate(()=>players.length);
    await $('#retryShow').waitFor({timeout:13000});
    assert(await $('#tube iframe').isVisible());
    assert.match(await $('#notice').innerText(),/no video data/i);
    assert.equal(await page.evaluate(()=>players.at(-1).plays),1,'do not restart a buffering player');
    await page.evaluate(()=>Object.defineProperty(navigator,'clipboard',{configurable:true,
      value:{writeText:async text=>{window.copied=text}}}));
    await click('#copyPlayback');
    const report=await page.evaluate(()=>window.copied);
    assert.match(report,/reserve0001 15-35s .* standard .* buffering \(3\).*peak loaded 0.00%.*extra play no/);
    assert.doesNotMatch(report,/https?:|cookie|profile|history/i);
    await page.evaluate(()=>players.at(-1).change(1));
    assert(await $('#retryShow').isVisible(),'state alone cannot demonstrate progress');
    await shot('show-recovery');
    await click('#retryShow');
    await page.waitForFunction(()=>players.at(-1).id==='reserve0001'&&players.at(-1).state===1);
    assert.equal(await page.evaluate(()=>players.length),attempts);
    const load={videoId:'reserve0001',startSeconds:15,endSeconds:35,muted:true};
    assert.deepEqual(await page.evaluate(()=>players.at(-1).requests),[load,load]);
    await page.evaluate(()=>{players.at(-1).time=15.5});
    await page.waitForFunction(()=>$('show-stage').dataset.playback==='playing');
    assert(await $('#showActions').isHidden());
    await returnGame();

    // A stalled player may also enter state 1 without advancing its clock.
    await openShows();
    await showRow('Spurs vs Nuggets').click();
    await $('#switchPlayer').waitFor({timeout:13000});
    await click('#switchPlayer');
    await page.waitForFunction(()=>players.at(-2).closed&&players.at(-1).state===1);
    assert.equal(new URL(await $('#tube iframe').getAttribute('src')).hostname,'www.youtube-nocookie.com');
    assert.deepEqual(await page.evaluate(()=>players.at(-1).requests),[load]);
    const embed=new URL(await $('#tube iframe').getAttribute('src'));
    assert.equal(embed.searchParams.get('start'),'15');
    assert.equal(embed.searchParams.get('end'),'35');
    await page.waitForFunction(()=>document.getElementById('scrub').max==='20');
    await $('#scrub').fill('6');
    assert.equal(await page.evaluate(()=>players.at(-1).time),21);
    await page.evaluate(()=>{players.at(-1).time=1});
    await page.waitForFunction(()=>players.at(-1).time===15);
    await page.evaluate(()=>{players.at(-1).time=16});
    await page.waitForFunction(()=>PocketStage.time===1);
    await page.evaluate(()=>{players.at(-1).time=16.5});
    await page.waitForFunction(()=>$('show-stage').dataset.playback==='playing');
    await page.evaluate(()=>{players.at(-1).time=22});
    await page.waitForFunction(()=>$('show-stage').dataset.playback==='playing');
    await page.evaluate(()=>{players.at(-1).time=35});
    await page.waitForFunction(()=>players.at(-1).id==='reserve0001'&&players.at(-1).closed);
    assert(await $('#browsePrograms').isVisible());
    assert.deepEqual(await page.evaluate(()=>[...watchedSet('2026-12-31')].filter(id=>id.startsWith('show:'))),
      ['show:reserve0001@15-35'],'record only the completed replacement');
    await returnGame();

    await openShows();
    await click('[data-show-kind="top"]');
    await showRow('Top plays').last().click();
    await page.waitForFunction(()=>!$('showVideo').paused&&$('showVideo').currentTime>.1);
    assert.equal(await $('#desk.showing #showVideo').getAttribute('src'),'https://video.test/top.webm');
    await click('#play');
    assert(await page.evaluate(()=>v.paused&&$('showVideo').paused));
    await $('#volume').fill('43');
    assert(await page.evaluate(()=>$('showVideo').volume===.43&&!$('showVideo').muted));
    await page.evaluate(()=>{
      $('showVideo').playbackRate=16;
      $('showVideo').addEventListener('ended',()=>window.topEnded=true,{once:true});
    });
    await click('#play');
    await page.waitForFunction(()=>window.topEnded);
    await openShows();
    await click('[data-show-kind="top"]');
    await showRow('Top plays').filter({hasText:/Watched/i}).first().waitFor();
    await click('#close');
    await returnGame();

    // Test clean startup and watched history independently of per-video resume.
    await page.keyboard.press('g');await click('#optionsTab');
    await $('#remember').uncheck();await click('#close');
    // Simulate Dec 31 -> Jan 1 local time without waiting for midnight.
    await page.clock.setFixedTime(new Date('2027-01-01T07:59:55Z'));
    await page.reload();
    await playing();
    await page.clock.setFixedTime(new Date('2027-01-01T08:00:02Z'));
    await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
    await page.waitForFunction(()=>rowsDate==='2027-01-01'&&!requested);
    assert(await page.evaluate(()=>games[pos].date==='2026-12-31'&&!v.paused));
    const browseDay=async(selector,date)=>{
      await click(selector);
      await page.waitForFunction(d=>rowsDate===d&&!requested,date);
    };
    await browseDay('#ribbon [data-days="-1"]','2026-12-31');
    await browseDay('#ribbon [data-days="1"]','2027-01-01');
    await click('#ribbonDate');
    await click('#yesterday');
    await browseDay('#schedule [data-days="-1"]','2026-12-30');
    quickEnd=true;
    await $('#drawerLeague').selectOption('NBA');
    await click('.match[data-key="NBA:1"] .score-action');
    await playing();
    skipDate='2026-12-31';
    // Natural end, no NBA recap the following day, then a playable game.
    await page.waitForFunction(()=>games[pos].date==='2027-01-01'&&!v.paused);
    assert.equal(await page.evaluate(()=>games.length),1,'keep the playback league when crossing dates');
    assert.equal(await $('#day').inputValue(),'2027-01-01');
    await $('#finish').waitFor();
    assert.match(await $('#notice').innerText(),/Caught up on NBA/);
    await shot('caughtUp');
    await click('#older');
    await page.waitForFunction(()=>queue.open&&rowsDate==='2026-12-30'&&!requested);
    assert(await page.evaluate(()=>v.paused));
    await click('#close');
    quickEnd=false;
    await click('#prev');
    await page.waitForFunction(()=>games[pos].date==='2026-12-30'&&!v.paused);
    // Reload twice: the finished NBA clip stays skipped and the unfinished
    // NFL game stays eligible. Rotating playback tokens must not reset history.
    for(let i=0;i<2;i++){
      signature='?session='+i;
      await page.reload();
      await playing();
      assert.equal(await page.evaluate(()=>games[pos].key),'NFL:4');
    }
    await page.keyboard.press('g');
    assert.match(await $('#status').textContent(),/1 watched$/);
    assert(await $('#restartDay').isVisible());
    await shot('history');
    await click('.match[data-key="NBA:1"] .score-action');
    await playing();
    assert.equal(await page.evaluate(()=>games[pos].key),'NBA:1','explicit replay remains available');
    await page.keyboard.press('g');
    await click('#restartDay');
    await playing();
    assert.equal(await page.evaluate(()=>games[pos].key),'NBA:1');
    assert(await page.evaluate(()=>!watched(games[pos])&&watchedSet('2026-12-30').size===1),
      'reset is limited to the selected date');
    quickEnd=true;
    nbaOnly=true;
    await page.reload();
    await $('#finish').waitFor();
    quickEnd=false;
    await page.reload();
    await $('#restartFinished').waitFor();
    assert(await page.evaluate(()=>v.paused&&!v.hasAttribute('src')),'finished slate must not autoplay on launch');
    await click('#restartFinished');
    await playing();
    assert(await page.evaluate(()=>games[pos].key==='NBA:1'&&!watched(games[pos])));
    assert.deepEqual(errors,[]);
    console.log('PASS PocketReplay playback, fade, volume, stats, league filters, cross-day queue, history, shows, ticker continuity and responsive windows');
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
