"""Garments of Fred Perry in the public catalogue of the Westminster Menswear Archive, read from the public web archive (Common Crawl).

The university links its catalogue from its own web site, but the live server asks for a browser with JavaScript, so nothing is asked to it: only the
copies that the public archive already holds are read. One request at a time to the index; three at a time to the data store.
Usage: wma.py OUT_DIR. Writes report.json (addresses, dates, hashes: facts only) and members/ (page bodies, to be encrypted before leaving the runner)."""
import gzip
import hashlib
import json
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

INDEX, DATA = 'https://index.commoncrawl.org/', 'https://data.commoncrawl.org/'
HOSTS = ('ukdps.uwestminster-ro.tmp.accesstomemory.org', 'ukdps.uwestminster-edit.tmp.accesstomemory.org', 'uwestminster.test.accesstomemory.net',
         'westminster-atom.arkivum.net')
ITEM = re.compile(r'^/(?:index\.php/)?((?:19|20)\d\d-\d+(?:-\d+)*)/?$')
BRAND = re.compile(r'fred\s+perry', re.I)


def slug_of(url):
    """Args: archived address. Returns: the catalogue number in it (2018-54), or None when it is not the page of one object."""
    m = ITEM.match(urllib.parse.urlsplit(url).path.split(';')[0])
    return m and m[1]


ACTIONS = re.compile(r'^(?:about|user|actor|function|repository|taxonomy|digitalobject|physicalobject|search|admin|settings|clipboard|login|api|privacy|donor|'
                     r'accession|deaccession|informationobject|term|jobs|plugins|css|js|images|uploads|downloads|home|favicon.ico|robots.txt|sitemap.xml|index.php)$', re.I)


def name_of(url):
    """Args: archived address. Returns: the catalogue number or the name in the address of a one-part page (2018-54, track-jacket-3); None for lists and actions."""
    path = urllib.parse.unquote(urllib.parse.urlsplit(url).path).split(';')[0].removeprefix('/index.php').strip('/')
    return path if path and '/' not in path and not ACTIONS.match(path) and not re.search(r'\.(?:css|js|png|jpe?g|gif|svg|ico|pdf|xml|woff2?)$', path, re.I) else None


def body_of(member):
    """Args: one gzip member of a WARC file. Returns: the page as the server sent it, without the archive and HTTP headers."""
    head, _, rest = gzip.decompress(member).partition(b'\r\n\r\n')
    http, _, body = rest.partition(b'\r\n\r\n')
    body = body.removesuffix(b'\r\n\r\n')
    if re.search(rb'content-encoding:\s*gzip', http, re.I) and body[:2] == b'\x1f\x8b':
        body = gzip.decompress(body)
    return body


def get(url, span=None, tries=6):
    """Args: address and byte range. Returns: bytes; b'' for 404; None when the server does not answer after waiting longer each time."""
    for n in range(tries):
        try:
            q = urllib.request.Request(url, headers={'User-Agent': 'catalogue-research/1.0', **({'Range': f'bytes={span[0]}-{span[0] + span[1] - 1}'} if span else {})})
            with urllib.request.urlopen(q, timeout=180) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return b''
            wait = 20 * 2 ** n
        except Exception as e:
            print('retry', url[:90], str(e)[:90], flush=True)
            wait = 15 * (n + 1)
        time.sleep(wait)
    return None


def main(out):
    """Args: output folder."""
    root = pathlib.Path(out)
    (root / 'members').mkdir(parents=True, exist_ok=True)
    crawls = [c['id'] for c in json.loads(get(INDEX + 'collinfo.json')) if re.match(r'CC-MAIN-20(19|2\d)-', c['id'])]
    seen, asked, failed, other = {}, 0, [], {}
    for crawl in crawls:
        for host in HOSTS:
            q = urllib.parse.urlencode([('url', host), ('matchType', 'host'), ('output', 'json'), ('filter', '=status:200'), ('fl', 'url,timestamp,filename,offset,length,digest')])
            raw = get(f'{INDEX}{crawl}-index?{q}')
            asked += 1
            time.sleep(1.5)
            if raw is None:
                failed.append([crawl, host])
                continue
            for r in map(json.loads, filter(None, raw.decode('utf-8', 'replace').splitlines())):
                slug = slug_of(r['url'])
                if slug and r['timestamp'] > seen.get(slug, {}).get('timestamp', ''):
                    seen[slug] = r
                elif not slug:
                    other[host] = other.get(host, 0) + 1
        print(crawl, len(seen), len(failed), flush=True)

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
                rows.append({'slug': slug, 'url': r['url'], 'timestamp': r['timestamp'], 'sha256': sha, 'warc': [r['filename'], int(r['offset']), int(r['length'])], 'digest': r['digest']})
    report = {'contract': 'RLF-KB-WMA/1.0', 'crawls': len(crawls), 'asked': asked, 'index_failed': failed, 'objects_archived': len(seen), 'other_pages': other,
              'objects_with_brand': len(rows), 'errors': errors, 'rows': rows}
    (root / 'report.json').write_text(json.dumps(report, indent=1) + '\n')
    print(json.dumps({k: v if isinstance(v, int) else len(v) for k, v in report.items() if k not in ('contract',)}))


if __name__ == '__main__':
    main(sys.argv[1])
