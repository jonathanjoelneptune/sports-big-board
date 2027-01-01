// Standalone browser regression. Requires Playwright and Chromium.
// CHROMIUM_PATH=/path/to/chromium node tests/test_hosted_roundups_v6135.js
const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium} = require('playwright');
const file = name => path.join(__dirname, '..', name);

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH || undefined});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(3500);
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    await page.route('**/*', route => route.abort());
    await page.setContent(`
      <header class="top-nav-header">
        <div id="scoreFilters"><button data-score-filter="ALL" class="active">All</button></div>
      </header>
      <input type="date" id="scoreDatePicker" value="2026-12-29" max="2026-12-29">
    `);
    await page.evaluate(() => {
      window.requests = [];
      window.plays = [];
      window.shortcuts = [];
      document.addEventListener('keydown', event => shortcuts.push(event.key));
      window.apiJsonTimed = async url => {
        const {date, period, league} = Object.fromEntries(new URL(url, 'https://board.test').searchParams);
        requests.push([date,period,league]);
        if (window.fail) throw new Error('offline');
        if (window.delay) await new Promise(resolve => { window.release = resolve; });
        const lg = period === 'week' ? 'NFL' : 'NBA';
        const chapter = {
          league:lg, date:'2026-12-26', away:'Visitors', home:'Home', startSeconds:80, endSeconds:120,
          verifiedPlayable:true, narrationVerified:false, verifiedUntil:'2099-01-01T00:00:00Z'
        };
        const episode = {
          youtubeId:'ePiSoDE_012', period, league:lg, date:'2026-12-26',
          program:'Recap', title:'Game <img src=x> & news', source:'Publisher',
          verifiedPlayable:period === 'week', verifiedUntil:chapter.verifiedUntil,
          chapters:[
            {...chapter, eventId:'1', canonicalEventKey:lg+':1'},
            {...chapter, eventId:'2', canonicalEventKey:lg+':2', startSeconds:150, endSeconds:190,
              narrationVerified:true},
            {...chapter, eventId:'3', canonicalEventKey:lg+':3', startSeconds:-1},
          ]
        };
        return {ok:true,ready:true,date,period,episodes:date ? [] : [episode]};
      };
      window.SBB_HOSTED_PLAYER = {play:async (episode,chapter) => {
        plays.push([episode.youtubeId, chapter?.canonicalEventKey]);
        return !window.playFailed;
      }};
    });
    for (const script of ['architecture/controller-readiness-v540.js','architecture/hosted-catalog.js','ui/hosted-roundups.js']) {
      await page.addScriptTag({path:file(script)});
    }
    await page.addStyleTag({path:file('ui/hosted-roundups.css')});
    const btn = page.locator('#sbbRoundupsBtn'), panel = page.locator('#sbbRoundupsDialog');
    const status = page.locator('#sbbRoundupsStatus'), chapters = page.locator('[data-roundups-chapter]');
    const ready = () => page.locator('#sbbRoundupsResults[aria-busy=false]').waitFor({state:'attached'});
    const last = () => page.evaluate(() => requests.at(-1));
    assert.deepEqual(await page.evaluate(() => requests), []);
    await btn.focus();
    await page.keyboard.press('Space');
    await ready();
    assert.deepEqual(await page.evaluate(() => requests), [['2026-12-29','day','ALL'],['','day','ALL']]);
    assert.match(await status.textContent(), /No daily shows.*Recent daily shows/);
    assert.equal(await panel.locator('img').count(), 0);
    assert.equal(await chapters.count(), 2);
    assert.equal(await chapters.first().locator('button').count(), 0);
    assert.equal(await panel.locator('.ru-actions button').count(), 0);
    assert.equal(await chapters.first().locator('a').getAttribute('href'), 'https://www.youtube.com/watch?v=ePiSoDE_012&t=80s');
    assert.equal(await chapters.first().locator('a').getAttribute('target'), '_blank');
    assert.equal(await chapters.last().locator('button').count(), 1);
    await page.evaluate(() => {window.playFailed=true;});
    await chapters.last().locator('button').click();
    assert.match(await status.textContent(), /YouTube/);
    assert.equal(await panel.isVisible(), true);
    await panel.locator('.ru-switch').click();
    await ready();
    assert.deepEqual(await last(), ['', 'week', 'ALL']);
    assert.equal(await panel.locator('.ru-actions button').count(), 1);
    await panel.locator('#sbbRoundupsPrev').click();
    await ready();
    assert.deepEqual(await last(), ['2026-12-22', 'week', 'ALL']);
    await panel.locator('#sbbRoundupsLeague').selectOption('NBA');
    await ready();
    assert.deepEqual(await last(), ['', 'day', 'NBA']);
    assert.equal(await page.locator('#scoreDatePicker').inputValue(),'2026-12-29');
    assert.equal(await page.locator('[data-roundups-period=day]').getAttribute('aria-pressed'), 'true');
    await page.evaluate(() => {window.fail=true;});
    await panel.locator('#sbbRoundupsDate').fill('2026-12-21');
    await ready();
    assert.match(await status.textContent(),/Could not load/);
    await page.evaluate(() => {window.fail=false;});
    await panel.getByRole('button',{name:'Try again'}).click();
    await ready();
    assert.equal(await chapters.count(),2);

    // The late response from the previous selection cannot replace the newer games.
    await page.evaluate(() => {window.delay=true;});
    await panel.locator('#sbbRoundupsDate').fill('2026-12-20');
    await page.evaluate(() => {window.delay=false;});
    await panel.locator('#sbbRoundupsLeague').selectOption('NFL');
    await ready();
    await page.evaluate(() => window.release());
    assert.equal(await chapters.first().getAttribute('data-roundups-chapter'),'NFL:1');
    for (const width of [320,390,800,1280]) {
      await page.setViewportSize({width,height:800});
      assert.deepEqual(await panel.evaluate(el => [...el.querySelectorAll('*')]
        .filter(e=>e.clientWidth && e.scrollWidth>e.clientWidth+1).map(e=>e.className)),[]);
    }
    await page.keyboard.press('Escape');
    await panel.waitFor({state:'hidden'});
    await page.waitForFunction(() => document.activeElement.id === 'sbbRoundupsBtn');
    assert.deepEqual(await page.evaluate(() => shortcuts),[]);
    await page.evaluate(() => {
      window.playFailed=false;
      SBB_SEMANTIC_NAVIGATION.focus(document.getElementById('sbbRoundupsBtn'));
      SBB_SEMANTIC_NAVIGATION.activate();
    });
    await ready();
    assert.equal(await page.evaluate(() => SBB_SEMANTIC_NAVIGATION.current().dataset.roundupsPeriod),'day');
    await chapters.last().locator('button').click();
    await panel.waitFor({state:'hidden'});
    assert.deepEqual(await page.evaluate(() => plays.at(-1)),['ePiSoDE_012','NBA:2']);
    assert.deepEqual(errors,[]);
    console.log('PASS hosted roundups navigation, fallback, links, verification, errors, stale results, controller and responsive layouts');
  } finally {
    await browser.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
