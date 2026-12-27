"""Hosts whose public URLs name Fred Perry or a casual brand, in one Common Crawl columnar index (evidence of brand presence, now or in the past).

For every host under an EU ccTLD or a generic TLD: URLs per brand with two sample paths, and how many of those brand URLs also carry a
second-hand word. Facts only (host, path, counts). Marketplaces and the brands' own sites are left out.
Usage: brand_hosts.py nth:K|CRAWL-ID OUT_JSON_GZ (K = the K-th most recent crawl) | brand_hosts.py --selftest.
What is found so far is saved every ten files, so that a job that runs out of time still leaves its reading."""
import gzip, json, sys, tempfile, time
import duckdb
from extract import BASE, EU, GENERIC, get

TLDS = EU + GENERIC
S = '[-_ +.]?'
BRANDS = {'fred perry': f'fred{S}perry', 'stone island': f'stone{S}island', 'c.p. company': f'c{S}p{S}company', 'lyle & scott': f'lyle{S}(and{S}|et{S}|und{S}|&{S}|amp{S})?scott',
          'diadora': 'diadora', 'sergio tacchini': f'sergio{S}tacchini', 'fila': 'fila', 'lonsdale': 'lonsdale', 'ben sherman': f'ben{S}sherman',
          'peaceful hooligan': f'peaceful{S}hooligan', 'lacoste': 'lacoste'}
ANY = '(^|[^a-z0-9])(' + '|'.join(BRANDS.values()) + ')([^a-z0-9]|$)'
USED = ('vintage|second' + S + 'hand|2nd' + S + 'hand|pre' + S + '(loved|owned)|gebraucht|segunda' + S + 'mano|seconde' + S + 'main|friperie|occasion|usato|tweedehands|'
        'brugt|begagnad|kaytetty|kirpputori|retro|thrift|używan|uzywan|od' + S + 'druhej' + S + 'ruky|bazar|secondhand|(19)?(70|80|90)s|y2k')
DENY = r'(^|\.)(vinted|wallapop|ebay|etsy|depop|vestiairecollective|grailed|kleinanzeigen|leboncoin|subito|marktplaats|olx|allegro|amazon|zalando|pinterest|fredperry|fred-perry|stoneisland|cpcompany|lyleandscott|diadora|sergiotacchini|fila|lonsdale|bensherman|lacoste)\.'


def sql(src):
    tl = ','.join(f"'{t}'" for t in TLDS)
    case = ' '.join(f"WHEN regexp_matches(p, '(^|[^a-z0-9])({r})([^a-z0-9]|$)') THEN '{b}'" for b, r in BRANDS.items())
    return (f"WITH u AS (SELECT DISTINCT url_host_name h, lower(url_path) p FROM read_parquet('{src}') WHERE url_host_tld IN ({tl}) "
            f"AND regexp_matches(lower(url_path), '{ANY}') AND NOT regexp_matches(url_host_name, '{DENY}')) "
            f"SELECT h, CASE {case} END b, count(*) n, count(*) FILTER (regexp_matches(p, '(^|[^a-z0-9])({USED})')) used, min(p)[:300], max(p)[:300] FROM u GROUP BY 1, 2")


def main(k, out):
    crawl = json.loads(get('https://index.commoncrawl.org/collinfo.json'))[int(k[4:])]['id'] if k.startswith('nth:') else k
    paths = [p for p in gzip.decompress(get(f'{BASE}crawl-data/{crawl}/cc-index-table.paths.gz')).decode().split() if '/subset=warc/' in p]
    con = duckdb.connect()
    con.execute('INSTALL httpfs; LOAD httpfs; SET http_retries=8; SET http_retry_wait_ms=5000;')

    def q(s):  # throttled answers: back off and retry, never hammer
        for n in range(8):
            try:
                return con.execute(s).fetchall()
            except Exception as e:
                w = min(600, 30 * 2 ** n)
                print('throttled', n, str(e)[:160], 'wait', w, flush=True)
                time.sleep(w)
        return None
    hosts, failed, t0 = {}, [], time.time()

    def save(read):
        with gzip.open(out, 'wt') as f:
            json.dump({'contract': 'RLF-CC-BRAND-HOSTS/1.1', 'crawl': crawl, 'files': len(paths), 'files_read': read, 'failed': failed, 'brands': BRANDS, 'used_re': USED,
                       'hosts': hosts}, f)
    for i, p in enumerate(paths):
        r = q(f"SELECT min(stats_min_value), max(stats_max_value) FROM parquet_metadata('{BASE + p}') WHERE path_in_schema='url_host_tld'")
        if r and r[0][0] is not None and not any(r[0][0] <= t <= r[0][1] for t in TLDS):
            continue
        rows = r and q(sql(BASE + p))
        if rows is None:
            failed.append(p)
            continue
        for h, b, n, used, a, z in rows:  # a host can span two index files
            e = hosts.setdefault(h, {}).setdefault(b, {'urls': 0, 'used': 0, 'samples': []})
            e['urls'] += n
            e['used'] += used
            e['samples'] = sorted({*e['samples'], a, z})[:2]
        print(i, len(rows), len(hosts), round(time.time() - t0), flush=True)
        time.sleep(3)
        if i % 10 == 9:
            save(i + 1)
    save(len(paths))
    print(json.dumps({'crawl': crawl, 'hosts': len(hosts), 'failed': len(failed), 'seconds': round(time.time() - t0)}))


def selftest():
    con, d = duckdb.connect(), tempfile.mkdtemp()
    rows = [('de', 'a.de', '/p/Vintage-Fred-Perry-Polo'), ('de', 'a.de', '/p/fred_perry-2'), ('es', 'b.es', '/lyle-and-scott-jersey'), ('es', 'b.es', '/filament'), ('com', 'c.com', '/cp-company-80s'),
            ('uk', 'd.uk', '/fred-perry'), ('de', 'www.ebay.de', '/fila-x'), ('it', 'e.it', '/felpa-fila-vintage'), ('fr', 'f.fr', '/lyle-scott')]
    con.execute('CREATE TABLE t(url_host_tld VARCHAR, url_host_name VARCHAR, url_path VARCHAR)')
    con.executemany('INSERT INTO t VALUES (?,?,?)', rows)
    con.execute(f"COPY t TO '{d}/t.parquet' (FORMAT parquet)")
    got = sorted((h, b, n, u) for h, b, n, u, _, _ in con.execute(sql(f'{d}/t.parquet')).fetchall())
    assert got == [('a.de', 'fred perry', 2, 1), ('b.es', 'lyle & scott', 1, 0), ('c.com', 'c.p. company', 1, 1), ('e.it', 'fila', 1, 1), ('f.fr', 'lyle & scott', 1, 0)], got
    print('selftest ok')


if __name__ == '__main__':
    selftest() if sys.argv[1] == '--selftest' else main(sys.argv[1], sys.argv[2])
