"""P-07 (RLF, lot 148): official Fred Perry product pages from Common Crawl public copies (CDX index + WARC records).

Never contacts fredperry.com: only data.commoncrawl.org (cluster.idx, byte ranges of the CDX shards and of the WARC files). Uses an identical copy of the RLF tree code (scripts/p07/rlfmini, SHA-256 checked). Usage: <CRAWL> out_data
Output: cdx_<CRAWL>.jsonl.gz (candidate records), products_<CRAWL>.csv.gz (parsed facts + provenance),
records_<CRAWL>.tar (raw gzip WARC members of product pages), manifest_<CRAWL>.json.
"""
from __future__ import annotations

import base64, concurrent.futures as cf, csv, gzip, hashlib, http.client, io, json, random, sys, tarfile, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
MINI = HERE / 'rlfmini'
sys.path.insert(0, str(MINI))
from tools import kb_cc_harvest as kh  # noqa: E402

UA = 'rlf-ci/1.0 (+https://github.com/FIGUEBARCELONA/ready-like-freddy-ci; P-07 Common Crawl public data, read-only)'
CRAWL = sys.argv[1]
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else 'out_data')
LOG: list[dict] = []


def get(url: str, headers: dict | None = None, tries: int = 10) -> bytes:
    """GET with polite exponential back-off (Common Crawl asks clients to slow down on 503 SlowDown)."""
    wait = 10.0
    for i in range(tries):
        req = urllib.request.Request(url, headers={'User-Agent': UA, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            LOG.append({'url': url[:200], 'status': e.code, 'try': i})
            if e.code == 404:
                return b''
            if e.code not in (429, 500, 502, 503, 504):
                raise
        except (OSError, http.client.HTTPException) as e:
            LOG.append({'url': url[:200], 'error': type(e).__name__, 'try': i})
        time.sleep(wait + random.random() * wait)
        wait = min(wait * 2, 300.0)
    raise OSError('gave up ' + url[:120])


SURT_PREFIX = 'com,fredperry)/'


def cdx() -> list[dict]:
    """Reads the public CDX shards on data.commoncrawl.org directly (cluster.idx + byte ranges of cdx-NNNNN.gz),
    avoiding the rate-limited index server. Keeps status-200 HTML captures of www.fredperry.com."""
    base = f'https://data.commoncrawl.org/cc-index/collections/{CRAWL}/indexes/'
    req = urllib.request.Request(base + 'cluster.idx', headers={'User-Agent': UA})
    blocks, prev = [], None
    with urllib.request.urlopen(req, timeout=120) as r:
        for raw in r:
            line = raw.decode('utf-8', 'replace').rstrip('\n')
            key = line.split(' ', 1)[0]
            parts = line.split('\t')
            if key >= SURT_PREFIX and prev is not None and not blocks:
                blocks.append(prev)  # the block before the first match may contain matches
            if key.startswith(SURT_PREFIX):
                blocks.append(parts)
            elif blocks and key > SURT_PREFIX:
                blocks.append(parts)  # one block after the last match
                break
            prev = parts
    recs = []
    for b in blocks:
        fname, off, ln = b[1], int(b[2]), int(b[3])
        data = gzip.decompress(get(base + fname, {'Range': f'bytes={off}-{off + ln - 1}'}))
        for line in data.decode('utf-8', 'replace').splitlines():
            surt, _, rest = line.partition(' ')
            if not surt.startswith(SURT_PREFIX):
                continue
            try:
                r = json.loads(rest.split(' ', 1)[1])
            except (IndexError, json.JSONDecodeError):
                continue
            if str(r.get('status')) == '200' and 'html' in str(r.get('mime', '')) + str(r.get('mime-detected', '')) \
                    and urllib.parse.urlsplit(r.get('url', '')).hostname == 'www.fredperry.com':
                r['timestamp'] = rest.split(' ', 1)[0]
                recs.append(r)
    LOG.append({'cluster_blocks': len(blocks)})
    return recs


def payload(member: bytes) -> bytes:
    raw = gzip.decompress(member)
    _, _, rest = raw.partition(b'\r\n\r\n')        # WARC headers
    _, _, body = rest.partition(b'\r\n\r\n')       # HTTP headers
    return body


def fetch(rec: dict) -> tuple[dict, bytes | None, bytes | None]:
    off, ln = int(rec['offset']), int(rec['length'])
    try:
        member = get('https://data.commoncrawl.org/' + rec['filename'], {'Range': f'bytes={off}-{off + ln - 1}'})
        body = payload(member)
    except (OSError, EOFError, ValueError, http.client.HTTPException) as e:
        return {**rec, 'fetch_error': type(e).__name__}, None, None
    d = base64.b32encode(hashlib.sha1(body).digest()).decode()
    return {**rec, 'payload_sha1_b32': d, 'digest_ok': d == rec.get('digest')}, member, body


def main() -> int:
    expected = {l.split(None, 1)[1].strip(): l.split()[0] for l in (HERE / 'rlfmini_sha256.txt').read_text().splitlines()}
    actual = {f'./{p.relative_to(MINI).as_posix()}': hashlib.sha256(p.read_bytes()).hexdigest()
              for p in sorted(MINI.rglob('*')) if p.is_file() and '__pycache__' not in p.parts}
    assert actual == expected, 'rlfmini mismatch'
    started = datetime.now(timezone.utc).isoformat(timespec='seconds')
    OUT.mkdir(parents=True, exist_ok=True)
    recs = cdx()
    latest: dict[str, dict] = {}
    for r in recs:
        if kh.candidate_url(r['url']) and (r['url'] not in latest or r['timestamp'] > latest[r['url']]['timestamp']):
            latest[r['url']] = r
    cands = sorted(latest.values(), key=lambda r: r['url'])[:kh.MAX_FETCH_PER_CRAWL]
    rows, members = [], {}
    with cf.ThreadPoolExecutor(max_workers=2) as ex:
        for meta, member, body in ex.map(fetch, cands):
            if body is None:
                rows.append({'crawl': CRAWL, **{k: meta.get(k, '') for k in ('url', 'timestamp', 'filename', 'offset', 'length', 'digest')},
                             'fetch': meta.get('fetch_error', ''), 'digest_ok': '', 'product': 0})
                continue
            prod = kh.parse_product(body, meta['url'])
            row = {'crawl': CRAWL, **{k: meta.get(k, '') for k in ('url', 'timestamp', 'filename', 'offset', 'length', 'digest')},
                   'fetch': 'OK', 'digest_ok': int(bool(meta['digest_ok'])), 'product': int(prod is not None)}
            if prod:
                row.update({k: v for k, v in prod.items() if k != 'url'})
                members[f"{meta['filename'].replace('/', '_')}@{meta['offset']}"] = member
            rows.append(row)
    fields = ['crawl', 'url', 'timestamp', 'filename', 'offset', 'length', 'digest', 'fetch', 'digest_ok', 'product', 'name', 'sku',
              'style_code', 'colour_code', 'colour', 'material', 'category', 'brand', 'gtin', 'price', 'currency', 'image_urls', 'jsonld']
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, lineterminator='\n', extrasaction='ignore')
    w.writeheader()
    w.writerows(rows)
    with (OUT / f'products_{CRAWL}.csv.gz').open('wb') as fh, gzip.GzipFile(filename='', mode='wb', fileobj=fh, mtime=0) as gz:
        gz.write(buf.getvalue().encode('utf-8'))
    with (OUT / f'cdx_{CRAWL}.jsonl.gz').open('wb') as fh, gzip.GzipFile(filename='', mode='wb', fileobj=fh, mtime=0) as gz:
        gz.write(''.join(json.dumps(r, sort_keys=True) + '\n' for r in recs).encode('utf-8'))
    with tarfile.open(OUT / f'records_{CRAWL}.tar', 'w', format=tarfile.PAX_FORMAT) as t:
        for k in sorted(members):
            info = tarfile.TarInfo(f'records/{k}.warc.gz')
            info.size, info.mtime, info.mode = len(members[k]), 0, 0o644
            t.addfile(info, io.BytesIO(members[k]))
    man = {'task': 'P-07', 'crawl': CRAWL, 'user_agent': UA, 'started_at': started, 'finished_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
           'cdx_records': len(recs), 'candidates': len(latest), 'fetched': len(cands), 'products': sum(r['product'] for r in rows),
           'digest_ok': sum(1 for r in rows if r.get('digest_ok') == 1), 'log': LOG[-200:], 'rlfmini_sha256': actual,
           'files': {n: hashlib.sha256((OUT / n).read_bytes()).hexdigest() for n in (f'products_{CRAWL}.csv.gz', f'cdx_{CRAWL}.jsonl.gz', f'records_{CRAWL}.tar')}}
    (OUT / f'manifest_{CRAWL}.json').write_text(json.dumps(man, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    print({k: man[k] for k in ('crawl', 'cdx_records', 'candidates', 'fetched', 'products', 'digest_ok')})
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
