"""N-20 (RLF, lot 138): F2 directory/guide seeds, read-only collection on the CI runner.

Uses an identical copy of the RLF tree code (scripts/n20/rlfmini, SHA-256 in rlfmini_sha256.txt, checked before running):
robots.txt fail-closed and per-host throttle (5 s) from projects/rlf_suppliers_eu27; one GET per seed page; 401/403/429
stops the domain. Output: pages.tar (pages addressed by SHA-256), candidates.csv.gz and manifest.json.
"""
from __future__ import annotations

import hashlib
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
MINI = HERE / 'rlfmini'
sys.path.insert(0, str(MINI))
from projects.rlf_suppliers_eu27.throttle import DomainThrottle  # noqa: E402
from tools import f2_directories as f2  # noqa: E402

UA = 'RLF-CI/1.0 (+https://github.com/FIGUEBARCELONA/ready-like-freddy-ci; N-20 read-only)'
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else 'out_data')


def sha_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def fetch(url: str) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'text/html,text/plain;q=0.9,*/*;q=0.5'})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read(f2.MAX_BYTES + 1)[:f2.MAX_BYTES]
    except urllib.error.HTTPError as e:
        return e.code, b''


def main() -> int:
    expected = {l.split(None, 1)[1].strip(): l.split()[0] for l in (HERE / 'rlfmini_sha256.txt').read_text().splitlines()}
    actual = {f'./{p.relative_to(MINI).as_posix()}': sha_file(p) for p in sorted(MINI.rglob('*')) if p.is_file() and '__pycache__' not in p.parts}
    assert actual == expected, 'rlfmini mismatch'
    seeds_path = f2.latest_seeds(MINI)
    seeds = json.loads(seeds_path.read_text(encoding='utf-8'))
    started = datetime.now(timezone.utc).isoformat(timespec='seconds')
    res = f2.collect(seeds['seeds'], fetch, throttle=DomainThrottle(min_interval=5.0, jitter=1.0))
    meta = {'task': 'N-20', 'seeds_file': seeds_path.name, 'seeds_version': seeds['version'], 'user_agent': UA, 'started_at': started,
            'finished_at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'rlfmini_sha256': actual}
    man = f2.write_outputs(OUT, res, meta)
    print(json.dumps({'pages': man['pages'], 'candidates': man['candidates'],
                      'outcomes': {o: sum(1 for q in man['requests'] if q['outcome'] == o) for o in {q['outcome'] for q in man['requests']}}}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
