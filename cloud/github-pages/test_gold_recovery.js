'use strict';
// Offline provider states drive the real preview dialog and alternate selection.
const assert = require('node:assert/strict'), path = require('node:path');
const {chromium} = require('playwright');
const root = path.resolve(process.argv[2] || path.join(__dirname,'../..'));
(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH||process.env.SBB_CHROME||undefined});
  try {
    const page = await browser.newPage({viewport:{width:360,height:760}});
    const errors = [];
    page.on('pageerror',e=>errors.push(e.message));
    page.setDefaultTimeout(5000);
    await page.setContent('<input id="scoreDatePicker" value="2026-12-20"><div id="scoreFilters"></div>');
    await page.addStyleTag({path:path.join(root,'ui/hosted-roundups.css')});
    await page.evaluate(()=>{
      const game = {channelId:'channel',league:'NFL',eventId:'12',canonicalEventKey:'NFL:12',date:'2026-12-20',
        away:'Ravens',home:'Steelers',startSeconds:55,endSeconds:161,hostedChapter:true,
        reviewUntil:new Date(Date.now()+3600000).toISOString()};
      const show = (youtubeId, program, c) => ({youtubeId, program, title:program, league:game.league,
        date:game.date, period:'week', durationSeconds:500, channelId:'channel', chapters:[c]});
      window.apiJsonTimed = async url=>({ok:true, ready:true, episodes:url.includes('period=week')?[
        show('abc12345678','PrimeTime',game),
        show('def12345678','Wrong Day',{...game,date:'2026-12-18'}),
        show('ghi12345678','Wrong Game',{...game,eventId:'13',canonicalEventKey:'NFL:13'}),
        show('alt12345678','GameDay Final',game)
      ]:[]});
      window.offset = 0;
      Object.defineProperty(performance,'now',{value:()=>1000+window.offset});
      window.loadCount = 0;
      window.metrics = [];
      window.SBB_PLAYBACK_METRICS = {record:(...row)=>window.metrics.push(row)};
      window.YT = {Player:class {
        constructor(host,opts) {
          this.events=opts.events;
          this.state=3;
          this.t=55;
          window.iframe=this;
          queueMicrotask(()=>this.events.onReady({target:this}));
        }
        loadVideoById(params) {
          window.loadCount++;
          this.args=params;
          this.events.onStateChange({data:3});
        }
        getVideoData(){return {video_id:this.args.videoId};}
        getCurrentTime(){return this.t;}
        getPlayerState(){return this.state;}
        getVolume(){return 80;}
        getPlaybackRate(){return 1;}
        isMuted(){return false;}
        destroy(){}
      }};
    });
    for (const file of ['ui/chapter-review.js','architecture/hosted-catalog.js','ui/hosted-roundups.js'])
      await page.addScriptTag({path:path.join(root,file)});
    await page.click('#sbbRoundupsBtn');
    await page.click('[data-roundups-period="commentary"]');
    await page.fill('#ruSearch','PrimeTime');
    await page.click('.ru-review');
    const dialog=page.locator('#sbbChapterReview'), link=dialog.locator('[data-publisher]');
    const metricNames=()=>page.evaluate(()=>metrics.map(x=>x[1]));
    const loads=()=>page.evaluate(()=>loadCount);
    const fail=code=>page.evaluate(data=>iframe.events.onError({data}),code);
    const next=async(ms,state,t)=>{
      await page.evaluate(([ms,state,t])=>{
        window.offset+=ms; iframe.state=state; iframe.t=t;
        iframe.events.onStateChange({data:state});
      },[ms,state,t]);
    };
    await next(15000,3,55);
    await link.waitFor();
    assert.equal(await loads(),1,'preserve a buffering iframe');
    assert.equal(await link.getAttribute('href'),'https://www.youtube.com/watch?v=abc12345678&t=55s');
    assert.match(await dialog.locator('[data-limit]').innerText(),/2:41/);
    await fail(5);
    assert.equal(await loads(),2,'retry one transient startup failure');
    await next(200,1,55);
    assert.deepEqual(await metricNames(),[],'a frozen PLAYING state cannot count as started');
    await next(250,1,55.25);
    assert.deepEqual(await metricNames(),['started','recovered']);
    await next(5000,3,55.25);
    await page.waitForFunction(()=>metrics.at(-1)?.[1]==='stalled');
    await next(300,1,55.5);
    assert.deepEqual(await metricNames(),['started','recovered','stalled','recovered']);
    await fail(150);
    assert.equal(await loads(),2);
    assert(await dialog.locator('[data-save]').isDisabled());
    assert(await dialog.locator('input').isHidden());
    assert.equal((await metricNames()).at(-1),'interrupted','post-start failures are not new attempts');
    await dialog.locator('[data-retry]').click();
    await page.evaluate(()=>iframe.events.onAutoplayBlocked());
    await next(31000,-1,55);
    await link.waitFor();
    assert.equal(await loads(),3,'autoplay policy must not cause another load');
    await fail(153);
    assert.equal((await metricNames()).at(-1),'blocked');
    assert.equal(await loads(),3,'client identification denial must not cause another load');
    assert(await page.evaluate(()=>metrics.every(x=>x[0]==='youtube'&&x[2]>=0&&x[3]==='preview')));
    const alternative=dialog.locator('[data-alternate]');
    assert.match(await alternative.innerText(),/GameDay Final/);
    await alternative.click();
    await dialog.waitFor({state:'detached'});
    await page.waitForFunction(()=>document.activeElement.getAttribute('aria-label')?.includes('GameDay Final'));
    assert.equal(await loads(),3,'never play a different program automatically');
    assert.deepEqual(errors,[]);
    console.log('PASS buffering, transient recovery, clock proof, restrictions, same-game fallback and telemetry');
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
