'use strict';
// The selected score row is independent of the playing recap. Never change
// playback, or use a video ID to resolve a game.
(() => {
  const dialog=document.createElement('dialog');
  dialog.id='details';
  dialog.setAttribute('aria-label','Game Center');
  dialog.innerHTML=`
    <div class="game-panel">
      <header>
        <div id="game-meta"></div>
        <button id="game-refresh" aria-label="Refresh stats" title="Refresh stats">
          <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M20 10a8 8 0 1 0-1 6M20 4v6h-6"/></svg>
        </button>
        <button id="game-close" autofocus aria-label="Close game details" title="Close game details (Esc)">
          <svg aria-hidden="true" viewBox="0 0 24 24"><path d="m6 6 12 12M6 18 18 6"/></svg>
        </button>
      </header>
      <div id="game-score"></div>
      <div role="group" aria-label="Game sections" id="game-sections">
        <button data-view="box">Box score</button>
        <button data-view="players">Players</button>
        <button data-view="stats">Team stats</button>
        <button data-view="plays">Plays</button>
      </div>
      <p id="game-status" role="status"></p>
      <div id="game-body" role="region" tabindex="0"></div>
    </div>`;
  document.getElementById('desk').append(dialog);
  const part=name=>dialog.querySelector('#game-'+name);
  const body=part('body'),refresh=part('refresh');
  const sections=dialog.querySelectorAll('[data-view]');
  const text=value=>typeof value==='string'||typeof value==='number'?String(value).trim():'';
  const rows=value=>Array.isArray(value)?value.filter(row=>row&&typeof row==='object'):[];
  const el=(tag,value='')=>{
    const node=document.createElement(tag);
    node.textContent=text(value);
    return node;
  };
  let current=null;

  // Send only the same event identity hints as the main board. The provider
  // may resolve a different ID for the same event, especially for MLB.
  function eventFor(g){
    const m=g.match||{},id=String(m.scoreEventId||g.id);
    const competitionId=m.competitionId||g.league;
    const provider=m.gameCenterProviderHint||m.scoreProvider||
      (competitionId==='MLB'&&id===String(m.gamePk)?'mlb-stats':id===String(m.espnEventId)?'espn':'highlightly');
    return {
      competitionId,gameCenterEventId:id,gameCenterProviderHint:provider,
      scheduledGameDate:g.date,scheduledAt:m.scheduledAt||m.date,
      gameNumber:m.gameNumber||m.doubleHeaderGame,
      awayTeam:m.awayTeam||m.away||g.away,homeTeam:m.homeTeam||m.home||g.home,
      status:g.final?'Final':g.live?'Live':g.status
    };
  }

  function table(label,columns,values){
    const wrap=el('div'),grid=el('table');
    wrap.className='game-scroll';
    grid.setAttribute('aria-label',label);
    const header=grid.createTHead().insertRow();
    for(const value of columns){
      const cell=el('th',value);
      cell.scope='col';
      header.append(cell);
    }
    const tbody=grid.createTBody();
    for(const row of values){
      const tr=tbody.insertRow();
      row.forEach((value,i)=>{
        const cell=el(i?'td':'th',text(value)||'–');
        if(!i)cell.scope='row';
        tr.append(cell);
      });
    }
    wrap.append(grid);
    body.append(wrap);
  }

  // Merged feeds may append older corrections after the final whistle.
  // For countdown sports, the most recent play has the least time left
  // in the highest period. Keep the provider sequence for clock ties.
  function latestFirst(list,league){
    const ordered=list.slice().reverse();
    if(!['NBA','WNBA','NFL','NCAAF','CFB','NCAAB','NHL'].includes(league))return ordered;
    const annotated=ordered.map(play=>{
      const clock=text(play.periodLabel).match(/(?:^|\s)(?:(\d+):(\d{1,2}(?:\.\d+)?)|(\d{1,2}\.\d+))$/);
      const seconds=clock?Number(clock[1]||0)*60+Number(clock[2]||clock[3]):Infinity;
      return {play,period:Number(play.period)||0,seconds,index:Number(play.index)||0};
    });
    return annotated.sort((a,b)=>b.period-a.period||a.seconds-b.seconds||b.index-a.index).map(x=>x.play);
  }

  function plays(list,league){
    const entries=el('ol');
    for(const play of latestFirst(list,league)){
      const row=el('li'),away=text(play.scoreAway),home=text(play.scoreHome);
      row.append(el('small',play.periodLabel||play.period),el('span',play.description));
      if(away&&home)row.append(el('b',away+' – '+home));
      entries.append(row);
    }
    body.append(entries);
  }

  function gameState({g,data}){
    const board=data?.scoreboard||{};
    const status=(g.final&&g.status)||text(board.status)||text(data?.event?.status)||g.status;
    const final=g.final||board.completed||data?.coverage?.final||/^(final\b|finished|complete|game over|full time|ft\b)/i.test(status);
    return {status,final,live:!final&&(g.live||data?.live)};
  }

  function render(s,reset=false){
    const {g,data,view}=s,board=data?.scoreboard||{};
    let {status,final,live}=gameState(s);
    const league=g.league==='NCAAF'?'CFB':g.league;
    const linescore=window.SBB_GAME_CENTER_LINESCORE;
    if(live){
      const period=board.inning?[board.inningState,board.inningOrdinal||board.inning].filter(Boolean).join(' '):
        board.period?linescore.label(board.period,league):'';
      const clock=[period,text(board.clock)].filter(Boolean).join(' ');
      if(clock)status='Live · '+clock;
    }
    const date=new Date(g.date+'T12:00:00').toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'});
    const meta=el('span',[date,status].filter(Boolean).join(' · '));
    if(live)meta.className='in-progress';
    part('meta').replaceChildren(el('b',g.league),meta);
    const sides=['away','home'];
    const names=sides.map(side=>text(g.match?.[side+'Team']?.abbreviation)||text(board[side]?.team?.abbreviation)||g[side]);
    const scores=sides.map((side,i)=>{
      const feed=text(board[side]?.score)||text(board.totals?.[side]?.runs),ribbon=text(i?g.y:g.x);
      if(g.final)return ribbon||feed;
      if(!live&&!final&&g.match?.state?.status==='pre')return '';
      return feed||ribbon;
    });
    part('score').replaceChildren(...sides.map((side,i)=>{
      const line=el('div');
      line.append(el('span',g[side]),el('b',scores[i]));
      if(final&&scores.every(Boolean)&&Number(scores[i])>Number(scores[1-i]))line.className='won';
      return line;
    }));
    for(const button of sections){
      const active=button.dataset.view===view;
      button.setAttribute('aria-pressed',String(active));
      if(active)body.setAttribute('aria-label',button.textContent);
    }
    const scrollTop=reset?0:body.scrollTop;
    const offsets=reset?[]:Array.from(body.querySelectorAll('.game-scroll'),node=>node.scrollLeft);
    const focused=Array.from(body.children).indexOf(document.activeElement);
    body.replaceChildren();
    if(!data)return;

    const stats=rows(data.teamStats);
    const comparison=list=>table('Team stats',['Stat',...names],list.map(row=>[row.label,row.away,row.home]));
    if(view==='box'){
      const model=linescore.model(board,league);
      const baseball=league==='MLB';
      if(model.rows.length||(baseball&&board.totals)){
        const labels=model.rows.map(row=>row.label||row.num);
        table('Line score',['Team',...labels,...(baseball?['R','H','E']:['Total'])],sides.map((side,i)=>[
          names[i],...model.rows.map(row=>row[side]),scores[i],
          ...(baseball?[board.totals?.[side]?.hits,board.totals?.[side]?.errors]:[])
        ]));
      }else if(stats.length)comparison(stats.slice(0,6));
      const venue=text(board.venue)||text(data.event?.venue)||text(g.match?.venue);
      if(venue)body.append(el('p',venue));
      const scoring=rows(data.scoringPlays);
      if(scoring.length){
        body.append(el('h3','Scoring plays'));
        plays(scoring,league);
      }else if(!model.rows.length&&!board.totals&&!stats.length)body.append(el('p','No scoring breakdown available.'));
    }else if(view==='players'){
      for(const group of rows(data.playerStatSections)){
        const players=rows(group.rows).filter(Array.isArray);
        if(!players.length)continue;
        const title=text(group.title)||text(group.teamName)||'Players';
        body.append(el('h3',title));
        table(title,Array.isArray(group.columns)?group.columns:['Player'],players);
      }
      if(!body.childElementCount)body.append(el('p','No player stats available.'));
    }else if(view==='stats'){
      if(stats.length)comparison(stats);
      else body.append(el('p','No team stats available.'));
    }else{
      const all=rows(data.timeline),scoring=rows(data.scoringPlays);
      if(all.length)plays(all,league);
      else if(scoring.length){body.append(el('h3','Scoring plays'));plays(scoring,league)}
      else body.append(el('p','No play-by-play available.'));
    }
    // Measure after all tables are in place, including multi-section NFL boxes.
    body.querySelectorAll('.game-scroll').forEach((node,i)=>{
      if(node.scrollWidth<=node.clientWidth)return;
      node.tabIndex=0;
      node.setAttribute('role','region');
      node.setAttribute('aria-label',node.firstChild.getAttribute('aria-label'));
      node.scrollLeft=offsets[i]||0;
    });
    body.scrollTop=scrollTop;
    if(focused>=0)(body.children[focused]||body).focus({preventScroll:true});
  }

  function cancel(s){
    clearTimeout(s.timer);
    clearTimeout(s.timeout);
    s.request?.abort();
    s.request=null;
  }
  async function load(s,force=false){
    cancel(s);
    const request=s.request=new AbortController();
    refresh.setAttribute('aria-disabled','true');
    if(!s.data||force)part('status').textContent='Loading game details…';
    const active=()=>current===s&&s.request===request&&dialog.open;
    function finish(message){
      clearTimeout(s.timeout);
      s.request=null;
      refresh.setAttribute('aria-disabled','false');
      part('status').textContent=message;
    }
    // Bound the full transaction, including reading the response body.
    s.timeout=setTimeout(()=>{
      if(!active())return;
      request.abort();
      finish('Stats took too long to load. Try Refresh.');
    },12000);
    try{
      const data=await window.SBB_GAME_CENTER.get(s.event,{signal:request.signal,force});
      if(!active())return;
      if(!data||data.ok===false||(!data.scoreboard&&!data.teamStats&&!data.playerStatSections&&!data.timeline&&!data.scoringPlays))
        throw Error('Missing game details');
      s.data=data;
      render(s);
      const partial=data.partial||data.coverage?.complete===false;
      const {live,final}=gameState(s);
      if(live||final)s.event.status=live?'Live':'Final';
      finish(partial?'Some stats are still unavailable.':'');
      if(live||(partial&&s.retries++<2)){
        s.timer=setTimeout(()=>{if(!document.hidden&&dialog.open&&current===s)load(s)},live?15000:30000);
      }
    }catch(_){
      if(active())finish(s.data?'Could not refresh game details.':'Stats unavailable for this game. Try Refresh.');
    }
  }

  // Only a hover preview dismisses itself. Button, touch and keyboard
  // selections keep the existing modal behavior, even with the mouse away.
  const edge=$('boxEdge');
  let preview=false,enter,exit;
  function pin(){
    if(!preview||!dialog.open)return false;
    preview=false;
    dialog.removeAttribute('data-preview');
    clearTimeout(exit);
    return true;
  }
  function leaveEdge(){clearTimeout(enter);enter=0}
  function dismiss(){
    leaveEdge();
    clearTimeout(exit);
    if(preview&&dialog.open)dialog.close();
  }
  // A new game can put the edge underneath a stationary cursor. A preview
  // requires actual movement, not a layout-induced pointerenter.
  edge.onpointermove=e=>{
    if(enter||e.pointerType!=='mouse'||e.buttons)return;
    const g=currentGame();
    if(!g)return;
    enter=setTimeout(()=>{
      enter=0;
      if(edge.matches(':hover')&&currentGame()===g&&!desk.querySelector('dialog[open]'))open(g,desk,true);
    },250);
  };
  edge.onpointerleave=leaveEdge;
  edge.onclick=()=>{
    leaveEdge();
    if(!dialog.open&&currentGame())open(currentGame(),desk);
    else pin();
  };
  // Modal backdrops target the dialog itself. Test coordinates to detect
  // leaving the panel, including when a cross-origin iframe sits beneath it.
  document.addEventListener('pointermove',e=>{
    if(!preview||!dialog.open||e.pointerType!=='mouse')return;
    const b=dialog.getBoundingClientRect();
    if(e.clientX>=b.left&&e.clientY>=b.top){clearTimeout(exit);exit=0}
    else if(!exit)exit=setTimeout(dismiss,170);
  },true);
  document.documentElement.addEventListener('pointerleave',dismiss);
  window.addEventListener('blur',dismiss);
  function open(g,trigger=document.activeElement,temporary=false){
    leaveEdge();
    clearTimeout(exit);exit=0;
    preview=temporary;
    dialog.toggleAttribute('data-preview',temporary);
    if(current)cancel(current);
    const s=current={g,event:eventFor(g),trigger,view:'box',retries:0};
    if(!dialog.open)dialog.showModal();
    render(s,true);
    dialog.scrollTop=0;
    load(s);
  }
  for(const button of sections)button.onclick=()=>{
    current.view=button.dataset.view;
    render(current,true);
  };
  refresh.onclick=()=>{if(!current.request)load(current,true)};
  part('close').onclick=()=>dialog.close();
  dialog.onclick=e=>{if(e.target===dialog)dialog.close()};
  dialog.onclose=()=>{
    if(dialog.open||!current)return;
    const {trigger,g}=current;
    clearTimeout(exit);exit=0;preview=false;
    dialog.removeAttribute('data-preview');
    cancel(current);
    current=null;
    body.replaceChildren();
    // A background score refresh may have replaced the original button.
    const drawer=document.getElementById('queue').open;
    const container=document.getElementById(drawer?'rows':'cards');
    const replacement=!trigger?.isConnected&&Array.from(container?.querySelectorAll('[data-key]')||[])
      .find(row=>row.dataset.key===g.key)?.querySelector(trigger?.classList.contains('game-stats')?'.game-stats':'.score-action');
    const target=trigger?.isConnected?trigger:replacement||document.getElementById(drawer?'rows':'desk');
    target.focus({preventScroll:true});
  };
  document.addEventListener('visibilitychange',()=>{
    if(!document.hidden&&dialog.open&&current&&!current.request&&!gameState(current).final)load(current);
  });
  window.PocketDetails=Object.freeze({open,pin,sync(){
    if(preview&&current?.g!==currentGame())dismiss();
  }});
})();
