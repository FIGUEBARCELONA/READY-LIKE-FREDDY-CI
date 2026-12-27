"""Reads from the web archive the product and listing pages found by index.py. Usage: fetch.py PART PARTS OUT_DIR INDEX_JSON...

Each address is read once (its newest capture). Product pages go first; pages of help, basket, account or search are left out."""
import gzip
import hashlib
import json
import pathlib
import re
import sys
from concurrent.futures import ThreadPoolExecutor

from arxiu import DATA, body_of, get

OUT = re.compile(r'(cart|basket|checkout|login|account|member|mypage|help|guide|contact|privacy|company|recruit|wishlist|favorite|\.(js|css|png|jpe?g|gif|svg|xml|txt|ico|woff2?)$)', re.I)
PRODUCT = re.compile(r'/shop/g/g[^/]+|/g/g[^/]+|/products?/|/item|goods|-[a-z]{1,3}\d{2,5}', re.I)
MAX_PAGES = 9000  # per part: keeps the run inside its time limit


def order(pages):
    """Args: pages by key. Returns: the ones worth reading, products first."""
    left = [(k, p) for k, p in pages.items() if not OUT.search(k)]
    return sorted(left, key=lambda x: (not PRODUCT.search(x[0]), x[0]))


def merge(files):
    """Args: index files of every group. Returns: one page per address, with its newest capture and its whole span."""
    pages = {}
    for f in files:
        for k, p in json.load(open(f))['pages'].items():
            old = pages.get(k)
            if old:
                new, other = (p, old) if p['timestamp'] > old['timestamp'] else (old, p)
                p = {**new, 'first': min(new['first'], other['first']), 'times': new['times'] + other['times']}
            pages[k] = p
    return pages


def main(part, parts, out, *files):
    """Args: number of this part, how many parts, output folder and index files."""
    root = pathlib.Path(out)
    (root / 'members').mkdir(parents=True, exist_ok=True)
    todo = order(merge(files))[int(part)::int(parts)][:MAX_PAGES]

    def one(item):
        k, p = item
        raw = get(DATA + p['file'], (p['offset'], p['length']))
        try:
            body = body_of(raw) if raw else b''
        except Exception as e:
            return {**p, 'key': k, 'status': str(e)[:80]}
        if not body:
            return {**p, 'key': k, 'status': 'NO_ANSWER'}
        sha = hashlib.sha256(body).hexdigest()
        (root / 'members' / f'{sha}.gz').write_bytes(gzip.compress(body, 6, mtime=0))
        return {**p, 'key': k, 'status': 'OK', 'sha256': sha, 'bytes': len(body)}

    rows = []
    with ThreadPoolExecutor(4) as pool:
        for i, r in enumerate(pool.map(one, todo)):
            rows.append(r)
            if i % 250 == 249:
                print(i + 1, len(todo), sum(x['status'] == 'OK' for x in rows), flush=True)
                (root / 'index.json').write_text(json.dumps(rows))
    (root / 'index.json').write_text(json.dumps(rows))
    print(json.dumps({'pages': len(rows), 'ok': sum(x['status'] == 'OK' for x in rows), 'products': sum(bool(PRODUCT.search(x['key'])) for x in rows)}))


if __name__ == '__main__':
    main(*sys.argv[1:])
