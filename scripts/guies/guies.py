"""N-20 (canonical source F2): read the guide pages of seeds_v2.json and prefilter every shop they link to.

GET only, robots.txt fail-closed, one page per guide and one home page per shop, at least 5 s between requests to a host;
401/403/429 stops the host. Pages stay in the encrypted custody; only facts are written in plain.
"""
from __future__ import annotations

import concurrent.futures as cf
import hashlib
import io
import json
import re
import ssl
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from projects.rlf_suppliers_eu27.domain_guard import DomainGuard  # noqa: E402
from projects.rlf_suppliers_eu27.throttle import DomainThrottle  # noqa: E402
from tools import f2_directories as f2, prefilter as pf  # noqa: E402

UA = 'RLF-CI/1.0 (+https://github.com/FIGUEBARCELONA/ready-like-freddy-ci; N-20 read-only)'
BRAND = re.compile(rb'(?i)fred[\s\-_]*perry')
CTX = ssl.create_default_context()


def fetch(url: str) -> tuple[int, bytes]:
    """Args: URL. Returns: (HTTP status, at most 3 MB of body); network errors are raised as OSError."""
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'text/html,*/*;q=0.5', 'Accept-Language': 'en,*;q=0.5'})
    try:
        with urllib.request.urlopen(req, timeout=30, context=CTX) as r:
            return r.status, r.read(f2.MAX_BYTES)
    except urllib.error.HTTPError as e:
        return e.code, b''
    except (OSError, ValueError):
        raise
    except Exception as e:  # http.client errors
        raise OSError(type(e).__name__) from e


def now() -> str:
    """Returns: current UTC time, ISO 8601."""
    return time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime())


def shop(host: str, terms: list[tuple[str, str]]) -> tuple[dict, bytes]:
    """Args: host and dictionary terms. Returns: (prefilter result with the brand flag, home page bytes)."""
    body = [b'']

    def get(url: str) -> tuple[int, bytes]:
        """Args: URL. Returns: what `fetch` returns; keeps the home page."""
        if not url.endswith('/robots.txt'):
            time.sleep(5)
        s, b = fetch(url)
        if s == 200 and not url.endswith('/robots.txt'):
            body[0] = b
        return s, b
    d = pf.prefilter_host(host, get, HERE, terms=terms)['data']
    d['fred_perry_home'] = len(BRAND.findall(body[0]))
    d['home_sha256'] = hashlib.sha256(body[0]).hexdigest() if body[0] else None
    return d, body[0]


def main(out: Path) -> int:
    """Args: output folder. Returns: 0 with the guides, the candidates and the prefilter written."""
    seeds = json.loads((HERE / 'seeds_v2.json').read_text(encoding='utf-8'))
    t0 = now()
    with tempfile.TemporaryDirectory() as tmp:
        guard = DomainGuard(Path(tmp) / 'g.sqlite')
        res = f2.collect(seeds['seeds'], fetch, throttle=DomainThrottle(), guard=guard)
    man = f2.write_outputs(out / 'f2', res, {'task': 'N-20', 'seeds_file': 'seeds_v2.json', 'seeds_version': seeds['version'], 'user_agent': UA,
                                             'started_at': t0, 'finished_at': now()})
    print(json.dumps({'guides': len(man['requests']), 'pages': man['pages'], 'candidates': man['candidates']}))
    terms = pf._terms(HERE)
    rows, homes = [], {}
    with cf.ThreadPoolExecutor(24) as ex:
        for d, b in ex.map(lambda c: shop(c['host'], terms), res['candidates']):
            rows.append(d)
            if b:
                homes[d['home_sha256']] = b
    (out / 'prefilter.json').write_text(json.dumps({'contract': pf.CONTRACT, 'started_at': t0, 'finished_at': now(), 'hosts': rows}, ensure_ascii=False, indent=1))
    with tarfile.open(out / 'homes.tar', 'w') as t:
        for sha in sorted(homes):
            i = tarfile.TarInfo(sha)
            i.size = len(homes[sha])
            t.addfile(i, io.BytesIO(homes[sha]))
    facts = [{'host': d['host'], 'verdict': d['verdict'], 'missing': d.get('missing'), 'reason': d.get('reason'), 'fred_perry_home': d['fred_perry_home'],
              'home_sha256': d['home_sha256']} for d in rows]
    (out / 'fets.json').write_text(json.dumps({'requests': res['requests'], 'candidates': res['candidates'], 'hosts': facts}, ensure_ascii=False, indent=0))
    n: dict[str, int] = {}
    for d in rows:
        n[d['verdict']] = n.get(d['verdict'], 0) + 1
    print(json.dumps({'verdicts': n, 'fred_perry_home': sum(1 for d in rows if d['fred_perry_home'])}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main(Path(sys.argv[1])))
