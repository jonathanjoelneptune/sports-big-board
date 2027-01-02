'use strict';
// node cloud/github-pages/test_pocket_espn.js .pages-dist
// Exercise the shipped adapter with a fixed clock, synthetic metadata and no network.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const root=path.resolve(process.argv[2]||'.pages-dist');
const source=fs.readFileSync(path.join(root,'ui/pocketreplay/espn.js'),'utf8');
const now=Date.parse('2027-01-01T20:00:00Z'),day=86400000;
const iso=offset=>new Date(now+offset).toISOString();
const cdn='https://espnmedia-cdn.akamaized.net/espn/media/16x9/2027/0101/';
const video=(id=12345678)=>({
  id,headline:'Fixture studio analysis',duration:77,source:'espn',originalPublishDate:iso(-3600000),
  premium:false,syndicatable:true,deviceRestrictions:{type:'whitelist',devices:['desktop','handset']},
  timeRestrictions:{embargoDate:iso(-3600000),expirationDate:iso(day)},
  categories:[{type:'league',description:'NFL'},{type:'series',description:'First Take'}],
  links:{source:{href:cdn+id+'.mp4'}}
});
const sports=['football/nfl','basketball/nba','baseball/mlb','football/college-football'];
const urls=sports.map(l=>'https://now.core.api.espn.com/v1/sports/'+l+'/news?limit=50');
const calls=[];
let outage=false,rotation=false;
async function fetch(input,options){
  const url=String(input);
  calls.push(url);
  if(!urls.includes(url)||options.credentials!=='omit'||options.redirect!=='error')
    throw Error('Unexpected feed URL or request policy');
  if(outage&&url===urls[1])return Response.json({}, {status:503});
  const v=video();
  if(rotation)v.links.source.href=cdn+'updated.mp4';
  // Duplicate appearances in one feed and across sports must be collapsed.
  const rows=[v,video(),{...video(23456789),premium:true}];
  if(url===urls[1])rows.push(video(34567890));
  return Response.json({headlines:[{video:rows},{video:[v]},{}]});
}
const env={URL,URLSearchParams,AbortController,AbortSignal,DOMException,setTimeout,clearTimeout,fetch,
  Date:class extends Date{static now(){return now}}};
env.window=env;
vm.runInNewContext(source,env,{filename:'ui/pocketreplay/espn.js'});
const {match,list}=env.PocketESPN;
assert.equal(calls.length,0,'initialization must not request video feeds');
const v=video(),item=match(v,now);
assert(item,'an eligible desktop series segment should be listed');
assert.deepEqual([item.espnId,item.source,item.url,item.seconds,item.kind],
  [v.id,'First Take',v.links.source.href,77,'espn']);
assert(item.clipId);
assert.equal(match({...v,duration:15,originalPublishDate:iso(-45*day)},now).seconds,15);
assert.equal(match({...v,links:{source:{href:cdn+'rotated.mp4'}}},now).clipId,item.clipId);
assert.notEqual(match(video(34567890),now).clipId,item.clipId);
for(const change of [
  {id:0},{id:-2},{id:3.5},{id:'invalid'},{headline:''},{source:'other'},
  {syndicatable:false},{syndicatable:undefined},{premium:true},{premium:undefined},
  {revoked:true},{disabled:true},{externalOnly:true},{embedBlocked:true},
  {deviceRestrictions:null},{deviceRestrictions:{type:'blacklist',devices:['desktop']}},
  {deviceRestrictions:{type:'whitelist',devices:['handset']}},
  {geoRestrictions:{type:'whitelist',countries:['US']}},
  {categories:[]},{categories:[{type:'event',description:'First Take'}]},
  {categories:[{type:'series',description:'Unknown studio'}]},
  {duration:14},{duration:NaN},{originalPublishDate:iso(-46*day)},{originalPublishDate:'invalid'},
  {originalPublishDate:iso(day)},
  {timeRestrictions:null},{timeRestrictions:{embargoDate:iso(day),expirationDate:iso(2*day)}},
  {timeRestrictions:{embargoDate:iso(-day),expirationDate:iso(0)}},
  {timeRestrictions:{embargoDate:'bad',expirationDate:iso(day)}},
  {timeRestrictions:{embargoDate:iso(-day),expirationDate:'bad'}},{links:{}}
])assert.equal(match({...video(),...change},now),null,'unexpected eligibility: '+JSON.stringify(change));
for(const href of [
  'http://espnmedia-cdn.akamaized.net/espn/media/test.mp4',
  'https://espnmedia-cdn.akamaized.net.example.org/espn/media/test.mp4',
  'https://user@espnmedia-cdn.akamaized.net/espn/media/test.mp4',
  'https://espnmedia-cdn.akamaized.net/other/test.mp4',cdn+'test.m3u8',cdn+'test.mp4.html'
])assert.equal(match({...v,links:{source:{href}}},now),null,'unexpected URL: '+href);

(async()=>{
  const signal=new AbortController().signal;
  const full=await list(signal);
  assert.equal(full.partial,false);
  assert.deepEqual(Array.from(full.items,x=>x.espnId).sort(),[12345678,34567890]);
  assert.deepEqual(calls.slice().sort(),urls.slice().sort(),'only the four expected metadata requests');
  await list(signal);
  assert.equal(calls.length,4,'a second open should reuse the fresh feed');
  await assert.rejects(list(AbortSignal.abort()),{name:'AbortError'});
  outage=rotation=true;
  const partial=await list(signal,true);
  assert.equal(partial.partial,true,'a failed feed should be reported');
  assert.equal(partial.items.length,1);
  assert(partial.items.some(x=>x.espnId===v.id&&x.clipId===item.clipId&&x.url===cdn+'updated.mp4'));
  assert.equal(calls.length,8,'explicit refresh should repeat the lookups');
  assert(calls.every(x=>urls.includes(x)),'no third-party or media requests during discovery');
  console.log('PASS ESPN studio eligibility, URL validation, timing, deduplication, caching and partial outage');
})().catch(error=>{console.error(error);process.exitCode=1});
