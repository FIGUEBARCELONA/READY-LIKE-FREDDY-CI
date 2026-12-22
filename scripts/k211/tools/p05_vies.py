"""P-05: validació VIES dels NIF-IVA declarats com a segona font oficial de la identitat jurídica (contracte RLF-P05-VIES/1.0,
§27 «identificació mercantil corroborada», D-111-11).

El servei VIES de la Comissió Europea respon, per a un NIF-IVA, si és vàlid i (quan l'estat membre ho publica) el nom i
l'adreça oficials. El runner de CI fa les consultes (GET, robots fail-closed, branca qa/vies-190, `scripts/vies/check.py`) i
en desa les respostes literals sota custòdia; aquesta eina només les llegeix:

1. `to_vat(key)` passa una clau canònica de `p05_dedup` al número que espera VIES (FR: clau de control + SIREN; SE: + «01»).
2. `load(root)` llegeix cada execució de `data/sources/p05_vies/run_*`, comprova el SHA-256 de cada resposta contra el
   manifest i contra SHA256SUMS.txt, i retorna només les respostes `isValid: true` com a registre oficial per clau canònica.
   Una resposta d'error de l'estat membre (MS_UNAVAILABLE…) o INVALID no corrobora res; cap resposta sense hash vàlid compta.
3. `p05_dedup.registers(root, vies=True)` les afegeix a les custòdies F3: una clau declarada per la botiga i vàlida a VIES
   passa a `CORROBORADA` amb `unique_global_key`.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

CONTRACT = 'RLF-P05-VIES/1.0'
BASE_DIR = Path('data/sources/p05_vies')
NATIONAL_VAT = ('BE', 'CZ', 'DK', 'ES', 'FI', 'IT', 'PL')  # el número nacional és el mateix que el del NIF-IVA


def to_vat(key: str) -> dict[str, str] | None:
    """Args: clau canònica de p05_dedup («FR:921574174», «NL:VAT:003387280B04»…). Returns: {key, ms, number} per a VIES, o
    None si la clau no és un NIF-IVA (KvK, Firmenbuch, registrikood…)."""
    parts = key.split(':')
    cc = parts[0]
    ms = 'EL' if cc == 'GR' else cc
    if len(parts) == 3:
        if parts[1] != 'VAT':
            return None
        num = parts[2]
    elif cc == 'FR' and re.fullmatch(r'\d{9}', parts[1]):
        num = '%02d' % ((12 + 3 * (int(parts[1]) % 97)) % 97) + parts[1]
    elif cc == 'SE' and re.fullmatch(r'\d{10}', parts[1]):
        num = parts[1] + '01'
    elif cc in NATIONAL_VAT:
        num = parts[1]
    else:
        return None
    if ms == 'AT' and not num.startswith('U'):
        num = 'U' + num
    return {'key': key, 'ms': ms, 'number': num}


def _sums(d: Path) -> dict[str, str]:
    """Args: carpeta d'una execució. Returns: {fitxer: sha256} de SHA256SUMS.txt."""
    out = {}
    for line in (d / 'SHA256SUMS.txt').read_text(encoding='utf-8').splitlines():
        if line.strip():
            h, n = line.split(None, 1)
            out[n.strip().lstrip('*')] = h
    return out


def load(root: str | Path = '.') -> dict[str, dict[str, str]]:
    """Args: arrel. Returns: {clau canònica: registre oficial} de les respostes VIES vàlides i verificades (nom, adreça,
    data de consulta, execució i SHA-256 de la resposta). Una resposta posterior substitueix l'anterior de la mateixa clau."""
    out: dict[str, dict[str, str]] = {}
    base = Path(root) / BASE_DIR
    for d in sorted(p for p in base.glob('run_*') if p.is_dir()) if base.is_dir() else []:
        sums = _sums(d)
        if hashlib.sha256((d / 'manifest.json').read_bytes()).hexdigest() != sums.get('manifest.json'):
            continue
        for rec in json.loads((d / 'manifest.json').read_text(encoding='utf-8')):
            f = rec.get('file')
            if not f or not (d / f).is_file():
                continue
            blob = (d / f).read_bytes()
            sha = hashlib.sha256(blob).hexdigest()
            if sha != rec.get('sha256') or sha != sums.get(f):
                continue
            ans = json.loads(blob)
            if ans.get('isValid') is not True:
                out.pop(rec['key'], None)
                continue
            out[rec['key']] = {'legal_name': (ans.get('name') or '').strip(), 'register': 'VIES',
                               'address': (ans.get('address') or '').strip(), 'request_date': ans.get('requestDate') or '',
                               'run': d.name, 'source_sha256': sha}
    return out


def summary(root: str | Path = '.') -> dict[str, Any]:
    """Args: arrel. Returns: recompte per execució de respostes vàlides, invàlides i d'error de l'estat membre."""
    out = {}
    base = Path(root) / BASE_DIR
    for d in sorted(p for p in base.glob('run_*') if p.is_dir()) if base.is_dir() else []:
        c: dict[str, int] = {}
        for rec in json.loads((d / 'manifest.json').read_text(encoding='utf-8')):
            k = 'SENSE_RESPOSTA'
            if rec.get('file') and (d / rec['file']).is_file():
                k = json.loads((d / rec['file']).read_bytes()).get('userError') or 'SENSE_CODI'
            c[k] = c.get(k, 0) + 1
        out[d.name] = dict(sorted(c.items()))
    return {'contract': CONTRACT, 'runs': out}


# Proveïdors de pagament, plataformes i marketplaces: el seu NIF-IVA surt al peu o a les condicions de moltes botigues, però
# no és la identitat de la botiga.
PLATFORM = re.compile(r'\b(payu|paypro|przelewy24|tpay|dotpay|blue\s?media|verifone|nets|adyen|mollie|stripe|paypal|klarna|'
                      r'shopify|wix|squarespace|ecwid|big\s?cartel|etsy|amazon|ebay|vinted|wallapop|shopware|jimdo|'
                      r'webnode|strato|ionos|ovh|one\.com|hostinger|lightspeed|mygom|sumup|viva\s?wallet|worldline|ingenico)\b')
_FORMS = {'sa', 'sas', 'sasu', 'sarl', 'eurl', 'snc', 'srl', 'srls', 'spa', 'sas', 'bv', 'nv', 'vof', 'gmbh', 'kg', 'ag', 'ug',
          'ohg', 'ek', 'ab', 'hb', 'oy', 'oyj', 'tmi', 'aps', 'as', 'sro', 'spolka', 'akcyjna', 'ograniczona', 'odpowiedzialnoscia',
          'komandytowa', 'jawna', 'uab', 'mtu', 'ou', 'kft', 'zrt', 'bt', 'doo', 'ltd', 'limited', 'ike', 'epe', 'oe', 'lda',
          'unipessoal', 'sl', 'slu', 'cb', 'scp', 'di', 'de', 'del', 'van', 'der', 'den', 'het', 'and', 'the', 'und', 'et', 'en',
          'ir', 'ko', 'co', 'c', 'company', 'societe', 'societa', 'sociedad', 'vintage', 'shop', 'store', 'second', 'hand'}


def _fold(s: str) -> str:
    """Args: text. Returns: en minúscules, sense accents ni signes."""
    import unicodedata
    s = unicodedata.normalize('NFKD', s.casefold().replace('ł', 'l'))
    return re.sub(r'[^a-z0-9α-ω ]+', ' ', ''.join(c for c in s if not unicodedata.combining(c)))


def name_matches(name: str, host: str, context: str) -> str:
    """Args: nom oficial de VIES, host de la botiga i text al voltant de l'identificador a la pàgina de la botiga.
    Returns: 'OK' si alguna paraula distintiva del nom (≥3 lletres, sense forma jurídica) és al nom de l'host o al text del
    voltant; 'PLATAFORMA' si el nom és d'un proveïdor de pagament o plataforma; 'SENSE_NOM' si l'estat membre no publica el
    nom (p. ex. DE: «---»); 'NO_COINCIDEIX' en qualsevol altre cas."""
    n = _fold(name or '')
    if not n.strip() or set(n.split()) <= {'---', ''} or n.strip('- ') == '':
        return 'SENSE_NOM'
    if PLATFORM.search(n):
        return 'PLATAFORMA'
    toks = [t for t in n.split() if len(t) >= 3 and t not in _FORMS]
    h, c = _fold(host.replace('.', ' ').replace('-', ' ')), _fold(context)
    hs = h.replace(' ', '')
    if any(t in hs or re.search(r'\b' + re.escape(t) + r'\b', c) for t in toks):
        return 'OK'
    return 'NO_COINCIDEIX'
