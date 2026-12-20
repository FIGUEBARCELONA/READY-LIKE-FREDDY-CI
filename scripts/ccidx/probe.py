"""Probe: Common Crawl columnar URL index (cc-index-table, public parquet over https://data.commoncrawl.org).

Measures, on a few parquet files of one crawl, the size of the columns needed and how well the row-group statistics on
url_host_tld let a reader skip non-EU rows; then runs the candidate filter on those files. Writes only facts (counts, sizes,
host names and product paths), never page text. Usage: python3 probe.py CRAWL N_FILES OUT_JSON."""
import gzip, io, json, re, sys, time, urllib.request
import duckdb

BASE = 'https://data.commoncrawl.org/'
EU = ['at', 'be', 'bg', 'cy', 'cz', 'de', 'dk', 'ee', 'es', 'fi', 'fr', 'gr', 'hr', 'hu', 'ie', 'it', 'lt', 'lu', 'lv', 'mt', 'nl', 'pl',
      'pt', 'ro', 'se', 'si', 'sk', 'eu']
PATH_RE = r'^/([a-z]{2}(-[a-z]{2})?/)?(products|producto|productos|produkt|produkte|prodotto|prodotti|produit|produits|product|p)/'
WORD_RE = r'vintage|segunda-?mano|second-?hand|gebraucht|occasion|usato|tweedehands|fred-?perry|secondhand|seconde-?main|brugt|begagnad'


def get(url, tries=6):
    for i in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                return r.read()
        except Exception as e:
            print('retry', url, e, flush=True)
            time.sleep(10 * (i + 1))
    raise SystemExit('unreachable ' + url)


def main(crawl, n, out):
    paths = gzip.decompress(get(f'{BASE}crawl-data/{crawl}/cc-index-table.paths.gz')).decode().split()
    warc = [p for p in paths if '/subset=warc/' in p]
    con = duckdb.connect()
    con.execute('INSTALL httpfs; LOAD httpfs; SET http_retries=8; SET http_retry_wait_ms=5000;')
    res = {'crawl': crawl, 'files_total': len(warc), 'files': [], 'by_tld': {}}
    tl = ','.join(f"'{t}'" for t in EU)
    meta = {}
    for p in warc:  # phase 1: footers only (row-group statistics), every file
        md = con.execute(f"SELECT row_group_id, path_in_schema, total_compressed_size, stats_min_value, stats_max_value, row_group_num_rows "
                         f"FROM parquet_metadata('{BASE + p}') WHERE path_in_schema IN ('url_host_tld','url_path','url_host_name')").fetchall()
        rgs = {}
        for rg, col, size, mn, mx, rows in md:
            g = rgs.setdefault(rg, {'rows': rows})
            g[col] = size
            if col == 'url_host_tld':
                g['tld_min'], g['tld_max'] = mn, mx
        eu = [g for g in rgs.values() if g.get('tld_min') is not None and any(g['tld_min'] <= t <= g['tld_max'] for t in EU)]
        meta[p] = {'row_groups': len(rgs), 'rows': sum(g['rows'] for g in rgs.values()), 'eu_row_groups': len(eu),
                   'eu_rows': sum(g['rows'] for g in eu), 'tld_range': [min((g.get('tld_min') or '~') for g in rgs.values()), max((g.get('tld_max') or '') for g in rgs.values())],
                   'bytes_cols_eu': sum(g.get('url_path', 0) + g.get('url_host_tld', 0) + g.get('url_host_name', 0) for g in eu)}
    res['meta'] = meta
    res['eu_files'] = sum(1 for m in meta.values() if m['eu_rows'])
    res['eu_rows'] = sum(m['eu_rows'] for m in meta.values())
    res['eu_bytes'] = sum(m['bytes_cols_eu'] for m in meta.values())
    print(json.dumps({k: res[k] for k in ('files_total', 'eu_files', 'eu_rows', 'eu_bytes')}), flush=True)
    picks = sorted((p for p in meta if meta[p]['eu_rows']), key=lambda p: -meta[p]['eu_rows'])[:n]
    for p in picks:  # phase 2: run the filter on the EU-heaviest files
        t1 = time.time()
        rows = con.execute(f"SELECT url_host_tld, url_host_name, url_path FROM read_parquet('{BASE + p}') WHERE url_host_tld IN ({tl}) "
                           f"AND regexp_matches(lower(url_path), '{PATH_RE}') AND regexp_matches(lower(url_path), '{WORD_RE}')").fetchall()
        t2 = time.time()
        hosts = {}
        for tld, h, path in rows:
            hosts.setdefault(h, {'tld': tld, 'n': 0, 'fred_perry': 0, 'sample': path})
            hosts[h]['n'] += 1
            hosts[h]['fred_perry'] += bool(re.search('fred-?perry', path.lower()))
        res['files'].append({'path': p, **meta[p], 'query_s': round(t2 - t1, 1), 'matches': len(rows), 'hosts': hosts})
        print(json.dumps({k: v for k, v in res['files'][-1].items() if k != 'hosts'}), flush=True)
    json.dump(res, open(out, 'w'), indent=1)


if __name__ == '__main__':
    main(sys.argv[1], int(sys.argv[2]), sys.argv[3])
