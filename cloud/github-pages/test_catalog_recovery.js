'use strict';
// Offline transport checks. The elapsed clock includes browser queueing.
const assert=require('node:assert/strict'),vm=require('node:vm'),path=require('node:path'),fs=require('node:fs');
const root=path.resolve(process.argv[2]||path.join(__dirname,'../..'));
let now=0;
const calls=[],outcomes=[];
const ready={ok:true,ready:true,episodes:[]};
const env={URLSearchParams,Date:class extends Date{static now(){return now;}},
  document:{addEventListener(){}},addEventListener(){},
  apiJsonTimed:async(url,ms,{priority})=>{
    calls.push({url,ms,priority});
    const [cost,answer]=outcomes.shift();
    now+=Math.min(cost,ms);
    if(cost>ms)throw Error('timeout');
    if(answer instanceof Error)throw answer;
    return answer;
  },
  setTimeout:(cb,ms)=>{now+=ms;cb();}};
env.window=env;
vm.createContext(env);
vm.runInContext(fs.readFileSync(path.join(root,'architecture/hosted-catalog.js'),'utf8'),env);
const read=()=>env.SBB_HOSTED_CATALOG.list('','day','ALL',{refresh:true});
(async()=>{
  outcomes.push([13500,ready]);
  const [a,b]=await Promise.all([read(),read()]);
  assert(a.ready&&a===b);
  assert.equal(calls.length,1);
  assert.equal(calls[0].priority,'high');
  for(const problem of [new TypeError('lost connection'),Object.assign(Error(),{status:503}),{...ready,ready:false}]){
    outcomes.push([1500,problem],[14000,ready]);
    assert((await read()).ready);
    assert.equal(calls.at(-1).ms,calls.at(-2).ms-2200);
  }
  const count=calls.length;
  for(const status of [403,404,429]){
    outcomes.push([250,Object.assign(Error('refused'),{status})]);
    await assert.rejects(read(),/refused/);
  }
  outcomes.push([25000,ready]);
  await assert.rejects(read(),/timeout/);
  assert.equal(calls.length,count+4,'no retry on permanent errors, quota, or exhausted budget');
  outcomes.push([100,ready]);
  await env.SBB_HOSTED_CATALOG.warm('2027-01-01',false,true);
  assert.equal(calls.at(-1).priority,'low');
  console.log('PASS slow catalog, one bounded retry, cold catalog recovery, request sharing and priority');
})().catch(e=>{console.error(e);process.exitCode=1;});
