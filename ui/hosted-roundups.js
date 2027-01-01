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

  // Never send a viewer to an untrusted host or a different video. Rebuild each
  // link from the validated episode identity and chapter offset, dropping extras.
  function destination(episode, chapter) {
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
        <div class="ru-period" role="group" aria-label="Show frequency">
          <button type="button" data-roundups-period="day" aria-pressed="true">Daily</button>
          <button type="button" data-roundups-period="week" aria-pressed="false">Weekly</button>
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
    let period = 'day', latest = false, ticket = 0;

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
        const playing = await window.SBB_HOSTED_PLAYER.play(episode, chapter);
        if (!playing) throw new Error('Playback unavailable');
        if (current === ticket && panel.open) panel.close();
      } catch (_) {
        if (current === ticket && panel.open) {
          status.textContent = 'The board could not start playback. Open the show on YouTube instead.';
          status.scrollIntoView({block:'nearest'});
        }
      } finally {
        button.disabled = false;
      }
    }

    function controls(episode, chapter, url) {
      const row = make('div', chapter ? 'ru-chapter' : 'ru-actions');
      const name = chapter ? chapter.away + ' vs ' + chapter.home : episode.title;
      const external = make('a', 'ru-link');
      external.href = url;
      external.target = '_blank';
      external.rel = 'noopener noreferrer';
      const timestamp = chapter ? ' at ' + timecode(chapter.startSeconds) : '';
      external.setAttribute('aria-label', 'Open ' + name + timestamp + ' on YouTube in a new tab');
      external.append(make('span', 'ru-platform', chapter ? 'YouTube' : 'Open on YouTube'));
      const verified = chapter
        ? chapter.verifiedPlayable === true && chapter.narrationVerified === true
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
        const reload = () => { if (panel.open) load(true); };
        if (target === external && review?.eligible(episode,chapter) && !verified) {
          target = action('', () => review.open(episode,chapter,range,reload),'ru-review');
          target.setAttribute('aria-label', 'Review ' + name + ' for Gold');
          row.append(target);
        } else if (target !== external && chapter.localReview) {
          const undo = action('Undo', async () => { await review.forget(episode,chapter); reload(); });
          undo.setAttribute('aria-label','Remove Gold in this tab for ' + name);
          row.append(undo);
        }
        if (target !== external && verified) {
          text.append(make('small','ru-gold',chapter.localReview ? 'Gold · This tab' : 'Gold'));
        }
        target.prepend(when, text);
      }
      row.append(external);
      return row;
    }

    function card(episode) {
      const url = destination(episode, null);
      if (!url || !episode.title) return null;
      const item = make('article', 'ru-show');
      item.setAttribute('data-roundups-episode', episode.youtubeId);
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
          make('p','ru-note','Board playback stops at the end time. YouTube links start at the marker and continue.'), chapters);
      }
      return item;
    }

    function choosePeriod(value) {
      period = value;
      // Preserve the existing NBA and NFL shortcuts.
      if ((period === 'week' && league.value === 'NBA') ||
          (period === 'day' && league.value === 'NFL')) league.value = 'ALL';
    }

    function updateControls() {
      const weekly = period === 'week';
      toggles.forEach(btn => btn.setAttribute('aria-pressed', String(btn.dataset.roundupsPeriod === period)));
      recent.setAttribute('aria-pressed', String(latest));
      date.setAttribute('aria-label', weekly ? 'Week ending' : 'Show date');
      prev.setAttribute('aria-label', weekly ? 'Previous week' : 'Previous day');
      next.setAttribute('aria-label', weekly ? 'Next week' : 'Next day');
      next.disabled = date.value >= date.max;
    }

    async function load(refresh = false) {
      const id = ++ticket;
      const isCurrent = () => id === ticket && panel.open;
      const request = when => window.SBB_HOSTED_CATALOG.list(when, period, league.value, {refresh});
      const frequency = period === 'week' ? 'weekly' : 'daily';
      const which = (league.value === 'ALL' ? '' : league.value + ' ') + frequency + ' shows';
      const range = period === 'week' ? label(shift(date.value, -6)) + ' – ' + label(date.value) : label(date.value);
      const empty = 'No ' + which + ' for ' + range + '. ';
      updateControls();
      if (results.contains(document.activeElement)) focus(toggles[period === 'week' ? 1 : 0]);
      results.replaceChildren();
      results.setAttribute('aria-busy', 'true');
      status.parentElement.scrollTop = 0;
      status.textContent = 'Loading ' + which + '…';
      let fallback = false;
      try {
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
        status.textContent = (fallback ? empty : '') + 'Could not load ' + (fallback ? 'recent shows.' : 'shows.');
      } finally {
        if (isCurrent()) results.setAttribute('aria-busy', 'false');
      }
    }

    function open() {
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
      window.SBB_CURATED_BROWSE?.close?.();
      trigger.setAttribute('aria-expanded','true');
      panel.showModal();
      focus(toggles[period === 'week' ? 1 : 0]);
      return load();
    }

    for (const button of toggles) button.addEventListener('click', () => {
      choosePeriod(button.dataset.roundupsPeriod);
      load();
    });
    league.addEventListener('change', () => {
      if (league.value !== 'ALL') period = league.value === 'NFL' ? 'week' : 'day';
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
    trigger.addEventListener('click', open);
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
    window.SBB_HOSTED_ROUNDUPS = Object.freeze({open, close:() => panel.close()});
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount, {once:true});
  else mount();
})();
