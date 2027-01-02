/* A local decision never changes the published catalog. The default is this
   tab. Only explicit device saves persist, without video, URLs or game copy. */
(() => {
  'use strict';
  if (window.SBB_CHAPTER_REVIEW) return;
  const reviews = new Map();
  const store = 'sbb:chapter-reviews:v1', day = 86400000;
  const key = (e,c) => JSON.stringify([e.youtubeId,e.channelId,e.durationSeconds,c.canonicalEventKey,
    c.date,c.startSeconds,c.endSeconds]);
  const eligible = (e,c) => Boolean(e && c && e.youtubeId === c.youtubeId && /^[\w-]{11}$/.test(e.youtubeId)
    && e.channelId && e.channelId === c.channelId && c.hostedChapter === true
    && c.league && (e.league === 'ALL' || e.league === c.league) && /^\d{4}-\d{2}-\d{2}$/.test(c.date)
    && c.eventId && c.canonicalEventKey === c.league + ':' + c.eventId
    && Number.isInteger(c.startSeconds) && Number.isInteger(c.endSeconds)
    && 0 <= c.startSeconds && c.endSeconds - c.startSeconds >= 3
    && Number.isSafeInteger(e.durationSeconds) && c.endSeconds <= e.durationSeconds
    && Date.parse(c.reviewUntil) > Date.now());
  // Keep playback clock checks in memory. Re-read on edits and cross-tab
  // changes so another tab's Undo takes effect even on a playing segment.
  function writeDevice(records) {
    if (records.size) localStorage.setItem(store,JSON.stringify([...records.values()].slice(-128)));
    else localStorage.removeItem(store);
  }
  function readDevice(prune = false) {
    const records = new Map(), now = Date.now();
    const raw = localStorage.getItem(store);
    if (!raw || raw.length > 65536) return records;
    let entries;
    try { entries = JSON.parse(raw); } catch (_) { return records; }
    if (!Array.isArray(entries)) return records;
    for (const row of entries.slice(-128)) {
      if (typeof row?.id !== 'string' || row.id.length > 320 ||
          !Number.isSafeInteger(row.at) || !Number.isSafeInteger(row.until) ||
          row.at > now || row.until <= now || row.until > row.at + day) continue;
      records.set(row.id,{id:row.id,at:row.at,until:row.until});
    }
    if (prune && entries.length !== records.size && localStorage.getItem(store) === raw) writeDevice(records);
    return records;
  }
  let device, expiryTimer;
  function syncDevice() {
    clearTimeout(expiryTimer);
    try { device = readDevice(true); } catch (_) { device = new Map(); }
    if (device.size) {
      const next = Math.min(...[...device.values()].map(record=>record.until));
      expiryTimer = setTimeout(() => {
        syncDevice();
        window.dispatchEvent(new Event('sbb:gold-storage'));
      },Math.max(1,next-Date.now()));
    }
  }
  function updateDevice(id, end) {
    try {
      const records = readDevice();
      records.delete(id);
      if (end) {
        if (id.length > 320 || end <= Date.now()) return false;
        records.set(id,{id,at:Date.now(),until:end});
      }
      writeDevice(records);
      syncDevice();
      return end ? device.get(id)?.until === end : !device.has(id);
    } catch (_) {
      device?.delete(id);
      return false;
    }
  }
  window.addEventListener('storage', event => {
    if (event.key !== store && event.key !== null) return;
    syncDevice();
    window.dispatchEvent(new Event('sbb:gold-storage'));
  });
  function scope(e,c) {
    if (!eligible(e,c)) return null;
    const id = key(e,c), now = Date.now();
    if (!device) syncDevice();
    const record = device.get(id);
    if (record && record.at <= now && now < record.until) return 'device';
    return reviews.get(id) > now ? 'tab' : null;
  }
  function until(e,c) {
    const saved = scope(e,c);
    if (!saved) return null;
    const id = key(e,c);
    const end = saved === 'tab' ? reviews.get(id) : device.get(id).until;
    return new Date(Math.min(Date.parse(c.reviewUntil),end)).toISOString();
  }
  function forget(e,c) {
    const id = key(e,c);
    reviews.delete(id);
    if (!device) syncDevice();
    if (device.has(id)) updateDevice(id,null);
    return window.SBB_HOSTED_CATALOG.warm(c.date,true);
  }
  function open(e,c,range,reload) {
    if (!eligible(e,c) || document.getElementById('sbbChapterReview')) return;
    const dialog = document.createElement('dialog');
    dialog.id = 'sbbChapterReview';
    dialog.setAttribute('aria-labelledby','sbbChapterHeading');
    dialog.innerHTML = `
      <header><h2 id="sbbChapterHeading"></h2><button type="button" data-close>Close</button></header>
      <p data-show></p>
      <div data-video></div>
      <p data-status role="status"></p>
      <label hidden><input type="checkbox"> I heard a presenter explain the plays over game footage and cover the result.</label>
      <footer><button type="button" data-retry hidden>Replay segment</button>
      <button type="button" data-save disabled>Use Gold in this tab</button>
      <button type="button" data-device hidden disabled>Save on this device</button></footer>
      <p data-privacy hidden></p>`;
    const get = sel => dialog.querySelector(sel);
    get('h2').textContent = c.away + ' vs ' + c.home;
    get('[data-show]').textContent = e.program + ' · ' + range;
    const box = get('[data-video]'), status = get('[data-status]');
    const check = get('input'), save = get('[data-save]'), retry = get('[data-retry]');
    const persist = get('[data-device]'), privacy = get('[data-privacy]');
    document.body.append(dialog);
    dialog.showModal();
    dialog.addEventListener('keydown',event => event.stopPropagation());
    // A native element can have a play request in progress while its clock
    // is still at zero. Pause that request too, or two clips can start at once.
    const activeVideo = typeof nativeEl === 'function' && typeof activeSlot !== 'undefined' &&
      typeof slotMedia !== 'undefined' && slotMedia[activeSlot] === 'native' && nativeEl(activeSlot);
    const paused = (activeVideo && !activeVideo.paused && !activeVideo.ended) ||
      (typeof currentSlotPlaying === 'function' && currentSlotPlaying());
    if (paused) document.getElementById('playBtn')?.click();
    const slot = typeof activeSlot === 'undefined' ? null : activeSlot;
    const selection = typeof playbackSelectionToken === 'undefined' ? null : playbackSelectionToken;
    let player, timer, generation = 0, finished = false, deadline = 0;
    function stop() {
      generation++;
      clearInterval(timer);
      try { player?.destroy(); } catch (_) {}
      player = null;
      box.replaceChildren();
    }
    function finish(ok,message) {
      stop();
      finished = ok;
      status.textContent = message;
      get('label').hidden = persist.hidden = privacy.hidden = !ok;
      if (ok) {
        deadline = Math.min(Date.parse(c.reviewUntil), Date.now() + day);
        const expires = new Date(deadline).toLocaleString(undefined,{dateStyle:'medium',timeStyle:'short'});
        privacy.textContent = 'Saving on this device keeps only your review in this browser. It expires by ' + expires + '.';
      }
      retry.hidden = false;
    }
    function start(reconnecting=false) {
      stop();
      finished = false;
      check.checked = false;
      get('label').hidden = retry.hidden = save.disabled = persist.hidden = persist.disabled = privacy.hidden = true;
      const id = generation;
      const blocked = () => finish(false,'Playback unavailable here. Retry the segment or close to choose another game.');
      const invalid = () => finish(false,'Replay the full segment at normal speed with sound. Keep this tab visible and avoid skipping.');
      const expired = () => finish(false,'This review expired. Close and refresh the show to try again.');
      if (!eligible(e,c)) return expired();
      if (!window.YT?.Player) {
        status.textContent = 'Connecting to the YouTube player…';
        const deadline = performance.now() + 12000;
        timer = setInterval(() => {
          if (id !== generation || !dialog.open) return;
          if (window.YT?.Player) start(reconnecting);
          else if (performance.now() >= deadline) blocked();
        },200);
        return;
      }
      const host = document.createElement('div');
      box.append(host);
      status.textContent = reconnecting ? 'Reconnecting to YouTube…' : 'Watch this segment with sound. Press play if needed.';
      const first = c.startSeconds, end = c.endSeconds;
      let needsGesture = false;
      let previous = first, lastAt = performance.now(), lastProgress = lastAt, started = 0;
      // One fresh iframe for a transient player failure before playback. A
      // gesture restriction, pause or embed denial must never trigger a loop.
      const recover = () => {
        if (id !== generation || !dialog.open) return;
        if (reconnecting || started || needsGesture || document.hidden) return blocked();
        start(true);
      };
      const observe = (ended=false) => {
        if (id !== generation) return;
        if (!eligible(e,c)) return expired();
        if (!dialog.open || document.hidden) return invalid();
        const now = performance.now();
        if (!started && !needsGesture && now - lastProgress > 14000) return recover();
        if (!started && now - lastProgress > 6000 && !status.textContent.startsWith('Press play'))
          status.textContent = 'Waiting for YouTube. If a play button appears, press it to begin.';
        if (now - lastProgress > 30000) return blocked();
        try {
          if (!ended && player.getPlayerState?.() !== 1) return;
          const t = player.getCurrentTime(), dt = (now - lastAt) / 1000;
          if (!Number.isFinite(t) || player.getVideoData()?.video_id !== e.youtubeId ||
              player.isMuted() || !(player.getVolume() > 0) || player.getPlaybackRate() !== 1 ||
              t < previous - 0.1 || t > end + 0.5 || t - previous > Math.min(1,dt + 0.65)) return invalid();
          if (!started) {
            if (t > first + 0.75 || ended) return invalid();
            started = now;
            status.textContent = 'Watch with sound until this game segment ends.';
          }
          if (t > previous) lastProgress = now;
          previous = t;
          lastAt = now;
          if (ended || t >= end - 0.1) {
            if (t < end - 0.5 || now - started < (end - first - 1) * 1000) return invalid();
            finish(true,'Segment complete. Confirm only if all three details were present.');
          }
        } catch (_) { blocked(); }
      };
      try {
        player = new YT.Player(host, {
          width:'100%', height:'100%',
          playerVars:{origin:location.origin,playsinline:1,rel:0,disablekb:1},
          events:{
            onReady:ev => {
              if (id !== generation) return;
              try { ev.target.loadVideoById({videoId:e.youtubeId,startSeconds:first,endSeconds:end}); }
              catch (_) { blocked(); }
            },
            onStateChange:ev => {
              if (ev.data === 2) needsGesture = true;
              if (ev.data === 0 || ev.data === 1) observe(ev.data === 0);
            },
            onAutoplayBlocked:() => {
              needsGesture = true;
              if (id === generation) status.textContent = 'Press play in the video to begin your review.';
            },
            onError:ev => {
              if (id !== generation) return;
              if ([101,150].includes(ev.data)) finish(false,'Playback unavailable on the board. YouTube declined this embed. Close to use the publisher link.');
              else if (ev.data === 5) recover();
              else blocked();
            }
          }
        });
        timer = setInterval(observe,120);
      } catch (_) { blocked(); }
    }
    const hide = () => { if (document.hidden && player) finish(false,'Replay the segment with this tab visible.'); };
    document.addEventListener('visibilitychange',hide);
    dialog.addEventListener('close',() => {
      document.removeEventListener('visibilitychange',hide);
      stop();
      dialog.remove();
      if (paused && slot !== null && slot === activeSlot && selection !== null &&
          selection === playbackSelectionToken && typeof manualPauseRequested !== 'undefined' &&
          manualPauseRequested && !currentSlotPlaying()) document.getElementById('playBtn')?.click();
    },{once:true});
    get('[data-close]').onclick = () => dialog.close();
    retry.onclick = () => start();
    check.onchange = () => { save.disabled = persist.disabled = !(finished && check.checked && eligible(e,c)); };
    async function confirm(onDevice) {
      if (!finished || !check.checked || !dialog.open) return;
      if (!eligible(e,c) || Date.now() >= deadline) {
        save.disabled = persist.disabled = true;
        status.textContent = 'This review expired. Close and refresh the show to try again.';
        return;
      }
      const id = key(e,c);
      if (onDevice) {
        if (!updateDevice(id,deadline)) {
          status.textContent = 'Could not save on this device. You can still use Gold in this tab.';
          return;
        }
      } else reviews.set(id, deadline);
      dialog.close();
      await window.SBB_HOSTED_CATALOG.warm(c.date,true);
      reload();
    }
    save.onclick = () => confirm(false);
    persist.onclick = () => confirm(true);
    start();
  }
  window.SBB_CHAPTER_REVIEW = Object.freeze({open,eligible,until,scope,forget});
})();
