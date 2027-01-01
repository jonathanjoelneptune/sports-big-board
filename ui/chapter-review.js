/* A device can review a game for this page only. Nothing is persisted or sent. */
(() => {
  'use strict';
  if (window.SBB_CHAPTER_REVIEW) return;
  const reviews = new Map();
  const key = (e,c) => JSON.stringify([e.youtubeId,e.channelId,c.canonicalEventKey,c.date,c.startSeconds,c.endSeconds]);
  const eligible = (e,c) => Boolean(e && c && e.youtubeId === c.youtubeId && /^[\w-]{11}$/.test(e.youtubeId)
    && e.channelId && e.channelId === c.channelId && c.hostedChapter === true
    && c.eventId && c.canonicalEventKey === c.league + ':' + c.eventId
    && Number.isInteger(c.startSeconds) && Number.isInteger(c.endSeconds)
    && 0 <= c.startSeconds && c.endSeconds - c.startSeconds >= 3
    && Number.isSafeInteger(e.durationSeconds) && c.endSeconds <= e.durationSeconds
    && Date.parse(c.reviewUntil) > Date.now());
  function until(e,c) {
    if (!eligible(e,c)) return null;
    const end = Math.min(Date.parse(c.reviewUntil), reviews.get(key(e,c)) || 0);
    return end > Date.now() ? new Date(end).toISOString() : null;
  }
  function forget(e,c) {
    reviews.delete(key(e,c));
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
      <button type="button" data-save disabled>Use Gold in this tab</button></footer>`;
    const get = sel => dialog.querySelector(sel);
    get('h2').textContent = c.away + ' vs ' + c.home;
    get('[data-show]').textContent = e.program + ' · ' + range;
    const box = get('[data-video]'), status = get('[data-status]');
    const check = get('input'), save = get('[data-save]'), retry = get('[data-retry]');
    document.body.append(dialog);
    dialog.showModal();
    dialog.addEventListener('keydown',event => event.stopPropagation());
    const paused = typeof currentSlotPlaying === 'function' && currentSlotPlaying();
    if (paused) document.getElementById('playBtn')?.click();
    const slot = typeof activeSlot === 'undefined' ? null : activeSlot;
    const selection = typeof playbackSelectionToken === 'undefined' ? null : playbackSelectionToken;
    let player, timer, generation = 0, finished = false;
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
      get('label').hidden = !ok;
      retry.hidden = false;
    }
    function start() {
      stop();
      finished = false;
      check.checked = false;
      get('label').hidden = retry.hidden = save.disabled = true;
      const id = generation;
      const blocked = () => finish(false,'Playback unavailable here. This chapter stays unverified.');
      const invalid = () => finish(false,'Watch the full segment with sound, without skipping or switching tabs.');
      if (!eligible(e,c) || !window.YT?.Player) return blocked();
      const host = document.createElement('div');
      box.append(host);
      status.textContent = 'Watch this segment with sound. Press play if needed.';
      const first = c.startSeconds, end = c.endSeconds;
      let previous = first, lastAt = performance.now(), lastProgress = lastAt, started = 0;
      const observe = (ended=false) => {
        if (id !== generation) return;
        if (!dialog.open || document.hidden || !eligible(e,c)) return invalid();
        const now = performance.now();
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
            onStateChange:ev => { if (ev.data === 0 || ev.data === 1) observe(ev.data === 0); },
            onError:() => { if (id === generation) blocked(); }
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
    retry.onclick = start;
    check.onchange = () => { save.disabled = !(finished && check.checked && eligible(e,c)); };
    save.onclick = async () => {
      if (!finished || !check.checked || !eligible(e,c)) return;
      reviews.set(key(e,c),Date.parse(c.reviewUntil));
      dialog.close();
      await window.SBB_HOSTED_CATALOG.warm(c.date,true);
      reload();
    };
    start();
  }
  window.SBB_CHAPTER_REVIEW = Object.freeze({open,eligible,until,forget});
})();
