"""Delivery times that the parcel carriers of the EU publish on their own sites, one group per carrier (lot 215). GET only, robots.txt fail-closed, >= 6 s
between requests to the same host, a 401/403/429 stops that host. Bodies are kept with URL, time and SHA-256.
Usage: carriers.py OUT_DIR"""
import concurrent.futures as cf, datetime, hashlib, json, pathlib, sys, time, urllib.error, urllib.parse, urllib.request, urllib.robotparser

UA = 'rlf-ci/1.0 (public delivery terms, read-only)'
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
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'text/html, application/pdf;q=0.9, */*;q=0.5'}), timeout=60) as r:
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


SOURCES = {'postnl': one('https://www.postnl.nl', ['/api/assets/blt43aa441bfc1e29f2/blte8b54b82691491a8/20250501-brochure-overkomstduur-buitenland.pdf', '/versturen/pakket-versturen/pakket-buitenland/spanje/',
                                               '/zakelijk/pakket-versturen/pakket-buitenland/', '/en/business-solutions/international-mail-services/delivery-time-international-mail-and-parcels',
                                               '/zakelijke-oplossingen/post-versturen/post-naar-het-buitenland/bezorgtijd-naar-buitenland/']),
           'postat': one('https://assets.post.at', ['/en/p/c/international-parcels', '/-/media/Dokumente/De/Produktblaetter-Folder-Infoblaetter/Folder-Paket-Tarifblatt-01102025.pdf']),
           'laposte': one('https://www.laposte.fr', ['/envoyer/quels-sont-les-delais-de-livraison-colissimo', '/professionnel/envoyer-colis-international',
                                                     '/courriers-colis/conseils-pratiques/calculer-le-tarif-et-les-delais-d-envoi-d-un-objet-par-la-poste']),
           'laposteaide': one('https://aide.laposte.fr', ['/professionnel/contenu/quels-sont-les-delais-de-livraison-colissimo']),
           'dhlbe': one('https://www.dhlecommerce.be', ['/sites/dhlparcel.be/files/content/docs/TT_BE_en_v03-2026.pdf']),
           'dhlnl': one('https://www.dhlecommerce.nl', ['/sites/default/files/content/DOCS/ENGELS/delivery_time_Europe.pdf']),
           'dhlde': one('https://dhl.de', ['/transit-times']),
           'dhlse': one('https://www.dhl.com', ['/content/dam/dhl/local/se/dhl-freight/documents/pdf/se-parcel-connect-lead-times.pdf', '/content/dam/dhl/local/se/dhl-freight/documents/pdf/se-freight-parcel-connect-plus.pdf']),
           'dpd': one('https://www.dpd.com', ['/de/en/sending/international-shipping/europe-wide-shipping/', '/de/en/sending/international-shipping/ship-to-europe/']),
           'dpdnl': one('https://dpd.com', ['/nl/en/support/faq/frequently_asked_questions/shipping-via-dpd-contract/how-long-will-it-take-for-my-parcel-to-reach-its-final-destination']),
           'ups': one('https://www.ups.com', ['/at/de/support/international-tools-resources/international-shipping-services'])}


def safe(n):
    try:
        h = SOURCES[n]()
        return n, {'stop': h.stop, 'requests': h.rows}
    except Exception as e:  # noqa: BLE001 - one publisher never stops the others
        return n, {'stop': f'ERROR {type(e).__name__}: {e}', 'requests': []}


with cf.ThreadPoolExecutor(11) as ex:
    res = dict(ex.map(safe, SOURCES))
(OUT / 'report.json').write_text(json.dumps(res, indent=1))
print({n: (r['stop'], sum(q.get('http') == 200 for q in r['requests']), len(r['requests'])) for n, r in res.items()})
