'use strict';
// node cloud/github-pages/test_pocket_news.js .pages-dist
// Keep manual browsing independent from TV's editorial choices.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const root=path.resolve(process.argv[2]||'.pages-dist');
const env={URL,window:{}};
for(const name of ['espn.js','tv-news.js']){
  const file=path.join('ui/pocketreplay',name);
  vm.runInNewContext(fs.readFileSync(path.join(root,file),'utf8'),env,{filename:file});
}
const {news,top,game}=env.window.PocketNews;
const now=Date.parse('2027-01-02T20:00:00Z'),day=86400000;
const factual={kind:'espn',source:'SportsCenter',published:now-1800000,seconds:74,
  title:'Details of the George Pickens trade to Dallas'};
for(const title of [
  factual.title,
  'Cowboys trade George Pickens to Miami for two draft picks',
  'Packers acquire WR in trade with New York',
  'Dallas re-signs George Pickens to three-year deal',
  'Padres agree to terms with reliever',
  'Seahawks reach agreement on contract extension',
  'Latest on the NHL playoff picture',
  'AFC playoff seeding and clinching scenarios',
  'What the updated standings mean in the AL wild-card race',
  'Chargers clinch playoff berth',
  'Injury update on Dak Prescott',
  'George Pickens ruled out for Sunday',
  'Quarterback suffers season-ending knee injury',
  'Starter tore his ACL on Monday',
  'Starter suffers Grade 3 ankle sprain',
  'Cubs shortstop will miss six weeks',
  'Guard cleared to return after concussion',
  'Lakers place starter on injured reserve'
])assert(news({...factual,title},now),title);

for(const title of [
  'Should the Cowboys sign George Pickens next year?',
  'Should Dak Prescott play for another team?',
  'Would the Cowboys be better without Prescott after his injury update?',
  'Trade details if Dallas lands its dream signing',
  'Dak Prescott trade to Las Vegas makes sense',
  'Debating whether the Cowboys trade George Pickens to another team',
  'Trade rumors as deadline approaches',
  'Why the Cowboys want to trade for a receiver',
  'Proposed trade sends Prescott to Washington',
  'George Pickens asks to be traded to the Bills',
  'Dallas pushing for a trade to acquire a quarterback',
  'Ideal landing spots for the veteran guard',
  'Predicting the playoff picture',
  'Injury report and our fantasy picks',
  'Latest playoff picture: Who wins the Super Bowl?',
  'Head coach says the club has not signed a new winger',
  'Signs of trouble for Dallas',
  'Dak Prescott sends the Cowboys to OT',
  'Durant sends the game to overtime',
  'Signs of progress for George Pickens',
  'Players fired up about the big game',
  'Revisiting the trade details from three years ago',
  'Teams most likely to miss the playoffs',
  'The top QB in the league',
  'Short studio discussion',
  'NBA Nightly Recap',
  ''
])assert.equal(news({...factual,title},now),false,title);
for(const patch of [
  {kind:'studio'},{kind:'commentary'},{clip:{}},{episode:{}},{published:now+1000},
  {published:now-day-1},{published:null},{seconds:14},{seconds:181},{seconds:Infinity},
  {description:'Should the Cowboys sign George Pickens next season?'},
  {description:'The panel debates where Dak Prescott should play.'}
])assert.equal(news({...factual,...patch},now),false,JSON.stringify(patch));
assert(news({...factual,published:now-day,seconds:180},now));
assert(!news(null,now));
for(const title of [
  '76ERS at BUCKS | FULL GAME HIGHLIGHTS | January 1, 2027',
  'Will Smith sends the game to extra innings',
  'George Pickens makes a spectacular catch',
  'Maye finds his favorite target on a short slant',
  'Dallas Cowboys vs. Washington Commanders game recap',
  'Leeds United vs Everton 3-1 All Goals & Extended Highlights | Premier League 2026/27',
  'Oliver Moore lights the lamp for Blackhawks',
  'A pick-six ties it late',
  'Jake Oettinger makes the save of the night',
  'Will Smith hits a walk-off homer!',
  'Chargers vs. Raiders: Game Highlights'
])assert(game({title,mediaScope:'GAME',mediaIntent:'OTHER'}),title);
for(const patch of [
  {title:'Could Brighton finish second in the Premier League?'},
  {title:'Why Ogden can’t rule out Rashford leaving Man Utd in January'},
  {title:'Dallas analysis with Dan Orlovsky'},
  {title:'Game highlights',mediaIntent:'ANALYSIS',recapTier:'green'},
  {title:'Lively Leeds leap into top four | Premier League Update'},
  {title:'Short clip',description:'The panel debates whether Brighton can finish second'},
  {title:'What went wrong',mediaIntent:'POST_GAME_INTERVIEW'},
  {title:'Conference Finals preview'},
  {title:'George Pickens signs contract extension'},
  {title:'Who should sign George Pickens next year?'},
  {title:'NHL top 10 saves this season'},
  {title:'Top plays from last night'},
  {title:'NBA Nightly Recap'},
  {title:'Full game'},
  {title:'Podcast with the players'},
  {title:'Breaking news: Cowboys acquire Pickens'},
  {collectionKind:'BEST_SAVES'},{mediaScope:'DAY_LEAGUE'}
])assert.equal(game({mediaScope:'GAME',...patch}),false,JSON.stringify(patch));
assert(game({mediaScope:'GAME',verifiedPlayable:true}));
assert(!game(null));
const plays={kind:'top',collection:'TOP_PLAYS',title:'Best plays',seconds:67};
for(const [collection,title] of [['TOP_PLAYS','Best plays'],['TOP_PLAYS','Pick-six at the buzzer'],
  ['BEST_GOALS','Goal of the night'],['BEST_SAVES','Top 10 saves']]){
  assert(top({...plays,collection,title}),title);
}
for(const patch of [{seconds:0},{seconds:361},{seconds:undefined},{kind:'studio'},{episode:{}},
  {collection:'DAILY_RECAP'},{title:'NBA Nightly Recap'},{title:'Full show: best plays'},
  {title:'Playoff picture reaction'},{title:'Team injury report'},{title:'Who should Dallas sign?'},{title:'Postgame interview'}])
  assert.equal(top({...plays,...patch}),false,JSON.stringify(patch));
const video={source:'espn',id:42,syndicatable:true,premium:false,duration:104,
  deviceRestrictions:{type:'whitelist',devices:['desktop']},categories:[{type:'series',description:'NFL Live'}],
  headline:'Cowboys injury report',description:'Should Dak Prescott play for another team?',
  originalPublishDate:new Date(now-1200000).toISOString(),
  timeRestrictions:{embargoDate:new Date(now-day).toISOString(),expirationDate:new Date(now+day).toISOString()},
  links:{source:{href:'https://espnmedia-cdn.akamaized.net/espn/media/qb.mp4'}}};
const listed=env.window.PocketESPN.match(video,now);
assert(listed,'Eligible ESPN media remains manually selectable');
assert(!news(listed,now),'Description disqualifies a neutral-looking studio title');
assert(news(env.window.PocketESPN.match({...video,description:'Latest team medical report.'},now),now));
console.log('PASS TV current news, speculation exclusions, top plays and unchanged manual ESPN eligibility');
