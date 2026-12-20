"""Extract candidate shop hosts from the Common Crawl columnar URL index (public parquet, https://data.commoncrawl.org).

A host is a candidate when the crawl holds product URLs of it (common shop paths) whose path names a second-hand or vintage word
or the brand. Only EU ccTLDs and generic TLDs are kept. Output: facts only (host, TLD, counts per word, up to 3 sample paths).
Usage: python3 extract.py CRAWL|latest OUT_JSON."""
import gzip, json, re, sys, time, urllib.request
import duckdb

BASE = 'https://data.commoncrawl.org/'
EU = ['at', 'be', 'bg', 'cy', 'cz', 'de', 'dk', 'ee', 'es', 'fi', 'fr', 'gr', 'hr', 'hu', 'ie', 'it', 'lt', 'lu', 'lv', 'mt', 'nl', 'pl',
      'pt', 'ro', 'se', 'si', 'sk', 'eu']
GENERIC = ['com', 'net', 'org', 'shop', 'store', 'info', 'online', 'biz', 'co', 'fashion', 'clothing', 'boutique', 'style', 'vintage']
TLDS = EU + GENERIC
PATH_RE = r'^/([a-z]{2}(-[a-z]{2})?/)?(products|producto|productos|produkt|produkte|prodotto|prodotti|produit|produits|product|p)/'
WORDS = {'vintage': 'vintage', 'segunda_mano': 'segunda-?mano', 'second_hand': 'second-?hand|secondhand', 'gebraucht': 'gebraucht',
         'occasion': 'occasion', 'seconde_main': 'seconde-?main', 'usato': 'usato', 'tweedehands': 'tweedehands', 'brugt': 'brugt',
         'begagnad': 'begagnad', 'fred_perry': 'fred-?perry'}
WORD_RE = '|'.join(WORDS.values())


def get(url, tries=6):
    for i in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                return r.read()
        except Exception as e:
            print('retry', url, e, flush=True)
            time.sleep(10 * (i + 1))
    raise SystemExit('unreachable ' + url)


def main(crawl, out):
    if crawl == 'latest' or crawl.startswith('nth:'):  # nth:K = the K-th most recent crawl (0 = latest)
        crawl = json.loads(get('https://index.commoncrawl.org/collinfo.json'))[0 if crawl == 'latest' else int(crawl[4:])]['id']
    paths = [p for p in gzip.decompress(get(f'{BASE}crawl-data/{crawl}/cc-index-table.paths.gz')).decode().split() if '/subset=warc/' in p]
    con = duckdb.connect()
    con.execute('INSTALL httpfs; LOAD httpfs; SET http_retries=8; SET http_retry_wait_ms=5000;')
    tl = ','.join(f"'{t}'" for t in TLDS)
    hosts, done, t0 = {}, [], time.time()
    def q(sql):  # Common Crawl answers 403/503 when throttling: back off and retry, never hammer
        for k in range(9):
            try:
                return con.execute(sql).fetchall()
            except Exception as e:
                w = min(600, 30 * 2 ** k)
                print('throttled', k, str(e)[:160], 'wait', w, flush=True)
                time.sleep(w)
        return None
    failed = []
    for i, p in enumerate(paths):
        r = q(f"SELECT min(stats_min_value), max(stats_max_value) FROM parquet_metadata('{BASE + p}') WHERE path_in_schema='url_host_tld'")
        if r is None:
            failed.append(p)
            continue
        rng = r[0]
        if rng[0] is not None and not any(rng[0] <= t <= rng[1] for t in TLDS):
            done.append({'path': p, 'skipped': True, 'tld_range': rng})
            continue
        rows = q(f"SELECT url_host_tld, url_host_name, lower(url_path) FROM read_parquet('{BASE + p}') WHERE url_host_tld IN ({tl}) "
                 f"AND regexp_matches(lower(url_path), '{PATH_RE}') AND regexp_matches(lower(url_path), '{WORD_RE}')")
        if rows is None:
            failed.append(p)
            continue
        for tld, h, path in rows:
            e = hosts.setdefault(h, {'tld': tld, 'n': 0, 'words': {}, 'sample': []})
            e['n'] += 1
            for w, rx in WORDS.items():
                if re.search(rx, path):
                    e['words'][w] = e['words'].get(w, 0) + 1
            if len(e['sample']) < 3:
                e['sample'].append(path[:200])
        done.append({'path': p, 'matches': len(rows), 'tld_range': rng})
        print(i, p.rsplit('/', 1)[1][:10], rng, len(rows), len(hosts), round(time.time() - t0), flush=True)
        time.sleep(3)
    json.dump({'contract': 'RLF-CCIDX-EXTRACT/1.0', 'crawl': crawl, 'files': done, 'failed': failed, 'tlds': TLDS, 'path_re': PATH_RE, 'words': WORDS,
               'hosts': hosts}, open(out, 'w'))
    print(json.dumps({'crawl': crawl, 'hosts': len(hosts), 'files': len(paths), 'failed': len(failed), 'seconds': round(time.time() - t0)}))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
