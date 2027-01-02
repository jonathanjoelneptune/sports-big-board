'use strict';
// A deterministic media clock deliberately ignores the browser's #t hint.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
let now=Date.now();
const ticks=new Set(),reviews=new Set(),date='2026-05-19',mediaId='d54a0001-fe62-42c5-b78d-de8410a0b8ce';
const shared={league:'MLB',provider:'MLB',channelId:'MLB',date,mediaId,verifiedPlayable:true,
  verifiedUntil:new Date(now+3600000).toISOString()};
const episode={...shared,period:'day',mediaUrl:'https://mlb-cuts-diamond.mlb.com/fixture.mp4',
  durationSeconds:88,url:'https://www.mlb.com/video/fixture'};
const chapter={...shared,startSeconds:10,endSeconds:27,eventId:'52',canonicalEventKey:'MLB:52',narrationVerified:true};
const source=episode.mediaUrl+'#t=10,27';
const env={Date:class extends Date{static now(){return now;}},
  setInterval(fn){ticks.add(fn);return fn;},clearInterval(fn){ticks.delete(fn);},
  SBB_HOSTED_CATALOG:{isApproved:(e,c)=>e===episode&&(!c||c===chapter),isFinal:()=>true,matches:()=>true,
    stillReviewed:()=>true,trackReview(){const review={revoked:()=>false,stop:()=>reviews.delete(review)};
      reviews.add(review);return review;}}};
env.window=env;
vm.runInNewContext(fs.readFileSync(path.resolve(__dirname,'../architecture/hosted-playback.js'),'utf8'),env);
const hp=env.SBB_HOSTED_PLAYER,item=hp.build(episode,chapter,{});
const tick=()=>[...ticks].forEach(fn=>fn());
function start(){
  const events=new Map(),state={current:true,failed:0,done:0};
  const video={currentTime:0,readyState:3,style:{},duration:88,paused:false,seeking:false,muted:false,
    currentSrc:source,getAttribute:()=>source,pause(){this.paused=true;},
    addEventListener:(t,fn)=>events.set(t,fn),removeEventListener:t=>events.delete(t)};
  const guard=hp.watchNative(item,video,source,()=>state.current,()=>state.done++,()=>state.failed++);
  assert(video.muted&&video.style.visibility==='hidden');
  assert.equal(guard.state('playing'),false);
  assert.equal(video.currentTime,10,'seek to the reviewed start when fragments are ignored');
  assert(guard.state('playing'));
  video.muted=false;
  return {video,state,guard,events};
}
function closed({video,state,guard,events},failed=0,done=0){
  tick();assert(guard.closed()&&video.paused&&video.muted);
  assert.equal(events.size,0);assert.equal(ticks.size,0);assert.equal(reviews.size,0);
  assert.equal(state.failed,failed);assert.equal(state.done,done);
}
assert.equal(hp.key({...item,mediaId:'different'}),'');
assert.equal(hp.key({...item,mediaUrl:'https://other.test/'}),'');
assert.equal(hp.key({...item,youtubeId:'official123'}),'');
assert.equal(hp.key({...item,hostedChapter:false,hostedEpisode:true}),'');
assert.throws(()=>hp.watchNative(item,{},source.split('#')[0]),/source mismatch/);
assert.throws(()=>hp.watchNative(item,{},source.replace('fixture','stale')),/source mismatch/);
const a=start();
a.video.currentTime=4;a.events.get('seeking')({type:'seeking'});
assert(a.video.muted&&a.video.style.visibility==='hidden');tick();
assert.equal(a.video.currentTime,10);assert(!a.video.muted);
a.video.currentTime=27;tick();a.guard.state('ended');closed(a,0,1);
const b=start();b.video.currentSrc='https://board.test/another';tick();closed(b,1);
const c=start();c.video.currentTime=16;c.guard.state('ended');closed(c,1);
const stale=start();stale.state.current=false;tick();closed(stale);
const stuck=start();
Object.defineProperty(stuck.video,'currentTime',{get:()=>0,set(){}});
tick();now+=3100;tick();closed(stuck,1);
const paused=start();paused.video.pause();now+=3600000;tick();closed(paused,1);
console.log('PASS native chapter identity, fragment validation, seek correction, source swap, expiry and teardown');
