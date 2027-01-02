'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const src=fs.readFileSync(path.join(__dirname,'../app.js'),'utf8');
let now=10000, frame=0, calls=[], timers=[];
const ctx=vm.createContext({performance:{now:()=>now},console,aiRankInFlight:false,directorApplyPending:false,
  window:{SBB_PLAYBACK_SESSION:{snapshot:()=>({firstFrameAt:frame})}},
  setTimeout:(fn,ms)=>timers.push(()=>{now+=ms;fn();}),applyProgrammingRanks:async items=>calls.push(items)});
vm.runInContext(src.slice(src.indexOf('let pendingRanks='),src.indexOf('async function applyProgrammingRanks')),ctx);
const send=i=>ctx.requestAIProgrammingRanks([i]);
for(let i=1;i<=12;i++)send(i);
assert.equal(timers.length,1);
timers.shift()();assert.deepEqual(calls,[]);
frame=now;timers.shift()();assert.deepEqual(calls,[[12]]);
ctx.directorApplyPending=true;send(13);assert.equal(timers.length,0);
ctx.directorApplyPending=false;ctx.aiRankInFlight=true;send(14);timers.shift()();
send(15);ctx.aiRankInFlight=false;timers.shift()();assert.deepEqual(calls,[[12],[15]]);
frame=0;send(16);for(let i=0;i<25&&timers.length;i++)timers.shift()();
assert.equal(timers.length,0);assert.deepEqual(calls,[[12],[15],[16]]);assert.ok(now<25000);
console.log('PASS ranking waits for the first frame, coalesces burst refreshes and releases on deadline');
