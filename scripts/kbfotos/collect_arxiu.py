"""KB photo collection for shop pages that no longer exist (lot 212): the page is read from the public Common Crawl archive with the
coordinates of the index (never from the shop), and only the product photos it names are asked for, live, with the same rules as
collect.py: GET only, robots.txt fail-closed per image host, 401/403/429 parks the host, paced per host, the brand's own site and
marketplaces are never contacted. The inventory keeps the archive file, offset, length, capture time and digest of every page.
Usage: collect_arxiu.py ITEMS.json OUT_DIR   (ITEMS: list of {page, at, file, offset, length, digest})"""
import base64
import concurrent.futures as cf
import gzip
import hashlib
import html
import io
import json
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

import collect as k

ARCHIVE = 'https://data.commoncrawl.org/'
FRED = re.compile(r'fred\s*[-_]?\s*perry', re.I)


def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def member(it, tries=8):
    """One archive member: (body bytes, digest matches)."""
    wait, off, ln = 8.0, int(it['offset']), int(it['length'])
    for _ in range(tries):
        try:
            req = urllib.request.Request(ARCHIVE + it['file'], headers={'User-Agent': k.UA, 'Range': f'bytes={off}-{off + ln - 1}'})
            with urllib.request.urlopen(req, timeout=90) as r:
                raw = gzip.decompress(r.read())
            break
        except urllib.error.HTTPError as e:
            if e.code not in (403, 429, 500, 502, 503, 504):
                raise
        except OSError:
            pass
        time.sleep(wait + random.random() * wait)  # Common Crawl asks clients to slow down
        wait = min(wait * 2, 240.0)
    else:
        raise OSError('archive gave up')
    http = raw.partition(b'\r\n\r\n')[2]
    head, _, body = http.partition(b'\r\n\r\n')
    body = body[:-4] if body.endswith(b'\r\n\r\n') else body
    ok = base64.b32encode(hashlib.sha1(body).digest()).decode() == it['digest']
    if re.search(rb'(?im)^content-encoding:\s*gzip', head) and body[:2] == b'\x1f\x8b':
        body = gzip.decompress(body)
    return body, ok


def shopify_images(body):
    """Photo list of the product JSON inside an archived Shopify page."""
    out = []
    for m in re.finditer(r'"images"\s*:\s*(\[(?:\s*"(?:[^"\\]|\\.)*"\s*,?)+\])', body):
        try:
            out += [u for u in json.loads(m[1]) if '/products/' in u or '/files/' in u]
        except ValueError:
            continue
        if out:
            break
    return out


def urls(page, body, prods):
    """Product photos named by the archived page; no request is made here."""
    first = [urllib.parse.urljoin(page, u) for u in shopify_images(body)]
    client = type('Off', (), {'get': staticmethod(lambda *_a: (_ for _ in ()).throw(OSError('archived page: no live request')))})
    seen, out = set(), []
    for u in first + k.image_urls(page, body, prods, client):
        if u.startswith('http') and k.key(u) not in seen:
            seen.add(k.key(u))
            out.append(u)
    return out[:k.MAX_IMAGES]


def read_page(it):
    """Facts of one archived page and the photo URLs it names."""
    p = urllib.parse.urlsplit(it['page'])
    row = {'host': p.netloc.lower(), 'page': it['page'], 'final_url': it['page'], 'at_utc': now(), 'images': [],
           'archive': {f: it[f] for f in ('at', 'file', 'offset', 'length', 'digest')}}
    try:
        raw, ok = member(it)
        row['archive']['digest_ok'] = ok
        body = raw.decode('utf-8', 'replace')
        prods = k.products(body)
        first = prods[0] if prods else {}
        title = re.search(r'<title[^>]*>(.*?)</title>', body, re.S | re.I)
        row.update(page_sha256=hashlib.sha256(raw).hexdigest(), name=str(first.get('name') or (html.unescape(title[1]).strip() if title else ''))[:200],
                   sku=str(first.get('sku') or '')[:80], mpn=str(first.get('mpn') or '')[:80], colour=str(first.get('color') or '')[:80])
        if not FRED.search(row['name'] + json.dumps(first.get('brand') or '') + it['page']):
            row['status'] = 'NOT_FRED_PERRY'
        else:
            row['images'] = [{'url': u} for u in urls(it['page'], body, prods)]
            row['status'] = 'NO_PHOTO'
    except Exception as e:
        row['status'] = f'ARCHIVE:{type(e).__name__}'
    return row


def fetch_host(jobs, photos, t0):
    """All photos of one image host, one after another."""
    c = k.Client()
    for page, im in jobs:
        im['at_utc'] = now()
        if time.monotonic() - t0 > k.BUDGET:
            im['status'] = 'BUDGET'
            continue
        try:
            shop = urllib.parse.urlsplit(page).netloc.lower() == urllib.parse.urlsplit(im['url']).netloc.lower()
            data = c.get(im['url'], 3.0 if shop else 1.0)[1]
            if len(data) > k.MAX_BYTES:
                im['status'] = 'TOO_LARGE'
                continue
            with Image.open(io.BytesIO(data)) as pic:
                pic.load()
                im.update(format=pic.format, width=pic.width, height=pic.height)
            im.update(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), status='OK' if min(im['width'], im['height']) >= k.MIN_SIDE else 'SMALL')
            (photos / im['sha256']).write_bytes(data)
        except k.Parked as e:
            im['status'] = f'PARKED:{e}'
        except urllib.error.HTTPError as e:
            im['status'] = f'HTTP_{e.code}'
        except Exception as e:
            im['status'] = f'ERROR:{type(e).__name__}'


def main():
    items, out = json.load(open(sys.argv[1])), Path(sys.argv[2])
    photos = out / 'photos'
    photos.mkdir(parents=True, exist_ok=True)
    with cf.ThreadPoolExecutor(3) as ex:
        rows = list(ex.map(read_page, items))
    by, t0 = defaultdict(list), time.monotonic()
    for n in range(k.MAX_IMAGES):  # first photo of every page first: if time runs out, every piece has a front view
        for r in rows:
            if n < len(r['images']):
                by[urllib.parse.urlsplit(r['images'][n]['url']).netloc.lower()].append((r['page'], r['images'][n]))
    with cf.ThreadPoolExecutor(24) as ex:
        list(ex.map(lambda j: fetch_host(j, photos, t0), by.values()))
    n, m = defaultdict(int), defaultdict(int)
    for r in rows:
        if any(i.get('status') == 'OK' for i in r['images']):
            r['status'] = 'OK'
        n[r['status']] += 1
        for i in r['images']:
            m[i['status']] += 1
    (out / 'inventory.json').write_text(json.dumps({'contract': 'RLF-KB-FOTOS/1.0', 'user_agent': k.UA, 'items': rows}, ensure_ascii=False, indent=1))
    print(json.dumps({'items': len(rows), 'status': n, 'images': m, 'photos': len(list(photos.iterdir())), 'bytes': sum(p.stat().st_size for p in photos.iterdir()),
                      'digest_ok': sum(bool(r['archive'].get('digest_ok')) for r in rows)}))


if __name__ == '__main__':
    main()
