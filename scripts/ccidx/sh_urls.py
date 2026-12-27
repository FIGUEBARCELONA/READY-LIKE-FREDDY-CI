"""Second-hand pieces of Fred Perry that shops had on sale in the past: every archived page of the given shops whose address names the brand.

The Common Crawl columnar index is sorted by reversed host name, so only the row groups whose name range can hold one of the shops are read.
Facts only: host, path, date and archive coordinates of one good capture per address. Usage: sh_urls.py CRAWL-ID HOSTS_JSON OUT_JSON"""
import gzip
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import duckdb

from extract import BASE, get


def surt(host):
    """Reversed host name, the order of the index files."""
    return ','.join(reversed(host.split('.')))


def main(crawl, hosts_file, out):
    """Read the index of CRAWL and write the pages of the listed shops."""
    hosts = json.load(open(hosts_file))
    names = sorted({n for h in hosts for n in (h, f'www.{h}')})
    keys = sorted(surt(h) for h in hosts)
    paths = [p for p in gzip.decompress(get(f'{BASE}crawl-data/{crawl}/cc-index-table.paths.gz')).decode().split() if '/subset=warc/' in p]
    t0, urls, failed = time.time(), {}, []

    def connect():
        con = duckdb.connect()
        con.execute('INSTALL httpfs; LOAD httpfs; SET http_retries=8; SET http_retry_wait_ms=5000; SET threads=2;')
        return con

    def ask(con, sql):  # throttled answers: back off and retry, never hammer
        for n in range(7):
            try:
                return con.execute(sql).fetchall()
            except Exception as e:
                wait = min(300, 20 * 2 ** n)
                print('retry', n, str(e)[:140], 'wait', wait, flush=True)
                time.sleep(wait)
        return None

    def one(p):
        con = connect()
        span = ask(con, f"SELECT min(stats_min_value), max(stats_max_value) FROM parquet_metadata('{BASE + p}') WHERE path_in_schema='url_surtkey'")
        if span is None:
            return p, None
        lo, hi = span[0]
        near = names if lo is None else [n for n in names if (k := surt(n.removeprefix('www.'))) and k[:len(k)] >= lo[:len(k)] and k <= hi]
        if not near:
            return p, []
        rows = []
        for i in range(0, len(near), 40):
            some = near[i:i + 40]
            lst = ','.join(f"'{n}'" for n in some)
            got = ask(con, f"SELECT url_host_name, url_path, url_protocol, strftime(fetch_time, '%Y-%m-%dT%H:%M:%SZ'), warc_filename, warc_record_offset, "
                           f"warc_record_length, content_digest FROM read_parquet('{BASE + p}') WHERE url_host_name IN ({lst}) "
                           f"AND url_host_name >= '{min(some)}' AND url_host_name <= '{max(some)}' AND fetch_status=200 "
                           f"AND contains(lower(url_path), 'perry') AND regexp_matches(lower(url_path), 'fred[-_ ]?perry')")
            if got is None:
                return p, None
            rows += got
        return p, rows

    def save(read):
        with open(out, 'w') as fh:
            json.dump({'contract': 'RLF-CCSH-URLS/1.0', 'crawl': crawl, 'hosts': len(hosts), 'files': len(paths), 'files_read': read, 'failed': failed,
                       'urls': sorted([*k, *v] for k, v in urls.items())}, fh)

    with ThreadPoolExecutor(3) as pool:
        for i, (p, rows) in enumerate(pool.map(one, paths)):
            if rows is None:
                failed.append(p)
                continue
            for h, u, *rest in rows:
                urls[(h, u[:400])] = rest
            if rows or i % 25 == 24:
                print(i, len(rows), len(urls), round(time.time() - t0), flush=True)
                save(i + 1)
    save(len(paths))
    print(json.dumps({'crawl': crawl, 'urls': len(urls), 'hosts': len({h for h, _ in urls}), 'failed': len(failed), 'seconds': round(time.time() - t0)}))


if __name__ == '__main__':
    main(*sys.argv[1:4])
