'use strict';
// Run the production sampling routine against synthetic material. The VM
// injects this same function in a script-free, network-restricted document.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const {execFileSync}=require('node:child_process');
const path=require('node:path');
const fs=require('node:fs');
const probe=fs.readFileSync(path.resolve(__dirname,'../../sbb/commentary_probe.js'),'utf8');
const url='https://mlb-cuts-diamond.mlb.com/fixture.mp4';
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH||process.env.SBB_CHROME||undefined,
    args:['--mute-audio','--autoplay-policy=no-user-gesture-required']});
  try {
    const data=execFileSync('ffmpeg',['-v','error','-f','lavfi','-i','color=green:size=128x72:rate=15',
      '-f','lavfi','-i','sine=frequency=440:sample_rate=48000','-t','9','-g','15','-c:v','libx264',
      '-c:a','aac','-movflags','frag_keyframe+empty_moov','-f','mp4','pipe:1']);
    const page=await browser.newPage();
    await page.route('**/*',async route=>{
      const req=route.request();
      if(req.url()!==url) return route.abort();
      const range=req.headers().range?.match(/^bytes=(\d+)-(\d*)/);
      const start=Number(range?.[1]||0),end=Number(range?.[2]||data.length-1);
      await route.fulfill({status:range?206:200,contentType:'video/mp4',
        headers:{'Access-Control-Allow-Origin':'*','Accept-Ranges':'bytes',
          ...(range?{'Content-Range':'bytes '+start+'-'+end+'/'+data.length}:{})},
        body:data.subarray(start,end+1)});
    });
    await page.goto("data:text/html,<meta http-equiv='Content-Security-Policy' "+
      "content=\"default-src 'none'; media-src https://mlb-cuts-diamond.mlb.com\"><body></body>");
    await page.evaluate(probe+';window.sampleChapter=sampleChapter;void 0');
    const ret=await page.evaluate(o=>sampleChapter(o),{url,start:2,end:6,duration:9});
    assert(ret.through && ret.seconds.length===4);
    for (const row of ret.seconds) {
      assert(row.views>=2 && row.audio>=5);
      assert.equal(row.field,0,'a still green image is not a moving field');
      assert(row.voice<5,'a steady tone is not speech');
    }
    assert.equal(await page.locator('video').count(),0);
    console.log('PASS isolated media probe, complete clock, still image and steady tone rejected');
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
