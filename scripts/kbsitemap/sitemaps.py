"""Product URLs of Fred Perry items listed in the public sitemaps of shops that already gave photos (lot 210, D-210-02).
Only sitemaps are read: the ones robots.txt announces, or /sitemap.xml. robots.txt is honoured fail-closed, 401/403/429 parks the host.
Usage: sitemaps.py hosts.json part out_dir. out_dir/urls.json holds URLs and per-host counts, no page content."""
import gzip
import html
import json
import re
import sys
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'kbfotos'))
from collect import Client, Parked  # noqa: E402

CODE = re.compile(r'(?<![a-z0-9])[a-z]{1,3}\d{2,5}[-_/ ]?[0-9a-z]{3}(?![a-z0-9])')
BRAND = re.compile(r'fred[-_+ ]?perry')
LOC = re.compile(r'<loc>\s*(?:<!\[CDATA\[)?\s*(.*?)\s*(?:\]\]>)?\s*</loc>', re.S | re.I)
MAX_FILES, GAP = 80, 3.0


def announced(client, host):
    """Sitemap URLs of robots.txt on the same registrable site, or the default location."""
    try:
        text = client.raw(f'https://{host}/robots.txt', GAP)[1].decode('utf-8', 'replace')
    except (urllib.error.HTTPError, OSError, ValueError):
        text = ''
    found = [u.strip() for u in re.findall(r'(?im)^\s*sitemap:\s*(\S+)', text)]
    return found or [f'https://{host}/sitemap.xml']


def order(url):
    """Product sitemaps first; posts, categories, images and pages last."""
    u = url.lower()
    return (0 if re.search(r'prod|artikel|item', u) else 2 if re.search(r'post|blog|categor|page|collection|author|tag|image', u) else 1, u)


def one(host):
    client, out, seen, errors = Client(), set(), set(), []
    try:
        queue = announced(client, host)
    except Parked as e:
        return {'host': host, 'status': str(e), 'files': 0, 'urls': []}
    total = 0
    while queue and len(seen) < MAX_FILES:
        queue.sort(key=order)
        u = queue.pop(0)
        if u in seen or not u.startswith('http'):
            continue
        seen.add(u)
        try:
            body = client.get(u, GAP)[1]
            body = gzip.decompress(body) if body[:2] == b'\x1f\x8b' else body
        except Parked as e:
            errors.append(str(e))
            if str(e) != 'ROBOTS':
                break
            continue
        except (urllib.error.HTTPError, OSError, ValueError, EOFError) as e:
            errors.append(f'{type(e).__name__}:{getattr(e, "code", "")}')
            continue
        text = body.decode('utf-8', 'replace')
        locs = [html.unescape(x) for x in LOC.findall(text)]
        if '<sitemapindex' in text[:2000].lower():
            queue += locs
            continue
        total += len(locs)
        for x in locs:
            path = urllib.parse.unquote(urllib.parse.urlsplit(x).path).lower()
            if BRAND.search(path) and not re.search(r'\.(jpe?g|png|webp)$', path):
                out.add(x)
    return {'host': host, 'status': 'OK' if out else 'NO_URLS', 'files': len(seen), 'listed': total, 'pending_files': len(queue),
            'errors': sorted(set(errors)), 'with_code': sum(bool(CODE.search(x.lower())) for x in out), 'urls': sorted(out)}


if __name__ == '__main__':
    hosts, part, dest = json.load(open(sys.argv[1]))[int(sys.argv[2])], sys.argv[2], Path(sys.argv[3])
    dest.mkdir(exist_ok=True)
    with ThreadPoolExecutor(8) as ex:
        rows = list(ex.map(one, hosts))
    (dest / f'urls_{part}.json').write_text(json.dumps({'contract': 'RLF-KB-SITEMAP/1.0', 'hosts': rows}, ensure_ascii=False, indent=0))
    for r in rows:
        print({k: v for k, v in r.items() if k != 'urls'}, len(r['urls']))
