'use strict';
// Real browser clock and media events, synthetic video + tone, no network.
const assert = require('node:assert/strict'), path = require('node:path');
const {mkdtempSync, readFileSync, rmSync} = require('node:fs');
const {execFileSync} = require('node:child_process');
const {chromium} = require('playwright');
const root = path.resolve(process.argv[2] || path.join(__dirname,'../..'));

function sample() {
  const dir = mkdtempSync(path.join(require('node:os').tmpdir(),'fastcast-'));
  try {
    const file = path.join(dir,'test.mp4');
    execFileSync('ffmpeg',['-loglevel','error','-f','lavfi','-i','testsrc2=size=256x144:rate=24',
      '-f','lavfi','-i','sine=frequency=440:sample_rate=48000','-t','60','-c:v','libx264','-preset','ultrafast',
      '-g','24','-c:a','aac','-movflags','+faststart',file]);
    return readFileSync(file);
  } finally { rmSync(dir,{recursive:true,force:true}); }
}

(async () => {
  const film = sample();
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH||process.env.SBB_CHROME||undefined});
  try {
    const page = await browser.newPage({viewport:{width:360,height:760}});
    const errors = [], requests = [];
    page.on('pageerror',e=>errors.push(e.message));
    page.setDefaultTimeout(6000);
    await page.route('**/*',async route=>{
      const req=route.request(),url=new URL(req.url());
      if (req.resourceType()==='document') return route.fulfill({contentType:'text/html',
        body:'<input id="scoreDatePicker" value="2026-05-19"><div id="scoreFilters"></div>'});
      if (req.resourceType()!=='media') return route.abort();
      requests.push(url);
      const range=req.headers().range?.match(/^bytes=(\d+)-(\d*)/);
      const start=Number(range?.[1]||0),end=Number(range?.[2]||film.length-1);
      await route.fulfill({status:range?206:200,contentType:'video/mp4',
        headers:{'accept-ranges':'bytes',...(range?{'content-range':'bytes '+start+'-'+end+'/'+film.length}:{})},
        body:film.subarray(start,end+1)});
    });
    await page.goto('https://board.test/');
    await page.addStyleTag({path:path.join(root,'ui/hosted-roundups.css')});
    await page.evaluate(()=>{
      const date='2026-05-19',until=new Date(Date.now()+3600000).toISOString();
      const game={league:'MLB',eventId:'789',canonicalEventKey:'MLB:789',date,hostedChapter:true,
        away:'Padres',home:'Dodgers',startSeconds:2,endSeconds:5,reviewUntil:until};
      const mediaId='d54a0001-fe62-42c5-b78d-de8410a0b8ce';
      const url='https://www.mlb.com/video/fastcast-tuesday-s-best-in-15-minutes-x5737';
      window.episode={mediaId,provider:'MLB',league:'MLB',channelId:'MLB',program:'MLB FastCast',
        period:'day',date,durationSeconds:60,title:"FastCast: Tuesday's best",url,silver:true,standalone:false,source:'MLB.com',
        mediaUrl:'https://mlb-cuts-diamond.mlb.com/FORGE/2026/2026-05/19/399a2712-822c9415-7fbdd57b-csvm-diamondgcp-asset_1280x720_59_4000K.mp4',
        verifiedPlayable:true,verifiedUntil:until,
        chapters:[{...game,mediaId,provider:'MLB',channelId:'MLB',destination:'MLB',url,lead:'transcript'}]};
      const youtubeId='abc12345678';
      const alt={youtubeId,program:'Alternate',title:'Alternate',period:'day',league:'MLB',date,durationSeconds:30,
        channelId:'channel',url:'https://www.youtube.com/watch?v='+youtubeId,
        chapters:[{...game,channelId:'channel',youtubeId,lead:'timed',url:'https://www.youtube.com/watch?v='+youtubeId}]};
      window.metrics=[];
      window.SBB_PLAYBACK_METRICS={record:(...args)=>metrics.push(args)};
      window.SBB_HOSTED_PLAYER={play:async()=>true};
      window.apiJsonTimed=async()=>({ok:true,ready:true,episodes:window.revoked?[alt]:[episode,alt]});
      window.pauses=[];
      const pause=HTMLMediaElement.prototype.pause;
      HTMLMediaElement.prototype.pause=function(){pauses.push(this.currentTime);return pause.call(this);};
    });
    for (const file of ['ui/chapter-review.js','architecture/hosted-catalog.js','ui/hosted-roundups.js'])
      await page.addScriptTag({path:path.join(root,file)});
    assert.deepEqual(await page.evaluate(()=>{
      const e=episode,c=e.chapters[0],valid=SBB_CHAPTER_REVIEW.eligible;
      return [valid(e,c),valid({...e,mediaUrl:e.mediaUrl.replace('mlb.com','mlb.com.evil')},c),
        valid({...e,url:e.url+'?evil'},c),valid(e,{...c,mediaId:'other'}),valid(e,{...c,date:'2026-05-18'}),
        valid(e,{...c,youtubeId:'abc12345678'}),valid(e,{...c,endSeconds:61})];
    }),[true,false,false,false,false,false,false]);
    await page.click('#sbbRoundupsBtn');
    const card=page.locator('[data-roundups-episode^="mlb:"]');
    await card.waitFor();
    assert.match(await card.innerText(),/Silver/);
    assert.equal(await card.locator('.ru-actions .ru-play').count(),1);
    assert.equal(await card.locator('.ru-chapter .ru-play').count(),0);
    const {url,mediaUrl}=await page.evaluate(()=>episode);
    assert.equal(await card.locator('.ru-chapter a').getAttribute('href'),url);
    await page.click('[data-roundups-period="commentary"]');
    const row=page.locator('[data-clip-key^="mlb:"]');
    const review=row.locator('.ru-review'), dialog=page.locator('#sbbChapterReview');
    const video=dialog.locator('video'), checkbox=dialog.locator('input'), save=dialog.locator('[data-device]');
    const scope=()=>page.evaluate(()=>SBB_CHAPTER_REVIEW.scope(episode,episode.chapters[0]));
    await row.waitFor();
    assert.match(await row.innerText(),/Likely narration/);
    assert.match(await page.locator('.ru-game').innerText(),/Play calls detected/);
    assert.equal(requests.length,0);
    const waitStarted=()=>page.waitForFunction(()=>{
      const v=document.querySelector('video');
      return v && v.currentTime>2.08 && !v.paused;
    });
    const close=async()=>{
      await dialog.locator('[data-close]').click();
      await dialog.waitFor({state:'detached'});
    };
    const signalError=code=>page.evaluate(code=>{
      document.addEventListener('loadstart',function fail(e){
        if (!(e.target instanceof HTMLVideoElement)) return;
        document.removeEventListener('loadstart',fail,true);
        Object.defineProperty(e.target,'error',{value:{code}});
        e.target.dispatchEvent(new Event('error'));
      },true);
    },code);
    // An unavailable format must not trigger a transport retry or a fallback autoplay.
    await signalError(4);
    await page.fill('#ruSearch','FastCast');
    await review.click();
    await dialog.locator('[data-choices]').waitFor();
    assert.equal(await dialog.locator('[data-publisher]').getAttribute('href'),url);
    assert.match(await dialog.locator('[data-limit]').innerText(),/full show/);
    assert.equal(await checkbox.isVisible(),false);
    const alternate=dialog.locator('[data-alternate]');
    assert.match(await alternate.innerText(),/Alternate/);
    await alternate.click();
    await dialog.waitFor({state:'detached'});
    await page.waitForFunction(()=>document.activeElement?.textContent.includes('Alternate'));
    assert.equal(await page.locator('video,iframe').count(),0);
    // A network error before the first frame gets one fresh bounded request.
    await signalError(2);
    await review.click();
    await waitStarted();
    assert.match(await dialog.locator('[data-show]').innerText(),/estimated from captions/);
    assert.equal(await video.getAttribute('src'),mediaUrl+'#t=2,5');
    assert.deepEqual(await page.evaluate(()=>metrics.map(([src,result,,context])=>[src,result,context])),
      ['failed','started','recovered'].map(result=>['mlb',result,'preview']));
    assert.equal(await checkbox.isVisible(),false);
    await checkbox.waitFor();
    assert.equal(await save.isDisabled(),true);
    assert.equal(await scope(),null);
    assert.ok(Math.abs(await page.evaluate(()=>pauses.at(-1))-5)<0.15);
    await checkbox.check();
    await save.click();
    await dialog.waitFor({state:'detached'});
    assert.equal(await scope(),'device');
    assert.deepEqual(await page.evaluate(()=>{
      const mediaId='a54a0001-fe62-42c5-b78d-de8410a0b8ce';
      const mediaUrl=episode.mediaUrl.replace('399a2712','399a2713'),c=episode.chapters[0];
      const {scope}=SBB_CHAPTER_REVIEW;
      return [scope({...episode,mediaId},{...c,mediaId}),scope({...episode,mediaUrl},c),
        scope(episode,{...c,endSeconds:6}),/https|Dodgers/.test(localStorage.getItem('sbb:chapter-reviews:v1'))];
    }),[null,null,null,false]);
    await row.locator('.ru-play').waitFor();
    await row.getByText('Undo').click();
    await review.waitFor();
    assert.equal(await scope(),null);
    for (const disrupt of [v=>{v.currentTime+=0.35;},v=>{v.muted=true;},v=>{v.playbackRate=2;},v=>{v.style.display='none';},
      async()=>{window.revoked=true;await SBB_HOSTED_CATALOG.warm(episode.date,true);}]) {
      await review.click();
      await waitStarted();
      await video.evaluate(disrupt);
      await dialog.locator('[data-retry]').waitFor();
      assert.equal(await video.count(),0);
      assert.equal(await checkbox.isVisible(),false);
      assert.equal(await scope(),null);
      await close();
    }
    // Losing publisher permission while the confirmation prompt is open
    // invalidates a fully watched segment too.
    await page.evaluate(async()=>{window.revoked=false;await SBB_HOSTED_CATALOG.warm(episode.date,true);});
    await review.click();
    await checkbox.waitFor();
    await checkbox.check();
    await page.evaluate(async()=>{window.revoked=true;await SBB_HOSTED_CATALOG.warm(episode.date,true);});
    await save.click();
    assert.equal(await save.isDisabled(),true);
    assert.match(await dialog.locator('[data-status]').innerText(),/expired/);
    assert.equal(await scope(),null);
    await close();
    assert.ok(requests.length&&requests.every(u=>u.origin+u.pathname===mediaUrl&&!u.search));
    assert.deepEqual(errors,[]);
    console.log('PASS FastCast direct range preview, boundaries, retry, alternate, manual Gold, Undo, mute, seek and revocation');
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
