"""Pilot comparatiu de les fonts de descoberta (N-25, contracte RLF-SOURCE-PILOT/1.0, R22, D-111-06, D-143-01).

Compara les fonts F1–F5 en un país gran (DE) i un de petit (EE) amb la mateixa mesura i les mateixes regles d'accés:
una mostra determinista de fins a 40 candidats per país i font, un GET de només lectura de la pàgina d'inici (robots.txt
fail-closed, ritme per host, 401/403/429 atura el domini) i el prefiltre N-19. Per a cada país i font es mesura el temps
real de treball, els veredictes i els PASSA per hora. La mètrica canònica (validades per hora, R22) no es pot mesurar
encara: cap candidat té l'expedient S01–S12 complet ni la segona passada d'auditoria (D-111-11), i es declara
`NO_ACREDITAT`. L'ordre «abans» és l'ordre canònic F1…F5; l'ordre «després» és el mesurat (PASSA per hora i, en empat,
taxa de PASSA). La línia base del mètode anterior (OSM, recollides S01–S12) es calcula amb el mateix prefiltre sobre les
pàgines d'inici custodiades.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import sys
import tarfile
import time
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared.rlf_core.exit_contract import make_result  # noqa: E402
from tools import f1_hosts as f1, f2_directories as f2, f4_snowball as f4, prefilter as pf  # noqa: E402

CONTRACT = 'RLF-SOURCE-PILOT/1.0'
BASE_DIR = Path('data/sources/source_pilot')
CUSTODY_RECORD = Path('data/custody/ingest_lot143_source_pilot.json')
COUNTRIES = ('DE', 'EE')
SOURCES = ('F1', 'F2', 'F3', 'F4', 'F5')
SAMPLE_N = 40
SEED = 'N-25'
FIELDS = ('country', 'source', 'domain_key', 'host', 'verdict', 'missing', 'elapsed_s', 'home_sha256', 'outcome')
Fetcher = Callable[[str], tuple[int, bytes]]


def pools(root: str | Path = '.') -> dict[str, dict[str, list[dict[str, str]]]]:
    """Args: arrel. Returns: {país: {font: [{'domain_key', 'host'}]}} amb tots els candidats de cada font per als països del
    pilot, deduplicats pel domini registrable i ordenats."""
    root = Path(root)
    out: dict[str, dict[str, dict[str, dict[str, str]]]] = {cc: {s: {} for s in SOURCES} for cc in COUNTRIES}

    def add(cc: str, src: str, dk: str, host: str) -> None:
        """Afegeix un candidat si el país és del pilot."""
        if cc in out and dk:
            out[cc][src].setdefault(dk, {'domain_key': dk, 'host': host or dk})
    crawls = sorted(p for p in (root / f1.BASE_DIR).iterdir() if p.is_dir()) if (root / f1.BASE_DIR).is_dir() else []
    for cc in COUNTRIES:
        p = crawls[-1] / f'candidates_{cc}.csv.gz' if crawls else None
        for r in f1.read_candidates(p) if p and p.is_file() else []:
            add(cc, 'F1', r['domain_key'], r['host'])
    for src, base, rel, key in (('F2', root / f2.BASE_DIR, 'candidates.csv.gz', 'country_hint'),
                                ('F3', root / 'data/sources/f3_registers', 'links.csv.gz', 'country'),
                                ('F4', root / f4.BASE_DIR, 'known/new_candidates.csv.gz', 'country_hint')):
        runs = sorted(p for p in base.iterdir() if p.is_dir() and p.name.startswith('run_')) if base.is_dir() else []
        if runs and (runs[-1] / rel).is_file():
            for r in f1.read_candidates(runs[-1] / rel):
                add(r[key], src, r['domain_key'], r['host'])
    from tools import f5_saturation as f5  # import tardà
    for rec in f5.read_ledger(root):
        for h in rec['new_hosts']:
            add(rec['section'].split('|')[0], 'F5', h, h)
    return {cc: {s: [v[k] for k in sorted(v)] for s, v in d.items()} for cc, d in out.items()}


def sample(pool: list[dict[str, str]], n: int = SAMPLE_N, seed: str = SEED) -> list[dict[str, str]]:
    """Args: candidats d'una font, mida i llavor. Returns: mostra determinista (ordre pel SHA-256 de llavor + domini)."""
    return sorted(pool, key=lambda c: hashlib.sha256(f"{seed}|{c['domain_key']}".encode()).hexdigest())[:n]


def plan(root: str | Path = '.') -> dict[str, Any]:
    """Args: arrel. Returns: pla del pilot amb la mida de cada piscina i la mostra de cada país i font."""
    p = pools(root)
    return {'contract': CONTRACT, 'seed': SEED, 'sample_n': SAMPLE_N, 'countries': list(COUNTRIES),
            'pool_sizes': {cc: {s: len(v) for s, v in d.items()} for cc, d in p.items()},
            'samples': {cc: {s: sample(v) for s, v in d.items()} for cc, d in p.items()}}


def run(pilot_plan: dict[str, Any], fetcher: Fetcher, terms: list[tuple[str, str]], *, throttle: Any = None, guard: Any = None,
        clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """Args: pla, fetcher (URL → (codi, bytes)), termes del prefiltre, ritme, registre d'aturades i rellotge. Returns:
    {'rows': resultat per candidat amb el temps real, 'pages': {sha: bytes}}."""
    rows, pages = [], {}
    for cc in pilot_plan['countries']:
        for src in SOURCES:
            for c in pilot_plan['samples'][cc][src]:
                t0 = clock()
                home = f4._get(f"https://{c['host']}/", fetcher, throttle, guard)
                verdict, missing, sha = home['outcome'], [], ''
                if home['outcome'] == 'LLEGIDA':
                    sha = home['sha256']
                    pages[sha] = home['body']
                    d = pf.decide(pf.analyze(home['body'], c['host'], terms))
                    verdict, missing = d['verdict'], d['missing']
                rows.append({'country': cc, 'source': src, 'domain_key': c['domain_key'], 'host': c['host'], 'verdict': verdict,
                             'missing': ';'.join(missing), 'elapsed_s': f'{clock() - t0:.3f}', 'home_sha256': sha, 'outcome': home['outcome']})
    return {'rows': rows, 'pages': pages}


def metrics(rows: list[dict[str, str]], pool_sizes: dict[str, dict[str, int]]) -> dict[str, Any]:
    """Args: files del pilot i mida de les piscines. Returns: per país i font: mostra, veredictes, taxa de PASSA, hores de
    treball, PASSA per hora, PASSA esperats a la piscina i la mètrica canònica (validades per hora) com a NO_ACREDITAT."""
    out: dict[str, Any] = {}
    for cc, sizes in pool_sizes.items():
        out[cc] = {}
        for src in SOURCES:
            mine = [r for r in rows if r['country'] == cc and r['source'] == src]
            hours = sum(float(r['elapsed_s']) for r in mine) / 3600
            passa = sum(1 for r in mine if r['verdict'] == 'PASSA')
            rate = passa / len(mine) if mine else None
            out[cc][src] = {'pool': sizes[src], 'sample': len(mine),
                            'verdicts': {v: sum(1 for r in mine if r['verdict'] == v) for v in sorted({r['verdict'] for r in mine})},
                            'passa': passa, 'passa_rate': round(rate, 4) if rate is not None else None, 'hours': round(hours, 4),
                            'passa_per_hour': round(passa / hours, 2) if hours else None,
                            'expected_passa_in_pool': round(rate * sizes[src], 1) if rate is not None else None,
                            'validated_per_hour': 'NO_ACREDITAT', 'state': 'SENSE_CANDIDATS' if not mine else 'MESURAT'}
    return out


def ranking(m: dict[str, Any]) -> dict[str, list[str]]:
    """Args: mètriques. Returns: ordre mesurat de fonts per país (PASSA per hora, després taxa de PASSA i mida de la
    piscina); les fonts sense candidats van al final, en l'ordre canònic."""
    out = {}
    for cc, d in m.items():
        measured = [s for s in SOURCES if d[s]['sample']]
        measured.sort(key=lambda s: (-(d[s]['passa_per_hour'] or 0), -(d[s]['passa_rate'] or 0), -d[s]['pool'], SOURCES.index(s)))
        out[cc] = measured + [s for s in SOURCES if not d[s]['sample']]
    return out


def osm_baseline(root: str | Path = '.') -> dict[str, Any]:
    """Args: arrel. Returns: línia base del mètode anterior (OSM): per país del pilot, pàgines d'inici custodiades de les
    recollides S01–S12 i els seus veredictes amb el mateix prefiltre."""
    from tools import s01_s12_dossiers as sd  # import tardà
    root = Path(root)
    terms = pf._terms(root)
    counts: dict[str, dict[str, int]] = {cc: {} for cc in COUNTRIES}
    seen = set()
    base = root / f4.S01_S12_DIR
    for d in sorted(p for p in base.iterdir() if (p / 'collect.tar').is_file()) if base.is_dir() else []:
        col = sd.Collection(d / 'collect.tar')
        for r in col.report['results']:
            cc = (r.get('unit') or '').split('|')[0] or ('DE' if d.name.startswith(('lot074_berlin', 'lot102_berlin')) else '')
            sha = (r.get('pages') or {}).get('home')
            raw = col.page(sha) if sha else None
            if cc not in counts or raw is None or r['host'] in seen:
                continue
            seen.add(r['host'])
            v = pf.decide(pf.analyze(raw, r['host'], terms))['verdict']
            counts[cc][v] = counts[cc].get(v, 0) + 1
    return {cc: {'pages': sum(v.values()), 'verdicts': dict(sorted(v.items())), 'passa': v.get('PASSA', 0)} for cc, v in counts.items()}


def report_md(pilot_plan: dict[str, Any], m: dict[str, Any], rank: dict[str, list[str]], base: dict[str, Any], meta: dict[str, Any]) -> str:
    """Args: pla, mètriques, ordre mesurat, línia base OSM i metadades. Returns: informe abans/després en Markdown."""
    L = ['# RLF · N-25 · Pilot comparatiu de fonts (R22) — informe abans/després', '',
         f"Execució: {meta.get('run', '')} · {meta.get('started_at', '')} – {meta.get('finished_at', '')} UTC · mostra de fins a "
         f"{pilot_plan['sample_n']} candidats per país i font (llavor {pilot_plan['seed']}).", '',
         '## Abans', '- Ordre canònic de D-111-06 (per rendiment esperat, no mesurat): F1 > F2 > F3 > F4 > F5.',
         '- Mètode anterior (OSM, recollides S01–S12), mateix prefiltre sobre les pàgines d’inici custodiades:']
    for cc, b in base.items():
        L.append(f"  - {cc}: {b['pages']} pàgines, {b['passa']} PASSA ({', '.join(f'{k} {v}' for k, v in b['verdicts'].items()) or '—'}).")
    L += ['', '## Després (mesurat)']
    for cc in m:
        L += [f'### {cc}', '| Font | Piscina | Mostra | PASSA | Taxa | Hores | PASSA/hora | PASSA esperats | Validades/hora |',
              '|---|---|---|---|---|---|---|---|---|']
        for s in SOURCES:
            x = m[cc][s]
            L.append(f"| {s} | {x['pool']} | {x['sample']} | {x['passa']} | {x['passa_rate'] if x['passa_rate'] is not None else '—'} | "
                     f"{x['hours']} | {x['passa_per_hour'] if x['passa_per_hour'] is not None else '—'} | "
                     f"{x['expected_passa_in_pool'] if x['expected_passa_in_pool'] is not None else '—'} | {x['validated_per_hour']} |")
        L += ['', f"Ordre mesurat a {cc}: {' > '.join(rank[cc])} (les fonts sense candidats al país, al final).", '']
    L += ['## Límits', '- La mètrica canònica (validades per hora) és NO_ACREDITAT: cap candidat té encara l’expedient S01–S12 complet ni la segona '
          'passada d’auditoria interna (D-111-11). El PASSA del prefiltre és un indicador previ, no una validació.',
          '- Les hores són temps real de lectura (robots.txt, pàgina d’inici i ritme de 5 s per host); no inclouen el cost de generar cada font.',
          '- Mostres petites: el resultat ordena les fonts per a la producció, però no és estadísticament concloent.', '']
    return '\n'.join(L)


def _csv_gz(rows: list[dict[str, str]]) -> bytes:
    """Args: files. Returns: CSV.gz reproduïble."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=FIELDS, lineterminator='\n')
    w.writeheader()
    w.writerows(rows)
    gz = io.BytesIO()
    with gzip.GzipFile(filename='', mode='wb', fileobj=gz, mtime=0, compresslevel=9) as g:
        g.write(buf.getvalue().encode('utf-8'))
    return gz.getvalue()


def write_outputs(out_dir: str | Path, pilot_plan: dict[str, Any], result: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
    """Args: carpeta, pla, resultat de `run` i metadades. Returns: manifest (pages.tar reproduïble, rows.csv.gz, plan.json)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w', format=tarfile.PAX_FORMAT) as t:
        for sha in sorted(result['pages']):
            info = tarfile.TarInfo(f'pages/{sha}')
            info.size, info.mtime, info.mode = len(result['pages'][sha]), 0, 0o644
            t.addfile(info, io.BytesIO(result['pages'][sha]))
    files = {'pages.tar': buf.getvalue(), 'rows.csv.gz': _csv_gz(result['rows']),
             'plan.json': (json.dumps(pilot_plan, ensure_ascii=False, indent=1, sort_keys=True) + '\n').encode('utf-8')}
    for n, b in files.items():
        (out / n).write_bytes(b)
    man = {'contract': CONTRACT, **meta, 'rows': len(result['rows']), 'pages': len(result['pages']),
           'files': {n: hashlib.sha256(b).hexdigest() for n, b in files.items()}}
    (out / 'manifest.json').write_text(json.dumps(man, ensure_ascii=False, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    return man


def write_report(root: str | Path, run_name: str) -> dict[str, Any]:
    """Args: arrel i execució. Returns: resum de l'informe escrit a la carpeta de l'execució (`report.md`, `report.json`)."""
    d = Path(root) / BASE_DIR / run_name
    man = json.loads((d / 'manifest.json').read_text(encoding='utf-8'))
    pp = json.loads((d / 'plan.json').read_text(encoding='utf-8'))
    rows = f1.read_candidates(d / 'rows.csv.gz')
    m = metrics(rows, pp['pool_sizes'])
    rank = ranking(m)
    base = osm_baseline(root)
    meta = {'run': run_name, 'started_at': man.get('started_at', ''), 'finished_at': man.get('finished_at', '')}
    rep = {'contract': CONTRACT, 'metrics': m, 'ranking_before': list(SOURCES), 'ranking_after': rank, 'osm_baseline': base}
    (d / 'report.json').write_text(json.dumps(rep, ensure_ascii=False, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    (d / 'report.md').write_text(report_md(pp, m, rank, base, meta), encoding='utf-8')
    return rep


def check(root: str | Path = '.', run_name: str | None = None) -> dict[str, Any]:
    """Args: arrel i execució (per defecte, la darrera `run_*`). Returns: SUCCESS si els fitxers casen amb el manifest i la
    custòdia, cada veredicte es refà igual sobre la pàgina custodiada i l'informe es torna a calcular idèntic; HOLD sense
    execució; REJECT amb les troballes."""
    root = Path(root)
    base = root / BASE_DIR
    runs = sorted(p.name for p in base.iterdir() if p.is_dir() and p.name.startswith('run_')) if base.is_dir() else []
    if not runs:
        return make_result('HOLD', reason='NO_PILOT_RUN_YET')
    d = base / (run_name or runs[-1])
    try:
        man = json.loads((d / 'manifest.json').read_text(encoding='utf-8'))
        pp = json.loads((d / 'plan.json').read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return make_result('REJECT', reason='MANIFEST_UNREADABLE', meta={'error': type(exc).__name__})
    findings = [f'SHA_{n}' for n, s in man['files'].items() if not (d / n).is_file() or hashlib.sha256((d / n).read_bytes()).hexdigest() != s]
    rec_path = root / CUSTODY_RECORD
    if rec_path.is_file():
        rec = {i['dest']: i['sha256'] for i in json.loads(rec_path.read_text(encoding='utf-8'))['items']}
        for n in list(man['files']) + ['manifest.json']:
            if rec.get((d / n).relative_to(root).as_posix()) != hashlib.sha256((d / n).read_bytes()).hexdigest():
                findings.append(f'FORA_DE_CUSTODIA_{n}')
    else:
        findings.append('SENSE_REGISTRE_DE_CUSTODIA')
    if findings:
        return make_result('REJECT', reason='PILOT_CUSTODY_INVALID', meta={'findings': findings})
    with tarfile.open(d / 'pages.tar') as t:
        pages = {m.name.removeprefix('pages/'): t.extractfile(m).read() for m in t.getmembers() if m.isfile()}
    terms = [tuple(t) for t in man['terms']]
    rows = f1.read_candidates(d / 'rows.csv.gz')
    for r in rows:
        if r['home_sha256']:
            raw = pages.get(r['home_sha256'])
            if raw is None or hashlib.sha256(raw).hexdigest() != r['home_sha256'] or pf.decide(pf.analyze(raw, r['host'], terms))['verdict'] != r['verdict']:
                findings.append(f"VEREDICTE_{r['country']}_{r['domain_key']}")
    expected = {cc: {s: [c['domain_key'] for c in v] for s, v in dd.items()} for cc, dd in pp['samples'].items()}
    got: dict[str, dict[str, list[str]]] = {cc: {s: [] for s in SOURCES} for cc in pp['countries']}
    for r in rows:
        got[r['country']][r['source']].append(r['domain_key'])
    if got != expected:
        findings.append('MOSTRA_DIFERENT_DEL_PLA')
    m = metrics(rows, pp['pool_sizes'])
    rep_path = d / 'report.json'
    if rep_path.is_file():
        rep = json.loads(rep_path.read_text(encoding='utf-8'))
        if rep.get('metrics') != json.loads(json.dumps(m)) or rep.get('ranking_after') != ranking(m):
            findings.append('INFORME_DIFERENT')
    else:
        findings.append('SENSE_INFORME')
    data = {'run': d.name, 'rows': len(rows), 'pages': len(pages), 'ranking_after': ranking(m),
            'passa': {cc: {s: v['passa'] for s, v in dd.items() if v['sample']} for cc, dd in m.items()}}
    if findings:
        return make_result('REJECT', reason='PILOT_INVALID', meta={'findings': findings[:50], **data})
    return make_result('SUCCESS', data=data)
