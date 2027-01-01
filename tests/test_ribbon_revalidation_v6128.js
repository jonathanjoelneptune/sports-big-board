'use strict';
/* Reproduce the slow-response, stale-tab and rapid date-navigation paths in
   the real broker, Day State, transition coordinator and ribbon modules. */
const assert=require('node:assert/strict');
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const today='2026-12-31',yesterday='2026-12-30';
const turn=()=>new Promise(resolve=>setImmediate(resolve));
const snapshot=(date,points,seconds=0)=>({
  date,generatedAt:Date.now()/1000+seconds,ribbonRevision:date+':'+points,
  ok:true,scoreInventoryComplete:false,summary:{games:1,live:1},
  scoreRowsByLeague:{NBA:[{id:'1234',score:points}]},eventPlans:{}
});
function tabStore(){
  const data=Object.create(null);
  return Object.assign(data,{
    getItem(k){return this[k]||null;},setItem(k,v){this[k]=v;},removeItem(k){delete this[k];}
  });
}
function page(storage){
  const calls=[],applied=[],timers=[],ready=[];
  const ctx=vm.createContext({
    AbortController,DOMException,CustomEvent:class{},Request,Response,Headers,URL,Date,console,performance,
    setTimeout(fn,ms){timers.push({fn,ms});return timers.length;},clearTimeout(){},
    setInterval(){},clearInterval(){},sessionStorage:storage,navigator:{},
    document:{title:'Board',readyState:'loading',hidden:false,getElementById:()=>null,querySelector:()=>null,
      addEventListener(type,fn){if(type==='DOMContentLoaded')ready.push(fn);},
      createElement(){return {};},head:{appendChild(){}}},
    location:new URL('https://board.example/index.html'),
    dispatchEvent(){},addEventListener(){},localDateISO:()=>today,scoreBrowseDate:today,
    setScoreBrowseDate(d){ctx.scoreBrowseDate=d;},
    storeScoreDateLeague(league,date,games){applied.push([date,games[0]?.score]);},
    fetch(input,init){
      const url=new URL(input,'https://board.example');
      return new Promise((resolve,reject)=>{
        calls.push({url,init,send:(body,status=200)=>resolve(new Response(JSON.stringify(body),{status}))});
        init.signal?.addEventListener('abort',()=>reject(new DOMException('Cancelled','AbortError')));
      });
    }
  });
  ctx.window=ctx;
  for(const script of ['request-broker','day-state','date-transition-coordinator','virtual-ribbon-v520']){
    const file=path.join(__dirname,'../architecture',script+'.js');
    vm.runInContext(fs.readFileSync(file,'utf8'),ctx,{filename:file});
  }
  for(const fn of ready)fn();
  return {ctx,calls,applied,timers,transition:ctx.SBB_DATE_TRANSITIONS.snapshot().currentPromise};
}
const deadline=setTimeout(()=>{throw new Error('Ribbon transition did not settle');},5000);
(async()=>{
  const store=tabStore();
  const cold=page(store);await turn();
  assert.equal(cold.calls.length,1);
  assert.equal(cold.calls[0].url.pathname,'/api/ribbon-snapshot');
  assert.equal(cold.calls[0].init.priority,'high');
  assert(!cold.timers.some(t=>t.ms===900||t.ms===1100),'no legacy early abort');
  const shared=cold.ctx.SBB_VIRTUAL_RIBBON.fetchSnapshot(today,{apply:false});
  assert.equal(cold.calls.length,1);
  cold.calls[0].send(snapshot(today,19,-4));
  await Promise.all([shared,cold.transition]);
  assert.deepEqual(cold.applied,[[today,19]]);
  const warm=page(store);await warm.transition;
  assert.deepEqual(warm.applied,[[today,19]],'first paint does not wait for revalidation');
  assert.equal(warm.calls.length,1);
  assert.equal(warm.calls[0].init.priority,'low');
  const joining=warm.ctx.SBB_VIRTUAL_RIBBON.fetchSnapshot(today,{apply:false});
  warm.calls[0].send(snapshot(today,25,-2));await joining;await turn();
  assert.deepEqual(warm.applied,[[today,19],[today,25]],'arrival advances score exactly once');
  const cached=warm.ctx.SBB_VIRTUAL_RIBBON.fetchSnapshot(today);
  warm.calls.at(-1).send(snapshot(today,11,-15));await cached;
  assert.equal(warm.applied.length,2,'older snapshot rejected');
  const pending=warm.ctx.SBB_VIRTUAL_RIBBON.fetchSnapshot(today);
  warm.calls.at(-1).send({pending:true},202);await pending;
  assert.equal(warm.ctx.SBB_VIRTUAL_RIBBON.peekSnapshot(today).scoreRowsByLeague.NBA[0].score,25);
  const wrong=warm.ctx.SBB_VIRTUAL_RIBBON.fetchSnapshot(today);
  warm.calls.at(-1).send(snapshot(yesterday,80));await wrong;
  assert.equal(warm.applied.length,2,'wrong day rejected');
  const abandoned=warm.ctx.setScoreBrowseDate(yesterday);await turn();
  const old=warm.calls.at(-1);
  const back=warm.ctx.setScoreBrowseDate(today);await back;await abandoned;
  assert(old.init.signal.aborted,'obsolete transport cancelled');
  assert(!warm.applied.some(([d])=>d===yesterday));
  assert.equal(warm.ctx.scoreBrowseDate,today);
  const game=warm.ctx.fetch('/api/events/NBA/1234/game-center?date='+today);
  const active=warm.calls.at(-1);
  assert.equal(active.url.pathname,'/api/events/NBA/1234/game-center');
  assert.equal(active.init.priority,'high');
  active.send({ok:true});await game;
  const video=warm.ctx.fetch('/api/media',{headers:{Range:'bytes=0-7'}});
  assert.equal(warm.calls.at(-1).init.priority,'high');
  warm.calls.at(-1).send({ok:true});await video;
  const key=Object.keys(store).find(k=>k.endsWith(today));
  store[key]=JSON.stringify({...snapshot(today,1,-300),__sbbBrowserCachedAt:Date.now()});
  const expired=page(store);await turn();
  assert.deepEqual(expired.applied,[],'a new cache write cannot make stale scores fresh');
  expired.calls[0].send({pending:true},202);await turn();
  assert.equal(expired.calls.length,2);assert.equal(expired.calls[1].url.pathname,'/api/day-state');
  expired.calls[1].send(snapshot(today,34));await expired.transition;
  assert.deepEqual(expired.applied,[[today,34]],'bounded fallback handles a cold snapshot');
  const disabled=page({getItem(){throw new Error('blocked');},setItem(){throw new Error('blocked');}});
  await turn();disabled.calls[0].send(snapshot(today,11));await disabled.transition;
  assert.deepEqual(disabled.applied,[[today,11]]);
  console.log('PASS prepared ribbon coalescing, reload, background update, date supersession, playback priority and recovery');
})().catch(err=>{console.error(err);process.exitCode=1;}).finally(()=>clearTimeout(deadline));
