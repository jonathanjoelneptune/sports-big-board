'use strict';
// node cloud/github-pages/test_startup.js <built-pages-directory>
// Requires Playwright, Chromium and ffmpeg. All requests stay in the fixture.
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');
const root = path.resolve(process.argv[2] || '.pages-dist');
const base = 'https://board.test/sports-big-board/';
const headers = {'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'*'};
const video = execFileSync('ffmpeg', ['-loglevel','error','-f','lavfi','-i','testsrc2=size=240x144:rate=15',
  '-t','18','-an','-c:v','libvpx','-deadline','realtime','-f','webm','pipe:1']);

// Test the production automatic opener separately from manual score routing.
function checkAutomaticOpener(){
  const source=fs.readFileSync(path.join(root,'app.js'),'utf8');
  const start=source.indexOf('function openingGameIndex(');
  const end=source.indexOf('const target=openingGameIndex(',start);
  assert.ok(start>0 && end>start);
  const pick=require('node:vm').runInNewContext(source.slice(start,end)+';openingGameIndex',{
    isNativeItem:x=>x.mediaUrl&&!x.youtubeId,isTopPlaysItem:()=>false,isContextItem:()=>false
  });
  const embed={date:'2026-12-01',youtubeId:'abcde123456'};
  const direct={gameDate:embed.date,mediaUrl:'movie'};
  assert.equal(pick([embed,direct],[0,1]),1);
  assert.equal(pick([embed,direct],[0]),0);
  assert.equal(pick([{...embed,hostedChapter:true},direct],[0,1]),0);
  for(const patch of [{hostedEpisode:true},{mediaScope:'WEEK_LEAGUE'},{gameDate:'2026-12-02'},{externalOnly:true}])
    assert.equal(pick([embed,{...direct,...patch}],[0,1]),0);
}
checkAutomaticOpener();

function game(date) {
  const league = 'NFL', eventId = '401810001', canonicalEventKey = league+':'+eventId;
  const event = {id:eventId, date:date+'T14:00:00Z', state:{completed:true,description:'Final'},
    awayTeam:{name:'Baltimore Ravens',abbreviation:'BAL'}, homeTeam:{name:'Cincinnati Bengals',abbreviation:'CIN'}};
  const primary = {id:'recap-'+eventId, league, date, eventId, scoreEventId:eventId, canonicalEventKey,
    away:event.awayTeam.name, home:event.homeTeam.name, title:'Ravens at Bengals game highlights',
    verifiedPlayable:true, nativeValidated:true, mediaScope:'GAME', mediaUrl:'https://espnmedia-cdn.akamaized.net/fixture.mp4',
    programType:'recap', overview:true, duration:18, provider:'ESPN', sourceType:'espn-event-video'};
  return {date, league, eventId, canonicalEventKey, event, primary, databaseAuthority:true, catalogPlayableCount:1, playable:[primary]};
}

async function run(browser, early, providerFirst=false) {
  const page = await browser.newPage({viewport:{width:1536,height:780},timezoneId:'America/Los_Angeles'});
  const errors = [], requests = [];
  let release;
  const hold = new Promise(resolve => {release=resolve;});
  page.on('pageerror', e=>errors.push(e.message));
  await page.addInitScript(()=>{
    // A stale diagnostic preference must never override the viewer default.
    localStorage.setItem('sbb-diagnostics-visible','1');
    window.beforeStart = 0;
    document.addEventListener('play', ev=>{
      if(ev.target.tagName==='VIDEO'&&!window.SBB_START?.started)window.beforeStart++;
    },true);
  });
  await page.route('**/*', async r=>{
    const req=r.request(), url=new URL(req.url()), p=url.pathname;
    if(req.url().startsWith(base)){
      const file=path.resolve(root,p.slice('/sports-big-board/'.length)||'index.html');
      if(file.startsWith(root+path.sep)&&fs.existsSync(file))return r.fulfill({path:file});
      return r.abort();
    }
    if(!p.startsWith('/api/'))return r.abort();
    if(req.method()==='OPTIONS')return r.fulfill({status:204,headers});
    requests.push(p);
    const json=(data,status=200)=>r.fulfill({headers,status,json:data});
    if(p==='/api/status')return json({ok:true,highlightlyConfigured:true});
    if(p==='/api/mlb/matches')return json({ok:false},429);
    if(p==='/api/ribbon-snapshot'){
      const date=url.searchParams.get('date');
      const prev=new Date();prev.setDate(prev.getDate()-1);
      const yesterday=prev.toLocaleDateString('sv-SE',{timeZone:'America/Los_Angeles'});
      const plans={};
      if(date===yesterday){
        if(early)await hold;
        const plan=game(date);plans[plan.canonicalEventKey]=plan;
      }
      return json({date,ok:true,scoreInventoryComplete:true,scoreRowsByLeague:{},eventPlans:plans});
    }
    if(p==='/api/media')return r.fulfill({headers,contentType:'video/webm',body:video});
    return json({ok:true,data:[],events:[],matches:[],media:[]});
  });
  try {
    page.setDefaultTimeout(15000);
    await page.goto(base,{waitUntil:'domcontentloaded'});
    await page.waitForFunction(()=>highlightlyRateLimited);
    if(early)assert.equal(await page.evaluate(()=>PROGRAM.length),0);
    else {
      await page.waitForFunction(()=>document.getElementById('launchWarmProgressPct').textContent==='100%');
      assert.equal(await page.evaluate(()=>nativeEl(activeSlot).paused && nativeEl(activeSlot).readyState>=3),true);
    }
    assert.equal(await page.locator('#app-shell').evaluate(n=>n.inert),true);
    if(!early){
      assert.match(await page.locator('#launchTitle').textContent(),/Ravens.*Bengals/i);
      await page.locator('#launchPlayBtn').focus();
      await page.keyboard.press('Space');
    } else await page.locator('#launchPlayBtn').click();
    if(providerFirst){
      const yesterday=await page.evaluate(()=>localDateISO(-1));
      await page.evaluate(item=>mergeLiveProgram([item],false),{...game(yesterday).primary,gameDate:yesterday});
    }
    release();
    await page.waitForFunction(()=>{
      const v=nativeEl(activeSlot);
      return !v.paused&&v.currentTime>1&&v.videoWidth>0&&v.getVideoPlaybackQuality().totalVideoFrames>2&&
        !v.classList.contains('hidden')&&document.getElementById('bumper').classList.contains('hidden');
    });
    await page.keyboard.press('Space');
    const time=await page.evaluate(()=>nativeEl(activeSlot).currentTime);
    assert.equal(await page.evaluate(()=>nativeEl(activeSlot).paused&&manualPauseRequested),true);
    await page.keyboard.press('Space');
    await page.waitForFunction(t=>nativeEl(activeSlot).currentTime>t+0.5,time);
    if(providerFirst){
      const resumed=await page.evaluate(()=>{
        const v=nativeEl(activeSlot),button=document.getElementById('playBtn');
        const position=v.currentTime;
        button.click();button.click(); // Resume before the queued pause event is delivered.
        return position;
      });
      await page.waitForFunction(t=>!manualPauseRequested&&!nativeEl(activeSlot).paused&&
        nativeEl(activeSlot).currentTime>t+.2,resumed,{timeout:4000});
      const before=await page.evaluate(()=>({token:playbackSelectionToken,time:nativeEl(activeSlot).currentTime}));
      await page.locator('#nextBtn').click();
      await page.waitForFunction(t=>nativeEl(activeSlot).currentTime>t+.2,before.time);
      assert.equal(await page.evaluate(()=>playbackSelectionToken),before.token,'one-game Next cannot retune the active slot');
      assert.equal(requests.filter(p=>p==='/api/media').length,1,'only one decoder should fetch the startup clip');
    }
    assert.equal(await page.evaluate(()=>window.beforeStart),0);
    assert.equal(await page.evaluate(()=>scoreBrowseDate===localDateISO(0)&&clip(currentIndex).gameDate===localDateISO(-1)),true);
    if(!requests.includes('/api/espn/scoreboard'))await page.waitForRequest(r=>new URL(r.url()).pathname==='/api/espn/scoreboard');
    assert(!requests.some(x=>['/api/history/audit','/api/history/media-sources','/api/browse/participants'].includes(x)));
    assert.equal(await page.locator('#app-shell').evaluate(n=>n.inert),false);
    assert.equal(await page.locator('.sport-feed-diagnostics').isVisible(),false);
    assert.equal(await page.locator('#coveragePipeline').isVisible(),false);
    if(!early){
      // Exercise the actual gesture so a second brand handler cannot mask a regression.
      const brand=page.locator('.top-nav-header .brand');
      await brand.click({clickCount:5});
      assert.equal(await page.locator('#coveragePipeline').isVisible(),true);
      await brand.click({clickCount:5});
      assert.equal(await page.locator('#coveragePipeline').isVisible(),false);
      for(const width of [960,393,320]){
        await page.setViewportSize({width,height:780});
        await page.waitForFunction(()=>document.documentElement.scrollWidth<=innerWidth);
        const boxes=await page.evaluate(()=>['#currentTitle','#playBtn','#nextBtn'].map(sel=>{
          const {left,right,top,bottom}=document.querySelector(sel).getBoundingClientRect();
          return {left,right,top,bottom};
        }));
        const [title,play]=boxes;
        assert(boxes.every(r=>r.left>=0&&r.right<=width&&r.right>r.left),'Controls fit at '+width);
        assert(title.right<=play.left||title.bottom<=play.top,'Title clears controls at '+width);
      }
    }
    assert.deepEqual(errors,[]);
    console.log('PASS MLB 429, '+(providerFirst?'provider first and single-game Next':early?'early Start':'buffered Start')+', fallback, decoded frames, pause, resume, no hidden audits');
  } finally {
    release();
    await page.close();
  }
}

(async()=>{
  const browser=await chromium.launch({executablePath:process.env.SBB_CHROME||undefined});
  try{await run(browser,false);await run(browser,true);await run(browser,true,true);}
  finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
