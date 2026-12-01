"""N-21 (RLF, lot 139): F3 open registers on the CI runner (read-only).

Uses an identical copy of the RLF tree code (scripts/n21/rlfmini, SHA-256 in rlfmini_sha256.txt, checked before running):
robots.txt fail-closed on every host of every redirect hop (robots.py), 5 s per host or the robots Crawl-delay if longer
(throttle.py), 401/403/429 stops the host. CZ (ČSÚ RES) and EE (RIK) files are downloaded once and filtered with
tools/f3_registers.py; FR (Sirene) and IE (CRO) are only checked for access (no reader until access is permitted).
Output: out_data/ (records_<CC>.csv.gz, manifest.json) and raw_data/ (the source files and raw_manifest.json).
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
MINI = HERE / 'rlfmini'
sys.path.insert(0, str(MINI))
from projects.rlf_suppliers_eu27.robots import check_allowed  # noqa: E402
from projects.rlf_suppliers_eu27.throttle import DomainThrottle  # noqa: E402
from tools import f3_registers as f3  # noqa: E402

UA = 'RLF-CI/1.0 (+https://github.com/FIGUEBARCELONA/ready-like-freddy-ci; N-21 read-only)'
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else 'out_data')
RAW = Path(sys.argv[2] if len(sys.argv) > 2 else 'raw_data')
STOP = (401, 403, 429)
THR = DomainThrottle(min_interval=5.0, jitter=1.0)
STOPPED: set[str] = set()
ROBOTS_CACHE: dict[str, tuple[int, bytes]] = {}
DELAY: dict[str, float] = {}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # noqa: D401
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def plain_fetch(url: str) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read(600_000)
    except urllib.error.HTTPError as e:
        return e.code, b''


def wait(host: str) -> None:
    THR.wait(host)
    extra = DELAY.get(host, 0.0) - 5.0
    if extra > 0:
        time.sleep(extra)


def cached_fetch(robots_url: str) -> tuple[int, bytes]:
    if robots_url not in ROBOTS_CACHE:
        wait(urllib.parse.urlsplit(robots_url).hostname or '')
        ROBOTS_CACHE[robots_url] = plain_fetch(robots_url)
    return ROBOTS_CACHE[robots_url]


def allowed(url: str) -> dict:
    host = urllib.parse.urlsplit(url).hostname or ''
    if host in STOPPED:
        return {'allowed': False, 'reason': 'DOMINI_ATURAT'}
    r = check_allowed(url, cached_fetch, user_agent='RLF-CI')
    d = r['data'] if r['status'] == 'SUCCESS' else {'allowed': False, 'reason': r.get('reason')}
    if d.get('crawl_delay'):
        DELAY[host] = max(DELAY.get(host, 0.0), float(d['crawl_delay']))
    return d


def get(url: str, dest: Path | None) -> dict:
    """GET with manual redirects; robots, throttle and Crawl-delay on every hop. Streams to dest (or memory) and hashes."""
    hops, cur = [], url
    for _ in range(6):
        host = urllib.parse.urlsplit(cur).hostname or ''
        a = allowed(cur)
        if not a.get('allowed'):
            return {'url': url, 'hops': hops, 'outcome': 'ACCES_NO_PERMES', 'blocked_url': cur,
                    'robots': {k: a.get(k) for k in ('reason', 'robots_url', 'http_status')}}
        wait(host)
        try:
            resp = OPENER.open(urllib.request.Request(cur, headers={'User-Agent': UA}), timeout=120)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get('Location'):
                hops.append({'url': cur, 'status': e.code})
                cur = urllib.parse.urljoin(cur, e.headers['Location'])
                continue
            if e.code in STOP:
                STOPPED.add(host)
            return {'url': url, 'hops': hops + [{'url': cur, 'status': e.code}],
                    'outcome': 'DOMINI_ATURAT' if e.code in STOP else f'HTTP_{e.code}'}
        except OSError as e:
            return {'url': url, 'hops': hops + [{'url': cur, 'error': type(e).__name__}], 'outcome': 'ERROR_XARXA'}
        h, n, chunks = hashlib.sha256(), 0, []
        fh = open(dest, 'wb') if dest is not None else None
        with resp:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                h.update(chunk)
                n += len(chunk)
                if fh:
                    fh.write(chunk)
                else:
                    chunks.append(chunk)
        if fh:
            fh.close()
        rec = {'url': url, 'final_url': cur, 'hops': hops + [{'url': cur, 'status': resp.status}], 'outcome': 'LLEGIT',
               'bytes': n, 'sha256': h.hexdigest(), 'last_modified': resp.headers.get('Last-Modified')}
        if dest is None:
            rec['_body'] = b''.join(chunks)
        return rec
    return {'url': url, 'hops': hops, 'outcome': 'MASSES_REDIRECCIONS'}


def main() -> int:
    expected = {l.split(None, 1)[1].strip(): l.split()[0] for l in (HERE / 'rlfmini_sha256.txt').read_text().splitlines()}
    actual = {f'./{p.relative_to(MINI).as_posix()}': hashlib.sha256(p.read_bytes()).hexdigest()
              for p in sorted(MINI.rglob('*')) if p.is_file() and '__pycache__' not in p.parts}
    assert actual == expected, 'rlfmini mismatch'
    started = datetime.now(timezone.utc).isoformat(timespec='seconds')
    RAW.mkdir(parents=True, exist_ok=True)
    access, records, raw = {}, {}, {}
    # CZ
    dest = RAW / 'CZ_res_data.csv'
    g = get(f3.SOURCES['CZ']['res_data'], dest)
    access['CZ'] = {'outcome': g['outcome'], 'requests': [g]}
    if g['outcome'] == 'LLEGIT':
        raw[dest.name] = {k: g[k] for k in ('url', 'final_url', 'sha256', 'bytes', 'last_modified')}
        records['CZ'] = f3.build_country('CZ', {'res_data': dest})
    # EE
    page = get(f3.SOURCES['EE']['page'], None)
    reqs = [{k: v for k, v in page.items() if k != '_body'}]
    files, ok = {}, page['outcome'] == 'LLEGIT'
    if ok:
        body = page['_body'].decode('utf-8', 'replace')
        links = sorted(set(urllib.parse.urljoin(page['final_url'], h) for h in re.findall(r'href="([^"]+\.zip)"', body)))
        for key, needle in f3.SOURCES['EE']['links'].items():
            m = [x for x in links if needle in x]
            if len(m) != 1:
                reqs.append({'key': key, 'outcome': f'ENLLACOS_{len(m)}', 'needle': needle})
                ok = False
                continue
            dest = RAW / f'EE_{key}.zip'
            g = get(m[0], dest)
            reqs.append({'key': key, **g})
            if g['outcome'] != 'LLEGIT':
                ok = False
                continue
            files[key] = dest
            raw[dest.name] = {k: g[k] for k in ('url', 'final_url', 'sha256', 'bytes', 'last_modified')}
    access['EE'] = {'outcome': 'LLEGIT' if ok else 'INCOMPLET', 'requests': reqs}
    if ok:
        records['EE'] = f3.build_country('EE', files)
    # FR: access check only
    api = get(f3.SOURCES['FR']['api'], None)
    reqs = [{k: v for k, v in api.items() if k != '_body'}]
    outcomes = []
    if api['outcome'] == 'LLEGIT':
        meta = json.loads(api['_body'] or b'{}')
        for title in f3.SOURCES['FR']['titles']:
            res = [r for r in meta.get('resources', []) if (r.get('format') or '').lower() == 'zip' and r.get('title', '').startswith(title)]
            if not res:
                reqs.append({'title': title, 'outcome': 'RECURS_NO_TROBAT'})
                outcomes.append('RECURS_NO_TROBAT')
                continue
            a = allowed(res[0]['url'])
            o = 'PERMES_SENSE_LECTOR' if a.get('allowed') else 'ACCES_NO_PERMES'
            reqs.append({'title': res[0].get('title'), 'url': res[0]['url'], 'outcome': o,
                         'robots': {k: a.get(k) for k in ('reason', 'robots_url', 'http_status')}})
            outcomes.append(o)
    access['FR'] = {'outcome': 'ACCES_NO_PERMES' if 'ACCES_NO_PERMES' in outcomes else (outcomes[0] if outcomes else api['outcome']),
                    'requests': reqs}
    # IE: access check (a permitted download is discarded: no reader yet)
    tmp = RAW / 'IE_check.zip'
    g = get(f3.SOURCES['IE']['url'], tmp)
    if tmp.exists():
        tmp.unlink()
    access['IE'] = {'outcome': 'PERMES_SENSE_LECTOR' if g['outcome'] == 'LLEGIT' else g['outcome'], 'requests': [g]}
    meta = {'task': 'N-21', 'user_agent': UA, 'started_at': started,
            'finished_at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'rlfmini_sha256': actual, 'raw_files': raw}
    man = f3.write_outputs(OUT, records, access, meta)
    (RAW / 'raw_manifest.json').write_text(json.dumps(raw, indent=1, sort_keys=True), encoding='utf-8')
    print(json.dumps({'countries': man['countries'], 'access': {cc: a['outcome'] for cc, a in access.items()}}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
