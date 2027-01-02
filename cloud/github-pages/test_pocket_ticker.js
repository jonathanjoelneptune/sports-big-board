'use strict';
// SBB_CHROME=/path/to/chromium node cloud/github-pages/test_pocket_ticker.js .pages-dist
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const root=path.resolve(process.argv[2]||'.pages-dist'), base='https://board.test/sports-big-board/';
const headers={'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'*'};
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.SBB_CHROME||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1280,height:720},hasTouch:true});
    const errors=[],calls=[];
    page.setDefaultTimeout(6000);
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',route=>{
      const url=new URL(route.request().url()),p=url.pathname,date=url.searchParams.get('date');
      const json=data=>route.fulfill({json:data,headers});
      if(url.href.startsWith(base)){
        const file=path.resolve(root,p.slice('/sports-big-board/'.length));
        if(file.startsWith(root+path.sep)&&fs.existsSync(file))return route.fulfill({path:file});
        return route.abort();
      }
      if(p==='/api/ribbon-snapshot')return json({ok:true,date,scoreRowsByLeague:{NFL:[{
        eventId:'45',state:{status:'in',description:'Q2'},
        awayTeam:{name:'Team West',score:7},homeTeam:{name:'Team East',score:14}
      }]}});
      if(p.endsWith('/game-center'))return json({data:{eventId:'45',scoreboard:{periods:[{num:1,away:7,home:14}]}}});
      if(p==='/api/ticker/edition'){
        const stamp=new Date().toISOString();
        const story=(id,headline)=>({id,headline,occurredAt:stamp,sourceUrls:['https://www.espn.com/nba/story/_/id/'+id+'/story']});
        return json({schemaVersion:11,checkedAt:stamp,generatedAt:stamp,leagues:[
          {league:'NBA',items:[{...story('100','West wins'),type:'BREAKING',priority:9}]},
          {league:'MLB',items:[story('101','Padres notes')]}
        ]});
      }
      if(url.hostname==='now.core.api.espn.com'&&p.startsWith('/v1/sports/news/')){
        const id=Number(p.split('/').pop());calls.push(id);
        return json({headlines:[
          {id:999,premium:false,story:'<p>Wrong story</p>'},
          {id,headline:'Final result',premium:id===101,story:'<p>Story text<img src="https://bad.test/tracker" onerror="alert(1)"></p><script>alert(1)</script>'}
        ]});
      }
      if(url.hostname==='bad.test')errors.push('Fetched article tracker');
      return route.abort();
    });
    const by=s=>page.locator(s), cycle='.sbb-sports-ticker-cycle ';
    const start=async()=>{
      await page.goto(base+'ui/pocketreplay/index.html');
      await by('#queue').waitFor();
      await by('#close').click();
      await by(cycle+'[data-game-key="NFL:45"]').waitFor();
    };
    await start();
    const track=by('#keyInfoTrack'),rect=await track.boundingBox();
    const x=rect.x+70,y=rect.y+15;
    await page.mouse.move(x,y);
    await page.waitForFunction(()=>SBB_SPORTS_TICKER.snapshot().paused);
    await by('.ticker-alert').first().waitFor();
    assert.deepEqual(calls,[]);
    await page.mouse.click(x,y);
    await by('#ticker-story article p').waitFor();
    assert.equal(await by('#ticker-story article p').textContent(),'Story text');
    assert.equal(await by('#ticker-story img').count(),0);
    await page.keyboard.press('Escape');
    await by('#ticker-story').waitFor({state:'detached'});
    await page.mouse.move(x,y);
    await by(cycle+'[data-league="MLB"]').click();
    await page.getByText('Only the ticker brief is available.').waitFor();
    assert.equal(await by('#ticker-story article p').count(),0);
    await by('#ticker-story header button').click();
    assert.deepEqual(calls,[100,101]);
    await page.mouse.move(x,y);
    await by(cycle+'[data-game-key]').click();
    assert.match(await by('#game-score').textContent(),/Team West7Team East14/);
    await page.keyboard.press('b');
    await by('#details').waitFor({state:'hidden'});
    await page.mouse.move(x,100);
    await page.waitForFunction(()=>!SBB_SPORTS_TICKER.snapshot().paused);
    // Pause is intentional and survives swiping across the loop seam.
    await by('#tickerMotion').click();
    const offset=()=>page.evaluate(async()=>{
      const motion=document.querySelector('.sbb-sports-ticker-conveyor').getAnimations()[0];
      await motion.ready;
      const state=SBB_SPORTS_TICKER.snapshot();
      return motion.currentTime/state.animationDuration*state.cycleWidth;
    });
    const before=await offset();
    const session=await page.context().newCDPSession(page);
    for(const [type,dx] of [['touchStart',0],['touchMove',30],['touchMove',140],['touchEnd',140]]){
      await session.send('Input.dispatchTouchEvent',{type,touchPoints:type==='touchEnd'?[]:[{x:x+dx,y}]});
    }
    const after=await offset(),width=await page.evaluate(()=>SBB_SPORTS_TICKER.snapshot().cycleWidth);
    assert(Math.abs((before-after+width)%width-140)<3,'dragging right rewinds by the swipe distance');
    assert.equal(await by('dialog[open]').count(),0);
    assert.equal(await by('#tickerMotion').getAttribute('data-paused'),'true');
    await page.evaluate(()=>{
      const g={...rows[0],final:true,live:false,status:'Final',x:'14',y:'24'};
      PocketTicker.scores([g]);
      PocketTicker.reapply();
    });
    await by(cycle+'[data-game-key].ticker-alert').waitFor();
    assert.match(await by(cycle+'[data-game-key]').textContent(),/Final/);
    await by('#list').click();await by('#optionsTab').click();
    const input=page.getByLabel('Ticker speed',{exact:true});
    assert.equal(await input.inputValue(),'34.5');
    await input.fill('48');await page.getByLabel('Ticker text size',{exact:true}).fill('21');
    await by('#tickerOptions').getByRole('button',{name:'MLB',exact:true}).click();
    await by('#close').click();
    assert.equal(await by(cycle+'[data-league="MLB"]').count(),0);
    assert.equal(await page.evaluate(()=>SBB_SPORTS_TICKER.rows().length),2);
    assert.equal(await page.evaluate(()=>localStorage.getItem('sbb.sports-ticker.tuning.v528')),null);
    await start();
    assert.equal(await by(cycle+'[data-league="MLB"]').count(),0);
    assert.equal(await page.evaluate(()=>SBB_SPORTS_TICKER.tuning().speed),48);
    assert.equal(await by(cycle+'strong').first().evaluate(n=>getComputedStyle(n).fontSize),'21px');
    assert.equal((await by('#ticker').boundingBox()).height,45);
    await page.evaluate(()=>{
      localStorage.setItem('pocket.favorites',JSON.stringify([{name:'Team East',short:'East',league:'NFL'}]));
    });
    await start();
    await page.evaluate(()=>{
      const yesterday={...rows[0],date:day(-1),x:'0',y:'3'};
      PocketTicker.scores([yesterday],yesterday.date);
      SBB_SPORTS_TICKER.render([{league:'NBA',headline:'A different league'}]);
    });
    const first=by(cycle+'button').first();
    assert.equal(await first.getAttribute('data-game-key'),'NFL:45','favorite scores take priority');
    assert.match(await first.textContent(),/Team West 7 · Team East 14/,'browsing an archive does not replace current ticker scores');
    assert.equal(page.context().pages().length,1);
    assert.deepEqual(errors,[]);
    console.log('PASS PocketReplay hover, swipe, ticker preferences, score transitions, box scores and isolated article reader');
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
