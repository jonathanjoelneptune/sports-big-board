/* Hosted recaps use the board's player only when the catalog supplies playback evidence. */
(() => {
  'use strict';
  if (window.SBB_HOSTED_ROUNDUPS) return;

  const byId = id => document.getElementById(id);
  const make = (tag, className, text) => {
    const node = document.createElement(tag);
    node.className = className;
    if (text != null) node.textContent = text;
    return node;
  };
  const day = date => new Date(date + 'T12:00:00Z');
  const shift = (date, delta) => new Date(+day(date) + delta * 86400000).toISOString().slice(0, 10);
  const calendar = new Intl.DateTimeFormat(undefined, {month:'short', day:'numeric', year:'numeric', timeZone:'UTC'});
  const label = date => Number.isFinite(+day(date)) ? calendar.format(day(date)) : '';
  function timecode(seconds) {
    return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
      .slice(seconds < 3600 ? 1 : 0).map((n, i) => i ? String(n).padStart(2, '0') : n).join(':');
  }

  const sourceId = e => e.provider === 'MLB' ? 'mlb:' + e.mediaId : e.youtubeId;
  // Never expose a raw stream as a link. MLB.com opens the full official
  // episode. For YouTube rebuild the timestamped link, dropping extras.
  function destination(episode, chapter) {
    if (episode.provider === 'MLB') return window.SBB_CHAPTER_REVIEW?.isFastCast?.(episode,chapter) ? episode.url : '';
    const id = episode.youtubeId;
    const start = chapter ? chapter.startSeconds : 0;
    if (!/^[\w-]{11}$/.test(id) || !Number.isSafeInteger(start) || start < 0) return '';
    try {
      const source = new URL((chapter || episode).url);
      if (source.origin !== 'https://www.youtube.com' || source.pathname !== '/watch' ||
          source.searchParams.get('v') !== id || source.username || source.password) return '';
      return 'https://www.youtube.com/watch?v=' + id + (chapter ? '&t=' + start + 's' : '');
    } catch (_) { return ''; }
  }

  function mount() {
    const filters = byId('scoreFilters');
    if (!filters || byId('sbbRoundupsBtn')) return;
    const trigger = make('button', '', 'Roundups');
    trigger.id = 'sbbRoundupsBtn';
    trigger.type = 'button';
    trigger.setAttribute('aria-haspopup', 'dialog');
    trigger.setAttribute('aria-controls', 'sbbRoundupsDialog');
    trigger.setAttribute('aria-expanded', 'false');
    const all = filters.querySelector('[data-score-filter="ALL"]');
    if (all) all.after(trigger);
    else filters.prepend(trigger);
    // The board measures its fixed header before this script runs. At phone
    // widths the league row wraps below the date and needs a second measurement.
    if (typeof syncStickyHeaderHeight === 'function') syncStickyHeaderHeight();

    const panel = make('dialog', 'sbb-roundups');
    panel.id = 'sbbRoundupsDialog';
    panel.setAttribute('role', 'dialog'); // Also scopes the board's controller navigation.
    panel.setAttribute('aria-labelledby', 'sbbRoundupsTitle');
    panel.innerHTML = `
      <header class="ru-head">
        <div><div class="ru-eyebrow">Hosted shows</div><h2 id="sbbRoundupsTitle">Roundups</h2></div>
        <button type="button" id="sbbRoundupsClose" aria-label="Close roundups">×</button>
      </header>
      <div class="ru-filters">
        <div class="ru-period" role="group" aria-label="Browse roundups">
          <button type="button" data-roundups-period="day" aria-pressed="true">Daily</button>
          <button type="button" data-roundups-period="week" aria-pressed="false">Weekly</button>
          <button type="button" data-roundups-period="commentary" aria-pressed="false">Commentary</button>
        </div>
        <select id="sbbRoundupsLeague" aria-label="League">
          <option value="ALL">All leagues</option><option>NFL</option><option>NBA</option>
          <option>NHL</option><option>MLB</option><option>MLS</option><option>EPL</option><option>NCAAF</option>
        </select>
        <div class="ru-date">
          <button type="button" id="sbbRoundupsPrev" aria-label="Previous day">‹</button>
          <input id="sbbRoundupsDate" aria-label="Show date" type="date" required>
          <button type="button" id="sbbRoundupsNext" aria-label="Next day">›</button>
        </div>
        <button type="button" id="sbbRoundupsRecent" aria-pressed="false">Recent shows</button>
      </div>
      <div class="ru-find" hidden>
        <input type="search" id="ruSearch" autocomplete="off" placeholder="Find a team or show" aria-label="Find a team or show">
        <button type="button" id="ruPackages" aria-pressed="false" hidden>Include highlights</button>
        <button type="button" id="ruApproved" aria-pressed="false">Gold only</button>
      </div>
      <div class="ru-body">
        <p id="sbbRoundupsStatus" role="status" aria-live="polite" aria-atomic="true"></p>
        <div id="sbbRoundupsResults"></div>
      </div>`;
    (filters.closest('.top-nav-header') || document.body).append(panel);

    const date = byId('sbbRoundupsDate'), league = byId('sbbRoundupsLeague');
    const prev = byId('sbbRoundupsPrev'), next = byId('sbbRoundupsNext');
    const recent = byId('sbbRoundupsRecent'), status = byId('sbbRoundupsStatus');
    const results = byId('sbbRoundupsResults');
    const toggles = [...panel.querySelectorAll('[data-roundups-period]')];
    const search = byId('ruSearch'), approved = byId('ruApproved');
    const packages = byId('ruPackages');
    const findBar = panel.querySelector('.ru-find');
    let period = 'day', latest = false, ticket = 0, segments = [], partial = false, gathering = false;
    const activeFilter = () => toggles.find(btn => btn.dataset.roundupsPeriod === period);
    const clipKey = (e,c) => [sourceId(e), c.canonicalEventKey, c.date, c.startSeconds, c.endSeconds].join('/');
    const gold = (e,c) => c.verifiedPlayable === true && c.narrationVerified === true &&
      window.SBB_HOSTED_CATALOG.isApproved(e,c);
    const canReview = (e,c) => window.SBB_CHAPTER_REVIEW?.eligible(e,c) === true;

    function focus(target) {
      if (window.SBB_INPUT_OWNERSHIP?.current() === 'controller') {
        window.SBB_INTERACTION_REGIONS?.register(panel);
        if (window.SBB_SEMANTIC_NAVIGATION?.focus(target)) return;
      }
      target.focus({preventScroll:true});
    }
    function action(text, fn, className = '') {
      const button = make('button', className, text);
      button.type = 'button';
      button.addEventListener('click', fn);
      return button;
    }

    async function play(button, episode, chapter) {
      const current = ticket;
      button.disabled = true;
      try {
        // A viewer can leave this panel open longer than the short catalog cache.
        // Recheck the original decision and bounds, never substitute another clip.
        const catalog = window.SBB_HOSTED_CATALOG;
        if (catalog.isApproved?.(episode,chapter) === false) {
          await catalog.list(chapter?.date || episode.date, chapter ? 'game' : episode.period, 'ALL', {refresh:true});
          if (current !== ticket || !panel.open) return;
          if (!catalog.isApproved(episode,chapter)) {
            await load(true, chapter ? clipKey(episode,chapter) : null);
            return;
          }
        }
        const playing = await window.SBB_HOSTED_PLAYER.play(episode, chapter);
        if (!playing) throw new Error('Playback unavailable');
        if (current === ticket && panel.open) panel.close();
      } catch (_) {
        if (current === ticket && panel.open) {
          status.textContent = 'The board could not start playback. Open the show on ' +
            (episode.provider === 'MLB' ? 'MLB.com' : 'YouTube') + ' instead.';
          status.scrollIntoView({block:'nearest'});
        }
      } finally {
        button.disabled = false;
      }
    }

    // A failed preview may have another publisher for exactly the same game.
    // Reveal that choice even when a search hides it. Never autoplay it.
    function otherVersion(episode,chapter) {
      if (period !== 'commentary') return null;
      const other = segments.find(({e,c})=>sourceId(e) !== sourceId(episode) &&
        c.canonicalEventKey === chapter.canonicalEventKey && c.date === chapter.date &&
        c.league === chapter.league && (gold(e,c) || canReview(e,c)));
      if (!other) return null;
      const {e,c} = other;
      return {title:e.program || e.source, focus:()=>{
        if (!panel.open || period !== 'commentary') return;
        search.value = '';
        if (e.standalone) packages.setAttribute('aria-pressed','true');
        renderSegments();
        const row = [...results.querySelectorAll('[data-clip-key]')].find(n=>n.dataset.clipKey===clipKey(e,c));
        if (!row) return focus(search);
        row.scrollIntoView({block:'center'});
        focus(row.querySelector('button,a'));
      }};
    }

    function controls(episode, chapter, url) {
      const row = make('div', chapter ? 'ru-chapter' : 'ru-actions');
      const name = chapter ? chapter.away + ' vs ' + chapter.home : episode.title;
      const external = make('a', 'ru-link');
      external.href = url;
      external.target = '_blank';
      external.rel = 'noopener noreferrer';
      const native = episode.provider === 'MLB', platform = native ? 'MLB.com' : 'YouTube';
      const timestamp = chapter && !native ? ' at ' + timecode(chapter.startSeconds) : '';
      const linkName = native && chapter ? 'the full FastCast show for ' + name : name;
      external.setAttribute('aria-label', 'Open ' + linkName + timestamp + ' on ' + platform + ' in a new tab');
      external.append(make('span', 'ru-platform', chapter ? platform : 'Open on ' + platform));
      const verified = chapter
        ? period === 'commentary' ? gold(episode,chapter)
          : chapter.verifiedPlayable === true && chapter.narrationVerified === true
        : episode.verifiedPlayable === true;
      let target = external;
      if (verified && typeof window.SBB_HOSTED_PLAYER?.play === 'function' &&
          window.SBB_HOSTED_CATALOG.isApproved?.(episode, chapter) !== false) {
        target = action(chapter ? '' : 'Play on board', () => play(target, episode, chapter), 'ru-play');
        target.setAttribute('aria-label', 'Play ' + name + ' on the board');
        row.append(target);
      }
      if (chapter) {
        row.setAttribute('data-roundups-chapter', chapter.canonicalEventKey);
        const text = make('span', 'ru-match', name);
        if (episode.period === 'week' && chapter.date) text.append(make('small', 'ru-game-day', label(chapter.date)));
        const range = timecode(chapter.startSeconds) + '–' + timecode(chapter.endSeconds);
        const when = make('span', 'ru-time', range);
        const review = window.SBB_CHAPTER_REVIEW;
        const identity = clipKey(episode,chapter);
        row.dataset.clipKey = identity;
        const reload = () => { if (panel.open) load(true,identity); };
        const onDevice = review?.scope?.(episode,chapter) === 'device';
        if (target === external && review?.eligible(episode,chapter) && !verified) {
          target = action('', () => {
            if (!canReview(episode,chapter) || gold(episode,chapter)) return reload();
            review.open(episode,chapter,range,reload,()=>otherVersion(episode,chapter));
          },'ru-review');
          target.setAttribute('aria-label', 'Review ' + name + ' for Gold');
          row.append(target);
        } else if (target !== external && chapter.localReview) {
          const undo = action('Undo', async () => { await review.forget(episode,chapter); reload(); });
          undo.setAttribute('aria-label','Remove Gold ' + (onDevice ? 'on this device' : 'in this tab') + ' for ' + name);
          row.append(undo);
        }
        if (target !== external && verified) {
          text.append(make('small','ru-gold',chapter.localReview ? (onDevice ? 'Gold · This device' : 'Gold · This tab') :
            chapter.approvalSource === 'automatic' ? 'Gold · Auto-checked' : 'Gold'));
        }
        if (period === 'commentary') {
          const show = make('span','ru-show-name',episode.program || episode.title);
          const length = timecode(chapter.endSeconds - chapter.startSeconds);
          const timing = episode.standalone ? length : length + ' · ' + range;
          text.replaceChildren(show,make('small','ru-range',timing),
            ...text.querySelectorAll('.ru-gold'));
          if (!verified && chapter.lead) {
            const hint = chapter.quality?.status === 'awaiting_media' ? 'Result matched · Checking playback' :
              chapter.quality?.status === 'review' && chapter.quality.transcript ? 'Check footage and sound' :
              chapter.quality?.transcript === false ? 'Check play calls and final score' :
              chapter.lead === 'transcript' ? 'Likely narration · Check game footage' :
              chapter.lead === 'timed' ?
              (chapter.outcomeHint ? 'Play calls and result detected' : 'Play calls detected') :
              chapter.lead === 'strong' ? 'Likely hosted highlights' :
              chapter.lead === 'hosted' ? 'Hosted segment' : 'Commentary unconfirmed';
            text.append(make('small','ru-range',hint));
          }
          const verb = verified ? 'Play' : 'Preview';
          if (target !== external)
            target.setAttribute('aria-label',verb + ' ' + name + ' on ' + show.textContent + ', ' + length);
          if (target === external) target.prepend(text);
          else target.prepend(text,make('span','ru-verb',verb));
          external.setAttribute('title',native ? 'Open the full show on MLB.com' :
            episode.standalone ? 'Open game highlights on YouTube' :
            'Opens at ' + timecode(chapter.startSeconds) + ' and continues beyond the game');
        } else target.prepend(when, text);
      }
      row.append(external);
      return row;
    }

    function card(episode) {
      const url = destination(episode, null);
      if (!url || !episode.title) return null;
      const item = make('article', 'ru-show');
      item.setAttribute('data-roundups-episode', sourceId(episode));
      const info = make('div', 'ru-info');
      info.append(make('span', 'ru-league', episode.league));
      if (episode.silver) info.append(make('span','ru-series','Silver'));
      if (episode.program && !episode.title.includes(episode.program)) {
        info.append(make('span', 'ru-series', episode.program));
      }
      if (episode.source && episode.source !== episode.league && episode.source !== episode.program) {
        info.append(make('span', 'ru-source', episode.source));
      }
      info.append(make('time', '', label(episode.date)));
      const top = make('div', 'ru-top');
      const title = make('div', 'ru-titles');
      title.append(info, make('h3', '', episode.title));
      top.append(title, controls(episode, null, url));
      item.append(top);
      const chapters = make('div', 'ru-chapters');
      for (const chapter of episode.chapters || []) {
        const deepLink = destination(episode, chapter);
        if (!deepLink || !chapter.away || !chapter.home) continue;
        chapters.append(controls(episode, chapter, deepLink));
      }
      if (chapters.childElementCount) {
        const count = chapters.childElementCount;
        item.append(make('h4', '', count + (count === 1 ? ' game chapter' : ' game chapters')),
          make('p','ru-note','Board playback stops at the end time. ' + (episode.provider === 'MLB'
            ? 'MLB.com links open the full show.' : 'YouTube links start at the marker and continue.')), chapters);
      }
      return item;
    }

    // Combine recent shows only when this view opens. An explicit date is
    // always a game date, even for an overnight show or a weekly roundup.
    async function readSegments(refresh,paintFirst) {
      const catalog = window.SBB_HOSTED_CATALOG;
      const lg = league.value, when = latest ? '' : date.value;
      const feeds = latest ? ['day','week'] : ['game'];
      const unique = new Map();
      let received = 0;
      await Promise.allSettled(feeds.map(async kind => {
        const data = await catalog.list(when,kind,lg,{refresh});
        if (!data?.ok || !data.ready || !Array.isArray(data.episodes)) return;
        for (const e of data.episodes) for (const c of e.chapters || []) {
          if (!c.away || !c.home || !destination(e,c) || (lg !== 'ALL' && c.league !== lg) ||
              (when && c.date !== when) || (!gold(e,c) && !canReview(e,c))) continue;
          unique.set(clipKey(e,c),{e,c});
        }
        received++;
        // A slow weekly show must not hide a daily segment already available.
        if (received < feeds.length && unique.size) paintFirst([...unique.values()]);
      }));
      if (!received) throw Error('Commentary unavailable');
      return {items:[...unique.values()], partial:received !== feeds.length};
    }

    // Search and totals always cover the complete catalog. Materialize only
    // the first screenful of games and any batches the viewer asks for.
    const batchSize=36;
    let shown=batchSize, filterKey='';
    function renderSegments(restore = null) {
      if (period !== 'commentary') return;
      const words = search.value.trim().toLowerCase().split(/\s+/);
      const onlyGold = approved.getAttribute('aria-pressed') === 'true';
      const include = packages.getAttribute('aria-pressed') === 'true';
      const rank = ({c,verified}) => verified ? 6 : c.lead === 'timed' ? (c.outcomeHint ? 5 : 4) :
        c.lead === 'transcript' ? 4 : c.lead === 'strong' ? 3 :
        c.lead === 'hosted' ? 2 : c.lead === 'low' ? 0 : 1;
      const suggested = c => c.lead === 'timed' || c.lead === 'transcript';
      packages.hidden = onlyGold || !segments.some(({e,c})=>e.standalone && !suggested(c) && !gold(e,c));
      const groups = new Map();
      let ready = 0, total = 0;
      for (const {e,c} of segments) {
        const verified = gold(e,c);
        if (!verified && (onlyGold || !canReview(e,c))) continue;
        if (!verified && e.standalone && !suggested(c) && !include) continue;
        const fields = [c.league,c.away,c.home,e.source,e.program,
          e.program?.includes('Scott Van Pelt') ? 'SVP' : ''].join(' ').toLowerCase();
        if (!words.every(word => fields.includes(word))) continue;
        const id = c.date + '/' + c.canonicalEventKey;
        if (!groups.has(id)) groups.set(id,{game:c,clips:[],rank:0});
        const group = groups.get(id);
        group.clips.push({e,c,verified});
        group.rank = Math.max(group.rank,rank({c,verified}));
        if (verified) ready++;
        total++;
      }
      const ordered = [...groups.values()].sort((a,b) => b.rank-a.rank ||
        b.game.date.localeCompare(a.game.date) || a.game.league.localeCompare(b.game.league));
      const key=JSON.stringify([words,onlyGold,include,league.value,latest,latest?'':date.value]);
      if (key !== filterKey) { shown=batchSize; filterKey=key; }
      if (restore) {
        const index=ordered.findIndex(group=>group.clips.some(({e,c})=>clipKey(e,c)===restore));
        shown=Math.max(shown,(1+Math.floor(index/batchSize))*batchSize);
      }
      const gameCard = ({game,clips}) => {
        const article = make('article','ru-game');
        const heading = make('header','ru-game-heading');
        heading.append(make('p','ru-game-meta',game.league + ' · ' + label(game.date)),
          make('h3','',game.away + ' vs ' + game.home));
        article.append(heading);
        for (const {e,c} of clips.sort((a,b) => rank(b)-rank(a))) {
          article.append(controls(e,c,destination(e,c)));
        }
        return article;
      };
      const summary = total
        ? groups.size + (groups.size===1 ? ' game' : ' games') + ' · ' + total +
          (total===1 ? ' segment' : ' segments') + ' · ' + ready + ' Gold'
        : onlyGold ? 'No confirmed Gold clips for these filters.' :
          search.value.trim() ? 'No matching teams or shows.' :
          latest ? 'No recent game segments available for review.' : 'No game segments for ' + label(date.value) + '.';
      status.textContent = (gathering && !total ? 'Checking for matches…' : summary) +
        (gathering && total ? ' Checking more shows…' : '') + (partial ? ' Some shows could not load.' : '');
      results.replaceChildren();
      if (gathering && !total) return;
      if (partial) results.append(action('Retry missing shows',()=>load(true)));
      if (total) {
        const note = make('p','ru-note','Previews stop at the end of each segment. Auto-checked Gold matches play calls, field footage and the final score.');
        results.append(note,...ordered.slice(0,shown).map(gameCard));
        if (shown < ordered.length) {
          const more=action('Show more games',()=>{
            const next=ordered.slice(shown,shown+batchSize).map(gameCard);
            shown+=batchSize;
            more.before(...next);
            if (shown>=ordered.length) more.remove();
            const target=next[0]?.querySelector('button,a');
            if (target) {focus(target); target.scrollIntoView({block:'nearest'});}
          },'ru-switch');
          results.append(more);
        }
      } else {
        if (!packages.hidden && !include) results.append(action('Check game highlights for commentary',()=>packages.click()));
        else if (onlyGold || search.value.trim()) results.append(action('Show all segments',()=>{
          search.value=''; approved.setAttribute('aria-pressed','false'); focus(search); renderSegments();
        }));
        else if (!latest) results.append(action('Browse recent segments',()=>{ latest=true; load(); }));
        else results.append(action('Browse shows',()=>{choosePeriod('day'); load();}));
      }
    }

    function choosePeriod(value) {
      if (period !== value && (period === 'commentary' || value === 'commentary')) {
        latest = value === 'commentary';
        search.value = '';
        approved.setAttribute('aria-pressed','false');
      }
      period = value;
      // Preserve the existing NBA and NFL shortcuts.
      if ((period === 'week' && league.value === 'NBA') ||
          (period === 'day' && league.value === 'NFL')) league.value = 'ALL';
    }

    function updateControls() {
      const weekly = period === 'week';
      const commentary = period === 'commentary';
      findBar.hidden = !commentary;
      panel.dataset.view = period;
      recent.textContent = commentary ? 'Recent segments' : 'Recent shows';
      toggles.forEach(btn => btn.setAttribute('aria-pressed', String(btn.dataset.roundupsPeriod === period)));
      recent.setAttribute('aria-pressed', String(latest));
      date.setAttribute('aria-label', weekly ? 'Week ending' : commentary ? 'Game date' : 'Show date');
      prev.setAttribute('aria-label', weekly ? 'Previous week' : 'Previous day');
      next.setAttribute('aria-label', weekly ? 'Next week' : 'Next day');
      next.disabled = date.value >= date.max;
    }

    async function load(refresh = false, restore = null) {
      const id = ++ticket;
      const isCurrent = () => id === ticket && panel.open;
      const request = async when => {
        const data = await window.SBB_HOSTED_CATALOG.list(when, period, league.value, {refresh});
        return {...data,episodes:data.episodes?.filter(e=>!e.standalone)};
      };
      const frequency = period === 'week' ? 'weekly' : 'daily';
      const which = (league.value === 'ALL' ? '' : league.value + ' ') + frequency + ' shows';
      const range = period === 'week' ? label(shift(date.value, -6)) + ' – ' + label(date.value) : label(date.value);
      const empty = 'No ' + which + ' for ' + range + '. ';
      updateControls();
      const scroller = getComputedStyle(panel).display === 'block' ? panel : status.parentElement;
      let scroll = restore ? scroller.scrollTop : 0, restoreIndex = 0;
      if (results.contains(document.activeElement)) focus(activeFilter());
      segments = [];
      packages.hidden = true;
      search.disabled = approved.disabled = true;
      results.replaceChildren();
      results.setAttribute('aria-busy', 'true');
      status.parentElement.scrollTop = 0;
      status.textContent = 'Loading ' + which + '…';
      let fallback = false;
      try {
        if (period === 'commentary') {
          status.textContent = 'Looking for game segments…';
          gathering = true;
          partial = false;
          const slow = setTimeout(() => {
            if (isCurrent() && !segments.length) status.textContent = 'Still waiting for shows. You can keep browsing the board.';
          },4500);
          const list = await readSegments(refresh, items => {
            if (!isCurrent()) return;
            segments = items;
            search.disabled = approved.disabled = false;
            renderSegments();
          }).finally(() => clearTimeout(slow));
          if (!isCurrent()) return;
          gathering = false;
          const focused = document.activeElement;
          const row = focused?.closest('[data-clip-key]');
          if (!restore && row && results.contains(row)) {
            restore = row.dataset.clipKey;
            scroll = scroller.scrollTop;
            restoreIndex = [...row.querySelectorAll('button,a')].indexOf(focused);
          }
          segments = list.items;
          partial = list.partial;
          search.disabled = approved.disabled = false;
          renderSegments(restore);
          return;
        }
        let data = await request(latest ? '' : date.value);
        if (!isCurrent()) return;
        if (data.ok && data.ready && !latest && data.episodes.length === 0) {
          fallback = true;
          status.textContent = empty + 'Checking recent shows…';
          data = await request('');
          if (!isCurrent()) return;
        }
        if (!data.ok || !Array.isArray(data.episodes)) throw new Error('Incomplete catalog');
        if (data.ready === false && !data.episodes.length) {
          status.textContent = 'The show catalog is still loading.';
          results.append(action('Try again', () => load(true)));
          return;
        }
        const cards = data.episodes.map(card).filter(Boolean);
        if (!cards.length && data.episodes.length) throw new Error('Invalid catalog links');
        const summary = latest || fallback ? 'Recent ' + which : range;
        status.textContent = (fallback ? empty : '') + (cards.length
          ? summary + ' · ' + cards.length + (cards.length === 1 ? ' episode' : ' episodes')
          : 'No recent ' + which + ' available.');
        results.append(...cards);
        const other = period === 'week' ? 'daily' : 'weekly';
        const switcher = action('Browse recent ' + other + ' shows', () => {
          choosePeriod(period === 'week' ? 'day' : 'week');
          latest = true;
          load();
        }, 'ru-switch');
        if (!cards.length || fallback) results.prepend(switcher);
        else results.append(switcher);
      } catch (_) {
        if (!isCurrent()) return;
        results.replaceChildren(action('Try again', () => load(true)));
        status.textContent = period === 'commentary' ? 'Could not load game segments.' : (fallback ? empty : '') + 'Could not load ' + (fallback ? 'recent shows.' : 'shows.');
      } finally {
        if (isCurrent()) {
          gathering = false;
          results.setAttribute('aria-busy', 'false');
          if (restore) {
            const row = [...results.querySelectorAll('[data-clip-key]')].find(n=>n.dataset.clipKey===restore);
            scroller.scrollTop = scroll;
            const target = row?.querySelectorAll('button,a')[restoreIndex] || row?.querySelector('button,a');
            if (target) {focus(target); target.scrollIntoView({block:'nearest'});}
            else focus(activeFilter());
          }
        }
      }
    }

    function open(commentary = false) {
      if (panel.open) return;
      const board = byId('scoreDatePicker');
      const today = new Date();
      const local = new Date(+today - today.getTimezoneOffset() * 60000).toISOString().slice(0,10);
      date.max = board?.max || local;
      date.value = board?.value || date.max;
      if (!date.value || date.value > date.max) date.value = date.max;
      const selected = filters.querySelector('[data-score-filter].active')?.dataset.scoreFilter;
      league.value = ['NFL','NBA','NHL','MLB','EPL','MLS','NCAAF'].includes(selected) ? selected : 'ALL';
      period = league.value === 'NFL' ? 'week' : 'day';
      latest = false;
      shown=batchSize;
      if (commentary === true) choosePeriod('commentary');
      window.SBB_CURATED_BROWSE?.close?.();
      trigger.setAttribute('aria-expanded','true');
      panel.showModal();
      focus(activeFilter());
      return load();
    }

    for (const button of toggles) button.addEventListener('click', () => {
      choosePeriod(button.dataset.roundupsPeriod);
      load();
    });
    league.addEventListener('change', () => {
      if (period !== 'commentary' && league.value !== 'ALL') period = league.value === 'NFL' ? 'week' : 'day';
      load();
    });
    date.addEventListener('change', () => {
      if (!date.value || !date.validity.valid) date.value = date.max;
      latest = false;
      load();
    });
    for (const button of [prev, next]) button.addEventListener('click', () => {
      const delta = (button === next ? 1 : -1) * (period === 'week' ? 7 : 1);
      const value = shift(date.value || date.max, delta);
      date.value = value > date.max ? date.max : value;
      latest = false;
      load();
    });
    recent.addEventListener('click', () => { latest = !latest; load(); });
    search.addEventListener('input', () => {status.parentElement.scrollTop=0; renderSegments();});
    packages.addEventListener('click', () => {
      packages.setAttribute('aria-pressed',String(packages.getAttribute('aria-pressed')!=='true'));
      status.parentElement.scrollTop=0;
      renderSegments();
    });
    approved.addEventListener('click', () => {
      approved.setAttribute('aria-pressed', String(approved.getAttribute('aria-pressed') !== 'true'));
      status.parentElement.scrollTop=0;
      renderSegments();
    });
    window.addEventListener('sbb:gold-storage', () => { if (panel.open) load(true); });
    trigger.addEventListener('click', () => open());
    byId('sbbRoundupsClose').addEventListener('click', () => panel.close());
    panel.addEventListener('close', () => {
      if (panel.open) return;
      ticket++;
      trigger.setAttribute('aria-expanded','false');
      focus(trigger);
    });
    // Board-level Space and arrow shortcuts must not seek while editing filters.
    panel.addEventListener('keydown', event => event.stopPropagation());
    trigger.addEventListener('keydown', event => event.stopPropagation());
    window.SBB_HOSTED_ROUNDUPS = Object.freeze({open, commentary:()=>open(true), close:() => panel.close()});
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount, {once:true});
  else mount();
})();
