"""P-02, primera etapa: inventari dels venedors descoberts pel mètode v2 i prefiltre a escala (contracte RLF-P02-SCREEN/1.0,
D-111-06, §3.3.19, N-19, D-145-01).

Inventari: unió de tots els candidats de la descoberta v2 (F1 per país i genèrics, F2, pistes F3, F4 i hosts F5) per domini
registrable. Cada domini queda en un estat: `EXCLOS_PLATAFORMA` (P-03: marketplaces i plataformes P2P de la llista tancada),
`JA_AMB_EXPEDIENT` (ja té recollida S01–S12 del mètode anterior), `PREFILTRE_FET` (veredicte ja obtingut al pilot N-25 o a
la bola de neu F4, que no es repeteix) o `PREFILTRE_PENDENT`. Tram A: dominis amb país (TLD de país, `.eu`) i tots els de
F2–F5; tram B: la resta de genèrics de F1.

Prefiltre (al runner, una cua per país, totes en paral·lel): per domini, robots.txt fail-closed, respecte del crawl-delay i
5 s per host, un sol GET de la pàgina d'inici, 401/403/429 atura el domini (DomainGuard) i veredicte N-19 sobre la pàgina. Els
fils de treball es reparteixen els hosts (cap host en dos fils), i cada fil té el seu propi ritme i registre d'aturades. Les
files porten els senyals i el SHA-256 de la pàgina; les pàgines PASSA, PARCIAL i HOLD_CONTINGUT queden a la custòdia xifrada
(la resta, només pel SHA-256). `check()` torna a decidir cada veredicte a partir dels senyals desats.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import sys
import tarfile
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared.rlf_core.exit_contract import make_result  # noqa: E402
from projects.rlf_suppliers_eu27 import robots  # noqa: E402
from tools import prefilter as pf  # noqa: E402

CONTRACT = 'RLF-P02-SCREEN/1.0'
BASE_DIR = Path('data/sources/p02_screen')
F1_DIR = Path('data/sources/f1_candidates')
F2_FILE = Path('data/sources/f2_candidates/run_lot138/candidates.csv.gz')
F3_FILE = Path('data/sources/f3_registers/run_lot139/links.csv.gz')
F4_FILE = Path('data/sources/f4_snowball/run_lot140/candidates.csv.gz')
F5_LEDGER = Path('data/sources/f5_saturation/ledger.jsonl')
PILOT_FILE = Path('data/sources/source_pilot/run_lot143/rows.csv.gz')
S01S12_DIR = Path('data/sources/s01_s12')
KEEP_PAGES = ('PASSA', 'PARCIAL', 'HOLD_CONTINGUT')
INV_FIELDS = ('domain_key', 'host', 'country', 'tranche', 'sources', 'host_terms', 'status', 'prior_verdict', 'prior_ref')
ROW_FIELDS = ('domain_key', 'host', 'country', 'sources', 'verdict', 'missing', 'reason', 'robots_status', 'crawl_delay',
              'home_status', 'home_bytes', 'home_sha256', 'page_kept', 'signals', 'elapsed_s', 'at')
Fetcher = Callable[[str], tuple[int, bytes]]


def _registrable(host: str) -> str:
    from tools import f2_directories as f2  # import tardà: el runner no necessita l'inventari
    return f2.registrable(host)[0]


def _gz_rows(path: Path) -> list[dict[str, str]]:
    with gzip.open(path, 'rt', encoding='utf-8', newline='') as fh:
        return list(csv.DictReader(fh))


def _is_platform(domain: str) -> bool:
    from projects.rlf_suppliers_eu27.supplier_eligibility import EXCLUDED_PLATFORMS
    return any(domain.startswith(p) or f'.{p}' in f'.{domain}' for p in EXCLUDED_PLATFORMS)


def dossier_domains(root: str | Path = '.') -> set[str]:
    """Args: arrel. Returns: dominis registrables amb recollida S01–S12 custodiada (totes les recollides de l'arbre)."""
    from tools import s01_s12_dossiers as sd
    out: set[str] = set()
    for tar in sorted((Path(root) / S01S12_DIR).glob('*/collect.tar')):
        for r in sd.Collection(tar).report['results']:
            d = _registrable(r['host'])
            if d:
                out.add(d)
    return out


def inventory(root: str | Path = '.') -> list[dict[str, str]]:
    """Args: arrel. Returns: una fila per domini registrable de la descoberta v2 amb el tram, les fonts i l'estat."""
    root = Path(root)
    dom: dict[str, dict[str, Any]] = {}

    def add(domain: str, host: str, country: str, source: str, terms: str = '') -> None:
        """Args: domini, host, país, font i formes F1. Returns: res; acumula el domini amb les seves fonts."""
        if not domain:
            return
        e = dom.setdefault(domain, {'domain_key': domain, 'host': host or domain, 'country': country, 'sources': set(),
                                    'host_terms': terms})
        e['sources'].add(source)
        if e['country'] == 'GENERIC' and country not in ('GENERIC', ''):
            e['country'] = country
        if terms and not e['host_terms']:
            e['host_terms'] = terms
    crawl_dirs = sorted(p for p in (root / F1_DIR).iterdir() if p.is_dir())
    for d in crawl_dirs:
        for p in sorted(d.glob('candidates_*.csv.gz')) + sorted(d.glob('generic/*.csv.gz')):
            for r in _gz_rows(p):
                add(r['domain_key'], r['host'], r['country'], 'F1', r.get('matched_forms', ''))
    for r in _gz_rows(root / F2_FILE):
        add(r['domain_key'], r['host'], r['seed_country'] if r['country_hint'] == 'GENERIC' else r['country_hint'], 'F2')
    for r in _gz_rows(root / F3_FILE):
        add(r['domain_key'], r['host'], r['country'], 'F3')
    for r in _gz_rows(root / F4_FILE):
        add(r['domain_key'], r['host'], r['country_hint'], 'F4')
    for line in (root / F5_LEDGER).read_text(encoding='utf-8').splitlines():
        if line.strip():
            e = json.loads(line)
            cc = e.get('section', '').split('|')[0] or 'GENERIC'
            for h in e.get('new_hosts', []):
                add(_registrable(h), h, cc, 'F5')
    prior: dict[str, tuple[str, str]] = {}
    for r in _gz_rows(root / PILOT_FILE):
        prior[r['domain_key']] = (r['verdict'], f'{PILOT_FILE.parent.as_posix()} ({r["source"]})')
    for r in _gz_rows(root / F4_FILE):
        prior.setdefault(r['domain_key'], (r['verdict'], F4_FILE.parent.as_posix()))
    known = dossier_domains(root)
    out = []
    for k in sorted(dom):
        e = dom[k]
        src = sorted(e['sources'])
        tranche = 'B' if src == ['F1'] and e['country'] == 'GENERIC' else 'A'
        pv, pref = prior.get(k, ('', ''))
        if _is_platform(k):
            status = 'EXCLOS_PLATAFORMA'
        elif k in known:
            status = 'JA_AMB_EXPEDIENT'
        elif pv:
            status = 'PREFILTRE_FET'
        else:
            status = 'PREFILTRE_PENDENT'
        out.append({'domain_key': k, 'host': e['host'], 'country': e['country'] or 'GENERIC', 'tranche': tranche,
                    'sources': ';'.join(src), 'host_terms': e['host_terms'], 'status': status, 'prior_verdict': pv,
                    'prior_ref': pref})
    return out


def write_gz(path: Path, fields: tuple[str, ...], rows: list[dict[str, Any]]) -> str:
    """Args: camí, camps i files. Returns: SHA-256 del CSV comprimit (gzip sense data, reproduïble)."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, lineterminator='\n')
    w.writeheader()
    w.writerows(rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('wb') as fh, gzip.GzipFile(filename='', mode='wb', fileobj=fh, mtime=0) as gz:
        gz.write(buf.getvalue().encode('utf-8'))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def public_queues(root: str | Path = '.') -> dict[str, list[dict[str, str]]]:
    """Args: arrel. Returns: cues per país del tram A que es publiquen al runner (D-145-01): les llistes F1 per país i F2
    senceres, tal com es tornen a derivar de dades i codi públics, sense cap estat intern (ni expedients ni veredictes),
    deduplicades per domini registrable i sense les plataformes de la llista tancada (P-03)."""
    root = Path(root)
    q: dict[str, dict[str, dict[str, str]]] = {}
    for d in sorted(p for p in (root / F1_DIR).iterdir() if p.is_dir()):
        for p in sorted(d.glob('candidates_*.csv.gz')):
            for r in _gz_rows(p):
                q.setdefault(r['country'], {}).setdefault(r['domain_key'], {
                    'domain_key': r['domain_key'], 'host': r['host'], 'country': r['country'], 'sources': 'F1',
                    'host_terms': r.get('matched_forms', '')})
    for r in _gz_rows(root / F2_FILE):
        cc = r['seed_country'] if r['country_hint'] == 'GENERIC' else r['country_hint']
        seen = next((v for v in q.values() if r['domain_key'] in v), None)
        if seen is not None:
            e = seen[r['domain_key']]
            e['sources'] = ';'.join(sorted(set(e['sources'].split(';')) | {'F2'}))
        else:
            q.setdefault(cc, {})[r['domain_key']] = {'domain_key': r['domain_key'], 'host': r['host'], 'country': cc,
                                                     'sources': 'F2', 'host_terms': ''}
    return {cc: [v for k, v in sorted(items.items()) if not _is_platform(k)] for cc, items in sorted(q.items())}


def public_queues_b(root: str | Path = '.', chunks: int = 28) -> dict[str, list[dict[str, str]]]:
    """Args: arrel i nombre de cues. Returns: cues del tram B (G00…) que es publiquen al runner (D-145-01): la llista F1 de
    TLD genèrics sencera, tal com es torna a derivar de dades i codi públics, sense plataformes (P-03) ni dominis que ja són
    a les cues del tram A; repartida per SHA-256 del domini."""
    root = Path(root)
    in_a = {x['domain_key'] for v in public_queues(root).values() for x in v}
    seen: dict[str, dict[str, str]] = {}
    for d in sorted(p for p in (root / F1_DIR).iterdir() if p.is_dir()):
        for p in sorted(d.glob('generic/*.csv.gz')):
            for r in _gz_rows(p):
                k = r['domain_key']
                if k not in in_a and k not in seen and not _is_platform(k):
                    seen[k] = {'domain_key': k, 'host': r['host'], 'country': 'GENERIC', 'sources': 'F1',
                               'host_terms': r.get('matched_forms', '')}
    q: dict[str, list[dict[str, str]]] = {f'G{i:02d}': [] for i in range(chunks)}
    for k in sorted(seen):
        q[f'G{int(hashlib.sha256(k.encode()).hexdigest(), 16) % chunks:02d}'].append(seen[k])
    return q


def screen_host(item: dict[str, str], fetcher: Fetcher, terms: list[tuple[str, str]], *, throttle: Any, guard: Any,
                clock: Callable[[], float] = time.monotonic) -> tuple[dict[str, Any], bytes | None]:
    """Args: domini de la cua, fetcher, termes, ritme i registre d'aturades del fil, rellotge. Returns: (fila, pàgina o None)."""
    t0 = clock()
    host = item['host'].lower()
    row: dict[str, Any] = {k: item[k] for k in ('domain_key', 'host', 'country', 'sources')}
    row.update({'verdict': '', 'missing': '', 'reason': '', 'robots_status': '', 'crawl_delay': '', 'home_status': '',
                'home_bytes': '', 'home_sha256': '', 'page_kept': 0, 'signals': ''})
    page = None
    url = f'https://{host}/'
    if guard.is_parked(host):
        row.update(verdict='DOMINI_ATURAT', reason='JA_ATURAT')
    else:
        throttle.wait(host)
        rb = robots.check_allowed(url, fetcher)
        data = rb['data'] or {}
        row['robots_status'] = data.get('http_status', '')
        delay = data.get('crawl_delay')
        if delay:
            row['crawl_delay'] = delay
            while throttle.interval_for(host) < float(delay):
                throttle.slow_down(host)
        if rb['status'] != 'SUCCESS' or not data.get('allowed'):
            row.update(verdict='ACCES_NO_PERMES', reason=data.get('reason', rb['reason']))
            if data.get('http_status') in pf.STOP_STATUSES:
                guard.observe(host, data['http_status'])
        else:
            throttle.wait(host)
            try:
                status, body = fetcher(url)
            except (OSError, ValueError) as error:
                row.update(verdict='HOLD_XARXA', reason=type(error).__name__)
            else:
                row.update(home_status=status, home_bytes=len(body))
                head = body[:4096].lower()
                if status in pf.STOP_STATUSES:
                    guard.observe(host, status)
                    row.update(verdict='DOMINI_ATURAT', reason=f'HTTP_{status}')
                elif status != 200:
                    row.update(verdict='HOLD_XARXA', reason=f'HTTP_{status}')
                elif b'<html' not in head and b'<!doctype html' not in head:
                    row.update(verdict='HOLD_CONTINGUT', reason='NO_HTML', home_sha256=hashlib.sha256(body).hexdigest())
                else:
                    body = body[:pf.MAX_BYTES]
                    ht = [t for t in item.get('host_terms', '').split(';') if t]
                    sig = pf.analyze(body, host, terms, host_terms=ht)
                    dec = pf.decide(sig)
                    sha = hashlib.sha256(body).hexdigest()
                    row.update(verdict=dec['verdict'], missing=';'.join(dec['missing']), home_sha256=sha,
                               signals=json.dumps(sig, ensure_ascii=False, sort_keys=True))
                    if dec['verdict'] in KEEP_PAGES:
                        row['page_kept'], page = 1, body
    row['elapsed_s'] = f'{clock() - t0:.3f}'
    row['at'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
    return row, page


def screen(items: list[dict[str, str]], fetcher: Fetcher, terms: list[tuple[str, str]], *, threads: int,
           throttle_factory: Callable[[], Any], guard_factory: Callable[[int], Any]) -> dict[str, Any]:
    """Args: cua, fetcher, termes, nombre de fils i fàbriques de ritme i de registre d'aturades. Returns: {'rows', 'pages'};
    cada host el tracta un sol fil (repartiment pel SHA-256 del host)."""
    buckets: list[list[dict[str, str]]] = [[] for _ in range(max(1, threads))]
    for it in sorted(items, key=lambda x: x['host']):
        buckets[int(hashlib.sha256(it['host'].lower().encode()).hexdigest(), 16) % len(buckets)].append(it)
    rows: list[dict[str, Any]] = []
    pages: dict[str, bytes] = {}
    lock = threading.Lock()

    def work(i: int) -> None:
        """Args: índex del fil. Returns: res; tracta els hosts del seu cubell amb el seu ritme i registre d'aturades."""
        throttle, guard = throttle_factory(), guard_factory(i)
        for it in buckets[i]:
            try:
                row, page = screen_host(it, fetcher, terms, throttle=throttle, guard=guard)
            except Exception as error:  # noqa: BLE001 — un error inesperat d'un host no pot aturar el fil ni perdre la fila
                row = {k: it[k] for k in ('domain_key', 'host', 'country', 'sources')}
                row.update({k: '' for k in ROW_FIELDS if k not in row})
                row.update(verdict='HOLD_XARXA', reason=f'EXCEPCIO:{type(error).__name__}', page_kept=0,
                           at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
                page = None
            with lock:
                rows.append(row)
                if page is not None:
                    pages[row['home_sha256']] = page
    ts = [threading.Thread(target=work, args=(i,)) for i in range(len(buckets))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    rows.sort(key=lambda r: r['domain_key'])
    return {'rows': rows, 'pages': pages}


def write_runner_outputs(out_dir: str | Path, queue: str, result: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
    """Args: carpeta, cua, resultat de `screen` i metadades. Returns: manifest de la cua (files i pàgines amb SHA-256)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rows_sha = write_gz(out / f'rows_{queue}.csv.gz', ROW_FIELDS, result['rows'])
    with tarfile.open(out / f'pages_{queue}.tar', 'w', format=tarfile.PAX_FORMAT) as t:
        for sha in sorted(result['pages']):
            data = result['pages'][sha]
            info = tarfile.TarInfo(f'pages/{sha}')
            info.size, info.mtime, info.mode = len(data), 0, 0o644
            t.addfile(info, io.BytesIO(data))
    man = {'contract': CONTRACT, 'queue': queue, **meta, 'rows': len(result['rows']), 'pages': len(result['pages']),
           'verdicts': dict(sorted(Counter(r['verdict'] for r in result['rows']).items())),
           'files': {f'rows_{queue}.csv.gz': rows_sha,
                     f'pages_{queue}.tar': hashlib.sha256((out / f'pages_{queue}.tar').read_bytes()).hexdigest()}}
    (out / f'manifest_{queue}.json').write_text(json.dumps(man, ensure_ascii=False, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    return man


def write_inventory(root: str | Path, run: str) -> dict[str, Any]:
    """Args: arrel i nom de l'execució. Returns: SUCCESS amb els recomptes; escriu `inventory.csv.gz` i les cues del tram A."""
    root = Path(root)
    d = root / BASE_DIR / run
    rows = inventory(root)
    sha = write_gz(d / 'inventory.csv.gz', INV_FIELDS, rows)
    counts = Counter((r['tranche'], r['status']) for r in rows)
    summary = {'contract': CONTRACT, 'run': run, 'domains': len(rows), 'inventory_sha256': sha,
               'by_tranche_status': {f'{t}|{s}': n for (t, s), n in sorted(counts.items())},
               'queues_A_public': {k: len(v) for k, v in public_queues(root).items()}}
    (d / 'inventory.json').write_text(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    return make_result('SUCCESS', data=summary)


def check(root: str | Path = '.', run: str | None = None) -> dict[str, Any]:
    """Args: arrel i execució (per defecte, la darrera `run_*`). Returns: SUCCESS si l'inventari es torna a construir igual,
    les files ingerides casen amb el manifest i la custòdia, cada domini cribrat era a la cua del tram i cada veredicte es
    torna a decidir igual a partir dels senyals; HOLD sense execució; REJECT amb les troballes."""
    root = Path(root)
    base = root / BASE_DIR
    runs = sorted(p.name for p in base.iterdir() if p.is_dir() and p.name.startswith('run_')) if base.is_dir() else []
    if not runs:
        return make_result('HOLD', reason='NO_P02_SCREEN_RUN_YET')
    d = base / (run or runs[-1])
    findings: list[str] = []
    try:
        summary = json.loads((d / 'inventory.json').read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return make_result('REJECT', reason='INVENTORY_SUMMARY_UNREADABLE')
    rows = inventory(root)
    if hashlib.sha256((d / 'inventory.csv.gz').read_bytes()).hexdigest() != summary['inventory_sha256'] or \
            _gz_rows(d / 'inventory.csv.gz') != [{k: str(v) for k, v in r.items()} for r in rows]:
        findings.append('INVENTARI_NO_REPRODUIBLE')
    screened: dict[str, Counter] = {}
    man_path = d / 'screen_manifest.json'
    if man_path.is_file():
        man = json.loads(man_path.read_text(encoding='utf-8'))
        rec_path = root / man.get('custody_record', '')
        rec = {i['dest']: i['sha256'] for i in json.loads(rec_path.read_text(encoding='utf-8'))['items']} if rec_path.is_file() else {}
        if not rec:
            findings.append('SENSE_REGISTRE_DE_CUSTODIA')
        for tranche, queues in man['tranches'].items():
            expected = public_queues(root) if tranche == 'A' else public_queues_b(root)
            c: Counter = Counter()
            for q, info in queues.items():
                p = d / f'rows_{tranche}_{q}.csv.gz'
                if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != info['rows_sha256']:
                    findings.append(f'SHA_rows_{tranche}_{q}')
                    continue
                if rec and rec.get(p.relative_to(root).as_posix()) != info['rows_sha256']:
                    findings.append(f'FORA_DE_CUSTODIA_{tranche}_{q}')
                got = _gz_rows(p)
                if sorted(r['domain_key'] for r in got) != sorted(x['domain_key'] for x in expected.get(q, [])):
                    findings.append(f'CUA_DIFERENT_{tranche}_{q}')
                for r in got:
                    c[r['verdict']] += 1
                    if r['signals'] and pf.decide(json.loads(r['signals']))['verdict'] != r['verdict']:
                        findings.append(f"VEREDICTE_{r['domain_key']}")
                    if r['verdict'] in ('PASSA', 'PARCIAL') and not r['signals']:
                        findings.append(f"SENSE_SENYALS_{r['domain_key']}")
            screened[tranche] = c
    data = {'run': d.name, 'domains': len(rows), 'by_tranche_status': summary['by_tranche_status'],
            'screened': {t: dict(sorted(c.items())) for t, c in screened.items()}}
    if findings:
        return make_result('REJECT', reason='P02_SCREEN_INVALID', meta={'findings': findings[:50], **data})
    return make_result('SUCCESS', data=data)
