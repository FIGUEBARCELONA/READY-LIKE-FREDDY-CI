"""Eina F1 de la descoberta v2 (N-18, contracte RLF-F1-CANDIDATES/1.0, D-111-06).

Filtra l'índex de hosts de Common Crawl (N-16) amb el diccionari de termes de segona mà (N-17): un host és candidat si el
seu nom, sense el sufix públic, conté una forma de host d'un terme de les llengües del país del TLD (o de totes, per a `.eu`
i els TLD genèrics). Els candidats es deduplicuen pel domini registrable (o pel host, si el terme només hi és al subdomini) i
s'escriuen per país en CSV.gz reproduïble, amb un manifest que lliga el crawl, la versió del diccionari i els SHA-256.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import re
import sys
from pathlib import Path
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared.rlf_core.exit_contract import make_result  # noqa: E402
from tools import second_hand_terms as sht  # noqa: E402

CONTRACT = 'RLF-F1-CANDIDATES/1.0'
BASE_DIR = Path('data/sources/f1_candidates')
CUSTODY_RECORD = Path('data/custody/ingest_lot136_f1_candidates.json')
CUSTODY_RECORD_GENERIC = Path('data/custody/ingest_lot136_f1_generic.json')
GENERIC_DIR = 'generic'
CC_OF_TLD = {'gr': 'GR', **{c.lower(): c for c in sht.OFFICIAL if c != 'GR'}}
# Sufixos de segon nivell usats als ccTLD de la UE (llista mínima explícita; sense dependència de la Public Suffix List).
SUFFIX2 = ('co.at', 'or.at', 'com.bg', 'com.cy', 'com.ee', 'com.es', 'nom.es', 'org.es', 'com.gr', 'com.hr', 'co.hu',
           'com.lv', 'com.mt', 'com.pl', 'net.pl', 'org.pl', 'com.pt', 'org.pt', 'com.ro', 'org.ro')
GENERIC_TLDS = ('com', 'net', 'org', 'info', 'biz', 'shop', 'store', 'online', 'site', 'co', 'boutique', 'fashion', 'clothing',
                'style', 'me')
FIELDS = ('domain_key', 'host', 'tld', 'country', 'hosts_n', 'matched_forms', 'best_precision', 'match_scope', 'fetch_200_sum',
          'hcrank10_max')
RANK = {p: i for i, p in enumerate(sht.PRECISION)}
DIGRAPH = {'ä': 'ae', 'ö': 'oe', 'ü': 'ue', 'å': 'aa'}  # grafia habitual als noms de domini (troedel, loppemarked…)


def _sha(path: Path) -> str:
    """Args: fitxer. Returns: SHA-256 hexadecimal per blocs."""
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def split_host(host: str) -> tuple[list[str], str, str]:
    """Args: nom de host. Returns: (etiquetes abans del domini registrable, etiqueta registrable, sufix públic)."""
    labels = [l for l in host.lower().strip('.').split('.') if l]
    n = 2 if len(labels) >= 3 and '.'.join(labels[-2:]) in SUFFIX2 else 1
    suffix = '.'.join(labels[-n:])
    rest = labels[:-n]
    if not rest:
        return [], '', suffix
    return rest[:-1], rest[-1], suffix


def _label_text(label: str) -> str:
    """Args: etiqueta DNS. Returns: text normalitzat per comparar (IDN descodificat, forma de host i sense guions); una
    etiqueta `xn--` que no es pot descodificar es compara tal com és."""
    text = label
    if label.startswith('xn--'):
        try:
            text = label.encode('ascii').decode('idna')
        except UnicodeError:
            text = label
    return sht.host_form(text).replace('-', '')


def match(host: str, forms: dict[str, str]) -> tuple[list[str], str]:
    """Args: host i formes de terme sense guions {forma: precisió}. Returns: (formes trobades ordenades, àmbit 'DOMINI' si alguna és a
    l'etiqueta registrable o 'SUBDOMINI' si només n'hi ha als subdominis; llista buida i '' si no n'hi ha cap)."""
    subs, reg, _ = split_host(host)
    if not reg:
        return [], ''
    reg_t = _label_text(reg)
    sub_t = ''.join(_label_text(s) for s in subs if s != 'www')
    in_reg = sorted(f for f in forms if f in reg_t)
    if in_reg:
        return in_reg, 'DOMINI'
    in_sub = sorted(f for f in forms if f in sub_t)
    return (in_sub, 'SUBDOMINI') if in_sub else ([], '')


def forms_for_tld(tld: str, root: str | Path = '.', min_precision: str = 'MITJANA') -> dict[str, str]:
    """Args: TLD, arrel i precisió mínima. Returns: {forma de host: millor precisió}; per a un ccTLD, les llengües del país i
    l'anglès; per a `.eu` i els genèrics, totes les llengües del diccionari. Les formes es comparen sense guions i
    s'hi afegeix la variant amb ä→ae, ö→oe, ü→ue i å→aa."""
    p = sht.latest(root)
    if p is None:
        raise FileNotFoundError('diccionari absent')
    d = json.loads(p.read_text(encoding='utf-8'))
    if tld in CC_OF_TLD:
        cc = CC_OF_TLD[tld]
        langs = list(sht.OFFICIAL[cc]) + list(sht.REGIONAL.get(cc, ())) + ['en']
    else:
        langs = sorted(d['languages'])
    out: dict[str, str] = {}
    for l in langs:
        for t in d['languages'].get(l, {}).get('terms', []):
            if RANK[t['precision']] > RANK[min_precision]:
                continue
            variants = {t['host_form'].replace('-', '')}
            if t.get('translit') is None:
                variants.add(sht.host_form(''.join(DIGRAPH.get(ch, ch) for ch in t['term'].lower())).replace('-', ''))
            for f in variants:
                if f and (f not in out or RANK[t['precision']] < RANK[out[f]]):
                    out[f] = t['precision']
    return out


def prefilter_pattern(forms: dict[str, str]) -> str:
    """Args: formes sense guions. Returns: expressió regular que detecta, sobre el host en minúscules i sense guions, qualsevol
    forma o una etiqueta IDN (`xn--` s'escriu `xn` després de treure els guions); és un filtre previ i `match()` decideix."""
    alts = sorted({re.escape(f) for f in forms} | {'xn'}, key=lambda x: (-len(x), x))
    return '|'.join(alts)


def build(rows: Iterable[dict[str, str]], tld: str, forms: dict[str, str]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Args: files de l'índex (surt_host_name, host, fetch_200, hcrank10), TLD i formes. Returns: (candidats deduplicats i
    ordenats per domain_key, recomptes {hosts_scanned, hosts_matched, candidates})."""
    country = CC_OF_TLD.get(tld, 'EU' if tld == 'eu' else 'GENERIC')
    acc: dict[str, dict[str, Any]] = {}
    scanned = matched = 0
    for r in rows:
        scanned += 1
        host = r['host']
        found, scope = match(host, forms)
        if not found:
            continue
        matched += 1
        subs, reg, suffix = split_host(host)
        domain = f'{reg}.{suffix}'
        key = domain if scope == 'DOMINI' else host
        f200 = int(r.get('fetch_200') or 0)
        hc = float(r.get('hcrank10') or 0.0)
        c = acc.get(key)
        prefer = host in (domain, f'www.{domain}')
        if c is None:
            acc[key] = {'domain_key': key, 'host': host, 'tld': tld, 'country': country, 'hosts_n': 1, 'forms': set(found),
                        'match_scope': scope, 'fetch_200_sum': f200, 'hcrank10_max': hc, '_pref': prefer, '_f200': f200}
            continue
        c['hosts_n'] += 1
        c['forms'].update(found)
        c['fetch_200_sum'] += f200
        c['hcrank10_max'] = max(c['hcrank10_max'], hc)
        if (prefer, f200, -len(host)) > (c['_pref'], c['_f200'], -len(c['host'])):
            c['host'], c['_pref'], c['_f200'] = host, prefer, f200
    out = []
    for key in sorted(acc):
        c = acc[key]
        forms_sorted = sorted(c['forms'])
        out.append({'domain_key': key, 'host': c['host'], 'tld': tld, 'country': country, 'hosts_n': c['hosts_n'],
                    'matched_forms': ';'.join(forms_sorted), 'best_precision': min((forms[f] for f in forms_sorted), key=RANK.get),
                    'match_scope': c['match_scope'], 'fetch_200_sum': c['fetch_200_sum'], 'hcrank10_max': round(c['hcrank10_max'], 6)})
    return out, {'hosts_scanned': scanned, 'hosts_matched': matched, 'candidates': len(out)}


def write_csv_gz(path: Path, rows: list[dict[str, Any]]) -> str:
    """Args: camí i candidats. Returns: SHA-256 del CSV.gz escrit de manera reproduïble (gzip sense data ni nom)."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=FIELDS, lineterminator='\n')
    w.writeheader()
    w.writerows(rows)
    raw = io.BytesIO()
    with gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0, compresslevel=9) as g:
        g.write(buf.getvalue().encode('utf-8'))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw.getvalue())
    return hashlib.sha256(raw.getvalue()).hexdigest()


def read_candidates(path: str | Path) -> list[dict[str, str]]:
    """Args: fitxer CSV.gz de candidats. Returns: files com a diccionaris de text."""
    with gzip.open(path, 'rt', encoding='utf-8', newline='') as f:
        return list(csv.DictReader(f))


def _check_set(root: Path, d: Path, files: dict[str, Any], record: Path) -> tuple[list[str], int]:
    """Args: arrel, carpeta, entrades {fitxer: {sha256, candidates}} d'un manifest i registre de custòdia. Returns: (troballes,
    candidats llegits) comprovant SHA-256, custòdia, recompte i que cada candidat contingui les formes declarades."""
    findings: list[str] = []
    rec = {}
    if (root / record).is_file():
        rec = {i['dest']: i['sha256'] for i in json.loads((root / record).read_text(encoding='utf-8'))['items']}
    else:
        findings.append(f'SENSE_REGISTRE_DE_CUSTODIA_{record.name}')
    total = 0
    for name, meta in sorted(files.items()):
        f = d / name
        if not f.is_file():
            findings.append(f'FALTA_{name}')
            continue
        sha = _sha(f)
        if sha != meta.get('sha256'):
            findings.append(f'SHA_{name}')
        if rec and rec.get(f.relative_to(root).as_posix()) != sha:
            findings.append(f'FORA_DE_CUSTODIA_{name}')
        rows = read_candidates(f)
        if len(rows) != meta.get('candidates'):
            findings.append(f'RECOMPTE_{name}')
        for r in rows:
            subs, reg, _ = split_host(r['host'])
            text = _label_text(reg) + ''.join(_label_text(x) for x in subs if x != 'www')
            if not all(x in text for x in r['matched_forms'].split(';')):
                findings.append(f'FORMA_NO_PRESENT_{name}:{r["domain_key"]}')
                break
        total += len(rows)
    return findings, total


def check(root: str | Path = '.', crawl: str | None = None) -> dict[str, Any]:
    """Args: arrel i crawl (per defecte, el més recent). Returns: SUCCESS si hi ha un fitxer per a cada país dels 27 i per a
    `.eu`, cada fitxer (i, si hi són, els dels TLD genèrics a `generic/`) casa amb el SHA-256 i el recompte del seu manifest
    i del registre de custòdia, i cada candidat conté realment les formes declarades; HOLD si encara no hi ha candidats;
    REJECT amb les troballes altrament."""
    root = Path(root)
    base = root / BASE_DIR
    crawls = sorted(p.name for p in base.iterdir() if p.is_dir()) if base.is_dir() else []
    if not crawls:
        return make_result('HOLD', reason='NO_CANDIDATES_YET')
    d = base / (crawl or crawls[-1])
    try:
        man = json.loads((d / 'manifest.json').read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return make_result('REJECT', reason='MANIFEST_UNREADABLE', meta={'error': type(exc).__name__})
    files = man.get('files') or {}
    findings = [f'FALTA_PAIS_{cc}' for cc in list(sht.OFFICIAL) + ['EU'] if f'candidates_{cc}.csv.gz' not in files]
    fs, total = _check_set(root, d, files, CUSTODY_RECORD)
    findings += fs
    if (root / CUSTODY_RECORD).is_file():
        rec = {i['dest']: i['sha256'] for i in json.loads((root / CUSTODY_RECORD).read_text(encoding='utf-8'))['items']}
        if rec.get((d / 'manifest.json').relative_to(root).as_posix()) != _sha(d / 'manifest.json'):
            findings.append('MANIFEST_FORA_DE_CUSTODIA')
    g = d / GENERIC_DIR
    generic_total = None
    if (g / 'manifest_generic.json').is_file():
        gm = json.loads((g / 'manifest_generic.json').read_text(encoding='utf-8'))
        fs, generic_total = _check_set(root, g, gm.get('outputs') or {}, CUSTODY_RECORD_GENERIC)
        findings += [f'GENERIC:{x}' for x in fs]
    data = {'crawl': man.get('crawl'), 'dictionary': man.get('dictionary'), 'files': len(files), 'candidates': total,
            'generic_candidates': generic_total,
            'by_country': {k.removeprefix('candidates_').removesuffix('.csv.gz'): v.get('candidates') for k, v in sorted(files.items())}}
    if findings:
        return make_result('REJECT', reason='F1_CANDIDATES_INVALID', meta={'findings': findings[:50], **data})
    return make_result('SUCCESS', data=data)
