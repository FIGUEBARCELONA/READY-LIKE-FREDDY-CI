"""P-02 (RLF, lot 145): prefilter of the discovered sellers, tranche B (generic TLDs), one queue per job (read-only).

Uses an identical copy of the RLF tree code (scripts/p02b/rlfmini, SHA-256 in rlfmini_sha256.txt, checked before running).
For each domain of rlfmini/inputs/queue_<QUEUE>.json (the public F1 generic-TLD list, D-145-01): robots.txt
fail-closed, crawl-delay and 5 s per host, one GET of the home page, 401/403/429 stops the domain (DomainGuard), prefilter
N-19. Worker threads split the hosts (no host in two threads); each thread has its own throttle and guard.
Output: out_data/ (rows_<QUEUE>.csv.gz, pages_<QUEUE>.tar with PASSA/PARCIAL/HOLD_CONTINGUT pages, manifest_<QUEUE>.json).
Usage: python3 p02_screen_runner.py <QUEUE> out_data
"""
from __future__ import annotations

import hashlib
import http.client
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
from tools import p02_screen as ps, prefilter as pf  # noqa: E402

UA = 'RLF-CI/1.0 (+https://github.com/FIGUEBARCELONA/ready-like-freddy-ci; P-02 prefilter, read-only)'
QUEUE = sys.argv[1]
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else 'out_data')
THREADS = 24


def fetch(url: str) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'text/html,text/plain;q=0.9,*/*;q=0.5'})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read(pf.MAX_BYTES + 1)[:pf.MAX_BYTES]
    except urllib.error.HTTPError as e:
        return e.code, b''
    except http.client.HTTPException as e:
        raise OSError(type(e).__name__) from e


def main() -> int:
    expected = {l.split(None, 1)[1].strip(): l.split()[0] for l in (HERE / 'rlfmini_sha256.txt').read_text().splitlines()}
    actual = {f'./{p.relative_to(MINI).as_posix()}': hashlib.sha256(p.read_bytes()).hexdigest()
              for p in sorted(MINI.rglob('*')) if p.is_file() and '__pycache__' not in p.parts}
    assert actual == expected, 'rlfmini mismatch'
    items = json.loads((MINI / 'inputs' / f'queue_{QUEUE}.json').read_text(encoding='utf-8'))
    terms = pf._terms(MINI)
    started = datetime.now(timezone.utc).isoformat(timespec='seconds')
    with tempfile.TemporaryDirectory() as tmp:
        res = ps.screen(items, fetch, terms, threads=THREADS,
                        throttle_factory=lambda: DomainThrottle(min_interval=5.0, jitter=1.0),
                        guard_factory=lambda i: DomainGuard(Path(tmp) / f'guard_{i}.sqlite3'))
    meta = {'task': 'P-02', 'tranche': 'B', 'user_agent': UA, 'threads': THREADS, 'started_at': started,
            'finished_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'input_sha256': actual[f'./inputs/queue_{QUEUE}.json'], 'rlfmini_sha256': actual}
    man = ps.write_runner_outputs(OUT, QUEUE, res, meta)
    print({'queue': QUEUE, 'rows': man['rows'], 'pages': man['pages'], 'verdicts': man['verdicts']})
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
