"""N-25 (RLF, lot 143): source comparison pilot on the CI runner (read-only).

Uses an identical copy of the RLF tree code (scripts/n25/rlfmini, SHA-256 in rlfmini_sha256.txt, checked before running).
For each sampled candidate of rlfmini/inputs/plan.json (DE and EE, F1–F5, up to 40 per country and source): robots.txt
fail-closed, 5 s per host, one GET of the home page, 401/403/429 stops the domain (DomainGuard), prefilter N-19 and the
real elapsed time. Output: out_data/ (pages.tar, rows.csv.gz, plan.json, manifest.json).
"""
from __future__ import annotations

import hashlib
import json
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
from tools import prefilter as pf, source_pilot as sp  # noqa: E402

UA = 'RLF-CI/1.0 (+https://github.com/FIGUEBARCELONA/ready-like-freddy-ci; N-25 read-only)'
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
    plan = json.loads((MINI / 'inputs' / 'plan.json').read_text(encoding='utf-8'))
    terms = pf._terms(MINI)
    started = datetime.now(timezone.utc).isoformat(timespec='seconds')
    with tempfile.TemporaryDirectory() as tmp:
        res = sp.run(plan, fetch, terms, throttle=DomainThrottle(min_interval=5.0, jitter=1.0), guard=DomainGuard(Path(tmp) / 'guard.sqlite3'))
    meta = {'task': 'N-25', 'user_agent': UA, 'started_at': started, 'finished_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'rlfmini_sha256': actual, 'terms': [list(t) for t in terms]}
    man = sp.write_outputs(OUT, plan, res, meta)
    print({'rows': man['rows'], 'pages': man['pages']})
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
