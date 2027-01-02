'use strict';
// SBB_CHROME=/path/to/chromium node cloud/github-pages/test_pocket_transport.js .pages-dist
// Offline playback. Real browser, adapters, chapter bounds and direct decoder.
// Drive only the YouTube provider clock and simulate a broken direct URL.
const assert=require('node:assert/strict');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const {execFileSync}=require('node:child_process');
const {chromium}=require('playwright');
const root=path.resolve(process.argv[2]||'.pages-dist');
const base='https://board.test/sports-big-board/';
const headers={'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'*'};
const studio='https://espnmedia-cdn.akamaized.net/espn/media/example.mp4';
const stamp=new Date(Date.now()-60000).toISOString();
const segment={source:'espn',id:3456789,duration:32,headline:'Transport test',originalPublishDate:stamp,
  premium:false,syndicatable:true,deviceRestrictions:{type:'whitelist',devices:['desktop']},
  timeRestrictions:{embargoDate:stamp,expirationDate:new Date(Date.now()+3600000).toISOString()},
  categories:[{type:'series',description:'NBA Today'}],links:{source:{href:studio}}};

function media(){
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'pocket-'));
  try{
    const file=path.join(dir,'sample.webm');
    execFileSync('ffmpeg',['-loglevel','error','-f','lavfi','-i','color=c=blue:s=320x180:r=12',
      '-t','32','-an','-c:v','libvpx','-deadline','realtime',file]);
    return fs.readFileSync(file);
  }finally{fs.rmSync(dir,{recursive:true,force:true})}
}
function setup(){
  const now=Date.now;
  let shift=0;
  Date.now=()=>now()+shift;
  window.players=[];
  window.YT={Player:class{
    constructor(frame,{events}){
      this.events=events;
      players.push(this);
      queueMicrotask(()=>events.onReady({target:this}));
    }
    change(data){this.state=data;this.events.onStateChange({data})}
    loadVideoById(request){this.request=request;this.time=request.startSeconds;this.playVideo()}
    playVideo(){this.change(1)}
    pauseVideo(){this.change(2)}
    sample(time,seconds=0){shift+=1000*seconds;this.time=time;this.change(this.state)}
    getPlayerState(){return this.state}
    getCurrentTime(){return this.time}
    getDuration(){return 150}
    getVideoLoadedFraction(){return .8}
    seekTo(t){this.time=t}
    setVolume(v){this.volume=v}
    getVolume(){return this.volume}
    mute(){this.muted=true}
    unMute(){this.muted=false}
    isMuted(){return this.muted}
    destroy(){this.closed=true}
  }};
  window.entry=id=>({id,clip:{startSeconds:30,endSeconds:90},title:'Show '+id,kind:'commentary',
    date:day(),league:'NBA',source:'Fixture',seconds:60,physical:id,clipId:'show:'+id+'@30-90',
    until:Date.now()+3600000,refreshAt:Date.now()+3600000});
  window.feed=['fixture0001','fixture0002','fixture0003'].map(entry);
  window.reports=[];
  window.PocketLife={...window.PocketLife,
    showEnded(item){reports.push(['ended',item.id])},
    showFailed(item,game,code){reports.push(['failed',item.id,code])},
    change(){},rank:slate=>slate,gameTools(){},hidePanes(){}};
  window.freeze=()=>{
    const current=players.at(-1);
    for(let i=0;i<6;i++)current.sample(current.time,3);
  };
}
(async()=>{
  const clip=media(),browser=await chromium.launch({executablePath:process.env.SBB_CHROME||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1280,height:720}});
    page.setDefaultTimeout(6500);
    const errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    let direct=0,feedReads=0;
    await page.route('**/*',route=>{
      const url=new URL(route.request().url()),date=url.searchParams.get('date');
      const json=data=>route.fulfill({headers,json:data});
      if(url.href.startsWith(base)){
        const file=path.resolve(root,url.pathname.slice('/sports-big-board/'.length));
        if(file.startsWith(root+path.sep)&&fs.existsSync(file))return route.fulfill({path:file});
      }
      if(url.hostname==='www.youtube.com'&&url.pathname.startsWith('/embed/'))
        return route.fulfill({contentType:'text/html',body:'<body>Player</body>'});
      if(url.pathname==='/api/ribbon-snapshot'){
        const key='NBA:7';
        return json({ok:true,date,scoreRowsByLeague:{NBA:[{eventId:'7',state:{status:'post',completed:true},
          awayTeam:'Denver Nuggets',homeTeam:'Minnesota Timberwolves'}]},
          eventPlans:{[key]:{date,league:'NBA',canonicalEventKey:key,databaseAuthority:true,catalogPlayableCount:1,
            catalogTier:'GREEN',primary:{verifiedPlayable:true,mediaScope:'GAME',canonicalEventKey:key,
              scoreEventId:'7',mediaUrl:'https://video.test/7.webm',durationSeconds:32}}}});
      }
      if(url.pathname==='/api/hosted-roundups')return json({ok:true,ready:true,episodes:[]});
      if(url.hostname==='now.core.api.espn.com'){
        feedReads++;
        return json({headlines:[{video:[segment]}]});
      }
      if(url.href===studio&&++direct===1)return route.abort();
      if(url.href===studio||url.hostname==='video.test'){
        const range=/^bytes=(\d+)-/.exec(route.request().headers().range||'');
        if(!range)return route.fulfill({headers,contentType:'video/webm',body:clip});
        const from=Number(range[1]);
        return route.fulfill({status:206,headers:{...headers,'Accept-Ranges':'bytes',
          'Content-Range':'bytes '+from+'-'+(clip.length-1)+'/'+clip.length},
          contentType:'video/webm',body:clip.subarray(from)});
      }
      return route.abort();
    });
    await page.goto(base+'ui/pocketreplay/index.html');
    await page.waitForFunction(()=>!v.paused&&v.currentTime>.1);
    await page.evaluate(setup);
    const playing=id=>page.waitForFunction(id=>players.at(-1)?.request?.videoId===id&&
      PocketStage.state==='playing'&&!players.at(-1).closed,id);
    await page.evaluate(()=>PocketStage.start(feed,0,false,'embed',null,12));
    await playing('fixture0001');
    assert.deepEqual(await page.evaluate(()=>{
      const next=PocketStage.nextItem.id;
      PocketStage.skipNext();
      return [players[0].request,next,PocketStage.nextItem.id,watched(feed[1]),feed.length];
    }),[{videoId:'fixture0001',startSeconds:42,endSeconds:90},'fixture0002','fixture0003',false,3]);
    await page.evaluate(()=>{
      const p=players[0];
      p.sample(42.5);
      p.pauseVideo();
      freeze();
      p.playVideo();
      p.sample(43,40); // sleeping PC
      p.sample(43.5);
    });
    assert(await page.evaluate(()=>players.length===1&&PocketStage.confirmed&&PocketStage.time===13.5));
    await page.evaluate(()=>freeze());
    await playing('fixture0001');
    assert.deepEqual(await page.evaluate(()=>[players.length,players[0].closed,players[1].request.startSeconds,
      players[1].request.endSeconds,watched(feed[0])]),[2,true,43.5,90,false]);
    await page.evaluate(()=>{
      players[0].events.onError({data:150}); // late callback from the discarded player
      players[1].sample(44);
      players[1].sample(90);
    });
    await playing('fixture0003');
    assert.deepEqual(await page.evaluate(()=>[watched(feed[0]),watched(feed[1]),reports]),[true,false,[['ended','fixture0001']]]);
    await page.evaluate(()=>freeze());
    await playing('fixture0003');
    await page.evaluate(()=>freeze());
    assert.deepEqual(await page.evaluate(()=>[players.length,PocketStage.state,watched(feed[2]),reports.at(-1)]),
      [4,'unavailable',false,['failed','fixture0003','stalled']]);

    await page.evaluate(()=>{
      const item=entry('fixture0004');
      item.gold=true;
      item.clip.canonicalEventKey=games[pos].key;
      PocketStage.startGame(games[pos],item,8);
    });
    await playing('fixture0004');
    await page.evaluate(()=>drawer(true));
    await page.waitForFunction(()=>queue.open);
    assert(await page.evaluate(()=>PocketStage.state==='playing'&&PocketStage.game===games[pos]));
    await page.evaluate(()=>drawer(false));
    await page.evaluate(()=>{players.at(-1).sample(39);players.at(-1).events.onError({data:150})});
    await page.waitForFunction(()=>!PocketStage.active&&!v.paused&&v.currentSrc===games[pos].url);
    assert(await page.evaluate(()=>players.length===5&&games[pos].key==='NBA:7'&&!watched(games[pos])));
    await page.evaluate(data=>PocketStage.start([PocketESPN.match(data)],0,false,'embed',null,7),segment);
    await page.waitForFunction(()=>PocketStage.confirmed&&PocketStage.video?.currentTime>=7,null,{timeout:4000});
    assert(feedReads>0&&direct>=2,'retry must refresh the ESPN listing');
    assert(await page.evaluate(()=>PocketStage.item.espnId===3456789&&PocketStage.time<11));
    assert.deepEqual(errors,[]);
    console.log('PASS PocketReplay show resume, skip, bounded retry, pause, wake, stale callbacks, same-game fallback and direct recovery');
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
