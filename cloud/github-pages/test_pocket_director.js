'use strict';
// node cloud/github-pages/test_pocket_director.js .pages-dist
// Exercise the shipped queue policy in isolation. The Board remains the
// reference for game stakes. Only the ranking service and clock are mocked.
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const repo=path.resolve(__dirname,'../..'),root=path.resolve(process.argv[2]||repo);
const source=fs.readFileSync(path.join(root,'ui/pocketreplay/tv-director.js'),'utf8');
const board=fs.readFileSync(path.join(repo,'app.js'),'utf8');
function stakes(text){
  const fn=text.match(/^function deterministicStakesScore\(item\)\{[\s\S]*?^\}/m);
  assert(fn,'Board stakes helper missing');
  return fn[0].replaceAll('\r','');
}
assert.equal(stakes(source),stakes(board),'TV must track changes to the Board stakes rules');
const boardStakes=vm.runInNewContext('('+stakes(board)+')');
let now=Date.parse('2027-01-02T21:00:00Z');
const day=(offset=0)=>new Date(now+offset*86400000).toISOString().slice(0,10);
const favorite=new Set(),calls=[];
let service;
const env={window:{},AbortSignal,day,Date:class extends Date{static now(){return now}},
  PocketLife:{favorite:g=>favorite.has(g.key)},
  setTimeout:fn=>setTimeout(fn,0),clearTimeout,
  fetch:(url,options)=>{
    calls.push({url,method:options.method,body:JSON.parse(options.body)});
    return service();
  }};
vm.runInNewContext(source,env,{filename:'tv-director.js'});
const {order,rank,rating,candidate,insert}=env.window.PocketDirector;
const game=(id,league='NBA',stage='')=>({id,key:league+':'+id,date:day(),status:'Final',quality:.8,
  league,away:'Visitors',home:'Hosts',match:{eventId:id,stage},x:'96',y:'120'});
for(const stage of ['Super Bowl','World Cup Final','World Series','Game 7','Semifinal','wild card',
  'must-win','no-hitter','Game 7 of NBA Finals','regular season']){
  const item=game('123','MLB',stage);
  assert.equal(candidate(item).importance,boardStakes({stage}),stage);
}
const trophy=game('1','NHL','Stanley Cup Final'),elimination=game('2','MLB','Game 7');
const routine=game('3'),close={...game('4'),x:'119'},favoriteTeam={...game('5','NFL'),status:'Final/OT',quality:1};
favorite.add(favoriteTeam.key);
const slate=Object.freeze([routine,close,favoriteTeam,elimination,trophy]);
assert.deepEqual(Array.from(order(slate),x=>x.id),['1','2','5','4','3']);
assert.equal(rating({...routine,date:day(-1)}).score,rating(routine).score-7.5);
assert.equal(rating({...routine,status:'Final/OT'}).score,rating(close).score);
assert.equal(rating({...routine,quality:1}).score,rating(routine).score+2);
const local=rating(favoriteTeam).score;
favorite.clear();
assert.equal(rating(favoriteTeam).score,local-15);
favorite.add(favoriteTeam.key);
const other={...game('6','WNBA'),quality:.6};
assert.equal(order([routine,other],'NBA')[0],other,'rotate leagues within three points');
assert.equal(order([routine,{...other,quality:.4}],'NBA')[0],routine,'protect a clear leader');
assert.equal(order([trophy,elimination],'NHL')[0],trophy,'rotation cannot override stakes');

const narrated={...routine,key:'NBA:9',tvProgram:{clip:{}}};
assert.equal(order([routine,narrated],'',{game:200,narrated:0})[0],narrated);
assert.equal(order([narrated,routine],'',{game:200,narrated:160})[0],routine);
assert.equal(order([narrated,trophy],'',{game:200,narrated:0})[0],trophy);

// Use elapsed seconds, not clip count. Neither budget can borrow from the
// other. When an entire clip would not fit, the next slot remains a game.
function mix(types){
  const air={game:0,top:0,news:0,last:''};
  const programs=types.map(tvKind=>({tvKind,seconds:60,date:day()}));
  for(let i=0;i<300;i++){
    const extra=insert(air,programs);
    if(extra)assert.equal(air.last,'game');
    const item=extra||{tvKind:'game',seconds:180};
    air[item.tvKind]+=item.seconds;
    air.last=item.tvKind;
    const elapsed=air.game+air.top+air.news;
    assert(air.top<=.15*elapsed&&air.news<=.05*elapsed&&air.game>=.8*elapsed);
  }
  const total=air.game+air.top+air.news;
  if(types.includes('top'))assert(air.top/total>.14);
  if(types.includes('news'))assert(air.news/total>.04);
  return air.game/total;
}
assert(mix(['top','news'])<.82);
assert(mix(['top'])>=.85);
assert(mix(['news'])>=.95);
assert.equal(mix([]),1);
const thin={game:180,top:0,news:0,last:'game'};
assert(!insert(thin,[{tvKind:'news',seconds:15},{tvKind:'top',seconds:32}]));
assert.equal(insert(thin,[{tvKind:'top',seconds:31}]).tvKind,'top');

(async()=>{
  let refreshes=0,release;
  const signal=new AbortController().signal,changed=()=>{refreshes++};
  const response=(data,pending=false)=>({ok:true,json:async()=>({ok:true,pending,data})});
  const a=game('10'),b=game('11'),unknown=game('12');
  const original=rating(a).score;
  const stale=[a,b,...slate];
  service=()=>new Promise(resolve=>{release=resolve});
  const delayed=rank(stale,signal,changed);
  assert.equal(order([a,b])[0],a,'local fallback is immediate');
  const request=calls[0];
  assert.equal(request.method,'POST');
  assert.equal(request.url,'/api/editorial/program-rank');
  assert.equal(request.body.mode,'score-ribbon');
  assert.equal(request.body.localDate,day());
  assert.deepEqual(request.body.favoriteTeams,[]);
  assert.equal(request.body.candidates[0].id,candidate(trophy).id);
  assert(!JSON.stringify(request.body.candidates).includes('favorite'));
  release(response([{id:'score:NBA:11',score:85},{id:'score:NBA:10',score:120},
    {id:'score:NBA:10',score:-1},{id:'score:NBA:10',score:'95'},{id:'score:NBA:12',score:99},
    {id:'score:MLB:10',score:88},{id:'NBA:10',score:88},null]));
  await delayed;
  assert(refreshes>0);
  assert.equal(order([a,b])[0],b,'a later valid Board score updates future ordering');
  assert.equal(rating(a).score,original);
  assert.equal(rating(unknown).score,original);
  assert.equal(order([...stale])[0],trophy);
  await rank([b],signal,changed);
  assert.equal(calls.length,1,'reuse valid rankings');
  now+=601000;
  assert.equal(rating(b).score,original,'expired scores revert to local stakes');
  let attempts=0;
  service=()=>++attempts===1?response([],true):response([{id:candidate(a).id,score:100}]);
  await rank([a,b],signal,changed);
  assert.equal(attempts,2,'bounded retry for a pending Board result');
  assert(rating(a).score>rating(b).score);
  const owner=new AbortController();
  service=()=>new Promise(resolve=>{release=resolve});
  const staleRequest=rank([b],owner.signal,changed);
  owner.abort();
  release(response([{id:candidate(b).id,score:100}]));
  await staleRequest;
  assert.equal(rating(b).score,original,'cancelled queue cannot seed a late rank');
  service=()=>{throw Error('fixture unavailable')};
  await rank([...Array.from({length:46},(_,i)=>game(String(100+i))),trophy],signal,changed);
  assert.equal(calls.at(-1).body.candidates.length,40);
  assert.equal(calls.at(-1).body.candidates[0].id,candidate(trophy).id);
  assert.equal(order([routine,trophy])[0],trophy);
  console.log('PASS Board stakes parity, ranking service, favorites, near ties and 80/15/5 airtime');
})().catch(error=>{console.error(error);process.exitCode=1});
