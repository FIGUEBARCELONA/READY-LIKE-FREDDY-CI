"""Second-hand Fred Perry pieces that a shop had on sale once (lot 215): the page is read from the public Common Crawl archive, or from the shop
itself when it still publishes it (items without `file`), one page at a time and with the rules of collect.py (robots, pauses, a refusal ends the
visit). It is kept whole for the governed reader; the photos it names are asked for, live, with the same rules.
The page bodies and the photos travel encrypted; the inventory holds facts only (address, archive coordinates, digests, photo addresses).
A collection, a search page or an article is not a piece: the page must describe one product.
Usage: collect_segona.py ITEMS.json OUT_DIR   (ITEMS: list of {page, at, file, offset, length, digest})"""
import concurrent.futures as cf
import gzip
import hashlib
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
from collections import defaultdict
from pathlib import Path

import collect as k
import collect_arxiu as a

LISTING = re.compile(r'/(?:collections?|categor[a-zíy]*|product-category|categoria-producto|tag|product-tag|marcas?|brands?|vendors?|marque|marke|search|blogs?|news|page)/(?!.*/(?:products?|producto|produit|prodotto|produkt)/)', re.I)
ONE_PRODUCT = re.compile(r'property=["\']og:type["\'][^>]*content=["\'](?:og:)?product|content=["\'](?:og:)?product["\'][^>]*property=["\']og:type|'
                         r'itemprop=["\']price["\']|single_add_to_cart_button|"@type"\s*:\s*"Product"|/cart/add', re.I)


HINT = re.compile(r"(?<![\w.])(?:19)?[5-9]0\s?['’]?(?:s|er|ies)\b|(?<![\w.])(?:20|'|-)?00['’]?s\b|\by2k\b|(?<![\w/.-])(?:19[5-9]\d|200\d)(?![\w/-])|\b(?:anys|a[nñ]os|anni|ann[eé]es|jaren|lata|anos)\s+['’]?(?:19)?[5-9]0\b", re.I)


def states_period(page, name, prods):
    """True when the address, the title or the product description may place the piece before 2010; only then are its photos asked for."""
    path = re.sub(r'[-_/]+', ' ', urllib.parse.unquote(urllib.parse.urlsplit(page).path))
    return bool(HINT.search(' . '.join([path, name] + [str(p.get('description') or '') for p in prods[:1]])))


def is_piece(page, body, prods):
    """True when the archived page is the page of one product."""
    if LISTING.search(urllib.parse.urlsplit(page).path):
        return False
    return len({str(p.get('name')) for p in prods}) == 1 or (not prods and bool(ONE_PRODUCT.search(body)))


def read_piece(it, pages, client=None):
    """Facts of one page (archived, or live when CLIENT is given), its body saved in PAGES, and the photo addresses it names."""
    row = {'host': urllib.parse.urlsplit(it['page']).netloc.lower(), 'page': it['page'], 'at_utc': a.now(), 'images': [],
           'archive': None if client else {f: it[f] for f in ('at', 'file', 'offset', 'length', 'digest')}}
    try:
        if client:
            raw = client.get(it['page'], 3.0)[1]
        else:
            raw, row['archive']['digest_ok'] = a.member(it)
        body = raw.decode('utf-8', 'replace')
        prods = k.products(body)
        title = re.search(r'<title[^>]*>(.*?)</title>', body, re.S | re.I)
        name = str((prods[0].get('name') if prods else '') or (html.unescape(title[1]).strip() if title else ''))[:200]
        row.update(page_sha256=hashlib.sha256(raw).hexdigest(), name=name)
        if not a.FRED.search(name + it['page']):
            row['status'] = 'NOT_FRED_PERRY'
        elif not is_piece(it['page'], body, prods):
            row['status'] = 'NOT_ONE_PRODUCT'
        else:
            (pages / f"{row['page_sha256']}.html.gz").write_bytes(gzip.compress(raw, 6, mtime=0))
            row['status'] = 'NO_PERIOD'
            if states_period(it['page'], name, prods):
                row['images'] = [{'url': u} for u in a.urls(it['page'], body, prods)]
                row['status'] = 'NO_PHOTO'
    except k.Parked as e:
        row['status'] = f'PARKED:{e}'
    except urllib.error.HTTPError as e:
        row['status'] = f'HTTP_{e.code}'
    except Exception as e:
        row['status'] = f"{'LIVE' if client else 'ARCHIVE'}:{type(e).__name__}"
    return row


def read_shop(items, pages):
    """All the pages that one shop still publishes, one after another."""
    client = k.Client()
    return [read_piece(it, pages, client) for it in items]


def main():
    """Read every archived page, then ask for the photos, first photo of every piece first."""
    items, out = json.load(open(sys.argv[1])), Path(sys.argv[2])
    photos, pages = out / 'photos', out / 'pages'
    for d in (photos, pages):
        d.mkdir(parents=True, exist_ok=True)
    live = defaultdict(list)
    for it in items:
        if 'file' not in it:
            live[urllib.parse.urlsplit(it['page']).netloc.lower()].append(it)
    with cf.ThreadPoolExecutor(3) as ex:
        rows = list(ex.map(lambda it: read_piece(it, pages), [it for it in items if 'file' in it]))
    with cf.ThreadPoolExecutor(12) as ex:
        rows += [r for part in ex.map(lambda some: read_shop(some, pages), live.values()) for r in part]
    by, t0 = defaultdict(list), time.monotonic()
    for n in range(k.MAX_IMAGES):
        for r in rows:
            if n < len(r['images']):
                by[urllib.parse.urlsplit(r['images'][n]['url']).netloc.lower()].append((r['page'], r['images'][n]))
    with cf.ThreadPoolExecutor(24) as ex:
        list(ex.map(lambda j: a.fetch_host(j, photos, t0), by.values()))
    n, m = defaultdict(int), defaultdict(int)
    for r in rows:
        if any(i.get('status') == 'OK' for i in r['images']):
            r['status'] = 'OK'
        n[r['status']] += 1
        for i in r['images']:
            m[i['status']] += 1
    (out / 'inventory.json').write_text(json.dumps({'contract': 'RLF-KB-SEGONA-FOTOS/1.0', 'user_agent': k.UA, 'items': rows}, ensure_ascii=False, indent=1))
    print(json.dumps({'items': len(rows), 'status': n, 'images': m, 'photos': len(list(photos.iterdir())), 'pages': len(list(pages.iterdir()))}))


if __name__ == '__main__':
    main()
