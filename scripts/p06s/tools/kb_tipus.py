"""RLF-KB-TIPUS/1.0 — B09-17, C-210-05 (§3.6.3, §3.7.2.A): tipus de producte segons la secció oficial de la peça.

`kb_cc_load.category_of` treu el tipus de paraules clau del nom. Una sabata que es diu «Kingston» o el polo «M3600» no en tenen cap i
quedaven a ROBA_ALTRES, i un «Crew Neck T-Shirt» o un «Shirt Dress» sortien com a jersei o polo. El perfil forense depèn del tipus, i
exigia les vistes equivocades. fredperry.com sí que diu què és cada peça: la categoria de la fitxa i la secció de l'URL.

Regla, per a cada identitat no certificada, en aquest ordre: (1) el nom acaba en una peça que no és cap dels tipus concrets de la
matriu de recerca (samarreta, vestit, pantalons…) → ROBA_ALTRES; (2) la categoria oficial de la fitxa; (3) la secció de les URL
oficials del mateix SKU, si totes les seccions conegudes diuen el mateix, o la categoria del llistat oficial on surt (C-211-10); (4) el tipus de les altres peces amb el mateix codi de model
oficial, si és unànime; (5) calçat o accessoris si ho són totes les peces resoltes per 1-3 amb el mateix prefix de lletres del SKU
oficial (B… i C…, L…, HW…), amb un mínim de PREFIX_MIN. Dins de punt i dessuadores, el nom distingeix CARDIGAN i HOODIE. Un tipus concret que ja té el nom (paraula
clau) només el canvia (1), o la secció oficial quan l'última peça del nom diu el mateix («Crew Neck Sweatshirt» no és un jersei,
«Bomber Collar Polo Shirt» no és una jaqueta). Si no, és una discrepància i es compta, no es toca (R14).

La mateixa secció omple `category` quan és buida (fill_category): cada secció val per a l'etiqueta oficial que tenen les peces amb
categoria declarada i aquella única secció, i només si hi coincideixen almenys AGREEMENT de les peces, amb un mínim de SAMPLE. La
concordança mesurada queda escrita a la justificació de cada valor. Les seccions que barregen etiquetes («accessories») no omplen res.

`collaboration_or_not_applicable` buida s'omple quan el camp «Collection» de la fitxa oficial és el nom d'un tercer de PARTNERS (llista
tancada de noms que la mateixa marca posa a aquest camp). Una línia pròpia («Reissues», «Made In England»), una temporada o un nom que
no és clarament un tercer no omple res: no es declara «no aplicable» sense prova (R14).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from kb.kb_db import apply_update, insert_row
from shared.rlf_core.exit_contract import make_result
from tools import kb_camps_load as kl
from tools import kb_fitxa_oficial as kf
from tools.kb_coherencia import KB_DB, KEY, TYPE_RULE, _canon, entries, official

CONTRACT_ID = 'RLF-KB-TIPUS/1.0'
ORIGIN = 'P-07:KB_TIPUS:lot210'
OTHER = 'ROBA_ALTRES'
PREFIX_MIN = 10
AGREEMENT, SAMPLE = 0.9, 20
CATEGORY_RULE = 'kb_tipus.OFFICIAL_URL_SECTION'
COLLAB_RULE = 'kb_tipus.OFFICIAL_COLLECTION'
# Última peça del nom que no és cap dels tipus concrets de la matriu (kb/research_matrix DIMENSIONS_V1).
OTHER_NAME = re.compile(r'\b(t-?shirts?|tee|dress|skirt|shorts?|trousers?|(sweat|track)?pants?|swimshorts?|overshirt|blazer|tank( top)?|vest)$', re.I)
# Última peça del nom amb tipus concret: confirma la secció oficial contra una paraula clau que només descriu un detall.
HEAD_NAME = (('SWEATSHIRT', r'\bsweatshirt$'), ('JACKET', r'\b(jacket|parka|bomber|coat|anorak|gilet)$'), ('JUMPER', r'\b(jumper|sweater)$'),
             ('POLO', r'\b(polo|polo shirt|piqu[eé] shirt|fred perry shirt)$'), ('CARDIGAN', r'\bcardigan$'),
             ('ACCESSORIS', r'\b(card ?holder|wallet|bag|scarf|cap|hat|beanie|socks|belt|gloves)$'))
# C-211-52: roba que cap tipus concret no pot absorbir, encara que el nom porti una paraula clau («Bomber Tape Swimshorts», «Parka Shirt Dress»).
PLAIN_NAME = re.compile(r'\b(dress|skirt|(swim)?shorts|trousers)$', re.I)
CATEGORY = {'the fred perry shirt': 'POLO', 'fred perry shirts': 'POLO', 'polo shirts': 'POLO', 'knitwear': 'JUMPER',
            'coats & jackets': 'JACKET', 'track jackets': 'JACKET', 'sweatshirts': 'SWEATSHIRT', 'footwear': 'CALÇAT',
            **dict.fromkeys(('t-shirts', 't-shirts & tops', 'shirts', 'dresses', 'trousers', 'shorts', 'skirts', 'trousers & skirts'), OTHER),
            **dict.fromkeys(('bags', 'socks', 'accessories', 'beanies', 'caps', 'hats & caps', 'scarves', 'bucket hats', 'belts', 'berets',
                             'gloves', 'jewellery', 'keyring', 'wallets and cardholders', 'wallets & cardholders'), 'ACCESSORIS')}
SECTION = {'the-fred-perry-shirt': 'POLO', 'polo-shirts': 'POLO', 'long-sleeve-polo-shirts': 'POLO', 'knitwear': 'JUMPER',
           'jumpers': 'JUMPER', 'cardigans': 'CARDIGAN', 'coats-jackets': 'JACKET', 'track-jackets': 'JACKET', 'bomber-jackets': 'JACKET',
           'harrington': 'JACKET', 'parka': 'JACKET', 'sweatshirts': 'SWEATSHIRT', 'shoes': 'CALÇAT',
           **dict.fromkeys(('t-shirts', 't-shirts-tops', 'shirts', 'dresses', 'trousers', 'shorts', 'trousers-skirts', 'trousers-shorts',
                            'overshirts'), OTHER),
           **dict.fromkeys(('accessories', 'bags', 'hats-and-caps', 'hats', 'wallets', 'socks', 'belts'), 'ACCESSORIS')}


def refine(kind: str, name: str) -> str:
    """Args: tipus de la secció oficial i nom. Returns: CARDIGAN o HOODIE si el nom ho diu dins de punt o dessuadores."""
    if kind == 'JUMPER' and re.search(r'\bcardigan\b', name, re.I):
        return 'CARDIGAN'
    return 'HOODIE' if kind == 'SWEATSHIRT' and re.search(r'\bhood(ed|ie)\b', name, re.I) else kind


def head_type(name: str) -> str | None:
    """Args: nom oficial. Returns: el tipus de la peça que tanca el nom, o None si no en té cap de concret."""
    return next((refine(kind, name) for kind, rx in HEAD_NAME if re.search(rx, name, re.I)), None)


def head_fix(name: str, current: str | None) -> str | None:
    """Args: nom oficial i tipus actual. Returns: el tipus de la peça que tanca el nom si contradiu un tipus tret d'una paraula clau
    (C-211-03: «Bomber Collar Polo Shirt» no és una jaqueta). «Piqué shirt» no decideix (també n'hi ha de camiseria) i una peça de punt
    no canvia mai pel nom: la secció oficial de punt inclou polos, jaquetes i armilles."""
    kind = head_type(name) or (OTHER if PLAIN_NAME.search(name) else None)
    if kind in (None, current) or current == 'JUMPER' and kind != 'ACCESSORIS' or re.search(r'\bpiqu[eé] shirt$', name, re.I):
        return None
    return kind


def section_type(urls: list[str], name: str) -> tuple[str, str] | None:
    """Args: URL oficials del SKU i nom. Returns: (tipus, URL menor que el declara) si totes les seccions conegudes hi coincideixen."""
    found: dict[str, str] = {}
    for u in sorted(urls):
        for seg in u.split('/')[3:-1]:
            if seg in SECTION:
                found.setdefault(refine(SECTION[seg], name), u)
    return next(iter(found.items())) if len(found) == 1 else None


def _prefix(sku: str) -> str:
    """Args: SKU oficial. Returns: les lletres inicials del codi d'estil (família de producte de la marca)."""
    m = re.match(r'[A-Z]+(?=\d)', sku or '')
    return m.group(0) if m else ''


def _unanimous(hits: list[tuple[str, str]], minimum: int = 1) -> tuple[str, str] | None:
    """Args: parells (tipus, URL) i mínim. Returns: el tipus únic i la seva URL menor; None si divergeixen o en falten."""
    if len(hits) < minimum or len({t for t, _ in hits}) != 1:
        return None
    return hits[0][0], min((u for _, u in hits if u), default='')


def direct(name: str, category: tuple[str, str] | None, urls: list[str]) -> tuple[str, str, str] | None:
    """Args: nom, categoria oficial amb la seva URL i URL oficials. Returns: (tipus, regla, URL) per (1), (2) o (3); None si cap."""
    if OTHER_NAME.search(name) and (category is None or CATEGORY.get(category[0].lower(), OTHER) == OTHER):
        return OTHER, 'NAME', min(urls, default='')
    if category and category[0].lower() in CATEGORY:
        return refine(CATEGORY[category[0].lower()], name), 'CATEGORY', category[1]
    s = section_type(urls, name)
    return (s[0], 'SECTION', s[1]) if s else None


# Nom del camp «Collection» oficial (minúscules) → tercer de la col·laboració.
PARTNERS = {**{n.lower(): n for n in (
    'Raf Simons', 'Amy Winehouse Foundation', 'Miles Kane', 'George Cox', 'Nicholas Daley', 'Charles Jeffrey Loverboy', 'Gorillaz',
    'Bella Freud', 'Margaret Howell', 'Comme des Garçons', 'Comme des Garçons Homme Deux', 'Art Comes First', 'Thames', 'Casely-Hayford',
    'Akane Utsunomiya', 'A Bathing Ape', 'G.H. Bass', 'Beams', 'Craig Green', 'Le Kilt', 'Narifuri', 'Carradice', 'Noon Goons',
    'The Specials', 'Pleasures', 'Padmore & Barnes', 'Mastermind World', 'Goodhood', 'Gloverall', 'Pro-Ject', 'Ray BEAMS', 'Mint Design',
    'Curry & Paxton', 'Corbin Shaw', 'Sunspel', 'Ruark', 'Perks And Mini', 'Nigel Cabourn', 'Music Venue Trust', 'Museum Of Youth Culture',
    'Liberty', 'John Smedley', 'Bradley Wiggins')},
    'amy winehouse': 'Amy Winehouse Foundation', 'raf simons final collection': 'Raf Simons', 'akane': 'Akane Utsunomiya',
    'a bathing ape®': 'A Bathing Ape', 'g. h. bass & co.': 'G.H. Bass', 'bass': 'G.H. Bass'}


def plan_collaboration(conn: sqlite3.Connection, merged: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Args: connexió i fets oficials per SKU. Returns: SUCCESS amb els canvis de `collaboration_or_not_applicable` buida."""
    changes, counts = [], Counter()
    for ident, sku, name, cur, status in conn.execute(
            'SELECT id, style_code_or_not_applicable, canonical_name, collaboration_or_not_applicable, identity_verification_status '
            'FROM identities ORDER BY id'):
        fact = merged.get(sku, {}).get('collection_or_not_applicable') or {}
        partner = PARTNERS.get((fact.get('value') or '').strip().lower())
        url = min((s['url'] for s in official(fact.get('sources', []), sku)), default='')
        if cur or not partner or not url or status == 'FULL_CERTIFIED':
            counts['ALREADY_FILLED' if cur else 'NO_OFFICIAL_PARTNER' if not (partner and url) else 'SKIPPED_CERTIFIED'] += 1
            continue
        counts['FILLED'] += 1
        changes.append({'id': ident, 'sku': sku, 'name': name, 'field': 'collaboration_or_not_applicable', 'from': None, 'to': partner,
                        'rule': 'COLLECTION', 'url': url, 'why': f"camp «Collection» de la fitxa oficial: «{fact['value']}»: {url}"})
    return make_result('SUCCESS', data={'changes': changes, 'counts': dict(sorted(counts.items()))})


def official_urls(conn: sqlite3.Connection, merged: dict[str, dict[str, Any]]) -> dict[str, set[str]]:
    """Args: connexió i fets oficials per SKU. Returns: per identitat, les URL de fredperry.com que porten el seu SKU."""
    urls: dict[str, set[str]] = defaultdict(set)
    for ident, sku, blob in conn.execute(
            'SELECT DISTINCT f.identity_id, i.style_code_or_not_applicable, e.claims_blob FROM identity_field_evidence f JOIN evidence e '
            "ON e.id=f.evidence_id JOIN identities i ON i.id=f.identity_id WHERE f.field_name IN ('canonical_name', 'colour_normalized')"):
        urls[ident] |= {c['url'] for c in official(entries(blob), sku)}
    for ident, sku in conn.execute('SELECT id, style_code_or_not_applicable FROM identities'):
        urls[ident] |= {s['url'] for s in official([s for f in merged.get(sku, {}).values() for s in f.get('sources', [])], sku)}
    return urls


def plan_category(conn: sqlite3.Connection, merged: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Args: connexió i fets oficials per SKU. Returns: SUCCESS amb els canvis de `category` buida i la concordança per secció."""
    urls = official_urls(conn, merged)
    votes: dict[str, Counter] = defaultdict(Counter)
    empty, counts = [], Counter()
    ours = {i for (i,) in conn.execute("SELECT identity_id FROM identity_field_evidence WHERE field_name='category' AND category_rule=?",
                                       (CATEGORY_RULE,))}  # un valor omplert per aquesta regla no la pot confirmar
    for ident, sku, name, category, status in conn.execute(
            'SELECT id, style_code_or_not_applicable, canonical_name, category, identity_verification_status FROM identities ORDER BY id'):
        sections = {seg: u for u in sorted(urls[ident], reverse=True) for seg in u.split('/')[3:-1] if seg in SECTION}
        if len(sections) != 1:
            counts['NO_SINGLE_SECTION'] += not category
            continue
        (section, url), = sections.items()
        if category:
            votes[section][category] += ident not in ours
        elif status == 'FULL_CERTIFIED':
            counts['SKIPPED_CERTIFIED'] += 1
        else:
            empty.append((ident, sku, name, section, url))
    label = {}
    for section, v in sorted(votes.items()):
        (top, n), total = v.most_common(1)[0], v.total()
        if total >= SAMPLE and n / total >= AGREEMENT:
            label[section] = (top, n, total)
    changes = []
    for ident, sku, name, section, url in empty:
        counts['FILLED' if section in label else 'SECTION_WITHOUT_AGREEMENT'] += 1
        if section in label:
            top, n, total = label[section]
            changes.append({'id': ident, 'sku': sku, 'name': name, 'field': 'category', 'from': None, 'to': top, 'rule': 'SECTION', 'url': url,
                            'why': f'secció «{section}» de l’URL oficial; coincideix amb la categoria declarada en {n} de {total} peces: {url}'})
    return make_result('SUCCESS', data={'changes': changes, 'counts': dict(sorted(counts.items())),
                                        'agreement': {k: list(v) for k, v in label.items()}})


def listing_category(conn: sqlite3.Connection) -> dict[str, tuple[str, str]]:
    """Args: connexió. Returns: per SKU, (categoria, URL menor que la declara) dels llistats i fitxes oficials de Common Crawl desats
    a `evidence` (C-211-10), només si totes les categories conegudes de la peça donen el mateix tipus."""
    found: dict[str, dict[str, str]] = defaultdict(dict)
    for sku, blob in conn.execute("SELECT entity_id, claims_blob FROM evidence WHERE entity_type='SKU' AND claims_blob LIKE '%\"category\": \"_%' "
                                  'ORDER BY id'):
        claims = json.loads(blob).get('claims')
        for c in claims if isinstance(claims, list) else []:
            label, url = str(c.get('category') or ''), str(c.get('url') or '')
            if label.lower() in CATEGORY and re.match(r'https?://(www\.)?fredperry\.com/', url):
                found[sku][label] = min(url, found[sku].get(label, url))
    return {sku: min(by.items()) for sku, by in found.items() if len({CATEGORY[label.lower()] for label in by}) == 1}


def name_url(conn: sqlite3.Connection, ident: str, sku: str, name: str) -> str:
    """C-211-52. Args: connexió, identitat, SKU i nom. Returns: l'URL oficial menor que declara aquest nom per a aquest SKU encara que
    l'adreça no porti el SKU (web antiga, 2008-2016); '' si cap evidència del nom no ho fa."""
    found = [c['url'] for (blob,) in conn.execute(
        "SELECT e.claims_blob FROM identity_field_evidence f JOIN evidence e ON e.id=f.evidence_id WHERE f.identity_id=? AND f.field_name='canonical_name'", (ident,))
        for c in entries(blob) if c.get('sku') == sku and c.get('name') and name.lower().endswith(str(c['name']).strip().lower())
        and re.match(r'https?://(www\.)?fredperry\.com/', c.get('url') or '')]
    return min(found, default='')


def plan(conn: sqlite3.Connection, merged: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Args: connexió a kb.sqlite i fets oficials per SKU. Returns: SUCCESS amb els canvis (id, SKU, tipus vell i nou, regla, URL)."""
    urls, listed = official_urls(conn, merged), listing_category(conn)
    rows = conn.execute('SELECT id, style_code_or_not_applicable, model_code_or_not_applicable, canonical_name, product_type, '
                        'identity_verification_status FROM identities WHERE style_code_or_not_applicable IS NOT NULL ORDER BY id').fetchall()
    found: dict[str, tuple[str, str, str] | None] = {}
    models: dict[str, list[tuple[str, str]]] = defaultdict(list)
    prefixes: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for ident, sku, model, name, _, _ in rows:
        facts = merged.get(sku, {})
        cat = facts.get('category') or {}
        cat_url = min((s['url'] for s in cat.get('sources', [])), default='')
        found[ident] = direct(name or '', (cat['value'], cat_url) if cat.get('value') else None, sorted(urls[ident]))
        if found[ident] is None and sku in listed:
            kind, _, url = direct(name or '', listed[sku], [])  # type: ignore[misc]  # la categoria sempre és a CATEGORY
            found[ident] = kind, 'LISTING', url
        hit = found[ident]
        if hit:
            prefixes[_prefix(sku)].append((hit[0], hit[2]))
            if model:
                models[model].append((hit[0], hit[2]))
    changes, counts = [], Counter()
    for ident, sku, model, name, cur, status in rows:
        hit = found[ident]
        if hit is None and (same := _unanimous(models.get(model, []))):
            hit = (same[0], 'MODEL', min(urls[ident], default=same[1]))
        if hit is None and (same := _unanimous(prefixes.get(_prefix(sku), []), PREFIX_MIN)) and same[0] in ('CALÇAT', 'ACCESSORIS'):
            hit = (same[0], 'PREFIX', min(urls[ident], default=same[1]))
        if hit is None and (fix := head_fix(name or '', cur)):
            hit = (fix, 'NAME', min(urls[ident], default=''))
        if hit and hit[1] == 'NAME' and hit[0] != cur and not hit[2]:
            hit = (hit[0], 'NAME', name_url(conn, ident, sku, name))
        if hit is None:
            counts['UNRESOLVED_' + (cur or 'NONE')] += 1
        elif hit[0] == cur:
            counts['CONFIRMED'] += 1
        elif hit[:2] == (OTHER, 'NAME') and cur == 'JUMPER' and _prefix(sku) in ('K', 'SK') and not PLAIN_NAME.search(name or ''):
            counts['KNITWEAR_CODE_KEPT'] += 1  # C-211-52: codi de la família de punt («Cable Knit Tank Top»)
        elif status == 'FULL_CERTIFIED':
            counts['SKIPPED_CERTIFIED'] += 1
        elif not hit[2]:
            counts['NO_OFFICIAL_URL'] += 1
        elif cur not in (None, OTHER) and hit[1] != 'NAME' and head_type(name or '') != hit[0] and not (
                hit[0] == OTHER and PLAIN_NAME.search(name or '')):
            counts['DISCREPANCY'] += 1
        else:
            counts['CHANGED_' + hit[1]] += 1
            changes.append({'id': ident, 'sku': sku, 'name': name, 'from': cur, 'to': hit[0], 'rule': hit[1], 'url': hit[2]})
    return make_result('SUCCESS', data={'changes': changes, 'counts': dict(sorted(counts.items()))})


def _write(conn: sqlite3.Connection, c: dict[str, Any], evidence_ref: str) -> None:
    """Args: connexió en transacció, canvi i referència. Raises: ValueError si una fila es rebutja."""
    field = c.get('field', 'product_type')
    rule = {'product_type': TYPE_RULE, 'category': CATEGORY_RULE}.get(field, COLLAB_RULE)
    body = {'sku': c['sku'], 'contract': CONTRACT_ID,
            'claims': {field: {'value': c['to'], 'rule': c['rule'], 'name': c['name'], 'sources': [{'url': c['url']}]}}}
    blob = json.dumps(body, ensure_ascii=False, sort_keys=True)
    ev = hashlib.sha256(blob.encode('utf-8')).hexdigest()
    reason = 'B09-17 C-210-05: tipus i categoria segons la secció oficial de la peça (§3.6.3)'
    why = c.get('why') or {'NAME': 'peça que tanca el nom oficial', 'CATEGORY': 'categoria de la fitxa oficial',
           'SECTION': 'secció de l’URL oficial', 'LISTING': 'categoria del llistat oficial on surt la peça', 'MODEL': 'mateix codi de model oficial, tipus unànime',
           'PREFIX': 'mateix prefix de SKU oficial, tipus unànime'}[c['rule']] + f": {c['url']}"
    norm = _canon(c['to'])
    done = [insert_row(conn, 'evidence', 'id', {
        'id': ev, 'record_kind': 'BUNDLE', 'source_id': None, 'sha256': None, 'relative_path': None, 'observed_at': None,
        'media_type': None, 'entity_type': 'SKU', 'entity_id': c['sku'], 'claims_blob': blob, 'source_ids': json.dumps([c['url']]),
        'hash': ev, 'created_at': '2026-12-22T00:00:00+00:00'}, origin=ORIGIN, reason=reason, evidence_ref=evidence_ref)]
    for (old,) in conn.execute("SELECT evidence_id FROM identity_field_evidence WHERE identity_id=? AND field_name=?",
                               (c['id'], field)).fetchall():
        done.append(apply_update(conn, 'identity_field_evidence', KEY, (c['id'], field, old),
                                 {'normalized_value': norm, 'category_rule': rule, 'justification': why}, reason=reason,
                                 evidence_ref=evidence_ref))
    done.append(insert_row(conn, 'identity_field_evidence', KEY, {
        'identity_id': c['id'], 'field_name': field, 'evidence_id': ev, 'raw_value': c['to'], 'normalized_value': norm,
        'category_rule': rule, 'justification': why}, origin=ORIGIN, reason=reason, evidence_ref=f'evidence:{ev}'))
    done.append(apply_update(conn, 'identities', 'id', c['id'], {field: c['to']}, reason=reason, evidence_ref=f'evidence:{ev}'))
    bad = [r['reason'] for r in done if r['status'] not in ('SUCCESS', 'SKIPPED')]
    if bad:
        raise ValueError(f"{c['sku']}: {bad[0]}")


def apply(root: str | Path, run: str, *, db: str | Path | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Args: arrel, execució de data/sources/kb_camps, base (per defecte la de l'arbre) i simulació. Returns: SUCCESS amb els
    recomptes i els canvis; REJECT o ERROR sense cap canvi parcial (ROLLBACK)."""
    r = kl.read(root, run)
    if r['status'] != 'SUCCESS':
        return r
    conn = sqlite3.connect(str(db or Path(root) / KB_DB))
    conn.isolation_level = None
    try:
        merged = kf.merge(r['data']['records'])['data']['identities']
        p, cat = plan(conn, merged)['data'], plan_category(conn, merged)['data']
        col = plan_collaboration(conn, merged)['data']
        writes = p['changes'] + cat['changes'] + col['changes']
        data = {'contract': CONTRACT_ID, 'run': run, 'counts': p['counts'], 'values': len(p['changes']),
                'category': {k: cat[k] for k in ('counts', 'agreement')}, 'categories': len(cat['changes']),
                'collaboration': col['counts'], 'dry_run': dry_run,
                'changes': [{k: c[k] for k in ('sku', 'name', 'from', 'to', 'rule', 'url')} for c in p['changes']],
                'category_changes': [{k: c[k] for k in ('sku', 'to', 'why')} for c in cat['changes']],
                'collaboration_changes': [{k: c[k] for k in ('sku', 'to', 'why')} for c in col['changes']]}
        if dry_run or not writes:
            return make_result('SUCCESS', data=data)
        conn.execute('BEGIN IMMEDIATE')
        for c in writes:
            _write(conn, c, f'{kl.BASE_DIR.as_posix()}/{run}')
        conn.execute('COMMIT')
        return make_result('SUCCESS', data=data)
    except ValueError as exc:
        conn.execute('ROLLBACK')
        return make_result('REJECT', reason='ROW_UPDATE_REJECTED', meta={'error': str(exc)})
    except sqlite3.Error as exc:
        if conn.in_transaction:
            conn.execute('ROLLBACK')
        return make_result('ERROR', reason='KB_TYPE_FAILED', meta={'error': str(exc)})
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    """Args: execució, --root, --dry-run i --out. Returns: 0 si SUCCESS (imprimeix els recomptes en JSON)."""
    ap = argparse.ArgumentParser(description=CONTRACT_ID)
    ap.add_argument('run')
    ap.add_argument('--root', default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--out', help='evidència JSON amb la llista completa de canvis')
    a = ap.parse_args(argv)
    res = apply(a.root, a.run, dry_run=a.dry_run)
    if a.out and res['status'] == 'SUCCESS':
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    if res.get('data'):
        res = {**res, 'data': {k: v for k, v in res['data'].items() if not k.endswith('changes')}}
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res['status'] == 'SUCCESS' else 1


if __name__ == '__main__':
    sys.exit(main())
