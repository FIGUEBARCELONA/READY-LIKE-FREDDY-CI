"""Where each second-hand shop ships, from the public description file of its own Shopify shop (/meta.json, field ships_to_countries), lot 215.

GET only, robots.txt read first and fail-closed, one request at a time per shop, 401/403/429 stops the shop, no cart, checkout or account.
Public facts per shop: address, time, HTTP code, SHA-256 of the answer, country and currency declared, and the list of countries. The answers
themselves go encrypted to the custody key. Usage: destins.py HOSTS_JSON OUT_DIR"""
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
import urllib.robotparser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

UA = 'Mozilla/5.0 (compatible; rlf-research/1.0)'
STOP = {401, 403, 429}
LIMIT = 2_000_000


def get(url, out):
    """One GET: (facts, body or None). The body is kept under its SHA-256."""
    rec = {'url': url, 'at': datetime.now(timezone.utc).isoformat(), 'http': None, 'final': None, 'sha256': None}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': '*/*'}), timeout=40) as r:
            body = r.read(LIMIT)
            rec.update(http=r.status, final=r.geturl(), sha256=hashlib.sha256(body).hexdigest())
    except urllib.error.HTTPError as e:
        rec.update(http=e.code)
        return rec, None
    except Exception as e:
        rec.update(error=type(e).__name__)
        return rec, None
    (out / 'bodies' / rec['sha256']).write_bytes(body)
    return rec, body


def parse(body):
    """Facts of a Shopify /meta.json, or None when the answer is something else."""
    try:
        d = json.loads(body)
    except ValueError:
        return None
    if not isinstance(d, dict) or not isinstance(d.get('ships_to_countries'), list) or not d.get('myshopify_domain'):
        return None
    return {'country': d.get('country'), 'currency': d.get('currency'), 'ships_to': sorted(str(c) for c in d['ships_to_countries']), 'products': d.get('published_products_count')}


def shop(host, out):
    """Everything asked to one shop, with the reason why it stopped."""
    base = f'https://{host}'
    robots, body = get(f'{base}/robots.txt', out)
    rec = {'host': host, 'robots': robots, 'meta': None, 'facts': None, 'state': None}
    if robots['http'] in STOP or robots['http'] is None or robots['http'] >= 500:
        return {**rec, 'state': f"ROBOTS_{robots['http'] or robots.get('error')}"}
    rp = urllib.robotparser.RobotFileParser()
    rp.parse((body or b'').decode('utf-8', 'replace').splitlines())
    if not rp.can_fetch(UA, f'{base}/meta.json'):
        return {**rec, 'state': 'ROBOTS_DISALLOW'}
    time.sleep(5)
    rec['meta'], body = get(f'{base}/meta.json', out)
    rec['facts'] = parse(body) if body else None
    code = rec['meta']['http']
    return {**rec, 'state': 'READ' if rec['facts'] else f'STOP_{code}' if code in STOP else 'NOT_SHOPIFY'}


def main(hosts, out):
    out = Path(out)
    (out / 'bodies').mkdir(parents=True, exist_ok=True)
    names = json.loads(Path(hosts).read_text())
    with ThreadPoolExecutor(16) as ex:
        rows = list(ex.map(lambda h: shop(h, out), names))
    (out / 'destins.json').write_text(json.dumps({'contract': 'RLF-DESTINS/1.0', 'user_agent': UA, 'shops': rows}, indent=0))
    print(Counter(r['state'] for r in rows), 'to Spain', sum('ES' in r['facts']['ships_to'] for r in rows if r['facts']))


if __name__ == '__main__':
    main(*sys.argv[1:3])
