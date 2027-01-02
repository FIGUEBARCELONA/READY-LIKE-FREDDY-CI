"""Garments of Fred Perry in the Westminster Menswear Archive, from the columnar index of the public web archive (Common Crawl).

The index files of a crawl are sorted by reversed host name: the files that can hold one of the catalogue's hosts are found by halving, so each crawl costs
a few dozen small reads instead of a slow query. Nothing is asked to the live catalogue.
Usage: wma2.py OUT_DIR CRAWL... Writes report.json (facts only) and members/ (page bodies, encrypted before leaving the runner)."""
import gzip
import hashlib
import json
import pathlib
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from wma import BRAND, DATA, HOSTS, body_of, get, name_of


SKIP = re.compile(r'\.(?:css|js|png|jpe?g|gif|svg|ico|pdf|xml|woff2?)(?:\?|$)|/reports|user/|clipboard|;(?:dc|ead|eac|skos|csv)', re.I)


def surt(host):
    """Args: host name. Returns: the same name reversed, as the index orders it."""
    return ','.join(reversed(host.split('.')))


def files_for(key, spans):
    """Args: reversed host name and a function from file number to its first and last key, and the number of files as `spans.n`.
    Returns: numbers of the files whose range can hold the host, found by halving."""
    lo, hi = 0, spans.n
    while lo < hi:  # first file whose last key reaches the host
        mid = (lo + hi) // 2
        if spans(mid)[1] < key:
            lo = mid + 1
        else:
            hi = mid
    out = []
    while lo < spans.n and spans(lo)[0][:len(key)] <= key:
        out.append(lo)
        lo += 1
    return out


class Spans:
    """First and last key of every index file of a crawl, read once each."""

    def __init__(self, ask, paths):
        self.ask, self.paths, self.seen, self.n = ask, paths, {}, len(paths)

    def __call__(self, i):
        if i not in self.seen:
            self.seen[i] = self.ask(f"SELECT min(stats_min_value), max(stats_max_value) FROM parquet_metadata('{DATA + self.paths[i]}') WHERE path_in_schema='url_surtkey'")[0]
        return self.seen[i]


def main(out, crawls):
    """Args: output folder and crawls."""
    import duckdb
    root = pathlib.Path(out)
    (root / 'members').mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute('INSTALL httpfs; LOAD httpfs; SET http_retries=8; SET http_retry_wait_ms=5000;')

    def ask(sql):  # throttled answers: back off and retry, never hammer
        for n in range(7):
            try:
                return con.execute(sql).fetchall()
            except Exception as e:
                print('retry', n, str(e)[:140], flush=True)
                time.sleep(min(300, 20 * 2 ** n))
        raise OSError('index without answer')

    seen, failed, other, samples, read_files, t0 = {}, [], {}, [], 0, time.time()
    for crawl in crawls:
        try:
            paths = [p for p in gzip.decompress(get(f'{DATA}crawl-data/{crawl}/cc-index-table.paths.gz')).decode().split() if '/subset=warc/' in p]
            spans = Spans(ask, paths)
            for host in HOSTS:
                for i in files_for(surt(host), spans):
                    rows = ask(f"SELECT url, strftime(fetch_time, '%Y%m%d%H%M%S'), warc_filename, warc_record_offset, warc_record_length, content_digest "
                               f"FROM read_parquet('{DATA + paths[i]}') WHERE url_host_name='{host}' AND fetch_status=200")
                    for url, stamp, name, offset, length, digest in rows:
                        path = url.split('/', 3)[-1]
                        slug = name_of(url) or (None if SKIP.search(path) else path)  # lists name pieces too: every page of the catalogue is read once
                        if slug and stamp > seen.get(slug, {}).get('timestamp', ''):
                            seen[slug] = {'url': url, 'timestamp': stamp, 'filename': name, 'offset': offset, 'length': length, 'digest': digest}
                        elif not slug:
                            other[host] = other.get(host, 0) + 1
                            if len(samples) < 60:
                                samples.append(path[:120])
            read_files += len(spans.seen)
        except OSError as e:
            failed.append([crawl, str(e)[:80]])
        print(crawl, len(seen), sum(other.values()), len(failed), round(time.time() - t0), flush=True)

    def read(item):
        slug, r = item
        raw = get(DATA + r['filename'], (int(r['offset']), int(r['length'])))
        try:
            body = body_of(raw) if raw else None
        except Exception as e:
            return slug, r, None, str(e)[:120]
        return slug, r, body, None if body else 'NO_ANSWER'

    rows, errors = [], []
    with ThreadPoolExecutor(3) as pool:
        for slug, r, body, error in pool.map(read, sorted(seen.items())):
            if error:
                errors.append([slug, error])
            elif BRAND.search(body.decode('utf-8', 'replace')):
                sha = hashlib.sha256(body).hexdigest()
                (root / 'members' / f'{sha}.gz').write_bytes(gzip.compress(body, 6, mtime=0))
                rows.append({'slug': slug, 'url': r['url'], 'timestamp': r['timestamp'], 'sha256': sha, 'warc': [r['filename'], int(r['offset']), int(r['length'])],
                             'digest': r['digest']})
    report = {'contract': 'RLF-KB-WMA/1.0', 'crawls': len(crawls), 'crawl_ids': crawls, 'asked': read_files, 'index_failed': failed, 'objects_archived': len(seen),
              'other_pages': other, 'other_samples': samples, 'objects_with_brand': len(rows), 'errors': errors, 'rows': rows}
    (root / 'report.json').write_text(json.dumps(report, indent=1) + '\n')
    print(json.dumps({k: v if isinstance(v, int) else len(v) for k, v in report.items() if k != 'contract'}))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2:])
# the index is read by halving
