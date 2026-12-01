"""N-21 (RLF, lot 139): read-only probe of the F3 open registers admitted by the N-15 catalogue (CZ, EE, FR, IE).

For each source: robots.txt fail-closed on every host of every hop (robots.py of the RLF tree, identical copy in
rlfmini), 5 s per host (throttle.py), 401/403/429 stops the host. Documentation and licence pages are kept whole;
data files are downloaded once, hashed (SHA-256) and profiled (members, header, 3 sample rows, row count and counts of
the NACE prefixes 4779/4791 in the candidate activity columns). Output: out_data/probe.json and out_data/docs/<sha>.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
MINI = HERE / 'rlfmini'
sys.path.insert(0, str(MINI))
from projects.rlf_suppliers_eu27.robots import check_allowed  # noqa: E402
from projects.rlf_suppliers_eu27.throttle import DomainThrottle  # noqa: E402

UA = 'RLF-CI/1.0 (+https://github.com/FIGUEBARCELONA/ready-like-freddy-ci; N-21 read-only)'
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else 'out_data')
WORK = Path(sys.argv[2] if len(sys.argv) > 2 else 'work_dl')
STOP = (401, 403, 429)
THR = DomainThrottle(min_interval=5.0, jitter=1.0)
STOPPED: set[str] = set()
ROBOTS: dict[str, dict] = {}
LOG: list[dict] = []
csv.field_size_limit(10 ** 8)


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


ROBOTS_CACHE: dict[str, tuple[int, bytes]] = {}


def cached_fetch(robots_url: str) -> tuple[int, bytes]:
    """robots.txt fetched once per host (throttled); later checks reuse the same bytes."""
    if robots_url not in ROBOTS_CACHE:
        THR.wait(urllib.parse.urlsplit(robots_url).hostname or '')
        ROBOTS_CACHE[robots_url] = plain_fetch(robots_url)
    return ROBOTS_CACHE[robots_url]


def allowed(url: str) -> dict:
    host = urllib.parse.urlsplit(url).hostname or ''
    if host in STOPPED:
        return {'allowed': False, 'reason': 'DOMINI_ATURAT'}
    r = check_allowed(url, cached_fetch, user_agent='RLF-CI')
    d = r['data'] if r['status'] == 'SUCCESS' else {'allowed': False, 'reason': r.get('reason')}
    ROBOTS.setdefault(host, {k: d.get(k) for k in ('reason', 'robots_url', 'http_status')})
    return d


def get(url: str, dest: Path | None, label: str) -> dict:
    """GET with manual redirects; robots and throttle on every hop. Streams to dest (or memory) and hashes."""
    hops = []
    cur = url
    for _ in range(6):
        host = urllib.parse.urlsplit(cur).hostname or ''
        a = allowed(cur)
        if not a.get('allowed'):
            rec = {'label': label, 'url': url, 'hops': hops, 'outcome': 'ACCES_NO_PERMES', 'robots': a, 'blocked_url': cur}
            LOG.append(rec)
            return rec
        THR.wait(host)
        req = urllib.request.Request(cur, headers={'User-Agent': UA})
        try:
            resp = OPENER.open(req, timeout=120)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get('Location'):
                nxt = urllib.parse.urljoin(cur, e.headers['Location'])
                hops.append({'url': cur, 'status': e.code})
                cur = nxt
                continue
            if e.code in STOP:
                STOPPED.add(host)
            rec = {'label': label, 'url': url, 'hops': hops + [{'url': cur, 'status': e.code}],
                   'outcome': 'DOMINI_ATURAT' if e.code in STOP else f'HTTP_{e.code}'}
            LOG.append(rec)
            return rec
        except OSError as e:
            rec = {'label': label, 'url': url, 'hops': hops + [{'url': cur, 'error': type(e).__name__}], 'outcome': 'ERROR_XARXA'}
            LOG.append(rec)
            return rec
        h = hashlib.sha256()
        n = 0
        buf = io.BytesIO() if dest is None else None
        fh = open(dest, 'wb') if dest is not None else None
        with resp:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                h.update(chunk)
                n += len(chunk)
                (fh or buf).write(chunk)
        if fh:
            fh.close()
        rec = {'label': label, 'url': url, 'final_url': cur, 'hops': hops + [{'url': cur, 'status': resp.status}],
               'outcome': 'LLEGIT', 'bytes': n, 'sha256': h.hexdigest(), 'content_type': resp.headers.get('Content-Type'),
               'last_modified': resp.headers.get('Last-Modified')}
        LOG.append(rec)
        if buf is not None:
            rec['_body'] = buf.getvalue()
        return rec
    rec = {'label': label, 'url': url, 'hops': hops, 'outcome': 'MASSES_REDIRECCIONS'}
    LOG.append(rec)
    return rec


def keep_doc(rec: dict) -> dict:
    body = rec.pop('_body', None)
    if body is not None:
        d = OUT / 'docs'
        d.mkdir(parents=True, exist_ok=True)
        (d / rec['sha256']).write_bytes(body)
    return rec


NACE_HINT = re.compile(r'(?i)nace|naf|activite|emtak|tegevus')
PREFIXES = ('4779', '4791')


def profile_lines(lines, name: str) -> dict:
    first = next(lines, '')
    delim = max([',', ';', '\t', '|'], key=first.count)
    header = next(csv.reader([first], delimiter=delim))
    idx = [i for i, c in enumerate(header) if NACE_HINT.search(c)]
    samples, rows = [], 0
    counts: dict[str, dict[str, int]] = {header[i]: {} for i in idx}
    for line in lines:
        rows += 1
        if rows <= 3:
            samples.append(next(csv.reader([line], delimiter=delim), []))
        if idx and ('4779' in line.replace('.', '') or '4791' in line.replace('.', '')):
            try:
                row = next(csv.reader([line], delimiter=delim))
            except csv.Error:
                continue
            for i in idx:
                if i < len(row):
                    v = row[i].replace('.', '').strip().strip('"')
                    if v.startswith(PREFIXES):
                        counts[header[i]][row[i]] = counts[header[i]].get(row[i], 0) + 1
    return {'member': name, 'delimiter': delim, 'header': header, 'samples': samples, 'data_lines': rows,
            'nace_columns': [header[i] for i in idx], 'nace_prefix_counts': counts}


def profile_file(path: Path) -> dict:
    if zipfile.is_zipfile(path):
        out = {'zip_members': []}
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                m = {'name': info.filename, 'size': info.file_size}
                if info.filename.lower().endswith(('.csv', '.txt')):
                    with z.open(info) as f:
                        t = io.TextIOWrapper(f, encoding='utf-8', errors='replace', newline='')
                        m['profile'] = profile_lines((l.rstrip('\r\n') for l in t), info.filename)
                elif info.filename.lower().endswith('.json'):
                    with z.open(info) as f:
                        m['head'] = f.read(8000).decode('utf-8', 'replace')
                out['zip_members'].append(m)
        return out
    with open(path, encoding='utf-8', errors='replace', newline='') as f:
        return {'profile': profile_lines((l.rstrip('\r\n') for l in f), path.name)}


def data(url: str, label: str) -> dict:
    WORK.mkdir(parents=True, exist_ok=True)
    dest = WORK / re.sub(r'[^A-Za-z0-9._-]', '_', label)
    rec = get(url, dest, label)
    if rec['outcome'] == 'LLEGIT':
        try:
            rec['profile'] = profile_file(dest)
        except Exception as e:  # noqa: BLE001 - the probe records the failure instead of hiding it
            rec['profile_error'] = f'{type(e).__name__}: {e}'
        dest.unlink()
    return rec


def main() -> int:
    expected = {l.split(None, 1)[1].strip(): l.split()[0] for l in (HERE / 'rlfmini_sha256.txt').read_text().splitlines()}
    actual = {f'./{p.relative_to(MINI).as_posix()}': hashlib.sha256(p.read_bytes()).hexdigest()
              for p in sorted(MINI.rglob('*')) if p.is_file() and '__pycache__' not in p.parts}
    assert actual == expected, 'rlfmini mismatch'
    started = datetime.now(timezone.utc).isoformat(timespec='seconds')
    res: dict[str, list] = {'CZ': [], 'EE': [], 'FR': [], 'IE': []}
    # CZ (ČSÚ RES)
    for u, l in [('https://csu.gov.cz/registr-ekonomickych-subjektu-otevrena-data-dokumentace', 'CZ_doc_res'),
                 ('https://csu.gov.cz/podminky_pro_vyuzivani_a_dalsi_zverejnovani_statistickych_udaju_csu', 'CZ_licence'),
                 ('https://opendata.csu.gov.cz/soubory/od/od_org03/res_data-metadata.json', 'CZ_res_data_metadata'),
                 ('https://opendata.csu.gov.cz/soubory/od/od_org03/res_pf_nace-metadata.json', 'CZ_res_pf_nace_metadata')]:
        res['CZ'].append(keep_doc(get(u, None, l)))
    res['CZ'].append(data('https://opendata.csu.gov.cz/soubory/od/od_org03/res_data.csv', 'CZ_res_data.csv'))
    res['CZ'].append(data('https://opendata.csu.gov.cz/soubory/od/od_org03/res_pf_nace.csv', 'CZ_res_pf_nace.csv'))
    # EE (RIK e-Äriregister)
    page = get('https://avaandmed.ariregister.rik.ee/en/downloading-open-data', None, 'EE_download_page')
    body = page.get('_body', b'').decode('utf-8', 'replace')
    res['EE'].append(keep_doc(page))
    links = sorted(set(urllib.parse.urljoin(page.get('final_url') or page['url'], h)
                       for h in re.findall(r'href="([^"]+\.zip)"', body)))
    res['EE'].append({'label': 'EE_zip_links', 'links': links})
    want = [('lihtandmed.csv.zip', 'EE_lihtandmed.csv.zip'), ('EMTAK_myygitulu', 'EE_emtak_myygitulu.zip'),
            ('1.aruannete_yldandmed', 'EE_aruannete_yldandmed.zip'), ('yldandmed.json.zip', 'EE_yldandmed.json.zip')]
    for needle, label in want:
        m = [x for x in links if needle in x]
        res['EE'].append(data(m[0], label) if m else {'label': label, 'outcome': 'ENLLAC_NO_TROBAT'})
    # FR (Insee Sirene, data.gouv.fr)
    api = get('https://www.data.gouv.fr/api/1/datasets/base-sirene-des-entreprises-et-de-leurs-etablissements-siren-siret/',
              None, 'FR_datagouv_api')
    meta = json.loads(api.get('_body', b'{}') or b'{}')
    res['FR'].append(keep_doc(api))
    res['FR'].append(keep_doc(get('https://www.insee.fr/fr/information/3591226', None, 'FR_insee_doc')))
    picks = {}
    for r in meta.get('resources', []):
        t = r.get('title', '')
        if (r.get('format') or '').lower() == 'zip' and t.startswith('Sirene : Fichier StockEtablissement - '):
            picks.setdefault('FR_StockEtablissement.zip', r)
        if (r.get('format') or '').lower() == 'zip' and t.startswith('Sirene : Fichier StockUniteLegale - '):
            picks.setdefault('FR_StockUniteLegale.zip', r)
        if 'escriptif' in t or 'ocumentation' in t or 'ariables' in t:
            res['FR'].append({'label': 'FR_doc_resource', 'title': t, 'url': r.get('url'), 'id': r.get('id')})
    for label in ('FR_StockEtablissement.zip', 'FR_StockUniteLegale.zip'):
        r = picks.get(label)
        if not r:
            res['FR'].append({'label': label, 'outcome': 'RECURS_NO_TROBAT'})
            continue
        rec = data(f"https://www.data.gouv.fr/api/1/datasets/r/{r['id']}", label)
        rec['resource'] = {k: r.get(k) for k in ('id', 'title', 'format', 'filesize', 'last_modified', 'url')}
        res['FR'].append(rec)
    # IE (CRO)
    for u, l in [('https://opendata.cro.ie/api/3/action/package_show?id=companies', 'IE_ckan_package'),
                 ('https://data.gov.ie/en_GB/dataset/companies', 'IE_datagovie_page')]:
        res['IE'].append(keep_doc(get(u, None, l)))
    res['IE'].append(data('https://opendata.cro.ie/dataset/bf6f837d-0946-4c14-9a99-82cd6980c121/resource/3fef41bc-b8f4-4b10-8434-ce51c29b1bba/download/companies.csv.zip',
                          'IE_companies.csv.zip'))
    for v in res.values():
        for rec in v:
            rec.pop('_body', None)
    out = {'task': 'N-21', 'step': 1, 'user_agent': UA, 'started_at': started,
           'finished_at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'rlfmini_sha256': actual,
           'robots': ROBOTS, 'stopped_hosts': sorted(STOPPED), 'sources': res}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / 'probe.json').write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding='utf-8')
    print(json.dumps({c: [(r.get('label'), r.get('outcome'), r.get('bytes')) for r in v] for c, v in res.items()}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
