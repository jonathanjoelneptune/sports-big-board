// Device-only review decisions. Mock the publisher's player, never its approval.
const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium} = require('playwright');
const root = process.argv[2] || path.resolve(__dirname,'../..');
const origin = 'https://board.test/sports-big-board/';
const store = 'sbb:chapter-reviews:v1';

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH || process.env.SBB_CHROME || undefined});
  try {
    const context = await browser.newContext();
    const errors = [];
    await context.route('**/*',route => route.request().url() === origin
      ? route.fulfill({contentType:'text/html',body:'<!doctype html><body><button id="playBtn">Play</button></body>'})
      : route.abort());
    async function load(page) {
      await page.goto(origin);
      await page.evaluate(() => {
        window.episode = {youtubeId:'example_123',channelId:'exampleChannel',program:'Example review',
          league:'NFL',date:'2026-12-28',period:'week',durationSeconds:600};
        window.chapter = {...episode,date:'2026-12-27',eventId:'49',canonicalEventKey:'NFL:49',
          hostedChapter:true,away:'Buffalo Bills',home:'New England Patriots',startSeconds:3,endSeconds:6,
          reviewUntil:new Date(Date.now()+2*86400000).toISOString()};
        window.apiJsonTimed = async () => ({ok:true,ready:true,episodes:[{...episode,chapters:[chapter]}]});
        window.game = {league:chapter.league,canonicalEventKey:chapter.canonicalEventKey,date:chapter.date,completed:true};
        window.YT = {Player:class {
          constructor(host, opts) {
            this.opts=opts;
            queueMicrotask(()=>opts.events.onReady({target:this}));
          }
          loadVideoById(args){this.args=args;this.start=performance.now();this.opts.events.onStateChange({data:1});}
          getCurrentTime(){return this.args.startSeconds+(performance.now()-this.start)/1000;}
          getVideoData(){return {video_id:this.args.videoId};}
          isMuted(){return false;}
          getVolume(){return 50;}
          getPlayerState(){return 1;}
          getPlaybackRate(){return 1;}
          destroy(){}
        }};
        window.activeSlot = 'A';
        window.playbackSelectionToken = 1;
        window.manualPauseRequested = false;
        window.currentSlotPlaying = () => !window.manualPauseRequested;
        document.querySelector('#playBtn').onclick = () => {window.manualPauseRequested = !window.manualPauseRequested;};
      });
      for (const src of ['ui/chapter-review.js','architecture/hosted-catalog.js']) {
        await page.addScriptTag({path:path.join(root,src)});
      }
    }
    async function begin(page){
      await page.bringToFront();
      await page.evaluate(()=>SBB_HOSTED_CATALOG.warm(chapter.date,true));
      await page.evaluate(()=>SBB_CHAPTER_REVIEW.open(episode,chapter,'0:03–0:06',()=>{}));
      const dialog=page.locator('#sbbChapterReview');
      assert(await dialog.locator('[data-device]').isHidden());
      await dialog.locator('input').waitFor();
      assert(await dialog.locator('[data-device]').isDisabled());
      await dialog.locator('input').check();
      return dialog;
    }
    const board = await context.newPage();
    const other = await context.newPage();
    for (const page of [board,other]) {
      page.setDefaultTimeout(8000);
      page.on('pageerror',err => errors.push(err.message));
      await load(page);
    }
    const scope = page => page.evaluate(()=>SBB_CHAPTER_REVIEW.scope(episode,chapter));
    const saved = page => page.evaluate(k=>localStorage.getItem(k),store);
    assert.equal(await scope(other),null);
    const dialog = await begin(board);
    await dialog.locator('[data-device]').click();
    await board.waitForFunction(()=>!manualPauseRequested && SBB_HOSTED_CATALOG.forGame(game).length===1);
    assert.equal(await scope(board),'device');
    const stored = await saved(board);
    assert(!/https|Buffalo|Example review|New England/.test(stored));
    const [record] = JSON.parse(stored);
    assert(record.until > record.at && record.until-record.at <= 86400000);
    await other.waitForFunction(()=>SBB_CHAPTER_REVIEW.scope(episode,chapter)==='device');
    await load(board);
    assert.equal(await scope(board),'device');
    const checks = await board.evaluate(()=>{
      const {until,scope} = SBB_CHAPTER_REVIEW;
      const now = Date.now, deadline = Date.parse(until(episode,chapter));
      const shorter = new Date(now()+5000).toISOString();
      const invalid = [
        scope({...episode,durationSeconds:601},chapter),
        scope({...episode,channelId:'other'},{...chapter,channelId:'other'}),
        scope({...episode,youtubeId:'example_124'},{...chapter,youtubeId:'example_124'}),
        scope(episode,{...chapter,eventId:'50',canonicalEventKey:'NFL:50'}),
        scope(episode,{...chapter,date:'2026-12-26'}),
        scope(episode,{...chapter,startSeconds:2}),
        scope(episode,{...chapter,endSeconds:7}),
        scope(episode,{...chapter,reviewUntil:null})
      ];
      const shortened = until(episode,{...chapter,reviewUntil:shorter});
      Date.now = ()=>deadline;
      const expired = scope(episode,chapter);
      Date.now = now;
      return {deadline,invalid,shortened,shorter,expired};
    });
    assert.equal(checks.deadline,record.until);
    assert(checks.invalid.every(value=>value===null));
    assert.equal(checks.shortened,checks.shorter);
    assert.equal(checks.expired,null);
    await board.evaluate(()=>SBB_HOSTED_CATALOG.warm(chapter.date,true));
    assert.equal(await board.evaluate(()=>SBB_HOSTED_CATALOG.forGame(game).length),1);
    await other.evaluate(()=>SBB_CHAPTER_REVIEW.forget(episode,chapter));
    await board.waitForFunction(()=>SBB_CHAPTER_REVIEW.scope(episode,chapter)===null);
    assert.equal(await board.evaluate(()=>SBB_HOSTED_CATALOG.forGame(game).length),0);
    assert.equal(await saved(board),null);
    await board.evaluate(k=>localStorage.setItem(k,'invalid'),store);
    await load(board);
    assert.equal(await scope(board),null);
    const blocked = await begin(board);
    await board.evaluate(()=>{
      window.playbackSelectionToken++;
      Storage.prototype.setItem=()=>{throw new DOMException('Storage full','QuotaExceededError');};
    });
    await blocked.locator('[data-device]').click();
    assert.match(await blocked.locator('[data-status]').textContent(),/Could not save/);
    assert.equal(await scope(board),null);
    await blocked.locator('[data-save]').click();
    await blocked.waitFor({state:'hidden'});
    assert.equal(await scope(board),'tab');
    assert.equal(await board.evaluate(()=>manualPauseRequested),true,'Preserve a changed playback selection');
    assert.equal(await scope(other),null);
    await load(board);
    assert.equal(await scope(board),null);
    assert.deepEqual(errors,[]);
    console.log('PASS simulated Gold review, optional browser save, exact identity, expiration, cross-tab undo, storage failure and tab-only fallback');
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
