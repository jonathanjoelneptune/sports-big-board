// Offline round trip through the real dialogs and catalog with a fake iframe.
const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium} = require('playwright');
const file = name => path.join(__dirname,'..',name);
(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH || undefined});
  try {
    const page = await browser.newPage({viewport:{width:360,height:760}});
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    page.setDefaultTimeout(6500);
    await page.setContent('<div id="scoreFilters"><button data-score-filter="NFL" class="active">NFL</button></div>' +
      '<input id="scoreDatePicker" type="date" max="2026-12-06" value="2026-12-06">');
    await page.addStyleTag({path:file('ui/hosted-roundups.css')});
    await page.evaluate(() => {
      const episode = {
        league:'NFL',youtubeId:'video123456',date:'2026-12-06',period:'week',
        channelId:'exampleChannel',durationSeconds:60,program:'Fixture show',title:'Fixture show',
      };
      const chapter = {
        ...episode, eventId:'1',away:'Buffalo Bills',home:'New England Patriots',canonicalEventKey:'NFL:1',
        startSeconds:4,endSeconds:7,hostedChapter:true,reviewUntil:new Date(Date.now()+3600000).toISOString()
      };
      window.apiJsonTimed = async () => ({ok:true,ready:true,episodes:[{...episode,chapters:[chapter]}]});
      window.SBB_HOSTED_PLAYER = {play:async () => false};
      window.mode = 'blocked';
      window.YT = {Player:class {
        constructor(host,opts) {
          this.opts = opts;
          this.host = host;
          queueMicrotask(() => opts.events.onReady({target:this}));
        }
        loadVideoById(args) {
          window.loads = (window.loads || 0) + 1;
          window.args = args;
          this.started = performance.now();
          if (window.mode==='blocked') return this.opts.events.onError({data:150});
          if (window.mode==='transient') return this.opts.events.onError({data:5});
          this.opts.events.onStateChange({data:1});
        }
        getVideoData(){return {video_id:episode.youtubeId};}
        getCurrentTime(){return window.mode==='seek'?6.9:4+(performance.now()-this.started)/1000;}
        getPlayerState(){return 1;}
        isMuted(){return window.mode==='muted';}
        getVolume(){return 80;}
        getPlaybackRate(){return 1;}
        destroy(){this.host.remove();}
      }};
    });
    for (const src of ['ui/chapter-review.js','architecture/hosted-catalog.js','ui/hosted-roundups.js'])
      await page.addScriptTag({path:file(src)});
    await page.click('#sbbRoundupsBtn');
    await page.click('.ru-review');
    const box = page.locator('#sbbChapterReview'), save = box.locator('[data-save]');
    await box.locator('[data-retry]').waitFor();
    assert.deepEqual(await page.evaluate(()=>window.args),{videoId:'video123456',startSeconds:4,endSeconds:7});
    assert.match(await box.locator('[data-status]').innerText(),/unavailable/);
    assert.equal(await page.evaluate(()=>window.loads),1);
    await page.evaluate(()=>window.mode='transient');
    await box.locator('[data-retry]').click();
    await box.locator('[data-retry]').waitFor();
    assert.equal(await page.evaluate(()=>window.loads),3);
    assert(await save.isDisabled());
    for (const action of ['seek','muted','valid']) {
      await page.evaluate(mode => window.mode=mode,action);
      await box.locator('[data-retry]').click();
      await box.locator('[data-retry]').waitFor();
      assert(await save.isDisabled());
      assert.equal(await box.locator('input').isVisible(),action==='valid');
    }
    await box.locator('input').check();
    await save.click();
    await page.locator('.ru-gold').waitFor();
    const count = () => page.evaluate(() => SBB_HOSTED_CATALOG.forGame({
      league:'NFL',completed:true,canonicalEventKey:'NFL:1',__sbbDate:'2026-12-06'
    }).length);
    assert.equal(await count(),1);
    await page.click('button[aria-label^="Remove Gold"]');
    await page.locator('.ru-review').waitFor();
    assert.equal(await count(),0);
    assert.deepEqual(errors,[]);
    console.log('PASS simulated review, refusal, seeking, sound, confirmation and undo');
  } finally { await browser.close(); }
})().catch(e=>{ console.error(e);process.exitCode=1; });
