"""List the public Common Crawl captures of the brand's product photographs (official file names carry style, colour and view).
Reads only data.commoncrawl.org (binary search in cluster.idx, then byte ranges of the CDX shards), one request at a time; the brand's
site and its CDN are never contacted. Facts only: URL, date and archive coordinates. Usage: cc_images.py OUT_JSON"""
import gzip
import json
import random
import sys
import time
import urllib.error
import urllib.request
from collections import Counter

UA = 'rlf-ci/1.0 (Common Crawl public data, read-only)'
PREFIXES = ('net,cloudfront,d1yk18ot3qjyqd)/', 'net,cloudfront,d1hkon23sv50gp)/')  # image hosts of the official pages of 2014-2020
CONTROL = 'com,fredperry)/uk'  # pages known to be in the archive: the search must find captures here, or a zero proves nothing
KEEP = ('url', 'status', 'mime', 'mime-detected', 'digest', 'length', 'offset', 'filename')
WINDOW = 65536
SEEN = Counter()


def get(url, start=None, end=None):
    """Returns: (body, total size) of a byte range or a whole file; (None, 0) when it does not exist. Backs off when asked to slow down."""
    for n in range(8):
        headers = {'User-Agent': UA} | ({'Range': f'bytes={start}-{end}'} if start is not None else {})
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120) as r:
                body, span = r.read(), r.headers.get('Content-Range', '')
                return body, int(span.rpartition('/')[2]) if span else len(body)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None, 0
            if e.code == 403:
                raise RuntimeError('FORBIDDEN') from e
            why = str(e.code)
        except (OSError, EOFError) as e:
            why = type(e).__name__
        wait = min(300, 10 * 2 ** n) + random.random() * 5
        print('retry', n, why, 'wait', round(wait), flush=True)
        time.sleep(wait)
    raise RuntimeError('GAVE_UP')


def blocks(base, prefix):
    """Returns: the index blocks (shard, offset, length) that may hold keys with the prefix."""
    url = base + 'cluster.idx'
    head, size = get(url, 0, WINDOW - 1)
    if head is None:
        return None
    lo, hi = 0, size
    while hi - lo > WINDOW:
        mid = (lo + hi) // 2
        lines = get(url, mid, min(size, mid + WINDOW) - 1)[0].split(b'\n')
        key = lines[1].split(b' ', 1)[0].decode('utf-8', 'replace') if len(lines) > 2 else '~'
        lo, hi = (mid, hi) if key < prefix else (lo, mid)
        time.sleep(0.3)
    found, prev, pos, rest = [], None, max(0, lo - WINDOW), b''
    first = pos > 0
    while pos < size:
        data = rest + get(url, pos, min(size, pos + 4 * WINDOW) - 1)[0]
        pos += 4 * WINDOW
        lines = data.split(b'\n')
        rest = lines.pop()
        for raw in lines[1:] if first else lines:
            parts = raw.decode('utf-8', 'replace').split('\t')
            key = parts[0].split(' ', 1)[0]
            if key >= prefix and not found and prev:
                found.append(prev)
            if key > prefix and not key.startswith(prefix):
                return found
            if key.startswith(prefix):
                found.append(parts)
            prev = parts
        first = False
    return found


def captures(base, prefix):
    rows = []
    for b in blocks(base, prefix) or []:
        data = gzip.decompress(get(base + b[1], int(b[2]), int(b[2]) + int(b[3]) - 1)[0])
        for line in data.decode('utf-8', 'replace').splitlines():
            if line.startswith(prefix):
                SEEN[prefix] += 1
                _, stamp, body = line.split(' ', 2)
                r = json.loads(body)
                if 'image' in f"{r.get('mime')} {r.get('mime-detected')}" and str(r.get('status')) == '200':
                    rows.append({'timestamp': stamp, **{k: r.get(k) for k in KEEP}})
        time.sleep(0.5)
    return rows


def main(out):
    rows, failed, per = [], [], {}
    crawls = [c['id'] for c in json.loads(get('https://index.commoncrawl.org/collinfo.json')[0]) if '2014' <= c['id'][8:12] <= '2021']
    for n, crawl in enumerate(crawls):
        for prefix in (*PREFIXES, CONTROL) if n % 10 == 0 else PREFIXES:
            try:
                got = captures(f'https://data.commoncrawl.org/cc-index/collections/{crawl}/indexes/', prefix)
            except (RuntimeError, ValueError, OSError) as e:
                failed.append([crawl, prefix, str(e)[:200]])
                continue
            per[f'{crawl} {prefix}'] = len(got)
            rows += [{'crawl': crawl, **g} for g in got]
        print(crawl, len(rows), len(failed), flush=True)
        with open(out, 'w') as fh:
            json.dump({'contract': 'RLF-CC-IMAGES/1.0', 'crawls': len(crawls), 'per_query': per, 'failed': failed, 'captures_any_type': SEEN, 'rows': rows}, fh)


if __name__ == '__main__':
    main(sys.argv[1])
