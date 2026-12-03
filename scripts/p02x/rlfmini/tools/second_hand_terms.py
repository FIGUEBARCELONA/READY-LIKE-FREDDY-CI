"""Diccionari de termes de segona mà per a la descoberta F1 (N-17, contracte RLF-SECONDHAND-TERMS/1.0).

El diccionari és un fitxer versionat (`data/sources/second_hand_terms/terms_v<MAJOR>.json`) amb, per a cada llengua, els
termes nadius, la seva forma per a noms de host (ASCII en minúscules, sense espais), la precisió esperada i la font. Els
termes que no provenen d'una font citada es marquen `verificat: false` i no es presenten mai com a verificats.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared.rlf_core.exit_contract import make_result  # noqa: E402

CONTRACT = 'RLF-SECONDHAND-TERMS/1.0'
DIR = Path('data/sources/second_hand_terms')
OFFICIAL = {'AT': ('de',), 'BE': ('nl', 'fr', 'de'), 'BG': ('bg',), 'CY': ('el', 'tr'), 'CZ': ('cs',), 'DE': ('de',), 'DK': ('da',),
            'EE': ('et',), 'ES': ('es',), 'FI': ('fi', 'sv'), 'FR': ('fr',), 'GR': ('el',), 'HR': ('hr',), 'HU': ('hu',), 'IE': ('ga', 'en'),
            'IT': ('it',), 'LT': ('lt',), 'LU': ('lb', 'fr', 'de'), 'LV': ('lv',), 'MT': ('mt', 'en'), 'NL': ('nl',), 'PL': ('pl',),
            'PT': ('pt',), 'RO': ('ro',), 'SE': ('sv',), 'SI': ('sl',), 'SK': ('sk',)}
REGIONAL = {'ES': ('ca', 'eu', 'gl')}
SOURCES = ('PLA_N17', 'DECISIO_D111_06', 'EUR_LEX_32006L0112', 'CONEIXEMENT_AGENT')
VERIFIED_SOURCES = ('PLA_N17', 'DECISIO_D111_06', 'EUR_LEX_32006L0112')
PRECISION = ('ALTA', 'MITJANA', 'BAIXA')
HOST_FORM = re.compile(r'^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$')
SPECIAL = {'ß': 'ss', 'æ': 'ae', 'ø': 'o', 'œ': 'oe', 'ł': 'l', 'đ': 'd', 'ð': 'd', 'þ': 'th', 'ı': 'i', 'ħ': 'h'}


def host_form(term: str) -> str:
    """Args: terme nadiu en alfabet llatí. Returns: forma per a noms de host: minúscules, sense diacrítics, lletres especials
    transcrites (ß→ss, æ→ae, ø→o, ł→l…) i sense espais, apòstrofs ni signes (els guions es conserven)."""
    s = ''.join(SPECIAL.get(ch, ch) for ch in term.lower())
    s = unicodedata.normalize('NFKD', s)
    s = ''.join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[\s'’.]+", '', s)
    return re.sub(r'[^a-z0-9-]', '', s).strip('-')


def required_languages() -> tuple[str, ...]:
    """Returns: llengües oficials nacionals dels 27 països més l'anglès, en ordre alfabètic."""
    return tuple(sorted({l for ls in OFFICIAL.values() for l in ls} | {'en'}))


def latest(root: str | Path = '.') -> Path | None:
    """Args: arrel. Returns: el fitxer de diccionari amb la versió major més alta, o None."""
    files = sorted((Path(root) / DIR).glob('terms_v*.json'), key=lambda p: int(re.sub(r'\D', '', p.stem) or 0))
    return files[-1] if files else None


def check(root: str | Path = '.', path: str | Path | None = None) -> dict[str, Any]:
    """Args: arrel i, opcionalment, fitxer. Returns: SUCCESS si cada llengua requerida i cooficial regional té termes, cada
    terme té forma de host vàlida i coherent, precisió i font del vocabulari tancat, els termes del pla hi són i la versió casa
    amb el nom del fitxer; REJECT amb les troballes altrament."""
    p = Path(path) if path else latest(root)
    if p is None or not p.is_file():
        return make_result('REJECT', reason='DICTIONARY_MISSING')
    try:
        d = json.loads(p.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return make_result('REJECT', reason='DICTIONARY_UNREADABLE', meta={'error': type(exc).__name__})
    findings: list[str] = []
    if d.get('contract') != CONTRACT:
        findings.append('CONTRACTE')
    major = str(d.get('version', '')).split('.')[0]
    if not re.match(r'^\d+\.\d+\.\d+$', str(d.get('version', ''))) or p.stem != f'terms_v{major}':
        findings.append('VERSIO_NO_CASA_AMB_EL_FITXER')
    langs = d.get('languages') or {}
    needed = set(required_languages()) | {l for ls in REGIONAL.values() for l in ls}
    for l in sorted(needed - set(langs)):
        findings.append(f'FALTA_LLENGUA_{l}')
    verified_by_lang: dict[str, int] = {}
    for l, entry in langs.items():
        terms = entry.get('terms') or []
        if not terms:
            findings.append(f'{l}:SENSE_TERMES')
        forms = set()
        for t in terms:
            hf = t.get('host_form', '')
            if not HOST_FORM.match(hf):
                findings.append(f'{l}:FORMA_INVALIDA:{hf}')
            if t.get('translit') is None and host_form(t.get('term', '')) != hf:
                findings.append(f'{l}:FORMA_INCOHERENT:{t.get("term")}')
            if t.get('precision') not in PRECISION or t.get('source') not in SOURCES:
                findings.append(f'{l}:PRECISIO_O_FONT:{t.get("term")}')
            if bool(t.get('verified')) != (t.get('source') in VERIFIED_SOURCES):
                findings.append(f'{l}:VERIFICAT_SENSE_FONT:{t.get("term")}')
            if hf in forms:
                findings.append(f'{l}:DUPLICAT:{hf}')
            forms.add(hf)
            verified_by_lang[l] = verified_by_lang.get(l, 0) + bool(t.get('verified'))
    plan_terms = {'vintage', 'secondhand', 'tweedehands', 'gebraucht', 'friperie', 'usato', 'kirpputori', 'begagnat', 'occasion'}
    present = {t['host_form'] for e in langs.values() for t in e.get('terms') or []}
    for t in sorted(plan_terms - present):
        findings.append(f'FALTA_TERME_DEL_PLA_{t}')
    body = json.dumps({k: v for k, v in d.items() if k != 'content_sha256'}, ensure_ascii=False, sort_keys=True)
    if d.get('content_sha256') != hashlib.sha256(body.encode('utf-8')).hexdigest():
        findings.append('SHA_DEL_CONTINGUT')
    data = {'file': p.name, 'version': d.get('version'), 'languages': len(langs),
            'terms': sum(len(e.get('terms') or []) for e in langs.values()),
            'verified_terms': sum(verified_by_lang.values()),
            'languages_without_verified_term': sorted(l for l in langs if not verified_by_lang.get(l))}
    if findings:
        return make_result('REJECT', reason='DICTIONARY_INVALID', meta={'findings': findings, **data})
    return make_result('SUCCESS', data=data)


def seal(d: dict[str, Any]) -> dict[str, Any]:
    """Args: diccionari sense segell. Returns: el mateix amb `content_sha256` calculat sobre la resta del contingut."""
    body = json.dumps({k: v for k, v in d.items() if k != 'content_sha256'}, ensure_ascii=False, sort_keys=True)
    return {**d, 'content_sha256': hashlib.sha256(body.encode('utf-8')).hexdigest()}


def host_forms_for_country(country: str, root: str | Path = '.', *, min_precision: str = 'MITJANA') -> list[str]:
    """Args: codi de país, arrel i precisió mínima. Returns: formes de host de les llengües oficials (i regionals) del país i
    de l'anglès amb precisió igual o superior, sense duplicats i en ordre; ValueError si el país no és dels 27."""
    if country not in OFFICIAL:
        raise ValueError(f'país fora de la UE-27: {country}')
    p = latest(root)
    if p is None:
        raise FileNotFoundError('diccionari absent')
    d = json.loads(p.read_text(encoding='utf-8'))
    rank = {k: i for i, k in enumerate(PRECISION)}
    langs = list(OFFICIAL[country]) + list(REGIONAL.get(country, ())) + ['en']
    out: list[str] = []
    for l in langs:
        for t in d['languages'].get(l, {}).get('terms', []):
            if rank[t['precision']] <= rank[min_precision] and t['host_form'] not in out:
                out.append(t['host_form'])
    return out
