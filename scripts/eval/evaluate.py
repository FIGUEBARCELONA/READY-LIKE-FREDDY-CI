"""Evaluate one S01-S12 custody tar with the governed evaluator (tools.s01_s12_dossiers, copied from the open RLF lot).

Usage: python3 -I evaluate.py TAR HOSTS_JSON RUN_ID OUT_JSON (run from this directory). Writes compact dossiers + totals."""
import collections
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tools import p05_dedup as pd, s01_s12_dossiers as sd  # noqa: E402

KIT = Path(__file__).resolve().parent
_load = sd.s11c.load
# D-189-02: the closed carrier registry and its captures live in this kit (data/governance, data/sources), not next to the tar;
# build() loads them from the tar's folder, which left the carrier deduction inactive in runs r2-r6.
sd.s11c.load = lambda _root: _load(KIT)


def main(tar: str, hosts: str, run_id: str, out: str) -> None:
    """Build the dossiers of every host in TAR and write a compact, hash-stamped result."""
    units = {h['host']: h.get('unit') for h in json.load(open(hosts))}
    root = Path(tar).resolve().parent
    r = sd.build(root, Path(tar).name, run_id=run_id, units=units, default_country='')
    if r['status'] != 'SUCCESS':
        raise SystemExit(json.dumps(r))
    d = r['data']
    rows = [{'host': x['host'], 'country': x['country'], 'country_inferred': x['country_inferred'], 'pass_checks': x['pass_checks'],
             'decision': x['decision'], 'reasons': x['reasons'],
             'checks': {k: {kk: (vv[:400] if isinstance(vv, str) else vv) for kk, vv in v.items()
                            if kk in ('status', 'reason', 'evidence_url', 'evidence_sha256', 'observed_at_utc', 'rule', 'missing_field',
                                      'term_days_max', 'carrier', 'examined_sha256')}
                        for k, v in x['checks'].items()}} for x in d['dossiers']]
    col = sd.Collection(Path(tar))
    ids = {}  # P-05: identificadors declarats a les pàgines custodiades (literal i context), per a la validació VIES
    for r0 in col.report['results']:
        cc = next((x['country'] for x in d['dossiers'] if x['host'] == r0['host']), '') or ''
        for q in r0.get('requests', []):
            txt = col.text(q.get('sha256')) if q.get('sha256') else None
            for key, lit in pd.extract(txt, cc) if txt else []:
                i = txt.find(lit)
                e = ids.setdefault(r0['host'], {}).setdefault(key, {'literal': lit, 'pages': [], 'context': txt[max(0, i - 300):i + len(lit) + 300] if i >= 0 else ''})
                if q['sha256'] not in e['pages']:
                    e['pages'].append(q['sha256'])
    for row in rows:
        row['ids'] = ids.get(row['host'], {})
    res = {'run': run_id, 'tar': Path(tar).name, 'tar_sha256': hashlib.sha256(Path(tar).read_bytes()).hexdigest(),
           'evaluator_sha256': {p: hashlib.sha256((Path(__file__).parent / p).read_bytes()).hexdigest()
                                for p in ('tools/s01_s12_dossiers.py', 'tools/s11_termini.py', 'tools/s11_transportista.py', 'tools/p05_dedup.py',
                                          'data/governance/s11_transportistes.json')},
           'hosts': d['hosts'], 'decisions': d['decisions'], 'pass_checks_distribution': d['pass_checks_distribution'],
           'validated': d['validated'], 'pages_with_bad_hash': d['pages_with_bad_hash'],
           'S11': dict(collections.Counter(x['checks']['S11_TERMS_LOGISTICS']['status'] for x in rows)), 'dossiers': rows}
    Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=0), encoding='utf-8')
    print(json.dumps({k: res[k] for k in ('hosts', 'decisions', 'pass_checks_distribution', 'validated', 'S11')}))


if __name__ == '__main__':
    main(*sys.argv[1:5])
