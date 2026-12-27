"""Press articles about the 1940s forerunner of the Fred Perry brand (the towelling sweatband), one page per publisher. GET only, robots.txt fail-closed, >= 6 s
between requests to the same host, a 401/403/429 stops that host. Bodies are kept with URL, time and SHA-256.
Usage: precursors.py OUT_DIR"""
import concurrent.futures as cf, datetime, hashlib, json, pathlib, sys, time, urllib.error, urllib.parse, urllib.request, urllib.robotparser

UA = 'rlf-ci/1.0 (public press articles, read-only)'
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


def one(base, paths):
    def run():
        h = Host(base)
        for p in paths:
            h.get(p)
        return h
    return run


SOURCES = {'philstar': one('https://philstar.com', ['/fashion-and-beauty/2006/09/13/357877/fred-perry-turns-over-new-leaf']),
           'tennismajors': one('https://www.tennismajors.com', ['/atp/may-18-1909-the-day-fred-perry-was-born-248144.html']),
           'sirgordonbennett': one('https://sirgordonbennett.com', ['/blogs/iconic-britain/fred-perry-the-nonconformist-uniform']),
           'masonandsons': one('https://masonandsons.com', ['/blogs/style/introducing-fred-perry-champion-of-culture']),
           'fabrik': one('https://fabrikbrands.com', ['/branding-matters/brand-stories/the-fred-perry-brand/']),
           'nwe': one('https://www.newworldencyclopedia.org', ['/entry/Fred_Perry'])}


def safe(n):
    try:
        h = SOURCES[n]()
        return n, {'stop': h.stop, 'requests': h.rows}
    except Exception as e:  # noqa: BLE001 - one publisher never stops the others
        return n, {'stop': f'ERROR {type(e).__name__}: {e}', 'requests': []}


with cf.ThreadPoolExecutor(6) as ex:
    res = dict(ex.map(safe, SOURCES))
(OUT / 'report.json').write_text(json.dumps(res, indent=1))
print({n: (r['stop'], sum(q.get('http') == 200 for q in r['requests']), len(r['requests'])) for n, r in res.items()})
