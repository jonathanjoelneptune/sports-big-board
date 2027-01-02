const assert=require('node:assert/strict'), fs=require('node:fs'), path=require('node:path'),vm=require('node:vm');
let observe;
const node={},window={SBB_PLAYBACK_SESSION:{subscribe:fn=>observe=fn}};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../architecture/playback-metrics.js'),'utf8'),
  {window,document:{getElementById:()=>node},URL});
const {record,snapshot}=window.SBB_PLAYBACK_METRICS;
const s={sessionId:'a',selectedAt:900,transport:'DIRECT_VIDEO',sourceUrl:'https://espnmedia-cdn.akamaized.net/private?query=secret'};
observe(s);observe({...s,sessionId:'b'}); // superseded selections have no terminal outcome
Object.assign(s,{sessionId:'b',firstFrameAt:1200,firstFrameMs:300,state:'playing'});
observe(s);observe(s);
observe({...s,state:'buffering',stallCount:1});
observe({...s,state:'playing',stallCount:1});
observe({...s,state:'failed',stallCount:1});
observe({...s,state:'failed',stallCount:1});
observe({...s,sessionId:'c',firstFrameAt:0,state:'failed',lastError:'unavailable'});
let [m]=snapshot();
assert.equal(m.provider,'espn');assert.equal(m.successPct,50);assert.equal(m.attempts,2);
assert.equal(m.interrupted,1);assert.equal(m.recovered,1);assert.equal(m.stalled,1);
assert.equal(m.p95Ms,300);assert(!JSON.stringify(m).includes('secret'));
record('youtube','blocked',1,'preview');
record('youtube','started',390,'preview');
record('youtube','recovered',400,'preview');
assert.equal(snapshot()[1].successPct,50);
assert.match(node.textContent,/YouTube preview/);
record('spoof','started',10,'preview');
for(let i=0;i<140;i++) record('nhl','started',i);
assert.equal(snapshot().length,3);assert.equal(snapshot()[2].samples,128);assert.equal(snapshot()[2].p95Ms,133);
console.log('PASS provider latency, terminal outcomes, missed starts, stalls, recovery and retention');
