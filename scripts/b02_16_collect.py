"""B02-16 (lot 107): S01–S12 read-only collection for newly discovered hosts (all EU-27 languages).

Same rules as scripts/b02_16_retry.py and scripts/b02_16_targeted.py: GET only, robots.txt fail-closed, >= 6 s between requests to
one domain, HTTP 401/403/429 stops the host, certificate verification never bypassed, no forms, no cart, no payment.
Per host: one diagnosed attempt; if robots.txt is unreadable, two more diagnosed attempts at >= 60 s and >= 180 s from that host's
first attempt (and the www/apex alias), then COVERAGE_GAP. Link terms cover the legal notice, terms, shipping, returns and payment
pages in the languages of the EU-27; usual policy paths are tried only if no link matches and robots.txt allows them.
"""
import json
import pathlib
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import b02_16_retry as base  # noqa: E402
import b02_16_targeted as tgt  # noqa: E402

TERMS = {
    'impressum': re.compile(tgt.TERMS['impressum'].pattern + r'|colofon|juridische|tiedot|yhteystiedot|om oss|om os|kontakt|impresum|'
                            r'nota legal|informa[cç][õo]es legais|informa[cț]ii legale|jogi nyilatkozat|impresszum|stopka|o firmie|'
                            r'pr[áa]vn[ií] informace|pr[áa]vne inform[áa]cie|teave|rekvizīti|rekvizitai|πληροφορ', re.I),
    'agb': re.compile(tgt.TERMS['agb'].pattern + r'|voorwaarden|algemene|villkor|k[öo]pvillkor|handelsbetingelser|betingelser|ehdot|'
                      r'termos|condi[cç][õo]es|termeni|condi[țt]ii|[áa]szf|felt[ée]telek|regulamin|obchodn[ií] podm[ií]nky|podm[ií]nky|'
                      r'tingimused|noteikumi|taisykl[ėe]s|uvjeti|pogoji|όροι', re.I),
    'versand': re.compile(tgt.TERMS['versand'].pattern + r'|verzend|bezorg|levering|frakt|leverans|toimitus|envio|entrega|livrare|'
                          r'sz[áa]ll[íi]t|dostawa|wysy[łl]ka|doprava|doru[cč]en|tarne|pieg[āa]d|pristatym|dostava|αποστολ', re.I),
    'widerruf': re.compile(tgt.TERMS['widerruf'].pattern + r'|retourneren|herroep|[åa]ngerr[äa]tt|retur|fortrydelse|palautus|peruutus|'
                           r'devolu[cç][ãa]o|returnare|retur|el[áa]ll|visszak[üu]ld|zwrot|odst[áa]pen|vr[áa]cen|tagastus|atteik|gr[ąa][žz]in|'
                           r'povrat|vra[čc]ilo|επιστροφ', re.I),
    'zahlung': re.compile(tgt.TERMS['zahlung'].pattern + r'|betaling|betalning|maksu|pagamento|plat[ăa]|plat[íi]|fizet[ée]s|p[łl]atno[śs]|'
                          r'platba|makse|apmaks|mok[ėe]jim|pla[ćc]anj|pla[čc]il|πληρωμ', re.I),
}
EXTRA = tgt.EXTRA


def work(h):
    host = h['host']
    rec = {'host': host, 'osm': h.get('osm'), 'name': h.get('name'), 'unit': h.get('unit'), 'requests': [], 'pages': {}, 'attempts': [],
           'host_used': None, 'mode': 'COLLECT_107'}
    pacers = {host: base.Pacer(), base.alias_of(host): base.Pacer()}
    t_host = time.monotonic()
    for i, off in enumerate(base.ATTEMPT_OFFSETS_S, 1):
        w = t_host + off - time.monotonic()
        if w > 0:
            time.sleep(w)
        a = {'attempt': i, 'primary': base.diagnose(host, pacers[host])}
        if not base.robots_ok(a['primary']):
            a['alias'] = base.diagnose(base.alias_of(host), pacers[base.alias_of(host)])
        rec['attempts'].append(a)
        if base.robots_ok(a['primary']):
            rec['host_used'] = host
            break
        if base.robots_ok(a.get('alias') or {}):
            rec['host_used'] = base.alias_of(host); rec['alias_of'] = host
            break
    if rec['host_used'] is None:
        rec['robots'] = 'ROBOTS_UNREADABLE_AFTER_RETRY'
    else:
        base.collect(h, rec['host_used'], pacers[rec['host_used']], rec, terms=TERMS, extra_paths=EXTRA, max_products=6)
    rec['finished'] = base.now()
    return rec


if __name__ == '__main__':
    hosts = json.loads(pathlib.Path(sys.argv[1]).read_text())
    (base.OUT / 'pages').mkdir(parents=True)
    from concurrent.futures import as_completed
    res = []

    def dump(final):
        (base.OUT / 'collect_report.json').write_text(json.dumps({'hosts': len(hosts), 'results': res, 'at': base.now(), 'complete': final,
                                                                  'collector': 'b02_16_collect/1.0 (lot 107)', 'min_gap_s': base.MIN_GAP_S,
                                                                  'attempt_offsets_s': base.ATTEMPT_OFFSETS_S}, ensure_ascii=False, indent=1))
    with ThreadPoolExecutor(max_workers=12) as ex:
        for f in as_completed([ex.submit(work, h) for h in hosts]):
            res.append(f.result())
            dump(False)  # cada host acabat queda escrit: un límit de temps no perd res del que s'ha fet
    dump(True)
    from collections import Counter
    print(json.dumps({'hosts': len(res), 'robots': Counter(r.get('robots') for r in res), 'with_product': sum(1 for r in res if r.get('products')),
                      'parked': sum(1 for r in res if r.get('parked'))}, default=str))
