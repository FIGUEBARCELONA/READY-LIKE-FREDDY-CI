"""Public museum catalogue records about Fred Perry garments (dated evidence for 1952-2007). GET only, robots.txt fail-closed, >= 6 s
between requests to the same host, a 401/403/429 stops that host. Bodies are kept with URL, time and SHA-256.
Usage: museus.py OUT_DIR"""
import concurrent.futures as cf, datetime, hashlib, json, pathlib, re, sys, time, urllib.error, urllib.parse, urllib.request, urllib.robotparser

UA = 'rlf-ci/1.0 (public museum records, read-only)'
OUT = pathlib.Path(sys.argv[1]); (OUT / 'bodies').mkdir(parents=True, exist_ok=True)


class Host:
    def __init__(self, base):
        self.base, self.last, self.stop, self.rows = base, 0.0, None, []
        self.rp = urllib.robotparser.RobotFileParser()
        st, body = self._raw(base + '/robots.txt')
        if st == 200:
            self.rp.parse(body.decode('utf-8', 'replace').splitlines())
        elif st == 404:
            self.rp.allow_all = True
        else:
            self.stop = f'ROBOTS_{st}'

    def _raw(self, url):
        w = self.last + 6.5 - time.monotonic()
        if w > 0:
            time.sleep(w)
        self.last = time.monotonic()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'application/json, text/html;q=0.9'}), timeout=60) as r:
                st, body, final = r.status, r.read(20_000_000), r.url
        except urllib.error.HTTPError as e:
            st, body, final = e.code, b'', url
        except OSError as e:
            st, body, final = type(e).__name__, b'', url
        self.rows.append({'url': url, 'final': final, 'http': st, 'at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                          'sha256': hashlib.sha256(body).hexdigest() if body else None, 'bytes': len(body)})
        if body:
            (OUT / 'bodies' / self.rows[-1]['sha256']).write_bytes(body)
        if st in (401, 403, 429):
            self.stop = f'HTTP_{st}'
        return st, body

    def get(self, path):
        url = path if path.startswith('http') else self.base + path
        if self.stop or not url.startswith(self.base) or not (getattr(self.rp, 'allow_all', False) or self.rp.can_fetch(UA, url)):
            self.rows.append({'url': url, 'http': None, 'skipped': self.stop or 'ROBOTS_OR_HOST'})
            return b''
        st, body = self._raw(url)
        return body if st == 200 else b''


def js(b):
    try:
        return json.loads(b)
    except ValueError:
        return {}


def vam():
    h, ids = Host('https://api.vam.ac.uk'), set()
    for q in ('id_organisation=A19980', 'q=%22Fred%20Perry%22'):
        for page in range(1, 8):
            d = js(h.get(f'/v2/objects/search?{q}&page_size=100&page={page}'))
            ids |= {r['systemNumber'] for r in d.get('records', [])}
            if page >= (d.get('info') or {}).get('pages', 0):
                break
    for i in sorted(ids):
        h.get(f'/v2/museumobject/{i}')
    return h


def pages(base, first, link, follow=None, limit=150):
    """Search listing, then every record link found; `follow` finds further listing pages."""
    h, seen, queue, items = Host(base), set(), list(first), set()
    while queue and len(seen) < 25:
        u = queue.pop(0)
        if u in seen:
            continue
        seen.add(u)
        t = h.get(u).decode('utf-8', 'replace')
        items |= {m for m in re.findall(link, t)}
        queue += [m.replace('&amp;', '&') for m in (re.findall(follow, t) if follow else [])]
    for u in sorted(items)[:limit]:
        h.get(u)
    return h


def atom():
    return pages('https://uwestminster.test.accesstomemory.net',
                 [f'/informationobject/browse?topLod=0&query=%22fred+perry%22&page={n}' for n in range(1, 8)] + ['/fred-perry'], r'href="(/20\d\d-\d+(?:-\d+)*)"')


def london():
    return pages('https://www.londonmuseum.org.uk', ['/collections/search/?query=fred+perry', '/collections/?q=fred+perry'], r'href="(/collections/v/object-\d+/[^"]*)"', limit=60)


def met():
    h = Host('https://collectionapi.metmuseum.org')
    d = js(h.get('/public/collection/v1/search?artistOrCulture=true&q=Fred%20Perry'))
    for i in (d.get('objectIDs') or [])[:60]:
        h.get(f'/public/collection/v1/objects/{i}')
    return h


def one(base, paths):
    def run():
        h = Host(base)
        for p in paths:
            h.get(p)
        return h
    return run


def search(base, listing, link, limit=40):
    return lambda: pages(base, listing, link, limit=limit)


Q = 'fred%20perry'
SOURCES = {'wa': search('https://museum.wa.gov.au', ['/online-collections/content/H2014.331.1-3/', f'/online-collections/search?search_api_fulltext={Q}'], r'href="(/online-collections/content/[^"]+)"'),
           'ngv': one('https://www.ngv.vic.gov.au', ['/explore/collection/work/47522/', '/explore/collection/search/?q=fred+perry']),
           'vamlookup': one('https://lookup.vam.ac.uk', ['/east-storehouse/storagedisplays/USE12202/']),
           'powerhouse': search('https://collection.powerhouse.com.au', [f'/search?q={Q}', f'/?search={Q}'], r'href="(/object/\d+[^"]*)"'),
           'nationaltrust': search('https://www.nationaltrustcollections.org.uk', ['/results?SearchTerms=fred+perry'], r'href="(/object/[^"]+)"'),
           'fashionmuseum': one('https://www.fashionmuseum.co.uk', [f'/search?keys={Q}']),
           'manchester': search('https://manchesterartgallery.org', [f'/explore/collection/?s={Q}'], r'href="(?:https://manchesterartgallery.org)?(/explore/title/[^"]+)"'),
           'tepapa': search('https://collections.tepapa.govt.nz', ['/search/fred%20perry/results'], r'href="(/object/\d+)"'),
           'nms': search('https://www.nms.ac.uk', [f'/search-our-collections/collection-search-results?term={Q}'], r'href="(/search-our-collections/[^"]+entry[^"]*)"'),
           'mfa': one('https://collections.mfa.org', [f'/search/objects/*/{Q}']),
           'glasgow': one('http://collections.glasgowmuseums.com', [f'/mwebcgi/mweb?request=keyword;keyword={Q}'])}


def safe(n):
    try:
        h = SOURCES[n]()
        return n, {'stop': h.stop, 'requests': h.rows}
    except Exception as e:  # noqa: BLE001 - one museum never stops the others
        return n, {'stop': f'ERROR {type(e).__name__}: {e}', 'requests': []}


with cf.ThreadPoolExecutor(11) as ex:
    res = dict(ex.map(safe, SOURCES))
(OUT / 'report.json').write_text(json.dumps(res, indent=1))
print({n: (r['stop'], sum(q.get('http') == 200 for q in r['requests']), len(r['requests'])) for n, r in res.items()})
