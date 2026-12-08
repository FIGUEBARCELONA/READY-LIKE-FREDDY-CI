"""P-02b (RLF, lot 150; read deadline lot 153; fetch deadline lot 159; per-host deadline and stack diagnostics lot 167): prefilter + S01-S12 collection in one job, so no internal list is ever published (M-149-01).

The CI repository is public and must not hold the session's derived lists (which sellers passed the prefilter). Instead each
job re-runs the identical prefilter (scripts/p02x/rlfmini, SHA-256 checked, same code as lot 145) on a contiguous part of a
public queue (D-145-01), and immediately runs the read-only S01-S12 collector (scripts/b02_16_collect.py rules: GET only,
robots fail-closed, >= 6 s per domain, 401/403/429 stops the host, no forms, no cart, no payment) on the hosts whose verdict is
PASSA or PARCIAL. Both outputs are encrypted (CMS) before they leave the runner.
Usage: python3 p02x_runner.py <A|B> <QUEUE> <PART 1-based> <PARTS> out_data
"""
from __future__ import annotations

import hashlib
import http.client
import json
import sys
import tempfile
import threading
import traceback
import os
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

# Lot 153 (M-152-01): a response that drips bytes slower than the socket timeout kept one prefilter job reading until the 300-min
# step limit (no output twice for the same queue range). Every HTTP response read now has a hard wall-clock deadline; past it the
# read raises TimeoutError (an OSError), which the prefilter and the collector already record as a network failure (HOLD).
import http.client as _hc  # noqa: E402
READ_DEADLINE_S = 90


def _read_with_deadline(self, amt=None):
    t0 = self.__dict__.setdefault('_rlf_t0', time.monotonic())
    want = float('inf') if amt is None else amt
    out, n = [], 0
    while n < want:
        if time.monotonic() - t0 > READ_DEADLINE_S:
            raise TimeoutError('RLF_READ_DEADLINE')
        b = self.read1(int(min(65536, want - n)))  # returns what has arrived, so the deadline is checked between arrivals
        if not b:
            break
        out.append(b)
        n += len(b)
    return b''.join(out)


_hc.HTTPResponse.read = _read_with_deadline

HERE = Path(__file__).resolve().parent
MINI = HERE / 'rlfmini'
sys.path.insert(0, str(MINI))
sys.path.insert(0, str(HERE))
from projects.rlf_suppliers_eu27.domain_guard import DomainGuard  # noqa: E402
from projects.rlf_suppliers_eu27.throttle import DomainThrottle  # noqa: E402
from tools import p02_screen as ps, prefilter as pf  # noqa: E402
import b02_16_collect as col  # noqa: E402

UA = 'RLF-CI/1.0 (+https://github.com/FIGUEBARCELONA/ready-like-freddy-ci; P-02 prefilter and S01-S12 collection, read-only)'
TRANCHE, QUEUE, PART, PARTS = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
OUT = Path(sys.argv[5] if len(sys.argv) > 5 else 'out_data')
NAME = f'{TRANCHE}_{QUEUE}-{PART}of{PARTS}'
THREADS = 24
T0 = time.monotonic()
BUDGET_S = 270 * 60  # stop starting new hosts before the 300-min step limit; every finished host is already written


# Lot 159 (M-152-01): with the read deadline, two parts (A_EU-67of96, B_G12-95of96) still ran into the 300-min step limit with no
# output. The read deadline only covers HTTPResponse.read; DNS resolution (getaddrinfo has no timeout) and a status line or headers
# dripped byte by byte (HTTPResponse.begin, before read) were still unbounded. Every prefilter fetch now runs in a daemon thread with
# a hard wall-clock deadline; past it the fetch raises TimeoutError (an OSError), recorded by the prefilter as a network failure
# (HOLD_XARXA), exactly like any other network error. The stuck daemon thread is abandoned and the process exits normally.
FETCH_DEADLINE_S = 120


def _fetch(url: str) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'text/html,text/plain;q=0.9,*/*;q=0.5'})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read(pf.MAX_BYTES + 1)[:pf.MAX_BYTES]
    except urllib.error.HTTPError as e:
        return e.code, b''
    except http.client.HTTPException as e:
        raise OSError(type(e).__name__) from e


def fetch(url: str) -> tuple[int, bytes]:
    box: dict = {}

    def run() -> None:
        try:
            box['r'] = _fetch(url)
        except BaseException as e:  # noqa: BLE001 - re-raised in the caller's thread
            box['e'] = e
    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(FETCH_DEADLINE_S)
    if th.is_alive():
        raise TimeoutError('RLF_FETCH_DEADLINE')
    if 'e' in box:
        raise box['e']
    return box['r']


# Lot 167 (M-152-01): with the fetch deadline the same two parts (24 hosts each) again ran 300 min with no output at all, so the
# stall is outside the network calls (for example a long robots Crawl-delay honoured by the throttle, or CPU-bound parsing). Each
# host is now screened in its own daemon thread with a hard wall-clock deadline; a host past it gets a HOLD_XARXA row with reason
# TEMPS_ESGOTAT_HOST (never PASSA) and the stack of its stuck thread is saved in the encrypted output (diagnostics.json), so the
# cause can be read. The screen output is written as soon as the screen ends, collection keeps its budget, and the process
# exits with os._exit so an abandoned thread can never hold the step until the limit.
HOST_DEADLINE_S = 25 * 60
COLLECT_DEADLINE_S = 25 * 60
DIAG: dict = {'screen_timed_out': [], 'collect_timed_out': [], 'events': []}


def _log(msg: str) -> None:
    line = f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {msg}"
    DIAG['events'].append(line)
    print(line, flush=True)


def _stack(th: threading.Thread) -> str:
    frame = sys._current_frames().get(th.ident)
    return ''.join(traceback.format_stack(frame)) if frame is not None else ''


def _screen_with_deadline(items: list, terms: list, tmp: Path) -> dict:
    rows: list = []
    pages: dict = {}
    lock = threading.Lock()
    queue = sorted(items, key=lambda x: x['host'])
    for b in range(0, len(queue), THREADS):
        batch = []
        for i, it in enumerate(queue[b:b + THREADS]):
            box: dict = {}

            def run(it=it, box=box, i=i) -> None:
                try:
                    box['r'] = ps.screen_host(it, fetch, terms, throttle=DomainThrottle(min_interval=5.0, jitter=1.0),
                                              guard=DomainGuard(tmp / f'guard_{b + i}.sqlite3'))
                except Exception as error:  # noqa: BLE001 - same treatment as p02_screen.screen
                    box['e'] = f'EXCEPCIO:{type(error).__name__}'
            th = threading.Thread(target=run, daemon=True)
            th.start()
            batch.append((it, th, box))
        t_end = time.monotonic() + HOST_DEADLINE_S
        for it, th, box in batch:
            th.join(max(0.0, t_end - time.monotonic()))
            if th.is_alive() or 'e' in box:
                row = {k: it[k] for k in ('domain_key', 'host', 'country', 'sources')}
                row.update({k: '' for k in ps.ROW_FIELDS if k not in row})
                reason = 'TEMPS_ESGOTAT_HOST' if th.is_alive() else box['e']
                row.update(verdict='HOLD_XARXA', reason=reason, page_kept=0, at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
                page = None
                if th.is_alive():
                    DIAG['screen_timed_out'].append({'host': it['host'], 'stack': _stack(th)})
                    _log(f"screen timeout {it['host']}")
            else:
                row, page = box['r']
            with lock:
                rows.append(row)
                if page is not None:
                    pages[row['home_sha256']] = page
        _log(f'screen batch {b // THREADS + 1}: {len(rows)}/{len(queue)} hosts')
    rows.sort(key=lambda r: r['domain_key'])
    return {'rows': rows, 'pages': pages}


def main() -> int:
    expected = {l.split(None, 1)[1].strip(): l.split()[0] for l in (HERE / 'rlfmini_sha256.txt').read_text().splitlines()}
    actual = {f'./{p.relative_to(MINI).as_posix()}': hashlib.sha256(p.read_bytes()).hexdigest()
              for p in sorted(MINI.rglob('*')) if p.is_file() and '__pycache__' not in p.parts}
    assert actual == expected, 'rlfmini mismatch'
    items = json.loads((MINI / 'inputs' / f'{TRANCHE}_queue_{QUEUE}.json').read_text(encoding='utf-8'))
    k = (len(items) + PARTS - 1) // PARTS
    items = items[(PART - 1) * k:PART * k]
    terms = pf._terms(MINI)
    started = datetime.now(timezone.utc).isoformat(timespec='seconds')
    tmp = Path(tempfile.mkdtemp())
    _log(f'{NAME}: screening {len(items)} hosts')
    res = _screen_with_deadline(items, terms, tmp)
    meta = {'task': 'P-02', 'tranche': TRANCHE, 'queue': QUEUE, 'part': PART, 'parts': PARTS, 'user_agent': UA, 'threads': THREADS,
            'started_at': started, 'finished_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'input_sha256': actual[f'./inputs/{TRANCHE}_queue_{QUEUE}.json'], 'rlfmini_sha256': actual}
    meta['screen_timed_out'] = [d['host'] for d in DIAG['screen_timed_out']]
    man = ps.write_runner_outputs(OUT / 'screen', NAME, res, meta)
    _log(f"screen written: {man['rows']} rows, verdicts {man['verdicts']}")
    hosts = [{'host': r['host'], 'home': f"https://{r['host']}/", 'osm': None, 'name': None, 'unit': f"{r.get('country') or 'GEN'}|P02B"}
             for r in res['rows'] if r.get('verdict') in ('PASSA', 'PARCIAL')]
    col.base.OUT = OUT / 'collect'
    (col.base.OUT / 'pages').mkdir(parents=True, exist_ok=True)
    done: list[dict] = []
    skipped: list[str] = []

    def dump(final: bool) -> None:
        (col.base.OUT / 'collect_report.json').write_text(json.dumps(
            {'hosts': len(hosts), 'results': done, 'not_started_budget': skipped, 'at': col.base.now(), 'complete': final,
             'collector': 'b02_16_collect/1.0 (lot 107) via p02x_runner (lot 150)', 'min_gap_s': col.base.MIN_GAP_S,
             'attempt_offsets_s': col.base.ATTEMPT_OFFSETS_S, 'timed_out': [d['host'] for d in DIAG['collect_timed_out']]},
            ensure_ascii=False, indent=1))
    ex = ThreadPoolExecutor(max_workers=12)
    futs = [ex.submit(lambda h=h: None if time.monotonic() - T0 > BUDGET_S else col.work(h)) for h in hosts]
    for h, f in zip(hosts, futs):
        try:
            r = f.result(timeout=max(1.0, min(COLLECT_DEADLINE_S, BUDGET_S + 25 * 60 - (time.monotonic() - T0))))
        except TimeoutError:
            DIAG['collect_timed_out'].append({'host': h['host']})
            skipped.append(h['host'])
            _log(f"collect timeout {h['host']}")
            continue
        if r is None:
            skipped.append(h['host'])
        else:
            done.append(r)
            dump(False)
    dump(not skipped)
    (OUT / 'diagnostics.json').write_text(json.dumps(DIAG, ensure_ascii=False, indent=1))
    print(json.dumps({'name': NAME, 'screened': man['rows'], 'verdicts': man['verdicts'], 'collect_hosts': len(hosts),
                      'collected': len(done), 'not_started_budget': len(skipped)}))
    sys.stdout.flush()
    os._exit(0)  # an abandoned thread (screen or collection past its deadline) must not hold the step until the limit


if __name__ == '__main__':
    main()
