"""List the public Common Crawl captures of the brand's product photographs (official file names carry style, colour and view).
Only the Common Crawl index is asked, one request at a time; the brand's site and its CDN are never contacted. Facts only:
URL, date and archive coordinates. Usage: cc_images.py OUT_JSON"""
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

UA = 'rlf-ci/1.0 (Common Crawl public index, read-only)'
SITES = ('www.fredperry.com/media/*', 'd30l99xc13l2t1.cloudfront.net/*', 'd1hfpno9kp1rjn.cloudfront.net/*')
KEEP = ('url', 'timestamp', 'status', 'mime', 'mime-detected', 'digest', 'length', 'offset', 'filename')


def get(url):
    """Returns: body, or None when the index says there is no capture. Backs off on throttling; raises after eight tries."""
    for n in range(8):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA}), timeout=120) as r:
                return r.read().decode('utf-8')
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            why = str(e.code)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            why = str(e)[:120]
        wait = min(300, 15 * 2 ** n)
        print('retry', n, why, 'wait', wait, flush=True)
        time.sleep(wait)
    raise RuntimeError(f'INDEX_UNAVAILABLE:{url}')


def main(out):
    rows, failed, per = [], [], {}
    crawls = [c['id'] for c in json.loads(get('https://index.commoncrawl.org/collinfo.json'))]
    for crawl in crawls:
        for site in SITES:
            query = urllib.parse.urlencode({'url': site, 'output': 'json', 'filter': '~mime:image/.*'})
            try:
                body = get(f'https://index.commoncrawl.org/{crawl}-index?{query}')
            except RuntimeError as e:
                failed.append(str(e))
                body = None
            found = [json.loads(line) for line in (body or '').splitlines() if line.startswith('{')]
            found = [{'crawl': crawl, **{k: f.get(k) for k in KEEP}} for f in found if f.get('url')]
            rows += found
            per[f'{crawl} {site}'] = len(found)
            time.sleep(2)
        print(crawl, len(rows), flush=True)
        with open(out, 'w') as fh:
            json.dump({'contract': 'RLF-CC-IMAGES/1.0', 'crawls': len(crawls), 'per_query': per, 'failed': failed, 'rows': rows}, fh)


if __name__ == '__main__':
    main(sys.argv[1])
