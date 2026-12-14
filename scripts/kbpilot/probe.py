"""KB pilot (lot 192): fetch the Common Crawl copies of official product pages already indexed by P-07 and keep only short
factual excerpts (<=200 chars) around construction / manufacturing keywords, with full provenance. Never contacts the brand
servers (Common Crawl public data only); the WARC record is checked against the SHA-1 digest Common Crawl publishes."""
import base64
import gzip
import hashlib
import html
import json
import random
import re
import sys
import time
import urllib.error
import urllib.request

UA = 'RLF-agent/1.0 (+Common Crawl record fetch; GET only)'
KW = re.compile(r'(?i)made in [A-Z][a-z]+|laurel|twin[ -]tipped|tipped|collar|cuff|placket|button|zip|piqu[eé]|cotton|wool|'
                r'polyester|nylon|merino|lambswool|slim fit|regular fit|relaxed fit|oversized|loose fit|embroider|label|hem|'
                r'rib(?:bed)?|knit|jersey|lining|pocket|factory|portugal|england|japan|china|leicester|style code|product code')


def fetch(r: dict, tries: int = 10) -> bytes:
    """Fetch one WARC record by byte range from data.commoncrawl.org, with the polite exponential back-off of the P-07
    runner (Common Crawl asks clients to slow down on 503 SlowDown)."""
    off, ln = int(r['offset']), int(r['length'])
    wait = 10.0
    for _ in range(tries):
        req = urllib.request.Request('https://data.commoncrawl.org/' + r['filename'],
                                     headers={'User-Agent': UA, 'Range': f'bytes={off}-{off + ln - 1}'})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504):
                raise
        except OSError:
            pass
        time.sleep(wait + random.random() * wait)
        wait = min(wait * 2, 300.0)
    raise OSError('gave up after back-off')


def payload(rec: bytes) -> bytes:
    """Return the HTTP payload (body) of a gzipped WARC response record."""
    raw = gzip.decompress(rec)
    _, _, rest = raw.partition(b'\r\n\r\n')          # WARC headers
    _, _, body = rest.partition(b'\r\n\r\n')         # HTTP headers
    return body


def text_blocks(body: bytes) -> list[str]:
    """Visible text split on block boundaries (li, p, div, br, headings)."""
    s = body.decode('utf-8', 'replace')
    s = re.sub(r'(?is)<(script|style|noscript)[^>]*>.*?</\1>', ' ', s)
    s = re.sub(r'(?i)<\s*(li|p|div|br|h[1-6]|dt|dd|tr|span)\b', '\n<', s)
    s = html.unescape(re.sub(r'<[^>]+>', ' ', s))
    return [re.sub(r'\s+', ' ', b).strip() for b in s.split('\n') if b.strip()]


def main(src: str, out: str) -> None:
    """Probe every record of src; write out/excerpts.json with provenance and excerpts."""
    res = []
    for r in json.load(open(src)):
        e = {k: r[k] for k in ('identity_style', 'crawl', 'url', 'filename', 'offset', 'length', 'digest')}
        try:
            rec = fetch(r)
            e['record_sha256'] = hashlib.sha256(rec).hexdigest()
            body = payload(rec)
            e['payload_sha1_b32'] = base64.b32encode(hashlib.sha1(body).digest()).decode()
            e['digest_ok'] = e['payload_sha1_b32'] == r['digest']
            seen, ex = set(), []
            for b in text_blocks(body):
                if len(b) <= 300 and KW.search(b) and b not in seen:
                    seen.add(b)
                    ex.append(b[:200])
            e['excerpts'] = ex[:80]
        except Exception as x:
            e['error'] = f'{type(x).__name__}: {x}'
        res.append(e)
        time.sleep(3)
    json.dump(res, open(f'{out}/excerpts.json', 'w'), ensure_ascii=False, indent=1)
    print(sum(1 for e in res if e.get('digest_ok')), 'digest ok of', len(res))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
