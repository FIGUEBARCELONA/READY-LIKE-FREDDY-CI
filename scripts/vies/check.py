"""P-05 second source: validate declared EU VAT numbers against the official VIES REST service (European Commission).

GET only, robots fail-closed, one request every 4 s, retries only on the member-state-unavailable errors VIES reports.
Each raw JSON answer is stored with its SHA-256 in the manifest; nothing is interpreted here.
"""
import hashlib
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import datetime, timezone

UA = 'RLF-agent/1.0 (+VAT number validation; GET only)'
BASE = 'https://ec.europa.eu/taxation_customs/vies/rest-api/ms/{ms}/vat/{number}'
RETRY = ('MS_UNAVAILABLE', 'MS_MAX_CONCURRENT_REQ', 'GLOBAL_MAX_CONCURRENT_REQ', 'SERVICE_UNAVAILABLE', 'TIMEOUT')


def robots(url: str) -> str:
    """Return ROBOTS_RULE/ROBOTS_ABSENT when the url may be fetched, else the refusal reason (fail-closed)."""
    p = urllib.parse.urlsplit(url)
    rp = urllib.robotparser.RobotFileParser()
    try:
        with urllib.request.urlopen(urllib.request.Request(f'{p.scheme}://{p.netloc}/robots.txt', headers={'User-Agent': UA}), timeout=30) as r:
            rp.parse(r.read().decode('utf-8', 'replace').splitlines())
    except urllib.error.HTTPError as e:
        return 'ROBOTS_ABSENT' if e.code in (404, 410) else f'ROBOTS_UNREADABLE_{e.code}'
    except Exception as e:
        return f'ROBOTS_UNREADABLE_{type(e).__name__}'
    return 'ROBOTS_RULE' if rp.can_fetch(UA, url) else 'ROBOTS_DISALLOW'


def fetch(url: str) -> tuple[int, bytes]:
    """GET url and return (HTTP status, body); HTTP errors return their own body."""
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def main(src: str, out: str) -> None:
    """Validate every {ms, number} in src into out/ with a manifest of SHA-256 hashes."""
    items, manifest = json.load(open(src)), []
    first = BASE.format(ms=items[0]['ms'], number=items[0]['number'])
    gate = robots(first)
    for i, it in enumerate(items):
        url = BASE.format(ms=it['ms'], number=urllib.parse.quote(it['number']))
        rec = {'key': it['key'], 'ms': it['ms'], 'number': it['number'], 'url': url, 'robots': gate}
        if gate in ('ROBOTS_RULE', 'ROBOTS_ABSENT'):
            for attempt in range(4):
                rec['at_utc'] = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
                try:
                    status, body = fetch(url)
                except Exception as e:
                    rec['error'] = f'{type(e).__name__}: {e}'
                    status, body = None, b''
                rec['status'], rec['attempts'] = status, attempt + 1
                if body:
                    try:
                        err = json.loads(body).get('userError') or ''
                    except Exception:
                        err = ''
                    if err in RETRY and attempt < 3:
                        time.sleep(30 * (attempt + 1))
                        continue
                    rec['file'] = f"{it['ms']}_{it['number']}.json"
                    rec['sha256'] = hashlib.sha256(body).hexdigest()
                    open(f"{out}/{rec['file']}", 'wb').write(body)
                break
            time.sleep(4)
        manifest.append(rec)
    json.dump(manifest, open(f'{out}/manifest.json', 'w'), indent=1, ensure_ascii=False)
    print(gate, sum(1 for m in manifest if m.get('sha256')), 'answers of', len(manifest))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
