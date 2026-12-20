"""Diagnosis of the HTTP 429 a Shopify shop returns to the runner on product pages (lot 203).

Read only: robots fail-closed, one GET every 15 s, a few public URLs. Stores only status, size, SHA-256 and the response
headers that explain throttling (Retry-After, server, Shopify and CDN ids). No page body is published.
"""
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
import urllib.robotparser
from datetime import datetime, timezone

UA = 'RLF-CI'
KEEP = ('retry-after', 'server', 'x-shopify-stage', 'x-shopid', 'x-request-id', 'cf-ray', 'cf-cache-status', 'content-type', 'x-sorting-hat-shopid')


def main(base: str, paths: list[str], out: str) -> int:
    """GET base/robots.txt, then every path 15 s apart if robots allows it; write a JSON report to out."""
    rp = urllib.robotparser.RobotFileParser()
    with urllib.request.urlopen(urllib.request.Request(base + '/robots.txt', headers={'User-Agent': UA}), timeout=30) as r:
        rp.parse(r.read().decode('utf-8', 'replace').splitlines())
    rows = []
    for p in paths:
        url = base + p
        if not rp.can_fetch(UA, url):
            rows.append({'url': url, 'skipped': 'ROBOTS_DISALLOW'})
            continue
        time.sleep(15)
        req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'text/html'})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                st, h, body = r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            st, h, body = e.code, e.headers, e.read()
        rows.append({'url': url, 'status': st, 'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest(),
                     'headers': {k: v for k, v in h.items() if k.lower() in KEEP}, 'at': datetime.now(timezone.utc).isoformat(timespec='seconds')})
    json.dump(rows, open(out, 'w'), indent=1)
    print(json.dumps(rows, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1], sys.argv[3:], sys.argv[2]))
