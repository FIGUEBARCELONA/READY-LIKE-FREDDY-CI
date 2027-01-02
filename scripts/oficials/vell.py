"""Every page of the official sites in the oldest snapshots of the public web archive (2008 to 2012), which have no columnar index: their sorted address list is searched by halving.

Facts only, in the same form as index.py. Usage: vell.py OUT_JSON"""
import gzip
import json
import sys
import urllib.request

from arxiu import DATA, get
from index import keep

CRAWLS = ('CC-MAIN-2008-2009', 'CC-MAIN-2009-2010', 'CC-MAIN-2012')
SITES = ('com,fredperry', 'com,fredperrysubculture', 'eu,fredperry', 'jp,fredperry', 'us,fredperry', 'uk,co,fredperry', 'jp,co,fredperry', 'au,com,fredperry', 'com,fredperrytellusyourstory')
STEP = 1 << 16


def belongs(key, site):
    """Args: key of an index row and a site written backwards. Returns: whether the address is of that site or of one of its hosts."""
    return key.startswith((site + ')', site + ',', site + ':'))


def blocks(read, size, site):
    """Args: reader (offset, length) -> bytes of the block list, its size and a site. Returns: the (file, offset, length) of each block that can hold the site."""
    def line_at(pos):
        text = read(max(pos - 1, 0), STEP)
        cut = 0 if pos == 0 else text.index(b'\n') + 1
        end = text.find(b'\n', cut)
        return (max(pos - 1, 0) + cut, text[cut:end if end >= 0 else None].decode('utf-8', 'replace'))

    lo, hi = 0, size
    while hi - lo > 2000:
        mid = (lo + hi) // 2
        at, line = line_at(mid)
        if not line or line.split(' ')[0] >= site:
            hi = mid
        else:
            lo = at
    out, pos = [], lo
    data = b''
    while True:
        data += read(pos, STEP)
        pos += STEP
        rows = data.split(b'\n')
        data = rows.pop() if pos < size else b''
        for raw in rows:
            p = raw.decode('utf-8', 'replace').split('\t')
            if len(p) < 4:
                continue
            key = p[0].split(' ')[0]
            if key > site and not belongs(key, site) and key > site + '~':
                return out
            if key < site:
                out = []  # only the last block before the site can hold its first addresses
            out.append((p[1], int(p[2]), int(p[3])))
        if pos >= size:
            return out


def size_of(url):
    """Args: address of a file of the archive. Returns: its length in bytes."""
    q = urllib.request.Request(url, headers={'User-Agent': 'catalogue-research/1.0', 'Range': 'bytes=0-0'})
    with urllib.request.urlopen(q, timeout=120) as r:
        return int(r.headers['Content-Range'].rpartition('/')[2])


def main(out):
    """Args: output file."""
    seen, counts, failed = {}, {}, []
    for crawl in CRAWLS:
        base = f'{DATA}cc-index/collections/{crawl}/indexes/'
        try:
            size = size_of(base + 'cluster.idx')
        except Exception as e:
            failed.append([crawl, str(e)[:120]])
            continue
        for site in SITES:
            n = 0
            for name, at, length in blocks(lambda o, k: get(base + 'cluster.idx', (o, k)) or b'', size, site):
                for line in gzip.decompress(get(base + name, (at, length))).decode('utf-8', 'replace').splitlines():
                    key, stamp, fields = line.split(' ', 2)
                    if not belongs(key, site):
                        continue
                    r = json.loads(fields)
                    if r.get('status') in ('200', '-', None):
                        keep(seen, crawl, [{'timestamp': stamp, 'digest': '', **r}])
                        n += 1
            counts[f'{crawl} {site}'] = n
            print(crawl, site, n, len(seen), flush=True)
    json.dump({'contract': 'RLF-KB-OFICIALS/1.0', 'crawls': list(CRAWLS), 'failed': failed, 'captures': counts, 'pages': seen}, open(out, 'w'))


if __name__ == '__main__':
    main(sys.argv[1])
