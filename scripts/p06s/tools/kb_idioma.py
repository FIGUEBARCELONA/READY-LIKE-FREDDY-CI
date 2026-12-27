"""RLF-KB-IDIOMA/1.0 — B09-17, C-210-04 (§3.6.5, §23.9.5): nom, color i composició de la KB en l'anglès de la fitxa oficial.

El carregador P-07 (`tools/kb_cc_load.py`) triava el valor majoritari entre els idiomes del seu paquet: si el rastreig només havia
trobat la peça a fredperry.com en italià, alemany, francès, castellà o portuguès, la identitat va quedar en aquesta llengua («Nero»,
«Polo mit Doppelstreifen»). `tools/kb_coherencia.py` ho corregeix només quan la KB ja té una fitxa anglesa del mateix SKU. La recollida
de fitxes oficials (`data/sources/kb_camps`) en té per a la majoria, però `kb_camps_load` no substitueix mai un valor existent i les
comptava com a `differs_from_kb`.

Regla: per a cada identitat no certificada i cada camp de FIELDS, el valor canvia només si (1) cap fitxa oficial en anglès ni cap
fitxa de camps de la KB declara el valor actual, i (2) les pàgines oficials angleses del mateix SKU («ESTIL-COLOR») donen un sol valor,
sense conflicte. El SKU oficial prova que és la mateixa peça i el mateix color. El valor original de cada evidència (`raw_value`) es
conserva; `normalized_value` rep la forma canònica del valor de referència amb EQUIVALENCE_RULE, i la fitxa anglesa entra com a evidència
nova. (3) El canvi no perd dades: la composició conserva els mateixos percentatges i no hi perd paraules («100% merino wool» no passa a
«100% Wool»), i un color no perd parts («Tartan Verde / Ice / Rosso»). Un valor que ja té suport en anglès no es toca encara que sigui diferent: és una discrepància, no una traducció (R14).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from kb.kb_db import apply_update, insert_row
from shared.rlf_core.exit_contract import make_result
from tools import kb_camps_load as kl
from tools import kb_fitxa_oficial as kf
from tools.kb_coherencia import KB_DB, KEY, _canon, entries, is_english, official
from tools.kb_renormalitza import EQUIVALENCE_RULE

CONTRACT_ID = 'RLF-KB-IDIOMA/1.0'
ORIGIN = 'P-07:KB_IDIOMA:lot210'
FIELDS = {'canonical_name': 'name', 'colour_normalized': 'colour', 'material_normalized': 'material'}


def _full(field: str, value: str) -> str:
    """Args: camp i valor de la fitxa. Returns: el valor com el desa la identitat (el nom porta la marca al davant)."""
    return f'Fred Perry {value}'[:200] if field == 'canonical_name' else value


def english_backed(claims: list[dict[str, Any]], field: str, value: str) -> bool:
    """Args: fitxes de la identitat, camp i valor actual. Returns: True si alguna fitxa en anglès declara aquest valor."""
    want = _canon(value)
    return any(is_english(c.get('url', '')) and (c.get(FIELDS[field]) or '').strip()
               and _canon(_full(field, c[FIELDS[field]].strip())) == want for c in claims)


def loses_detail(field: str, cur: str, new: str) -> bool:
    """Args: camp, valor actual i valor de referència. Returns: True si el canvi no és una traducció, sinó una dada diferent o més
    pobra: percentatges diferents o paraules perdudes a la composició, o menys colors."""
    if field == 'material_normalized':
        a, b = ([w for w in re.findall(r'[^\W_]+', _canon(v) or '') if w != 'percent'] for v in (cur, new))
        same_numbers = sorted(x for x in a if x.isdigit()) == sorted(x for x in b if x.isdigit())
        return not same_numbers or set(a) > set(b)
    return field == 'colour_normalized' and cur.count('/') > new.count('/')


def plan(conn: sqlite3.Connection, merged: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Args: connexió a kb.sqlite i fets fusionats per SKU (kb_fitxa_oficial.merge). Returns: SUCCESS amb els canvis previstos
    (identitat, SKU, camp, valor actual, valor de referència i fonts) i els recomptes per resultat."""
    changes, counts = [], Counter()
    rows = conn.execute('SELECT id, style_code_or_not_applicable, identity_verification_status, canonical_name, colour_normalized, '
                        'material_normalized FROM identities WHERE style_code_or_not_applicable IS NOT NULL ORDER BY id').fetchall()
    for ident, sku, status, *values in rows:
        pending = {}
        for field, cur in zip(FIELDS, values):
            fact = merged.get(sku, {}).get(field)
            if not cur or not fact or 'conflict' in fact or _canon(_full(field, fact['value'])) in (None, _canon(cur)):
                continue
            pending[field] = (cur, fact)
        if not pending:
            continue
        if status == 'FULL_CERTIFIED':
            counts['SKIPPED_CERTIFIED'] += 1
            continue
        claims: list[dict[str, Any]] = []
        for (blob,) in conn.execute('SELECT claims_blob FROM evidence WHERE id IN (SELECT evidence_id FROM identity_field_evidence '
                                    'WHERE identity_id=?)', (ident,)):
            claims += entries(blob)
        for field, (cur, fact) in pending.items():
            sources = [s for s in fact['sources'] if is_english(s.get('url', '')) and official([s], sku)]
            if english_backed(claims, field, cur):
                counts[f'{field}:ENGLISH_ALREADY'] += 1
            elif loses_detail(field, cur, _full(field, fact['value'])):
                counts[f'{field}:LOSES_DETAIL'] += 1
            elif not sources:
                counts[f'{field}:NO_OFFICIAL_SKU_URL'] += 1
            else:
                counts[f'{field}:TRANSLATED'] += 1
                changes.append({'id': ident, 'sku': sku, 'field': field, 'from': cur, 'to': _full(field, fact['value']),
                                'fact': {**fact, 'sources': sources}})
    return make_result('SUCCESS', data={'changes': changes, 'counts': dict(sorted(counts.items()))})


def _write(conn: sqlite3.Connection, sku: str, changes: list[dict[str, Any]], evidence_ref: str, contract: str = CONTRACT_ID,
           reason: str = 'B09-17 C-210-04: valor en anglès de la fitxa oficial del mateix SKU (§3.6.5, §23.9.5)') -> None:
    """Args: connexió en transacció, SKU, els seus canvis (`why` opcional), referència, contracte i motiu. Raises: ValueError si una
    fila es rebutja."""
    claims = {c['field']: c['fact'] for c in changes}
    body = {'sku': sku, 'contract': contract, 'claims': claims}
    ev = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
    done = [insert_row(conn, 'evidence', 'id', {
        'id': ev, 'record_kind': 'BUNDLE', 'source_id': None, 'sha256': None, 'relative_path': None, 'observed_at': None,
        'media_type': None, 'entity_type': 'SKU', 'entity_id': sku, 'claims_blob': json.dumps(body, ensure_ascii=False, sort_keys=True),
        'source_ids': json.dumps(sorted({s['url'] for f in claims.values() for s in f['sources']})), 'hash': ev,
        'created_at': '2026-12-22T00:00:00+00:00'}, origin=ORIGIN, reason=reason, evidence_ref=evidence_ref)]
    for c in changes:
        url = min(s['url'] for s in c['fact']['sources'])
        why = c.get('why') or f'equivalència per SKU oficial {sku}: mateixa peça a fredperry.com en diversos idiomes; valor de referència {url}'
        norm = _canon(c['to'])
        for (old,) in conn.execute('SELECT evidence_id FROM identity_field_evidence WHERE identity_id=? AND field_name=?',
                                   (c['id'], c['field'])).fetchall():
            done.append(apply_update(conn, 'identity_field_evidence', KEY, (c['id'], c['field'], old),
                                     {'normalized_value': norm, 'category_rule': EQUIVALENCE_RULE, 'justification': why},
                                     reason=reason, evidence_ref=evidence_ref))
        done.append(insert_row(conn, 'identity_field_evidence', KEY, {
            'identity_id': c['id'], 'field_name': c['field'], 'evidence_id': ev, 'raw_value': c['to'], 'normalized_value': norm,
            'category_rule': EQUIVALENCE_RULE, 'justification': why}, origin=ORIGIN, reason=reason, evidence_ref=f'evidence:{ev}'))
        done.append(apply_update(conn, 'identities', 'id', c['id'], {c['field']: c['to']}, reason=reason, evidence_ref=f'evidence:{ev}'))
    bad = [r['reason'] for r in done if r['status'] not in ('SUCCESS', 'SKIPPED')]
    if bad:
        raise ValueError(f'{sku}: {bad[0]}')


def apply(root: str | Path, run: str, *, db: str | Path | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Args: arrel, execució de data/sources/kb_camps, base (per defecte la de l'arbre) i simulació. Returns: SUCCESS amb els
    recomptes; REJECT o ERROR sense cap canvi parcial (ROLLBACK)."""
    r = kl.read(root, run)
    if r['status'] != 'SUCCESS':
        return r
    conn = sqlite3.connect(str(db or Path(root) / KB_DB))
    conn.isolation_level = None
    try:
        p = plan(conn, kf.merge(r['data']['records'])['data']['identities'])['data']
        data = {'contract': CONTRACT_ID, 'run': run, 'counts': p['counts'], 'identities': len({c['id'] for c in p['changes']}),
                'values': len(p['changes']), 'dry_run': dry_run,
                'changes': [{k: c[k] for k in ('sku', 'field', 'from', 'to')} for c in p['changes']]}
        if dry_run or not p['changes']:
            return make_result('SUCCESS', data=data)
        by_id: dict[str, list[dict[str, Any]]] = {}
        for c in p['changes']:
            by_id.setdefault(c['id'], []).append(c)
        conn.execute('BEGIN IMMEDIATE')
        for group in by_id.values():
            _write(conn, group[0]['sku'], group, f'{kl.BASE_DIR.as_posix()}/{run}')
        conn.execute('COMMIT')
        return make_result('SUCCESS', data=data)
    except ValueError as exc:
        conn.execute('ROLLBACK')
        return make_result('REJECT', reason='ROW_UPDATE_REJECTED', meta={'error': str(exc)})
    except sqlite3.Error as exc:
        if conn.in_transaction:
            conn.execute('ROLLBACK')
        return make_result('ERROR', reason='KB_LANGUAGE_FAILED', meta={'error': str(exc)})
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
    if 'data' in res and res['data']:
        res = {**res, 'data': {k: v for k, v in res['data'].items() if k != 'changes'}}
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res['status'] == 'SUCCESS' else 1


if __name__ == '__main__':
    sys.exit(main())
