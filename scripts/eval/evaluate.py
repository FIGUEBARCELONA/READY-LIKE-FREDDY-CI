"""Evaluate one S01-S12 custody tar with the governed evaluator (tools.s01_s12_dossiers, copied from the open RLF lot).

Usage: python3 -I evaluate.py TAR HOSTS_JSON RUN_ID OUT_JSON (run from this directory). Writes compact dossiers + totals."""
import collections
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tools import s01_s12_dossiers as sd  # noqa: E402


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
    res = {'run': run_id, 'tar': Path(tar).name, 'tar_sha256': hashlib.sha256(Path(tar).read_bytes()).hexdigest(),
           'evaluator_sha256': {p: hashlib.sha256((Path(__file__).parent / p).read_bytes()).hexdigest()
                                for p in ('tools/s01_s12_dossiers.py', 'tools/s11_termini.py', 'tools/s11_transportista.py',
                                          'data/governance/s11_transportistes.json')},
           'hosts': d['hosts'], 'decisions': d['decisions'], 'pass_checks_distribution': d['pass_checks_distribution'],
           'validated': d['validated'], 'pages_with_bad_hash': d['pages_with_bad_hash'],
           'S11': dict(collections.Counter(x['checks']['S11_TERMS_LOGISTICS']['status'] for x in rows)), 'dossiers': rows}
    Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=0), encoding='utf-8')
    print(json.dumps({k: res[k] for k in ('hosts', 'decisions', 'pass_checks_distribution', 'validated', 'S11')}))


if __name__ == '__main__':
    main(*sys.argv[1:5])
