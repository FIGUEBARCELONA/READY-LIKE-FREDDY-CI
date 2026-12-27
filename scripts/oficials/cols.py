"""Every archived page of the official country sites of the brand, from the columnar index of the public web archive (the address index server answers one crawl per hour).

The files of the index are sorted by reversed address, so a binary search over their footers finds the few that can hold a site. Facts only, in the same form as index.py.
Usage: cols.py GROUP GROUPS OUT_JSON (crawls are dealt in turns to the groups)."""
import gzip
import json
import re
import sys
import time

from arxiu import DATA, INDEX, get
from index import keep

DOMAINS = ('fredperry.jp', 'fredperry.us', 'fredperry.eu', 'fredperrysubculture.com', 'fredperry.co.jp', 'fred-perry.jp', 'fredperry.com.au', 'fredperry.co.uk')
SAFE = re.compile(r"^[a-z0-9.,-]+$")


def surt(domain):
    """Args: domain. Returns: its name in the order of the index (jp,fredperry)."""
    return ','.join(reversed(domain.split('.')))


def holders(n, bounds, low, high):
    """Args: number of files, function (file) -> (first, last key) or None, and a key range. Returns: the files that can hold keys of the range, or None when a footer cannot be
    read or the files are not in order."""
    lo, hi, last = 0, n, None
    while lo < hi:  # first file whose last key is not before the range
        mid = (lo + hi) // 2
        b = bounds(mid)
        if b is None or b[0] > b[1] or (last and (mid > last[0]) != (b[0] >= last[1][0])):
            return None
        last = (mid, b)
        if b[1] < low:
            lo = mid + 1
        else:
            hi = mid
    out = []
    while lo < n:
        b = bounds(lo)
        if b is None:
            return None
        if b[0] > high:
            break
        out.append(lo)
        lo += 1
    return out


def main(group, groups, out):
    """Args: number of this group, how many groups and output file."""
    import duckdb
    con = duckdb.connect()
    con.execute('INSTALL httpfs; LOAD httpfs; SET http_retries=8; SET http_retry_wait_ms=5000; SET threads=4;')

    def ask(sql):  # throttled answers: back off and retry, never hammer
        for n in range(7):
            try:
                return con.execute(sql).fetchall()
            except Exception as e:
                print('retry', n, str(e)[:140], flush=True)
                time.sleep(min(300, 20 * 2 ** n))
        return None

    crawls = [c['id'] for c in json.loads(get(INDEX + 'collinfo.json')) if re.match(r'CC-MAIN-20(1[3-9]|2\d)-\d\d$', c['id'])][int(group)::int(groups)]
    seen, failed, counts, done = {}, [], {}, []
    for crawl in crawls:
        listing = get(f'{DATA}crawl-data/{crawl}/cc-index-table.paths.gz')
        paths = [p for p in gzip.decompress(listing).decode().split() if '/subset=warc/' in p] if listing else []
        if not paths:
            failed.append([crawl, 'NO_COLUMNAR_INDEX'])
            continue
        cache = {}

        def bounds(i):
            if i not in cache:
                r = ask(f"SELECT min(stats_min_value), max(stats_max_value) FROM parquet_metadata('{DATA + paths[i]}') WHERE path_in_schema='url_surtkey'")
                cache[i] = None if r is None or r[0][0] is None else r[0]
            return cache[i]

        for d in DOMAINS:
            k = surt(d)
            assert SAFE.match(k)
            low, high = k + ')', k + '-'  # hosts of the domain: 'jp,fredperry)…' and 'jp,fredperry,shop)…' (')' < ',' < '-')
            files = holders(len(paths), bounds, low, high)
            if files is None:
                failed.append([crawl, d])
                continue
            for i in files:
                rows = ask(f"SELECT url, strftime(fetch_time, '%Y%m%d%H%M%S'), warc_filename, warc_record_offset, warc_record_length, content_digest FROM read_parquet('{DATA + paths[i]}') "
                           f"WHERE url_surtkey >= '{low}' AND url_surtkey < '{high}' AND fetch_status=200")
                if rows is None:
                    failed.append([crawl, d])
                    continue
                keep(seen, crawl, [dict(zip(('url', 'timestamp', 'filename', 'offset', 'length', 'digest'), r)) for r in rows])
                counts[d] = counts.get(d, 0) + len(rows)
        done.append(crawl)
        print(crawl, len(seen), counts, len(cache), len(failed), flush=True)
        with open(out, 'w') as fh:
            json.dump({'contract': 'RLF-KB-OFICIALS/1.1', 'crawls': crawls, 'read': done, 'failed': failed, 'captures': counts, 'pages': seen}, fh)


if __name__ == '__main__':
    main(*sys.argv[1:4])
