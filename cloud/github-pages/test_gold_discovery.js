'use strict';
// Exercise the real browser filters, chapter catalog and publisher handoff.
// Only the network, embed and final board tune are replaced.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const path=require('node:path');
const root=path.resolve(process.argv[2]||path.join(__dirname,'../..'));

(async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH||process.env.SBB_CHROME||undefined});
  try {
    const page=await browser.newPage({viewport:{width:960,height:505}});
    page.setDefaultTimeout(5000);
    const errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',r=>r.fulfill({contentType:'text/html',body:
      '<!doctype html><input id="scoreDatePicker" value="2026-12-28" max="2026-12-31"><div id="scoreFilters"></div>'}));
    await page.goto('https://board.test/');
    await page.evaluate(()=>{
      const now=Date.now();
      window.offset=0;
      Date.now=()=>now+window.offset;
      const until=new Date(now+86400000).toISOString();
      const game={hostedChapter:true,league:'NFL',eventId:'1',canonicalEventKey:'NFL:1',date:'2026-12-27',
        home:'New York Jets',away:'New England Patriots',startSeconds:50,endSeconds:255,reviewUntil:until};
      const other={...game,eventId:'2',canonicalEventKey:'NFL:2',away:'Rams',home:'Cowboys',startSeconds:270,endSeconds:400};
      const show={channelId:'espn',period:'week',league:'NFL',date:'2026-12-28',durationSeconds:1200,
        youtubeId:'test_show_1',program:'PrimeTime',title:'Patriots vs Jets and more',chapters:[game,other]};
      const svp={...show,youtubeId:'test_show_2',program:'SportsCenter with Scott Van Pelt',
        chapters:[{...game,verifiedPlayable:true,narrationVerified:true,verifiedUntil:until,startSeconds:607,endSeconds:927}]};
      const nba={...show,youtubeId:'test_show_3',league:'NBA',period:'day',program:'NBA Nightly Recap',silver:true,
        chapters:[{...game,away:'Kings',home:'Wizards',league:'NBA',eventId:'3',canonicalEventKey:'NBA:3'},
          {...game,away:'Bulls',league:'NBA',eventId:'4',canonicalEventKey:'NBA:4',reviewUntil:null}]};
      window.calls=[]; window.tunes=[];
      window.apiJsonTimed=async url=>{
        const q=new URL(url,location.href).searchParams;
        const period=q.get('period');
        calls.push([period,q.get('date'),q.get('league')]);
        if(window.holdWeek&&period==='week')await new Promise(r=>window.releaseWeek=r);
        if(window.failDay&&period==='day')throw Error('offline');
        if (window.largeArchive && period==='day') {
          return {ok:true,ready:true,episodes:[{...nba,chapters:Array.from({length:80},(_,i)=>({
            ...nba.chapters[0],channelId:nba.channelId,eventId:String(i+100),
            canonicalEventKey:'NBA:'+(i+100),away:'Kings '+(i+100)
          }))}]};
        }
        const list=period==='day'?[nba]:[show,svp,svp];
        return {ok:true,ready:true,episodes:list.map(e=>({...e,chapters:e.chapters.map(c=>
          ({...c,channelId:e.channelId,narrationVerified:!!c.narrationVerified&&!window.revoked}))}))};
      };
    });
    await page.addStyleTag({path:path.join(root,'ui/hosted-roundups.css')});
    for(const src of ['ui/chapter-review.js','architecture/hosted-catalog.js','architecture/hosted-playback.js','ui/hosted-roundups.js'])
      await page.addScriptTag({path:path.join(root,src)});
    const status=()=>page.locator('#sbbRoundupsStatus').innerText();
    const count=selector=>page.locator(selector).count();
    const find=value=>page.locator('#ruSearch').fill(value);
    const open=()=>page.evaluate(()=>SBB_HOSTED_ROUNDUPS.commentary());
    const ready=()=>page.locator('#sbbRoundupsResults[aria-busy="false"]').waitFor({state:'attached'});
    await page.evaluate(()=>SBB_HOSTED_PLAYER.bind((e,c)=>{
      const item=SBB_HOSTED_PLAYER.build(e,c,{...c,completed:true});
      tunes.push([item.youtubeId,item.startSeconds,item.endSeconds]);return true;
    }));
    assert.equal(await page.evaluate(()=>calls.length),0);
    await open();
    assert.equal(await status(),'3 games · 4 segments · 1 Gold');
    assert.equal(await count('.ru-review'),3);
    await find('Patriots');
    assert.equal(await status(),'1 game · 2 segments · 1 Gold','ignore teams in the episode title');
    assert.equal(await count('.ru-game .ru-link'),2);
    await page.click('.ru-review');
    await page.locator('#sbbChapterReview').waitFor();
    assert(await page.locator('[data-save]').isDisabled(),'unavailable embed cannot confirm');
    await page.click('[data-close]');
    await page.click('#ruApproved');
    assert.equal(await count('.ru-review'),0);
    assert.equal(await count('.ru-play'),1);
    await find('SVP');
    assert.match(await page.locator('.ru-play').innerText(),/10:07–15:27/);
    assert.equal(await page.evaluate(()=>calls.length),2,'filtering stays local');
    await page.evaluate(()=>offset+=121000);
    await page.click('.ru-play');
    await page.locator('#sbbRoundupsDialog').waitFor({state:'hidden'});
    assert.deepEqual(await page.evaluate(()=>tunes),[['test_show_2',607,927]]);
    assert.deepEqual(await page.evaluate(()=>calls.at(-1)),['game','2026-12-27','ALL']);
    await open();
    await page.locator('#sbbRoundupsDate').fill('2026-12-27');
    await ready();
    assert.equal(await status(),'2 games · 3 segments · 1 Gold');
    await page.evaluate(()=>{offset+=121000;window.revoked=true;});
    await page.click('.ru-play');
    await ready();
    assert.equal(await count('.ru-play'),0,'stale play button cannot promote revoked narration');
    assert.equal(await page.evaluate(()=>tunes.length),1);
    await page.evaluate(()=>{window.failDay=true;offset+=121000;});
    await page.click('#sbbRoundupsRecent');
    await ready();
    assert.match(await status(),/3 segments · 0 Gold.*Some shows could not load/);
    await page.evaluate(()=>window.failDay=false);
    await page.getByText('Retry missing shows').click();
    await ready();
    await page.locator('#sbbRoundupsLeague').selectOption('NBA');
    await ready();
    assert.equal(await status(),'1 game · 1 segment · 0 Gold');
    assert.equal(await count('.ru-review'),1,'link-only chapters excluded');
    await page.evaluate(()=>{window.holdWeek=true;offset+=121000;});
    await page.locator('#sbbRoundupsLeague').selectOption('ALL');
    assert.match(await status(),/1 game.*Checking more shows/);
    await find('Kings');
    assert.equal(await count('.ru-review'),1,'fast feed is interactive before slow feed returns');
    await page.evaluate(()=>releaseWeek());
    await ready();
    assert.equal(await count('.ru-review'),1,'late feed preserves the search');
    await page.setViewportSize({width:320,height:800});
    await page.evaluate(()=>document.documentElement.style.fontSize='200%');
    assert(await page.evaluate(()=>['#sbbRoundupsDialog','.ru-period','.ru-filters','.ru-game'].every(sel=>{
      const el=document.querySelector(sel);return el.scrollWidth<=el.clientWidth+2;
    })));
    await page.evaluate(()=>{window.largeArchive=true; window.holdWeek=false; offset+=121000;});
    await page.locator('#sbbRoundupsLeague').selectOption('NBA');
    await ready();
    assert.equal(await count('.ru-game'),36);
    await page.getByText('Show more games').click();
    assert.equal(await count('.ru-game'),72);
    await find('Kings 179');
    assert.equal(await count('.ru-game'),1);
    assert.equal(await count('[data-roundups-chapter="NBA:179"]'),1);
    assert.deepEqual(errors,[]);
    console.log('PASS Commentary discovery, distinct shows, game dates, partial results, small screens and stale review recovery');
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
