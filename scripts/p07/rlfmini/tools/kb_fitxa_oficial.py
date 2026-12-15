"""P-07 nivell A: camps de la KB llegits de la taula d'atributs de la fitxa oficial (contracte RLF-KB-FITXA-OFICIAL/1.0,
§3.5.2, §3.6.9, B09-17 / pilot KB del lot 192).

Font: el mateix registre WARC públic de Common Crawl que fa servir `tools/kb_cc_harvest.py` (mai fredperry.com directament).
La fitxa oficial publica una taula «More Information» (`id="additional"`) amb parells etiqueta → valor estructurats: color,
SKU, composició, gènere, col·lecció i les línies de característiques («Bullet 1…n»). Aquest mòdul només llegeix aquesta
taula i el títol `h1` de la fitxa: cap text descriptiu («Further Reading») ni cap camp comercial o de màrqueting.

Regles:
1. **Integritat abans que res.** Un registre només dona fets si el digest del contingut coincideix amb el del CDX i amb el
   de la capçalera WARC, el bloc amb el seu digest declarat i la URI és la de la fila CDX (`kb_cc_harvest.warc_digests`).
   Si no, REJECT i cap fet (R14).
2. **Un fet per línia, amb regla explícita.** Cada camp de l'esquema surt d'una etiqueta concreta o d'una línia de
   característiques que conté la paraula clau de la regla; la línia sencera és el valor (mai una reformulació).
3. **Valors curts.** Un valor de més de 120 caràcters no és un fet estructurat i es descarta.
4. **Procedència completa** a cada fet: rastreig, URL, fitxer WARC, posició, digest del CDX i etiqueta d'origen.
5. **Coincidència entre pàgines.** `merge` agrupa per SKU; un camp amb valors diferents entre pàgines angleses queda en
   conflicte i no es dona per bo.
"""
from __future__ import annotations

import gzip
import html
import re
from typing import Any, Iterable
from urllib.parse import urlsplit

from shared.rlf_core.exit_contract import make_result
from tools import kb_cc_harvest as kh

CONTRACT = 'RLF-KB-FITXA-OFICIAL/1.1'
MAX_VALUE = 120
_TABLE = re.compile(r'(?is)id\s*=\s*["\']additional["\'].*?<table[^>]*>(.*?)</table>')
_ROW = re.compile(r'(?is)<th[^>]*>(.*?)</th>\s*<td[^>]*>(.*?)</td>')
_H1 = re.compile(r'(?is)<h1[^>]*class\s*=\s*["\'][^"\']*page-title[^"\']*["\'][^>]*>(.*?)</h1>')
_TAG = re.compile(r'<[^>]+>')
# el títol porta el nom de la col·lecció en un span propi («Made In England», «The Fred Perry Shirt»): no és el nom del producte
_COLLECTION = re.compile(r'(?is)<span[^>]*class\s*=\s*["\'][^"\']*collection-name[^"\']*["\'][^>]*>.*?</span>')
# categoria comercial de la fitxa a la capa de dades (esdeveniment view_item del mateix SKU)
_VIEW_ITEM = re.compile(r'"event"\s*:\s*"view_item"\s*,\s*"ecommerce"\s*:\s*\{.*?"items"\s*:\s*\[\s*\{\s*"item_id"\s*:\s*"([^"]{1,40})"'
                        r'[^{}]*?"item_category"\s*:\s*"([^"]{1,120})"', re.S)
PLACEHOLDER = re.compile(r'^--\s*please select\s*--$|^(?:yes|no)$', re.I)
# etiqueta de la taula → camp de l'esquema §3.5.2
LABEL_FIELD = {'colour description': 'colour_normalized', 'fabric composition': 'material_normalized',
               'gender': 'gender_or_not_applicable', 'collection': 'collection_or_not_applicable'}
# línia de característiques → camp(s), en ordre; una línia pot donar més d'un camp («Twin tipped collar and cuffs»)
BULLET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ('manufacturing_country', re.compile(r'^made in\s+\w', re.I)),
    ('fit_or_not_applicable', re.compile(r'\bfit\b', re.I)),
    ('collar_or_equivalent', re.compile(r'\bcollar\b', re.I)),
    ('cuff_or_equivalent', re.compile(r'\bcuffs?\b', re.I)),
    ('placket_or_closure', re.compile(r'\bplacket\b|\bzip\b|\bzipper\b|\bpress[- ]?studs?\b|\bbutton[- ]?down\b', re.I)),
    ('buttons_or_hardware_or_not_applicable', re.compile(r'\bbuttons?\b|\bzip\b|\bpopper|\bstuds?\b|\bmetal\b', re.I)),
    ('logo_type', re.compile(r'\blaurel\s+wreath\b|\blogo\b|\bembroider', re.I)),
    ('fabric_or_not_applicable', re.compile(r'\bpiqu[ée]\b|\bterry\b|\btricot\b|\boxford\b|\bjersey\b|\bfleece\b|\btwill\b|'
                                            r'\bcorduroy\b|\bdenim\b|\bpoplin\b|\bknit\b|\bmerino\b|\blambswool\b|\bnylon\b', re.I)),
)

# camps on una fitxa pot declarar més d'una línia vàlida (p. ex. dos detalls de cremallera i botons)
MULTI = frozenset({'buttons_or_hardware_or_not_applicable', 'placket_or_closure', 'logo_type', 'fabric_or_not_applicable'})


def _clean(s: str) -> str:
    """Args: fragment HTML. Returns: text pla d'una sola línia."""
    return re.sub(r'\s+', ' ', html.unescape(_TAG.sub(' ', s))).strip()


def attributes(body: str) -> list[tuple[str, str]]:
    """Args: HTML de la fitxa. Returns: parells (etiqueta, valor) de la taula «More Information», en ordre; [] si no n'hi ha."""
    m = _TABLE.search(body)
    if not m:
        return []
    return [(_clean(a), _clean(b)) for a, b in _ROW.findall(m.group(1))]


def title(body: str) -> str:
    """Args: HTML de la fitxa. Returns: el nom del producte del títol `h1` de la fitxa, o ''."""
    m = _H1.search(body)
    if not m:
        return ''
    return _clean(_COLLECTION.sub(' ', m.group(1)))


def category(body: str) -> tuple[str, str]:
    """Args: HTML de la fitxa. Returns: (item_id, item_category) de l'esdeveniment `view_item` de la capa de dades, o ('', '')."""
    m = _VIEW_ITEM.search(body)
    if not m:
        return '', ''
    return _clean(m.group(1)), _clean(m.group(2))


def facts(pairs: list[tuple[str, str]], name: str = '') -> list[dict[str, str]]:
    """Args: parells de la taula i títol. Returns: fets {field, value, label, rule} segons LABEL_FIELD i BULLET_RULES;
    els valors buits, de plantilla («-- Please Select --», sí/no) o massa llargs es descarten."""
    out: list[dict[str, str]] = []
    if name and len(name) <= MAX_VALUE:
        out.append({'field': 'canonical_name', 'value': name, 'label': 'h1', 'rule': 'TITLE'})
    for label, value in pairs:
        if not value or len(value) > MAX_VALUE or PLACEHOLDER.match(value):
            continue
        key = label.lower()
        if key == 'sku':
            code = value.split('-')[0]
            out.append({'field': 'style_code_or_not_applicable', 'value': value, 'label': label, 'rule': 'LABEL'})
            out.append({'field': 'model_code_or_not_applicable', 'value': code, 'label': label, 'rule': 'SKU_PREFIX'})
        elif key in LABEL_FIELD:
            out.append({'field': LABEL_FIELD[key], 'value': value, 'label': label, 'rule': 'LABEL'})
        elif re.fullmatch(r'bullet \d+', key):
            hit = [f for f, pat in BULLET_RULES if pat.search(value)]
            for f in hit:
                out.append({'field': f, 'value': value, 'label': label, 'rule': 'BULLET'})
            out.append({'field': 'construction_summary', 'value': value, 'label': label, 'rule': 'BULLET_LIST'})
    return out


def from_record(member: bytes, row: dict[str, str]) -> dict[str, Any]:
    """Args: registre WARC comprimit tal com el retorna la lectura per rang i la seva fila CDX (url, filename, offset,
    digest, crawl/timestamp). Returns: SUCCESS amb els fets i la procedència; REJECT si la integritat falla o la pàgina no
    té taula d'atributs."""
    try:
        d = kh.warc_digests(member)
    except (OSError, EOFError, ValueError) as e:
        return make_result('REJECT', reason='WARC_UNREADABLE', meta={'error': type(e).__name__})
    ok = (d['payload_sha1_b32'] == row.get('digest') == d['payload_digest_header'] and d['block_sha1_b32'] == d['block_digest_header']
          and d['target_uri'] == row.get('url'))
    if not ok:
        return make_result('REJECT', reason='DIGEST_MISMATCH', meta={'url': row.get('url'), 'payload_sha1_b32': d['payload_sha1_b32']})
    body = _payload(member)
    pairs = attributes(body)
    if not pairs:
        return make_result('REJECT', reason='NO_ATTRIBUTE_TABLE', meta={'url': row.get('url')})
    prov = {k: row.get(k, '') for k in ('crawl', 'url', 'timestamp', 'filename', 'offset', 'digest')}
    prov['locale'] = locale(row.get('url', ''))
    out = facts(pairs, title(body))
    sku = next((f['value'] for f in out if f['field'] == 'style_code_or_not_applicable'), '')
    item, cat = category(body)
    # només si la capa de dades parla del mateix SKU que la taula (si no, és d'un altre producte de la pàgina)
    if sku and item == sku and cat and not PLACEHOLDER.match(cat):
        out.append({'field': 'category', 'value': cat, 'label': 'item_category', 'rule': 'DATALAYER'})
    return make_result('SUCCESS', data={'contract': CONTRACT, 'provenance': prov, 'facts': out})


def _payload(member: bytes) -> str:
    """Args: registre WARC comprimit. Returns: el cos HTTP descodificat com a text (UTF-8 amb substitució)."""
    raw = gzip.decompress(member)
    _, _, rest = raw.partition(b'\r\n\r\n')
    _, _, body = rest.partition(b'\r\n\r\n')
    return body.decode('utf-8', 'replace')


def locale(url: str) -> str:
    """Args: URL de la fitxa. Returns: el primer segment del camí quan és un codi de mercat (p. ex. 'eu-es', 'sa-en', 'eu'),
    o 'base' (botiga britànica, sense prefix)."""
    seg = urlsplit(url).path.strip('/').split('/')[0].lower()
    return seg if re.fullmatch(r'[a-z]{2}(?:-[a-z]{2})?', seg) else 'base'


def english(loc: str) -> bool:
    """Args: locale. Returns: si la pàgina és en anglès (botiga base, 'eu', 'us', 'au', 'international' o sufix '-en')."""
    return loc in ('base', 'eu', 'us', 'au', 'international') or loc.endswith('-en')


def merge(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Args: dades SUCCESS de `from_record`. Returns: SUCCESS amb {sku: {field: {value, sources} o {conflict: [valors]}}};
    només compten les pàgines en anglès, i un camp amb valors diferents queda en conflicte."""
    by: dict[str, dict[str, dict[str, list[dict[str, str]]]]] = {}
    for r in records:
        if not english(r['provenance']['locale']):
            continue
        sku = next((f['value'] for f in r['facts'] if f['field'] == 'style_code_or_not_applicable'), '')
        if not sku:
            continue
        for f in r['facts']:
            vals = by.setdefault(sku, {}).setdefault(f['field'], {})
            vals.setdefault(f['value'], []).append({**r['provenance'], 'label': f['label'], 'rule': f['rule']})
    out: dict[str, Any] = {}
    for sku, fields in by.items():
        o = out.setdefault(sku, {})
        for field, vals in fields.items():
            if field == 'construction_summary':
                o[field] = {'value': ' / '.join(vals), 'sources': [s for v in vals.values() for s in v]}
            elif len(vals) == 1 or (len(vals) > 1 and field in MULTI):
                o[field] = {'value': ' / '.join(sorted(vals)), 'sources': [s for v in vals.values() for s in v]}
            else:
                o[field] = {'conflict': sorted(vals)}
    return make_result('SUCCESS', data={'contract': CONTRACT, 'skus': len(out), 'identities': out})

