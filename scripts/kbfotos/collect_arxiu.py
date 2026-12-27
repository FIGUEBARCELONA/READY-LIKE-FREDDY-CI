"""KB photo collection for shop pages that no longer exist (lot 212): the page is read from the public Common Crawl archive with the
coordinates of the index (never from the shop), and only the product photos it names are asked for, live, with the same rules as
collect.py: GET only, robots.txt fail-closed per image host, 401/403/429 parks the host, paced per host, the brand's own site and
marketplaces are never contacted. The inventory keeps the archive file, offset, length, capture time and digest of every page.
With EXTRA.json a page that names one style and the whole official name of one of its colours also counts, and pieces that already have a front
view are left out.
With CODES.json (official style -> colour codes of the KB) the photos of a page are asked for only when its own product data name exactly one
of those codes (`page_codes`, with the text where each was read).
Usage: collect_arxiu.py ITEMS.json OUT_DIR [CODES.json [EXTRA.json]]   (ITEMS: list of {page, at, file, offset, length, digest})"""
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
    # a WARC record has its own header block; the ARC files of 2008 to 2012 have one line (address, IP, date, type, length) before the answer
    if raw[:5] == b'WARC/':
        http = raw.partition(b'\r\n\r\n')[2]
    else:
        line, _, rest = raw.partition(b'\n')
        http = rest[:int(line.split()[-1])]
    head, sep, body = http.partition(b'\r\n\r\n')
    if not sep:
        head, _, body = http.partition(b'\n\n')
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


def gallery(body):
    """Photos of the product gallery block of a Shopify page: the structured data often names only the first one."""
    m = re.search(r'<media-gallery\b.*?</media-gallery>', body, re.S | re.I)
    return [html.unescape(u) for u in re.findall(r'\bsrc=["\']([^"\']+\.(?:jpe?g|png|webp)[^"\']*)', m[0], re.I)] if m else []


def urls(page, body, prods):
    """Product photos named by the archived page; no request is made here."""
    first = [urllib.parse.urljoin(page, u) for u in shopify_images(body) or gallery(body)]
    client = type('Off', (), {'get': staticmethod(lambda *_a: (_ for _ in ()).throw(OSError('archived page: no live request')))})
    seen, out = set(), []
    for u in first + k.image_urls(page, body, prods, client):
        if u.startswith('http') and k.key(u) not in seen:
            seen.add(k.key(u))
            out.append(u)
    return out[:k.MAX_IMAGES]


CODES, NAMES, HAVE = {}, {}, set()


def plain(s):
    """A colour name without case, separators or double spaces."""
    return ' '.join(re.sub(r'[^a-z0-9]+', ' ', s.lower()).split())


FIELD = re.compile(r'(?<![A-Z0-9])([A-Z]{1,3}\d{2,5})(?:[^A-Z0-9]{0,3}([A-Z0-9]{3})(?![A-Z0-9]))?')


def flat(v):
    return html.unescape(re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', str(v or '')))).strip()


def product_texts(body, prods, images):
    """The texts in which the page speaks about its own product, never the related-products blocks."""
    out = []
    if prods:
        p = prods[0]
        out += [('jsonld.' + f, flat(p.get(f))) for f in ('sku', 'mpn', 'productID', 'model', 'name', 'description')]
        offers = p.get('offers')
        out += [('jsonld.offer.sku', flat(o.get('sku'))) for o in (offers if isinstance(offers, list) else [offers]) if isinstance(o, dict)]
    for name, rx in (('title', r'<title[^>]*>(.*?)</title>'), ('h1', r'<h1[^>]*>(.*?)</h1>'),
                     ('itemprop.sku', r'itemprop=["\'](?:sku|mpn|model|productID)["\'][^>]*?(?:content=["\']([^"\']+)|>([^<]+)<)'),
                     ('class.sku', r'class=["\'][^"\']*\bsku\b[^"\']*["\'][^>]*>([^<]{2,60})<')):
        m = re.search(rx, body, re.S | re.I)
        if m:
            out.append((name, flat(next((g for g in m.groups() if g), ''))))
    for m in re.finditer(r'<meta[^>]+>', body[:200_000], re.I):
        if re.search(r'(?:name|property)=["\'](?:og:)?(?:title|description)["\']', m[0], re.I):
            c = re.search(r'content=(["\'])(.*?)\1', m[0], re.S)
            out.append(('meta', flat(c[2]) if c else ''))
    m = re.search(r'"variants"\s*:\s*\[(.*?)\]', body, re.S)
    out += [('shopify.variant.sku', flat(x)) for x in re.findall(r'"sku"\s*:\s*"([^"]{3,60})"', m[1])[:40]] if m else []
    for lab in re.finditer(r'(?:style|product|model|manufacturer|mfr|sku|item|artikel|art|ref|r[eé]f[eé]rence|c[oó]digo|code)[^<>\w]{0,3}(?:code|no|nr|number|nummer|id)?\.?\s*[:#]\s*(?:<[^>]+>\s*){0,4}([A-Za-z]{1,3}\d{2,5}[^<]{0,12})', body, re.I):
        out.append(('label', flat(lab[1])))
    out += [('photo.file', urllib.parse.unquote(urllib.parse.urlsplit(u).path.rsplit('/', 1)[-1]).replace('_', ' ')) for u in images[:4]]
    return [(n, t) for n, t in out if t]


def page_codes(body, prods, images, colour):
    """Official KB codes that the page gives to its own product: {code: 'field: text'}."""
    found, styles = {}, {}
    for name, text in product_texts(body, prods, images):
        up = text.upper()
        for m in FIELD.finditer(up):
            style, col = m[1], m[2]
            if style not in CODES:
                continue
            styles.setdefault(style, f'{name}: {text[:80]}')
            if col in CODES[style]:
                found.setdefault(f'{style}-{col}', f'{name}: {text[max(0, m.start() - 20):m.end() + 20]}')
        for t in re.findall(r'(?<![A-Z0-9])[A-Z]{1,3}\d[0-9A-Z]{4,9}', up):  # written without separator: L6277102
            for n in range(3, len(t)):
                if t[:n] in CODES and t[n:n + 3] in CODES[t[:n]] and not t[n + 3:n + 4].isdigit():
                    found.setdefault(f'{t[:n]}-{t[n:n + 3]}', f'{name}: {text[:80]}')
    lead = re.match(r'\s*([A-Z0-9]{3})(?![A-Z0-9])', colour.upper())
    if not found and len(styles) == 1 and lead and lead[1] in CODES[next(iter(styles))]:  # style in one field, colour code in the colour field
        style = next(iter(styles))
        found[f'{style}-{lead[1]}'] = f'{styles[style]} | colour: {colour[:40]}'
    if not found and len(styles) == 1 and NAMES:  # one official style and the official name of one of its colours, whole
        style = next(iter(styles))
        said = {plain(colour)} | {plain(re.split(r'\s[-–|]\s|\sin\s', t)[-1]) for n, t in product_texts(body, prods, images) if n in ('jsonld.name', 'h1')}
        hits = {NAMES[style][x] for x in said if x in NAMES.get(style, {})}
        if len(hits) == 1:
            found[f'{style}-{hits.pop()}'] = f'{styles[style]} | official colour name: {" / ".join(sorted(said - {""}))[:80]}'
    return found, styles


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
            named = urls(it['page'], body, prods)
            row['status'] = 'NO_PHOTO'
            if CODES:
                found, styles = page_codes(body, prods, named, row['colour'])
                row.update(page_codes=sorted(found), code_evidence=found, styles=styles)
                if len(found) != 1:
                    row['status'] = 'AMBIGUOUS_CODE' if found else 'STYLE_ONLY' if styles else 'NO_CODE'
                    named = []
                elif set(found) <= HAVE:  # the KB already has a front view of this piece: its photos are not asked for
                    row['status'] = 'HAS_FRONT'
                    named = []
            row['images'] = [{'url': u} for u in named]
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
    if len(sys.argv) > 3:
        CODES.update({s: set(v) for s, v in json.load(open(sys.argv[3])).items()})
    if len(sys.argv) > 4:  # {"names": {style: {official colour name: code}}, "have": [codes with a front view]}
        extra = json.load(open(sys.argv[4]))
        NAMES.update(extra['names'])
        HAVE.update(extra['have'])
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
