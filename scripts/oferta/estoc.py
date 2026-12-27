"""Live count of Fred Perry pieces on sale in European second-hand shops, from the product sitemaps of a collection tar (lot 215).

GET only, robots fail-closed, one request every 20 s per shop, 401/403/429 or an anti-bot page stops the shop, no cart, checkout or account, no photos.
Usage: estoc.py COLLECT_TAR PAGES_DIR OUT_JSON. The facts (URL, price, currency, availability, title, page SHA-256) are public; pages stay encrypted."""
import gzip
import hashlib
import html
import json
import re
import sys
import tarfile
import time
import urllib.parse
import urllib.robotparser
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'n29'))
import offers as n29  # noqa: E402

MAX_PAGES = 60
OLD = re.compile(r'(?<!\d)(?:19)?[5-9]0\W?s\b|made[\W_]in[\W_]england|vintage|(?<!\d)00\W?s\b|(?<!\d)19[5-9]\d(?!\d)|deadstock|retro', re.I)
OUT = {'outofstock', 'soldout', 'discontinued'}


def listings(tar, shop):
    """Product URLs whose address, image title or caption in the sitemap names the brand, and how many addresses the sitemaps list in all."""
    names, out, total = {Path(n).name.split('.')[0]: n for n in tar.getnames()}, [], 0
    for r in shop.get('requests', []):
        if r.get('kind') != 'sitemap' or r.get('http') != 200 or r.get('sha256') not in names:
            continue
        raw = tar.extractfile(names[r['sha256']]).read()
        raw = gzip.decompress(raw) if raw[:2] == b'\x1f\x8b' else raw
        for block in re.findall(r'<url>(.*?)</url>', raw.decode('utf-8', 'replace'), re.S):
            m = re.search(r'<loc>\s*(?:<!\[CDATA\[)?\s*([^<\s\]]+)', block)
            if not m:
                continue
            total += 1
            u = html.unescape(m[1])
            if n29.BRAND.search(urllib.parse.unquote(html.unescape(block))) and not re.search(r'/(?:collections?|categor\w*|product-category|brands?|marca|marques?|blogs?|tag|product-tag)/[^/]+/?$', u) and u not in out:
                out.append(u)
    return out, total


def order(urls):
    """The same addresses, first the ones that date the piece by themselves (a decade, «made in England», «vintage»), so that the page limit never leaves them out."""
    return sorted(urls, key=lambda u: not OLD.search(urllib.parse.unquote(urllib.parse.urlsplit(u).path)))


def facts(body):
    """Price, currency, availability and title declared by the page's own product data."""
    out = {'price': None, 'currency': None, 'availability': None, 'title': None}
    for m in re.finditer(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', body, re.S | re.I):
        try:
            todo = [json.loads(m[1].strip())]
        except ValueError:
            continue
        while todo:
            x = todo.pop(0)
            if isinstance(x, list):
                todo += x
            elif isinstance(x, dict):
                todo += [v for k, v in x.items() if k in ('@graph', 'mainEntity', 'hasVariant')]
                kind = x.get('@type')
                if 'Product' in (kind if isinstance(kind, list) else [kind]) or kind == 'ProductGroup':
                    out['title'] = out['title'] or str(x.get('name') or '')[:160]
                    offers = x.get('offers')
                    for o in offers if isinstance(offers, list) else [offers]:
                        if isinstance(o, dict):
                            spec = o.get('priceSpecification')
                            spec = (spec[0] if isinstance(spec, list) and spec else spec) or {}
                            out['price'] = out['price'] or o.get('price') or o.get('lowPrice') or spec.get('price')
                            out['currency'] = out['currency'] or o.get('priceCurrency') or spec.get('priceCurrency')
                            state = str(o.get('availability') or '').rsplit('/', 1)[-1].lower()
                            if state and out['availability'] != 'instock':
                                out['availability'] = 'instock' if state in ('instock', 'limitedavailability', 'onlineonly') else state
    for field, prop in (('price', 'price:amount'), ('currency', 'price:currency')):
        m = re.search(rf'<meta[^>]+property="(?:og|product):{prop}"[^>]+content="([^"]+)"', body)
        out[field] = out[field] or (m[1] if m else None)
    m = re.search(r'<title[^>]*>(.*?)</title>', body, re.S | re.I)
    out['title'] = out['title'] or (html.unescape(m[1]).strip()[:160] if m else None)
    return out


def main():
    """Read every listed page and write the facts."""
    pages = Path(sys.argv[2])
    pages.mkdir(parents=True, exist_ok=True)
    rows, shops_out = [], []
    with tarfile.open(sys.argv[1]) as tar:
        shops = json.load(tar.extractfile('collect_report.json'))['results']
        found = {s['host']: (*listings(tar, s), n29.unread(tar, s)) for s in shops}
    for host, (urls, total, unread) in found.items():
        shop = {'host': host, 'listed': len(urls), 'addresses': total, 'unread': unread, 'state': 'READ'}
        shops_out.append(shop)
        if not urls:
            continue
        st, body, _ = n29.read(f'https://{host}/robots.txt')
        if st != 200:
            shop['state'] = f'ROBOTS_{st}'
            continue
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(body.decode('utf-8', 'replace').splitlines())
        for u in order(urls)[:MAX_PAGES]:
            row = {'host': host, 'url': u, 'at_utc': datetime.now(timezone.utc).isoformat()}
            rows.append(row)
            if not rp.can_fetch(n29.UA, u):
                row['state'] = 'ROBOTS_DISALLOW'
                continue
            time.sleep(n29.GAP_S)
            st, body, _ = n29.read(u)
            row |= {'http': st, 'state': 'CAPTURED' if st == 200 else 'NOT_CAPTURED'}
            if st in (401, 403, 429) or n29.is_challenge(body):
                row['state'], shop['state'] = 'NOT_CAPTURED', f'STOPPED_{st}'
                break
            if st == 200:
                row['sha256'] = hashlib.sha256(body).hexdigest()
                (pages / f"{row['sha256']}.html").write_bytes(body)
                row |= facts(body.decode('utf-8', 'replace'))
    Path(sys.argv[3]).write_text(json.dumps({'contract': 'RLF-OFERTA-FP/1.0', 'shops': shops_out, 'rows': rows}, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    on_sale = [r for r in rows if r.get('state') == 'CAPTURED' and r.get('availability') not in OUT]
    print(json.dumps({'shops': len(shops_out), 'read': sum(not s['unread'] for s in shops_out), 'listed': sum(s['listed'] for s in shops_out), 'captured': sum(r.get('state') == 'CAPTURED' for r in rows),
                      'on_sale': len(on_sale), 'shops_on_sale': len({r['host'] for r in on_sale})}))


if __name__ == '__main__':
    main()
