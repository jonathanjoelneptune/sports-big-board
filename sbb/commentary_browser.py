"""Private child process. Input comes only from the approved publisher worker."""
import json
import os
from pathlib import Path
import sys


def main():
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    base = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(base))
    import sbb_browser_space
    from sbb.premium_sources import _MEDIA
    task = json.loads(sys.stdin.read(2048))
    if (not _MEDIA.fullmatch(task["url"]) or
            not all(type(task[k]) is int for k in ("start", "end", "duration")) or
            not 0 <= task["start"] < task["end"] <= task["duration"] <= 1200 or
            not 12 <= task["end"]-task["start"] <= 100):
        raise ValueError("invalid task")
    options = Options()
    for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                "--disable-background-networking", "--disable-component-update",
                "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                "--mute-audio", "--autoplay-policy=no-user-gesture-required"):
        options.add_argument(arg)
    os.nice(4)
    js = (base/"sbb"/"commentary_probe.js").read_text()
    driver,tmp = sbb_browser_space.launch(webdriver, options, Path(os.environ["HOME"]))
    try:
        driver.set_page_load_timeout(12)
        driver.set_script_timeout(55+2.5*(task["end"]-task["start"]))
        # No publisher scripts, account cookies, analytics or third-party frames.
        driver.get("data:text/html,<meta http-equiv='Content-Security-Policy' "
                   "content=\"default-src 'none'; media-src https://mlb-cuts-diamond.mlb.com\">"
                   "<body></body>")
        result=driver.execute_async_script(js + "\nconst done=arguments[1];"
            "sampleChapter(arguments[0]).then(done,e=>done({failure:"
            "['timeout','media','duration','seek','play','samples'].includes(e.message)?e.message:'probe'}));",task)
        print(json.dumps(result,separators=(",",":")))
    finally:
        driver.quit()
        if tmp:
            tmp.cleanup()


if __name__ == "__main__":
    main()
