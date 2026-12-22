"""Product facts (name, SKU, MPN, colour) that public shop pages declare for Fred Perry items whose URL has no style code (lot 210).
Facts only: no page text, no images. robots.txt fail-closed, 401/403/429 parks the host, DENY list of collect.py applies.
Usage: facts.py pages.json part out_dir  (pages.json: list of parts, each {host: [url, ...]})."""
import hashlib
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'kbfotos'))
from collect import Client, Parked, products  # noqa: E402

CODE = re.compile(r'(?<![A-Za-z0-9])((?:FP)?[A-Z]{1,3}\d{2,5}[A-Z]?)\s?[-_/. ]?\s?([0-9A-Z]{3})(?![A-Za-z0-9])')
GAP, BUDGET = 4.0, 92 * 60


def page_facts(body):
    """Declared product data, and the style-colour codes printed in the visible text next to the word SKU or in the product data."""
    prods = products(body)
    first = prods[0] if prods else {}
    title = re.search(r'<title[^>]*>(.*?)</title>', body, re.S | re.I)
    brand = first.get('brand')
    offers = first.get('offers') or {}
    offers = offers[0] if isinstance(offers, list) and offers else offers
    out = {'name': str(first.get('name') or (html.unescape(title[1]).strip() if title else ''))[:200], 'brand': str(brand.get('name') if isinstance(brand, dict) else brand or '')[:60]}
    for k in ('sku', 'mpn', 'productID', 'color'):
        out[k.lower()] = str(first.get(k) or (offers.get(k) if isinstance(offers, dict) else '') or '')[:80]
    text = html.unescape(re.sub(r'<[^>]+>', ' ', re.sub(r'<(script|style)\b.*?</\1>', ' ', body, flags=re.S | re.I)))
    found = {f'{a}-{b}' for a, b in CODE.findall(' '.join([out['name'], out['sku'], out['mpn'], out['productid'], str(first.get('description') or '')[:3000]]))}
    near = {f'{a}-{b}' for m in re.finditer(r'(?i)\b(sku|mpn|art(?:icle|ikel|icolo)?|ref(?:er[a-zè]+)?|style|model+o?|code|cod)\b.{0,60}', text) for a, b in CODE.findall(m[0])}
    out['codes'], out['near_codes'] = sorted(x for x in found if re.search(r'\d', x.split('-')[1])), sorted(x for x in near if re.search(r'\d', x.split('-')[1]))[:6]
    return out


def lane(host, urls, t0):
    c, rows = Client(), []
    for u in urls:
        row = {'host': host, 'page': u, 'at_utc': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
        rows.append(row)
        if time.monotonic() - t0 > BUDGET:
            row['status'] = 'BUDGET'
            continue
        try:
            final, raw = c.get(urllib.parse.quote(u, safe=":/?&=%#+,;@!$'()*~[]"), GAP)
            row.update(final_url=final, page_sha256=hashlib.sha256(raw).hexdigest(), status='OK', **page_facts(raw.decode('utf-8', 'replace')))
        except Parked as e:
            row['status'] = f'PARKED:{e}'
            if str(e) != 'ROBOTS':
                break
        except urllib.error.HTTPError as e:
            row['status'] = f'HTTP_{e.code}'
        except Exception as e:
            row['status'] = f'ERROR:{type(e).__name__}'
    return rows


if __name__ == '__main__':
    part, dest = json.load(open(sys.argv[1]))[int(sys.argv[2])], Path(sys.argv[3])
    dest.mkdir(exist_ok=True)
    t0, rows = time.monotonic(), []
    with ThreadPoolExecutor(32) as ex:
        for r in ex.map(lambda kv: lane(*kv, t0), sorted(part.items())):
            rows += r
    (dest / f'facts_{sys.argv[2]}.json').write_text(json.dumps({'contract': 'RLF-KB-FACTS/1.0', 'items': rows}, ensure_ascii=False, indent=0))
    print(len(rows), sum(r['status'] == 'OK' for r in rows), sum(bool(r.get('codes') or r.get('near_codes')) for r in rows))
