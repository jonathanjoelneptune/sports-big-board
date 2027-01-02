'use strict';
// Layer viewer preferences over the verified ticker edition. No score or
// personal preference is written into the main board's shared news cache.
(() => {
  const track=$('keyInfoTrack'), engine=()=>window.SBB_SPORTS_TICKER;
  const reapply=()=>engine()?.refreshPlayerView(true);
  const allSports=new Set(['NBA','NFL','MLB','NHL','MLS','EPL','NCAAF']);
  const knownScores=new Map(), alerts=new Map();
  let muted=new Set(), includeScores=preference('ticker.games','1')==='1', choices;
  try{
    const list=JSON.parse(preference('ticker.muted','[]'));
    if(Array.isArray(list))muted=new Set(list.filter(name=>typeof name==='string'));
  }catch(_){}
  for(const name of muted)allSports.add(name);

  // Only today's actual score records open the box score. A city name or a
  // phrase in a headline never identifies a game or its stats provider.
  function scores(slate,date){
    const today=day(), fresh=slate.filter(g=>g.date===today);
    const changedDay=knownScores.size&&knownScores.values().next().value.date!==today;
    if(!fresh.length&&date!==today&&!changedDay)return;
    const next=new Map();
    let changed=!!changedDay;
    for(const g of fresh){
      allSports.add(g.league);
      const was=knownScores.get(g.key);
      if(g.final&&was&&!was.final)alerts.set(g.key,Date.now()+30*60000);
      if(!was||g.x!==was.x||g.y!==was.y||g.status!==was.status||g.final!==was.final||g.live!==was.live)changed=true;
      next.set(g.key,g);
    }
    changed ||= next.size!==knownScores.size;
    knownScores.clear();
    for(const [key,g] of next)knownScores.set(key,g);
    if(changed&&includeScores)engine()?.refreshPlayerView();
  }

  function favoriteNews(row,favorites){
    const words=' '+String(row.headline||row.shortHeadline||row.title||'').toLowerCase().replace(/[^a-z0-9]+/g,' ')+' ';
    return favorites.some(team=>{
      if(team.league!==row.league)return false;
      const name=team.name.toLowerCase().trim(), nickname=name.split(' ').pop();
      return [name,team.short,nickname].some(alias=>alias?.length>=3&&words.includes(' '+alias.toLowerCase()+' '));
    });
  }
  function compose(news){
    highlight.disconnect();
    const now=Date.now(), today=day(), favorites=window.PocketLife?.favorites()||[];
    for(const [key,until] of alerts)if(until<=now)alerts.delete(key);
    const articles=[], results=[];
    for(const row of news){
      if(row.league)allSports.add(row.league);
      if(muted.has(row.league))continue;
      const breaking=row.category==='BREAKING'&&Date.parse(row.occurredAt)>now-30*60000;
      articles.push({...row,hot:breaking,preferred:favoriteNews(row,favorites)});
    }
    if(includeScores)for(const g of knownScores.values()){
      if(g.date!==today||muted.has(g.league)||(!g.live&&!g.final)||!g.x||!g.y)continue;
      const headline=[g.shortAway,g.x,'·',g.shortHome,g.y,'·',g.final?'Final':g.status].join(' ');
      results.push({id:'score:'+g.key,headline,league:g.league,category:g.final?'RESULT':'LIVE',
        sourceLabel:'Box score',game:g,hot:alerts.has(g.key),preferred:!!window.PocketLife?.favorite(g)});
    }
    if(choices?.isConnected)renderSports();
    // Keep original editorial order within each group. Never let a full slate
    // of games crowd out the day's headlines.
    const items=[];
    for(const test of [r=>r.hot,r=>!r.hot&&r.preferred,r=>!r.hot&&!r.preferred]){
      const stories=articles.filter(test),games=results.filter(test);
      for(let i=0;i<games.length||i*3<stories.length;i++){
        items.push(...stories.slice(i*3,i*3+3));
        if(games[i])items.push(games[i]);
      }
    }
    return items;
  }

  function settings(container){
    const group=make('div','');
    group.className='ticker-preferences';
    const tuning=engine().tuning();
    for(const [key,label,min,max,unit] of [['speed','Speed',4,60,' px/s'],['fontSize','Text size',14,24,' px']]){
      const line=make('label',''),value=make('output',tuning[key]+unit);
      const input=document.createElement('input');
      Object.assign(input,{type:'range',min,max,step:key==='speed'?0.5:1,value:tuning[key]});
      input.setAttribute('aria-label','Ticker '+label.toLowerCase());
      input.oninput=()=>{
        value.value=input.value+unit;
        engine().setTuning({[key]:Number(input.value)});
      };
      line.append(make('span',label),input,value);
      group.append(line);
    }
    const score=make('label','Show live and final scores');
    const toggle=document.createElement('input');
    toggle.type='checkbox';toggle.checked=includeScores;
    toggle.onchange=()=>{
      includeScores=toggle.checked;
      save('ticker.games',includeScores?'1':'0');
      reapply();
    };
    score.append(toggle);
    choices=make('div','');
    choices.setAttribute('role','group');
    choices.setAttribute('aria-label','Ticker leagues');
    group.append(score,choices);
    container.replaceChildren(group);
    renderSports();
  }

  function renderSports(){
    for(const league of [...allSports].sort()){
      if([...choices.children].some(child=>child.textContent===league))continue;
      const button=make('button',league);
      button.type='button';
      button.setAttribute('aria-pressed',String(!muted.has(league)));
      button.onclick=()=>{
        if(!muted.delete(league))muted.add(league);
        if([...allSports].every(l=>muted.has(l)))muted.delete(league);
        save('ticker.muted',JSON.stringify([...muted]));
        button.setAttribute('aria-pressed',String(!muted.has(league)));
        reapply();
      };
      choices.append(button);
    }
  }

  // Pointer movement changes the existing animation clock. Hover, explicit
  // pause, focus and reduced motion remain under the ticker engine's control.
  track.addEventListener('keydown',event=>{if(event.code==='Space')event.stopPropagation()});
  const reduced=matchMedia('(prefers-reduced-motion: reduce)');
  let drag=null,ignoreClickUntil=0;
  track.addEventListener('pointerdown',event=>{
    if(event.button||!event.isPrimary||reduced.matches)return;
    const animation=track.querySelector('.sbb-sports-ticker-conveyor')?.getAnimations()[0];
    if(!animation)return;
    const {animationDuration,cycleWidth}=engine().snapshot();
    if(!cycleWidth||!animationDuration)return;
    drag={id:event.pointerId,x:event.clientX,animation,time:animation.currentTime,animationDuration,cycleWidth,moved:false};
    ignoreClickUntil=0;
    event.stopPropagation();
  });
  track.addEventListener('mousedown',event=>{if(!event.button)event.preventDefault()});
  track.addEventListener('pointermove',event=>{
    event.stopPropagation();
    if(!drag||drag.id!==event.pointerId)return;
    const distance=event.clientX-drag.x;
    if(!drag.moved&&Math.abs(distance)<7)return;
    if(!drag.moved){drag.moved=true;track.setPointerCapture(event.pointerId)}
    const {time,animation,animationDuration:period,cycleWidth}=drag;
    animation.currentTime=((time-distance*period/cycleWidth)%period+period)%period;
    event.preventDefault();
  });
  function release(event){
    if(!drag||drag.id!==event.pointerId)return;
    if(drag.moved)ignoreClickUntil=performance.now()+450;
    drag=null;
  }
  for(const type of ['pointerup','pointercancel'])track.addEventListener(type,release);
  track.addEventListener('lostpointercapture',event=>{if(event.target===track)release(event)});
  track.addEventListener('pointerleave',event=>{if(!track.hasPointerCapture(event.pointerId))release(event)});

  // Animate once as an update enters view, even on a long feed or a seam.
  const shown=new Map();
  const highlight=new IntersectionObserver(entries=>{
    for(const {target,isIntersecting} of entries){
      if(!isIntersecting)continue;
      highlight.unobserve(target);
      const key=target.dataset.sbbTickerKey;
      if(!target.isConnected)continue;
      if(!shown.has(key))shown.set(key,Date.now()+7000);
      if(shown.size>300)shown.delete(shown.keys().next().value);
      const left=shown.get(key)-Date.now();
      if(left>0){
        target.classList.add('ticker-alert');
        setTimeout(()=>target.classList.remove('ticker-alert'),left);
      }
    }
  },{root:track});
  function bind(button,row){
    button.setAttribute('aria-haspopup','dialog');
    if(row.game)button.dataset.gameKey=row.game.key;
    if(row.hot)highlight.observe(button);
    button.addEventListener('click',event=>{
      if(event.detail&&performance.now()<ignoreClickUntil)return;
      const target=event.detail?desk:button;
      if(row.game)openStats(row.game,target);
      else openStory(row,target);
    });
  }

  function sourceUrl(row){
    try{
      const url=new URL(row.sourceUrl||row.externalUrl);
      if(url.protocol==='https:'&&!url.username&&!url.password)return url;
    }catch(_){}
    return null;
  }

  // An exact public ESPN article may offer more than the edition's brief.
  // Parse in an inert template and copy only paragraph text into the reader.
  async function fullStory(url,signal){
    const id=url?.origin==='https://www.espn.com'&&url.pathname.match(/\/story\/_\/id\/(\d{1,12})(?:\/|$)/)?.[1];
    if(!id)return null;
    const response=await fetch('https://now.core.api.espn.com/v1/sports/news/'+id,{
      signal:AbortSignal.any([signal,AbortSignal.timeout(7000)]),credentials:'omit',redirect:'error',priority:'low'
    });
    if(!response.ok)return null;
    const data=await response.json();
    const article=Array.isArray(data?.headlines)&&data.headlines.find(item=>String(item?.id)===id);
    if(article?.premium!==false||article.syndicatable===false||article.revoked||article.disabled||
       typeof article.story!=='string'||article.story.length>500000)return null;
    const html=document.createElement('template');
    html.innerHTML=article.story;
    for(const node of html.content.querySelectorAll('script,style,iframe,object,svg,template'))node.remove();
    const paragraphs=[...html.content.querySelectorAll('p')].map(p=>p.textContent.trim()).filter(Boolean);
    return paragraphs.length?{title:article.headline,author:article.byline||article.source,paragraphs}:null;
  }

  function openStory(row,target){
    const panel=document.createElement('dialog'),source=sourceUrl(row);
    panel.id='ticker-story';panel.setAttribute('aria-labelledby','ticker-headline');
    const header=make('header',''),close=make('button','');
    close.innerHTML=icon('<path d="m6 6 12 12M6 18 18 6"/>');
    close.setAttribute('aria-label','Close story');
    close.onclick=()=>panel.close();
    const stamp=Date.parse(row.occurredAt);
    const date=Number.isFinite(stamp)?new Date(stamp).toLocaleString(undefined,{dateStyle:'medium',timeStyle:'short'}):'';
    header.append(make('b',row.league),make('span',date),close);
    const title=make('h2',row.headline),article=make('article','');
    title.id='ticker-headline';
    if(row.text&&row.text!==row.headline)article.append(make('p',row.text));
    const provider=row.sourceLabel||row.source||source?.hostname||'Sports ticker';
    const credit=make('p',provider),status=make('p','Loading story…');
    status.role='status';
    panel.append(header,title,credit,article,status);
    if(source){
      const copy=make('button','Copy source link');
      copy.onclick=async()=>{
        try{await navigator.clipboard.writeText(source.href);copy.textContent='Link copied'}
        catch(_){copy.replaceWith(make('p',source.href))}
      };
      panel.append(copy);
    }
    const request=new AbortController();
    panel.onkeydown=event=>event.stopPropagation();
    panel.onclick=event=>{
      if(event.target!==panel)return;
      const rect=panel.getBoundingClientRect();
      if(event.clientX<rect.left||event.clientY<rect.top)panel.close();
    };
    panel.onclose=()=>{
      request.abort();
      panel.remove();
      (target.isConnected?target:desk).focus({preventScroll:true});
    };
    desk.append(panel);
    panel.showModal();
    close.focus({preventScroll:true});
    fullStory(source,request.signal).catch(()=>null).then(story=>{
      if(!panel.open)return;
      if(!story){status.textContent='Only the ticker brief is available.';return}
      status.remove();
      if(story.title)title.textContent=story.title;
      if(story.author&&story.author!==provider)credit.textContent=story.author+' · '+provider;
      article.replaceChildren(...story.paragraphs.map(p=>make('p',p)));
    });
  }
  window.PocketTicker=Object.freeze({settings,reapply,scores,compose,bind});
})();
