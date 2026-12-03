"""B02-16 (lot 104): targeted read-only capture for the HOLD candidates with >= 6 of 12 checks.

Same rules as scripts/b02_16_retry.py (GET only, robots.txt fail-closed, >= 6 s per domain, HTTP 401/403/429 stops the host,
certificate verification never bypassed, no cart, no payment). Differences:
- one attempt per host (these hosts already answered in lots 074/075);
- multilingual link terms for the legal notice, terms, shipping, returns and payment pages (DE, FR, IT, ES, EN);
- if no link matches, the usual policy paths of the shop systems (e.g. /policies/shipping-policy) are tried, only when robots.txt
  allows them, at most the listed paths per page;
- up to 6 product pages instead of 4.
"""
import json
import pathlib
import re
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import b02_16_retry as base  # noqa: E402

TERMS = {'impressum': re.compile(r'impressum|imprint|legal[-_ ]?notice|mentions[-_ ]?l[ée]gales|note[-_ ]?legali|informazioni[-_ ]?legali|aviso[-_ ]?legal|'
                                 r'legal', re.I),
         'agb': re.compile(r'agb|terms|conditions|geschaeftsbedingungen|geschäftsbedingungen|\bcgv\b|cgv|cgu|condizioni|t[ée]rminos', re.I),
         'versand': re.compile(r'versand|shipping|lieferung|delivery|livraison|exp[ée]dition|spedizion|consegna|env[ií]o', re.I),
         'widerruf': re.compile(r'widerruf|returns?|rueckgabe|rückgabe|retoure|retour|r[ée]tractation|recesso|\bresi\b|\breso\b|devoluci', re.I),
         'zahlung': re.compile(r'zahlung|payment|paiement|pagament|pago|modalit[àa]', re.I)}
EXTRA = {'impressum': ('/policies/legal-notice', '/impressum'), 'agb': ('/policies/terms-of-service', '/agb'),
         'versand': ('/policies/shipping-policy', '/versand'), 'widerruf': ('/policies/refund-policy', '/widerruf'),
         'zahlung': ('/pages/zahlungsarten', '/zahlungsarten')}


def work(h):
    host = h['host']
    rec = {'host': host, 'osm': h['osm'], 'name': h['name'], 'requests': [], 'pages': {}, 'host_used': host, 'mode': 'TARGETED_104'}
    pacer = base.Pacer()
    base.collect(h, host, pacer, rec, terms=TERMS, extra_paths=EXTRA, max_products=6)
    rec['finished'] = base.now()
    return rec


if __name__ == '__main__':
    hosts = json.loads(pathlib.Path(sys.argv[1]).read_text())
    (base.OUT / 'pages').mkdir(parents=True)
    with ThreadPoolExecutor(max_workers=8) as ex:
        res = list(ex.map(work, hosts))
    (base.OUT / 'collect_report.json').write_text(json.dumps({'hosts': len(hosts), 'results': res, 'at': base.now(), 'collector': 'b02_16_targeted/1.0 (lot 104)',
                                                              'min_gap_s': base.MIN_GAP_S}, ensure_ascii=False, indent=1))
    for r in res:
        print(r['host'], r.get('robots'), r.get('parked'), sorted(r['pages']), len(r.get('products', [])))
