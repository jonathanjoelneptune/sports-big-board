'use strict';
// A game gets one place on the channel. Keep cut choice independent of its
// importance so an event with many short clips cannot crowd out the others.
(() => {
  const directId=(g,url)=>{
    const u=new URL(url);
    return g.key+'|'+u.origin+u.pathname;
  };
  const tierName={GOLD:'Commentary',GREEN:'Recap',PURPLE:'Extended',EXTENDED:'Extended',BLUE:'Highlights'};
  function variants(g){
    const cuts=[],seen=new Set();
    const chapter=nightlyFor(g);
    if(chapter&&PocketShows.bounded(chapter)){
      cuts.push({program:{...chapter,tvKind:'game'},quality:1,seconds:chapter.seconds,id:chapter.clipId});
    }
    const sources=g.tvCuts||[];
    const ordered=PocketLife.gaming?sources.slice().sort((a,b)=>Number(b.mediaUrl===g.url)-Number(a.mediaUrl===g.url)):sources;
    for(const p of ordered){
      if(p.verifiedPlayable!==true||p.embedBlocked||p.verifiedUntil&&!(Date.parse(p.verifiedUntil)>Date.now())||
        window.SBB_HOSTED_CATALOG?.isWholeProgram(p)||!PocketNews.game(p))continue;
      const tier=String(p.recapTier||p.tier||g.catalogTier||'').toUpperCase();
      const seconds=Number(p.durationSeconds||p.duration)||0;
      if(!Object.hasOwn(tierName,tier)||seconds<0||seconds>1200)continue;
      const source=p.sourceLabel||p.provider||p.source||g.league;
      const url=!p.youtubeId&&directURL(p.mediaUrl);
      const media=p.mediaId||p.youtubeId||url&&directId(g,url);
      if(!media||seen.has(media))continue;
      // A "Gold" label without a verified chapter is not evidence of narration.
      const extended=tier==='EXTENDED'||tier==='PURPLE'||seconds>360;
      const quality=tier==='BLUE'?0.3:extended?0.55:seconds>=120?0.9:0.7;
      let cut;
      if(url){
        cut={p,url,id:directId(g,url),source,seconds,tier:tierName[tier],quality,blue:tier==='BLUE'};
      }else{
        const id=p.youtubeId;
        if(!/^[a-zA-Z0-9_-]{11}$/.test(id)||!id||p.embedValidated!==true||!seconds||
          !['LEAGUE_OFFICIAL','TRUSTED_BROADCAST'].includes(p.sourceAuthority)||
          !/\b(?:highlights?|recap|condensed)\b/i.test(p.title||''))continue;
        const until=p.verifiedUntil?Date.parse(p.verifiedUntil):Date.now()+300000;
        const program={id,physical:id,clipId:'show:'+id,date:g.date,league:g.league,
          title:g.away+' at '+g.home,kind:'highlight',tvKind:'game',source,seconds,until,refreshAt:until};
        if(!PocketShows.allowed(program))continue;
        cut={program,id:program.clipId,seconds,quality};
      }
      seen.add(media);
      cuts.push(cut);
    }
    const blue=cuts.filter(x=>x.blue);
    if(blue.length>1){
      // A sequence of plays is one recap in the guide. Never interleave a
      // second matchup or a news item between its plays.
      const reel=[blue[0]];
      let seconds=blue[0].seconds;
      for(const x of blue.slice(1,8))if(x.seconds&&seconds+x.seconds<=240){reel.push(x);seconds+=x.seconds}
      cuts.splice(cuts.indexOf(blue[0]),1,{...blue[0],quality:.45,reel});
      return cuts.filter(x=>!blue.includes(x));
    }
    return cuts;
  }
  function pick(g,rotation=0,resume=null){
    if(!g.final)return;
    const cuts=variants(g).sort((a,b)=>b.quality-a.quality);
    if(!cuts.length)return;
    const cut=cuts.find(x=>x.id===resume)||cuts[rotation%cuts.length];
    const direct=cut.url?cut:cuts.find(x=>x.url);
    const backup=direct&&cuts.find(x=>x.url&&x.id!==direct.id);
    return {...g,tvOriginal:g,quality:cut.quality,tvProgram:cut.program,remaining:cut.reel?.slice(1),
      clipId:direct?.id,url:direct?.url,source:direct?.source,tier:direct?.tier,time:direct?.seconds,
      alternate:backup?.p,img:/^https:\/\//i.test(direct?.p.thumbnail)?direct.p.thumbnail:''};
  }
  function following(g){
    const [next,...remaining]=g.remaining||[];
    if(!next||next.p.verifiedUntil&&!(Date.parse(next.p.verifiedUntil)>Date.now()))return;
    return {...g,remaining,clipId:next.id,url:next.url,time:next.seconds,source:next.source,alternate:null};
  }
  window.PocketCuts=Object.freeze({pick,following});
})();
