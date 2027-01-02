"""A single idle scanner, independent of discovery and all viewer requests."""
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import threading
import time

from .commentary_quality import binding, evaluate, transcript_ready

_PYTHON = "/opt/sports-big-board/media-audit-venv/bin/python"
_TTL = 7*86400
_MAX_PER_DAY = 24


def scan(state, task, allowed):
    # Reuse the installed browser in an ephemeral directory on the separate
    # cache volume. Give the isolated child no API keys or service credentials.
    cache = os.getenv("SBB_MEDIA_CACHE_DIR") or "/var/lib/sbb-media-cache"
    env = dict(PATH="/usr/local/bin:/usr/bin:/bin",HOME=str(state),SBB_AUDIT_CACHE_ROOT=cache,
               LANG="C.UTF-8",SE_OFFLINE="true")
    process = subprocess.Popen([_PYTHON,"-I",str(Path(__file__).with_name("commentary_browser.py"))],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,start_new_session=True,env=env)
    try:
        data=json.dumps(task).encode()
        deadline=time.monotonic()+85+2.5*(task["end"]-task["start"])
        while time.monotonic()<deadline:
            try:
                output,_=process.communicate(data,timeout=2)
                if process.returncode or not output or len(output)>32768:
                    raise ValueError("browser unavailable")
                return json.loads(output)
            except subprocess.TimeoutExpired:
                data=None
                if not allowed():
                    raise InterruptedError()
        raise TimeoutError()
    finally:
        if process.poll() is None:
            try:
                os.killpg(process.pid,signal.SIGTERM)
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid,signal.SIGKILL)
                process.wait()
            except ProcessLookupError:
                process.wait()


def active(row,now):
    return (isinstance(row,dict) and type(row.get("at")) in (int,float)
            and row["at"]<=now<row["at"]+_TTL and row.get("through") is True
            and all(type(row.get(k)) is bool for k in ("video","audio","transcript","qualified"))
            and all(type(row.get(k)) is int and 0<=row[k]<=100 for k in
                    ("voicedSeconds","fieldSeconds","alignedPlays")))


class CommentaryWorker:
    def __init__(self,state,fastcast,allowed,probe=scan):
        self.state=Path(state)
        self.path=self.state/"cache"/"commentary-checks.json"
        self.fastcast,self.allowed,self.probe=fastcast,allowed,probe
        self._records={}
        self._stats=dict(phase="waiting")
        self._attempts=[]
        self._retry={}
        self._loaded=False

    def snapshot(self):
        return self._records,self._stats.copy()

    def _load(self,now):
        try:
            if self.path.stat().st_size<=512*1024:
                saved=json.loads(self.path.read_bytes())
                self._attempts=[x for x in saved["attempts"] if type(x) in (int,float) and now-86400<x<=now][-_MAX_PER_DAY:]
                self._records={k:r for k,r in saved["results"].items() if active(r,now)}
        except (OSError,ValueError,KeyError,AttributeError,TypeError):
            self._records={}
        self._loaded=True

    def _save(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile("w",dir=self.path.parent,delete=False) as f:
            try:
                json.dump(dict(results=self._records,attempts=self._attempts),f,separators=(",",":"))
                f.close()
                os.replace(f.name,self.path)
            finally:
                Path(f.name).unlink(missing_ok=True)

    def tick(self,reviews):
        now=time.time()
        if not self._loaded:
            self._load(now)
        self._retry={k:t for k,t in self._retry.items() if t>now}
        self._attempts=[x for x in self._attempts if now-86400<x<=now]
        self._records={k:r for k,r in self._records.items() if active(r,now)}
        self._stats=dict(self._stats,checks24h=len(self._attempts),phase="idle")
        if not isinstance(reviews,dict) or not self.allowed():
            self._stats["phase"]="paused"
            return
        if len(self._attempts)>=_MAX_PER_DAY:
            self._stats["phase"]="daily_limit"
            return
        todo=[]
        for e,chapters,until,expires in self.fastcast.snapshot()[0]:
            if min(until,expires)<now+210 or not 0<=now-e.get("_checked",0)<86400:
                continue
            review=reviews.get(e["mediaId"],{})
            if (not isinstance(review,dict) or review.get("disabled") or review.get("revoked")
                    or not isinstance(review.get("episode",{}),dict) or any(
                        review.get("episode",{}).get(flag) for flag in ("disabled","revoked"))
                    or not isinstance(review.get("chapters",{}),dict)):
                continue
            for c in chapters:
                key=binding(e,c)
                segment="{canonicalEventKey}:{startSeconds}:{endSeconds}".format_map(c)
                if not key or key in self._records or key in self._retry or segment in review.get("chapters",{}):
                    continue
                if transcript_ready(c["_transcript"], c["endSeconds"]-c["startSeconds"]):
                    todo.append((e,c,key))
        if not todo:
            return
        # Complete shorter checks first when the board is only briefly idle.
        # Break ties using the number of distinct calls and the game date.
        e,c,key=max(todo,key=lambda task:(task[1]["startSeconds"]-task[1]["endSeconds"],
                                         len(task[1]["_transcript"]["plays"]), task[0]["date"]))
        self._attempts.append(now)
        self._save()
        self._stats.update(phase="checking",checks24h=len(self._attempts),startedAt=int(now))
        task=dict(url=e["mediaUrl"],start=c["startSeconds"],end=c["endSeconds"],duration=e["durationSeconds"])
        stage="browser"
        try:
            data=self.probe(self.state,task,self.allowed)
            if not isinstance(data,dict):
                raise ValueError("probe unavailable")
            if "failure" in data:
                if data["failure"] in ("timeout","media","duration","seek","play","samples"):
                    stage=data["failure"]
                raise ValueError("incomplete probe")
            stage="coverage"
            result=evaluate(c,data)
        except InterruptedError:
            self._retry[key]=now+300
            self._stats["phase"]="interrupted"
            return
        except (OSError,ValueError,subprocess.SubprocessError) as exc:
            self._retry[key]=now+3600
            self._stats.update(phase="unavailable",lastFailureAt=int(time.time()),
                               lastFailureStage="deadline" if isinstance(exc,TimeoutError) else stage)
            return
        completed=int(time.time())
        # Publish atomically, only for the measured binding. No approval
        # row is written to a game or a human review file.
        self._records={**self._records,key:dict(result,at=completed)}
        self._save()
        self._stats.update(phase="idle",lastCheck=completed)

    def start(self,reviews):
        def run():
            while True:
                try:
                    self.tick(reviews())
                except Exception:
                    self._stats.update(phase="unavailable",lastFailureAt=int(time.time()))
                time.sleep(90 if self._stats["phase"] in ("checking","unavailable") else 45)
        threading.Thread(target=run,daemon=True,name="sbb-commentary-check").start()
