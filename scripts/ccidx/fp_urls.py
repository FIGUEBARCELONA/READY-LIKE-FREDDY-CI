"""List public shop product URLs that name Fred Perry together with an official style-colour code (e.g. m3600-v21), from the Common
Crawl columnar URL index. Facts only (host, path). The brand's own site and marketplaces are left out. Usage: fp_urls.py nth:K|CRAWL-ID OUT_JSON
Every URL keeps the archive coordinates of one good capture (file, offset, length, digest), so that a page the shop has since removed can
still be read from the public archive, never from the shop."""
import gzip, json, sys, time
import duckdb
from extract import BASE, EU, GENERIC, get

TLDS = EU + GENERIC + ['uk', 'jp', 'us', 'ca', 'au', 'ch', 'no', 'nz', 'kr', 'hk', 'tw', 'sg']
CODE = '[^a-z0-9][a-z]{1,2}[0-9]{2,5}[-_/]?[0-9a-z]{3}([^a-z0-9]|$)'
DENY = r'(^|\.)(vinted|wallapop|ebay|fredperry|fred-perry)\.'


def save(out, crawl, files, read, failed, urls):
    with open(out, 'w') as fh:
        json.dump({'contract': 'RLF-CCFP-URLS/1.1', 'crawl': crawl, 'files': files, 'files_read': read, 'failed': failed, 'code_re': CODE,
                   'urls': sorted([*key, *rest] for key, rest in urls.items())}, fh)


def main(k, out):
    crawl = json.loads(get('https://index.commoncrawl.org/collinfo.json'))[int(k[4:])]['id'] if k.startswith('nth:') else k
    paths = [p for p in gzip.decompress(get(f'{BASE}crawl-data/{crawl}/cc-index-table.paths.gz')).decode().split() if '/subset=warc/' in p]
    con = duckdb.connect()
    con.execute('INSTALL httpfs; LOAD httpfs; SET http_retries=8; SET http_retry_wait_ms=5000;')
    tl = ','.join(f"'{t}'" for t in TLDS)

    def q(sql):  # throttled answers: back off and retry, never hammer
        for n in range(8):
            try:
                return con.execute(sql).fetchall()
            except Exception as e:
                w = min(600, 30 * 2 ** n)
                print('throttled', n, str(e)[:160], 'wait', w, flush=True)
                time.sleep(w)
        return None
    urls, failed, t0 = {}, [], time.time()
    for i, p in enumerate(paths):
        r = q(f"SELECT min(stats_min_value), max(stats_max_value) FROM parquet_metadata('{BASE + p}') WHERE path_in_schema='url_host_tld'")
        if r and r[0][0] is not None and not any(r[0][0] <= t <= r[0][1] for t in TLDS):
            continue
        rows = r and q(f"SELECT url_host_name, url_path FROM read_parquet('{BASE + p}') WHERE url_host_tld IN ({tl}) AND fetch_status=200 "
                       f"AND contains(lower(url_path), 'perry') AND regexp_matches(lower(url_path), 'fred[-_ ]?perry') "
                       f"AND regexp_matches(lower(url_path), '{CODE}') AND NOT regexp_matches(url_host_name, '{DENY}')")
        if rows is None:
            failed.append(p)
            continue
        for host in sorted({h for h, _ in rows}):  # coordinates of the few matches, one host at a time: only its row groups are read
            wanted = {u for h, u in rows if h == host}
            full = q(f"SELECT url_path, url_protocol, strftime(fetch_time, '%Y-%m-%dT%H:%M:%SZ'), warc_filename, warc_record_offset, warc_record_length, "
                     f"content_digest FROM read_parquet('{BASE + p}') WHERE url_host_name='{host}' AND fetch_status=200 AND contains(lower(url_path), 'perry')")
            if full is None:
                failed.append(f'{p}#{host}')
                continue
            for u, *rest in full:
                if u in wanted:
                    urls[(host, u[:400])] = rest
        print(i, len(rows), len(urls), round(time.time() - t0), flush=True)
        time.sleep(3)
        if i % 10 == 9:  # what is found so far survives a job that runs out of time
            save(out, crawl, len(paths), i + 1, failed, urls)
    save(out, crawl, len(paths), len(paths), failed, urls)
    print(json.dumps({'crawl': crawl, 'urls': len(urls), 'hosts': len({h for h, _ in urls}), 'failed': len(failed), 'seconds': round(time.time() - t0)}))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
