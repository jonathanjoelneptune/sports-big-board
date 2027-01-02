'use strict';
// Editorial gates for automatic TV only. Shows keeps the full provider list.
// A description can disqualify a misleading headline, never promote a generic
// studio conversation. Rights and source checks still belong to PocketShows.
(() => {
  const normalize=value=>typeof value==='string'?value.normalize('NFKC').toLowerCase()
    .replace(/[’‘]/g,"'").replace(/[‐‑‒–—]/g,'-').replace(/\s+/g,' ').trim():'';
  const excluded=[
    /\b(?:should|would|could|might|maybe|if|hypothetical|potential|possibly|wish list|dream|ideal|best fit|better fit|destinations?|landing spots?|needs? to|ought to)\b/,
    /\b(?:rumou?rs?|speculat\w*|predict\w*|projection\w*|mock drafts?|trade (?:ideas?|targets?|proposals?|talks?|demands?|requests?)|proposed trade|linked to|expected to|interested in|eyeing|considering|in (?:talks|discussions)|close to a deal|nearing a deal|set to sign)\b/,
    /\b(?:wants? to|hopes? to|looking to|plans? to|asking for|asks? to be|asked to be|requests? a trade|seeks? a trade|push(?:es|ing)? for a trade|likely to)\b/,
    /\b(?:debates?|debating|makes? sense|hot takes?|overreact\w*|what's next|next (?:year|season|team)|another team|move on from|winners? and losers?|won the trade|power rankings?|bold takes?|buy or sell|trade grades?)\b/,
    /\b(?:fantasy|betting|odds|our picks|best bets|parlay|full (?:show|episode|game)|nightly recap|press conference|podcast|highlights of the season|throwback|revisiting|looking back|years? ago)\b/
  ];
  const medical=[
    /\b(?:injury (?:updates?|report|news|status)|injured reserve|concussion protocol|ruled out|sidelined|out for (?:the )?(?:season|year)|cleared to (?:play|return)|returns? from (?:an? )?injury)\b/,
    /\b(?:suffers?|suffered|sustains?|sustained|diagnosed with|out with|undergoes|underwent|misses|leaves|exits|out due to)\b.{0,65}\b(?:injur\w*|tear|torn|fracture\w*|strain|sprain|surgery|concussion|acl|achilles)\b/,
    /\b(?:tears?|tore|ruptures?|ruptured)\b.{0,25}\b(?:acl|achilles|mcl|meniscus|ucl)\b/,
    /\b(?:will miss|to miss|out for)\b.{0,45}\b(?:days?|weeks?|months?|games?|remainder|rest of|season opener)\b/
  ];
  const transactions=[
    /\b(?:agrees?|agreed) to (?:terms|(?:a |an )?(?:\S+ ){0,5}(?:deal|extension|contract))\b/,
    /\b(?:reach(?:es|ed)? (?:a |an )?(?:deal|agreement)|(?:re-?)?signs(?! of\b)|(?:re-?)?signed|waived|waives|released|releases|fired(?! up\b)|hires|hired)\b/,
    /\b(?:traded to|trades? for|trades? away|acquir(?:e|es|ed))\b|\b(?:trade|trades|traded)\b.{1,60}\bto\b/,
    /\b(?:send|sends|sent)\b.{1,75}\bin (?:exchange for|a trade)\b/,
    /\b(?:completed|finalized|confirmed|official|announced) trade\b|\btrade (?:details|is official|confirmed|completed|finalized)\b|\bdetails (?:of|on) (?:the )?.{0,60}\btrade\b/
  ];
  const standings=[
    /\b(?:playoff|postseason|wild[- ]card|play-in|division|title) (?:picture|standings|race|implications|seeding|scenarios|tiebreakers?|berth|update)\b/,
    /\b(?:clinching scenarios?|clinch(?:ed|es)?|eliminated from (?:the )?(?:playoffs|postseason)|playoff bracket|updated standings|secures? (?:the )?(?:no\.? \d+|top) seed)\b/
  ];
  const factual=[...medical,...transactions,...standings];
  const unsuitable=text=>excluded.some(rule=>rule.test(text));

  function news(item,now=Date.now()){
    if(item?.kind!=='espn'||item.episode||item.clip||!Number.isFinite(item.published)||
       !(now>=item.published&&now-item.published<=86400000)||
       !(item.seconds>=15&&item.seconds<=180))return false;
    const title=normalize(item.title);
    if(/^(?:who|will|what if|imagine|why not|why trade|here's why|trade for)\b/.test(title))return false;
    if(!title||title.includes('?')||unsuitable(title)||unsuitable(normalize(item.description)))return false;
    if(/\b(?:not|never|denies|denied|declines?|won't|hasn't|isn't|didn't|no deal)\b/.test(title))return false;
    return factual.some(rule=>rule.test(title));
  }

  // A trusted event ID ties a video to a game, but ESPN also attaches
  // previews and studio discussions to the event. Exclude them even when
  // the upstream tier says GREEN. Do not use the broader news exclusions
  // here. "Will Smith", "pick-six" and "full game highlights" are valid.
  const wrongIntent=/(?:^| )(?:analysis|news|discussion|debate|preview|prediction|interview|podcast|studio|reaction|compilation|roundup|top plays|best goals|best saves|press conference|pregame|postgame show)(?: |$)/;
  const studio=[
    /\b(?:analysis|debates?|debating|discussion|discuss(?:es|ing)?|podcasts?|predictions?|previews?|rumou?rs?|speculation|hot takes?|talk show|studio show|pregame|postgame show|press conference|interview|reaction|reacts? to|weighs? in)\b/,
    /\b(?:injury (?:report|updates?|news)|breaking news|transfer (?:news|window)|trade (?:news|deadline|talks?|proposals?)|playoff picture|power rankings|betting|odds|fantasy football|landing spots?|rule out|next (?:team|season|year))\b/,
    /\b(?:should|would|could|might|ought to|needs? to|what if|where will|how will|expected to|set to|best fit|ideal fit|move on from)\b/,
    /\b(?:nba nightly recap|premier league update|fastcast|daily roundup|all games|around the league|best of the (?:week|month|season|night)|goals of the (?:week|month|season)|compilation|full (?:show|episode)|top (?:\d+ |ten )?(?:plays|goals|saves|dunks|moments))\b/
  ];
  function game(item){
    if(!item||(item.mediaScope&&item.mediaScope!=='GAME')||item.collectionKind||item.hostedEpisode)return false;
    if([item.mediaIntent,item.programType].some(t=>wrongIntent.test(normalize(t).replace(/[-_]+/g,' '))))return false;
    const title=normalize(item.title);
    if(studio.some(rule=>rule.test(title)))return false;
    if(/\b(?:full game|full match|game replay|match replay)\b/.test(title)&&!/\b(?:recap|highlights?|condensed)\b/.test(title))return false;
    if(/\b(?:recap|highlights?|game summary|match summary|condensed game)\b/.test(title))return true;
    if(/^(?:why |who will |(?:will|can|is|are) .+\?)/.test(title))return false;
    const description=normalize(item.description);
    if(/\b(?:debates?|debating|discuss(?:es|ing)? whether|speculat\w*|rumou?rs?|trade proposals?|talks? about|breaks? down why|should)\b/.test(description))return false;
    return !factual.some(rule=>rule.test(title));
  }

  function top(item){
    if(item?.kind!=='top'||item.episode||item.clip||!(item.seconds>=1&&item.seconds<=360)||
       !['TOP_PLAYS','BEST_GOALS','BEST_SAVES'].includes(item.collection))return false;
    const title=normalize(item.title);
    return !!title&&!unsuitable(title)&&!factual.some(rule=>rule.test(title))&&
      !/\b(?:recaps?|game highlights|interviews?|reactions?|preview|analysis|roundtable|postgame|pregame|trade deadline)\b/.test(title);
  }
  window.PocketNews=Object.freeze({news,top,game});
})();
