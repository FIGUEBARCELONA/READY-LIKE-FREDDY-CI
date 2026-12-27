"""Every archived page of the official country sites of the brand other than its main site, from the public index of the web archive.

The main site itself links these domains as its own (country selector and footer), so they are official too. Facts only: address, date and
archive coordinates of the newest good capture of each address, and the first and last date it was seen.
Usage: index.py CRAWL_GROUP GROUPS OUT_JSON (crawls are dealt in turns to the groups)."""
import json
import sys
import time
import urllib.parse

from arxiu import INDEX, get

DOMAINS = ('fredperry.jp', 'fredperry.us', 'fredperry.eu', 'fredperrysubculture.com', 'fredperry.co.jp', 'fred-perry.jp', 'fredperry.com.au', 'fredperry.co.uk', 'fredperry.com')
MAIN = '!~url:https?://(www[.])?fredperry[.]com(:[0-9]+)?/.*'  # the main site was read before: of its domain only the other hosts are asked for (australia., help., ...)


def key_of(url):
    """Args: archived address. Returns: host without www plus path and the query when it names a product; the same page asked in two ways is one key."""
    p = urllib.parse.urlsplit(url)
    host = (p.hostname or '').removeprefix('www.')
    q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query) if not k.lower().startswith(('utm_', 'gclid', 'fbclid', 'yclid', '_ga', 'cid'))]
    return host + (p.path.rstrip('/') or '/') + ('?' + urllib.parse.urlencode(q) if q else '')


def keep(seen, crawl, rows):
    """Args: pages by key, crawl name and index rows. Adds each row: the newest capture gives the coordinates; first, last and times seen grow."""
    for r in rows:
        k, t = key_of(r['url']), r['timestamp']
        old = seen.get(k)
        if old is None or t > old['timestamp']:
            seen[k] = {'url': r['url'], 'timestamp': t, 'crawl': crawl, 'file': r['filename'], 'offset': int(r['offset']), 'length': int(r['length']), 'digest': r['digest'],
                       'first': min(t, old['first']) if old else t, 'times': (old['times'] if old else 0) + 1}
        else:
            old['first'], old['times'] = min(t, old['first']), old['times'] + 1


def main(group, groups, out):
    """Args: number of this group, how many groups and output file."""
    crawls = [c['id'] for c in json.loads(get(INDEX + 'collinfo.json'))][int(group)::int(groups)]
    seen, failed, counts = {}, [], {}
    for crawl in crawls:
        for d in DOMAINS:
            q = urllib.parse.urlencode([('url', d), ('matchType', 'domain'), ('output', 'json'), ('filter', '=status:200'), *([('filter', MAIN)] if d == 'fredperry.com' else []),
                                        ('fl', 'url,timestamp,filename,offset,length,digest')])
            raw = get(f'{INDEX}{crawl}-index?{q}')
            time.sleep(1.5)
            if raw is None:
                failed.append([crawl, d])
                continue
            rows = [json.loads(x) for x in raw.decode('utf-8', 'replace').splitlines() if x.strip()]
            keep(seen, crawl, rows)
            counts[d] = counts.get(d, 0) + len(rows)
        print(crawl, len(seen), counts, len(failed), flush=True)
        json.dump({'contract': 'RLF-KB-OFICIALS/1.0', 'crawls': crawls, 'failed': failed, 'captures': counts, 'pages': seen}, open(out, 'w'))


if __name__ == '__main__':
    main(*sys.argv[1:4])
