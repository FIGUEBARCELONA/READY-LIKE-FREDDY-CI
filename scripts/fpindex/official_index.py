"""Every address of the brand's own sites that the public web archive (Common Crawl) holds, from its columnar index: a second, independent reading of the official pages.

The first reading asked the address index for known kinds of page; this one takes every address of the four official domains, whatever it is, so a garment that
was missed shows up. The footer of every index file says which addresses it can hold; only the files that can hold a domain are read. Facts only (address, status,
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
COLUMNS = ('url_surtkey', 'url_host_name_reversed', 'url_host_tld')  # from the finest to the coarsest
DOMAINS = ('fredperry.com', 'fredperrysubculture.com', 'fredperry.eu', 'fredperry.jp', 'fredperry.us')


def overlap(key, span):
    """Args: start of a reversed host name and the (first, last) key of a file, or None when its footer keeps no range. Returns: True if the file can hold such an address."""
    return span is None or (span[0][:len(key)] <= key and span[1] >= key)


def ranges(ask, sources, step=40):
    """Args: query function and the index files of one crawl. Returns: (first, last) key of each file, or None. Every footer is read: since the middle of 2020 the files of
    a snapshot no longer follow each other in order of address, so halving misses them. Without a range for the address, the one of the host name or of the country ending is used."""
    out = {}
    for n in range(0, len(sources), step):
        group = ','.join(f"'{s}'" for s in sources[n:n + step])
        for name, column, first, last in ask(
                "SELECT file_name, path_in_schema, min(coalesce(stats_min_value, stats_min)), max(coalesce(stats_max_value, stats_max)) "
                f"FROM parquet_metadata([{group}]) WHERE path_in_schema IN {COLUMNS} GROUP BY 1, 2"):
            if first and last:
                out.setdefault(name, {})[column] = (first, last) if column == COLUMNS[0] else (first.replace('.', ','), last.replace('.', ',') + '~')
    return [next((out[s][c] for c in COLUMNS if c in out.get(s, {})), None) for s in sources]


def rows_of(ask, source, key):
    """Args: query function, one index file and the start of a key. Returns: every capture of the official domains in that file."""
    names = ','.join(f"'{d}'" for d in DOMAINS)
    return ask(f"SELECT url_host_name, url_path, url_query, url_protocol, fetch_status, strftime(fetch_time, '%Y-%m-%dT%H:%M:%SZ'), warc_filename, warc_record_offset, warc_record_length, content_digest "
               f"FROM read_parquet('{source}') WHERE url_surtkey >= '{key}' AND url_surtkey < '{key}~' AND url_host_registered_domain IN ({names})")


def listing(ask, sources):
    """Args: query function and the index files of one crawl. Returns: captures, without repeats, and how many files were opened."""
    spans = ranges(ask, sources)
    print('ranges', sum(x is not None for x in spans), 'in order', all(x and y and x[0] <= y[0] for x, y in zip(spans, spans[1:])), spans[:2], flush=True)
    todo, found = {(i, key) for key in KEYS for i, span in enumerate(spans) if overlap(key, span)}, set()
    for i, key in sorted(todo):
        found.update(tuple(r) for r in rows_of(ask, sources[i], key))
    return sorted(found, key=str), len({i for i, _ in todo})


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
