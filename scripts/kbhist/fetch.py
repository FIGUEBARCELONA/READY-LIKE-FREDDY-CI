"""Raw archive members of the brand's public 2008-2018 catalogue pages, from Common Crawl only (never the brand's servers).
Every member keeps its Common Crawl provenance (file, offset, length, payload digest). Output goes to encrypted custody.
Usage: fetch.py PAGES_JSON OUT_DIR"""
import base64, concurrent.futures as cf, gzip, hashlib, json, pathlib, random, sys, time, urllib.error, urllib.request

UA = 'rlf-ci/1.0 (Common Crawl public data, read-only)'


def get(url, rng, tries=9):
    wait = 10.0
    for _ in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA, 'Range': rng}), timeout=120) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code not in (403, 429, 500, 502, 503, 504):
                raise
        except OSError:
            pass
        time.sleep(wait + random.random() * wait)  # Common Crawl asks clients to slow down
        wait = min(wait * 2, 300.0)
    raise OSError('gave up')


def one(x):
    off, ln = int(x['offset']), int(x['length'])
    try:
        m = get('https://data.commoncrawl.org/' + x['filename'], f'bytes={off}-{off + ln - 1}')
        raw = gzip.decompress(m)
        head, _, rest = raw.partition(b'\n' if x['filename'].endswith('.arc.gz') else b'\r\n\r\n')  # ARC: one header line; WARC: a header block
        body = rest.partition(b'\r\n\r\n')[2]
        tail = b'' if x['filename'].endswith('.arc.gz') else b'\r\n\r\n'
        body = body[:-len(tail)] if tail and body.endswith(tail) else body
        cand = {base64.b32encode(hashlib.sha1(b).digest()).decode() for b in (body, body.rstrip(b'\n'), body[:-1])}
        return {**x, 'status': 'OK', 'member_sha256': hashlib.sha256(m).hexdigest(), 'digest_ok': x['digest'] in cand}, m
    except Exception as e:
        return {**x, 'status': type(e).__name__}, None


def main(src, out):
    pages, out = json.load(open(src)), pathlib.Path(out)
    (out / 'members').mkdir(parents=True, exist_ok=True)
    rows = []
    with cf.ThreadPoolExecutor(2) as ex:
        for r, m in ex.map(one, pages):
            if m is not None:
                (out / 'members' / (r['member_sha256'] + '.gz')).write_bytes(m)
            rows.append(r)
            if len(rows) % 200 == 0:
                print(len(rows), sum(r['status'] == 'OK' for r in rows), sum(bool(r.get('digest_ok')) for r in rows), flush=True)
    (out / 'index.json').write_text(json.dumps(rows, indent=0))
    print(json.dumps({'pages': len(rows), 'ok': sum(r['status'] == 'OK' for r in rows), 'digest_ok': sum(bool(r.get('digest_ok')) for r in rows)}))


if __name__ == '__main__':
    main(*sys.argv[1:3])
