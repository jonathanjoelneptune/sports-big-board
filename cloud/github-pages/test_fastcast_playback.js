'use strict';
// Exercise the real board, catalog and A/B controller with a local, seekable
// synthetic movie. No publisher requests or real show footage are used.
// node cloud/github-pages/test_fastcast_playback.js <built-pages-directory>
const assert=require('node:assert/strict');
const {execFileSync}=require('node:child_process');
const {chromium}=require('playwright');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const root=path.resolve(process.argv[2]||'.pages-dist'),base='https://board.test/sports-big-board/';
const temp=fs.mkdtempSync(path.join(os.tmpdir(),'sbb-fastcast-'));
const headers={'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'*'};
const date='2026-05-19',league='MLB',mediaId='d54a0001-fe62-42c5-b78d-de8410a0b8ce';
const mediaUrl='https://mlb-cuts-diamond.mlb.com/FORGE/2026/2026-05/19/399a2712-822c9415-7fbdd57b-csvm-diamondgcp-asset_1280x720_59_4000K.mp4';
const approved={verifiedPlayable:true,verifiedUntil:new Date(Date.now()+3600000).toISOString()};
const chapter=(id,start,end)=>({...approved,league,mediaId,date,eventId:id,canonicalEventKey:league+':'+id,
  provider:'MLB',channelId:'MLB',destination:'MLB',url:'https://www.mlb.com/video/fastcast-tuesday-s-best-in-15-minutes-x5737',
  away:'Cubs',home:'Mets',startSeconds:start,endSeconds:end,narrationVerified:true});
const episode={...approved,league,date,mediaId,mediaUrl,channelId:'MLB',provider:'MLB',period:'day',durationSeconds:897,standalone:false,silver:true,
  source:'MLB.com',program:'MLB FastCast',title:"FastCast: Tuesday's best in 15 minutes",
  url:'https://www.mlb.com/video/fastcast-tuesday-s-best-in-15-minutes-x5737',
  chapters:[chapter('123',2,6),chapter('456',7,10)]};
const game={league,date,competitionId:league,canonicalEventKey:'MLB:123',eventId:'123',id:'123',status:'Final',
  completed:true,awayTeam:{name:'Cubs'},homeTeam:{name:'Mets'}};
const ordinary={...game,id:'recap',matchId:'123',mediaUrl:'https://espnmedia-cdn.akamaized.net/ordinary.mp4',mediaScope:'GAME',
  verifiedPlayable:true,overview:true,programType:'recap',title:'Cubs at Mets highlights'};
(async()=>{
  let browser,page;
  try{
    const filename=path.join(temp,'match.webm');
    execFileSync('ffmpeg',['-loglevel','error','-f','lavfi','-i','testsrc2=size=240x144:rate=24','-t','14','-an',
      '-c:v','libvpx','-g','24','-deadline','realtime',filename]);
    const movie=fs.readFileSync(filename);
    browser=await chromium.launch({executablePath:process.env.SBB_CHROME||process.env.CHROMIUM_PATH||undefined});
    page=await browser.newPage();page.setDefaultTimeout(9000);
    const errors=[],requests=[];
    let revoked=false;
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname;
      if(req.url().startsWith(base)){
        const file=path.resolve(root,p.slice('/sports-big-board/'.length)||'index.html');
        if(file.startsWith(root+path.sep)&&fs.existsSync(file))return route.fulfill({path:file});
        return route.abort();
      }
      if(req.url()!==mediaUrl&&!p.startsWith('/api/'))return route.abort();
      if(req.method()==='OPTIONS')return route.fulfill({status:204,headers});
      const json=data=>route.fulfill({headers,json:data});
      if(p==='/api/hosted-roundups')return json({ok:true,ready:true,episodes:revoked?[]:[episode]});
      if(p==='/api/ribbon-snapshot'){
        const day=url.searchParams.get('date');
        return json({date:day,ok:true,scoreInventoryComplete:true,scoreRowsByLeague:day===date?{MLB:[game]}:{},eventPlans:{}});
      }
      if(p==='/api/media'||req.url()===mediaUrl){
        requests.push(req.url());
        const from=Number(/bytes=(\d+)/.exec(req.headers().range)?.[1]||0);
        return route.fulfill({status:206,headers:{...headers,'Accept-Ranges':'bytes',
          'Content-Range':'bytes '+from+'-'+(movie.length-1)+'/'+movie.length},contentType:'video/webm',body:movie.subarray(from)});
      }
      return json({ok:true,events:[],media:[],data:[],matches:[]});
    });
    await page.goto(base,{waitUntil:'domcontentloaded'});
    await page.locator('#launchPlayBtn').click();
    const plan=await page.evaluate(async({game,ordinary,date})=>{
      const cat=SBB_HOSTED_CATALOG,hp=SBB_HOSTED_PLAYER;
      await cat.list(date,'day','ALL',{refresh:true});
      const {episodes:[e]}=await cat.list(date,'game','ALL',{refresh:true});
      if(!e)throw Error('FastCast missing from catalog');
      const [a,b]=e.chapters;
      const first=hp.build(e,a,game),second=hp.build(e,b,{...game,id:'456',canonicalEventKey:'MLB:456'});
      const full=hp.build(e),raw={...ordinary,mediaUrl:e.mediaUrl};
      const selection=scoreCardPlaybackSelection(game,[ordinary,raw,full]);
      window.testMedia={e,a,b,first,second,full,ordinary};
      return [!!first,!!second,!!full,selection.primary?.id===first?.id,selection.ranked.some(x=>x.id===ordinary.id),
        selection.ranked.every(x=>x.hostedChapter||x.mediaUrl!==e.mediaUrl),playbackItemKey(first)!==playbackItemKey(second),
        !hp.key({...first,endSeconds:100}),!hp.key({...first,mediaUrl:ordinary.mediaUrl}),
        !hp.key(JSON.parse(JSON.stringify(first))),!hp.key({...full,mediaScope:'GAME'}),
        !hp.build(e,a,{...game,status:'In Progress'}),!runtimeMediaUsable(raw),!nativePlaybackUrl(first),
        !nativePlaybackUrl(full),!playbackExternalSourceUrl(first)];
    },{game,ordinary,date});
    assert(plan.every(Boolean),'catalog, score selection and identity checks: '+plan.join(','));
    assert(!requests.includes(mediaUrl),'never preload an unguarded program');
    assert(await page.evaluate(()=>SBB_HOSTED_PLAYER.play(testMedia.e,testMedia.a)));
    const playing=(from,to)=>page.waitForFunction(([from,to])=>{
      const v=nativeEl(activeSlot);
      return slotAssignment[activeSlot]?.hosted?.ready()&&!v.paused&&!v.muted&&v.currentTime>=from&&
        v.currentTime<to&&v.videoWidth>0&&v.style.visibility!=='hidden';
    },[from,to]);
    await playing(2.2,6);
    assert(requests.includes(mediaUrl)&&!requests.some(url=>url.includes(encodeURIComponent(mediaUrl))),
      'play the official source without sending the full movie into the game cache');
    assert(await page.evaluate(()=>nativeEl(activeSlot).src.endsWith('#t=2,6')));
    await page.evaluate(()=>document.getElementById('playBtn').click());
    assert(await page.evaluate(()=>nativeEl(activeSlot).paused&&manualPauseRequested));
    await page.evaluate(()=>document.getElementById('playBtn').click());
    await playing(2.25,6);
    await page.evaluate(()=>{nativeEl(activeSlot).currentTime=.5;});
    await playing(2.1,6);
    await page.evaluate(()=>{
      const v=nativeEl(activeSlot);
      window.chapterEnd={v,guard:slotAssignment[activeSlot].hosted};
      v.currentTime=5.7;
    });
    await page.waitForFunction(()=>chapterEnd.guard.closed());
    assert(await page.evaluate(()=>chapterEnd.v.paused&&chapterEnd.v.muted&&chapterEnd.v.currentTime<6.35));
    // Reassign the same decoder to another chapter of that source. A later
    // revocation must stop the program and only try an exact-game recap.
    await page.evaluate(async()=>{
      const {second,ordinary}=testMedia;
      userPlaybackSession=null;currentIndex=0;
      PROGRAM=[{...second,hostedFallbacks:[ordinary,{...ordinary,id:'correct',matchId:'456',eventId:'456',canonicalEventKey:'MLB:456'}]}];
      await tuneProgramIndexV5(0,{userInitiated:true,reason:'reviewed second game'});
    });
    await playing(7.1,10);
    assert(await page.evaluate(()=>nativeEl(activeSlot).src.endsWith('#t=7,10')));
    revoked=true;
    await page.evaluate(date=>SBB_HOSTED_CATALOG.list(date,'game','ALL',{refresh:true}),date);
    await page.waitForFunction(()=>clip(currentIndex)?.id==='correct'&&nativeEl(activeSlot).currentTime>.1);
    assert(await page.evaluate(()=>!nativeEl(activeSlot).src.includes('#t=')&&!slotAssignment[activeSlot].hosted));
    revoked=false;
    await page.evaluate(date=>SBB_HOSTED_CATALOG.list(date,'day','ALL',{refresh:true}),date);
    assert(await page.evaluate(()=>SBB_HOSTED_PLAYER.play(testMedia.e)));
    await playing(.1,2);
    assert(await page.evaluate(()=>clip(currentIndex)?.hostedEpisode&&!nativeEl(activeSlot).src.includes('#t=')));
    // Expiry while the viewer is paused must not start some other item.
    await page.evaluate(async date=>{
      await SBB_HOSTED_CATALOG.list(date,'game','ALL',{refresh:true});
      PROGRAM=[{...testMedia.first,hostedFallbacks:[testMedia.ordinary]}];
      currentIndex=0;await tuneProgramIndexV5(0,{userInitiated:true,reason:'paused expiry'});
    },date);
    await playing(2.1,6);
    await page.evaluate(()=>{
      document.getElementById('playBtn').click();
      window.pausedGuard=slotAssignment[activeSlot].hosted;
      const now=Date.now();Date.now=()=>now+3600001;
    });
    await page.waitForFunction(()=>pausedGuard.closed());
    assert(await page.evaluate(()=>manualPauseRequested&&nativeEl(activeSlot).muted&&nativeEl(activeSlot).paused&&
      !nativeEl(activeSlot).getAttribute('src')&&clip(currentIndex).id===testMedia.first.id));
    assert.deepEqual(errors,[]);
    console.log('PASS native FastCast, bounded clocks and seeks, revocation, same-game fallback, independent Silver episode');
  }catch(err){
    if(page)console.error(await page.evaluate(()=>{
      const v=nativeEl(activeSlot),c=slotAssignment[activeSlot];
      return {item:clip(currentIndex)?.id,src:v?.src,paused:v?.paused,time:v?.currentTime,muted:v?.muted,
        state:v?.readyState,visible:v?.style.visibility,manualPauseRequested,guard:c?.hosted?.ready(),closed:c?.hosted?.closed()};
    }).catch(()=>null));
    throw err;
  }finally{await browser?.close();fs.rmSync(temp,{recursive:true,force:true});}
})().catch(e=>{console.error(e);process.exitCode=1;});
