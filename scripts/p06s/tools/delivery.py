"""B07-16 i N-14: termini de lliurament amb la promesa de 14 dies (§3.14.5 esmenat per D-111-01, Nivell 6, 2026-12-01).

Promesa al client: «Lliurament en fins a 14 dies.» (§1.12), dins del límit legal de 30 dies. Per a cada peça, el termini es
calcula en hores i dies naturals amb els quatre components de §3.14.5, i cada component té el seu màxim:

| Component (§3.14.5)          | Tram de D-111-01                   | Màxim        | Font del valor si no hi ha mesura             |
|------------------------------|------------------------------------|--------------|-----------------------------------------------|
| purchase_execution           | REBUDA → COMPRADA                  | 2 h (SLA)    | SOP de compra anònima: alerta a les 2 h (A7)  |
| vendor_shipping              | COMPRADA → REBUDA_A_SEU            | 7 dies (D-211-03) | S11 de l'expedient (cas pitjor declarat)      |
| verification_preparation     | REBUDA_A_SEU → ENVIADA (SOP-03)    | 48 h         | SLA de SOP-03                                  |
| outbound_shipping            | ENVIADA → LLIURADA                 | 6 dies       | taula de transportistes (§3.12.3, OP-009)     |
| total                        | REBUDA → LLIURADA                  | 14 dies      | suma dels quatre                              |

Regles (fail-closed, §4.1):
- Mesures reals d'un component (B15-11) ⇒ s'usa el màxim observat (cas pitjor). Si no n'hi ha ⇒ el valor declarat de la
  font canònica. Sense mesura ni valor declarat ⇒ HOLD `COMPONENT_UNKNOWN`, mai una estimació optimista.
- Un component per sobre del seu màxim, o un total per sobre de 14 dies ⇒ HOLD: la peça no es publica (§3.14.5).
- Només una peça en PASS mostra la microcòpia. Les hores no s'arrodoneixen a la baixa: el total es compara en hores amb 336 h.

Alertes per tram (D-111-01: «salta una alerta quan un tram es retarda»): `tram_alerts()` llegeix els esdeveniments
d'estat d'una comanda i marca cada tram vençut (temps transcorregut > màxim) tant si el tram ja s'ha tancat tard com si
encara és obert. A 7 dies justos (proveïdor), 6 dies justos (sortida) o 48 h justes encara no hi ha retard; un instant més tard, sí.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

from shared.rlf_core.exit_contract import make_result

MICROCOPY = 'Lliurament en fins a 14 dies.'
TOTAL_LIMIT = timedelta(days=14)
LEGAL_LIMIT = timedelta(days=30)
COMPONENTS: dict[str, dict[str, Any]] = {
    'purchase_execution': {'limit': timedelta(hours=2), 'declared': timedelta(hours=2), 'source': 'SLA SOP compra anònima (2 h, A7)'},
    'vendor_shipping': {'limit': timedelta(days=7), 'declared': None, 'source': 'S11 de l’expedient del proveïdor'},
    'verification_preparation': {'limit': timedelta(hours=48), 'declared': timedelta(hours=48), 'source': 'SLA SOP-03 (48 h)'},
    'outbound_shipping': {'limit': timedelta(days=6), 'declared': None, 'source': 'taula de transportistes (§3.12.3, OP-009)'},
}
TRAMS: tuple[tuple[str, str, str, timedelta], ...] = (
    ('COMPRA', 'REBUDA', 'COMPRADA', timedelta(hours=2)),
    ('PROVEIDOR_HOSPITALET', 'COMPRADA', 'REBUDA_A_SEU', timedelta(days=7)),
    ('PROCES_SOP03', 'REBUDA_A_SEU', 'ENVIADA', timedelta(hours=48)),
    ('HOSPITALET_CLIENT', 'ENVIADA', 'LLIURADA', timedelta(days=6)),
    ('TOTAL', 'REBUDA', 'LLIURADA', TOTAL_LIMIT),
)
_HOURS = 3600.0


def _hours(td: timedelta) -> float:
    """Args: interval. Returns: hores (amb decimals)."""
    return td.total_seconds() / _HOURS


def promise(declared: Mapping[str, float] | None = None, measured: Mapping[str, Iterable[float]] | None = None) -> dict[str, Any]:
    """Termini d'una peça. Args: valors declarats en hores per component (p. ex. {'vendor_shipping': 120} des de S11 o
    {'outbound_shipping': 72} des de la taula de transportistes) i mesures reals en hores per component. Returns: SUCCESS amb
    la microcòpia si el cas pitjor cap a 14 dies i cada component dins el seu màxim; HOLD amb els motius altrament."""
    comps: dict[str, dict[str, Any]] = {}
    reasons: list[str] = []
    for name, spec in COMPONENTS.items():
        values = [float(v) for v in (measured or {}).get(name, ()) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0]
        if values:
            hours, origin = max(values), f'MESURAT ({len(values)} registres)'
        elif (declared or {}).get(name) is not None and not isinstance(declared[name], bool) and float(declared[name]) >= 0:
            hours, origin = float(declared[name]), 'DECLARAT'
        elif spec['declared'] is not None:
            hours, origin = _hours(spec['declared']), 'SLA_CANONIC'
        else:
            comps[name] = {'hours': None, 'origin': 'DESCONEGUT', 'source': spec['source'], 'limit_hours': _hours(spec['limit'])}
            reasons.append(f'COMPONENT_UNKNOWN:{name}')
            continue
        comps[name] = {'hours': hours, 'origin': origin, 'source': spec['source'], 'limit_hours': _hours(spec['limit'])}
        if hours > _hours(spec['limit']):
            reasons.append(f'COMPONENT_OVER_LIMIT:{name}')
    known = [c['hours'] for c in comps.values() if c['hours'] is not None]
    total = sum(known) if len(known) == len(COMPONENTS) else None
    if total is not None and total > _hours(TOTAL_LIMIT):
        reasons.append('TOTAL_OVER_14_DAYS')
    data = {'components': comps, 'total_hours': total, 'term_max_days': math.ceil(total / 24) if total is not None else None,
            'limit_days': TOTAL_LIMIT.days, 'legal_limit_days': LEGAL_LIMIT.days, 'unit': 'dies naturals'}
    if reasons:
        return make_result('HOLD', reason='DELIVERY_PROMISE_NOT_MET', meta=data | {'reasons': reasons, 'publishable': False})
    return make_result('SUCCESS', data=data | {'publishable': True, 'text': MICROCOPY})


def _ts(value: str | datetime) -> datetime:
    """Args: data ISO 8601 amb zona o datetime. Returns: datetime en UTC; ValueError si no porta zona."""
    dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if dt.tzinfo is None:
        raise ValueError(f'data sense zona horària: {value}')
    return dt.astimezone(timezone.utc)


def tram_alerts(events: Iterable[Mapping[str, Any]], *, now: datetime | str) -> dict[str, Any]:
    """Alertes per tram d'una comanda. Args: esdeveniments {'destination_state', 'at_utc'} (order_events) i instant actual.
    Returns: SUCCESS amb cada tram (inici, final, màxim, temps transcorregut, estat OK | RETARDAT | OBERT | NO_INICIAT) i la
    llista de trams retardats; una comanda CANCEL·LADA o FALLIDA_COMPRA no genera alertes de lliurament."""
    at: dict[str, datetime] = {}
    for e in events:
        at.setdefault(e['destination_state'], _ts(e['at_utc']))
    t_now = _ts(now)
    if {'CANCEL·LADA', 'FALLIDA_COMPRA'} & set(at):
        return make_result('SUCCESS', data={'trams': [], 'late': [], 'note': 'comanda sense lliurament (cancel·lada o compra fallida)'})
    trams, late = [], []
    for name, start, end, limit in TRAMS:
        if start not in at:
            trams.append({'tram': name, 'status': 'NO_INICIAT', 'limit_hours': _hours(limit)})
            continue
        stop = at.get(end)
        elapsed = (stop or t_now) - at[start]
        status = 'RETARDAT' if elapsed > limit else ('OK' if stop else 'OBERT')
        row = {'tram': name, 'from': start, 'to': end, 'started_at_utc': at[start].isoformat(), 'ended_at_utc': stop.isoformat() if stop else None,
               'limit_hours': _hours(limit), 'elapsed_hours': round(_hours(elapsed), 3), 'status': status,
               'deadline_utc': (at[start] + limit).isoformat()}
        trams.append(row)
        if status == 'RETARDAT':
            late.append(row)
    return make_result('SUCCESS', data={'trams': trams, 'late': late})


def late_orders(conn: Any, *, now: datetime | str, exclude: Iterable[str] = ('COMPRA',)) -> dict[str, Any]:
    """Args: connexió de només lectura a commercial.sqlite, instant i trams que no s'alerten aquí (la compra >2 h ja és
    l'alerta A7). Returns: SUCCESS amb les comandes reals (no fixtures) que tenen algun tram retardat i el nombre de comandes
    reals avaluades."""
    rows = conn.execute('SELECT e.order_id, e.destination_state, e.at_utc FROM order_events e JOIN orders o ON o.order_id=e.order_id '
                        'WHERE o.is_test_fixture=0 ORDER BY e.order_id, e.seq').fetchall()
    by: dict[str, list[dict[str, Any]]] = {}
    for oid, state, ts in rows:
        by.setdefault(oid, []).append({'destination_state': state, 'at_utc': ts})
    late = []
    for oid, evs in by.items():
        r = [t for t in tram_alerts(evs, now=now)['data']['late'] if t['tram'] not in set(exclude)]
        if r:
            late.append({'order_id': oid, 'trams': [t['tram'] for t in r], 'first_deadline_utc': r[0]['deadline_utc']})
    total = conn.execute('SELECT COUNT(*) FROM orders WHERE is_test_fixture=0').fetchone()[0]
    return make_result('SUCCESS', data={'orders': total, 'late': late})
