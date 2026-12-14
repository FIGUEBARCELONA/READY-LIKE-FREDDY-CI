"""Estat «tot aprovat menys drets» i colors verd clar / verd fosc (D-111-10, tasca N-11 del pla mestre, lot 129).

Regla (D-111-10 i canons §6): un registre (identitat o peça) que té tots els requisits aprovats excepte la cobertura de drets
queda en `COMPLET_PENDENT_DRETS`, en **verd clar**; no compta com a validat ni per a cap porta de R15. Els VALIDATS (proveïdors),
les identitats FULL_CERTIFIED i les peces amb P01–P08 PASS van en **verd fosc**. Passa a verd fosc quan l'advocat lliura la
cobertura i el registre torna a passar la seva porta.

Aquest mòdul és l'única definició dels estats de color i de qui compta: les portes (kb.certification_gate, commercial.product_pool,
projects.rlf_suppliers_eu27.supplier_eligibility) i l'exportador Excel (reporting.rlf_sql_excel_export) en depenen.
"""

from __future__ import annotations

from typing import Mapping

COMPLET_PENDENT_DRETS = 'COMPLET_PENDENT_DRETS'
VERD_FOSC = 'VERD_FOSC'
VERD_CLAR = 'VERD_CLAR'
FILL = {VERD_FOSC: '#1E6B3A', VERD_CLAR: '#C6EFCE'}
FONT = {VERD_FOSC: '#FFFFFF', VERD_CLAR: '#0B3D1E'}
DARK_STATES = frozenset({'FULL_CERTIFIED', 'ELEGIBLE', 'SUPPLIER_VALIDATED', 'VALIDAT', 'PASS'})
RIGHTS_EVIDENCE_PREFIX = 'D-111-10:' + COMPLET_PENDENT_DRETS


def color_of(state: str | None) -> str | None:
    """Args: estat d'un registre. Returns: VERD_FOSC si està validat o certificat, VERD_CLAR si és COMPLET_PENDENT_DRETS, o None."""
    if state in DARK_STATES:
        return VERD_FOSC
    if state == COMPLET_PENDENT_DRETS:
        return VERD_CLAR
    return None


def is_countable(state: str | None) -> bool:
    """Args: estat. Returns: True només per als estats de verd fosc; COMPLET_PENDENT_DRETS mai compta per a cap porta."""
    return color_of(state) == VERD_FOSC


def classify(strict: Mapping[str, str], without_rights: Mapping[str, str]) -> str:
    """Args: resultat de cada requisit amb la regla de drets i el mateix resultat ignorant només la cobertura de drets.
    Returns: 'ALL_PASS' (verd fosc), COMPLET_PENDENT_DRETS (només fallen per drets) o 'INCOMPLET'."""
    if set(strict) != set(without_rights):
        raise ValueError('REQUIREMENTS_MISMATCH')
    if all(v == 'PASS' for v in strict.values()):
        return 'ALL_PASS'
    if all(v == 'PASS' for v in without_rights.values()):
        return COMPLET_PENDENT_DRETS
    return 'INCOMPLET'
