"""Read the public information pages (shipping, FAQ, terms, privacy, contact) linked from the home page of each shop.

GET only, robots fail-closed, one request every 8 s per shop, 401/403/429 stops the shop. Usage: info.py HOSTS_JSON OUT."""
import concurrent.futures as cf
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import datetime, timezone

UA = 'RLF-agent/1.0 (+public information pages; GET only)'
GAP_S, MAX_PAGES = 8.0, 16
WANT = re.compile(r'env[ií]o|entrega|shipping|deliver|versand|liefer|spedizion|consegn|livraison|expedition|wysylk|dostaw|doprav|dodac|faq|pregunt|frage|domande|ayuda|help|hilfe|'
                  r'condicion|terms|agb|condizioni|privac|datenschutz|contact|kontakt|about|sobre|nosotros|garant|devoluc|return|resi|widerruf|avisame|compra', re.I)
NEVER = re.compile(r'cart|carrito|checkout|account|cuenta|login|wishlist|/product|/producto|/collections/|\.(?:jpg|png|webp|pdf)|mailto:|tel:|add-to', re.I)


def read(url: str) -> tuple[int, bytes, str]:
    """Return status, body and final url of a GET request."""
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'text/html,*/*;q=0.8', 'Accept-Language': 'es,de;q=0.9,en;q=0.8'})
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            return r.status, r.read(5_000_000), r.geturl()
    except urllib.error.HTTPError as e:
        return e.code, b'', url
    except Exception as e:
        return 0, repr(e).encode(), url


def shop(host: str, out: str) -> list[dict]:
    """Read one shop and store every page with its SHA-256."""
    base, rows = f'https://{host}', []
    st, body, _ = read(base + '/robots.txt')
    rp = urllib.robotparser.RobotFileParser()
    if st == 200:
        rp.parse(body.decode('utf-8', 'replace').splitlines())
    elif st in (404, 410):
        rp.parse([])
    else:
        return [{'host': host, 'url': base + '/robots.txt', 'status': st, 'stop': 'ROBOTS_UNREADABLE'}]
    todo, seen = [base + '/'], set()
    while todo and len(rows) < MAX_PAGES:
        url = todo.pop(0)
        key = url.split('#')[0].rstrip('/')
        if key in seen:
            continue
        seen.add(key)
        if not rp.can_fetch(UA, url):
            rows.append({'host': host, 'url': url, 'stop': 'ROBOTS_DISALLOW'})
            continue
        time.sleep(GAP_S)
        st, body, final = read(url)
        row = {'host': host, 'url': url, 'final_url': final, 'status': st, 'at_utc': datetime.now(timezone.utc).isoformat(timespec='seconds')}
        rows.append(row)
        if st in (401, 403, 429):
            row['stop'] = 'DOMAIN_STOPPED'
            break
        if st != 200:
            continue
        row['sha256'] = hashlib.sha256(body).hexdigest()
        open(f"{out}/{row['sha256']}.html", 'wb').write(body)
        if urllib.parse.urlsplit(final).netloc.removeprefix('www.') != host.removeprefix('www.'):
            continue
        text = body.decode('utf-8', 'replace')
        if len(rows) == 1:
            for href, label in re.findall(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', text, re.S | re.I):
                u = urllib.parse.urljoin(final, href.replace('&amp;', '&'))
                same = urllib.parse.urlsplit(u).netloc.removeprefix('www.') == host.removeprefix('www.')
                if same and WANT.search(u + ' ' + re.sub('<[^>]+>', ' ', label)) and not NEVER.search(u):
                    todo.append(u)
    return rows


def main(src: str, out: str) -> None:
    """Read every shop, several at a time (one request at a time per shop)."""
    with cf.ThreadPoolExecutor(12) as ex:
        rows = [r for part in ex.map(lambda h: shop(h, out), json.load(open(src))) for r in part]
    json.dump(rows, open(f'{out}/manifest.json', 'w'), indent=1, ensure_ascii=False)
    print(json.dumps({'pages': sum('sha256' in r for r in rows), 'stops': [(r['url'], r['stop']) for r in rows if 'stop' in r]}, indent=1))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
