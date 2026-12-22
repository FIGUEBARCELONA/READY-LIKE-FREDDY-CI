"""S11 deduït del transportista declarat (decisió de Nivell 6 D-189-02, lot 189;
`docs/source-register/RLF_DECISIO_NIVELL6_D-189-02.md`).

Quan una botiga confirma l'enviament a Espanya però no declara cap termini, el titular va decidir (2026-12-14) que es pot acceptar
el termini públic estàndard del transportista que la botiga declara, des del país d'origen de la botiga cap a Espanya, si és ≤5
dies laborables (D-211-03). Regles:

1. **Llista tancada.** Només compten les entrades de `data/governance/s11_transportistes.json` marcades `usable` i amb cada font
   capturada amb SHA-256 (R14: sense captura, cap PASS).
2. **Origen.** El país de la botiga ha d'estar acreditat (S02 PASS) i ha de ser el de l'entrada.
3. **Cas pitjor.** Si la botiga esmenta diversos transportistes, compta el més lent; si algun no té entrada utilitzable per a
   aquell país, no hi ha deducció. Els dies laborables es converteixen amb `s11_termini.calendar_days` i s'hi suma el temps de
   preparació que la botiga declari.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from tools import s11_termini as s11t

REGISTRY = Path('data/governance/s11_transportistes.json')


def load(root: str | Path) -> list[dict[str, Any]]:
    """Args: arrel de l'arbre. Returns: entrades de transportista amb el patró compilat i si són actives (utilitzables i capturades)."""
    p = Path(root) / REGISTRY
    if not p.exists():
        return []
    out = []
    reg = json.loads(p.read_text(encoding='utf-8'))
    if reg.get('other_carriers'):  # lot 190: un transportista sense entrada també compta (cas pitjor: cap deducció)
        out.append({'id': 'OTHER_*', 'pattern': reg['other_carriers']['pattern'], 're': re.compile(reg['other_carriers']['pattern']),
                    'usable': False, 'active': False, 'sources': [], 'days_hi': None, 'business': None,
                    'unusable_reason': 'transportista sense entrada al registre tancat'})
    for c in reg['carriers']:
        captured = bool(c['sources']) and all(s.get('sha256') for s in c['sources'])
        out.append({**c, 're': re.compile(c['pattern']), 'active': bool(c.get('usable')) and captured and c.get('days_hi') is not None})
    return out


def _shipping_context(text: str, m: re.Match[str]) -> bool:
    """Args: text i esment del transportista. Returns: si l'esment és d'enviament (paraula d'entrega a ±80 caràcters, cap de devolució)."""
    win = text[max(0, m.start() - 80):m.end() + 80]
    return bool(s11t.DELIVERY.search(win)) and not s11t.RETURN.search(win)


_ISLES = r'(?:azores|a[çc]ores|madeira|canarias|canary\s+islands|ceuta|melilla|baleares|corsica|corse|sardegna|sicilia)'
FROM_ISLANDS = re.compile(r'(?:ships?|shipped|send|sent|dispatch\w*|envi\w+|expedi\w+|sped\w+)\s+(?:\w+\s+){0,3}?(?:from|desde|des\s+de|a\s+partir\s+d\w+|da|dalla|depuis)\s+(?:the\s+|las?\s+|los\s+|les\s+|a\s+|os\s+)?' + _ISLES + r'\b|'
                          r'\b9[5-9]\d{2}-\d{3}\b|\b9[0-4]\d{2}-\d{3}\b(?=[^.]{0,40}(?:madeira|funchal))|\b(?:35|38|51|52)\d{3}\b(?=[^.]{0,60}(?:palma|tenerife|canari|ceuta|melilla))', re.I)


def deduce(carriers: list[dict[str, Any]], texts: list[tuple[str, str]], origin: str, handling_days: int = 0) -> dict[str, Any] | None:
    """Args: entrades de `load`, parelles (sha de la pàgina, text) de la botiga, país d'origen acreditat i dies de preparació
    declarats. Returns: veredicte deduït (PASS o UNKNOWN amb motiu) o None si la botiga no esmenta cap transportista conegut."""
    mentioned: dict[str, tuple[dict[str, Any], str, str]] = {}
    for sha, txt in texts:
        for c in carriers:
            m = next((x for x in c['re'].finditer(txt or '') if _shipping_context(txt, x)), None)
            cid = f"{re.sub(r'\W+', '_', m.group(0).upper())}_*" if m and c['id'] == 'OTHER_*' else c['id']
            if m and cid.rsplit('_', 1)[0] not in {k.rsplit('_', 1)[0] for k in mentioned}:
                mentioned[cid] = (c, sha, txt[max(0, m.start() - 80):m.end() + 80].strip())
    if not mentioned:
        return None
    isle = next(((sha, m.group(0)) for sha, txt in texts if (m := FROM_ISLANDS.search(txt or ''))), None)
    if isle:  # C-211-40: el termini públic del transportista és el de la sortida continental; des de les illes és molt més llarg
        return {'status': 'UNKNOWN', 'rule': 'D-189-02', 'carrier': next(iter(mentioned)), 'evidence_sha256': isle[0],
                'reason': f'D-189-02: la botiga envia des d’unes illes o ciutats autònomes («{isle[1]}»): el termini continental del transportista no hi val'}
    names = {cid.rsplit('_', 1)[0] for cid in mentioned}
    chosen = []
    for name in sorted(names):
        entry = next((c for c in carriers if c['id'] == f'{name}_{origin}'), None)
        hit = next(v for k, v in mentioned.items() if k.rsplit('_', 1)[0] == name)
        if entry is None or not entry['active']:
            why = ('sense entrada per a aquest origen' if entry is None else entry.get('unusable_reason') or 'font sense captura')
            return {'status': 'UNKNOWN', 'rule': 'D-189-02', 'carrier': name, 'evidence_sha256': hit[1],
                    'reason': f'D-189-02: transportista {name} declarat però no deduïble des de {origin} ({why})'}
        chosen.append((s11t.calendar_days(entry['days_hi'], bool(entry['business'])) + handling_days, entry, hit))
    days, entry, hit = max(chosen, key=lambda x: x[0])
    base = {'rule': 'D-189-02', 'carrier': entry['id'], 'term_days_max': days, 'handling_days': handling_days,
            'carrier_declared': entry['declared'], 'carrier_sources': [{k: s.get(k) for k in ('url', 'sha256', 'quote')} for s in entry['sources']],
            'evidence_sha256': hit[1], 'carrier_excerpt': hit[2]}
    if days <= s11t.LIMIT_DAYS:
        return {**base, 'status': 'PASS',
                'reason': f"D-189-02: transportista declarat {entry['id']} ({entry['declared']}) des de {origin}: cas pitjor {days} dies naturals, dins de {s11t.LIMIT_TEXT}"}
    return {**base, 'status': 'UNKNOWN',
            'reason': f"D-189-02: transportista declarat {entry['id']} ({entry['declared']}) des de {origin}: cas pitjor {days} dies naturals, més de {s11t.LIMIT_TEXT}"}
