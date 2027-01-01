/* Sports Big Board v5.2.5 — single-owner prepared-snapshot date convergence.

   Date navigation is a lookup, not a discovery workflow. This coordinator owns the
   visible date transition. It deliberately strips legacy wrappers that independently
   fetched/prefetched RibbonSnapshot so one click cannot fan out into a request storm.
*/
(() => {
  'use strict';
  if(window.SBB_DATE_TRANSITIONS?.version==='5.2.5')return;
  const VERSION='5.2.5';
  const CONVERGENCE_DELAYS=[600,1800,5000,12000];
  const state={generation:0,activeDate:'',currentPromise:null,firstPaintSource:'',lastElapsedMs:0,
    convergenceRuns:0,convergenceReads:0,convergenceCompleted:0,convergenceSuperseded:0,
    convergenceExhausted:0,pendingRibbonPaints:0,snapshotFirstPaints:0,dayStateFallbacks:0,
    staleSelectionsCleared:0,lastConvergenceDate:'',lastConvergenceGames:0,lastConvergenceComplete:false,
    ownershipReasserts:0,maxSnapshotReadsPerTransition:5};
  const clean=v=>String(v??'').trim();
  const day=v=>clean(v).slice(0,10);
  const sleep=ms=>new Promise(r=>setTimeout(r,ms));
  const today=()=>typeof localDateISO==='function'?localDateISO(0):new Date().toISOString().slice(0,10);
  function normalize(v){const d=day(v||today());return /^\d{4}-\d{2}-\d{2}$/.test(d)?d:today();}
  function unwrapSetter(fn){const seen=new Set();let cur=fn;while(cur?.__sbbOriginal&&!seen.has(cur)){seen.add(cur);cur=cur.__sbbOriginal;}return cur||fn;}
  function inventory(payload){const games=Math.max(0,Number(payload?.summary?.games??payload?.scoreGameCount??0)||0),complete=payload?.scoreInventoryComplete===true;return {games,complete,hasGames:games>0,authoritativeEmpty:complete&&games===0,pending:!!payload?.pending};}
  function eventDate(evt){return day(evt?.__sbbDate||evt?.date||evt?.scheduledAt||evt?.startTime||evt?.startDate);}
  function clearStaleSelection(date){try{const selected=window.SBB_SELECTED_EVENT?.get?.();if(selected&&eventDate(selected)&&eventDate(selected)!==date){window.SBB_SELECTED_EVENT?.clear?.({reason:'date-change',source:'date-transition-v525'});state.staleSelectionsCleared++;}}catch(_){}}
  function scoreHost(){return document.getElementById('scoreCells');}
  function hasRealCards(){const host=scoreHost();return !!host&&[...host.querySelectorAll('.score-card')].some(c=>!!c.__sbbMatch||!!clean(c.dataset?.sbbGameKey));}

  function injectStyle(){
    if(document.getElementById('sbbDateTransitionV525Style'))return;
    const style=document.createElement('style');style.id='sbbDateTransitionV525Style';
    style.textContent=`
      .sbb-day-state-pending .score-empty-day,.sbb-day-state-pending .sbb-day-state-loading{display:none!important}
      .sbb-ribbon-skeleton{display:flex;gap:0;min-width:100%;height:84px;overflow:hidden;pointer-events:none}
      .sbb-ribbon-skeleton i{display:block;flex:0 0 166px;height:78px;border-right:1px solid var(--line,#25303a);background:linear-gradient(100deg,rgba(255,255,255,.025) 20%,rgba(255,255,255,.07) 38%,rgba(255,255,255,.025) 56%);background-size:220% 100%;animation:sbbSkeleton 1.2s linear infinite}
      @keyframes sbbSkeleton{to{background-position-x:-220%}}
      @media(max-width:760px){.sbb-ribbon-skeleton i{flex-basis:162px;height:70px}}
    `;document.head.appendChild(style);
  }
  function clearPendingRibbon(){const host=scoreHost();if(!host)return;host.removeAttribute('aria-busy');host.classList.remove('sbb-day-state-pending');host.querySelectorAll('.sbb-ribbon-skeleton,.sbb-ribbon-retry').forEach(node=>node.remove());}
  function paintPendingRibbon(date,generation){
    if(generation!==state.generation||date!==state.activeDate||hasRealCards())return false;
    const host=scoreHost();if(!host)return false;host.setAttribute('aria-busy','true');host.classList.add('sbb-day-state-pending');
    host.querySelectorAll('.score-empty-day,.sbb-day-state-loading').forEach(n=>n.remove());
    if(!host.querySelector('.sbb-ribbon-skeleton')){const shell=document.createElement('div');shell.className='sbb-ribbon-skeleton';for(let i=0;i<7;i++)shell.appendChild(document.createElement('i'));host.appendChild(shell);}
    state.pendingRibbonPaints++;return true;
  }
  const active=(date,generation)=>date===state.activeDate&&generation===state.generation;
  function publish(payload,date,generation){
    if(!payload||payload.pending||payload.date!==date||!active(date,generation))return false;
    const inv=inventory(payload);
    if(!inv.hasGames&&!inv.authoritativeEmpty)return false;
    window.SBB_DAY_STATE?.apply?.(payload);
    clearPendingRibbon();
    state.lastConvergenceDate=date;state.lastConvergenceGames=inv.games;state.lastConvergenceComplete=inv.complete;
    return true;
  }

  // Only this coordinator may commit an asynchronous result to the active
  // date. A response to A from before A -> B -> A cannot overwrite the new A.
  let lastRequestAt=0;
  async function refresh(date,generation,{fallback=false,background=true}={}){
    if(!active(date,generation))return null;
    lastRequestAt=Date.now();
    const vr=window.SBB_VIRTUAL_RIBBON;
    const payload=await vr?.fetchSnapshot?.(date,{apply:false,background});
    if(publish(payload,date,generation))return payload;
    if(!active(date,generation)||!fallback)return null;
    try{
      const dayState=await window.SBB_DAY_STATE?.load?.(date,{force:false,timeoutMs:6500,applyResult:false});
      if(publish(dayState,date,generation)){
        state.dayStateFallbacks++;state.firstPaintSource='DAY_STATE_FALLBACK';
        return dayState;
      }
    }catch(_){}
    return null;
  }

  async function converge(date,generation){
    state.convergenceRuns++;
    for(const delay of CONVERGENCE_DELAYS){
      await sleep(delay);
      if(!active(date,generation)){state.convergenceSuperseded++;return;}
      if(document.hidden)continue;
      state.convergenceReads++;
      if(await refresh(date,generation)){state.convergenceCompleted++;return;}
    }
    if(!active(date,generation))return;
    state.convergenceExhausted++;
    const host=scoreHost();
    if(!host||hasRealCards())return;
    clearPendingRibbon();
    const note=document.createElement('span');
    note.setAttribute('role','status');note.className='sbb-ribbon-retry';
    note.textContent='Scores temporarily unavailable. Retrying…';host.appendChild(note);
  }
  function install(){
    if(typeof window.setScoreBrowseDate!=='function')return false;
    if(window.setScoreBrowseDate.__sbbDateCoordinatorV525)return true;
    const wrappedBefore=window.setScoreBrowseDate,shellSetter=unwrapSetter(wrappedBefore);
    async function transition(value,options={}){
      const date=normalize(value);if(state.currentPromise&&state.activeDate===date)return state.currentPromise;
      const generation=++state.generation;state.activeDate=date;state.firstPaintSource='';const started=performance.now();
      const vr=window.SBB_VIRTUAL_RIBBON;
      vr?.cancelExcept?.(date);
      window.SBB_REQUEST_BROKER?.beginDate?.(date,generation);window.SBB_RENDER_PIPELINE?.beginGeneration?.(generation,date);
      state.currentPromise=(async()=>{
        const cached=vr?.readCachedSnapshot?.(date,{apply:false});
        if(!options.initial){
          clearStaleSelection(date);
          await Promise.resolve(date>today()&&window.SBB_FUTURE_DATES?.setFutureShell
            ? window.SBB_FUTURE_DATES.setFutureShell(date,{hold:options?.hold})
            : shellSetter(date,{...options,load:false,dayStateFirstPaint:true})).catch(()=>false);
        }
        if(!active(date,generation))return true;
        let payload=await cached;
        if(!active(date,generation))return true;
        if(publish(payload,date,generation)){
          state.firstPaintSource='RIBBON_CACHE';
          void refresh(date,generation).catch(()=>{});
        }else{
          paintPendingRibbon(date,generation);
          payload=await refresh(date,generation,{fallback:true,background:false});
          if(!active(date,generation))return true;
          if(payload&&state.firstPaintSource!=='DAY_STATE_FALLBACK'){
            state.firstPaintSource='RIBBON_SNAPSHOT';state.snapshotFirstPaints++;
          }
        }
        try{await window.SBB_RENDER_PIPELINE?.commitGeneration?.(generation,{reason:state.firstPaintSource||'snapshot-pending',force:true});}catch(_){try{window.renderScoresFromMatchesCombined?.(false);}catch(__){}}
        if(!active(date,generation))return true;
        try{window.updateScoreDayPager?.();}catch(_){}
        if(!payload)void converge(date,generation).catch(()=>{});
        else vr?.prefetchAround?.(date);
        state.lastElapsedMs=Math.round((performance.now()-started)*10)/10;return true;
      })().finally(()=>{if(generation===state.generation)state.currentPromise=null;else window.SBB_RENDER_PIPELINE?.cancelGeneration?.(generation,'superseded-date');});
      return state.currentPromise;
    }
    transition.__sbbDateCoordinator=true;transition.__sbbDateCoordinatorV525=true;transition.__sbbOriginal=shellSetter;transition.__sbbLegacyWrapped=wrappedBefore;
    window.setScoreBrowseDate=transition;try{setScoreBrowseDate=transition;}catch(_){}state.ownershipReasserts++;return true;
  }
  function boot(){
    injectStyle();
    if(install()&&!state.activeDate){
      const initial=typeof scoreBrowseDate==='string'?scoreBrowseDate:today();
      void window.setScoreBrowseDate(initial,{initial:true}).catch(()=>{});
    }
    // Revalidate visible scores at most once per minute. If playback is
    // just starting, yield and check again on the next 15-second tick.
    function revalidate(){
      const date=state.activeDate;
      if(!date||document.hidden||state.currentPromise||Date.now()-lastRequestAt<60000)return;
      if(window.SBB_VIRTUAL_RIBBON?.interactionActive?.(3000))return;
      void refresh(date,state.generation).catch(()=>{});
    }
    setInterval(revalidate,15000);
    document.addEventListener('visibilitychange',revalidate);
    let ticks=0;const timer=setInterval(()=>{ticks++;install();if(ticks>=32)clearInterval(timer);},250);
    setTimeout(()=>{try{install();}catch(_){}},8500);
  }
  window.SBB_DATE_TRANSITIONS=Object.freeze({version:VERSION,install,converge,snapshot:()=>({...state,running:!!state.currentPromise})});
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',boot,{once:true});else boot();
})();
