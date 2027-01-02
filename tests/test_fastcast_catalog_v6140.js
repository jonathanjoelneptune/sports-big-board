'use strict';
const assert=require('node:assert/strict'),fs=require('fs'),vm=require('vm'),path=require('path');
const date='2026-05-19', id='aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa',base='https://mlb-cuts-diamond.mlb.com/FORGE/';
const mediaUrl=base+'2026/2026-05/19/00000000-00000000-00000000-csvm-diamondgcp-asset_1280x720_59_4000K.mp4';
const url='https://www.mlb.com/video/fastcast-tuesday-s-best-in-15-minutes-x5737';
const common={date,provider:'MLB',mediaId:id,channelId:'MLB',league:'MLB',destination:'MLB',url};
let now=Date.now();
const until=new Date(now+600000).toISOString();
const chapter={...common,eventId:'123',canonicalEventKey:'MLB:123',startSeconds:101,endSeconds:137,
  hostedChapter:true,reviewUntil:until,verifiedPlayable:false};
const episode={...common,source:'MLB.com',program:'MLB FastCast',period:'day',durationSeconds:897,
  mediaUrl,standalone:false,silver:true,chapters:[chapter],verifiedPlayable:true,verifiedUntil:until};
let rows=[];
const ctx={URLSearchParams,Date:class extends Date{static now(){return now;}},window:{addEventListener(){}},
  document:{addEventListener(){}},apiJsonTimed:async()=>({ok:true,ready:true,episodes:rows})};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../architecture/hosted-catalog.js'),'utf8'),ctx);
const api=ctx.window.SBB_HOSTED_CATALOG;
const load=async(next,day=date)=>{rows=next;return (await api.list(day,'day','ALL',{refresh:true})).episodes;};
(async()=>{
  for(const patch of [{mediaUrl:mediaUrl.replace('.mlb.com','.fake')},{mediaUrl:mediaUrl+'?foo=bar'},
     {channelId:'other'},{youtubeId:'0123456789a'},{date:'2026-05-20'},{standalone:true},{mediaId:'other'}]){
    assert.equal((await load([{...episode,...patch}])).length,0);
  }
  const seek={...episode,verifiedPlayable:false,rangeVerified:true,playback:{status:'eligible',
    reason:'publisher_range_verified',checkedAt:new Date(now-1000).toISOString(),expiresAt:until}};
  const [silver]=await load([seek]);
  assert.ok(api.isApproved(silver));assert.equal(silver.chapters[0].verifiedPlayable,false);
  for(const change of [{status:'revoked'},{expiresAt:new Date(now-1000).toISOString()},{checkedAt:until}]){
    const [denied]=await load([{...seek,playback:{...seek.playback,...change}}]);
    assert.equal(api.isApproved(denied),false);
  }
  const [e]=await load([{...episode,chapters:[chapter,{...chapter,startSeconds:-1},{...chapter,date:'2026-05-18'},
    {...chapter,mediaId:'other'},{...chapter,channelId:'other'},{...chapter,provider:undefined}]}]);
  assert.equal(e.chapters.length,1);
  const c=e.chapters[0];
  assert.ok(api.isApproved(e));assert.ok(!api.isApproved(e,c));
  assert.equal(c.youtubeId,undefined);
  const via='/api/media?url='+encodeURIComponent(mediaUrl+'#t=101,137')+'&eventId=123';
  for(const item of [{mediaId:id},{id},{mediaUrl},{mediaUrl:via},{url:via},{sourceUrl:mediaUrl+'?cache=0'},
      {mediaUrl:'https://board.example'+via}]){
    assert.ok(api.unboundedGame(item));assert.ok(api.isWholeProgram(item));
  }
  assert.equal(api.unboundedGame({...c,hostedChapter:true}),false);
  assert.equal(api.unboundedGame({mediaUrl:mediaUrl.replace('00000000','00000001')}),false);
  for(const changed of [{durationSeconds:898},{mediaUrl:mediaUrl.replace('00000000','00000001')},
    {chapters:[{...chapter,reviewUntil:undefined}]},{chapters:[{...chapter,endSeconds:140}]},null]){
    await load([episode]);
    const preview=api.trackPreview(e,c);
    assert.ok(!preview.revoked());
    await load([],'2026-05-20');assert.ok(!preview.revoked());
    await load(changed?[{...episode,...changed}]:[]);assert.ok(preview.revoked());
    await load([episode]);assert.ok(preview.revoked());preview.stop();
  }
  const [reviewed]=await load([{...episode,chapters:[{...chapter,verifiedPlayable:true,
    narrationVerified:true,verifiedUntil:until}]}]);
  assert.ok(api.isApproved(reviewed,reviewed.chapters[0]));
  const watcher=api.trackPreview(reviewed,reviewed.chapters[0]);
  now+=600001;assert.ok(watcher.revoked());watcher.stop();
  console.log('PASS FastCast issuer, bounds, revocation, media isolation and expiry');
})().catch(e=>{console.error(e);process.exitCode=1;});
