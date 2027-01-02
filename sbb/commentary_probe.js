// Run only in the disposable, muted audit browser. No frame or waveform leaves it.
async function sampleChapter({url, start, end, duration}) {
  const v = document.createElement('video');
  const canvas = document.createElement('canvas');
  canvas.width = 96;
  canvas.height = 54;
  const ctx = canvas.getContext('2d', {willReadFrequently:true});
  const audio = new AudioContext({sampleRate:24000});
  const analyser = audio.createAnalyser();
  analyser.fftSize = 1024;
  analyser.smoothingTimeConstant = 0;
  const bins = new Float32Array(analyser.frequencyBinCount);
  const sink = audio.createGain();
  sink.gain.value = 0;
  audio.createMediaElementSource(v).connect(analyser).connect(sink).connect(audio.destination);
  const seconds = Array.from({length:end-start}, () => ({
    views:0, moving:0, field:0, infield:0, audio:0, voice:0, levels:0
  }));
  function sound(row) {
    // Require energy spread over several speech bands. Pure tones, rumble
    // and silence cannot count as audible play calls.
    analyser.getFloatFrequencyData(bins);
    let sum=0, speech=0, peak=0, occupied=0;
    const bands=[0,0,0,0];
    for (let i=2; i<350; i++) {
      const power = 10**(bins[i]/10);
      sum += power;
      if (i>=5 && i<160) {
        speech += power;
        peak = Math.max(peak,power);
        bands[i<14?0:i<35?1:i<77?2:3] += power;
      }
    }
    for (const band of bands) if (band>sum*.015) occupied++;
    row.audio++;
    if (sum>1e-6 && speech>sum*.55 && peak<speech*.65 && occupied>=3) {
      row.voice++;
      // Quantized envelope used to reject steady noise.
      row.levels |= 1 << Math.max(0,Math.min(29,Math.floor(-5*Math.log10(sum))));
    }
  }
  let previous;
  function picture(row) {
    ctx.drawImage(v,0,0,96,54);
    const pixels = ctx.getImageData(0,0,96,54).data;
    let turf=0, dirt=0, changes=0, spread=0;
    // Ignore score bugs, black bars and most lower thirds.
    for(let y=6;y<46;y++) for(let x=5;x<91;x++){
      const i=4*(96*y+x), r=pixels[i], g=pixels[i+1], b=pixels[i+2];
      if (g>47 && g>r*1.05 && g>b*1.22 && r>b*.93) {
        turf++;
        spread |= 1 << Math.floor(x/24);
      }
      if (r>76 && r>g*1.14 && g>b*1.1 && b>24 && r<g*1.95) dirt++;
      if (previous && Math.abs(g-previous[i+1])+Math.abs(r-previous[i])>42) changes++;
    }
    previous=pixels;
    row.views++;
    if (changes>88) {
      row.moving++;
      if(turf>=360 && (spread&(spread-1))) {
        row.field++;
        if(dirt>=100) row.infield++;
      }
    }
  }
  let timer, watchdog;
  try {
    v.crossOrigin='anonymous';
    v.preload='metadata';
    v.playsInline=true;
    document.body.append(v);
    return await new Promise((resolve,reject)=>{
      const fail=why=>reject(new Error(why));
      // A shared CPU can decode well below real time. The movie clock
      // determines coverage. Wall time only bounds the disposable job.
      const limit=performance.now()+40000+(end-start)*2500;
      let last=0, pictureAt=-1, soundAt=-1, began=false;
      watchdog=setInterval(()=>{
        if(performance.now()>limit) fail('timeout');
      },500);
      v.onerror=()=>fail('media');
      v.onloadedmetadata=()=>{
        if(!Number.isFinite(v.duration)||Math.abs(v.duration-duration)>2||end>v.duration+.1) return fail('duration');
        v.currentTime=start;
      };
      v.onseeked=()=>{
        if (began || Math.abs(v.currentTime-start)>.25) return fail('seek');
        began=true;
        audio.resume().then(()=>v.play()).catch(()=>fail('play'));
        timer=setInterval(()=>{
          try {
            const t=v.currentTime;
            if(t>=end-.04 || v.ended) {
              v.pause();
              return resolve({through:t>=end-.1 && t<=end+.5, seconds});
            }
            if(v.paused||v.seeking||v.readyState<2||t<=last||t<start) return;
            last=t;
            const row=seconds[Math.floor(t-start)];
            // A slow media clock must not count the same audio repeatedly.
            if(t-soundAt>=.038){sound(row);soundAt=t;}
            if(t-pictureAt>.21){picture(row);pictureAt=t;}
          } catch (_) {fail('samples');}
        },50);
      };
      v.src=url;
    });
  } finally {
    clearInterval(timer);
    clearInterval(watchdog);
    v.pause();
    v.removeAttribute('src');
    v.load();
    v.remove();
    await audio.close();
  }
}
