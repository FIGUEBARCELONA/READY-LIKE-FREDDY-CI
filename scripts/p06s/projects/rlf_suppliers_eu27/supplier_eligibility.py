"""B02-12: expedient d'elegibilitat de proveïdor, §3.3.8 + §3.3.20 (S01–S12), fail-closed.

PASS (ELEGIBLE / SUPPLIER_VALIDATED) només amb 12/12 PASS amb evidència completa, deduplicació PASS i
dues revisions (VERIFIER i AUDITOR) PASS, l'auditor posterior al verificador (D-202-01; abans ≥24 h). FAIL concloent → REJECT amb la regla exacta;
UNKNOWN o evidència incompleta → HOLD. Un expedient marcat com a fixture de prova mai és comptable.
Color (D-111-10, N-11): ELEGIBLE va en verd fosc; no hi ha verd clar de proveïdor perquè la validació (§3.3.12, §3.3.20) no
té cap requisit de cobertura de drets (D-129-01).
Marca (D-111-05, lot 146): l'abast de la xarxa són totes les botigues de segona mà que potencialment puguin tenir Fred Perry;
no cal que en tinguin ara. La presència de Fred Perry o d'una marca afí ja no és motiu de HOLD: es desa com a informació
(`brand_scope`: FRED_PERRY_ARA, MARCA_AFI o POTENCIAL_D111_05).
"""
from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Any, Mapping
from urllib.parse import urlsplit

from shared.rlf_core.exit_contract import make_result
from shared.rlf_core.state import rights_color as rc

CHECKS = ('S01_LEGAL_ID', 'S02_EU', 'S03_SECOND_HAND', 'S04_OWN_WEBSITE', 'S05_INDIVIDUAL_PRODUCT_URL', 'S06_STOCK',
          'S07_REAL_THIRD_PARTY_PHOTO', 'S08_TEXT_AND_ATTRIBUTES', 'S09_ADD_TO_CART', 'S10_CARD_CHECKOUT',
          'S11_TERMS_LOGISTICS', 'S12_PUBLIC_MONITORING_ALLOWED')
EU27 = frozenset('AT BE BG CY CZ DE DK EE ES FI FR GR HR HU IE IT LT LU LV MT NL PL PT RO SE SI SK'.split())
EXCLUDED_SHOP_TYPES = frozenset({'MARKETPLACE', 'AGGREGATOR', 'P2P', 'INFORMAL'})
EXCLUDED_PLATFORMS = ('vinted.', 'wallapop.', 'ebay.', 'depop.', 'vestiairecollective.', 'etsy.', 'kleinanzeigen.',
                      'leboncoin.', 'subito.', 'marktplaats.', 'olx.', 'allegro.')
# §3.3.8.5: marques de la cultura de graderies britànica (finals 70 / 80) i actuals inspirades. Llista ampliable només pel Nivell 6.
AFFINE_BRANDS = frozenset({'fred perry', 'stone island', 'cp company', 'c.p. company', 'lyle & scott', 'diadora',
                           'sergio tacchini', 'fila', 'lonsdale', 'ben sherman', 'peaceful hooligan'})
REVIEW_SEPARATION = timedelta(0)  # D-202-01 (Nivell 6, 2026-12-16): l'auditor només ha de ser posterior al verificador; abans 24 h


def _aware(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None and moment.utcoffset() is not None else None


def _evidence_complete(item: Mapping[str, Any]) -> bool:
    url = item.get('evidence_url')
    try:
        ok_url = isinstance(url, str) and urlsplit(url).scheme == 'https' and bool(urlsplit(url).hostname)
    except ValueError:
        ok_url = False
    return (ok_url and isinstance(item.get('evidence_sha256'), str)
            and re.fullmatch('[0-9a-f]{64}', item['evidence_sha256']) is not None
            and _aware(item.get('observed_at_utc')) is not None
            and isinstance(item.get('reason'), str) and bool(item['reason'].strip()))


def evaluate_supplier(dossier: Mapping[str, Any]) -> dict[str, Any]:
    """Args: expedient amb shop_type, domain, country_iso2, brands_observed, fred_perry_present_now, checks,
    dedup_status, reviews, ships_to_spain i is_test_fixture.

    Returns: SUCCESS amb decision ELEGIBLE/HOLD/REJECT, classificació, motius per criteri i comptabilitat.
    """
    if not isinstance(dossier, Mapping):
        return make_result('REJECT', reason='DOSSIER_INVALID')
    is_test = dossier.get('is_test_fixture') is True
    reasons: list[str] = []
    brands = {str(b).strip().lower() for b in dossier.get('brands_observed') or []}
    brand_scope = ('FRED_PERRY_ARA' if dossier.get('fred_perry_present_now') is True else
                   'MARCA_AFI' if brands & AFFINE_BRANDS else 'POTENCIAL_D111_05')
    per_check: dict[str, dict[str, str]] = {}

    def done(decision: str, classification: str) -> dict[str, Any]:
        """Args: decisió i classificació. Returns: resultat canònic amb motius i comptabilitat."""
        fp = dossier.get('fred_perry_present_now')
        ids = {r.get('reviewer_id') for r in dossier.get('reviews') or [] if isinstance(r, Mapping)}
        independence = ('DISTINCT_REVIEWERS' if len(ids) >= 2 else
                        'SAME_REVIEWER_TEMPORAL_SEPARATION_ONLY' if ids else 'NO_REVIEWS')
        return make_result('SUCCESS', data={'review_independence': independence,
            'decision': decision, 'classification': ('TEST_' + classification) if is_test else classification,
            'reasons': reasons, 'checks': per_check, 'brand_scope': brand_scope,
            'countable_for_gate': decision == 'ELEGIBLE' and not is_test,
            'color': rc.color_of(decision) if not is_test else None,
            'pool_product_contribution': ('ALLOWED_PER_PRODUCT_P01_P08' if decision == 'ELEGIBLE' and fp is True
                                          else 'NONE_TODAY' if decision == 'ELEGIBLE' else 'NONE')})

    domain = str(dossier.get('domain') or '').lower()
    shop_type = dossier.get('shop_type')
    if shop_type in EXCLUDED_SHOP_TYPES or any(p in domain for p in EXCLUDED_PLATFORMS):
        reasons.append('P02_MARKETPLACE_OR_INTERMEDIARY')
        return done('REJECT', 'REJECTED_CHANNEL')
    country = str(dossier.get('country_iso2') or '').upper()
    if country in ('GB', 'UK'):
        reasons.append('S02_UNITED_KINGDOM_EXCLUDED')
        return done('REJECT', 'REJECTED_TERRITORY')
    if country not in EU27:
        reasons.append('S02_COUNTRY_UNKNOWN_OR_OUTSIDE_EU27')
        return done('HOLD' if not country else 'REJECT', 'HOLD_TERRITORY' if not country else 'REJECTED_TERRITORY')
    if shop_type != 'OWN_SHOP':
        reasons.append('SHOP_TYPE_NOT_ESTABLISHED')

    checks = dossier.get('checks')
    if not isinstance(checks, Mapping):
        checks = {}
    fails, unknowns = [], []
    for name in CHECKS:
        item = checks.get(name)
        status = item.get('status') if isinstance(item, Mapping) else None
        if status in ('PASS', 'FAIL') and not _evidence_complete(item):
            per_check[name] = {'status': 'UNKNOWN', 'reason': 'EVIDENCE_INCOMPLETE'}
            unknowns.append(name)
        elif status in ('PASS', 'FAIL', 'UNKNOWN'):
            per_check[name] = {'status': status, 'reason': str(item.get('reason') or '')}
            (fails if status == 'FAIL' else unknowns if status == 'UNKNOWN' else []).append(name)
        else:
            per_check[name] = {'status': 'UNKNOWN', 'reason': 'NOT_OBSERVED'}
            unknowns.append(name)
    if fails:
        reasons.extend(f'{n}_FAIL' for n in fails)
        if fails == ['S11_TERMS_LOGISTICS'] and dossier.get('ships_to_spain') is False:
            return done('REJECT', 'DISCOVERED_NOT_PURCHASABLE')
        return done('REJECT', 'REJECTED_CRITERION')
    if unknowns:
        reasons.extend(f'{n}_UNKNOWN' for n in unknowns)
    if dossier.get('dedup_status') != 'PASS':
        reasons.append('DEDUPLICATION_NOT_PASS')
    reviews = [r for r in dossier.get('reviews') or [] if isinstance(r, Mapping)]
    ver = [r for r in reviews if r.get('role') == 'VERIFIER' and r.get('verdict') == 'PASS' and _aware(r.get('at_utc'))]
    aud = [r for r in reviews if r.get('role') == 'AUDITOR' and r.get('verdict') == 'PASS' and _aware(r.get('at_utc'))]
    if any(r.get('verdict') == 'FAIL' for r in reviews):
        reasons.append('REVIEW_FAIL')
        return done('REJECT', 'REJECTED_BY_REVIEW')
    if not ver or not aud:
        reasons.append('TWO_REVIEWS_REQUIRED')
    elif _aware(aud[-1]['at_utc']) - _aware(ver[-1]['at_utc']) <= REVIEW_SEPARATION:
        reasons.append('REVIEWS_NOT_SEPARATED')
    if reasons:
        return done('HOLD', 'HOLD')
    return done('ELEGIBLE', 'SUPPLIER_VALIDATED')
