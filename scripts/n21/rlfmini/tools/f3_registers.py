"""Eina F3 de la descoberta v2: registres mercantils oberts (N-21, contracte RLF-F3-REGISTERS/1.0, D-111-06, D-139-01).

Llegeix els registres del catàleg N-15 que tenen descàrrega oberta, sense alta i amb activitat econòmica, i en treu els
subjectes actius l'activitat principal dels quals és NACE 47.79 (comerç al detall de béns de segona mà) o 47.91 (venda a
distància). Cada registre porta la identitat legal i l'adreça del domicili (cap a S01 i S02) i el SHA-256 del fitxer
d'origen. Els registres es llegeixen al runner (fitxers de centenars de MB) i s'escriuen en CSV.gz reproduïble amb un
manifest; a l'arbre s'enllacen amb els candidats F1/F2 pel nom (pista, no identitat verificada) i `check()` ho torna a
comprovar tot.

Regles de lectura (D-139-01):
- CZ (ČSÚ, RES): subjectes sense data d'extinció (`DDATZAN` buit) amb activitat principal NACE Rev. 2 4779*/4791* o,
  si no, CZ-NACE 2025 4779*. Les activitats secundàries (`res_pf_nace.csv`) no s'usen.
- EE (RIK): subjectes en estat `R` (inscrits) l'informe anual més recent dels quals declara com a activitat principal
  (`põhitegevusala = jah`) un codi EMTAK 2008 4779*/4791* o EMTAK 2025 4779*.
- En NACE Rev. 2.1 (2025) el 47.91 ja no és venda a distància sinó intermediació; per això només s'hi accepta el 47.79.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import re
import sys
import unicodedata
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared.rlf_core.exit_contract import make_result  # noqa: E402
from tools import f1_hosts as f1  # noqa: E402

CONTRACT = 'RLF-F3-REGISTERS/1.0'
LINKS_CONTRACT = 'RLF-F3-LINKS/1.0'
BASE_DIR = Path('data/sources/f3_registers')
CUSTODY_RECORD = Path('data/custody/ingest_lot139_f3_registers.json')
F2_DIR = Path('data/sources/f2_candidates')
REV2 = ('4779', '4791')
REV21 = ('4779',)
MIN_KEY = 5
FIELDS = ('country', 'register', 'register_id', 'legal_name', 'legal_form', 'nace_code', 'nace_scheme', 'nace_class',
          'address', 'postcode', 'locality', 'registered_on', 'source_label', 'source_sha256')
LINK_FIELDS = ('country', 'register_id', 'legal_name', 'nace_class', 'name_key', 'host', 'domain_key', 'candidate_source',
               'candidate_file', 'match', 'status')
SOURCES: dict[str, dict[str, Any]] = {
    'CZ': {'register': 'Registr ekonomických subjektů (RES)', 'authority': 'Český statistický úřad (ČSÚ)',
           'licence': 'CC BY 4.0 (Podmínky pro využívání a další zveřejňování statistických údajů ČSÚ)',
           'attribution': 'Zdroj: Český statistický úřad; dades derivades (filtre NACE), no són estadística oficial',
           'res_data': 'https://opendata.csu.gov.cz/soubory/od/od_org03/res_data.csv'},
    'EE': {'register': 'e-Äriregister', 'authority': 'Registrite ja Infosüsteemide Keskus (RIK)', 'licence': 'CC BY 4.0',
           'attribution': 'Allikas: Registrite ja Infosüsteemide Keskus (e-Äriregister); dades derivades (filtre EMTAK)',
           'page': 'https://avaandmed.ariregister.rik.ee/en/downloading-open-data',
           'links': {'lihtandmed': 'lihtandmed.csv.zip', 'reports': '1.aruannete_yldandmed', 'emtak': '2.EMTAK_myygitulu'}},
    'FR': {'register': 'Répertoire Sirene (fichiers stock)', 'authority': 'Insee', 'licence': 'Licence Ouverte 2.0',
           'api': 'https://www.data.gouv.fr/api/1/datasets/base-sirene-des-entreprises-et-de-leurs-etablissements-siren-siret/',
           'titles': ('Sirene : Fichier StockEtablissement - ', 'Sirene : Fichier StockUniteLegale - ')},
    'IE': {'register': 'Company Records (CRO Open Data)', 'authority': 'Companies Registration Office', 'licence': 'CC BY 4.0',
           'url': 'https://opendata.cro.ie/dataset/bf6f837d-0946-4c14-9a99-82cd6980c121/resource/3fef41bc-b8f4-4b10-8434-ce51c29b1bba/download/companies.csv.zip'},
}
# Formes jurídiques que no formen part del nom per comparar-lo amb un domini (CZ i EE; text ja sense accents).
LEGAL_FORMS = re.compile(r'\b(spol s r o|s r o|sro|v o s|k s|a s|z s|o p s|z u|ou|as|mtu|tu|uu|fie|sa|ltd)\b')


def nace_class(code: str, scheme: str) -> str | None:
    """Args: codi d'activitat i esquema ('REV2' o 'REV21'). Returns: '47.79', '47.91' o None."""
    c = (code or '').replace('.', '').strip()
    prefixes = REV2 if scheme == 'REV2' else REV21
    for p in prefixes:
        if c.startswith(p):
            return f'{p[:2]}.{p[2:]}'
    return None


def _iso(d: str) -> str:
    """Args: data 'AAAA-MM-DD' o 'DD.MM.AAAA'. Returns: data ISO o el text original si no té cap d'aquests formats."""
    d = (d or '').strip()
    for fmt in ('%Y-%m-%d', '%d.%m.%Y'):
        try:
            return datetime.strptime(d, fmt).date().isoformat()
        except ValueError:
            continue
    return d


def cz_records(lines: Iterable[str], source_sha256: str) -> Iterator[dict[str, str]]:
    """Args: línies de `res_data.csv` (amb capçalera) i el seu SHA-256. Returns: registres F3 dels subjectes actius amb
    activitat principal 47.79/47.91 (Rev. 2) o 47.79 (2025)."""
    for r in csv.DictReader(lines):
        if (r.get('DDATZAN') or '').strip() or not (r.get('FIRMA') or '').strip():
            continue
        code, scheme = r.get('NACE') or '', 'REV2'
        cls = nace_class(code, scheme)
        if cls is None:
            code, scheme = r.get('NACE2025') or '', 'REV21'
            cls = nace_class(code, scheme)
        if cls is None:
            continue
        house = '/'.join(x for x in ((r.get('CDOM') or '').strip(), (r.get('COR') or '').strip()) if x)
        street = (r.get('ULICE_TEXT') or '').strip() or (r.get('COBCE_TEXT') or '').strip()
        place = ' '.join(x for x in ((r.get('PSC') or '').strip(), (r.get('OBEC_TEXT') or '').strip()) if x)
        address = ', '.join(x for x in (' '.join(x for x in (street, house) if x), place) if x)
        if not (r.get('KODADM') or '').strip() and (r.get('TEXTADR') or '').strip():
            address = r['TEXTADR'].strip()  # sense codi d'adreça RÚIAN, el registre dona l'adreça en text
        yield {'country': 'CZ', 'register': 'RES', 'register_id': r['ICO'].strip(), 'legal_name': r['FIRMA'].strip(),
               'legal_form': f"ČSÚ-149:{(r.get('ROSFORMA') or '').strip()}" if (r.get('ROSFORMA') or '').strip() else '', 'nace_code': code.strip(),
               'nace_scheme': 'CZ-NACE Rev. 2' if scheme == 'REV2' else 'CZ-NACE 2025', 'nace_class': cls,
               'address': address, 'postcode': (r.get('PSC') or '').strip(),
               'locality': (r.get('OBEC_TEXT') or '').strip(), 'registered_on': _iso(r.get('DDATVZN') or ''),
               'source_label': 'CZ:res_data.csv', 'source_sha256': source_sha256}


def _ee_scheme(version: str) -> str:
    """Args: versió EMTAK del fitxer. Returns: 'REV21' per a EMTAK 2025 i 'REV2' per a EMTAK 2008 (o sense versió)."""
    return 'REV21' if '2025' in (version or '') else 'REV2'


def ee_selection(report_rows: Iterable[dict[str, str]], emtak_rows: Iterable[dict[str, str]]) -> dict[str, dict[str, str]]:
    """Args: files dels informes anuals (report_id, registrikood, aruandeaasta, period_end) i dels ingressos per EMTAK.
    Returns: {registrikood: {nace_code, nace_scheme, nace_class, report_id, year}} per als subjectes l'informe més recent
    dels quals té activitat principal 47.79/47.91."""
    main: dict[str, list[tuple[str, str]]] = {}
    for r in emtak_rows:
        if (r.get('põhitegevusala') or '').strip().lower() == 'jah':
            main.setdefault(r['report_id'].strip(), []).append(((r.get('emtak') or '').strip(), (r.get('emtak_version') or '').strip()))
    latest: dict[str, tuple[int, str, int, str]] = {}
    for r in report_rows:
        reg, rid = (r.get('registrikood') or '').strip(), (r.get('report_id') or '').strip()
        if not reg or not rid.isdigit():
            continue
        year = int(r['aruandeaasta']) if (r.get('aruandeaasta') or '').strip().isdigit() else 0
        key = (year, _iso(r.get('period_end') or ''), int(rid), rid)
        if reg not in latest or key > latest[reg]:
            latest[reg] = key
    out: dict[str, dict[str, str]] = {}
    for reg, (year, _, _, rid) in latest.items():
        for code, version in sorted(main.get(rid, [])):
            scheme = _ee_scheme(version)
            cls = nace_class(code, scheme)
            if cls:
                out[reg] = {'nace_code': code, 'nace_scheme': version or 'EMTAK 2008', 'nace_class': cls, 'report_id': rid,
                            'year': str(year)}
                break
    return out


def _ee_locality(ehak_text: str) -> str:
    """Args: text EHAK ('Pirita linnaosa, Tallinn, Harju maakond'). Returns: el municipi (component abans del comtat)."""
    parts = [p.strip() for p in (ehak_text or '').split(',') if p.strip()]
    if parts and parts[-1].endswith('maakond'):
        parts = parts[:-1]
    return parts[-1] if parts else ''


def ee_records(basic_rows: Iterable[dict[str, str]], selection: dict[str, dict[str, str]], source_sha256: str) -> Iterator[dict[str, str]]:
    """Args: files de `ettevotja_rekvisiidid__lihtandmed.csv`, selecció de `ee_selection` i SHA-256 del fitxer bàsic.
    Returns: registres F3 dels subjectes inscrits (estat R) seleccionats."""
    for r in basic_rows:
        reg = (r.get('ariregistri_kood') or '').strip()
        if reg not in selection or (r.get('ettevotja_staatus') or '').strip() != 'R' or not (r.get('nimi') or '').strip():
            continue
        s = selection[reg]
        address = (r.get('ads_normaliseeritud_taisaadress') or '').strip() or ', '.join(
            x for x in ((r.get('asukoht_ettevotja_aadressis') or '').strip(), (r.get('asukoha_ehak_tekstina') or '').strip()) if x)
        yield {'country': 'EE', 'register': 'e-Äriregister', 'register_id': reg, 'legal_name': r['nimi'].strip(),
               'legal_form': (r.get('ettevotja_oiguslik_vorm') or '').strip(), 'nace_code': s['nace_code'],
               'nace_scheme': s['nace_scheme'], 'nace_class': s['nace_class'], 'address': address,
               'postcode': (r.get('indeks_ettevotja_aadressis') or '').strip(),
               'locality': _ee_locality(r.get('asukoha_ehak_tekstina') or ''),
               'registered_on': _iso(r.get('ettevotja_esmakande_kpv') or ''),
               'source_label': f"EE:lihtandmed.csv+report_id {s['report_id']} ({s['year']})", 'source_sha256': source_sha256}


def zip_csv_rows(path: str | Path, delimiter: str = ';') -> Iterator[dict[str, str]]:
    """Args: ZIP amb un sol CSV (UTF-8, amb BOM o sense) i delimitador. Returns: files com a diccionaris."""
    with zipfile.ZipFile(path) as z:
        members = [i for i in z.infolist() if i.filename.lower().endswith('.csv')]
        if len(members) != 1:
            raise ValueError(f'ZIP_AMB_{len(members)}_CSV')
        with z.open(members[0]) as f:
            yield from csv.DictReader(io.TextIOWrapper(f, encoding='utf-8-sig', newline=''), delimiter=delimiter)


def sha256_file(path: str | Path) -> str:
    """Args: fitxer. Returns: SHA-256 calculat per blocs."""
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def build_country(country: str, files: dict[str, Path]) -> list[dict[str, str]]:
    """Args: país ('CZ' o 'EE') i fitxers d'origen descarregats ({'res_data'} o {'lihtandmed', 'reports', 'emtak'}).
    Returns: registres F3 ordenats per identificador."""
    if country == 'CZ':
        with open(files['res_data'], encoding='utf-8-sig', newline='') as f:
            rows = list(cz_records(f, sha256_file(files['res_data'])))
    elif country == 'EE':
        sel = ee_selection(zip_csv_rows(files['reports']), zip_csv_rows(files['emtak']))
        rows = list(ee_records(zip_csv_rows(files['lihtandmed']), sel, sha256_file(files['lihtandmed'])))
    else:
        raise ValueError(f'PAIS_SENSE_LECTOR_{country}')
    return sorted(rows, key=lambda r: r['register_id'])


def _write_csv_gz(path: Path, fields: tuple[str, ...], rows: list[dict[str, str]]) -> str:
    """Args: destí, camps i files. Returns: SHA-256 del CSV.gz escrit de manera reproduïble (mtime 0)."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, lineterminator='\n')
    w.writeheader()
    w.writerows(rows)
    with open(path, 'wb') as raw, gzip.GzipFile(filename='', fileobj=raw, mode='wb', mtime=0) as gz:
        gz.write(buf.getvalue().encode('utf-8'))
    return sha256_file(path)


def read_csv_gz(path: str | Path) -> list[dict[str, str]]:
    """Args: fitxer CSV.gz. Returns: files com a diccionaris."""
    with gzip.open(path, 'rt', encoding='utf-8', newline='') as f:
        return list(csv.DictReader(f))


def summary(rows: list[dict[str, str]]) -> dict[str, Any]:
    """Args: registres d'un país. Returns: recompte total, per classe NACE i per esquema."""
    by_class: dict[str, int] = {}
    by_scheme: dict[str, int] = {}
    for r in rows:
        by_class[r['nace_class']] = by_class.get(r['nace_class'], 0) + 1
        by_scheme[r['nace_scheme']] = by_scheme.get(r['nace_scheme'], 0) + 1
    return {'records': len(rows), 'by_class': dict(sorted(by_class.items())), 'by_scheme': dict(sorted(by_scheme.items()))}


def write_outputs(out_dir: str | Path, records: dict[str, list[dict[str, str]]], access: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
    """Args: carpeta de sortida, registres per país, resultat d'accés per país i metadades de l'execució. Returns: manifest
    escrit a `manifest.json` (fitxers amb SHA-256, recomptes i accés)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    files, countries = {}, {}
    for cc in sorted(records):
        name = f'records_{cc}.csv.gz'
        files[name] = _write_csv_gz(out / name, FIELDS, records[cc])
        countries[cc] = summary(records[cc])
    man = {'contract': CONTRACT, **meta, 'files': files, 'countries': countries, 'access': access,
           'sources': {cc: {k: v for k, v in SOURCES[cc].items() if k in ('register', 'authority', 'licence', 'attribution')}
                       for cc in SOURCES}}
    (out / 'manifest.json').write_text(json.dumps(man, ensure_ascii=False, indent=1, sort_keys=True), encoding='utf-8')
    return man


def name_key(text: str) -> str:
    """Args: nom legal o etiqueta de domini (IDN descodificat). Returns: clau de comparació sense accents, sense formes
    jurídiques i només amb lletres i xifres."""
    t = unicodedata.normalize('NFKD', text or '').encode('ascii', 'ignore').decode('ascii').lower()
    t = re.sub(r'[^a-z0-9]+', ' ', t)
    t = LEGAL_FORMS.sub(' ', t)
    return re.sub(r'[^a-z0-9]', '', t)


def host_key(domain_key: str) -> str:
    """Args: domini registrable. Returns: clau de la seva etiqueta registrable (IDN descodificat)."""
    _, label, _ = f1.split_host(domain_key)
    if label.startswith('xn--'):
        try:
            label = label.encode('ascii').decode('idna')
        except UnicodeError:
            return name_key(label)
    return name_key(label)


def candidate_index(root: str | Path, country: str) -> dict[str, list[dict[str, str]]]:
    """Args: arrel i país. Returns: {clau: [candidats]} amb els candidats F1 del ccTLD del país, de `.eu` i dels TLD
    genèrics, i els candidats F2 amb TLD del país, `.eu` o genèric."""
    root = Path(root)
    idx: dict[str, list[dict[str, str]]] = {}
    tld = country.lower()
    crawls = sorted(p for p in (root / f1.BASE_DIR).iterdir() if p.is_dir()) if (root / f1.BASE_DIR).is_dir() else []
    paths: list[tuple[str, Path]] = []
    if crawls:
        c = crawls[-1]
        paths += [('F1', c / f'candidates_{country}.csv.gz'), ('F1', c / 'candidates_EU.csv.gz')]
        paths += [('F1', p) for p in sorted((c / f1.GENERIC_DIR).glob('candidates_GENERIC_*.csv.gz'))]
    runs = sorted(p for p in (root / F2_DIR).iterdir() if p.is_dir()) if (root / F2_DIR).is_dir() else []
    if runs:
        paths.append(('F2', runs[-1] / 'candidates.csv.gz'))
    for source, p in paths:
        if not p.is_file():
            continue
        for r in read_csv_gz(p):
            if source == 'F2' and r.get('tld') not in (tld, 'eu', *f1.GENERIC_TLDS):
                continue
            k = host_key(r['domain_key'])
            if len(k) >= MIN_KEY:
                idx.setdefault(k, []).append({'host': r['host'], 'domain_key': r['domain_key'], 'candidate_source': source,
                                              'candidate_file': p.relative_to(root).as_posix()})
    return idx


def build_links(root: str | Path, records: dict[str, list[dict[str, str]]]) -> list[dict[str, str]]:
    """Args: arrel i registres per país. Returns: enllaços registre→candidat quan la clau del nom legal és igual a la de
    l'etiqueta del domini (pista NOM_EXACTE, no és una identitat verificada)."""
    links = []
    for cc in sorted(records):
        idx = candidate_index(root, cc)
        for r in records[cc]:
            k = name_key(r['legal_name'])
            if len(k) < MIN_KEY:
                continue
            for c in idx.get(k, []):
                links.append({'country': cc, 'register_id': r['register_id'], 'legal_name': r['legal_name'],
                              'nace_class': r['nace_class'], 'name_key': k, **c, 'match': 'NOM_EXACTE',
                              'status': 'PISTA_NO_VERIFICADA'})
    return sorted(links, key=lambda l: (l['country'], l['register_id'], l['candidate_source'], l['domain_key'], l['candidate_file']))


def write_links(root: str | Path, run: str) -> dict[str, Any]:
    """Args: arrel i execució. Returns: manifest dels enllaços (`links.csv.gz`, `links_manifest.json`) a la carpeta de
    l'execució."""
    d = Path(root) / BASE_DIR / run
    man = json.loads((d / 'manifest.json').read_text(encoding='utf-8'))
    records = {cc: read_csv_gz(d / f'records_{cc}.csv.gz') for cc in man['countries']}
    links = build_links(root, records)
    sha = _write_csv_gz(d / 'links.csv.gz', LINK_FIELDS, links)
    lm = {'contract': LINKS_CONTRACT, 'run': run, 'links': len(links), 'links_sha256': sha, 'min_key': MIN_KEY,
          'by_country': {cc: sum(1 for l in links if l['country'] == cc) for cc in sorted(records)},
          'by_source': {s: sum(1 for l in links if l['candidate_source'] == s) for s in ('F1', 'F2')},
          'records_linked': len({(l['country'], l['register_id']) for l in links})}
    (d / 'links_manifest.json').write_text(json.dumps(lm, ensure_ascii=False, indent=1, sort_keys=True), encoding='utf-8')
    return lm


def _record_findings(rows: list[dict[str, str]], cc: str) -> list[str]:
    """Args: registres d'un país i el país. Returns: troballes de format (camps, classe NACE coherent, duplicats)."""
    findings, seen = [], set()
    for r in rows:
        rid = r.get('register_id', '')
        if r.get('country') != cc or not rid or not r.get('legal_name') or not r.get('source_sha256'):
            findings.append(f'CAMPS_{cc}_{rid}')
        scheme = 'REV21' if '2025' in r.get('nace_scheme', '') else 'REV2'
        if nace_class(r.get('nace_code', ''), scheme) != r.get('nace_class'):
            findings.append(f'NACE_{cc}_{rid}')
        if rid in seen:
            findings.append(f'DUPLICAT_{cc}_{rid}')
        seen.add(rid)
    return findings


def check(root: str | Path = '.', run: str | None = None) -> dict[str, Any]:
    """Args: arrel i execució (per defecte, la darrera `run_*`). Returns: SUCCESS si els fitxers casen amb el manifest i
    amb el registre de custòdia, els registres compleixen les regles de D-139-01 i els enllaços es tornen a calcular
    idèntics; HOLD si no hi ha cap execució; REJECT amb les troballes altrament."""
    root = Path(root)
    base = root / BASE_DIR
    runs = sorted(p.name for p in base.iterdir() if p.is_dir() and p.name.startswith('run_')) if base.is_dir() else []
    if not runs:
        return make_result('HOLD', reason='NO_F3_RUN_YET')
    d = base / (run or runs[-1])
    try:
        man = json.loads((d / 'manifest.json').read_text(encoding='utf-8'))
        lm = json.loads((d / 'links_manifest.json').read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return make_result('REJECT', reason='MANIFEST_UNREADABLE', meta={'error': type(exc).__name__})
    findings: list[str] = []
    for name, sha in (man.get('files') or {}).items():
        if not (d / name).is_file() or sha256_file(d / name) != sha:
            findings.append(f'SHA_{name}')
    rec_path = root / CUSTODY_RECORD
    if rec_path.is_file():
        rec = {i['dest']: i['sha256'] for i in json.loads(rec_path.read_text(encoding='utf-8'))['items']}
        for name in list(man.get('files') or {}) + ['manifest.json']:
            if rec.get((d / name).relative_to(root).as_posix()) != sha256_file(d / name):
                findings.append(f'FORA_DE_CUSTODIA_{name}')
    else:
        findings.append('SENSE_REGISTRE_DE_CUSTODIA')
    if findings:
        return make_result('REJECT', reason='F3_CUSTODY_INVALID', meta={'findings': findings})
    records = {cc: read_csv_gz(d / f'records_{cc}.csv.gz') for cc in man.get('countries') or {}}
    for cc, rows in records.items():
        findings += _record_findings(rows, cc)
        if summary(rows) != man['countries'][cc]:
            findings.append(f'RECOMPTE_{cc}')
    links = build_links(root, records)
    if sha256_file(d / 'links.csv.gz') != lm.get('links_sha256') or len(links) != lm.get('links'):
        findings.append('ENLLACOS_SHA')
    elif read_csv_gz(d / 'links.csv.gz') != links:
        findings.append('ENLLACOS_DIFERENTS')
    data = {'run': d.name, 'countries': man.get('countries'), 'access': {cc: a.get('outcome') for cc, a in (man.get('access') or {}).items()},
            'links': lm.get('links'), 'records_linked': lm.get('records_linked')}
    if findings:
        return make_result('REJECT', reason='F3_REGISTERS_INVALID', meta={'findings': findings[:50], **data})
    return make_result('SUCCESS', data=data)
