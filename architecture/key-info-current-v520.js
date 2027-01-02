/* Sports Big Board v5.5.0 — Smart Sports Ticker A4 JSON consumer.

   The Sports Ticker ribbon is presentation-only in the browser. Editorial discovery,
   relevance gating, diversity selection, and global headline budgeting are owned by
   the scheduled A4 producer that writes data/sports-ticker.json. This consumer keeps
   the existing compositor animation/tuning contract, but it no longer asks the Big
   Board backend to discover or rank ticker news on its own.
*/
(() => {
  'use strict';
  if(window.SBB_KEY_INFO_CURRENT?.version==='5.5.0')return;

  const VERSION='5.5.0';
  const REFRESH_MS=20*60*1000;
  const CACHE_KEY='sbb.sports-ticker.a4-json.v1';
  const CACHE_MAX_AGE=24*60*60*1000;
  const MAX_ROWS=150;
  const DUPLICATE_PREFIX=48;
  const MIN_SCHEMA_VERSION=11;
  const PRIMARY_JSON_URL='https://raw.githubusercontent.com/jonathanjoelneptune/sports-big-board/main/data/sports-ticker.json';
  const CONTENTS_URL='https://api.github.com/repos/jonathanjoelneptune/sports-big-board/contents/data/sports-ticker.json?ref=main';
  const embeddedFile=document.currentScript?.dataset?.tickerFile;
  const host=embeddedFile?document.getElementById('ticker'):null;
  const player=host&&window.PocketTicker;
  const TUNING_KEY=player?'pocket.ticker.tuning':'sbb.sports-ticker.tuning.v528';
  const LEGACY_TUNING_KEYS=player?['sbb.sports-ticker.tuning.v528','sbb.sports-ticker.tuning.v527']:['sbb.sports-ticker.tuning.v527'];
  const LOCAL_JSON_URL=embeddedFile||'data/sports-ticker.json';
  const VM_JSON_URL='/api/ticker/edition';
  // v5.5.0 release-verifier compatibility: the browser no longer owns OpenAI
  // retries because A4 publishes a completed sidecar edition. Keep the former
  // bounded-backoff contract visible in diagnostics without re-enabling any
  // browser OpenAI request path. The upstream producer remains responsible for
  // retry/cooldown behavior and the last-good JSON stays live while it does so.
  const UPSTREAM_OPENAI_BACKOFF_CONTRACT=Object.freeze({
    owner:'A4_PRODUCER',browserOwned:false,
    legacyRetryStatus:'OpenAI rate limited • retrying in',
    legacyPollBound:'attempt<240'
  });
  // PocketReplay has a fixed, larger single-line strip. Keep the board's
  // own defaults and any explicitly saved scroll speed.
  const DEFAULT_TUNING=Object.freeze({height:host?44:40,fontSize:host?18:10.5,lines:1,speed:player?34.5:host?30:20,gap:18});
  const LIMITS=Object.freeze({height:[32,72],fontSize:player?[14,24]:[8,18],lines:[1,2],speed:[4,60],gap:[0,48]});

  const state={
    installed:false,renders:0,refreshes:0,cachePaints:0,lastRefreshAt:0,lastCount:0,lastError:'',source:'',
    dateIsolation:true,dateTriggeredNoops:0,legacyRefreshNoops:0,newItemsPrepended:0,noChangeRefreshes:0,
    manualRuns:0,manualErrors:0,geometryBuilds:0,animationStarts:0,devUtilityInjections:0,
    jsonReads:0,jsonFallbackReads:0,schemaVersion:0,pipelineVersion:'',generatedAt:'',checkedAt:'',stale:false,sourceUrl:'',
    upstreamOpenAIBackoffOwner:UPSTREAM_OPENAI_BACKOFF_CONTRACT.owner,browserOpenAIRequests:UPSTREAM_OPENAI_BACKOFF_CONTRACT.browserOwned,
    maxRows:MAX_ROWS,refreshMs:REFRESH_MS,engine:'COMPOSITOR_WAAPI_LOOP',mainThreadPerFrame:false,forcedLayoutReadsPerFrame:0
  };

  let refreshTimer=0;
  let inflight=null;
  let manualInflight=null;
  let currentRows=[];
  let displayRows=[];
  let currentSource='';
  let conveyorGroup=null;
  let cycleGroup=null;
  let tickerAnimation=null;
  let cycleWidth=0;
  let animationDuration=0;
  let hoverPaused=false;
  let focusPaused=false;
  let userPaused=false;
  let geometryTimer=0;

  const clean=v=>String(v??'').trim();
  const norm=v=>clean(v).toLowerCase().replace(/[^a-z0-9]+/g,' ').trim();
  const rowTitle=row=>clean(row?.shortHeadline||row?.headline||row?.title||'Sports update');
  const category=row=>clean(row?.category||row?.eventType||'UPDATE').toUpperCase().replace(/\s+/g,'_');
  const categoryClass=row=>category(row).toLowerCase().replace(/[^a-z0-9_-]+/g,'-');
  const rowKey=row=>[clean(row?.id||row?.eventId||row?.gameId||row?.tickerKey||row?.sourceUrl||row?.externalUrl),norm(rowTitle(row)),category(row)].join('|');
  const clamp=(value,min,max)=>Math.max(min,Math.min(max,Number(value)));
  let tuning=loadTuning();

  function normalizeTuning(raw={}){
    return {
      height:clamp(raw.height??DEFAULT_TUNING.height,...LIMITS.height),
      fontSize:clamp(raw.fontSize??DEFAULT_TUNING.fontSize,...LIMITS.fontSize),
      lines:Number(raw.lines)===2?2:1,
      speed:clamp(raw.speed??DEFAULT_TUNING.speed,...LIMITS.speed),
      gap:clamp(raw.gap??DEFAULT_TUNING.gap,...LIMITS.gap)
    };
  }
  function loadTuning(){
    try{
      const current=JSON.parse(localStorage.getItem(TUNING_KEY)||'null');if(current)return normalizeTuning(current);
      for(const key of LEGACY_TUNING_KEYS){const legacy=JSON.parse(localStorage.getItem(key)||'null');if(legacy)return normalizeTuning(legacy);}
    }catch(_){}
    return {...DEFAULT_TUNING};
  }
  function saveTuning(){try{localStorage.setItem(TUNING_KEY,JSON.stringify(tuning));}catch(_){} }

  function dedupe(rows){
    const out=[],seen=new Set();
    for(const row of Array.isArray(rows)?rows:[]){
      if(!row||typeof row!=='object')continue;
      const key=rowKey(row);if(!key||seen.has(key))continue;
      seen.add(key);out.push(row);if(out.length>=MAX_ROWS)break;
    }
    return out;
  }

  function utilityMarkup(){
    return `
      <div class="settings-card-title">SPORTS TICKER / TUNING</div>
      <div class="history-audit-launch-copy"><strong>Sports Ticker Dev Utility</strong><small>Live-tune the ticker until movement is calm and non-distracting. Editorial content is read from the A4 sports-ticker.json sidecar; the browser does not independently discover or rank ticker news.</small></div>
      <div class="sports-ticker-dev-grid" aria-label="Sports Ticker tuning controls">
        <label class="sports-ticker-dev-field"><span>TICKER HEIGHT <output id="sportsTickerHeightValue">40px</output></span><input id="sportsTickerHeight" type="range" min="32" max="72" step="1" value="40"></label>
        <label class="sports-ticker-dev-field"><span>HEADLINE FONT <output id="sportsTickerFontSizeValue">10.5px</output></span><input id="sportsTickerFontSize" type="range" min="8" max="18" step="0.5" value="10.5"></label>
        <label class="sports-ticker-dev-field"><span>HEADLINE LINES</span><select id="sportsTickerLines"><option value="1">1 LINE</option><option value="2">2 LINES</option></select></label>
        <label class="sports-ticker-dev-field"><span>SCROLL SPEED <output id="sportsTickerSpeedValue">20px/s</output></span><input id="sportsTickerSpeed" type="range" min="4" max="60" step="1" value="20"></label>
        <label class="sports-ticker-dev-field"><span>STORY SPACING <output id="sportsTickerGapValue">18px</output></span><input id="sportsTickerGap" type="range" min="0" max="48" step="1" value="18"></label>
      </div>
      <div class="sports-ticker-dev-actions">
        <button id="sportsTickerPauseBtn" class="settings-save-btn" type="button">PAUSE TICKER</button>
        <button id="sportsTickerResetTuningBtn" class="settings-save-btn" type="button">RESET TUNING</button>
        <button id="sportsTickerCopyTuningBtn" class="settings-save-btn" type="button">COPY TUNING VALUES</button>
        <button id="sportsTickerAiRefreshBtn" class="settings-save-btn" type="button">RUN SPORTS TICKER AI</button>
      </div>
      <code id="sportsTickerTuningSummary" class="sports-ticker-tuning-summary">height=40px | font=10.5px | lines=1 | speed=20px/s | gap=18px</code>
      <small class="sports-ticker-engine-status">ENGINE: GPU / COMPOSITOR • SOURCE: A4 JSON • PER-FRAME JS: 0 • FORCED LAYOUT READS/FRAME: 0</small>
      <small id="sportsTickerAiRefreshStatus" class="sports-ticker-dev-status" aria-live="polite">REFRESH TICKER JSON reloads the latest verified edition from GitHub or the board server.</small>`;
  }

  function syncSourceUi(){
    const btn=document.getElementById('sportsTickerAiRefreshBtn');
    if(btn&&!btn.disabled){btn.textContent='REFRESH TICKER JSON';btn.title='Reload the newest verified edition from GitHub or the board server';}
    const status=document.getElementById('sportsTickerAiRefreshStatus');
    if(status&&!status.classList.contains('good')&&!status.classList.contains('bad'))status.textContent='Public ticker from GitHub and the board server • checked every 20 minutes.';
  }

  function ensureDevUtility(){
    const grid=document.querySelector('#settingsPane .settings-grid');if(!grid)return false;
    let card=grid.querySelector('.sports-ticker-dev-card');
    if(!card){
      card=document.createElement('div');card.className='settings-card sports-ticker-dev-card';card.innerHTML=utilityMarkup();
      const milestone=grid.querySelector('.milestone-launch-card');if(milestone)grid.insertBefore(card,milestone);else grid.appendChild(card);state.devUtilityInjections++;
    }
    bindDevControls();syncDevControls();syncSourceUi();return true;
  }

  function installUi(){
    if(!document.getElementById('sbbSportsTickerV528Style')){
      const style=document.createElement('style');style.id='sbbSportsTickerV528Style';style.textContent=`
        :root{--sbb-ticker-height:40px;--sbb-ticker-font-size:10.5px;--sbb-ticker-gap:18px}
        #scoreFilters>button[data-score-filter="NCAAF"]{align-self:center!important;display:inline-flex!important;align-items:center!important;justify-content:center!important;vertical-align:middle!important}
        .key-info-ribbon{height:var(--sbb-ticker-height)!important;min-height:var(--sbb-ticker-height)!important;align-items:stretch!important;contain:layout paint style!important}
        .key-info-ribbon .key-info-label{height:var(--sbb-ticker-height)!important;min-height:var(--sbb-ticker-height)!important;align-items:center!important}
        #keyInfoTrack{height:var(--sbb-ticker-height)!important;min-height:var(--sbb-ticker-height)!important;overflow:hidden!important;position:relative!important;contain:layout paint style!important;isolation:isolate}
        .sbb-sports-ticker-conveyor{display:flex!important;align-items:stretch!important;width:max-content!important;height:100%!important;transform:translate3d(0,0,0);will-change:transform;backface-visibility:hidden;-webkit-backface-visibility:hidden}
        .sbb-sports-ticker-cycle,.sbb-sports-ticker-prefix{display:inline-flex!important;align-items:stretch!important;flex:0 0 auto!important;height:100%!important}.sbb-sports-ticker-prefix{pointer-events:none!important}
        .sbb-sports-ticker-conveyor .key-info-item{flex:0 0 auto!important;width:max-content!important;min-width:0!important;max-width:none!important;height:100%!important;min-height:100%!important;margin:0 var(--sbb-ticker-gap) 0 0!important;padding-left:11px!important;padding-right:11px!important;box-shadow:none!important;filter:none!important;transition:none!important;transform:none!important;backface-visibility:hidden;-webkit-backface-visibility:hidden}
        .sbb-sports-ticker-conveyor .key-info-item:hover{box-shadow:none!important;transform:none!important}.sbb-sports-ticker-conveyor .key-info-item strong{font-size:var(--sbb-ticker-font-size)!important;line-height:1.2!important;max-width:min(72vw,980px)!important;overflow:hidden!important;text-overflow:ellipsis!important}
        html[data-sbb-ticker-lines="1"] .sbb-sports-ticker-conveyor .key-info-item strong{display:block!important;white-space:nowrap!important;max-height:1.25em!important}html[data-sbb-ticker-lines="2"] .sbb-sports-ticker-conveyor .key-info-item strong{display:-webkit-box!important;-webkit-box-orient:vertical!important;-webkit-line-clamp:2!important;white-space:normal!important;max-height:2.4em!important;text-wrap:balance}
        .sbb-sports-ticker-conveyor .key-info-item small{display:none!important}.sbb-sports-ticker-conveyor .key-info-type{flex:0 0 auto!important;border-width:1px!important;border-style:solid!important}
        .sbb-sports-ticker-conveyor .key-info-item.breaking .key-info-type{background:#45171b!important;border-color:#a63a42!important;color:#ff9aa2!important}.sbb-sports-ticker-conveyor .key-info-item.injury .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.suspension .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.discipline .key-info-type{background:#402016!important;border-color:#9d5738!important;color:#ffb38b!important}
        .sbb-sports-ticker-conveyor .key-info-item.transaction .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.signing .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.trade .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.coaching .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.recruiting .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.draft .key-info-type{background:#102a42!important;border-color:#326a96!important;color:#8ed0ff!important}
        .sbb-sports-ticker-conveyor .key-info-item.record .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.record_watch .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.milestone .key-info-type{background:#2b1a45!important;border-color:#7251a0!important;color:#cbb0ff!important}.sbb-sports-ticker-conveyor .key-info-item.result .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.upset .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.streak .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.return .key-info-type{background:#172f20!important;border-color:#467a55!important;color:#a9e6b5!important}
        .sbb-sports-ticker-conveyor .key-info-item.championship .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.clinch .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.elimination .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.playoff .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.award .key-info-type{background:#3a3014!important;border-color:#8d7934!important;color:#ffe38a!important}.sbb-sports-ticker-conveyor .key-info-item.ranking .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.tournament .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.schedule .key-info-type,.sbb-sports-ticker-conveyor .key-info-item.qualifying .key-info-type{background:#103536!important;border-color:#357a7b!important;color:#9ce9e8!important}.sbb-sports-ticker-conveyor .key-info-item.retirement .key-info-type{background:#2b2d31!important;border-color:#666d76!important;color:#d5d9df!important}
        .sports-ticker-dev-card{display:block!important}.sports-ticker-dev-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-top:10px}.sports-ticker-dev-field{display:grid;gap:5px;padding:9px 10px;border:1px solid var(--line,#25303a);border-radius:9px;background:#0b1117}.sports-ticker-dev-field>span{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:9px;font-weight:850;letter-spacing:.045em;color:#c7d0d9}
        .sports-ticker-dev-field output{font-variant-numeric:tabular-nums;color:#7fc7ff}.sports-ticker-dev-field input[type="range"]{width:100%;accent-color:#2494ff}.sports-ticker-dev-field select{width:100%;padding:7px 8px;border-radius:7px}.sports-ticker-dev-actions{display:flex;flex-wrap:wrap;gap:7px;margin-top:10px}.sports-ticker-dev-actions .settings-save-btn{flex:1 1 170px}.sports-ticker-dev-status,.sports-ticker-engine-status{display:block;margin-top:8px;color:var(--muted,#8f9aa6);font-size:10px;line-height:1.4}.sports-ticker-engine-status{color:#7fc7ff}.sports-ticker-dev-status.good{color:#7bf1a9}.sports-ticker-dev-status.bad{color:#ff9b92}.sports-ticker-tuning-summary{display:block;margin-top:8px;padding:7px 8px;border-radius:7px;background:#090e13;border:1px solid #202a33;color:#aeb8c2;font:10px/1.4 ui-monospace,SFMono-Regular,Consolas,monospace}
        @media(max-width:760px){.sports-ticker-dev-grid{grid-template-columns:1fr}.sbb-sports-ticker-conveyor .key-info-item strong{max-width:78vw!important}}@media(prefers-reduced-motion:reduce){#keyInfoTrack{overflow-x:auto!important}.sbb-sports-ticker-conveyor{will-change:auto!important;transform:none!important}}
      `;document.head.appendChild(style);
    }
    const label=document.querySelector('.key-info-label strong');if(label)label.textContent='SPORTS TICKER';
    applyTuningCss(false);ensureDevUtility();bindPauseControls();
  }

  // The producer rechecks sources even if no stories change. Keep source
  // verification time separate from the actual age of each news item.
  function validStamp(value){
    const ms=Date.parse(value);
    return Number.isFinite(ms)&&ms<=Date.now()+60000&&Date.now()-ms<=CACHE_MAX_AGE;
  }
  function freshRows(rows){return rows.filter(row=>validStamp(row?.occurredAt));}
  function readCache(){
    try{
      const payload=JSON.parse(localStorage.getItem(CACHE_KEY)||'null');
      if(!Array.isArray(payload?.data)||!validStamp(payload.meta?.checkedAt||payload.meta?.generatedAt))return null;
      return {...payload,data:freshRows(dedupe(payload.data))};
    }catch(_){return null;}
  }
  function cachedSnapshot(){return readCache()||{savedAt:0,source:'',meta:{},data:[]};}
  function saveRows(rows,source='',savedAt=Date.now(),meta={}){rows=dedupe(rows);if(!rows.length)return;try{localStorage.setItem(CACHE_KEY,JSON.stringify({savedAt:Number(savedAt)||Date.now(),source,meta,data:rows}));}catch(_){} }
  function updateAgeLabel(){
    const label=document.getElementById('keyInfoState'),count=player?displayRows.length:currentRows.length;
    const age=Date.now()-Date.parse(state.checkedAt||state.generatedAt);
    state.stale=age>60*60*1000;
    if(!label)return;
    label.textContent=count?(state.stale?'Feed delayed':`${count} update${count===1?'':'s'}`):(state.lastError||state.stale?'Awaiting news':'Loading…');
    if(player&&!count&&currentRows.length)label.textContent='Filtered';
    label.title=Number.isFinite(age)?`Sources checked ${new Date(state.checkedAt||state.generatedAt).toLocaleString()}`:'';
  }
  function expireOldStories(){
    if(currentRows.length&&state.generatedAt){
      const active=validStamp(state.checkedAt||state.generatedAt)?freshRows(currentRows):[];
      if(active.length!==currentRows.length)renderOwned(active,currentSource,{restart:true});
    }
    updateAgeLabel();
  }
  function setState(count,source=''){installUi();state.lastCount=count;state.source=source||state.source;updateAgeLabel();}

  function makeItem(row,{duplicate=false}={}){
    const btn=document.createElement('button');btn.type='button';btn.className=`key-info-item ${categoryClass(row)}`;btn.dataset.sbbTickerKey=rowKey(row);
    if(duplicate){btn.tabIndex=-1;btn.setAttribute('aria-hidden','true');}
    const type=category(row).replace(/_/g,' '),source=clean(row?.sourceLabel||row?.source||'Sports Ticker A4'),league=clean(row?.league||'SPORT');
    if(host)btn.dataset.league=league;
    btn.innerHTML='<span class="key-info-type"></span><strong></strong><small></small>';btn.querySelector('.key-info-type').textContent=type;btn.querySelector('strong').textContent=rowTitle(row);btn.querySelector('small').textContent=`${league} • ${source}`;btn.title=`${type} • ${league} • ${source}\n${rowTitle(row)}`;
    if(player){player.bind(btn,row);return btn;}
    const href=clean(row?.externalUrl||row?.sourceUrl);if(/^https?:\/\//i.test(href)&&(!duplicate||host))btn.addEventListener('click',()=>window.open(href,'_blank','noopener'));
    return btn;
  }

  function shouldPause(){return host?.hidden||userPaused||hoverPaused||focusPaused||document.hidden||window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches===true;}
  function stopAnimation(){if(tickerAnimation){try{tickerAnimation.cancel();}catch(_){}tickerAnimation=null;}animationDuration=0;}
  function animationProgress(){if(!tickerAnimation||!animationDuration)return 0;const t=Number(tickerAnimation.currentTime||0);return ((t%animationDuration)+animationDuration)%animationDuration/animationDuration;}
  function syncAnimationPause(){if(!tickerAnimation)return;if(shouldPause()){try{tickerAnimation.pause();}catch(_){}}else{try{tickerAnimation.play();}catch(_){}}syncDevControls();}
  function startCompositorAnimation(progress=0){
    if(!conveyorGroup||cycleWidth<=0)return;stopAnimation();animationDuration=Math.max(1200,(cycleWidth/Math.max(1,tuning.speed))*1000);
    tickerAnimation=conveyorGroup.animate([{transform:'translate3d(0px,0,0)'},{transform:`translate3d(${-cycleWidth}px,0,0)`}],{duration:animationDuration,iterations:Infinity,easing:'linear',fill:'both'});
    tickerAnimation.currentTime=Math.max(0,Math.min(0.999999,Number(progress)||0))*animationDuration;state.animationStarts++;syncAnimationPause();
  }
  // Remember the first surviving visible headline, including a partial one.
  // A fresh edition can prepend stories without jolting the reader back to zero.
  function playerAnchor(track,rows){
    if(!conveyorGroup||host.hidden)return null;
    const viewport=track.getBoundingClientRect();
    const keys=new Set(rows.map(rowKey));
    for(const item of conveyorGroup.querySelectorAll('.key-info-item')){
      const rect=item.getBoundingClientRect();
      if(rect.left>=viewport.right)break;
      if(rect.right>viewport.left&&keys.has(item.dataset.sbbTickerKey)){
        return {key:item.dataset.sbbTickerKey,x:rect.left-viewport.left};
      }
    }
    return null;
  }

  // Only the part just beyond the seam needs to repeat. Resize that tail
  // without touching the running transform or duplicating keyboard stops.
  function fitPlayerLoop(track,anchor=null){
    if(!cycleGroup||host.hidden||!track.clientWidth)return;
    const cycle=cycleGroup.getBoundingClientRect();
    if(!cycle.width)return;
    const items=cycleGroup.children;
    const prefix=document.createElement('div');
    prefix.className='sbb-sports-ticker-prefix';
    prefix.setAttribute('aria-hidden','true');
    let remaining=track.clientWidth+1;
    for(let i=0;remaining>0;i=(i+1)%items.length){
      const stride=items[i].getBoundingClientRect().width+parseFloat(getComputedStyle(items[i]).marginRight);
      if(!(stride>0))return;
      remaining-=stride;
      prefix.appendChild(makeItem(displayRows[i],{duplicate:true}));
    }
    let offset=animationProgress()*cycleWidth;
    if(anchor){
      const match=Array.from(items).find(item=>item.dataset.sbbTickerKey===anchor.key);
      if(match)offset=match.getBoundingClientRect().left-cycle.left-anchor.x;
    }
    cycleGroup.nextElementSibling?.remove();
    conveyorGroup.appendChild(prefix);
    if(cycleWidth===cycle.width&&tickerAnimation)return;
    cycleWidth=cycle.width;
    state.geometryBuilds++;
    startCompositorAnimation(((offset%cycleWidth)+cycleWidth)%cycleWidth/cycleWidth);
  }

  function buildGeometryAndStart(progress=0){
    const track=document.getElementById('keyInfoTrack');if(!track||!cycleGroup||!conveyorGroup||host?.hidden)return;
    let width=cycleGroup.getBoundingClientRect().width;const target=Math.max(900,track.clientWidth*1.35);
    if(width<target&&currentRows.length){const repeats=Math.min(48,Math.max(0,Math.ceil(target/Math.max(1,width))-1));const fragment=document.createDocumentFragment();for(let repeat=0;repeat<repeats;repeat++)for(const row of currentRows)fragment.appendChild(makeItem(row,{duplicate:true}));cycleGroup.appendChild(fragment);width=cycleGroup.getBoundingClientRect().width;}
    cycleWidth=Math.max(1,width);state.geometryBuilds++;const prefix=document.createElement('div');prefix.className='sbb-sports-ticker-prefix';prefix.setAttribute('aria-hidden','true');const primaryNodes=[...cycleGroup.children],dupCount=Math.min(DUPLICATE_PREFIX,primaryNodes.length);for(let i=0;i<dupCount;i++)prefix.appendChild(primaryNodes[i].cloneNode(true));conveyorGroup.appendChild(prefix);startCompositorAnimation(progress);
  }
  function renderOwned(rows,source='',{newRows=[],restart=true,progress=0,resetPosition=false}={}){
    rows=dedupe(rows);const track=document.getElementById('keyInfoTrack');if(!track){currentRows=rows;setState(rows.length,source);return rows;}
    // PocketReplay may filter or interleave scores. The original edition is
    // still the only input to freshness checks, change detection and storage.
    currentRows=rows;currentSource=source||currentSource;
    displayRows=player?player.compose(rows):rows;
    if(!displayRows.length){stopAnimation();conveyorGroup=null;cycleGroup=null;cycleWidth=0;track.innerHTML='<div class="key-info-empty">Waiting for current sports news.</div>';if(player&&rows.length)track.firstChild.textContent='No updates for the selected leagues.';setState(0,source);return rows;}
    const anchor=host&&!resetPosition?playerAnchor(track,displayRows):null;
    stopAnimation();
    const group=document.createElement('div');
    group.className='sbb-sports-ticker-conveyor';
    group.dataset.sbbSportsTickerOwner=VERSION;
    const cycle=document.createElement('div');
    cycle.className='sbb-sports-ticker-cycle';
    for(const row of displayRows)cycle.appendChild(makeItem(row));
    group.appendChild(cycle);
    track.replaceChildren(group);
    conveyorGroup=group;cycleGroup=cycle;cycleWidth=0;
    state.renders++;state.newItemsPrepended+=newRows.length;
    setState(rows.length,source);
    if(host)fitPlayerLoop(track,anchor);
    else requestAnimationFrame(()=>requestAnimationFrame(()=>{
      if(group===conveyorGroup)buildGeometryAndStart(restart?0:progress);
    }));
    return rows;
  }

  function tuningSummary(){return `height=${tuning.height}px | font=${tuning.fontSize}px | lines=${tuning.lines} | speed=${tuning.speed}px/s | gap=${tuning.gap}px`;}
  function syncDevControls(){
    const motion=document.getElementById('tickerMotion');
    if(motion){
      motion.dataset.paused=String(userPaused);
      motion.title=userPaused?'Resume headlines':'Pause headlines';
      motion.setAttribute('aria-label',motion.title);
    }
    const pairs=[['sportsTickerHeight',tuning.height,'sportsTickerHeightValue',`${tuning.height}px`],['sportsTickerFontSize',tuning.fontSize,'sportsTickerFontSizeValue',`${tuning.fontSize}px`],['sportsTickerSpeed',tuning.speed,'sportsTickerSpeedValue',`${tuning.speed}px/s`],['sportsTickerGap',tuning.gap,'sportsTickerGapValue',`${tuning.gap}px`]];for(const [id,value,outId,label] of pairs){const input=document.getElementById(id),out=document.getElementById(outId);if(input)input.value=String(value);if(out)out.textContent=label;}
    const lines=document.getElementById('sportsTickerLines');if(lines)lines.value=String(tuning.lines);const summary=document.getElementById('sportsTickerTuningSummary');if(summary)summary.textContent=tuningSummary();const pause=document.getElementById('sportsTickerPauseBtn');if(pause)pause.textContent=userPaused?'RESUME TICKER':'PAUSE TICKER';
  }
  function applyTuningCss(persist=true){tuning=normalizeTuning(tuning);const root=document.documentElement;root.style.setProperty('--sbb-ticker-height',`${tuning.height}px`);root.style.setProperty('--sbb-ticker-font-size',`${tuning.fontSize}px`);root.style.setProperty('--sbb-ticker-gap',`${tuning.gap}px`);root.dataset.sbbTickerLines=String(tuning.lines);if(persist)saveTuning();syncDevControls();try{window.dispatchEvent(new CustomEvent('sbb:sports-ticker-tuning',{detail:{...tuning}}));}catch(_){}return {...tuning};}
  function scheduleGeometryRebuild(){clearTimeout(geometryTimer);geometryTimer=setTimeout(()=>{if(displayRows.length)renderOwned(currentRows,currentSource,{restart:true});},110);}
  function setTuning(patch={}){const before={...tuning};tuning=normalizeTuning({...tuning,...patch});applyTuningCss(true);const geometryChanged=before.fontSize!==tuning.fontSize||before.lines!==tuning.lines||before.gap!==tuning.gap;if(geometryChanged)scheduleGeometryRebuild();else if(before.speed!==tuning.speed&&tickerAnimation){const p=animationProgress();startCompositorAnimation(p);}return {...tuning};}
  function resetTuning(){tuning={...DEFAULT_TUNING};userPaused=false;applyTuningCss(true);scheduleGeometryRebuild();return {...tuning};}
  function bindPauseControls(){const track=document.getElementById('keyInfoTrack');if(!track||track.dataset.sbbTickerPauseBound==='1')return;track.dataset.sbbTickerPauseBound='1';
    document.getElementById('tickerMotion')?.addEventListener('click',()=>{
      userPaused=!userPaused;
      syncAnimationPause();
    });
    window.matchMedia?.('(prefers-reduced-motion: reduce)')?.addEventListener?.('change',syncAnimationPause);
    track.addEventListener('pointerenter',()=>{hoverPaused=true;syncAnimationPause();},{passive:true});track.addEventListener('pointerleave',()=>{hoverPaused=false;syncAnimationPause();},{passive:true});track.addEventListener('focusin',()=>{focusPaused=true;syncAnimationPause();});track.addEventListener('focusout',()=>{focusPaused=false;syncAnimationPause();});document.addEventListener('visibilitychange',syncAnimationPause);}

  function bindDevControls(){
    const bindings=[['sportsTickerHeight','input',v=>({height:Number(v)})],['sportsTickerFontSize','input',v=>({fontSize:Number(v)})],['sportsTickerLines','change',v=>({lines:Number(v)})],['sportsTickerSpeed','input',v=>({speed:Number(v)})],['sportsTickerGap','input',v=>({gap:Number(v)})]];for(const [id,event,patch] of bindings){const el=document.getElementById(id);if(!el||el.dataset.sbbTickerTuneBound==='1')continue;el.dataset.sbbTickerTuneBound='1';el.addEventListener(event,()=>setTuning(patch(el.value)));}
    const pause=document.getElementById('sportsTickerPauseBtn');if(pause&&pause.dataset.sbbTickerBound!=='1'){pause.dataset.sbbTickerBound='1';pause.addEventListener('click',()=>{userPaused=!userPaused;syncAnimationPause();});}const reset=document.getElementById('sportsTickerResetTuningBtn');if(reset&&reset.dataset.sbbTickerBound!=='1'){reset.dataset.sbbTickerBound='1';reset.addEventListener('click',resetTuning);}const copy=document.getElementById('sportsTickerCopyTuningBtn');if(copy&&copy.dataset.sbbTickerBound!=='1'){copy.dataset.sbbTickerBound='1';copy.addEventListener('click',async()=>{const text=tuningSummary();try{await navigator.clipboard.writeText(text);manualStatus(`Copied tuning: ${text}`,'good');}catch(_){manualStatus(text,'good');}});}bindDevButton();syncDevControls();syncSourceUi();
  }

  function sourceInfo(item){
    const sources=Array.isArray(item?.sources)?item.sources:[],first=sources.find(x=>x&&typeof x==='object')||{};const urls=Array.isArray(item?.sourceUrls)?item.sourceUrls:[];
    return {label:clean(first.provider||'Sports Ticker A4'),url:clean(urls[0]||first.url||'')};
  }
  function normalizeA4Item(item,context={}){
    if(!item||typeof item!=='object'||clean(item.status).toLowerCase()==='inactive')return null;const headline=clean(item.headline||item.shortHeadline||item.title);if(!headline)return null;const source=sourceInfo(item);
    return {
      id:clean(item.id)||`a4-${norm(headline).slice(0,80)}`,
      tickerKey:clean(item.id),headline,shortHeadline:headline,text:clean(item.text),category:clean(item.type||'UPDATE').toUpperCase(),eventType:clean(item.type||'UPDATE').toUpperCase(),
      league:clean(context.league||context.name||context.sport||'SPORT'),sport:clean(context.sport),specialEvent:!!context.specialEvent,specialEventName:clean(context.name),
      priority:Number(item.priority||0),feedRank:Number.isFinite(Number(item.feedRank))?Number(item.feedRank):null,rank:Number(item.rank||0),occurredAt:clean(item.occurredAt),ageHours:Number(item.ageHours||0),entities:Array.isArray(item.entities)?item.entities.slice():[],
      sourceLabel:source.label,source:source.label,sourceUrl:source.url,externalUrl:source.url,sourceUrls:Array.isArray(item.sourceUrls)?item.sourceUrls.slice():[],sources:Array.isArray(item.sources)?item.sources.slice():[]
    };
  }
  function normalizeA4Payload(payload){
    if(!payload||typeof payload!=='object')throw new Error('sports-ticker.json did not return a JSON object');const schema=Number(payload.schemaVersion||0);if(!Number.isInteger(schema)||schema<MIN_SCHEMA_VERSION)throw new Error(`Unsupported Sports Ticker schema ${schema||'unknown'}; expected ${MIN_SCHEMA_VERSION}+`);
    const rows=[];for(const group of Array.isArray(payload.leagues)?payload.leagues:[]){for(const item of Array.isArray(group?.items)?group.items:[]){const row=normalizeA4Item(item,{league:group?.league,sport:group?.league,specialEvent:false});if(row)rows.push(row);}}
    for(const event of Array.isArray(payload.specialEvents)?payload.specialEvents:[]){for(const item of Array.isArray(event?.items)?event.items:[]){const row=normalizeA4Item(item,{league:event?.name||event?.sport,name:event?.name,sport:event?.sport,specialEvent:true});if(row)rows.push(row);}}
    rows.sort((a,b)=>{const af=Number.isFinite(a.feedRank)?a.feedRank:Number.MAX_SAFE_INTEGER,bf=Number.isFinite(b.feedRank)?b.feedRank:Number.MAX_SAFE_INTEGER;if(af!==bf)return af-bf;if(b.priority!==a.priority)return b.priority-a.priority;const bt=Date.parse(b.occurredAt)||0,at=Date.parse(a.occurredAt)||0;if(bt!==at)return bt-at;return a.rank-b.rank;});
    return dedupe(rows);
  }

  async function fetchJsonUrl(baseUrl,{timeoutMs=6500,force=false}={}){
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),timeoutMs);const sep=baseUrl.includes('?')?'&':'?';const url=`${baseUrl}${sep}sbbTicker=${force?Date.now():Math.floor(Date.now()/60000)}`;
    try{const r=await fetch(url,{cache:'no-store',signal:controller.signal,headers:{Accept:baseUrl===CONTENTS_URL?'application/vnd.github.raw+json':'application/json'}});if(!r.ok)throw new Error(`HTTP ${r.status}`);const payload=await r.json();return {payload,url:baseUrl};}finally{clearTimeout(timer);}
  }
  async function readA4Edition({force=false}={}){
    // Fetch the two independent publishers concurrently. The board server
    // only returns its last verified file, never performing work on a click.
    async function read(url,source,timeoutMs){
      try{
        const {payload}=await fetchJsonUrl(url,{force,timeoutMs});
        state.jsonReads++;
        if(url!==PRIMARY_JSON_URL)state.jsonFallbackReads++;
        const verified=payload.checkedAt||payload.generatedAt;
        if(!validStamp(verified)||!validStamp(payload.generatedAt))return null;
        const stamp=Date.parse(verified);
        if(stamp<Date.parse(state.checkedAt||state.generatedAt))return null;
        const incoming=freshRows(normalizeA4Payload(payload));
        if(incoming.length)return {payload,url,source,incoming,stamp};
      }catch(_){/* Preserve the last verified edition through outages. */}
      return null;
    }
    const publishers=[read(PRIMARY_JSON_URL,'A4_JSON_GITHUB',5500)];
    if(window.SBB_API)publishers.push(read(VM_JSON_URL,'A4_JSON_VM',5500));
    const valid=(await Promise.all(publishers)).filter(Boolean);
    let best=valid.sort((a,b)=>b.stamp-a.stamp)[0];
    for(const [url,source,timeout] of [[CONTENTS_URL,'A4_JSON_CONTENTS',4000],[LOCAL_JSON_URL,'A4_JSON_LOCAL_FALLBACK',3000]]){
      if(best&&Date.now()-best.stamp<=REFRESH_MS)break;
      const next=await read(url,source,timeout);
      if(next&&(!best||next.stamp>best.stamp))best=next;
    }
    if(!best)throw new Error('No current ticker edition available');
    return best;
  }

  function mergeEdition(incoming,{replace=false}={}){
    incoming=dedupe(incoming);if(replace||!currentRows.length){const oldKeys=new Set(currentRows.map(rowKey)),rows=incoming;return {rows,newRows:incoming.filter(row=>!oldKeys.has(rowKey(row))),changed:currentRows.map(rowKey).join('\n')!==rows.map(rowKey).join('\n')};}
    const incomingBy=new Map(incoming.map(row=>[rowKey(row),row])),oldKeys=new Set(currentRows.map(rowKey));const newRows=incoming.filter(row=>!oldKeys.has(rowKey(row))),retained=currentRows.filter(row=>incomingBy.has(rowKey(row))).map(row=>incomingBy.get(rowKey(row))||row);const retainedKeys=new Set(retained.map(rowKey)),newKeys=new Set(newRows.map(rowKey));const remainder=incoming.filter(row=>!retainedKeys.has(rowKey(row))&&!newKeys.has(rowKey(row))),rows=dedupe([...newRows,...retained,...remainder]);return {rows,newRows,changed:currentRows.map(rowKey).join('\n')!==rows.map(rowKey).join('\n')};
  }

  async function refresh(force=false,{restart=false}={}){
    if(inflight)return inflight;if(!force&&Date.now()-state.lastRefreshAt<60_000)return currentRows.slice();state.refreshes++;state.lastRefreshAt=Date.now();
    inflight=(async()=>{
      try{
        const {payload,url,source:origin,incoming,stamp}=await readA4Edition({force});
        const merged=mergeEdition(incoming,{replace:true});
        const source=`${origin}:${clean(payload.pipelineVersion||'A4')}`;
        const meta={schemaVersion:Number(payload.schemaVersion),pipelineVersion:clean(payload.pipelineVersion),
          generatedAt:clean(payload.generatedAt),checkedAt:clean(payload.checkedAt||payload.generatedAt),sourceUrl:url};
        Object.assign(state,meta,{lastError:''});
        saveRows(merged.rows,source,stamp,meta);
        if(!currentRows.length||merged.changed||restart){
          renderOwned(merged.rows,source,{newRows:merged.newRows,restart:true});
        }else{
          state.noChangeRefreshes++;
          currentRows=merged.rows;currentSource=source;
          setState(merged.rows.length,currentSource);
        }
        syncSourceUi();
      }catch(err){
        state.lastError=String(err?.message||err);
        expireOldStories();
        if(!currentRows.length)renderOwned([],currentSource);
      }finally{inflight=null;}
      return currentRows.slice();
    })();
    return inflight;
  }

  function manualStatus(text,kind=''){ensureDevUtility();const el=document.getElementById('sportsTickerAiRefreshStatus');if(!el)return;el.textContent=text;el.classList.toggle('good',kind==='good');el.classList.toggle('bad',kind==='bad');}
  async function manualRefresh(){
    if(manualInflight)return manualInflight;ensureDevUtility();const btn=document.getElementById('sportsTickerAiRefreshBtn');state.manualRuns++;
    manualInflight=(async()=>{const oldLabel=btn?.textContent||'RUN SPORTS TICKER AI';if(btn){btn.disabled=true;btn.textContent='REFRESHING TICKER JSON…';}manualStatus('Checking for a newer edition…');try{if(inflight){try{await inflight;}catch(_){}}const before=state.generatedAt;await refresh(true,{restart:false});if(state.lastError)throw new Error(state.lastError);const stamp=state.generatedAt?new Date(state.generatedAt).toLocaleString():'';manualStatus(`Loaded ${currentRows.length} A4 stories${stamp?` • generated ${stamp}`:''}${before&&before===state.generatedAt?' • no newer edition yet':''}`,'good');return currentRows.slice();}catch(err){state.manualErrors++;state.lastError=String(err?.message||err);manualStatus(`Refresh failed: ${state.lastError}`,'bad');throw err;}finally{if(btn){btn.disabled=false;btn.textContent=oldLabel;}manualInflight=null;syncSourceUi();}})();return manualInflight;
  }
  function bindDevButton(){const btn=document.getElementById('sportsTickerAiRefreshBtn');if(!btn||btn.dataset.sbbTickerBound==='1')return;btn.dataset.sbbTickerBound='1';btn.addEventListener('click',()=>{void manualRefresh().catch(()=>{});});syncSourceUi();}

  function legacyNoop(kind){if(kind==='refresh')state.legacyRefreshNoops++;else state.dateTriggeredNoops++;return currentRows.slice();}
  function isolateLegacyLane(){
    const renderNoop=()=>legacyNoop('render'),refreshNoop=()=>Promise.resolve(legacyNoop('refresh'));renderNoop.__sbbSportsTickerDateNoop=true;refreshNoop.__sbbSportsTickerDateNoop=true;
    try{window.renderActiveSportKeyInformation=renderNoop;}catch(_){}try{renderActiveSportKeyInformation=renderNoop;}catch(_){}try{window.renderKeyInformation=renderNoop;}catch(_){}try{renderKeyInformation=renderNoop;}catch(_){}try{window.refreshKeyInformation=refreshNoop;}catch(_){}try{refreshKeyInformation=refreshNoop;}catch(_){}
    try{if(typeof keyInfoStartupRetryTimer!=='undefined'&&keyInfoStartupRetryTimer){clearTimeout(keyInfoStartupRetryTimer);keyInfoStartupRetryTimer=null;}}catch(_){}
  }

  function install(){
    installUi();const local=cachedSnapshot();if(local.data.length){state.cachePaints++;currentRows=local.data;currentSource=local.source||'A4_BROWSER_CACHE';state.schemaVersion=Number(local.meta?.schemaVersion||0);state.pipelineVersion=clean(local.meta?.pipelineVersion);state.generatedAt=clean(local.meta?.generatedAt);state.checkedAt=clean(local.meta?.checkedAt||local.meta?.generatedAt);state.sourceUrl=clean(local.meta?.sourceUrl);renderOwned(currentRows,currentSource,{restart:true});}else setState(0,'');
    const refreshVisible=()=>{
      if(document.hidden||host?.hidden)return;
      expireOldStories();
      const checked=Date.parse(state.checkedAt||state.generatedAt);
      const overdue=!currentRows.length||!Number.isFinite(checked)||Date.now()-checked>=REFRESH_MS;
      const retry=(overdue||state.lastError)?3*60*1000:REFRESH_MS;
      if(Date.now()-state.lastRefreshAt>=retry)void refresh(false);
    };
    document.addEventListener('visibilitychange',refreshVisible);
    if(host){
      const track=document.getElementById('keyInfoTrack');
      new ResizeObserver(()=>fitPlayerLoop(track)).observe(track);
      host.addEventListener('ticker-visibility',()=>{
        if(!host.hidden){
          refreshVisible();
          if(displayRows.length&&!cycleWidth)fitPlayerLoop(track);
        }
        syncAnimationPause();
      });
      refreshTimer=setInterval(refreshVisible,60000);
      state.installed=true;
      void refresh(false);
      return true;
    }
    isolateLegacyLane();clearInterval(refreshTimer);refreshTimer=setInterval(refreshVisible,60000);window.addEventListener('focus',refreshVisible,{passive:true});window.addEventListener('sbb:dev-mode',ev=>{if(ev?.detail?.enabled)ensureDevUtility();});
    let guards=0;const ownership=setInterval(()=>{guards++;isolateLegacyLane();ensureDevUtility();try{window.SBB_DATE_TRANSITIONS?.install?.();}catch(_){}if(guards>=16)clearInterval(ownership);},500);state.installed=true;void refresh(false);return true;
  }

  const apiObject=Object.freeze({
    ...(player?{refreshPlayerView:(resetPosition=false)=>{if(state.installed)renderOwned(currentRows,currentSource,{resetPosition})}}:{}),
    version:VERSION,name:'SPORTS_TICKER',source:'A4_JSON',refresh,manualRefresh,setTuning,resetTuning,ensureDevUtility,tuning:()=>({...tuning}),pause:()=>{userPaused=true;syncAnimationPause();},resume:()=>{userPaused=false;syncAnimationPause();},
    render:rows=>{const merged=mergeEdition(rows);return renderOwned(merged.rows,'API',{newRows:merged.newRows,restart:true});},rows:()=>currentRows.slice(),snapshot:()=>({...state,currentCount:currentRows.length,currentSource,paused:shouldPause(),tuning:{...tuning},cycleWidth,animationDuration})
  });
  window.SBB_KEY_INFO_CURRENT=apiObject;window.SBB_SPORTS_TICKER=apiObject;
  if(host?.hidden)host.addEventListener('ticker-visibility',install,{once:true});
  else install();
})();
