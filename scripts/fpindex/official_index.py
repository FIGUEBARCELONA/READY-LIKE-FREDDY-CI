"""Every address of the brand's own sites that the public web archive (Common Crawl) holds, from its columnar index: a second, independent reading of the official pages.

The first reading asked the address index for known kinds of page; this one takes every address of the four official domains, whatever it is, so a garment that
was missed shows up. The index files are sorted by reversed host name: the few files that can hold a domain are found by halving. Facts only (address, status,
time and archive coordinates); no page is downloaded and the live sites are never asked anything.
Usage: official_index.py OUT_DIR CRAWL..."""
import gzip
import json
import pathlib
import sys
import time
import urllib.error
import urllib.request

DATA = 'https://data.commoncrawl.org/'
KEYS = ('com,fredperry', 'eu,fredperry', 'jp,fredperry', 'us,fredperry')  # the first one also covers fredperrysubculture.com
DOMAINS = ('fredperry.com', 'fredperrysubculture.com', 'fredperry.eu', 'fredperry.jp', 'fredperry.us')


def files_for(key, spans):
    """Args: start of a reversed host name and a function from file number to its first and last key, with the number of files as `spans.n`.
    Returns: numbers of the files whose range can hold an address that starts that way, found by halving."""
    lo, hi = 0, spans.n
    while lo < hi:  # first file whose last key reaches the start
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
    """First and last key of every index file of a crawl, read once each. Snapshots from the end of 2017 on keep no range for the address, so the range of the reversed
    host name is used instead (same order); without either, the first row of the file and of the next one."""

    def __init__(self, ask, sources):
        self.ask, self.sources, self.seen, self.firsts, self.n = ask, sources, {}, {}, len(sources)

    def __call__(self, i):
        if i not in self.seen:
            kept = {c: (a, b) for c, a, b in self.ask(
                f"SELECT path_in_schema, min(coalesce(stats_min_value, stats_min)), max(coalesce(stats_max_value, stats_max)) FROM parquet_metadata('{self.sources[i]}') "
                "WHERE path_in_schema IN ('url_surtkey', 'url_host_name_reversed') GROUP BY 1")}
            for column in ('url_surtkey', 'url_host_name_reversed'):
                first, last = kept.get(column) or (None, None)
                if first and last:
                    self.seen[i] = (first.replace('.', ','), last.replace('.', ',')) if column != 'url_surtkey' else (first, last)
                    break
            else:
                self.seen[i] = (self.first(i), self.first(i + 1) if i + 1 < self.n else '~')
        return self.seen[i]

    def first(self, i):
        """Args: file number. Returns: the key of its first row."""
        if i not in self.firsts:
            self.firsts[i] = self.ask(f"SELECT url_surtkey FROM read_parquet('{self.sources[i]}') LIMIT 1")[0][0]
        return self.firsts[i]


def rows_of(ask, source, key):
    """Args: query function, one index file and the start of a key. Returns: every capture of the official domains in that file."""
    names = ','.join(f"'{d}'" for d in DOMAINS)
    return ask(f"SELECT url_host_name, url_path, url_query, url_protocol, fetch_status, strftime(fetch_time, '%Y-%m-%dT%H:%M:%SZ'), warc_filename, warc_record_offset, warc_record_length, content_digest "
               f"FROM read_parquet('{source}') WHERE url_surtkey >= '{key}' AND url_surtkey < '{key}~' AND url_host_registered_domain IN ({names})")


def listing(ask, sources):
    """Args: query function and the index files of one crawl. Returns: captures, without repeats, and how many files were opened."""
    spans, found = Spans(ask, sources), set()
    for key in KEYS:
        for i in files_for(key, spans):
            found.update(tuple(r) for r in rows_of(ask, sources[i], key))
    return sorted(found, key=str), len(spans.seen)


def get(url, tries=6):
    """Args: address. Returns: bytes; None for 404; OSError when there is no answer after waiting longer each time."""
    for n in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'catalogue-research/1.0'}), timeout=180) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
        except OSError as e:
            print('retry', url[-60:], str(e)[:80], flush=True)
        time.sleep(20 * 2 ** n)
    raise OSError('without answer')


def main(out, crawls):
    """Args: output folder and crawls. One file per crawl, so a run that stops keeps what it has."""
    import duckdb
    root = pathlib.Path(out)
    root.mkdir(parents=True, exist_ok=True)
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

    report, t0 = {'contract': 'RLF-KB-OFICIAL-INDEX/1.0', 'domains': DOMAINS, 'crawls': {}, 'without_index': [], 'failed': []}, time.time()
    for crawl in crawls:
        try:
            listed = get(f'{DATA}crawl-data/{crawl}/cc-index-table.paths.gz')
            if listed is None:
                report['without_index'].append(crawl)
                continue
            sources = [DATA + p for p in gzip.decompress(listed).decode().split() if '/subset=warc/' in p]
            rows, opened = listing(ask, sources)
            (root / f'{crawl}.json.gz').write_bytes(gzip.compress(json.dumps(rows).encode(), 9, mtime=0))
            report['crawls'][crawl] = {'files': len(sources), 'opened': opened, 'captures': len(rows), 'good': sum(r[4] == 200 for r in rows)}
        except Exception as e:  # one snapshot that cannot be read never stops the others; it is written down as failed
            report['failed'].append([crawl, f'{type(e).__name__}: {e}'[:160]])
        print(crawl, report['crawls'].get(crawl), len(report['failed']), round(time.time() - t0), flush=True)
        (root / 'report.json').write_text(json.dumps(report, indent=1) + '\n')


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2:])
