'use strict';
const assert=require('node:assert/strict'),fs=require('fs'),vm=require('vm'),path=require('path');
const day='2026-12-31', game={league:'NBA',eventId:'abc',date:day,completed:true};
let now=Date.now(), requests=0, renders=0, approved=true, idle, load, interval;
const proof={verifiedPlayable:true,verifiedUntil:new Date(now+600000).toISOString()};
const chapter={...game,canonicalEventKey:'NBA:abc',startSeconds:0,endSeconds:23,narrationVerified:true,...proof};
const ep={youtubeId:'1234567890_',league:'NBA',period:'day',date:day,url:'https://invalid.example/'};
const ctx={URLSearchParams,Date:class extends Date {static now(){return now;}},
  document:{addEventListener(){},hidden:false},window:{addEventListener(type,fn){if(type==='load')load=fn;}},
  setInterval(fn,ms){idle=fn;interval=ms;},setTimeout(){},scoreBrowseDate:day,
  renderScoresFromMatchesCombined(){renders++;},
  async apiJsonTimed(url){
    requests++;
    assert.ok(url.startsWith('/api/hosted-roundups?'));
    return {ok:true,ready:true,episodes:[{...ep,chapters:[
      {...chapter,verifiedPlayable:approved},{...chapter,endSeconds:0},{...chapter,canonicalEventKey:'NFL:abc'}
    ]},{...ep,youtubeId:'invalid'},{...ep,youtubeId:'gameRecap01',standalone:true,chapters:[]}]};
  }};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../architecture/hosted-catalog.js'),'utf8'),ctx);
const catalog=ctx.window.SBB_HOSTED_CATALOG;
(async()=>{
  load();
  await Promise.all([catalog.warm(day),catalog.list(day,'game')]);
  assert.equal(requests,1);assert.equal(renders,1);
  const [e]=(await catalog.list(day,'game')).episodes;
  assert.equal(catalog.isProgram('gameRecap01'),false);
  assert.ok(Object.isFrozen(e.chapters));assert.equal(e.chapters.length,1);
  const [c]=e.chapters;
  assert.equal(c.url,'https://www.youtube.com/watch?v=1234567890_&t=0s');
  assert.ok(catalog.isApproved(e,c));assert.ok(!catalog.isApproved(e));
  assert.ok(!catalog.isApproved(e,{...c,startSeconds:1}));
  assert.equal(catalog.forGame(game).length,1);
  for(const invalid of [{date:'2026-12-30'},{eventId:'def'},{canonicalEventKey:'NBA:def'},
    {league:'NFL'},{completed:false},{state:{completed:false}},{status:'Delayed'},{status:'Postponed'}]){
    assert.equal(catalog.forGame({...game,...invalid}).length,0);
  }
  assert.ok(interval<120000);now+=interval;idle();await catalog.list(day,'game');
  assert.equal(requests,2);now+=16000;assert.ok(catalog.isApproved(e,c));
  approved=false;await catalog.list(day,'day','NBA');
  assert.ok(!catalog.isApproved(e,c));assert.equal(catalog.forGame(game).length,0);
  approved=true;await catalog.list(day,'game','ALL',{refresh:true});
  assert.ok(catalog.isApproved(e,c));now+=120001;assert.ok(!catalog.isApproved(e,c));
  now+=600000;await catalog.list(day,'game');assert.ok(!catalog.isApproved(e,c));
  await assert.rejects(catalog.list('','game'));await assert.rejects(catalog.list(day,'day','UNKNOWN'));
  console.log('PASS hosted cache, immutable identity, final status, renewal, revocation and expiry');
})().catch(e=>{console.error(e);process.exitCode=1;});
