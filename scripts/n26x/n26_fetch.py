"""N-26 (RLF, lot 153): read-only capture of Fred Perry product pages and their product photos for the knowledge base.

Input (decrypted on the runner only): JSON list of {"host": ..., "seeds": [url, ...]} where each seed is a Fred Perry category or
product page found on that host's own pages. Rules: GET only; robots.txt checked for every host contacted (including image hosts)
and fail-closed (unreachable or disallowed -> skipped); >= 6 s (+ up to 1 s jitter) between two requests to one host; 401/403/429
stops that host; no forms, no cart, no checkout, no payment; every response read has a 90 s wall-clock deadline; at most
MAX_PRODUCTS product pages per seller and MAX_IMAGES photos per product. Output: out/pages/<sha256>, out/images/<sha256> and
out/report.json (every request with URL, final URL, HTTP status, content type, bytes, SHA-256 and UTC time).
Usage: python3 n26_fetch.py <input.json> out
"""
from __future__ import annotations

import hashlib
import html
import http.client
import json
import random
import re
import sys
import time
import urllib.error
import urllib.request
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

UA = 'RLF-CI/1.0 (+https://github.com/FIGUEBARCELONA/ready-like-freddy-ci; N-26 Fred Perry product pages for a knowledge base, read-only)'
MIN_GAP_S, READ_DEADLINE_S, MAXB, MAX_PRODUCTS, MAX_IMAGES, BUDGET_S = 6.0, 90, 8 * 1024 * 1024, 40, 6, 270 * 60
T0 = time.monotonic()
FP = re.compile(r'fred(?:[\s\-_+]|%20)*perry', re.I)
PRODUCT = re.compile(r'/(products?|product-page|item|artikel|detail\.html|p)/|product_no=|/product/', re.I)
A = re.compile(r'<a\b[^>]*?href\s*=\s*["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.I | re.S)
LD = re.compile(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', re.I | re.S)
META = re.compile(r'<meta[^>]+(?:property|name)=["\'](og:image|og:title|product:brand|og:price:amount|og:price:currency)["\'][^>]*content=["\']([^"\']*)["\']', re.I)
TITLE = re.compile(r'<title[^>]*>(.*?)</title>', re.I | re.S)


def _read_with_deadline(self, amt=None):
    t0 = self.__dict__.setdefault('_rlf_t0', time.monotonic())
    want = float('inf') if amt is None else amt
    out, n = [], 0
    while n < want:
        if time.monotonic() - t0 > READ_DEADLINE_S:
            raise TimeoutError('RLF_READ_DEADLINE')
        b = self.read1(int(min(65536, want - n)))
        if not b:
            break
        out.append(b)
        n += len(b)
    return b''.join(out)


http.client.HTTPResponse.read = _read_with_deadline


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Host:
    """Per-host pacing, robots (fail-closed) and stop on 401/403/429."""

    def __init__(self, name: str, log: list, out: Path):
        self.name, self.log, self.out, self.last, self.stopped, self.rp = name, log, out, 0.0, None, None
        try:
            self._wait()
            req = urllib.request.Request(f'https://{name}/robots.txt', headers={'User-Agent': UA})
            with urllib.request.urlopen(req, timeout=25) as r:
                body = r.read(512 * 1024)
                status = r.status
        except urllib.error.HTTPError as e:
            body, status = b'', e.code
        except Exception as e:  # unreachable robots -> fail-closed
            self.stopped = f'ROBOTS_UNREACHABLE:{type(e).__name__}'
            self.log.append({'url': f'https://{name}/robots.txt', 'kind': 'robots', 'error': type(e).__name__, 'at': now()})
            return
        finally:
            self.last = time.monotonic()
        self.log.append({'url': f'https://{name}/robots.txt', 'kind': 'robots', 'http': status, 'sha256': hashlib.sha256(body).hexdigest(),
                         'bytes': len(body), 'at': now()})
        if status in (404, 410):
            self.rp = urllib.robotparser.RobotFileParser()
            self.rp.parse([])
        elif status == 200:
            self.rp = urllib.robotparser.RobotFileParser()
            self.rp.parse(body.decode('utf-8', 'replace').splitlines())
        else:
            self.stopped = f'ROBOTS_HTTP_{status}'

    def _wait(self) -> None:
        w = self.last + MIN_GAP_S + random.random() - time.monotonic()
        if w > 0:
            time.sleep(w)

    def get(self, url: str, kind: str) -> tuple[int | None, bytes, str | None, str]:
        if self.stopped or time.monotonic() - T0 > BUDGET_S:
            return None, b'', None, url
        if not self.rp.can_fetch(UA, url):
            self.log.append({'url': url, 'kind': kind, 'skipped': 'ROBOTS_DISALLOW', 'at': now()})
            return None, b'', None, url
        self._wait()
        rec = {'url': url, 'kind': kind, 'at': now()}
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'en,es;q=0.8'})
            with urllib.request.urlopen(req, timeout=25) as r:
                b = r.read(MAXB + 1)[:MAXB]
                status, final, ctype = r.status, r.geturl(), r.headers.get_content_type()
        except urllib.error.HTTPError as e:
            b, status, final, ctype = b'', e.code, url, None
        except Exception as e:
            rec['error'] = type(e).__name__
            self.log.append(rec)
            self.last = time.monotonic()
            return None, b'', None, url
        self.last = time.monotonic()
        rec.update({'final_url': final, 'http': status, 'content_type': ctype, 'bytes': len(b)})
        if status in (401, 403, 429):
            self.stopped = f'HTTP_{status}'
        if status == 200 and b:
            s = hashlib.sha256(b).hexdigest()
            rec['sha256'] = s
            d = self.out / ('images' if kind == 'image' else 'pages')
            d.mkdir(parents=True, exist_ok=True)
            (d / s).write_bytes(b)
        self.log.append(rec)
        return status, b, ctype, final


def product_fields(page: str) -> dict:
    """JSON-LD Product, Open Graph and title fields exactly as published (no inference)."""
    f: dict = {'jsonld': [], 'meta': {}, 'title': None}
    for blob in LD.findall(page):
        try:
            data = json.loads(html.unescape(blob.strip()))
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            o = stack.pop()
            if isinstance(o, dict):
                if '@graph' in o:
                    stack.extend(o['@graph'] if isinstance(o['@graph'], list) else [o['@graph']])
                t = o.get('@type')
                if t == 'Product' or (isinstance(t, list) and 'Product' in t):
                    f['jsonld'].append(o)
            elif isinstance(o, list):
                stack.extend(o)
    for k, v in META.findall(page):
        f['meta'].setdefault(k.lower(), []).append(html.unescape(v))
    m = TITLE.search(page)
    f['title'] = re.sub(r'\s+', ' ', html.unescape(m.group(1))).strip() if m else None
    return f


def image_urls(f: dict, base: str) -> list[str]:
    urls = []
    for p in f['jsonld']:
        im = p.get('image')
        for x in (im if isinstance(im, list) else [im]):
            u = x.get('url') if isinstance(x, dict) else x
            if isinstance(u, str):
                urls.append(urljoin(base, u))
    urls += [urljoin(base, u) for u in f['meta'].get('og:image', [])]
    seen, out = set(), []
    for u in urls:
        u = 'https:' + u if u.startswith('//') else u
        if u not in seen and urlparse(u).scheme in ('http', 'https'):
            seen.add(u)
            out.append(u)
    return out[:MAX_IMAGES]


def is_fp(f: dict, url: str) -> bool:
    txt = json.dumps(f['jsonld'], ensure_ascii=False) + ' ' + ' '.join(sum(f['meta'].values(), [])) + ' ' + (f['title'] or '') + ' ' + url
    return bool(FP.search(txt))


def work(item: dict, out: Path) -> dict:
    log: list = []
    hosts: dict[str, Host] = {}

    def H(name: str) -> Host:
        if name not in hosts:
            hosts[name] = Host(name, log, out)
        return hosts[name]
    seller = H(item['host'])
    products: dict[str, None] = {}
    for seed in item['seeds']:
        status, b, ctype, final = seller.get(seed, 'seed')
        if status != 200 or ctype != 'text/html':
            continue
        page = b.decode('utf-8', 'replace')
        if PRODUCT.search(urlparse(final).path + '?' + urlparse(final).query) and is_fp(product_fields(page), final):
            products.setdefault(final, None)
        for href, text in A.findall(page):
            u = urljoin(final, html.unescape(href)).split('#')[0]
            if (urlparse(u).hostname or '').removeprefix('www.') == item['host'].removeprefix('www.') and PRODUCT.search(u) \
                    and (FP.search(u) or FP.search(text) or FP.search(seed)):
                products.setdefault(u, None)
    found = []
    for url in list(products)[:MAX_PRODUCTS]:
        status, b, ctype, final = seller.get(url, 'product')
        if status != 200 or ctype != 'text/html':
            continue
        f = product_fields(b.decode('utf-8', 'replace'))
        rec = {'url': final, 'sha256': hashlib.sha256(b).hexdigest(), 'fred_perry_mentioned': is_fp(f, final), 'fields': f, 'images': []}
        if rec['fred_perry_mentioned']:
            for iu in image_urls(f, final):
                ih = H(urlparse(iu).hostname)
                s2, b2, ct2, fin2 = ih.get(iu, 'image')
                rec['images'].append({'url': iu, 'final_url': fin2, 'http': s2, 'content_type': ct2,
                                      'sha256': hashlib.sha256(b2).hexdigest() if s2 == 200 and b2 else None})
        found.append(rec)
    return {'host': item['host'], 'requests': log, 'products': found,
            'stopped': {k: v.stopped for k, v in hosts.items() if v.stopped}, 'finished_at': now()}


def main() -> int:
    items = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
    out = Path(sys.argv[2] if len(sys.argv) > 2 else 'out')
    out.mkdir(parents=True, exist_ok=True)
    started = now()
    with ThreadPoolExecutor(max_workers=8) as ex:
        res = list(ex.map(lambda it: work(it, out), items))
    (out / 'report.json').write_text(json.dumps({'task': 'N-26', 'user_agent': UA, 'started_at': started, 'finished_at': now(),
                                                 'min_gap_s': MIN_GAP_S, 'read_deadline_s': READ_DEADLINE_S, 'results': res},
                                                ensure_ascii=False, indent=1))
    print(json.dumps({'hosts': len(res), 'products': sum(len(r['products']) for r in res),
                      'images': sum(1 for r in res for p in r['products'] for i in p['images'] if i['sha256'])}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
