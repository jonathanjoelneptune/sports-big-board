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
    const errors=[],requests=[];
    let skipDate='',quickEnd=false,nbaOnly=false,signature='';
    const shot=async name=>{if(process.env.SHOTS)await page.screenshot({path:path.join(process.env.SHOTS,name+'.png')})};
    page.on('pageerror',error=>{errors.push(error.message);console.error(error.message)});
    page.setDefaultTimeout(5000);
    await page.route('**/*',async route=>{
      const url=new URL(route.request().url()), p=url.pathname;
      if(url.href.startsWith(base)){
        const file=path.resolve(root,p.slice('/sports-big-board/'.length));
        if(file.startsWith(root+path.sep)&&fs.existsSync(file))return route.fulfill({path:file});
        return route.abort();
      }
      const json=data=>route.fulfill({json:data,headers});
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
        const day='2026-12-31',verifiedUntil='2099-01-01T00:00:00Z';
        const episode={date:day,period:'day',league:'NBA',youtubeId:'abcdefghijk',title:'Studio recap',
          verifiedPlayable:true,verifiedUntil,chapters:[{date:day,league:'NBA',eventId:'1',canonicalEventKey:'NBA:1',
            away:'Denver',home:'Chicago',startSeconds:5,endSeconds:25,verifiedPlayable:true,narrationVerified:true,verifiedUntil}]};
        return json({ok:true,ready:true,episodes:[episode,{...episode,youtubeId:'unavailable',title:'External only',verifiedPlayable:false,chapters:[]}]});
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
    await page.waitForFunction(()=>desk.classList.contains('clean')&&getComputedStyle(document.querySelector('.chrome')).opacity==='0',null,{timeout:2100});
    await shot('clean');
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
    assert.equal(await $('video').getAttribute('src'),'https://video.test/4.webm');
    assert.deepEqual(await level(),[false,.37]);
    await click('.score-card[data-key="NFL:5"] .score-action');
    await playing();
    assert.equal(await $('#count').textContent(),'2 of 10');
    await page.keyboard.press('s');await page.keyboard.press('t');
    assert(await $('#ticker').isHidden()&&await $('#ribbon').isHidden());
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

    assert(!requests.includes('/api/hosted-roundups'),'shows are fetched on demand');
    await page.mouse.move(510,245);
    await click('#programs');
    await $('#show-list .show-play').waitFor();
    assert.equal(await $('#show-list .show-external').count(),1);
    assert.equal(await page.evaluate(()=>v.paused),false);
    await shot('shows');
    await click('[data-show-kind="commentary"]');
    await click('#show-list .show-play');
    assert(await page.evaluate(()=>v.paused));
    const embed=new URL(await $('#shows iframe').getAttribute('src'));
    assert.equal(embed.pathname,'/embed/abcdefghijk');
    assert.equal(embed.searchParams.get('start'),'5');
    assert.equal(embed.searchParams.get('end'),'25');
    await click('#show-back');
    await click('[data-show-kind="top"]');
    await click('#show-list .show-play');
    await page.waitForFunction(()=>!document.querySelector('#shows video')?.paused);
    assert.equal(await $('#shows video').getAttribute('src'),'https://video.test/top.webm');
    await click('#gamesTab');
    assert.equal(await $('#shows :is(video,iframe)').count(),0);
    assert.equal(await $('#desk > video').getAttribute('src'),'https://video.test/1.webm');
    await click('#close');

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
