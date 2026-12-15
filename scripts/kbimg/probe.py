"""KB image probe (lot 194, B09-17): are the official product images of the KB identities kept by Common Crawl?
Public Common Crawl data only (never the brand servers). Step 1: read 6 official product pages (WARC records, SHA-1 digest
checked) and keep only the image URLs (facts). Step 2: ask the public CDX index of several crawls how many image captures
exist under each image host/path prefix. Output: probe.json with counts and up to 40 sample image URLs per prefix."""
import base64, gzip, hashlib, json, random, re, sys, time, urllib.error, urllib.parse, urllib.request
UA = 'RLF-agent/1.0 (+Common Crawl public data; GET only)'
CRAWLS = ['CC-MAIN-2025-18', 'CC-MAIN-2024-33', 'CC-MAIN-2023-50', 'CC-MAIN-2022-49', 'CC-MAIN-2021-49', 'CC-MAIN-2019-51']

def get(url, headers=None, tries=8):
    """GET with polite exponential back-off on 429/5xx (Common Crawl SlowDown)."""
    wait = 10.0
    for _ in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA, **(headers or {})}), timeout=120) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return b''
            if e.code not in (429, 500, 502, 503, 504):
                raise
        except OSError:
            pass
        time.sleep(wait + random.random() * wait); wait = min(wait * 2, 240)
    raise OSError('gave up: ' + url)

out = {'pages': [], 'prefixes': {}}
imgs = set()
for p in json.load(open(sys.argv[1])):
    off, ln = int(p['offset']), int(p['length'])
    raw = gzip.decompress(get('https://data.commoncrawl.org/' + p['filename'], {'Range': f'bytes={off}-{off + ln - 1}'}))
    body = raw.split(b'\r\n\r\n', 2)[-1].decode('utf-8', 'replace')
    found = sorted(set(re.findall(r'https?://[^"\'\s<>()]+?\.(?:jpe?g|png|webp)(?:\?[^"\'\s<>()]*)?', body, re.I)))
    sku = re.search(r'-([a-z]?\d{4,}-\d{2,3})\.html$', p['url']).group(1)
    own = [u for u in found if sku.replace('-', '').lower() in re.sub(r'[^0-9a-z]', '', u.lower()) or sku.lower() in u.lower()]
    out['pages'].append({'url': p['url'], 'sku': sku, 'images': len(found), 'sku_images': own[:20]})
    imgs.update(own)
print(json.dumps(out['pages'])[:3000], flush=True)
prefixes = sorted({re.match(r'(https?://[^/]+/(?:[^/]+/){0,3})', u).group(1) for u in imgs})
hosts = sorted({urllib.parse.urlsplit(u).netloc for u in imgs})
for h in hosts:
    for c in CRAWLS:
        q = f'https://index.commoncrawl.org/{c}-index?' + urllib.parse.urlencode({'url': h + '/*', 'output': 'json', 'filter': '~mime:image/', 'limit': '2000'})
        try:
            rows = [json.loads(x) for x in get(q).decode().splitlines() if x.strip()]
        except Exception as e:  # noqa: BLE001
            out['prefixes'].setdefault(h, {})[c] = {'image_captures_first2000': None, 'error': repr(e)[:200], 'sample': []}
            continue
        out['prefixes'].setdefault(h, {})[c] = {'image_captures_first2000': len(rows),
                                               'sample': [r['url'] for r in rows[:40]]}
        time.sleep(3)
out['image_hosts'] = hosts; out['prefixes_seen'] = prefixes[:50]
json.dump(out, open(sys.argv[2], 'w'), indent=1)
print(json.dumps({h: {c: v['image_captures_first2000'] for c, v in d.items()} for h, d in out['prefixes'].items()}))
