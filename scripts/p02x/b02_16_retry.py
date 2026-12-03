"""B02-16: read-only retry with connection diagnosis for hosts whose robots.txt was unreadable (lot 102 Berlin; lot 103 EU5).

Lot 103 fix (C-103-01): the attempt offsets are measured from each host's own start, not from the start of the run, so the
three attempts are really >= 60 s and >= 180 s apart for every host (in lot 102 eight hosts got shorter gaps).

Rules (unchanged from lot 074 unless stated):
- GET only; no forms, no POST, no cart, no payment (D-075-01).
- robots.txt is fail-closed: nothing beyond robots.txt is fetched unless robots.txt was read over HTTPS (200) or is absent (404/410).
- At least 6 s between two requests to the same domain (lot 074: 5 s).
- HTTP 401/403/429 stops all work on that host.
- Lot 102: a connection diagnosis for every attempt (DNS, TCP 443, TLS handshake with certificate verification, HTTPS robots,
  HTTP robots probe). Three attempts per host, 0 s / >= 60 s / >= 180 s after that host's first attempt. The diagnosis never bypasses verification:
  a host whose certificate does not verify is recorded as such and is not collected.
- Lot 102: if the OSM host does not answer but the same name with or without 'www.' does, the alias is diagnosed and, if its
  robots.txt allows it, collected with host_used = alias and alias_of = OSM host, for human review.
"""
import datetime
import hashlib
import json
import pathlib
import random
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from xml.etree import ElementTree as ET

UA = 'RLF-CI/1.0 (READY LIKE FREDDY supplier verification; read-only; github.com/FIGUEBARCELONA)'
OUT = pathlib.Path('collect')  # created in main(), so the module can be imported (lot 104: scripts/b02_16_targeted.py)
CTX = ssl.create_default_context()
MAXB = 4 * 1024 * 1024
MIN_GAP_S = 6.0
ATTEMPT_OFFSETS_S = (0, 60, 180)
PRODUCT_HINT = re.compile(r'/(products?|produkt|artikel|item|p|shop|vintage)/[^/?#]+', re.I)
TERMS = {'impressum': re.compile(r'impressum|imprint|legal-notice|legal', re.I),
         'agb': re.compile(r'agb|terms|conditions|geschaeftsbedingungen|geschäftsbedingungen', re.I),
         'versand': re.compile(r'versand|shipping|lieferung|delivery', re.I),
         'widerruf': re.compile(r'widerruf|returns?|rueckgabe|rückgabe|retoure', re.I),
         'zahlung': re.compile(r'zahlung|payment', re.I)}


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def err(e):
    """Exception -> type and the most specific reason available."""
    reason = getattr(e, 'reason', None)
    if isinstance(e, ssl.SSLCertVerificationError):
        reason = f'{e.verify_code}:{e.verify_message}'
    inner = reason if isinstance(reason, BaseException) else None
    if isinstance(inner, ssl.SSLCertVerificationError):
        reason = f'CERT {inner.verify_code}:{inner.verify_message}'
    elif inner is not None:
        reason = f'{type(inner).__name__}: {inner}'
    return {'type': type(e).__name__, 'reason': str(reason if reason is not None else e)[:300]}


class Links(HTMLParser):
    def __init__(s):
        super().__init__(); s.links = []; s.jsonld = []; s._ld = False; s._buf = []; s.forms = []; s.text = []

    def handle_starttag(s, tag, a):
        a = dict(a)
        if tag == 'a' and a.get('href'):
            s.links.append((a['href'], a.get('title') or ''))
        if tag == 'script' and (a.get('type') or '').lower() == 'application/ld+json':
            s._ld = True; s._buf = []
        if tag == 'form':
            s.forms.append(a.get('action') or '')
        if tag in ('button', 'input') and re.search(r'warenkorb|cart|kaufen|add', ' '.join(str(v) for v in a.values() if v), re.I):
            s.forms.append('BUTTON:' + ' '.join(str(v) for v in a.values() if v)[:120])

    def handle_endtag(s, tag):
        if tag == 'script' and s._ld:
            s._ld = False; s.jsonld.append(''.join(s._buf))

    def handle_data(s, d):
        if s._ld:
            s._buf.append(d)
        elif len(s.text) < 4000:
            s.text.append(d)


def fetch(url):
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'de,en;q=0.8'})
    try:
        with urllib.request.urlopen(req, timeout=25, context=CTX) as r:
            b = r.read(MAXB + 1)
            return r.status, r.geturl(), r.headers.get_content_type(), b[:MAXB]
    except urllib.error.HTTPError as e:
        return e.code, url, None, b''


class Pacer:
    """>= MIN_GAP_S between two requests to one domain (shared by diagnosis and collection)."""

    def __init__(self):
        self.last = 0.0

    def wait(self):
        w = self.last + MIN_GAP_S + random.random() - time.monotonic()
        if w > 0:
            time.sleep(w)

    def done(self):
        self.last = time.monotonic()


def diagnose(host, pacer):
    """DNS, TCP 443, verified TLS handshake, HTTPS robots, HTTP robots probe. Each network contact is paced."""
    d = {'host': host, 'at': now()}
    try:
        d['dns'] = sorted({ai[4][0] for ai in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)})
    except Exception as e:
        d['dns_error'] = err(e)
        return d
    pacer.wait()
    try:
        with socket.create_connection((host, 443), timeout=15) as s:
            d['tcp443'] = 'OPEN'
            try:
                with CTX.wrap_socket(s, server_hostname=host) as t:
                    c = t.getpeercert()
                    d['tls'] = {'version': t.version(), 'not_after': c.get('notAfter'),
                                'issuer': dict(x[0] for x in c.get('issuer', ())).get('organizationName')}
            except Exception as e:
                d['tls_error'] = err(e)
    except Exception as e:
        d['tcp443_error'] = err(e)
    pacer.done()
    for scheme in ('https', 'http'):
        if scheme == 'http' and d.get('robots_https', {}).get('http') in (200, 404, 410):
            break
        pacer.wait()
        url = f'{scheme}://{host}/robots.txt'
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA})
            with urllib.request.urlopen(req, timeout=25, context=CTX) as r:
                b = r.read(65536)
                d[f'robots_{scheme}'] = {'http': r.status, 'final_url': r.geturl(), 'sha256': hashlib.sha256(b).hexdigest(), 'bytes': len(b)}
        except urllib.error.HTTPError as e:
            d[f'robots_{scheme}'] = {'http': e.code, 'final_url': url}
        except Exception as e:
            d[f'robots_{scheme}_error'] = err(e)
        pacer.done()
    return d


def ld_products(blobs):
    out = []

    def walk(o):
        if isinstance(o, dict):
            t = o.get('@type'); ts = t if isinstance(t, list) else [t]
            if 'Product' in ts:
                out.append(o)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    for b in blobs:
        try:
            walk(json.loads(b))
        except Exception:
            pass
    return out


def collect(h, host, pacer, rec, terms=None, extra_paths=None, max_products=4):
    """Lot 074 collection logic, unchanged except the pacing (>= 6 s) and host = the host that answered. Lot 104: optional
    multilingual terms, fallback paths per term (only fetched if no link was found and robots.txt allows them) and a product cap."""
    terms = terms or TERMS
    extra_paths = extra_paths or {}
    def get(url, kind):
        u = urllib.parse.urlsplit(url)
        if u.scheme != 'https' or (u.hostname or '').lower() != host:
            return None
        if kind != 'robots' and not rp.can_fetch('RLF-CI', url):
            rec['requests'].append({'url': url, 'kind': kind, 'skipped': 'ROBOTS_DISALLOW'}); return None
        pacer.wait()
        try:
            st, fu, ct, b = fetch(url)
        except Exception as e:
            pacer.done(); rec['requests'].append({'url': url, 'kind': kind, 'error': type(e).__name__, 'detail': err(e)}); return None
        pacer.done()
        sha = hashlib.sha256(b).hexdigest() if b else None
        if b:
            (OUT / 'pages' / f'{sha}').write_bytes(b)
        item = {'url': url, 'final_url': fu, 'kind': kind, 'http': st, 'content_type': ct, 'sha256': sha, 'bytes': len(b), 'at': now()}
        rec['requests'].append(item)
        if st in (401, 403, 429):
            rec['parked'] = f'HTTP_{st}'; raise StopIteration
        return item, b
    rp = urllib.robotparser.RobotFileParser()
    try:
        r = get(f'https://{host}/robots.txt', 'robots')
        if r is None:
            rec['robots'] = 'ROBOTS_NETWORK_ERROR'; return
        item, b = r
        if item['http'] in (404, 410):
            rp.parse([]); rec['robots'] = 'ROBOTS_ABSENT'
        elif item['http'] == 200:
            rp.parse(b.decode('utf-8', 'replace').splitlines()); rec['robots'] = 'ROBOTS_RULE'; rec['robots_sha256'] = item['sha256']
        else:
            rec['robots'] = f"ROBOTS_HTTP_{item['http']}"; return
        home_url = h['home'] if h['home'].startswith('https://') and (urllib.parse.urlsplit(h['home']).hostname or '').lower() == host else f'https://{host}/'
        home = get(home_url, 'home')
        if home is None or home[0]['http'] != 200:
            rec['home'] = 'UNAVAILABLE'; return
        p = Links(); p.feed(home[1].decode('utf-8', 'replace')); rec['pages']['home'] = home[0]['sha256']
        base = home[0]['final_url']
        links = [(urllib.parse.urljoin(base, href), t) for href, t in p.links]
        links = [(u.split('#')[0], t) for u, t in links if (urllib.parse.urlsplit(u).hostname or '').lower() == host]
        for name, rx in terms.items():
            cands = [u for u, t in links if rx.search(u) or rx.search(t)][:1] or [f'https://{host}{p}' for p in extra_paths.get(name, ())]
            for cand in cands:
                g = get(cand, name)
                if g and g[0]['http'] == 200:
                    rec['pages'][name] = g[0]['sha256']; rec[name + '_url'] = cand
                    break
        sm = list(rp.site_maps() or []) or [f'https://{host}/sitemap.xml']
        prods = []
        for s in sm[:2]:
            g = get(s, 'sitemap')
            if not g or g[0]['http'] != 200:
                continue
            try:
                root = ET.fromstring(g[1]); locs = [e.text.strip() for e in root.iter() if e.tag.endswith('loc') and e.text]
            except ET.ParseError:
                continue
            subs = [l for l in locs if l.endswith('.xml') or 'sitemap' in l.lower()]
            if subs and len(subs) == len(locs):
                psub = [l for l in subs if re.search(r'product', l, re.I)] or subs
                g2 = get(psub[0], 'sitemap')
                if g2 and g2[0]['http'] == 200:
                    try:
                        locs = [e.text.strip() for e in ET.fromstring(g2[1]).iter() if e.tag.endswith('loc') and e.text]
                    except ET.ParseError:
                        locs = []
            prods += [l for l in locs if PRODUCT_HINT.search(urllib.parse.urlsplit(l).path) and not l.endswith('.xml')]
            if prods:
                break
        if not prods:
            prods = [u for u, _ in links if PRODUCT_HINT.search(urllib.parse.urlsplit(u).path)]
        rec['product_candidates'] = len(prods)
        for u in prods[:max_products]:
            g = get(u, 'product')
            if not g or g[0]['http'] != 200:
                continue
            pp = Links(); pp.feed(g[1].decode('utf-8', 'replace'))
            lp = ld_products(pp.jsonld)
            txt = ' '.join(pp.text)
            info = {'url': u, 'sha256': g[0]['sha256'], 'jsonld_products': len(lp),
                    'cart_signals': [f for f in pp.forms if re.search(r'cart|warenkorb|basket|checkout|kasse', f, re.I)][:5]}
            if lp:
                o = lp[0]; off = o.get('offers'); off = off[0] if isinstance(off, list) and off else off if isinstance(off, dict) else {}
                img = o.get('image'); img = img[0] if isinstance(img, list) and img else img
                info.update(name=o.get('name'), brand=(o.get('brand') or {}).get('name') if isinstance(o.get('brand'), dict) else o.get('brand'),
                            price=off.get('price'), currency=off.get('priceCurrency'), availability=off.get('availability'),
                            image=img if isinstance(img, str) else None, description_len=len(str(o.get('description') or '')), condition=off.get('itemCondition'))
            info['brand_mentions'] = sorted({b for b in ['fred perry', 'stone island', 'lacoste', 'ben sherman', 'lonsdale', 'sergio tacchini', 'fila',
                                                         'diadora', 'lyle & scott', 'c.p. company', 'cp company'] if b in txt.lower()})
            rec.setdefault('products', []).append(info)
            if info.get('availability') and 'InStock' in str(info['availability']):
                break
        hometxt = ' '.join(p.text).lower()
        rec['home_signals'] = {k: (k in hometxt) for k in ['second hand', 'secondhand', 'gebraucht', 'vintage', 'pre-loved', 'preloved', 'fred perry',
                                                            'warenkorb', 'cart', 'kasse', 'checkout', 'paypal', 'visa', 'mastercard', 'kreditkarte']}
    except StopIteration:
        pass


def robots_ok(d):
    return (d.get('robots_https') or {}).get('http') in (200, 404, 410)


def alias_of(host):
    return host[4:] if host.startswith('www.') else 'www.' + host


def work(h):
    host = h['host']
    rec = {'host': host, 'osm': h['osm'], 'name': h['name'], 'requests': [], 'pages': {}, 'attempts': [], 'host_used': None}
    pacers = {host: Pacer(), alias_of(host): Pacer()}
    t_host = time.monotonic()  # C-103-01: offsets per host
    for i, off in enumerate(ATTEMPT_OFFSETS_S, 1):
        w = t_host + off - time.monotonic()
        if w > 0:
            time.sleep(w)
        a = {'attempt': i, 'primary': diagnose(host, pacers[host])}
        if not robots_ok(a['primary']):
            a['alias'] = diagnose(alias_of(host), pacers[alias_of(host)])
        rec['attempts'].append(a)
        if robots_ok(a['primary']):
            rec['host_used'] = host; break
        if robots_ok(a.get('alias') or {}):
            rec['host_used'] = alias_of(host); rec['alias_of'] = host; break
    if rec['host_used'] is None:
        rec['robots'] = 'ROBOTS_UNREADABLE_AFTER_RETRY'
    else:
        collect(h, rec['host_used'], pacers[rec['host_used']], rec)
    rec['finished'] = now()
    return rec


if __name__ == '__main__':
    HOSTS = json.loads(pathlib.Path(sys.argv[1]).read_text())
    (OUT / 'pages').mkdir(parents=True)
    with ThreadPoolExecutor(max_workers=10) as ex:  # 10 different domains at a time; pacing is per domain
        res = list(ex.map(work, HOSTS))
    (OUT / 'collect_report.json').write_text(json.dumps({'hosts': len(HOSTS), 'results': res, 'at': now(), 'collector': 'b02_16_retry/1.1 (C-103-01)',
                                                         'min_gap_s': MIN_GAP_S, 'attempt_offsets_s': ATTEMPT_OFFSETS_S}, ensure_ascii=False, indent=1))
    from collections import Counter
    print(json.dumps({'hosts': len(res), 'robots': Counter(r.get('robots') for r in res), 'alias': sum(1 for r in res if r.get('alias_of')),
                      'with_product': sum(1 for r in res if r.get('products')), 'parked': sum(1 for r in res if r.get('parked'))}, default=str))
    for r in res:
        last = r['attempts'][-1]['primary']
        print(r['host'], r.get('robots'), r.get('host_used'), {k: v for k, v in last.items() if k.endswith('error') or k in ('dns', 'tcp443', 'tls', 'robots_https', 'robots_http')})
