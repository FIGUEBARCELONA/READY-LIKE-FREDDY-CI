"""N-22 (RLF, lot 140): F4 snowball on the CI runner (read-only).

Uses an identical copy of the RLF tree code (scripts/n22/rlfmini, SHA-256 in rlfmini_sha256.txt, checked before running):
seeds are the confirmed shops (prefilter PASSA on custodied home pages, rlfmini/inputs/seeds.json). For each host: robots.txt
fail-closed, 5 s per host, one GET of the home page and at most two partner/link pages of the same site; 401/403/429 stops
the domain (DomainGuard). New external domains are candidates with their origin link; their home page is read and
prefiltered, and PASSA ones feed the next round (max round 3, max 800 hosts). The list of already known domains stays in the
RLF tree (it is applied after ingestion). Output: out_data/ (pages.tar, candidates.csv.gz, manifest.json, inputs/seeds.json).
"""
from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
MINI = HERE / 'rlfmini'
sys.path.insert(0, str(MINI))
from projects.rlf_suppliers_eu27.domain_guard import DomainGuard  # noqa: E402
from projects.rlf_suppliers_eu27.throttle import DomainThrottle  # noqa: E402
from tools import f4_snowball as f4, prefilter as pf  # noqa: E402

UA = 'RLF-CI/1.0 (+https://github.com/FIGUEBARCELONA/ready-like-freddy-ci; N-22 read-only)'
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else 'out_data')


def fetch(url: str) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'text/html,text/plain;q=0.9,*/*;q=0.5'})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read(pf.MAX_BYTES + 1)[:pf.MAX_BYTES]
    except urllib.error.HTTPError as e:
        return e.code, b''


def main() -> int:
    expected = {l.split(None, 1)[1].strip(): l.split()[0] for l in (HERE / 'rlfmini_sha256.txt').read_text().splitlines()}
    actual = {f'./{p.relative_to(MINI).as_posix()}': hashlib.sha256(p.read_bytes()).hexdigest()
              for p in sorted(MINI.rglob('*')) if p.is_file() and '__pycache__' not in p.parts}
    assert actual == expected, 'rlfmini mismatch'
    seeds = f4.read_seeds(MINI / 'inputs')
    terms = pf._terms(MINI)
    started = datetime.now(timezone.utc).isoformat(timespec='seconds')
    with tempfile.TemporaryDirectory() as tmp:
        guard = DomainGuard(Path(tmp) / 'guard.sqlite3')
        res = f4.snowball(seeds, set(), fetch, terms, throttle=DomainThrottle(min_interval=5.0, jitter=1.0), guard=guard)
    meta = {'task': 'N-22', 'user_agent': UA, 'started_at': started, 'finished_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'rlfmini_sha256': actual, 'terms': [list(t) for t in terms], 'max_round': f4.MAX_ROUND, 'max_hosts': f4.MAX_HOSTS}
    man = f4.write_outputs(OUT, res, meta)
    (OUT / 'inputs').mkdir(exist_ok=True)
    shutil.copy(MINI / 'inputs' / 'seeds.json', OUT / 'inputs' / 'seeds.json')
    print({'hosts': len(man['hosts']), 'pages': man['pages'], 'candidates': man['candidates'], 'by_round': man['by_round'],
           'verdicts': man['candidate_verdicts'], 'budget_exhausted': man['budget_exhausted']})
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
