"""F5 (N-23, D-176-01): prefilter verdicts of the hosts found by the F5 pilot queries (tools/prefilter.py, unchanged copy).

One read-only GET of https://host/ after robots.txt (fail-closed); 401/403/429 parks the host; certificate verification on.
Output: verdicts.json (host, verdict, missing, requests) - plain per D-187-01 (public pages; no page bodies kept)."""
import datetime
import json
import ssl
import sys
import time
import urllib.error
import urllib.request

from tools import prefilter as pf

UA = 'RLF-CI/1.0 (READY LIKE FREDDY supplier verification; read-only; github.com/FIGUEBARCELONA)'
CTX = ssl.create_default_context()


def fetch(url):
    req = urllib.request.Request(url, headers={'User-Agent': UA}, method='GET')
    try:
        with urllib.request.urlopen(req, timeout=25, context=CTX) as r:
            return r.status, r.read(pf.MAX_BYTES)
    except urllib.error.HTTPError as e:
        return e.code, b''


hosts = json.load(open(sys.argv[1]))
out = []
for h in hosts:
    r = pf.prefilter_host(h, fetch, '.')
    d = r['data'] or {'host': h, 'verdict': 'HOLD_XARXA', 'reason': r['reason']}
    d.pop('signals', None)
    d['at'] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')
    out.append(d)
    time.sleep(1)
json.dump({'contract': pf.CONTRACT, 'hosts': len(hosts), 'results': out}, open(sys.argv[2], 'w'), ensure_ascii=False, indent=1)
print(json.dumps({v: sum(1 for x in out if x['verdict'] == v) for v in sorted({x['verdict'] for x in out})}))
