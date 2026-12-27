"""Same facts as fp_urls.py (shop URLs that name Fred Perry with an official style-colour code, with archive coordinates) for the crawls of 2008 to
2012, which have no columnar index: the public CDX server is asked shop by shop, one request at a time. Usage: fp_old.py CRAWL-ID HOSTS_JSON OUT_JSON"""
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from fp_urls import CODE, DENY, save

SERVER = 'https://index.commoncrawl.org/'
NAME = re.compile(r'fred[-_ +]?perry', re.I)


def ask(crawl, host):
    """Every good capture of the host that names the brand; [] when the crawl has none, None when the server does not answer."""
    query = urllib.parse.urlencode([('url', host), ('matchType', 'domain'), ('output', 'json'), ('filter', '=status:200'),
                                    ('filter', '~urlkey:.*fred.{0,3}perry.*'), ('fl', 'url,timestamp,filename,offset,length,digest')])
    for n in range(6):
        try:
            with urllib.request.urlopen(f'{SERVER}{crawl}-index?{query}', timeout=180) as r:
                return [json.loads(x) for x in r.read().decode('utf-8', 'replace').splitlines() if x.strip()]
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return []
            wait = 30 * 2 ** n
        except Exception as e:
            print('retry', host, str(e)[:100], flush=True)
            wait = 20 * (n + 1)
        time.sleep(wait)
    return None


def main(crawl, hosts, out):
    names = sorted({h[4:] if h.startswith('www.') else h for h in json.load(open(hosts)) if not re.search(DENY, h)})
    urls, failed, t0 = {}, [], time.time()
    for i, host in enumerate(names):
        rows = ask(crawl, host)
        if rows is None:
            failed.append(host)
            if len(failed) >= 15 and not urls:  # the server is not serving this crawl: stop, never hammer
                break
            continue
        for r in rows:
            u = urllib.parse.urlsplit(r['url'])
            if NAME.search(u.path) and re.search(CODE, u.path.lower()):
                t = r['timestamp']
                urls[(u.hostname, u.path[:400])] = [u.scheme, f'{t[:4]}-{t[4:6]}-{t[6:8]}T{t[8:10]}:{t[10:12]}:{t[12:14]}Z', r['filename'], int(r['offset']), int(r['length']), r['digest']]
        if i % 25 == 24:
            print(i + 1, len(names), len(urls), len(failed), round(time.time() - t0), flush=True)
            save(out, crawl, len(names), i + 1, failed, urls)
        time.sleep(1.5)
    save(out, crawl, len(names), len(names), failed, urls)
    print(json.dumps({'crawl': crawl, 'urls': len(urls), 'hosts': len({h for h, _ in urls}), 'failed': len(failed), 'seconds': round(time.time() - t0)}))


if __name__ == '__main__':
    main(*sys.argv[1:4])
