"""RLF-RESILIENCE/1.0 (§4.4.5, §4.8, B08-05) — com tolera el sistema les fallades.

Resposta canònica: «si una part falla, el sistema conté la fallada i continua operant amb la resta».
| Fallada     | Exemple            | Tolerància          | Aquí                                                        |
| Component   | Worker falla       | Aïllament           | isolate()                                                   |
| Dependència | Font no respon     | Reintent / fallback | retry(), CircuitBreaker (degradació gradual), with_fallback() |
| Operació    | Escriptura falla   | Reintent / registre | atomic_write(), transaction() — mai res a mig escriure     |
| Estat       | Estat corrupte     | Recuperació         | RLF-RECOVERY/1.0 (governance.recovery)                      |
RESILIENCE actua durant l'operació (continuar operant); RECOVERY després d'una interrupció (restaurar l'estat).
Prova semestral (§4.8): els tres tests de fallada del Bloc 08 (xarxa tallada, quota de disc, SIGKILL a mig transacció) sobre una
CÒPIA de l'estat real, amb els camins de codi reals (stripe_gateway, risk_window, monitoring, kb_db.update_row, backup).
"""
from __future__ import annotations

import errno
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from governance import trust as tr
from shared.rlf_core.exit_contract import make_result

CONTRACT_ID = 'RLF-RESILIENCE/1.0'
TRANSIENT_REASONS = frozenset({'STRIPE_UNREACHABLE', 'DEPENDENCY_UNREACHABLE', 'HTTP_429', 'HTTP_5XX', 'TIMEOUT'})
DISK_FULL_ERRNOS = frozenset({errno.ENOSPC, errno.EFBIG, getattr(errno, 'EDQUOT', errno.ENOSPC)})
Result = dict[str, Any]
CODE_ROOT = Path(__file__).resolve().parents[1]


def is_transient(result: Mapping[str, Any]) -> bool:
    """Args: resultat del contracte de sortida. Returns: True si és una fallada temporal de dependència que val la pena reintentar."""
    if result.get('status') in ('SUCCESS', 'SKIPPED'):
        return False
    http = (result.get('meta') or {}).get('http')
    if isinstance(http, int) and (http == 429 or 500 <= http <= 599):
        return True
    return result.get('status') in ('HOLD', 'ERROR') and result.get('reason') in TRANSIENT_REASONS


def retry(op: Callable[[], Result], *, attempts: int = 3, base_delay: float = 0.5, max_delay: float = 8.0,
          transient: Callable[[Mapping[str, Any]], bool] = is_transient, sleep: Callable[[float], None] = time.sleep,
          jitter: Callable[[], float] = random.random) -> Result:
    """Reintent amb espera exponencial i soroll. Args: operació (ha de ser idempotent), intents, esperes, criteri de transitorietat,
    funció d'espera i de soroll (injectables per a proves). Returns: el primer resultat no transitori o l'últim, amb meta.attempts."""
    if attempts < 1:
        return make_result('REJECT', reason='ATTEMPTS_INVALID')
    waits: list[float] = []
    result: Result = make_result('ERROR', reason='NOT_RUN')
    for n in range(1, attempts + 1):
        result = op()
        if not transient(result) or n == attempts:
            break
        wait = min(max_delay, base_delay * (2 ** (n - 1))) * (0.5 + jitter() / 2)
        waits.append(round(wait, 3))
        sleep(wait)
    meta = dict(result.get('meta') or {})
    meta['attempts'] = len(waits) + 1
    meta['waits_s'] = waits
    if result['status'] == 'SUCCESS':
        return {**result, 'meta': meta}
    return make_result(result['status'], reason=result['reason'], meta=meta)


class CircuitBreaker:
    """Degradació gradual d'una dependència: després de `threshold` fallades transitòries seguides queda OBERT durant `cooldown_s`
    (les crides retornen HOLD DEPENDENCY_DEGRADED sense tocar la dependència); després passa a MIG-OBERT i una crida de prova
    decideix si es tanca o torna a obrir-se."""

    def __init__(self, name: str, *, threshold: int = 3, cooldown_s: float = 60.0, clock: Callable[[], float] = time.monotonic) -> None:
        """Args: nom de la dependència, llindar, temps de refredament i rellotge."""
        self.name, self.threshold, self.cooldown_s, self.clock = name, threshold, cooldown_s, clock
        self.failures, self.opened_at, self.transitions = 0, None, []

    @property
    def state(self) -> str:
        """Returns: CLOSED, OPEN o HALF_OPEN."""
        if self.opened_at is None:
            return 'CLOSED'
        return 'HALF_OPEN' if self.clock() - self.opened_at >= self.cooldown_s else 'OPEN'

    def call(self, op: Callable[[], Result]) -> Result:
        """Args: operació. Returns: resultat de l'operació, o HOLD DEPENDENCY_DEGRADED si el circuit és obert."""
        if self.state == 'OPEN':
            return make_result('HOLD', reason='DEPENDENCY_DEGRADED', meta={'dependency': self.name, 'circuit': 'OPEN'})
        result = op()
        if is_transient(result):
            self.failures += 1
            if self.state == 'HALF_OPEN' or self.failures >= self.threshold:
                self.opened_at = self.clock()
                self.transitions.append('OPEN')
        else:
            if self.opened_at is not None:
                self.transitions.append('CLOSED')
            self.failures, self.opened_at = 0, None
        return result


def with_fallback(primary: Callable[[], Result], fallback: Callable[[], Result]) -> Result:
    """Args: operació principal i alternativa. Returns: el resultat principal si no és una fallada transitòria; si ho és, el de
    l'alternativa amb meta.fallback_used=True i el motiu original."""
    first = primary()
    if not is_transient(first):
        return first
    alt = fallback()
    meta = {**(alt.get('meta') or {}), 'fallback_used': True, 'primary_reason': first.get('reason')}
    return {**alt, 'meta': meta} if alt['status'] == 'SUCCESS' else make_result(alt['status'], reason=alt['reason'], meta=meta)


def isolate(tasks: Mapping[str, Callable[[], Result]]) -> Result:
    """Aïllament de components: cada tasca s'executa per separat; una excepció o fallada no atura les altres. Args: {nom: tasca}.
    Returns: SUCCESS si totes van bé; HOLD DEGRADED_PARTIAL amb el detall si alguna falla (la resta continua i es reporta)."""
    results: dict[str, Result] = {}
    for name, task in tasks.items():
        try:
            results[name] = task()
        except Exception as exc:  # noqa: BLE001 — l'aïllament ha de contenir qualsevol fallada del component
            results[name] = make_result('ERROR', reason='COMPONENT_EXCEPTION', meta={'error': f'{type(exc).__name__}: {exc}'})
    failed = sorted(n for n, r in results.items() if r.get('status') not in ('SUCCESS', 'SKIPPED'))
    summary = {n: {'status': r['status'], 'reason': r.get('reason')} for n, r in results.items()}
    if failed:
        return make_result('HOLD', reason='DEGRADED_PARTIAL', meta={'failed': failed, 'results': summary})
    return make_result('SUCCESS', data={'results': summary})


def atomic_write(path: str | Path, data: bytes) -> Result:
    """Escriptura que mai deixa un fitxer a mig escriure. Args: destí i contingut. Returns: SUCCESS; HOLD DISK_FULL si el disc o la
    quota s'omplen (el fitxer original queda intacte i no queda cap temporal); ERROR per a altres fallades d'E/S."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.rlf_atomic_', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return make_result('SUCCESS', data={'path': str(path), 'bytes': len(data)})
    except OSError as exc:
        reason = 'DISK_FULL' if exc.errno in DISK_FULL_ERRNOS else 'WRITE_FAILED'
        return make_result('HOLD' if reason == 'DISK_FULL' else 'ERROR', reason=reason, meta={'errno': exc.errno, 'path': str(path)})
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def transaction(conn: sqlite3.Connection, work: Callable[[sqlite3.Connection], Any]) -> Result:
    """Unitat de treball SQLite tot-o-res. Args: connexió (isolation_level=None) i funció. Returns: SUCCESS amb el valor; HOLD
    STORAGE_FULL si el disc s'omple; ERROR altrament. En qualsevol fallada es fa ROLLBACK: res a mig escriure."""
    try:
        conn.execute('BEGIN IMMEDIATE')
        value = work(conn)
        conn.execute('COMMIT')
        return make_result('SUCCESS', data={'value': value})
    except sqlite3.Error as exc:
        if conn.in_transaction:
            conn.execute('ROLLBACK')
        full = 'full' in str(exc).lower() or isinstance(exc, sqlite3.OperationalError) and 'disk' in str(exc).lower()
        return make_result('HOLD' if full else 'ERROR', reason='STORAGE_FULL' if full else 'TRANSACTION_FAILED', meta={'error': str(exc)})


# ---------------------------------------------------------------- proves de fallada (semestral, sobre còpia de l'estat real)

def _db_health(root: Path) -> dict[str, Any]:
    """Args: arrel. Returns: per base: integrity_check, auditoria de hashos de fila, diari pendent i SHA-256."""
    from governance.recovery import db_internally_valid, settle_journals
    settled = settle_journals(root)
    out = {}
    for db in sorted((root / tr.DB_DIR).glob('*.sqlite')):
        rel = db.relative_to(root).as_posix()
        out[rel] = {'valid': db_internally_valid(db)['status'] == 'SUCCESS', 'sha256': tr._file_sha256(db)[0],
                    'journal_left': any(Path(str(db) + s).exists() for s in ('-journal', '-wal'))}
    return {'dbs': out, 'settled': settled}


def _copy(root: Path, work: Path, name: str) -> Path:
    """Args: arrel, treball i nom. Returns: còpia de l'arrel per a una prova."""
    dest = work / name / Path(root).resolve().name  # C-087-03: Path('.').name és buit
    shutil.copytree(root, dest, ignore=shutil.ignore_patterns(*tr.EXCLUDED_DIRS))
    return dest


def _after(copy: Path, declared: Mapping[str, str]) -> dict[str, Any]:
    """Args: còpia i canvis legítims declarats. Returns: salut de les bases i resultat de verify_integrity (cap fitxer corrupte)."""
    from governance.integrity import verify_integrity
    health = _db_health(copy)
    integ = verify_integrity(copy, declared_changes=declared)
    return {'db_health': health['dbs'], 'journals_settled': health['settled'], 'verify_integrity': integ['status'],
            'integrity_problems': [(p['problem'], p['path']) for p in (integ['meta'] or {}).get('problems', [])]}


def network_drill(root: str | Path, workdir: str | Path) -> Result:
    """Xarxa tallada a l'entorn de prova: un emulador local de Stripe respon i després s'atura. Comprova reintent amb espera, obertura
    del circuit (degradació), webhook en HOLD sense escriure res, monitoratge UNKNOWN sense canvi d'estat i tancament del circuit en
    tornar la xarxa. Args: arrel real i directori de treball. Returns: SUCCESS amb l'evidència; FAILURE altrament."""
    import hashlib
    import hmac
    import threading
    from datetime import datetime, timezone
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from commercial import monitoring, stripe_gateway as gw
    from commercial.risk_window import handle_payment_webhook

    class Handler(BaseHTTPRequestHandler):
        """Emulador local mínim de l'API de Stripe (només GET de sessió) per a l'entorn de prova."""

        def do_GET(self) -> None:  # noqa: N802
            """Respon una sessió pagada de prova."""
            body = json.dumps({'id': 'cs_test_net', 'payment_status': 'paid', 'amount_total': 6000, 'currency': 'eur', 'payment_intent': 'pi_test_net'}).encode()
            self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(body)))
            self.end_headers(); self.wfile.write(body)

        def log_message(self, *a: Any) -> None:
            """Silencia el registre per petició del servidor de prova."""

    root, work = Path(root), Path(workdir)
    copy = _copy(root, work, 'network')
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    saved = {k: os.environ.get(k) for k in ('STRIPE_SECRET_KEY', 'STRIPE_API_BASE', 'RLF_STRIPE_RETRY_ATTEMPTS', 'RLF_STRIPE_RETRY_BASE_S')}
    os.environ.update({'STRIPE_SECRET_KEY': 'sk_test_RESILIENCE_DRILL_NOT_A_KEY', 'STRIPE_API_BASE': f'http://127.0.0.1:{port}',
                       'RLF_STRIPE_RETRY_ATTEMPTS': '3', 'RLF_STRIPE_RETRY_BASE_S': '0.01'})
    try:
        up = gw.lookup_checkout_session('cs_test_net')
        server.shutdown(); server.server_close(); thread.join(5)  # tall de xarxa
        cut = gw.lookup_checkout_session('cs_test_net')
        breaker = CircuitBreaker('stripe', threshold=2, cooldown_s=0.2)
        op = lambda: gw._request('GET', '/v1/checkout/sessions/cs_test_net')  # noqa: E731
        calls = [breaker.call(op)['reason'] for _ in range(3)]
        db = copy / 'data/db/commercial.sqlite'
        conn = sqlite3.connect(db, isolation_level=None)
        before_rows = conn.execute('SELECT COUNT(*) FROM processed_webhooks').fetchone()[0]
        secret = 'whsec_RESILIENCE_DRILL'
        event = {'id': 'evt_test_net', 'type': 'checkout.session.completed', 'data': {'object': {'id': 'cs_test_net', 'payment_status': 'paid',
                 'amount_total': 6000, 'metadata': {'offer_id': 'TEST-NET'}}}}
        payload = json.dumps(event).encode()
        ts = int(datetime.now(timezone.utc).timestamp())
        sig = f't={ts},v1=' + hmac.new(secret.encode(), f'{ts}.'.encode() + payload, hashlib.sha256).hexdigest()
        hook = handle_payment_webhook(conn, payload, sig, secret, now=datetime.now(timezone.utc), payment_lookup=gw.lookup_checkout_session)
        after_rows = conn.execute('SELECT COUNT(*) FROM processed_webhooks').fetchone()[0]
        conn.close()
        mon = monitoring.fetch_and_classify(f'http://127.0.0.1:{port}/product', timeout=2)
        server2 = ThreadingHTTPServer(('127.0.0.1', port), Handler)  # torna la xarxa
        t2 = threading.Thread(target=server2.serve_forever, daemon=True)
        t2.start()
        time.sleep(0.25)
        restored = breaker.call(op)
        server2.shutdown(); server2.server_close(); t2.join(5)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    post = _after(copy, {})
    evidence = {'lookup_with_network': (up.get('data') or {}).get('status'), 'lookup_network_cut': {'status': cut.get('status'), 'reason': cut.get('reason')},
                'breaker_calls': calls, 'breaker_after_network_back': {'status': restored['status'], 'state': breaker.state, 'transitions': breaker.transitions},
                'webhook_during_cut': {'status': hook['status'], 'reason': hook['reason']}, 'processed_webhooks_rows': [before_rows, after_rows],
                'monitoring_during_cut': {k: mon['data'].get(k) for k in ('outcome', 'reason', 'http_status')}, **post}
    shutil.rmtree(work / 'network')
    ok = (up.get('status') == 'SUCCESS' and (up.get('data') or {}).get('status') == 'succeeded' and cut.get('reason') == 'STRIPE_UNREACHABLE' and calls[-1] == 'DEPENDENCY_DEGRADED'
          and hook['status'] == 'HOLD' and before_rows == after_rows and evidence['monitoring_during_cut']['outcome'] == 'STALE' and restored['status'] == 'SUCCESS' and breaker.state == 'CLOSED'
          and post['verify_integrity'] == 'SUCCESS' and all(v['valid'] and not v['journal_left'] for v in post['db_health'].values()))
    return make_result('SUCCESS', data=evidence) if ok else make_result('FAILURE', reason='NETWORK_DRILL_FAILED', meta=evidence)


_CHILD_QUOTA = r"""
import json, os, resource, signal, sqlite3, sys
root = sys.argv[1]; sys.path.insert(0, sys.argv[-1])  # codi del repositori; dades de la còpia
from kb.kb_db import update_row
from governance.resilience import atomic_write
from governance import backup
kb = os.path.join(root, 'data/db/kb.sqlite')
limit = os.path.getsize(kb) + 65536
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
conn = sqlite3.connect(kb, isolation_level=None)
key = conn.execute('SELECT id FROM identities ORDER BY id LIMIT 1').fetchone()[0]
u = update_row(conn, 'identities', 'id', key, {'construction_summary': 'Q' * (4 * 1024 * 1024)}, reason='RESILIENCE quota drill', evidence_ref='DRILL')
conn.close()
target = os.path.join(root, 'data/commercial/business_contact.json')
w = atomic_write(target, b'X' * (limit + 1))  # més gran que la quota per fitxer, sigui quina sigui la mida de la KB (C-148-03)
b = backup.backup(root, sys.argv[2], kind='MANUAL', require_trusted=False)
print(json.dumps({'update_row': [u['status'], u['reason'], (u['meta'] or {}).get('error')], 'atomic_write': [w['status'], w['reason']],
                  'backup': [b['status'], b['reason'], (b['meta'] or {}).get('error')], 'limit_bytes': limit}))
"""


def _mount_tmpfs(path: Path, size: int) -> bool:
    """Args: punt de muntatge i mida en bytes. Returns: True si s'ha muntat un tmpfs limitat (cal privilegi; si no, False)."""
    path.mkdir(parents=True, exist_ok=True)
    return subprocess.run(['mount', '-t', 'tmpfs', '-o', f'size={size}', 'rlf_quota', str(path)], capture_output=True).returncode == 0


def _tree_bytes(root: Path) -> int:
    """Args: arrel. Returns: bytes que ocupa una còpia de l'arbre, amb cada fitxer arrodonit a blocs de 4 KiB."""
    return sum(-(-f.stat().st_size // 4096) * 4096 for f in root.rglob('*') if f.is_file() and not set(f.parts) & {'__pycache__', *tr.EXCLUDED_DIRS})


def _fits_in_memory(size: int) -> bool:
    """C-211-26. Args: mida del tmpfs. Returns: si ocupa com a molt un quart de la memòria de la màquina (la còpia de l'arbre de 8,3 GB en
    un tmpfs va fer matar el tancament del lot 210 per falta de memòria)."""
    return size * 4 <= os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES')


def _mount_disk_image(mnt: Path, size: int) -> bool:
    """C-211-26. Args: punt de muntatge i mida en bytes. Returns: True si s'ha muntat una imatge ext4 dispersa de mida limitada, al costat del
    punt de muntatge i sobre disc real (cal privilegi i mkfs.ext4; si no, False i sense deixar cap fitxer)."""
    mnt.mkdir(parents=True, exist_ok=True)
    img = mnt.with_suffix('.img')
    with open(img, 'wb') as fh:
        fh.truncate(max(size, 64 << 20))
    try:
        ok = all(subprocess.run(c, capture_output=True).returncode == 0
                 for c in (['mkfs.ext4', '-q', '-F', '-m', '0', str(img)], ['mount', '-o', 'loop', str(img), str(mnt)]))
    except FileNotFoundError:
        ok = False
    if not ok:
        img.unlink()
    return ok


def _fill(mnt: Path, leave: int) -> Path:
    """Args: disc muntat i bytes que han de quedar lliures. Returns: fitxer que n'ocupa la resta (reservat, sense escriure'l)."""
    filler = mnt / 'farciment'
    with open(filler, 'wb') as fh:
        os.posix_fallocate(fh.fileno(), 0, shutil.disk_usage(mnt).free - leave)
    return filler


def _quota_ops(copy: Path, repo: Path) -> dict[str, Any]:
    """Operacions reals sota quota: actualització gran de la KB, escriptura atòmica i backup. Args: còpia i repositori.
    Returns: resultat de cada operació."""
    from kb.kb_db import update_row
    from governance import backup as bk
    conn = sqlite3.connect(copy / 'data/db/kb.sqlite', isolation_level=None)
    try:
        key = conn.execute('SELECT id FROM identities ORDER BY id LIMIT 1').fetchone()[0]
        u = update_row(conn, 'identities', 'id', key, {'construction_summary': 'Q' * (4 * 1024 * 1024)}, reason='RESILIENCE quota drill', evidence_ref='DRILL')
    finally:
        conn.close()
    w = atomic_write(copy / 'data/commercial/business_contact.json', b'X' * (4 * 1024 * 1024))
    b = bk.backup(copy, repo, kind='MANUAL', require_trusted=False)
    return {'update_row': [u['status'], u['reason'], (u['meta'] or {}).get('error')], 'atomic_write': [w['status'], w['reason']],
            'backup': [b['status'], b['reason'], (b['meta'] or {}).get('error')]}


def disk_quota_drill(root: str | Path, workdir: str | Path) -> Result:
    """Disc temporalment ple. Mode preferent: la còpia i el repositori de backup viuen en un tmpfs de mida limitada (quota d'espai
    TOTAL real, amb només ~256 KB lliures) o, si la còpia no cap folgada a la memòria (C-211-26), en una imatge ext4 de mida limitada sobre
    disc, amb la mateixa quota total; mode de reserva sense privilegi: procés fill amb RLIMIT_FSIZE (quota per fitxer,
    declarada com a tal). Amb el codi real s'intenta una actualització gran de la KB, una escriptura atòmica i un backup. Exigeix:
    totes fallen netament, la KB queda idèntica, cap temporal, cap instantània, bases íntegres i verify_integrity net.
    Args: arrel real i directori. Returns: SUCCESS/FAILURE."""
    root, work = Path(root), Path(workdir)
    mnt = work / 'quota'
    need = _tree_bytes(root)
    size = int(need * 1.3) + (8 << 20)
    in_memory = _fits_in_memory(size) and _mount_tmpfs(mnt, size)
    mounted = in_memory or _mount_disk_image(mnt, size)
    filler: Path | None = None
    try:
        copy = _copy(root, work, 'quota')
        repo = mnt / 'repo'
        kb_before = tr._file_sha256(copy / 'data/db/kb.sqlite')[0]
        if mounted and not in_memory:
            filler = _fill(mnt, 256 << 10)
            child, rc, mode = _quota_ops(copy, repo), 0, 'DISK_TOTAL_SPACE_QUOTA'
        elif mounted:
            used = int(subprocess.run(['df', '--output=used', '-B1', str(mnt)], capture_output=True, text=True).stdout.split()[-1])
            subprocess.run(['mount', '-o', f'remount,size={used + (256 << 10)}', str(mnt)], check=True, capture_output=True)
            child, rc, mode = _quota_ops(copy, repo), 0, 'TMPFS_TOTAL_SPACE_QUOTA'
        else:
            proc = subprocess.run([sys.executable, '-I', '-c', _CHILD_QUOTA, str(copy), str(repo), str(CODE_ROOT)], capture_output=True, text=True, timeout=300)
            try:
                child = json.loads(proc.stdout.strip().splitlines()[-1])
            except (IndexError, ValueError):
                child = {'stdout': proc.stdout[-500:], 'stderr': proc.stderr[-500:]}
            rc, mode = proc.returncode, 'RLIMIT_FSIZE_PER_FILE_QUOTA'
        if filler:
            filler.unlink()  # alliberar per verificar
        elif mounted:
            subprocess.run(['mount', '-o', f'remount,size={need * 2 + (64 << 20)}', str(mnt)], check=True, capture_output=True)  # alliberar per verificar
        leftovers = [p.relative_to(copy).as_posix() for p in copy.rglob('.rlf_atomic_*')] + ([p.name for p in repo.rglob('.part_*')] if repo.exists() else [])
        snapshots = len(list((repo / 'snapshots').glob('*.json'))) if (repo / 'snapshots').is_dir() else 0
        post = _after(copy, {})
        evidence = {'mode': mode, 'child_returncode': rc, 'child': child, 'kb_unchanged': tr._file_sha256(copy / 'data/db/kb.sqlite')[0] == kb_before,
                    'temp_leftovers': leftovers, 'snapshots_written': snapshots, **post}
    finally:
        if mounted:
            subprocess.run(['umount', str(mnt)], capture_output=True)
        shutil.rmtree(mnt, ignore_errors=True)
        mnt.with_suffix('.img').unlink(missing_ok=True)
    backup_must_fail = mode in ('TMPFS_TOTAL_SPACE_QUOTA', 'DISK_TOTAL_SPACE_QUOTA')
    ok = (rc == 0 and child.get('update_row', [None])[0] == 'ERROR' and child.get('atomic_write') == ['HOLD', 'DISK_FULL']
          and (child.get('backup', [None])[0] == 'ERROR' or not backup_must_fail) and evidence['kb_unchanged'] and not leftovers
          and (snapshots == 0 or not backup_must_fail)
          and post['verify_integrity'] == 'SUCCESS' and all(v['valid'] and not v['journal_left'] for v in post['db_health'].values()))
    return make_result('SUCCESS', data=evidence) if ok else make_result('FAILURE', reason='DISK_QUOTA_DRILL_FAILED', meta=evidence)


_CHILD_SIGKILL = r"""
import os, signal, sqlite3, sys
root = sys.argv[1]; sys.path.insert(0, sys.argv[-1])  # codi del repositori; dades de la còpia
from kb.kb_db import update_row
conn = sqlite3.connect(os.path.join(root, 'data/db/kb.sqlite'), isolation_level=None)
keys = [r[0] for r in conn.execute('SELECT id FROM identities ORDER BY id LIMIT 3')]
state = {'n': 0}
def trace(sql):
    if sql.startswith('INSERT INTO kb_change_log'):
        state['n'] += 1
        if state['n'] == 3:
            os.kill(os.getpid(), signal.SIGKILL)  # a mig de la 3a transacció: UPDATE fet, registre de canvi pendent, sense COMMIT
conn.set_trace_callback(trace)
for i, key in enumerate(keys):
    update_row(conn, 'identities', 'id', key, {'construction_summary': f'RESILIENCE drill {i}'}, reason='RESILIENCE sigkill drill', evidence_ref='DRILL')
"""


def sigkill_drill(root: str | Path, workdir: str | Path) -> Result:
    """Reinici de procés a mig transacció: un fill fa 3 actualitzacions reals de la KB i mor per SIGKILL a mig de la tercera.
    Exigeix: les 2 primeres confirmades i registrades al kb_change_log, la 3a inexistent, base íntegra i hashos de fila correctes,
    i verify_integrity net amb el canvi legítim de la base declarat. Args: arrel real i directori. Returns: SUCCESS/FAILURE."""
    root, work = Path(root), Path(workdir)
    copy = _copy(root, work, 'sigkill')
    kb = copy / 'data/db/kb.sqlite'
    conn = sqlite3.connect(kb)
    keys = [r[0] for r in conn.execute('SELECT id FROM identities ORDER BY id LIMIT 3')]
    log_before = conn.execute('SELECT COUNT(*) FROM kb_change_log').fetchone()[0]
    conn.close()
    proc = subprocess.run([sys.executable, '-I', '-c', _CHILD_SIGKILL, str(copy), str(CODE_ROOT)], capture_output=True, text=True, timeout=300)
    hot = Path(str(kb) + '-journal').exists()
    post = _after(copy, {'data/db/kb.sqlite': 'dues transaccions confirmades abans del SIGKILL (estat transaccionat legítim)'})
    conn = sqlite3.connect(kb)
    values = [conn.execute('SELECT construction_summary FROM identities WHERE id=?', (k,)).fetchone()[0] for k in keys]
    log_after = conn.execute('SELECT COUNT(*) FROM kb_change_log').fetchone()[0]
    conn.close()
    evidence = {'child_returncode': proc.returncode, 'hot_journal_after_kill': hot, 'values_after': values,
                'kb_change_log_delta': log_after - log_before, **post}
    shutil.rmtree(work / 'sigkill')
    ok = (proc.returncode == -9 and hot and values[0] == 'RESILIENCE drill 0' and values[1] == 'RESILIENCE drill 1'
          and values[2] != 'RESILIENCE drill 2' and evidence['kb_change_log_delta'] == 2 and post['verify_integrity'] == 'SUCCESS'
          and all(v['valid'] and not v['journal_left'] for v in post['db_health'].values()))
    return make_result('SUCCESS', data=evidence) if ok else make_result('FAILURE', reason='SIGKILL_DRILL_FAILED', meta=evidence)


def semiannual_drill(root: str | Path, workdir: str | Path) -> Result:
    """Prova semestral (§4.8): les tres fallades sobre còpies de l'estat real, aïllades entre elles. Args: arrel i directori.
    Returns: SUCCESS si totes tres passen i l'arrel real continua de confiança; HOLD DEGRADED_PARTIAL amb el detall altrament."""
    before = tr.evaluate_trust(root)
    if before['status'] != 'SUCCESS':
        return make_result('HOLD', reason='REAL_ROOT_NOT_TRUSTED_BEFORE_DRILL', meta={'trust_reason': before['reason']})
    res = {}
    for name, fn in (('network', network_drill), ('disk_quota', disk_quota_drill), ('sigkill', sigkill_drill)):
        try:
            res[name] = fn(root, workdir)
        except Exception as exc:  # noqa: BLE001 — una prova que peta no ha d'impedir les altres (aïllament)
            res[name] = make_result('ERROR', reason='DRILL_EXCEPTION', meta={'error': f'{type(exc).__name__}: {exc}'})
    after = tr.evaluate_trust(root)
    evidence = {n: {'status': r['status'], 'reason': r['reason'], 'detail': r['data'] or r['meta']} for n, r in res.items()}
    evidence['real_root_after'] = after['status']
    if all(r['status'] == 'SUCCESS' for r in res.values()) and after['status'] == 'SUCCESS':
        return make_result('SUCCESS', data=evidence)
    return make_result('HOLD', reason='DEGRADED_PARTIAL', meta=evidence)
