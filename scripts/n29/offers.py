"""N-29: capture the page and the photos of every Fred Perry listing found in the product sitemaps of a collection tar.

GET only, robots fail-closed, one request every 20 s per shop, 401/403/429 stops the shop, no cart, checkout or account.
Usage: offers.py COLLECT_TAR PAGES_DIR PHOTOS_DIR. Pages and photos are stored by SHA-256; PAGES_DIR/ofertes.json lists them."""
import gzip
import hashlib
import html
import json
import re
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'p06s'))
from tools.fitxes_recollida import Links, _product_maps, is_challenge, is_product_path  # noqa: E402

UA, GAP_S, MAX_OFFERS, MAX_PHOTOS = 'RLF-agent/1.0 (+public listing pages; GET only)', 20.0, 40, 12
BRAND = re.compile(r'fred[-_ +]?perry', re.I)


def read(url: str) -> tuple[int, bytes, str]:
    """Return status, body and content type of a GET request."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA}), timeout=60) as r:
            return r.status, r.read(20_000_000), r.headers.get('Content-Type', '')
    except urllib.error.HTTPError as e:
        return e.code, b'', ''
    except Exception as e:
        return 0, b'', repr(e)[:120]


def listings(tar: tarfile.TarFile, shop: dict) -> list[str]:
    """Return the product URLs that name the brand, from the shop's product sitemaps or, when it has none, from its brand page (C-215-56)."""
    names, out = {Path(n).name.split('.')[0]: n for n in tar.getnames()}, []
    for r in shop.get('requests', []):
        if r.get('kind') not in ('sitemap', 'brand_list') or r.get('http') != 200 or r.get('sha256') not in names:
            continue
        raw = tar.extractfile(names[r['sha256']]).read()
        raw = gzip.decompress(raw) if raw[:2] == b'\x1f\x8b' else raw
        if r['kind'] == 'brand_list':
            page = Links()
            page.feed(raw.decode('utf-8', 'replace'))
            for href, text in page.links:
                u = urllib.parse.urljoin(r['url'], href).split('#')[0]
                if is_product_path(urllib.parse.urlsplit(u).path) and BRAND.search(f'{urllib.parse.unquote(u)} {text}') and u not in out:
                    out.append(u)
            continue
        for u in re.findall(r'<loc>\s*([^<\s]+)\s*</loc>', raw.decode('utf-8', 'replace')):
            u = html.unescape(u)
            if BRAND.search(urllib.parse.unquote(u)) and re.search(r'/products?/|/producto/', u) and u not in out:
                out.append(u)
    return out[:MAX_OFFERS]


def unread(tar: tarfile.TarFile, shop: dict) -> str | None:
    """Return why the shop's product list could not be read, or None when it was: 'no offers' and 'not read' are different facts."""
    if shop.get('parked'):  # C-215-31: a shop that answered 401/403/429 is not read again in the same pass, even if its list was read before
        return shop['parked']
    names = {Path(n).name.split('.')[0]: n for n in tar.getnames()}
    for r in shop.get('requests', []):
        if (r.get('kind') == 'brand_list' or r.get('kind') == 'sitemap' and _product_maps([r.get('url', '')])) and r.get('http') == 200 and r.get('sha256') in names:
            return None
    return shop.get('parked') or (shop.get('robots') if not shop.get('host_used') else None) or 'NO_PRODUCT_SITEMAP'


def photos(body: str, base: str) -> list[str]:
    """Return the listing's own photos: gallery links, og:image and JSON-LD images, largest version, in page order."""
    found = re.findall(r'data-large_image="([^"]+)"', body) or re.findall(r'woocommerce-product-gallery__image[^>]*><a href="([^"]+)"', body)
    found += re.findall(r'<meta[^>]+property="og:image(?::secure_url)?"[^>]+content="([^"]+)"', body)
    out = []
    for u in found:
        u = urllib.parse.urljoin(base, html.unescape(u))
        if u.startswith('https://') and re.search(r'\.(?:jpe?g|png|webp)(?:$|\?)', u, re.I) and u not in out:
            out.append(u)
    return out[:MAX_PHOTOS]


def main() -> None:
    """Capture every listing and write the inventory."""
    pages, pics = Path(sys.argv[2]), Path(sys.argv[3])
    pages.mkdir(parents=True, exist_ok=True), pics.mkdir(parents=True, exist_ok=True)
    rows = []
    with tarfile.open(sys.argv[1]) as tar:
        shops = json.load(tar.extractfile('collect_report.json'))['results']
        found = {s['host']: listings(tar, s) for s in shops}
        missed = {s['host']: w for s in shops if (w := unread(tar, s))}
    for host, urls in found.items():
        if not urls:
            continue
        st, body, _ = read(f'https://{host}/robots.txt')
        if st != 200:
            rows.append({'host': host, 'state': 'ROBOTS_UNREADABLE', 'http': st, 'offers': urls})
            continue
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(body.decode('utf-8', 'replace').splitlines())
        for u in urls:
            row = {'host': host, 'url': u, 'at_utc': datetime.now(timezone.utc).isoformat(), 'photos': []}
            rows.append(row)
            if not rp.can_fetch(UA, u):
                row['state'] = 'ROBOTS_DISALLOW'
                continue
            time.sleep(GAP_S)
            st, body, ctype = read(u)
            row |= {'http': st, 'state': 'CAPTURED' if st == 200 else 'NOT_CAPTURED'}
            if st in (401, 403, 429) or is_challenge(body):
                row['state'] = 'NOT_CAPTURED'
                break
            if st != 200:
                continue
            row['sha256'] = hashlib.sha256(body).hexdigest()
            (pages / f"{row['sha256']}.html").write_bytes(body)
            for p in photos(body.decode('utf-8', 'replace'), u):
                if not rp.can_fetch(UA, p):
                    continue
                time.sleep(GAP_S)
                s, b, t = read(p)
                if s in (401, 403, 429):
                    break
                if s == 200 and t.startswith('image/'):
                    h = hashlib.sha256(b).hexdigest()
                    (pics / h).write_bytes(b)
                    row['photos'].append({'url': p, 'sha256': h, 'bytes': len(b), 'content_type': t, 'at_utc': datetime.now(timezone.utc).isoformat()})
    (pages / 'ofertes.json').write_text(json.dumps({'contract': 'RLF-N29-OFERTES-CAPTURA/1.0', 'rows': rows, 'unread': missed}, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    print(json.dumps({'unread': missed, 'offers': len(rows), 'captured': sum(r.get('state') == 'CAPTURED' for r in rows), 'photos': sum(len(r.get('photos', [])) for r in rows)}))


if __name__ == '__main__':
    main()
