"""B02-11: aturada per domini. 401/403/429 o petició explícita => domini aparcat, ofertes STALE, escalada.

Cap mecanisme d'evasió (ni proxy ni rotació d'IP): un domini aparcat no es torna a consultar fins
que el Nivell 6 en registri la represa. Registre SQLite append-only.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from typing import Any, Callable

from shared.rlf_core.exit_contract import make_result

STOP_STATUSES = frozenset({401, 403, 429})
_DDL = '''
CREATE TABLE IF NOT EXISTS domain_events(event_id INTEGER PRIMARY KEY AUTOINCREMENT, domain TEXT NOT NULL,
  event_type TEXT NOT NULL CHECK(event_type IN ('PARKED','RESUMED_BY_LEVEL6')), reason TEXT NOT NULL,
  actor TEXT NOT NULL, at_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS offer_state_events(event_id INTEGER PRIMARY KEY AUTOINCREMENT, offer_id TEXT NOT NULL,
  domain TEXT NOT NULL, state TEXT NOT NULL, reason TEXT NOT NULL, at_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS escalations(event_id INTEGER PRIMARY KEY AUTOINCREMENT, domain TEXT NOT NULL,
  reason TEXT NOT NULL, offers_staled INTEGER NOT NULL, at_utc TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS de_nu BEFORE UPDATE ON domain_events BEGIN SELECT RAISE(ABORT,'APPEND_ONLY'); END;
CREATE TRIGGER IF NOT EXISTS de_nd BEFORE DELETE ON domain_events BEGIN SELECT RAISE(ABORT,'APPEND_ONLY'); END;
CREATE TRIGGER IF NOT EXISTS os_nu BEFORE UPDATE ON offer_state_events BEGIN SELECT RAISE(ABORT,'APPEND_ONLY'); END;
CREATE TRIGGER IF NOT EXISTS os_nd BEFORE DELETE ON offer_state_events BEGIN SELECT RAISE(ABORT,'APPEND_ONLY'); END;
'''


class DomainGuard:
    """Registre d'aparcaments. `offers_for` retorna els offer_id actius d'un domini (injectable)."""

    def __init__(self, db_path: str | Path, *, offers_for: Callable[[str], list[str]] | None = None) -> None:
        self.db_path = Path(db_path)
        self._offers_for = offers_for or (lambda domain: [])

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=15, isolation_level=None)
        try:
            conn.executescript(_DDL)
        except sqlite3.Error:
            conn.close()
            raise
        return conn

    def is_parked(self, domain: str) -> bool:
        """Args: domini. Returns: True si el darrer esdeveniment és PARKED."""
        conn = self._connect()
        try:
            row = conn.execute('SELECT event_type FROM domain_events WHERE domain=? ORDER BY event_id DESC LIMIT 1',
                               (domain.lower(),)).fetchone()
            return bool(row and row[0] == 'PARKED')
        finally:
            conn.close()

    def observe(self, domain: str, http_status: int, *, explicit_stop: bool = False) -> dict[str, Any]:
        """Args: domini, codi HTTP observat, petició explícita d'aturada. Returns: decisió CONTINUE o PARKED."""
        if not isinstance(domain, str) or not domain or not isinstance(http_status, int):
            return make_result('REJECT', reason='DOMAIN_OBSERVATION_INVALID')
        if http_status not in STOP_STATUSES and not explicit_stop:
            return make_result('SUCCESS', data={'domain': domain.lower(), 'decision': 'CONTINUE'})
        return self.park(domain, 'EXPLICIT_STOP_REQUEST' if explicit_stop else f'HTTP_{http_status}')

    def park(self, domain: str, reason: str) -> dict[str, Any]:
        """Args: domini i motiu. Returns: PARKED amb nombre d'ofertes passades a STALE."""
        key = domain.lower()
        now = datetime.now(timezone.utc).isoformat()
        try:
            offers = list(self._offers_for(key))
            conn = self._connect()
        except (OSError, sqlite3.Error, TypeError):
            return make_result('ERROR', reason='DOMAIN_GUARD_UNAVAILABLE')
        try:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute('INSERT INTO domain_events(domain,event_type,reason,actor,at_utc) VALUES (?,?,?,?,?)',
                         (key, 'PARKED', reason, 'system', now))
            conn.executemany('INSERT INTO offer_state_events(offer_id,domain,state,reason,at_utc) VALUES (?,?,?,?,?)',
                             [(o, key, 'STALE', 'DOMAIN_PARKED:' + reason, now) for o in offers])
            conn.execute('INSERT INTO escalations(domain,reason,offers_staled,at_utc) VALUES (?,?,?,?)',
                         (key, reason, len(offers), now))
            conn.execute('COMMIT')
            return make_result('SUCCESS', data={'domain': key, 'decision': 'PARKED', 'offers_staled': len(offers),
                                                'escalated_to': 'LEVEL6'})
        except sqlite3.Error:
            conn.execute('ROLLBACK')
            return make_result('ERROR', reason='DOMAIN_PARK_FAILED')
        finally:
            conn.close()

    def resume(self, domain: str, *, approver: str, reason: str) -> dict[str, Any]:
        """Args: domini, aprovador del Nivell 6 i motiu. Returns: SUCCESS; sense aprovador, REJECT."""
        if not approver or not reason:
            return make_result('REJECT', reason='LEVEL6_APPROVAL_REQUIRED')
        conn = self._connect()
        try:
            conn.execute('INSERT INTO domain_events(domain,event_type,reason,actor,at_utc) VALUES (?,?,?,?,?)',
                         (domain.lower(), 'RESUMED_BY_LEVEL6', reason, approver, datetime.now(timezone.utc).isoformat()))
            return make_result('SUCCESS', data={'domain': domain.lower(), 'decision': 'RESUMED'})
        finally:
            conn.close()
