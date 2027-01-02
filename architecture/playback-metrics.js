// Per-tab decisions and latency. No URLs, clip IDs or viewer data are kept.
(() => {
  'use strict';
  if (window.SBB_PLAYBACK_METRICS) return;
  const buckets=new Map();
  let current=null;
  const labels={youtube:'YouTube',espn:'ESPN',mlb:'MLB',nhl:'NHL',nfl:'NFL',direct:'Direct'};
  function provider(s){
    if (/youtube/i.test(s.transport||'')) return 'youtube';
    if (!/direct|native|mp4|html5|video/i.test(s.transport||'')) return '';
    let host='';
    try {host=new URL(s.sourceUrl).hostname.toLowerCase();} catch {}
    for (const id of ['espn','mlb','nhl','nfl']) {
      if ((host+'.').includes(id+'.')||host.startsWith(id+'media-')||
          String(s.provider||'').toLowerCase().startsWith(id)) return id;
    }
    return 'direct';
  }
  function snapshot(){
    return [...buckets.values()].map(b=>{
      const {times,...counters}=b;
      const sorted=times.slice().sort((a,b)=>a-b);
      const pct=p=>sorted.length?sorted[Math.ceil(p*sorted.length)-1]:null;
      // A failed or blocked start is a miss. A post-start failure counts once
      // as an interruption, not a second startup attempt.
      const attempts=b.started+b.failed+b.blocked;
      return {...counters,attempts,successPct:attempts?Math.round(1000*b.started/attempts)/10:null,
        p50Ms:pct(.5),p95Ms:pct(.95),samples:times.length};
    });
  }
  function render(){
    const node=document.getElementById('diagProviderResults');
    if (!node) return;
    node.textContent=snapshot().map(r=>{
      const rate=r.attempts?r.started+'/'+r.attempts+' started ('+r.successPct+'%)':'No completed starts';
      const speed=r.samples?' · median '+r.p50Ms+' ms · P95 '+r.p95Ms+' ms':'';
      return labels[r.provider]+' '+r.context+' · '+rate+speed+' · '+r.stalled+' stalls · '+
        r.recovered+' recoveries · '+r.blocked+' blocked · '+r.interrupted+' interruptions';
    }).join('  /  ');
  }
  function record(provider,result,ms,context='board'){
    if (!Object.prototype.hasOwnProperty.call(labels,provider)||
        !['board','preview','hosted'].includes(context)||
        !['started','blocked','failed','stalled','recovered','interrupted'].includes(result))return;
    const k=provider+'/'+context;
    if(!buckets.has(k))buckets.set(k,{provider,context,times:[],started:0,blocked:0,
      failed:0,stalled:0,recovered:0,interrupted:0});
    const b=buckets.get(k);
    b[result]++;
    if(result==='started'&&Number.isFinite(ms)&&ms>=0){
      b.times.push(Math.round(ms));
      if(b.times.length>128)b.times.shift();
    }
    render();
  }
  function observe(s){
    if(!s?.sessionId||!s.selectedAt)return;
    if(!current||current.id!==s.sessionId){
      current={id:s.sessionId,started:false,failed:false,stalls:0,pending:false};
    }
    const name=provider(s);
    if(!name)return;
    if(s.firstFrameAt&&!current.started&&!current.failed){
      current.started=true;
      record(name,'started',s.firstFrameMs);
    }
    if(s.state==='failed'&&!current.failed){
      current.failed=true;
      record(name,current.started?'interrupted':/blocked|notallowed|embed denied/i.test(s.lastError)?'blocked':'failed');
    }
    if(current.started&&s.stallCount>current.stalls){
      current.stalls=s.stallCount;
      current.pending=true;
      record(name,'stalled');
    }
    if(current.pending&&s.state==='playing'&&!current.failed){
      current.pending=false;
      record(name,'recovered');
    }
  }
  window.SBB_PLAYBACK_METRICS=Object.freeze({record,snapshot});
  window.SBB_PLAYBACK_SESSION?.subscribe(observe);
})();
