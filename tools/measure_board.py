"""Matched public timings from one deployment runner. Never log response bodies."""
from datetime import datetime
import http.client
import json
import os
import signal
import statistics
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


def run(base, day):
    target = urlsplit(base)
    if target.scheme != 'https' or not target.hostname or target.username:
        raise ValueError('Missing HTTPS base')
    routes = {'status':'/api/status','ribbon':'/api/ribbon-snapshot?date='+day,
              'diagnostics':'/api/history/worker-console?limit=10'}
    samples = {k:[] for k in routes}
    version = None
    for i in range(5):
        for name,path in routes.items():
            start=time.perf_counter()
            conn=http.client.HTTPSConnection(target.hostname, target.port, timeout=16)
            try:
                conn.request('GET',path,headers={'Cache-Control':'no-cache','Connection':'close'})
                resp=conn.getresponse()
                body=resp.read(3000000)
                elapsed=round((time.perf_counter()-start)*1000,1)
                d=json.loads(body)
                if resp.status!=200 or not d.get('ok'): continue
                if name=='ribbon' and (d.get('date')!=day or not isinstance(d.get('scoreRowsByLeague'),dict)): continue
                if name=='status': version=d.get('version')
                samples[name].append(elapsed)
            except (OSError,ValueError,http.client.HTTPException):
                pass
            finally:
                conn.close()
        time.sleep(.25)
    for name,times in samples.items():
        print('[public]',day,version,name,'ms',times,'median',statistics.median(times) if times else None,
              'errors',5-len(times),flush=True)


if __name__=='__main__':
    signal.alarm(150)
    run(os.environ['SBB_API_BASE_URL'], datetime.now(ZoneInfo('America/Los_Angeles')).date().isoformat())
