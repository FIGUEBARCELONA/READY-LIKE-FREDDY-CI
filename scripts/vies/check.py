"""P-05 second source: validate declared EU VAT numbers against the official VIES REST service (European Commission).

C-209-06: an item that carries `trader` (name, street, postal code, city as the shop declares them) also gets the official
approximate-match check (POST /check-vat-number, read only: it answers whether the member state matches the declared data;
for member states that publish no name, e.g. ES and DE). Otherwise GET only, robots fail-closed, one request every 4 s, retries only on the member-state-unavailable errors VIES reports.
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
APPROX = 'https://ec.europa.eu/taxation_customs/vies/rest-api/check-vat-number'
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
        if it.get('trader') and gate in ('ROBOTS_RULE', 'ROBOTS_ABSENT'):
            t = it['trader']
            payload = {'countryCode': it['ms'], 'vatNumber': it['number'], 'traderName': t.get('name', ''), 'traderStreet': t.get('street', ''),
                       'traderPostalCode': t.get('postal_code', ''), 'traderCity': t.get('city', ''), 'traderCompanyType': t.get('company_type', '')}
            arec = {'key': it['key'], 'kind': 'APPROXIMATE', 'url': APPROX, 'request': payload, 'robots': robots(APPROX),
                    'at_utc': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
            if arec['robots'] in ('ROBOTS_RULE', 'ROBOTS_ABSENT'):
                req = urllib.request.Request(APPROX, data=json.dumps(payload).encode(), method='POST',
                                             headers={'User-Agent': UA, 'Accept': 'application/json', 'Content-Type': 'application/json'})
                for attempt in range(4):
                    try:
                        with urllib.request.urlopen(req, timeout=60) as r:
                            arec['status'], body = r.status, r.read()
                    except urllib.error.HTTPError as e:
                        arec['status'], body = e.code, e.read()
                    except Exception as e:
                        arec['error'], body = f'{type(e).__name__}: {e}', b''
                    arec['attempts'] = attempt + 1
                    if any(w.get('error') in RETRY for w in (json.loads(body or b'{}').get('errorWrappers') or [])) and attempt < 3:
                        time.sleep(30 * (attempt + 1))
                        continue
                    break
                if body:
                    arec["file"] = f"{it['ms']}_{it['number']}_approx{i}.json"
                    arec['sha256'] = hashlib.sha256(body).hexdigest()
                    open(f"{out}/{arec['file']}", 'wb').write(body)
            manifest.append(arec)
            time.sleep(4)
    json.dump(manifest, open(f'{out}/manifest.json', 'w'), indent=1, ensure_ascii=False)
    print(gate, sum(1 for m in manifest if m.get('sha256')), 'answers of', len(manifest))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
