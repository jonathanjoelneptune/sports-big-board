'use strict';
// PocketReplay consumes the Board's score-ribbon service. Keep its small
// deterministic fallback in sync with app.js (test_pocket_director.js) so
// opening the player never loads the full Board or waits on editorial AI.
(() => {
function deterministicStakesScore(item){
  const t=`${item?.title||''} ${item?.subtitle||''} ${item?.description||''} ${item?.round||''} ${item?.stage||''}`.toLowerCase();
  let s=0;
  if(/super bowl/.test(t)) s=Math.max(s,100);
  if(/world cup final|fifa world cup final/.test(t)) s=Math.max(s,97);
  if(/stanley cup final|nba finals|world series|championship game|national championship|champions league final|mls cup final/.test(t)) s=Math.max(s,94);
  if(/game\s*7|winner-take-all|winner take all/.test(t)) s=Math.max(s,92);
  if(/conference final|conference finals|semifinal|semi-final|game\s*6/.test(t)) s=Math.max(s,84);
  if(/playoff|postseason|wild card|knockout|elimination|clinching|clinch|play-in|play in/.test(t)) s=Math.max(s,72);
  if(/playoff implication|must-win|must win|division lead|wild card race|pennant race/.test(t)) s=Math.max(s,66);
  if(/record|milestone|no-hitter|perfect game|hat trick|walk-?off|buzzer|game[- ]winner/.test(t)) s=Math.max(s,58);
  return s;
}
  const rankings=new Map();
  function candidate(g){
    const m=g.match;
    const extras=[m.competitionName,m.league?.name,m.round,m.stage,m.week,m.seasonType,m.name,m.title].filter(Boolean).join(' • ');
    return {id:'score:'+g.league+':'+(m.id??m.matchId??m.eventId??g.id),league:g.league,
      title:g.away+' at '+g.home,subtitle:(extras+' • '+g.status).slice(0,180),status:g.status,
      eventType:'game',publishedAt:String(m.date||''),importance:deterministicStakesScore({title:extras,subtitle:g.status}),
      isLive:false,gameDate:g.date,category:'game'};
  }
  function cancelDelay(signal,ms){
    return new Promise(done=>{
      const finish=()=>{clearTimeout(timer);signal.removeEventListener('abort',finish);done()};
      const timer=setTimeout(finish,ms);
      signal.addEventListener('abort',finish,{once:true});
    });
  }
  // One batch for the most important playable finals. Do not send local
  // viewing history or favorite teams. Favorites influence the local mix.
  async function rank(games,signal,changed){
    for(const [id,value] of rankings)if(value.expires<=Date.now())rankings.delete(id);
    const candidates=games.map(candidate).filter(c=>!rankings.has(c.id))
      .sort((a,b)=>b.importance-a.importance||b.gameDate.localeCompare(a.gameDate)).slice(0,40);
    if(!candidates.length)return;
    const ids=new Set(candidates.map(c=>c.id));
    const body=JSON.stringify({mode:'score-ribbon',candidates,favoriteTeams:[],localDate:day()});
    try{
      for(let attempt=0;attempt<2&&!signal.aborted;attempt++){
        const r=await fetch('/api/editorial/program-rank',{method:'POST',headers:{'Content-Type':'application/json'},
          signal:AbortSignal.any([signal,AbortSignal.timeout(4000)]),priority:'low',body});
        if(!r.ok)return;
        const data=await r.json();
        if(signal.aborted||data.ok===false)return;
        if(Array.isArray(data.data))for(const row of data.data){
          if(ids.has(row?.id)&&Number.isFinite(row.score)&&row.score>=0&&row.score<=100)
            rankings.set(row.id,{score:row.score,expires:Date.now()+600000});
        }
        changed();
        if(!data.pending||attempt)return;
        await cancelDelay(signal,12500);
      }
    }catch(_){/* Deterministic ranking survives a delayed or offline service. */}
  }
  function finish(g){
    const text=[g.status,g.match.state?.report,g.match.headline,g.match.notes?.[0]?.headline].join(' ');
    if(/\b(?:\d*OT|extra innings|overtime|walk[- ]?off|buzzer|comeback|penalties|shootout|AET)\b/i.test(text))return 1;
    if(!g.x||!g.y||!Number.isFinite(g.x-g.y))return 0;
    const unit=({NBA:3,WNBA:3,NCAAM:3,NCAAW:3,NFL:7,NCAAF:7,CFB:7})[g.league]||1;
    return Math.min(1,unit/Math.max(1,Math.abs(g.x-g.y)));
  }
  function rating(g){
    const c=candidate(g);
    const ai=rankings.get(c.id);
    const stakes=ai?.expires>Date.now()?(5*c.importance+3.2*ai.score)/8.2:c.importance;
    const priority=c.importance>=94?2:c.importance>=92||/\b(?:elimination|deciding game)\b/i.test(c.subtitle)?1:0;
    const freshness=g.date===day()?1:g.date===day(-1)?0.5:0;
    return {priority,score:35*stakes/100+25*finish(g)+15*freshness+15*Number(PocketLife.favorite(g))+10*g.quality};
  }
  function order(games,lastLeague,air){
    const pool=games.map(g=>({g,...rating(g)})).sort((a,b)=>b.priority-a.priority||b.score-a.score||
      b.g.date.localeCompare(a.g.date)||a.g.key.localeCompare(b.g.key));
    const lineup=[];
    while(pool.length){
      const lead=pool[0];
      const rotate=lastLeague&&lead.g.league===lastLeague?
        pool.findIndex(x=>x.priority===lead.priority&&lead.score-x.score<=3&&x.g.league!==lastLeague):-1;
      // Soft target within the 80% game share: 50 narrated / 30 regular.
      // Break close ties only. Never downgrade a game's preferred chapter.
      const wantNarrated=air&&air.game>0&&air.narrated<air.game*5/8;
      const mix=air?.game>0?pool.findIndex(x=>x.priority===lead.priority&&lead.score-x.score<=3&&
        !!x.g.tvProgram?.clip===wantNarrated):-1;
      const {g}=pool.splice(rotate>=0?rotate:Math.max(0,mix),1)[0];
      lineup.push(g);
      lastLeague=g.league;
    }
    return lineup;
  }
  // Tops and news each have a separate share of completed program seconds.
  // Test the entire proposed clip against its allowance before starting it.
  // No splitting videos, forced filler or consecutive studio segments.
  function insert(air,programs){
    if(!air.game||air.last!=='game')return;
    const total=air.game+air.top+air.news;
    const due=({tvKind:k,seconds})=>({top:.15,news:.05})[k]*(total+Number(seconds))-air[k]-Number(seconds);
    return programs.filter(g=>due(g)>=0).sort((a,b)=>due(b)-due(a)||b.date.localeCompare(a.date))[0];
  }
  window.PocketDirector=Object.freeze({candidate,rank,order,rating,insert});
})();
