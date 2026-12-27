"""P-06 → registre canònic (contracte RLF-P06-CANONIC/1.0, §27.2, §3.3.12, R15).

`tools/p06_validacio.py` decideix, amb `evaluate_supplier`, quines botigues són ELEGIBLE. El comptador canònic de venedors (gate D-210-01)
(`governance/canonical_counters.SUPPLIER_SQL`) només llegeix `rlf.sqlite`: proveïdors ELEGIBLE amb clau global, i les 12 proves
S01–S12 a `supplier_checkout_evidence` amb verificador i auditor diferents. Aquesta eina és l'únic camí entre els dos:

1. Per a cada resultat comptable de `p06_validacio.run` (mai un altre), afegeix el proveïdor si no hi és (id
   `sha256('P06|' + host)`, estat HOLD) i les 12 proves de l'última captura amb l'URL, el moment i el SHA-256 de la pàgina que
   sosté cada criteri; `verifier_ref` és la passada VERIFIER i `auditor_ref` la passada AUDITOR (evidència i SHA-256).
2. Crida `pipeline.supplier_dedup.validate`, que és qui posa ELEGIBLE amb la clau global si P-05 és PASS i les 12 proves hi són.
3. És idempotent: un proveïdor ja ELEGIBLE amb la mateixa clau no rep files noves. Les taules són de només afegir.
"""
from __future__ import annotations

import hashlib
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shared.rlf_core.exit_contract import make_result  # noqa: E402

CONTRACT = 'RLF-P06-CANONIC/1.0'
DB = Path('data/db/rlf.sqlite')
DISCOVERY = 'P02_RECOLLIDA_RUNNER'


def supplier_id(host: str) -> str:
    """Args: host. Returns: identificador estable del proveïdor P-06."""
    return hashlib.sha256(f'P06|{host}'.encode('utf-8')).hexdigest()


def _ref(review: dict[str, Any]) -> str:
    """Args: passada. Returns: referència «ROL:evidència#sha256[:16]»."""
    return f"{review['role']}:{review['evidence']}#{review['evidence_sha256'][:16]}"


def withdraw(conn: sqlite3.Connection, results: list[dict[str, Any]], *, at: str) -> list[dict[str, Any]]:
    """D-211-02 i D-211-03: una botiga ELEGIBLE que, reavaluada amb la regla vigent, ja no ho és deixa de comptar. Args: connexió, resultats de P-06 i
    instant. Returns: les botigues retirades, amb el motiu. Mai puja cap estat i no esborra cap prova: conserva la clau global i les files de
    `supplier_checkout_evidence` de la validació anterior."""
    out: list[dict[str, Any]] = []
    for res in results:
        if res.get('countable_for_gate'):
            continue
        sid = supplier_id(res['host'])
        status = 'REJECT' if res['decision'] == 'REJECT' else 'HOLD'
        why = 'P06_REAVALUACIO:' + ','.join(res.get('reasons') or ['SENSE_MOTIU'])
        n = conn.execute("UPDATE suppliers SET eligibility_status=?, eligibility_reason=?, updated_at=? WHERE id=? AND eligibility_status='ELEGIBLE'",
                         (status, why, at, sid)).rowcount
        if n:
            out.append({'host': res['host'], 'supplier_id': sid, 'action': 'RETIRAT', 'status': status, 'reason': why})
    conn.commit()
    return out


def load(root: str | Path = '.', *, db: str | Path | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Args: arrel, base rlf.sqlite (per defecte la de l'arbre) i instant. Returns: SUCCESS amb els proveïdors retirats, afegits i validats;
    HOLD si no hi ha registre P-06."""
    import json
    from pipeline import supplier_dedup as sdd
    from tools import p06_validacio as pv
    root = Path(root)
    r = pv.run(root)
    if r['status'] != 'SUCCESS':
        return r
    reg = {e['host']: e for e in json.loads((root / pv.REGISTER).read_text(encoding='utf-8'))['entries']}
    now = now or datetime.now(timezone.utc)
    at = now.astimezone(timezone.utc).isoformat()
    conn = sqlite3.connect(str(db or root / DB))
    out = []
    try:
        out += withdraw(conn, r['data']['results'], at=at)
        for res in r['data']['results']:
            if not res.get('countable_for_gate'):
                continue
            host, e = res['host'], reg[res['host']]
            sid = supplier_id(host)
            cur = conn.execute('SELECT eligibility_status, unique_global_key FROM suppliers WHERE id=?', (sid,)).fetchone()
            if cur and cur[0] == 'ELEGIBLE' and cur[1] == res['p05']['unique_global_key']:
                out.append({'host': host, 'supplier_id': sid, 'action': 'JA_ELEGIBLE'})
                continue
            ver = [x for x in e['reviews'] if x['role'] == 'VERIFIER' and x['verdict'] == 'PASS'][-1]
            aud = [x for x in e['reviews'] if x['role'] == 'AUDITOR' and x['verdict'] == 'PASS'][-1]
            conn.execute('BEGIN IMMEDIATE')
            try:
                if cur is None:
                    conn.execute('INSERT INTO suppliers(id, canonical_name, domain, country, city, discovery_source, discovered_at, '
                                 'eligibility_status, eligibility_reason, validated_at, evidence_id, monitoring_allowed, conditions_documented, '
                                 'unique_global_key, created_at, updated_at) VALUES (?,?,?,?,NULL,?,?,?,?,NULL,?,?,?,NULL,?,?)',
                                 (sid, res['p05']['legal_name'], host, e['country'], DISCOVERY, ver['at_utc'], 'HOLD',
                                  'P06_PENDENT_REGISTRE_CANONIC', r['data']['register_sha256'], 1, 1, at, at))
                for code, c in sorted(res['checks'].items()):
                    conn.execute('INSERT INTO supplier_checkout_evidence(supplier_id, check_code, value, url, captured_at, sha256, '
                                 'verifier_ref, auditor_ref, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)',
                                 (sid, code[:3], c['status'], c['evidence_url'], c['observed_at_utc'], c['evidence_sha256'],
                                  _ref(ver), _ref(aud), at, at))
                v = sdd.validate(conn, sid, res['p05_row'], now=now)
                if v['status'] != 'SUCCESS':
                    conn.execute('ROLLBACK')
                    out.append({'host': host, 'supplier_id': sid, 'action': 'NO_VALIDAT', 'reason': v['reason']})
                    continue
                conn.execute('COMMIT')
            except sqlite3.Error:
                conn.execute('ROLLBACK')
                raise
            out.append({'host': host, 'supplier_id': sid, 'action': 'VALIDAT', 'unique_global_key': v['data']['unique_global_key']})
    finally:
        conn.close()
    return make_result('SUCCESS', data={'contract': CONTRACT, 'suppliers': out})


def counted(root: str | Path = '.', *, db: str | Path | None = None) -> dict[str, Any]:
    """Args: arrel i base rlf.sqlite. Returns: el valor del comptador canònic supplier_prelaunch_validated sobre aquesta base."""
    from governance import canonical_counters as cc
    p = Path(db or Path(root) / DB)
    conn = sqlite3.connect(p.resolve().as_uri() + '?mode=ro', uri=True)
    try:
        return cc.count('supplier_prelaunch_validated', conn, allowed=cc.load_registry(root)['objects']['rlf'])
    finally:
        conn.close()


if __name__ == '__main__':
    import json as _json
    print(_json.dumps(load('.'), ensure_ascii=False, indent=1))
