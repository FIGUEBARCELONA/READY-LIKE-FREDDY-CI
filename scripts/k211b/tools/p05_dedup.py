"""P-05: deduplicació global de proveïdors per identitat jurídica corroborada (contracte RLF-P05-DEDUP/1.0, §3.4, §3.3.12,
D-111-11, D-147-02).

1. **Identificadors.** De les pàgines custodiades de cada botiga (avís legal i la resta de pàgines recollides, cada una
   verificada pel SHA-256 del seu nom) s'extreuen els NIF-IVA de la UE i els identificadors dels registres nacionals amb la
   seva etiqueta, i es normalitzen a una clau canònica per país. Quan el número nacional i el NIF-IVA són el mateix número
   oficial (BE, CZ, DK, ES, FI, IT, PL, SE, FR via SIREN), comparteixen clau.
2. **Corroboració.** `unique_global_key` només s'omple quan la identitat té una segona font independent: el registre
   mercantil oficial custodiat (F3: CZ i EE). Un identificador que només declara la botiga queda `DECLARADA` (sense clau,
   amb el dígit de control comprovat quan l'algorisme és oficial i conegut); sense cap identificador, `NO_RESOLTA`.
3. **Agrupació.** Les botigues que comparteixen un identificador s'agrupen (union-find): la mateixa empresa amb dos dominis
   compta una vegada. Un identificador compartit per més de `MAX_GROUP` hosts, o per hosts de països diferents del de
   l'identificador, és `CLAU_COMPARTIDA_SOSPITOSA` (p. ex. el NIF del proveïdor de la plataforma al peu de pàgina) i no fusiona.
4. **Propostes.** MinHash+LSH (datasketch) sobre el nom de l'host i els noms legals proposa possibles coincidències per a la
   revisió de l'agent (D-111-11); mai fusiona. Dues empreses amb el mateix nom i país però identificadors diferents són
   dues entitats (`COLLISIO_ALIES`).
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
from collections import defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared.rlf_core.exit_contract import make_result  # noqa: E402
from tools import p05_vies  # noqa: E402

CONTRACT = 'RLF-P05-DEDUP/1.0'
BASE_DIR = Path('data/sources/p05_dedup')
S01S12_DIR = Path('data/sources/s01_s12')
F3_DIR = Path('data/sources/f3_registers/run_lot139')
MAX_GROUP = 3
LSH_THRESHOLD = 0.6
VAT = re.compile(r'(?<![A-Z0-9])(ATU ?\d{8}|BE ?0?\d{3}[. ]?\d{3}[. ]?\d{3}|BG ?\d{9,10}|CY ?\d{8}[A-Z]|CZ ?\d{8,10}|'
                 r'DE ?\d{3} ?\d{3} ?\d{3}|DK ?\d{2} ?\d{2} ?\d{2} ?\d{2}|EE ?\d{9}|EL ?\d{9}|ES ?[A-Z0-9]\d{7}[A-Z0-9]|FI ?\d{8}|'
                 r'FR ?[0-9A-Z]{2} ?\d{3} ?\d{3} ?\d{3}|HR ?\d{11}|HU ?\d{8}|IE ?\d{7}[A-Z]{1,2}|IT ?\d{11}|LT ?\d{9,12}|LU ?\d{8}|'
                 r'LV ?\d{11}|MT ?\d{8}|NL ?\d{9} ?B ?\d{2}|PL ?\d{10}|PT ?\d{9}|RO ?\d{2,10}|SE ?\d{12}|SI ?\d{8}|SK ?\d{10})(?![A-Z0-9])')
NATIONAL = {  # país → [(tipus, expressió amb el número al grup 1)], sempre amb l'etiqueta oficial davant
    'AT': [('FN', r'\bFN\.?\s*:?\s*(\d{3,6}\s?[a-z])\b')],
    'BE': [('KBO', r'(?:ondernemingsnummer|KBO|BCE|num[ée]ro d.entreprise)\s*:?\s*(0?\d{3}[. ]?\d{3}[. ]?\d{3})')],
    'CZ': [('ICO', r'\bIČO?\s*:?\s*(\d{8})\b')],
    'SK': [('ICO', r'\bIČO\s*:?\s*(\d{8})\b')],
    'DK': [('CVR', r'\bCVR(?:-?nr\.?)?\s*:?\s*(\d{8})\b')],
    'EE': [('RK', r'registrikood\s*:?\s*(\d{8})\b')],
    'FI': [('YT', r'Y-tunnus\s*:?\s*(\d{7}-\d)\b')],
    'FR': [('SIREN', r'\bSIREN\s*:?\s*(\d{3}\s?\d{3}\s?\d{3})\b'), ('SIRET', r'\bSIRET\s*:?\s*(\d{3}\s?\d{3}\s?\d{3}\s?\d{5})\b')],
    'IT': [('PIVA', r'(?:P\.?\s?IVA|Partita IVA)\s*:?\s*(?:IT)?\s*(\d{11})\b')],
    'NL': [('KVK', r'\b(?:KvK|Kamer van Koophandel)(?:[- ]?(?:nummer|nr\.?))?\s*:?\s*(\d{8})\b')],
    'PL': [('NIP', r'\bNIP\s*:?\s*(\d{3}-?\d{3}-?\d{2}-?\d{2}|\d{10})\b')],
    'SE': [('ORG', r'(?:org\.?\s?nr\.?|organisationsnummer)\s*:?\s*(\d{6}-?\d{4})\b')],
    'ES': [('NIF', r'\b(?:CIF|NIF)\s*:?\s*([A-Z]\d{7}[A-Z0-9]|\d{8}[A-Z])\b')],
    'LV': [('REG', r'reģ\.?\s?nr\.?\s*:?\s*(\d{11})\b')],
    'LT': [('KODAS', r'įmonės kodas\s*:?\s*(\d{9})\b')],
}
FIELDS = ('host', 'country', 'ids', 'canonical', 'pages_with_id', 'checksum', 'register_match', 'legal_name', 'status',
          'unique_global_key', 'group_id', 'group_hosts', 'flags')


def _digits(s: str) -> str:
    return re.sub(r'\D', '', s)


def canonical(kind: str, value: str) -> str:
    """Args: tipus ('VAT' o el tipus nacional) i valor. Returns: clau canònica «PAÍS:número» (equivalències oficials)."""
    v = re.sub(r'[\s.\-]', '', value.upper())
    if kind == 'VAT':
        cc, num = ('GR' if v[:2] == 'EL' else v[:2]), v[2:]
        if cc == 'BE':
            return f'BE:{num.zfill(10)}'
        if cc == 'FR':
            return f'FR:{num[2:]}'  # FRkk + SIREN: la clau és el SIREN
        if cc == 'SE':
            return f'SE:{num[:10]}'
        if cc == 'AT':
            return f'AT:VAT:{num}'
        if cc in ('NL', 'EE', 'DE', 'LV', 'LT', 'LU', 'HU', 'SI', 'HR', 'PT', 'RO', 'BG', 'CY', 'MT', 'IE', 'GR', 'SK'):
            return f'{cc}:VAT:{num}'
        return f'{cc}:{num}'  # CZ, DK, ES, FI, IT, PL: el número és el mateix que l'identificador nacional
    cc, typ = kind.split(':')
    if typ in ('KBO',):
        return f'BE:{_digits(v).zfill(10)}'
    if typ in ('ICO',) and cc == 'CZ':
        return f'CZ:{v}'
    if typ == 'CVR':
        return f'DK:{v}'
    if typ == 'YT':
        return f'FI:{v}'
    if typ in ('SIREN', 'SIRET'):
        return f'FR:{_digits(v)[:9]}'
    if typ == 'PIVA':
        return f'IT:{v}'
    if typ == 'NIP':
        return f'PL:{_digits(v)}'
    if typ == 'ORG':
        return f'SE:{_digits(v)}'
    if typ == 'NIF':
        return f'ES:{v}'
    return f'{cc}:{typ}:{v}'


def checksum(key: str) -> str:
    """Args: clau canònica. Returns: VALID, INVALID o SENSE_ALGORISME (només algorismes oficials publicats)."""
    cc, num = key.split(':', 1)
    d = [int(x) for x in num if x.isdigit()] if num.isdigit() else []
    if cc == 'CZ' and len(num) == 8 and d:
        s = sum(d[i] * (8 - i) for i in range(7)) % 11
        return 'VALID' if d[7] == (11 - s) % 10 else 'INVALID'
    if cc == 'DK' and len(num) == 8 and d:
        return 'VALID' if sum(a * b for a, b in zip(d, (2, 7, 6, 5, 4, 3, 2, 1))) % 11 == 0 else 'INVALID'
    if cc == 'FI' and re.fullmatch(r'\d{7}-?\d', num):
        dd = [int(x) for x in _digits(num)]
        r = sum(a * b for a, b in zip(dd[:7], (7, 9, 10, 5, 8, 4, 2))) % 11
        return 'INVALID' if r == 1 else ('VALID' if dd[7] == (0 if r == 0 else 11 - r) else 'INVALID')
    if cc == 'BE' and len(num) == 10 and d:
        return 'VALID' if 97 - int(num[:8]) % 97 == int(num[8:]) else 'INVALID'
    if cc == 'PL' and len(num) == 10 and d:
        return 'VALID' if sum(a * b for a, b in zip(d, (6, 5, 7, 2, 3, 4, 5, 6, 7))) % 11 == d[9] else 'INVALID'
    if cc in ('SE', 'FR') and d and len(num) in (10, 9):
        tot = 0
        for i, x in enumerate(reversed(d)):
            y = x * 2 if i % 2 else x
            tot += y - 9 if y > 9 else y
        return 'VALID' if tot % 10 == 0 else 'INVALID'
    if cc == 'IT' and len(num) == 11 and d:
        tot = 0
        for i, x in enumerate(d[:10]):
            y = x * 2 if i % 2 else x
            tot += y - 9 if y > 9 else y
        return 'VALID' if (10 - tot % 10) % 10 == d[10] else 'INVALID'
    if key.startswith('DE:VAT:') and len(num.split(':')[1]) == 9:
        dd = [int(x) for x in num.split(':')[1]]
        p = 10
        for x in dd[:8]:
            s = (x + p) % 10 or 10
            p = (2 * s) % 11
        return 'VALID' if (11 - p) % 10 == dd[8] else 'INVALID'
    return 'SENSE_ALGORISME'


def _fold(text: str) -> str:
    t = unicodedata.normalize('NFKD', text.lower())
    return re.sub(r'[^a-z0-9 ]', ' ', ''.join(c for c in t if not unicodedata.combining(c))).strip()


def extract(text: str, country: str) -> list[tuple[str, str]]:
    """Args: text visible d'una pàgina i país de la botiga. Returns: [(clau canònica, coincidència literal)] sense repetir."""
    out: dict[str, str] = {}
    for m in VAT.finditer(text):
        out.setdefault(canonical('VAT', m.group(1)), m.group(0))
    for typ, rx in NATIONAL.get(country, []):
        for m in re.finditer(rx, text, flags=re.IGNORECASE):
            out.setdefault(canonical(f'{country}:{typ}', m.group(1)), m.group(0))
    return sorted(out.items())


def registers(root: str | Path = '.', vies: bool = False, lucid: bool = False) -> dict[str, dict[str, str]]:
    """Args: arrel, si s'hi afegeix la validació VIES (lot 191, `tools/p05_vies.py`) i si s'hi afegeix el registre LUCID
    (lot 203, `tools/p05_lucid.py`). Returns: {clau canònica: registre oficial} de les custòdies F3 (CZ: IČO; EE:
    registrikood) i, amb `vies`, dels NIF-IVA vàlids a VIES; amb `lucid`, una resposta VIES sense nom pren el titular de
    LUCID (registre `VIES+LUCID`)."""
    out = {}
    if vies:
        from tools import p05_vies
        out.update(p05_vies.load(root))
        if lucid:
            from tools import p05_lucid
            out = p05_lucid.complete(out, p05_lucid.load(root))
            base = Path(root) / p05_vies.BASE_DIR  # C-209-06: una resposta sense nom pren el nom que VIES dona per VALID
            out = p05_vies.complete_approx(out, p05_vies.approx_load(sorted(p for p in base.glob('run_*') if p.is_dir()) if base.is_dir() else []))
    for cc, typ in (('CZ', 'ICO'), ('EE', 'RK')):
        p = Path(root) / F3_DIR / f'records_{cc}.csv.gz'
        with gzip.open(p, 'rt', encoding='utf-8', newline='') as fh:
            for r in csv.DictReader(fh):
                out[canonical(f'{cc}:{typ}', r['register_id'])] = {'legal_name': r['legal_name'], 'register': r['register'],
                                                                   'source_sha256': r['source_sha256']}
    return out


def shop_identities(root: str | Path = '.') -> list[dict[str, Any]]:
    """Args: arrel. Returns: per botiga del conjunt vigent d'expedients, els identificadors trobats a les seves pàgines
    custodiades (pàgina i literal) i el nom de l'host."""
    from tools import p04_holds as ph, s01_s12_dossiers as sd
    root = Path(root)
    cols = {p.parent.name: sd.Collection(p) for p in sorted((root / S01S12_DIR).glob('*/collect.tar'))}
    res_by_host: dict[str, list[tuple[Any, dict[str, Any]]]] = defaultdict(list)
    for col in cols.values():
        for r in col.report['results']:
            res_by_host[r['host']].append((col, r))
    out = []
    for host, (d, _) in sorted(ph.shops(root).items()):
        found: dict[str, dict[str, Any]] = {}
        for col, r in res_by_host.get(host, []):
            shas = sorted({q['sha256'] for q in r.get('requests', []) if q.get('sha256')})
            for sha in shas:
                text = col.text(sha)
                for key, lit in extract(text, d['country']) if text else []:
                    i = text.find(lit)
                    e = found.setdefault(key, {'pages': set(), 'literal': lit, 'context': text[max(0, i - 300):i + len(lit) + 300] if i >= 0 else ''})
                    e['pages'].add(sha)
        out.append({'host': host, 'country': d['country'], 'decision': d['decision'],
                    'ids': {k: {'pages': sorted(v['pages']), 'literal': v['literal'], 'context': v['context']} for k, v in sorted(found.items())}})
    return out


class _UF:
    """Union-find per agrupar hosts que comparteixen identificador."""

    def __init__(self) -> None:
        """Returns: estructura buida."""
        self.p: dict[str, str] = {}

    def find(self, x: str) -> str:
        """Args: element. Returns: representant."""
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a: str, b: str) -> None:
        """Args: dos elements. Returns: res; els uneix."""
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def resolve(shops: list[dict[str, Any]], regs: dict[str, dict[str, str]]) -> list[dict[str, Any]]:
    """Args: identitats per botiga i registres oficials. Returns: una fila per botiga amb l'estat, la clau (només corroborada),
    el grup i les alertes (clau compartida sospitosa, col·lisió d'àlies)."""
    by_key: dict[str, set[str]] = defaultdict(set)
    for s in shops:
        for k in s['ids']:
            by_key[k].add(s['host'])
    country_of = {s['host']: s['country'] for s in shops}
    suspicious = {k for k, hs in by_key.items() if len(hs) > MAX_GROUP or any(country_of[h] != k.split(':')[0] for h in hs)
                  and len(hs) > 1}
    uf = _UF()
    for k, hs in by_key.items():
        if k in suspicious:
            continue
        hs = sorted(hs)
        for h in hs[1:]:
            uf.union(hs[0], h)
    groups: dict[str, list[str]] = defaultdict(list)
    for s in shops:
        groups[uf.find(s['host'])].append(s['host'])
    rows = []
    for s in shops:
        own = {k: v for k, v in s['ids'].items() if k not in suspicious}
        reg = {k: regs[k] for k in own if k in regs}
        flags = sorted(f'CLAU_COMPARTIDA_SOSPITOSA:{k}' for k in s['ids'] if k in suspicious)
        for k in [k for k, v in reg.items() if v.get('register') in ('VIES', 'VIES+LUCID')]:  # lot 191 (lot 203: també LUCID): el nom oficial ha de ser el de la botiga
            verdict = p05_vies.name_matches(reg[k]['legal_name'], s['host'], s['ids'][k].get('context', ''))
            if verdict != 'OK':
                del reg[k]
                if verdict != 'SENSE_NOM':
                    flags.append(f'VIES_{verdict}:{k}')
        if reg:
            key = sorted(reg)[0]
            status, ugk, name = 'CORROBORADA', key, reg[key]['legal_name']
        elif own:
            status, ugk, name = 'DECLARADA', '', ''
        else:
            status, ugk, name = 'NO_RESOLTA', '', ''
        g = sorted(groups[uf.find(s['host'])])
        rows.append({'host': s['host'], 'country': s['country'], 'ids': ';'.join(sorted(s['ids'])),
                     'canonical': ';'.join(sorted(own)), 'pages_with_id': max((len(v['pages']) for v in own.values()), default=0),
                     'checksum': ';'.join(f'{k}={checksum(k)}' for k in sorted(own)), 'register_match': ';'.join(sorted(reg)),
                     'legal_name': name, 'status': status, 'unique_global_key': ugk, 'group_id': g[0],
                     'group_hosts': ';'.join(g), 'flags': ';'.join(flags)})
    return rows


def dedup_status(row: dict[str, Any]) -> str:
    """Args: fila resolta d'una botiga. Returns: l'estat de deduplicació per a l'avaluador: PASS només amb
    `unique_global_key` corroborada, sense alertes i sent el representant del seu grup; DUPLICAT si és un altre host del
    grup; PENDENT en qualsevol altre cas (cap ELEGIBLE sense clau validada)."""
    if not row.get('unique_global_key') or row.get('status') != 'CORROBORADA' or row.get('flags'):
        return 'PENDENT'
    return 'PASS' if row.get('group_id') == row.get('host') else 'DUPLICAT'


def _host_name(host: str) -> str:
    h = re.sub(r'^www\d?\.', '', host.lower())
    return h.rsplit('.', 1)[0] if '.' in h else h


def proposals(rows: list[dict[str, Any]], threshold: float = LSH_THRESHOLD) -> list[dict[str, Any]]:
    """Args: files resoltes i llindar de Jaccard. Returns: parells proposats per MinHash+LSH (3-grames del nom de l'host i del
    nom legal) que no són ja al mateix grup i superen el llindar; cada parell porta si és una col·lisió d'àlies (mateix nom i
    país, identificadors diferents: dues entitats)."""
    from datasketch import MinHash, MinHashLSH
    lsh = MinHashLSH(threshold=threshold, num_perm=128)
    sigs = {}
    for r in rows:
        name = _fold(_host_name(r['host']) + ' ' + r['legal_name'])
        grams = {name[i:i + 3] for i in range(max(1, len(name) - 2))}
        m = MinHash(num_perm=128, seed=1)
        for g in sorted(grams):
            m.update(g.encode('utf-8'))
        sigs[r['host']] = m
        lsh.insert(r['host'], m)
    by = {r['host']: r for r in rows}
    out, seen = [], set()
    for h, m in sorted(sigs.items()):
        for o in sorted(lsh.query(m)):
            pair = tuple(sorted((h, o)))
            if o == h or pair in seen or by[h]['group_id'] == by[o]['group_id']:
                continue
            seen.add(pair)
            jac = round(sigs[pair[0]].jaccard(sigs[pair[1]]), 3)
            if jac < threshold:  # fals positiu de l'LSH: no és proposta
                continue
            a, b = by[pair[0]], by[pair[1]]
            ka, kb = set(filter(None, a['canonical'].split(';'))), set(filter(None, b['canonical'].split(';')))
            same_name = _fold(_host_name(a['host'])) == _fold(_host_name(b['host'])) or (
                bool(a['legal_name']) and _fold(a['legal_name']) == _fold(b['legal_name']))
            collision = same_name and a['country'] == b['country'] and bool(ka) and bool(kb) and not (ka & kb)
            out.append({'a': pair[0], 'b': pair[1], 'jaccard_est': jac,
                        'kind': 'COLLISIO_ALIES' if collision else 'POSSIBLE_COINCIDENCIA',
                        'action': 'DUES_ENTITATS' if collision else "REVISIO_DE_L'AGENT (D-111-11)"})
    return out


def _gz(fields: tuple[str, ...], rows: list[dict[str, Any]]) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, lineterminator='\n')
    w.writeheader()
    w.writerows(rows)
    out = io.BytesIO()
    with gzip.GzipFile(filename='', mode='wb', fileobj=out, mtime=0) as gz:
        gz.write(buf.getvalue().encode('utf-8'))
    return out.getvalue()


def build(root: str | Path = '.', vies: bool = True, lucid: bool = True) -> dict[str, Any]:
    """Args: arrel, si s'usa la validació VIES i si s'usa el registre LUCID (només amb VIES). Returns: {'identities', 'rows', 'proposals', 'summary'} calculats del conjunt
    vigent d'expedients; el resum diu quines fonts oficials s'han fet servir (`register_sources`)."""
    from tools import p04_holds as ph
    ids = shop_identities(root)
    rows = resolve(ids, registers(root, vies=vies, lucid=vies and lucid))
    props = proposals(rows)
    groups = defaultdict(list)
    for r in rows:
        groups[r['group_id']].append(r['host'])
    summary = {'contract': CONTRACT, 'register_sources': ['F3'] + (['VIES'] if vies else []) + (['LUCID'] if vies and lucid else []), 'set_record': ph.current_set(root)[0].as_posix(), 'shops': len(rows),
               'by_status': {s: sum(1 for r in rows if r['status'] == s) for s in ('CORROBORADA', 'DECLARADA', 'NO_RESOLTA')},
               'unique_global_keys': sum(1 for r in rows if r['unique_global_key']),
               'entities': len(groups), 'merged_groups': {g: hs for g, hs in sorted(groups.items()) if len(hs) > 1},
               'suspicious_keys': sorted({f.split(':', 1)[1] for r in rows for f in filter(None, r['flags'].split(';'))}),
               'checksum_invalid': sorted(r['host'] for r in rows if 'INVALID' in r['checksum']),
               'proposals': {k: sum(1 for p in props if p['kind'] == k) for k in ('COLLISIO_ALIES', 'POSSIBLE_COINCIDENCIA')}}
    return {'identities': ids, 'rows': rows, 'proposals': props, 'summary': summary}


def write(root: str | Path, run: str) -> dict[str, Any]:
    """Args: arrel i execució. Returns: SUCCESS amb el resum; escriu identitats, resolució, propostes i resum."""
    root = Path(root)
    d = root / BASE_DIR / run
    if d.exists():
        return make_result('REJECT', reason='RUN_ALREADY_EXISTS')
    b = build(root)
    d.mkdir(parents=True)
    files = {'resolution.csv.gz': _gz(FIELDS, b['rows']),
             'proposals.csv.gz': _gz(('a', 'b', 'jaccard_est', 'kind', 'action'), b['proposals']),
             'identities.json': (json.dumps(b['identities'], ensure_ascii=False, indent=1, sort_keys=True) + '\n').encode('utf-8')}
    for n, blob in files.items():
        (d / n).write_bytes(blob)
    s = {**b['summary'], 'files': {n: hashlib.sha256(blob).hexdigest() for n, blob in files.items()}}
    (d / 'summary.json').write_text(json.dumps(s, ensure_ascii=False, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    return make_result('SUCCESS', data=s)


def check(root: str | Path = '.', run: str | None = None) -> dict[str, Any]:
    """Args: arrel i execució (per defecte, la darrera). Returns: SUCCESS si els fitxers casen amb el resum i, quan el conjunt
    vigent és el mateix, es tornen a calcular idèntics; cap clau sense corroboració ni cap fusió per clau sospitosa."""
    root = Path(root)
    base = root / BASE_DIR
    runs = sorted(p.name for p in base.iterdir() if p.is_dir()) if base.is_dir() else []
    if not runs:
        return make_result('HOLD', reason='NO_P05_RUN_YET')
    d = base / (run or runs[-1])
    s = json.loads((d / 'summary.json').read_text(encoding='utf-8'))
    findings = [f'SHA_{n}' for n, h in s['files'].items() if hashlib.sha256((d / n).read_bytes()).hexdigest() != h]
    rows = list(csv.DictReader(io.StringIO(gzip.decompress((d / 'resolution.csv.gz').read_bytes()).decode('utf-8'))))
    for r in rows:
        if r['unique_global_key'] and (r['status'] != 'CORROBORADA' or r['unique_global_key'] not in r['register_match'].split(';')):
            findings.append(f"CLAU_SENSE_CORROBORACIO_{r['host']}")
        if r['status'] != 'CORROBORADA' and r['unique_global_key']:
            findings.append(f"CLAU_EN_ESTAT_NO_RESOLT_{r['host']}")
    from tools import p04_holds as ph
    if ph.current_set(root)[0].as_posix() == s['set_record']:
        src = s.get('register_sources', [])
        b = build(root, vies='VIES' in src, lucid='LUCID' in src)  # una execució anterior a VIES (o a LUCID) es reprodueix sense
        if [{k: str(v) for k, v in x.items()} for x in b['rows']] != rows:
            findings.append('RESOLUCIO_NO_REPRODUIBLE')
    data = {'run': d.name, 'shops': s['shops'], 'by_status': s['by_status'], 'unique_global_keys': s['unique_global_keys'],
            'entities': s['entities'], 'proposals': s['proposals']}
    if findings:
        return make_result('REJECT', reason='P05_DEDUP_INVALID', meta={'findings': findings[:50], **data})
    return make_result('SUCCESS', data=data)
