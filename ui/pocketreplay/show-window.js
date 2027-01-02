'use strict';
// First-party playback for episodes whose owner requires the watch page.
// All destination URLs are built from validated catalog IDs and timestamps.
(() => {
  function url(id,at=0){
    if(typeof id!=='string'||!/^[\w-]{11}$/.test(id)||!Number.isSafeInteger(at)||at<0)return '';
    return 'https://www.youtube.com/watch?v='+id+(at?'&t='+at+'s':'');
  }
  function bounds({screen,screenX,screenY,outerWidth,outerHeight,devicePixelRatio}){
    const dpi=devicePixelRatio||1;
    const edge=Math.abs(screen.width*dpi-2560)<=2&&Math.abs(screen.height*dpi-720)<=2;
    const half=Math.floor(screen.width/2);
    // Match the launcher's side including a few pixels of invisible Windows
    // resize borders. Respect ordinary placement on any other display.
    const snap=edge&&Math.abs(outerWidth-half)<36&&Number.isFinite(screen.availLeft);
    const right=screenX+outerWidth/2>=screen.availLeft+half;
    return {
      left:snap?screen.availLeft+(right?half:0):screenX,
      top:snap?screen.availTop:screenY,
      width:snap?half:outerWidth,
      height:snap?screen.availHeight:outerHeight
    };
  }
  function open(id,at){
    const watch=url(id,at);
    if(!watch)return false;
    const {left,top,width,height}=bounds(window);
    const features=['popup=yes','left='+left,'top='+top,
      'width='+Math.min(innerWidth,width),'height='+Math.min(innerHeight,height)];
    let child;
    try{
      // Synchronous blank window allows popup detection and sizing before
      // relinquishing access. Never retain an opener on a third-party page.
      child=window.open('about:blank','_blank',features.join(','));
      if(!child||child.closed)return false;
      child.opener=null;
      try{child.resizeTo(width,height);child.moveTo(left,top)}catch(_){}
      child.location.replace(watch);
      return true;
    }catch(_){
      try{child?.close()}catch(_){}
      return false;
    }
  }
  window.PocketShowWindow=Object.freeze({open,url,bounds});
})();
