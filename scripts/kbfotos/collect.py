"""KB photo collection (lot 210, D-111-08/D-210-02): product photos of Fred Perry items on public shop pages, with an inventory row
for every photo (origin URL, page, UTC time, SHA-256, size). GET only; robots.txt is honoured fail-closed for page and image hosts;
401/403/429 parks the host with no retry; minimum gap per host. Marketplaces that forbid automated access and the brand's own site are
never contacted. Usage: collect.py items.json out_dir. out_dir/photos holds the originals, out_dir/inventory.json facts only."""
import concurrent.futures as cf
import hashlib
import html
import io
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

UA = 'RLF-CI/1.0 (READY LIKE FREDDY knowledge base; read-only; github.com/FIGUEBARCELONA)'
DENY = re.compile(r'(^|\.)(vinted|wallapop|ebay|fredperry|fred-perry)\.', re.I)
GAP, MAX_IMAGES, MAX_BYTES, MIN_SIDE, BUDGET = 6.0, 8, 12 * 1024 * 1024, 400, 40 * 60


class Parked(Exception):
    """The host refused access: stop it."""


class Client:
    """One lane: paced GETs with a robots decision per host."""

    def __init__(self):
        self.last, self.robots, self.parked = defaultdict(float), {}, {}

    def raw(self, url, gap=GAP):
        host = urllib.parse.urlsplit(url).netloc.lower()
        if DENY.search(host):
            raise Parked('DENIED_HOST')
        if host in self.parked:
            raise Parked(self.parked[host])
        time.sleep(max(0.0, self.last[host] + gap - time.monotonic()))
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA}), timeout=25) as r:
                if DENY.search(urllib.parse.urlsplit(r.geturl()).netloc.lower()):
                    raise Parked('DENIED_HOST')
                return r.geturl(), r.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 429):
                self.parked[host] = f'HTTP_{e.code}'
                raise Parked(self.parked[host]) from e
            raise
        finally:
            self.last[host] = time.monotonic()

    def allowed(self, url):
        p = urllib.parse.urlsplit(url)
        host = p.netloc.lower()
        if host not in self.robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                rp.parse(self.raw(f'{p.scheme}://{host}/robots.txt')[1].decode('utf-8', 'replace').splitlines())
            except urllib.error.HTTPError as e:
                rp = True if e.code in (404, 410) else None
            except (OSError, Parked, ValueError):
                rp = None
            self.robots[host] = rp
        rp = self.robots[host]
        return rp is True or (rp is not None and rp.can_fetch(UA, url))

    def get(self, url, gap=GAP):
        if not self.allowed(url):
            raise Parked('ROBOTS')
        return self.raw(url, gap)


def products(body):
    """JSON-LD Product objects of the page."""
    out = []

    def walk(x):
        if isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, dict):
            t = x.get('@type')
            if t in ('Product', 'ProductGroup') or (isinstance(t, list) and 'Product' in t):
                out.append(x)
            for k in ('@graph', 'mainEntity', 'hasVariant'):
                walk(x.get(k) or [])
    for m in re.finditer(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', body, re.S | re.I):
        try:
            walk(json.loads(html.unescape(m[1]) if '&quot;' in m[1] else m[1]))
        except ValueError:
            continue
    return out


def key(url):
    """Same photo in another size -> same key."""
    p = urllib.parse.urlsplit(url).path.lower()
    return re.sub(r'(_\d*x\d*|-\d+x\d+)(?=(@2x)?\.\w+$)', '', p)


def attrs(tag):
    """Attributes of one HTML tag, any order and quote."""
    return {k.lower(): html.unescape(a or b) for k, a, b in re.findall(r'([\w:-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', tag)}


def by_style_code(page, body):
    """Photos in the page whose file name or alt text carries the style code of the page's own SKU (style-colour in the URL)."""
    m = re.search(r'(?<![a-z0-9])([a-z]{1,3}\d{2,5})[-_ ]?([0-9a-z]{3})(?![a-z0-9])', urllib.parse.unquote(page.lower()).rsplit('/', 1)[-1])
    if not m:
        return []
    code, out = m[1], []
    for tag in re.findall(r'<(?:img|a|source)\b[^>]+>', body, re.I):
        a = attrs(tag)
        urls = [a[k] for k in ('data-zoom-image', 'data-large', 'data-src', 'data-original', 'data-lazy', 'href', 'src') if a.get(k)]
        for k in ('data-srcset', 'srcset'):
            urls += [c.split()[0] for c in a.get(k, '').split(', ') if c.split()][-1:]
        urls = [u for u in urls if re.search(r'\.(jpe?g|png|webp)(\?|$)', u, re.I)]
        text = a.get('alt', '') + ' ' + a.get('title', '')
        out += [u for u in urls[:1] if code in (text + u.rsplit('/', 1)[-1]).lower()]
    return out


def image_urls(page, body, prods, client):
    """Product photo URLs only: Shopify product JSON, JSON-LD, WooCommerce gallery, then og:image or photos named with the style code."""
    found = []
    if 'cdn.shopify.com' in body or '/cdn/shop/' in body:
        try:
            js = page.split('?')[0].rstrip('/') + '.js'
            found += [i for i in json.loads(client.get(js)[1]).get('images', []) if isinstance(i, str)]
        except (OSError, ValueError, Parked, AttributeError):
            pass
    for p in prods:
        im = p.get('image') or []
        for i in im if isinstance(im, list) else [im]:
            i = i.get('url') or i.get('contentUrl') if isinstance(i, dict) else i
            found += [i] if isinstance(i, str) else []
    found += [html.unescape(u) for u in re.findall(r'data-large_image="([^"]+)"', body)]
    if not found:
        metas = [attrs(t) for t in re.findall(r'<meta\b[^>]+>', body, re.I)]
        found += by_style_code(page, body)
        found += [a['content'] for a in metas if a.get('content') and (a.get('property') or a.get('name') or a.get('itemprop') or '').lower()
                  in ('og:image', 'og:image:secure_url', 'twitter:image', 'image')]
    seen, out = set(), []
    for u in found:
        u = urllib.parse.urljoin(page, u.strip())
        if u.startswith('http') and key(u) not in seen:
            seen.add(key(u))
            out.append(urllib.parse.quote(u, safe=":/?&=%#+,;@!$'()*~[]"))
    return out[:MAX_IMAGES]


def lane(host, paths, photos, t0):
    """All items of one shop, one after another."""
    c, rows = Client(), []
    for path in paths:
        row = {'host': host, 'page': urllib.parse.urljoin(f'https://{host}', path), 'at_utc': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'images': []}
        rows.append(row)
        if time.monotonic() - t0 > BUDGET:
            row['status'] = 'BUDGET'
            continue
        try:
            page, raw = c.get(row['page'])
            body = raw.decode('utf-8', 'replace')
            prods = products(body)
            first = prods[0] if prods else {}
            title = re.search(r'<title[^>]*>(.*?)</title>', body, re.S | re.I)
            row.update(final_url=page, page_sha256=hashlib.sha256(raw).hexdigest(), name=str(first.get('name') or (html.unescape(title[1]).strip() if title else ''))[:200],
                       sku=str(first.get('sku') or '')[:80], mpn=str(first.get('mpn') or '')[:80], colour=str(first.get('color') or '')[:80])
            if not re.search(r'fred\s*-?perry', row['name'] + json.dumps(first.get('brand') or '') + page, re.I):
                row['status'] = 'NOT_FRED_PERRY'
                continue
            for u in image_urls(page, body, prods, c):
                im = {'url': u, 'at_utc': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
                row['images'].append(im)
                try:
                    data = c.get(u, 1.5 if urllib.parse.urlsplit(u).netloc != host else GAP)[1]
                    if len(data) > MAX_BYTES:
                        im['status'] = 'TOO_LARGE'
                        continue
                    with Image.open(io.BytesIO(data)) as pic:
                        pic.load()
                        im.update(format=pic.format, width=pic.width, height=pic.height)
                    im.update(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), status='OK' if min(im['width'], im['height']) >= MIN_SIDE else 'SMALL')
                    (photos / im['sha256']).write_bytes(data)
                except Parked as e:
                    im['status'] = f'PARKED:{e}'
                except Exception as e:
                    im['status'] = f'ERROR:{type(e).__name__}'
            row['status'] = 'OK' if any(i['status'] == 'OK' for i in row['images']) else 'NO_PHOTO'
        except Parked as e:
            row['status'] = f'PARKED:{e}'
        except urllib.error.HTTPError as e:
            row['status'] = f'HTTP_{e.code}'
        except Exception as e:
            row['status'] = f'ERROR:{type(e).__name__}'
    return rows


def main():
    items, out = json.load(open(sys.argv[1])), Path(sys.argv[2])
    photos = out / 'photos'
    photos.mkdir(parents=True, exist_ok=True)
    t0, rows = time.monotonic(), []
    with cf.ThreadPoolExecutor(24) as ex:
        for r in ex.map(lambda kv: lane(kv[0], kv[1], photos, t0), sorted(items.items())):
            rows += r
    (out / 'inventory.json').write_text(json.dumps({'contract': 'RLF-KB-FOTOS/1.0', 'user_agent': UA, 'items': rows}, ensure_ascii=False, indent=1))
    n = defaultdict(int)
    for r in rows:
        n[r['status']] += 1
    print(json.dumps({'items': len(rows), 'status': n, 'photos': len(list(photos.iterdir())), 'bytes': sum(p.stat().st_size for p in photos.iterdir())}))


if __name__ == '__main__':
    main()
