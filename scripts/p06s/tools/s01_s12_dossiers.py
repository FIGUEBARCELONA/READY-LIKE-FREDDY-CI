"""B02-16 (§17.02 pas 16, §3.3.20): expedients S01–S12 per botiga a partir d'una custòdia de recollida dins l'arbre.

Port governat de l'avaluador del lot 075 (build_dossiers_v2, D-075-01: S07–S10 PASS quan la fitxa pròpia de l'article mostra
fotos, informació i enllaç de compra amb targeta; no cal cistella ni pagament). Llegeix el tar de custòdia sense extreure'l a
l'arbre i comprova que cada pàgina té el SHA-256 del seu nom (adreçament per contingut). Canvis respecte del lot 075:
  · cada criteri porta evidència: PASS/FAIL amb la pàgina (URL, SHA-256, hora) que el sosté; UNKNOWN amb la llista de pàgines
    examinades (o `NOT_CAPTURED` si no n'hi ha cap) — «12 evidències per botiga»;
  · S11: una política d'enviament que declara l'àrea de lliurament limitada a un sol país diferent d'Espanya i no esmenta cap destí
    estranger és FAIL amb l'extracte (abans quedava UNKNOWN); una contradicció continua essent UNKNOWN per a la segona passada d'auditoria interna de l'agent (D-111-11);
  · cap camí de màquina: es llegeix des de l'arrel;
  · C-101-02: un PASS/FAIL només compta si la pàgina que el sosté existeix i el seu contingut té el SHA-256 del nom;
  · N-09 (lot 127): S06 per estoc actiu a nivell de botiga (D-111-03), S10 per pagament amb protecció del comprador — targeta,
    PayPal, Apple Pay o Google Pay — i compra immediata amb l'enllaç de compra de la fitxa (D-111-02), i bloc de fitxa
    S04/S05/S07/S08/S09 (`fitxa_block`, D-111-04);
  · N-10 (lot 128): S11 PASS només si, a més d'enviar a Espanya, el termini d'entrega declarat per a Espanya és ≤5 dies laborables
    en el cas pitjor (`tools/s11_termini.py`, D-211-03: 7 dies naturals com a màxim); més és FAIL; sense termini declarat, UNKNOWN amb el camp exacte.
  · C-187-01 (lot 187): país d'una botiga amb TLD genèric inferit de l'avís legal (`infer_country`). Les custòdies del runner
    porten també una còpia plana de les pàgines públiques (D-187-01, Nivell 6;
    `docs/source-register/RLF_DECISIO_NIVELL6_D-187-01.md`), que és la que llegeix aquesta eina.
  · C-190-01 (lot 190): S01/S02 només amb forma jurídica o identificador (límit de paraula), codi postal oficial i país dins
    d'un mateix bloc, sense selectors de país/moneda ni país de fora de la UE (`legal_block`, `address_block`, `infer_country`).
La decisió final la fa sempre `supplier_eligibility.evaluate_supplier` (FAIL ⇒ REJECT; UNKNOWN ⇒ HOLD; ELEGIBLE només 12/12 amb
deduplicació i dues revisions). Funció de lectura: no escriu enlloc; la CLI desa el resultat on se li indiqui.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import html
import json
import re
import sys
import tarfile
from pathlib import Path
from typing import Any

from commercial.tax_id import es_nif_ok
from projects.rlf_suppliers_eu27.supplier_eligibility import EXCLUDED_PLATFORMS, evaluate_supplier
from shared.rlf_core.exit_contract import make_result
from tools import fitxes_recollida as frc
from tools import s11_termini as s11t
from tools import s11_transportista as s11c

CHECKS = ('S01_LEGAL_ID', 'S02_EU', 'S03_SECOND_HAND', 'S04_OWN_WEBSITE', 'S05_INDIVIDUAL_PRODUCT_URL', 'S06_STOCK',
          'S07_REAL_THIRD_PARTY_PHOTO', 'S08_TEXT_AND_ATTRIBUTES', 'S09_ADD_TO_CART', 'S10_CARD_CHECKOUT', 'S11_TERMS_LOGISTICS',
          'S12_PUBLIC_MONITORING_ALLOWED')
RULE = 'D-075-01 + B02-16 lot 101 + D-111-02/03/04 (N-09, lot 127) + D-111-01 (N-10, lot 128) + C-187-01 (país de l’avís legal) + C-190-01 (bloc legal únic)'
BLOCK = ('S04_OWN_WEBSITE', 'S05_INDIVIDUAL_PRODUCT_URL', 'S07_REAL_THIRD_PARTY_PHOTO', 'S08_TEXT_AND_ATTRIBUTES', 'S09_ADD_TO_CART')
LEGAL = {'DE': r'\b(GmbH|UG|e\.\s?K\.|GbR|KG|AG|e\.\s?V\.|gGmbH|Inhaber(?:in)?|Inh\.)', 'AT': r'\b(GmbH|e\.\s?U\.|OG|KG|AG|Verein|Inhaber(?:in)?|UID|FN\s?\d+\s?[a-z]?)',
         'FR': r'\b(SARL|SAS|SASU|EURL|SIRET|SIREN|RCS|auto-?entrepreneur|micro-?entreprise|association)', 'ES': r'\b(S\.\s?L\.?|S\.\s?A\.?|(?<=[A-ZÀ-Ú]\s)S,\s?L\b|CIF|NIF|aut[oó]nom[oa])',
         'IT': r'\b(S\.r\.l\.|S\.p\.A\.|s\.n\.c\.|s\.a\.s\.|P\.\s?IVA|Partita IVA|ditta individuale|cooperativa)'}
ADDR = {k: r'\b\d{4,5},?\s+\(?\s*\w+' for k in LEGAL}
# Lot 107: resta de la UE-27 (forma jurídica o identificador oficial, format de codi postal i nom del país o capital).
LEGAL.update({
    'BE': r'\b(B\.?V\.?|BVBA|N\.?V\.?|SRL|S\.?A\.?|VZW|ASBL|SComm|ondernemingsnummer|KBO|BCE|num[ée]ro d.entreprise|BTW\s?BE|TVA\s?BE)',
    'NL': r'\b(B\.\s?V\.|BV|N\.\s?V\.|V\.?O\.?F\.?|eenmanszaak|KvK|Kamer van Koophandel|BTW)',
    'LU': r'\b(S\.?\s?à\s?r\.?\s?l\.?|SARL|S\.A\.|RCS\s+Luxembourg|TVA\s?LU|LU\d{8})',
    'PL': r'(sp\.\s?z\s?o\.\s?o\.|S\.A\.|\bNIP\b|\bREGON\b|\bKRS\b|spółka|działalność gospodarcza)',
    'CZ': r'(s\.\s?r\.\s?o\.|a\.\s?s\.|\bIČO?\b|\bDIČ\b|\bOSVČ\b)',
    'SK': r'(s\.\s?r\.\s?o\.|a\.\s?s\.|\bIČO\b|\bDIČ\b|IČ\s?DPH)',
    'SE': r'\b(AB|Aktiebolag|org\.?\s?nr|organisationsnummer|enskild firma|HB|KB)\b',
    'DK': r'\b(ApS|A/S|CVR|IVS|I/S)',
    'FI': r'\b(Oy|Oyj|Ay|Ky|Tmi|Y-tunnus|toiminimi)\b',
    'EE': r'\b(OÜ|AS|MTÜ|registrikood|FIE)\b',
    'LV': r'\b(SIA|AS|reģ\.?\s?nr|PVN)\b',
    'LT': r'\b(UAB|AB|MB|IĮ|įmonės kodas|PVM)\b',
    'PT': r'\b(Lda|Unipessoal|S\.A\.|NIPC|NIF|contribuinte)',
    'RO': r'\b(S\.R\.L\.|SRL|S\.A\.|CUI|CIF|PFA|Nr\.?\s?Reg\.?\s?Com|J\d{2}/\d+)',
    'HU': r'(Kft\.|Zrt\.|Bt\.|Nyrt\.|adószám|cégjegyzékszám|egyéni vállalkozó)',
    'HR': r'(d\.\s?o\.\s?o\.|j\.\s?d\.\s?o\.\s?o\.|d\.\s?d\.|\bOIB\b|\bobrt\b)',
    'SI': r'(d\.\s?o\.\s?o\.|d\.\s?d\.|s\.\s?p\.|matična številka|davčna številka|ID za DDV)',
    'BG': r'(ЕООД|ООД|\bЕТ\b|\bАД\b|ЕИК|БУЛСТАТ|\bEOOD\b|\bOOD\b)',
    'GR': r'(Α\.Ε\.|Ε\.Π\.Ε\.|Ι\.Κ\.Ε\.|Ο\.Ε\.|ΑΦΜ|ΓΕΜΗ|\bIKE\b|\bAFM\b)',
    'CY': r'\b(Ltd|Limited|Λτδ|Λίμιτεδ|ΗΕ\s?\d+|HE\s?\d+)',
    'IE': r'\b(Ltd|Limited|DAC|CRO|Company\s+(?:Registration\s+)?(?:No|Number)|VAT\s+(?:No|Number))',
    'MT': r'\b(Ltd|Limited|C\s?\d{4,}|VAT\s+(?:No|Number)|MT\d{8})'})
ADDR.update({'BE': r'\b\d{4}\s+\w+', 'NL': r'\b\d{4}\s?[A-Z]{2}\b', 'LU': r'\bL-?\d{4}\b', 'PL': r'\b\d{2}-\d{3}\b', 'CZ': r'\b\d{3}\s?\d{2}\b',
             'SK': r'\b\d{3}\s?\d{2}\b', 'SE': r'\b\d{3}\s?\d{2}\b', 'DK': r'\b\d{4}\s+\w+', 'FI': r'\b\d{5}\b', 'EE': r'\b\d{5}\b',
             'LV': r'\bLV-?\d{4}\b', 'LT': r'\bLT-?\d{5}\b', 'PT': r'\b\d{4}-\d{3}\b', 'RO': r'\b\d{6}\b', 'HU': r'\b\d{4}\b',
             'HR': r'\b\d{5}\s+\w+', 'SI': r'\b\d{4}\s+\w+', 'BG': r'\b\d{4}\b', 'GR': r'\b\d{3}\s?\d{2}\b', 'CY': r'\b\d{4}\b',
             'IE': r'\b[AC-FHKNPRTV-Y]\d{2}\s?[0-9AC-FHKNPRTV-Y]{4}\b', 'MT': r'\b[A-Z]{3}\s?\d{4}\b'})
COUNTRYWORD = {'DE': r'Deutschland|Germany|Berlin|Hamburg|München|Köln|Frankfurt', 'AT': r'Österreich|Austria|Wien|Graz|Linz|Salzburg|Innsbruck',
               'FR': r'France|Paris|Marseille|Lyon|Toulouse|Nice', 'ES': r'España|Spain|Madrid|Barcelona|Val[eè]ncia|Zaragoza', 'IT': r'Italia|Italy|Roma|Milano|Napoli|Torino|Palermo'}
COUNTRYWORD.update({'BE': r'Belgi[eëu]|Belgique|Belgium|Antwerpen|Antwerp|Gent|Ghent|Bruxelles|Brussel|Brussels|Liège|Luik', 'NL': r'Nederland|Netherlands|Amsterdam|Rotterdam|Utrecht',
                    'LU': r'Luxembourg|Luxemburg|Lëtzebuerg', 'PL': r'Polska|Poland|Warszawa|Kraków|Łódź|Wrocław', 'CZ': r'Česk[áo]|Czech|Czechia|Czech Republic|Praha|Prague|Brno',
                    'SK': r'Slovensk[oá]|Slovakia|Bratislava|Košice', 'SE': r'Sverige|Sweden|Stockholm|Göteborg|Malmö', 'DK': r'Danmark|Denmark|København|Aarhus',
                    'FI': r'Suomi|Finland|Helsinki|Espoo|Tampere', 'EE': r'Eesti|Estonia|Tallinn|Tartu', 'LV': r'Latvija|Latvia|Rīga|Riga',
                    'LT': r'Lietuva|Lithuania|Vilnius|Kaunas', 'PT': r'Portugal|Lisboa|Porto|Sintra', 'RO': r'Rom[aâ]nia|Romania|Bucure[sșş]ti|Cluj',
                    'HU': r'Magyarország|Hungary|Budapest|Debrecen', 'HR': r'Hrvatska|Croatia|Zagreb|Split', 'SI': r'Slovenija|Slovenia|Ljubljana|Maribor',
                    'BG': r'България|Bulgaria|София|Sofia|Пловдив|Plovdiv', 'GR': r'Ελλάδα|Ελλάς|Greece|Αθήνα|Athens|Θεσσαλονίκη',
                    'CY': r'Κύπρος|Cyprus|Λεμεσός|Limassol|Λευκωσία|Nicosia|Στρόβολος', 'IE': r'Ireland|Éire|Dublin|Cork', 'MT': r'Malta|Valletta|San Pawl'})
# C-190-01: cada forma jurídica o identificador acaba en un límit de paraula («SA» no és dins de «SATISFIED»), i la forma, l'adreça i
# el país s'han de trobar junts (finestra de 200 caràcters, sense selectors de país o moneda): mai a llocs diferents de la pàgina.
# El NIF-IVA de la UE en el format oficial del país (ES B12345678, DE 123456789, NL 123456789B01…) també identifica l'empresa,
# i a DE/AT també el número de registre mercantil (HRB/HRA, Firmenbuch) i la menció del número d'IVA.
_VAT_FMT = {'AT': r'ATU\s?\d{8}', 'BE': r'BE\s?0?\d{3}[. ]?\d{3}[. ]?\d{3}', 'BG': r'BG\s?\d{9,10}', 'CY': r'CY\s?\d{8}[A-Z]',
            'CZ': r'CZ\s?\d{8,10}', 'DE': r'DE\s?\d{3}\s?\d{3}\s?\d{3}', 'DK': r'DK\s?\d{2}\s?\d{2}\s?\d{2}\s?\d{2}', 'EE': r'EE\s?\d{9}',
            'GR': r'EL\s?\d{9}', 'ES': r'ES\s?[A-Z0-9]\d{7}[A-Z0-9]', 'FI': r'FI\s?\d{8}', 'FR': r'FR\s?[0-9A-Z]{2}\s?\d{3}\s?\d{3}\s?\d{3}',
            'HR': r'HR\s?\d{11}', 'HU': r'HU\s?\d{8}', 'IE': r'IE\s?\d{7}[A-Z]{1,2}', 'IT': r'IT\s?\d{11}', 'LT': r'LT\s?\d{9,12}',
            'LU': r'LU\s?\d{8}', 'LV': r'LV\s?\d{11}', 'MT': r'MT\s?\d{8}', 'NL': r'NL\s?\d{9}\s?B\s?\d{2}', 'PL': r'PL\s?\d{10}',
            'PT': r'PT\s?\d{9}', 'RO': r'RO\s?\d{2,10}', 'SE': r'SE\s?\d{12}', 'SI': r'SI\s?\d{8}', 'SK': r'SK\s?\d{10}'}
_REG_EXTRA = {'DE': r'|USt-?\s?Id(?:Nr)?\.?|Umsatzsteuer-?\s?Identifikationsnummer|HR[AB]\s?\d+|Handelsregister|Registergericht',
              'AT': r'|ATU\d{8}|Firmenbuch(?:nummer)?|FN\s?\d+\s?[a-z]?|Firmenbuchgericht'}
LEGAL = {k: r'(?:' + v + _REG_EXTRA.get(k, '') + r'|(?<![A-Z0-9])' + _VAT_FMT[k] + r')(?!\w)' for k, v in LEGAL.items()}


# C-190-01: el nom del país o de la ciutat és una paraula sencera («Roma» no és dins de «Romandie»), també en majúscules (ITALY),
# i un bloc amb un país de fora de la UE (Suïssa, Estats Units, Regne Unit…) no estableix cap país UE-27.
COUNTRYWORD = {k: r'(?<!\w)(?:' + v + '|' + v.upper() + r')(?!\w)' for k, v in COUNTRYWORD.items()}
NON_EU = re.compile(r'(?<!\w)(?:Switzerland|Schweiz|Suisse|Svizzera|Suiza|United States|USA|U\.S\.A\.|[ÉE]tats[- ]Unis|Estados Unidos|Stati Uniti|'
                    r'Vereinigte Staaten|Verenigde Staten|United Kingdom|UK|Royaume[- ]Uni|Reino Unido|Regno Unito|Vereinigtes Königreich|'
                    r'England|Scotland|Wales|Norway|Norge|Norwegen|Iceland|Turkey|Türkiye|Ukraine|Україна|Russia|China|Hong Kong|Delaware|'
                    r'Liechtenstein|Monaco|Andorra|Serbia|Bosnia|Albania|Montenegro|North Macedonia|Moldova|Georgia|Israel|Canada|Australia|Japan)(?!\w)')


# C-190-01: etiquetes d'identificador oficial que només existeixen en un país (o el NIF-IVA amb el prefix del país).
UNIQUE_ID = {'DE': r'USt-?\s?Id(?:Nr)?\.?|Umsatzsteuer-?\s?Identifikationsnummer|Handelsregister|HR[AB]\s?\d+', 'AT': r'Firmenbuch\w*|FN\s?\d+\s?[a-z]',
             'FR': r'SIRET|SIREN', 'IT': r'P\.\s?IVA|Partita IVA', 'NL': r'KvK|Kamer van Koophandel', 'BE': r'ondernemingsnummer|KBO|BCE',
             'PL': r'NIP|REGON|KRS', 'SK': r'IČ\s?DPH', 'DK': r'CVR(?:-?nr\.?)?', 'FI': r'Y-tunnus', 'EE': r'registrikood', 'HR': r'OIB',
             'SI': r'matična številka|ID za DDV', 'HU': r'adószám|cégjegyzékszám', 'RO': r'Nr\.?\s?Reg\.?\s?Com|J\d{2}/\d+', 'PT': r'NIPC',
             'GR': r'ΑΦΜ|ΓΕΜΗ', 'LT': r'įmonės kodas'}
UNIQUE_ID = {k: r'(?<!\w)(?:' + UNIQUE_ID.get(k, r'(?!)') + r'|' + _VAT_FMT[k] + r')(?!\w)' for k in LEGAL}


# Països amb codi postal de 4 xifres sense lletres (es confon amb un any o una quantitat): sempre cal el nom del país o d'una ciutat.
WORD_REQUIRED = frozenset({'AT', 'BE', 'BG', 'CY', 'DK', 'HU', 'SI'})
ADDR_STRICT = {'DE': r'\b\d{5},?\s+\w+', 'FR': r'\b\d{5},?\s+\w+', 'ES': r'\b\d{5},?\s+\w+', 'IT': r'\b\d{5},?\s+\(?\s*\w+'}
_YEAR = re.compile(r'(?:19|20)\d\d')
DISTINCT_POSTCODE = frozenset({'NL', 'LU', 'LV', 'LT', 'PL', 'PT', 'IE', 'MT'})  # format amb lletres o guió: mai un any


def _strip_selectors(text: str) -> str:
    """C-190-01. Args: text. Returns: el text sense selectors de país, moneda o idioma."""
    return SELECTOR_COUNTRIES.sub(' ', SELECTOR_SYMBOL.sub(' ', SELECTOR.sub(' ', text)))


def _addr_near(win: str, country: str, need_word: bool) -> re.Match | None:
    """C-190-01. Args: finestra de text, país i si cal el nom del país. Returns: el codi postal del país a la finestra (format
    estricte quan el país ve del domini; mai un any), amb el nom del país o d'una ciutat quan cal; None si no n'hi ha."""
    word = need_word or country in WORD_REQUIRED
    for m in re.finditer(ADDR[country] if word else ADDR_STRICT.get(country, ADDR[country]), win):
        if (country not in DISTINCT_POSTCODE and _YEAR.fullmatch(re.match(r'\D*(\d+)', m.group(0)).group(1))
                and not re.match(r'\s*(?:' + COUNTRYWORD[country] + ')', win[m.start() + len(re.match(r'\D*\d+', m.group(0)).group(0)):])):
            continue  # un any (© 2026 …), tret que el segueixi una ciutat del país (2000 Antwerpen)
        if win[m.end():m.end() + 1] in ('/', ')', '-') and re.fullmatch(r'\d+', m.group(0)) or win[max(0, m.start() - 1):m.start()] in ('/', '+', '('):
            continue  # part d'un telèfon (0574/989475, (+39)…), no un codi postal
        if not word or re.search(COUNTRYWORD[country], win):
            return m
    return None


def address_block(text: str, country: str, window: int = 200, known: bool = True) -> re.Match | None:
    """C-190-01. Args: text d'una pàgina, país i si el país ve del domini. Returns: un codi postal del país segons `_addr_near`
    (amb el nom del país o d'una ciutat a ≤`window` caràcters quan cal), després de treure els selectors; None si no n'hi ha."""
    text = _strip_selectors(text)
    for m in re.finditer(ADDR[country], text):
        win = text[max(0, m.start() - window):m.end() + window]
        if not NON_EU.search(win) and _addr_near(win, country, need_word=not known):
            return m
    return None


# C-103-03: una menció genèrica d'Europa/UE no prova que s'enviï a Espanya («keinen Versand mehr in die EU»). FOREIGN només impedeix
# el FAIL; el PASS exigeix SPAIN_EXPLICIT (Espanya o tota la UE/món) sense negació a prop.
FOREIGN = re.compile(r'Spanien|Spain|España|Espagne|Spagna|EU-Länder|EU-Ausland|europaweit|EU-weit|Europe|Europa|europ[ée]en\w*|europäisch\w*|europe[oi]\w*|'
                     r'international|weltweit|Union européenne|Unione Europea|Unión Europea|\bEU\b', re.I)
SPAIN_EXPLICIT = re.compile(r'Spanien|\bSpain\b|España|Espagne|Spagna|Spanje|Hiszpani\w*|Španělsk\w*|Španielsk\w*|Espanja\w*|Espanha|'
                            r'Spania|Spanyolorsz\w*|Ισπανί\w*|Španjolsk\w*|Španij\w*|Hispaania\w*|Spānij\w*|Ispanij\w*|Испани\w*|Spanja|europaweit|EU-weit|weltweit|worldwide|in\s+alle\s+(?:EU-)?(?:Länder|Mitgliedstaaten)|'
                            r'alle\s+Länder\s+der\s+(?:EU|Europäischen\s+Union)|dans\s+toute\s+l[\'’](?:Europe|Union\s+européenne)|'
                            r'in\s+tutta\s+(?:l[\'’])?(?:Europa|Unione\s+Europea)|a\s+toda\s+(?:la\s+)?(?:Unión\s+Europea|Europa)|all\s+EU\s+countries|'
                            # C-189-05: «within the European Union», «across Europe», «binnen de EU», «innerhalb der EU» i una tarifa
                            # d'enviament per a tota la UE («EU (Europese Unie): €12,95») a la política d'enviament
                            r'\b(?:within|to|across|throughout)\s+(?:the\s+)?(?:European\s+Union|EU|Europe)\b|\b(?:all|every)\s+(?:European|EU)\s+(?:countries|member\s+states)|'
                            r'\b(?:binnen|naar)\s+(?:de\s+)?(?:EU|Europa|Europese\s+Unie)\b|\binnerhalb\s+(?:der\s+)?(?:EU|Europäischen\s+Union|Europas)\b|'
                            # C-211-63: «in die Mitgliedstaaten der Europäischen Union» i les tarifes amb una llista de codis ISO («Europa 2 (FR, IT, ES, PT)»)
                            r'\b(?:in|to|into)\s+(?:die|alle|the|all)\s+(?:Mitgliedstaaten|member\s+states)\s+(?:der|of\s+the)\s+(?:EU\b|Europäischen\s+Union|European\s+Union)|'
                            r'(?-i:[(](?:[A-Z]{2},\s*){1,30}ES(?:,\s*[A-Z]{2}){1,30}\)|\(ES(?:,\s*[A-Z]{2}){2,30}\)|\((?:[A-Z]{2},\s*){2,30}ES\))|'
                            r'dans\s+l[\'’]Union\s+européenne|\b(?:EU|Europese\s+Unie|Europäische\s+Union|Union\s+européenne|Unión\s+Europea)\s*(?:\([^)]{0,25}\))?\s*:\s*€\s?\d', re.I)
NEGATION = re.compile(r'\b(?:kein\w*|nicht|leider|nur|ausgenommen|außer|ausser|pas|sauf|except\w*|not|no|non|tranne|salvo|excepto|'
                      r'niet|geen|uitgezonderd|nie|ne|nezasíláme|nedoručujeme|inte|ej|ikke|ei|não|nao|nu|nem|δεν|όχι|nav|nėra|не|ma|'
                      r'behalve|oprócz|kromě|okrem|utom|undtagen|paitsi|exceto|cu excepția|kivéve|osim|razen|välja arvatud|izņemot|išskyrus|освен|εκτός|buiten|outside|außerhalb|ausserhalb|hors|fuera|fuori)\b', re.I)


_CUR = re.compile(r'\b(?:EUR|SEK|DKK|NOK|PLN|CZK|HUF|RON|BGN|CHF|GBP|USD|RSD|KRW|ISK|LKR|SBD|SHP|JPY|AUD|CAD|TRY|UAH)\b')


def _in_selector(text: str, m: re.Match) -> bool:
    """C-107-03: la menció és dins d'un selector de país/moneda si al voltant (±200 caràcters) hi ha ≥ 4 codis de moneda o ≥ 5 noms
    de país. Returns: True si és un selector."""
    win = text[max(0, m.start() - 200):m.end() + 200]
    return len(_CUR.findall(win)) >= 4 or len(re.findall(_COUNTRIES, win, re.I)) >= 5


# C-196-03: «Every customer with a bank account within the European Union is able to pay» és una frase de pagament, no d'enviament.
PAYMENT_CTX = re.compile(r'bank\s*acc?ount|bankrekening|bankkonto|compte\s+bancaire|cuenta\s+bancaria|conto\s+bancario|\bpay(?:ment)?s?\b|\bbetal\w*|'
                         r'\bzahl\w*|paiement|\bpago\w*|pagament\w*|płat\w*|platb\w*|\bmaksu\w*|\bIBAN\b|\bSEPA\b', re.I)


def _payment_context(text: str, m: re.Match) -> bool:
    """C-196-03: la menció de la UE és dins d'una frase de pagament (paraula de pagament als 100 caràcters anteriors i cap paraula
    d'enviament als 100 caràcters del voltant). Returns: True si s'ha d'ignorar com a prova d'enviament a Espanya."""
    before = text[max(0, m.start() - 100):m.start()]
    around = text[max(0, m.start() - 100):m.end() + 100]
    return bool(PAYMENT_CTX.search(before)) and not s11t.DELIVERY.search(around)


def ships_to_spain(text: str) -> re.Match | None:
    """Returns: la primera menció explícita d'Espanya o de tota la UE sense negació en els 60 caràcters anteriors, fora d'un
    selector de país/moneda i fora d'una frase de pagament (C-196-03); si no, None."""
    for m in SPAIN_EXPLICIT.finditer(text):
        if not NEGATION.search(text[max(0, m.start() - 60):m.start()]) and not _in_selector(text, m) and not _payment_context(text, m):
            return m
    return None


# C-196-04: l'enviament fora del país només «a petició» o amb pressupost previ per correu no permet comprar a l'instant cap a
# Espanya sense contactar ningú (canon: cap contacte extern; D-111-01): S11 FAIL quan la política no nomena Espanya.
ON_REQUEST = re.compile(r'(?:andere\s+landen|buitenland\w*|other\s+countries|international\w*|abroad|outside\s+(?:of\s+)?(?:the\s+)?[A-Z]\w+|'
                        r'andere(?:n)?\s+L[äa]nder\w*|Ausland\w*|autres\s+pays|[ée]tranger|otros\s+pa[ií]ses|extranjero|altri\s+paesi|estero|'
                        r'\w*ulkopuoli\w*|ulkomaille|kansainv[äa]li\w*|andra\s+l[äa]nder|utlandet|andre\s+lande|udlandet|inne\s+kraje|zagranic\w*)'
                        r'[^.!?]{0,160}?(?:op\s+aanvraag|(?:on|upon)\s+request|request\s+a\s+(?:shipping\s+|delivery\s+)?quot\w*|auf\s+Anfrage|'
                        r'sur\s+demande|sur\s+devis|bajo\s+(?:petici[oó]n|consulta|presupuesto)|a\s+consultar|su\s+richiesta|'
                        r'pyydet[äa][äa]n\s+(?:toimitus)?tarjou\w*|p[åa]\s+f[öo]rfr[åa]gan|p[åa]\s+foresp[øo]rgsel|na\s+zapytanie)', re.I)
SECOND = re.compile(r'second[\s-]?hand|gebraucht|pre[\s-]?loved|pre[\s-]?owned|getragen|seconde main|d[\'’]occasion|segunda mano|usado|usata|usato|di seconda mano|'
                    r'tweedehands|gebruikt|używan\w*|z drugiej ręki|použit\w*|z druhé ruky|z druhej ruky|begagnad\w*|brugt\w*|genbrug(?:t|s(?:butik\w*|t[øo]j\w*|mode\w*|vare\w*))?\b|käytet(?:y|ty)\w*|'
                    r'kasutatud|lietot\w*|naudot\w*|dėvėt\w*|segunda m[ãa]o|second[ăa] m[âa]n[ăa]|purtat\w*|használt|rabljen\w*|polovn\w*|rabljen|'
                    r'употребяван\w*|втора употреба|μεταχειρισμέν\w*|second-hand|vintage pre-owned', re.I)
# C-190-01: també les monedes de fora de la UE dels selectors (Bosnia & Herzegovina BAM КМ…), que tallaven la cadena.
SELECTOR = re.compile(r'(?:[A-ZÀ-Ý][\w.\-&\' ]{1,40}\s+(?:EUR|USD|GBP|CHF|SEK|DKK|NOK|ISK|PLN|CZK|HUF|RON|BGN|BAM|RSD|MKD|ALL|MDL|UAH|TRY|GEL|'
                      r'AMD|AZN|BYN|RUB|CAD|AUD|NZD|JPY|CNY|HKD|SGD|ILS|AED|KRW|INR|BRL|MXN|ZAR)\s*(?:[€$£¥₺₴₽]|kr|zł|Kč|Ft|lei|лв|КМ|ден|din|Lek|L|₾|֏|₼|Br|₪|₩|₹|R\$?|\S{1,3})?\s*){4,}')
# C-107-01: també el selector amb el símbol de la moneda entre parèntesis («Bulgaria / България (лв) Czech Republic (Kč) … España (€)»).
SELECTOR_SYMBOL = re.compile(r'(?:[^\W\d_][^()\n]{1,40}?\s*\((?:€|£|\$|kr|Kč|лв|zł|Ft|lei|L|CHF|[A-Z]{3})\)\s*){4,}')
_COUNTRIES = ('Austria|Österreich|Belgium|Belgi[eëu]|Belgique|Bulgaria|България|Croatia|Hrvatska|Cyprus|Κύπρος|Czech Republic|Czechia|Česko|Česká republika|'
              'Denmark|Danmark|Estonia|Eesti|Finland|Suomi|France|Germany|Deutschland|Greece|Ελλάδα|Hungary|Magyarország|Ireland|Italy|Italia|Latvia|Latvija|'
              'Lithuania|Lietuva|Luxembourg|Malta|Netherlands|Nederland|Poland|Polska|Portugal|Romania|România|Slovakia|Slovensko|Slovenia|Slovenija|Spain|'
              'España|Sweden|Sverige|Norway|Norge|Switzerland|Schweiz|Suisse|United Kingdom|United States|Iceland|Ísland')
# C-107-01: també una llista de noms de país seguits (selector sense moneda: «Österreich Belgium Bulgaria / България … España …»).
SELECTOR_COUNTRIES = re.compile(r'(?:(?:' + _COUNTRIES + r')(?:\s*/\s*(?:' + _COUNTRIES + r'|\w+))?\s*(?:\([^)]{1,4}\))?\s*[,·|]?\s*){4,}', re.I)
# C-107-02: un val o targeta regal no és un article de segona mà; no es fa servir com a fitxa per a S03–S10.
GIFT = re.compile(r'gift[\s-]?card|gift[\s-]?voucher|voucher|gutschein|geschenkkarte|lahjakortti|presentkort|gavekort|cadeaubon|cadeaukaart|'
                  r'carte[\s-]cadeau|bon[\s-]cadeau|buono[\s-]regalo|carta[\s-]regalo|tarjeta[\s-]regalo|vale[\s-]regalo|cart[ãa]o[\s-]presente|'
                  r'karta[\s-]podarunkowa|bon[\s-]podarunkowy|d[áa]rkov[áa][\s-](?:karta|poukaz)|aj[áa]nd[ée]kk[áa]rtya|kinkekaart|dāvanu[\s-]karte|'
                  r'dovanų[\s-]kort|poklon[\s-]bon|darilni[\s-]bon|ваучер|подаръчна|δωροκάρτα|δωροεπιταγή', re.I)
DOMESTIC = re.compile(r"(?:nur|ausschließlich|ausschliesslich)\s+innerhalb\s+Deutschlands|Lieferung erfolgt (?:nur )?innerhalb Deutschlands|livraison (?:uniquement )?en France m[ée]tropolitaine|livraisons?\s+(?:se\s+font|sont\s+effectu[ée]es|s[’']effectuent|est\s+effectu[ée]e)\s+(?:uniquement|exclusivement|seulement)\s+en\s+France(?:\s+m[ée]tropol\w*)?|solo (?:in|per l[’'])Italia|(?:s[oó]lo|[uú]nicamente) (?:a|en|dentro de) (?:la )?Pen[ií]nsula|nur innerhalb Österreichs|nur nach Österreich", re.I)
# C-211-44: llista tancada de països de destí («Die Lieferung erfolgt im Inland (Deutschland) und in die nachstehenden Länder:
# Österreich, Schweiz.»). Si no hi surt Espanya, la UE ni tot el món, la política exclou Espanya encara que una fitxa o un selector
# de moneda digui una altra cosa: el contracte és la política d'enviament.
CLOSED_COUNTRIES = re.compile(r'(?:in die (?:nachstehenden|folgenden|nachfolgenden) l[äa]nder|(?:ship|deliver) (?:only )?to the following countries(?: only)?|'
                              r'spediamo (?:solo |solamente )?nei seguenti paesi|livrons (?:uniquement )?(?:dans|vers) les pays suivants)\s*:?\s*([^.;]{4,600})', re.I)


def closed_list_without_spain(text: str) -> re.Match | None:
    """C-211-44. Args: política d'enviament o condicions. Returns: la llista tancada de països si no inclou Espanya, la UE ni tot el món."""
    m = CLOSED_COUNTRIES.search(text)
    return m if m and not any(p.search(m[1]) for p in (s11t.SPAIN, s11t.EUROPE, s11t.WORLD)) else None


# C-191-01: «només dins del país» explícit en la resta de llengües de la UE-27 (taaskasutuspood.ee: «Teenust pakume ainult Eesti
# piires»). Sempre amb el marcador d'exclusivitat i el país de la botiga. C-199-01: en danès i suec, fins a dos mots entre el
# marcador i la preposició («Vi leverer kun varer inden for Danmark»).
DOMESTIC_EU = re.compile(r"\b(?:ainult|üksnes)\s+Eesti(?:\s+piires|sse|s)\b|\b(?:vain|ainoastaan)\s+Suome(?:en|ssa|n\s+sisällä)\b|"
                         r"\b(?:alleen|uitsluitend|enkel)\s+(?:binnen|in|naar)\s+(?:Nederland|België|Belgie)\b|"
                         r"\b(?:tylko|wyłącznie|jedynie)\s+na\s+terenie\s+(?:Polski|Rzeczypospolitej\s+Polskiej|kraju)\b|"
                         r"\b(?:pouze|jen)\s+(?:v\s+rámci|po|na\s+území|v)\s+(?:České\s+republiky|České\s+republice|ČR)\b|"
                         r"\b(?:iba|len|výhradne)\s+(?:v\s+rámci|na\s+území|po)\s+(?:Slovenska|SR|Slovenskej\s+republiky)\b|"
                         r"\b(?:endast|bara|enbart)\s+(?:\w+\s+){0,2}?(?:inom|i|till)\s+Sverige\b|\bkun\s+(?:\w+\s+){0,2}?(?:i|inden\s+for|til)\s+Danmark\b|"
                         r"\b(?:apenas|somente|só)\s+(?:para|em|no|dentro\s+de)\s+Portugal(?:\s+Continental)?\b|"
                         r"\bcsak\s+Magyarország(?:on|ra|\s+területén)\b|\b(?:samo|isključivo)\s+(?:unutar|na\s+području|u)\s+(?:Hrvatske|RH)\b|"
                         r"\b(?:samo|izključno)\s+(?:v|znotraj)\s+Sloveniji\b|\b(?:tikai|vienīgi)\s+Latvijā\b|\b(?:tik|tiktai)\s+Lietuvoje\b|"
                         r"\b(?:doar|numai|exclusiv)\s+(?:în|pe\s+teritoriul)\s+Rom[âa]niei\b|\bсамо\s+(?:в|на\s+територията\s+на)\s+България\b|"
                         r"μόνο\s+(?:εντός|στην)\s+Ελλάδα|\b(?:only|exclusively)\s+(?:within|in|to)\s+(?:Ireland|Malta|Cyprus|Estonia|Finland|the\s+Netherlands|Belgium|Poland|Czech\s+Republic|Sweden|Denmark|Portugal|Greece|Austria|Germany|France|Italy)\b|"
                         r"\bnur\s+(?:innerhalb\s+(?:Luxemburgs|Belgiens)|nach\s+Luxemburg)\b", re.I)


# C-191-01: una menció de l'estranger («Skal varen sendes til udlandet…») contradiu el «només dins del país»: UNKNOWN, mai FAIL.
ABROAD = re.compile(r'udland\w*|Ausland\w*|l[\'’]étranger|abroad|overseas|buitenland\w*|ulkomail\w*|ulkomaille|välismaa\w*|zagranic\w*|'
                    r'zahraničí|zahraniči\w*|utlandet|estero|extranjero|estrangeiro|külföld\w*|inozemstv\w*|ārzem\w*|užsien\w*|'
                    r'străinătate|чужбина|чужбината|εξωτερικό|international\w*|internacional\w*|internazional\w*', re.I)


# Àrea de lliurament declarada positivament i limitada a un país (sense «nur»): «Wir liefern (mit DHL) innerhalb Deutschlands».
# C-103-02: cal un verb de lliurament (no n'hi ha prou amb «Versand … innerhalb Deutschlands», que sol ser una tarifa) i el país no pot
# anar seguit d'altres destinacions («en France et dans la plupart des pays européens»).
_MORE = r"(?!\s*(?:,|et\b|und\b|sowie\b|e\b|y\b|and\b|ou\b|oder\b))"
# C-199-02: adreces web (amb o sense esquema) que s'esborren abans de buscar destins estrangers
# C-215-37: el text diu que ara no envia a fora; la llista de països del peu (idioma o moneda) no ho contradiu.
NO_ABROAD = re.compile(r"(?:Versand|Lieferung(?:en)?)\s+(?:ins?|nach)\s+(?:das\s+)?(?:EU-)?Ausland\s+(?:oder\s+in\s+andere\s+Länder\s+)?(?:ist|sind)\s+(?:(?:derzeit|momentan|aktuell|zurzeit|leider)\s+)*nicht\s+möglich|"
                       r"no\s+(?:realizamos|hacemos|efectuamos)\s+env[ií]os\s+(?:internacionales|al\s+extranjero|fuera\s+de)|we\s+(?:do\s+not|don[’']t)\s+(?:currently\s+)?(?:ship|deliver)\s+(?:abroad|internationally|outside)|"
                       r"nous\s+ne\s+(?:livrons|exp[ée]dions)\s+pas\s+(?:à\s+l[’']étranger|hors|en\s+dehors)|non\s+spediamo\s+(?:all[’']estero|fuori)", re.I)
WEB_ADDRESS = re.compile(r'(?:https?://|www\.)\S+|\b[\w-]+(?:\.[\w-]+)*\.(?:eu|com|org|net|int)(?:/\S*)?', re.I)
DELIVERY_AREA = re.compile(r"(?:wir\s+(?:liefern|versenden)|Lieferung\s+erfolgt|liefern\s+wir|versenden\s+wir)\s+(?:\w+\s+){0,4}?(?:nur\s+|ausschließlich\s+)?innerhalb\s+(?:Deutschlands|Österreichs)" + _MORE
                           + r"|(?:nous\s+livrons|nous\s+exp[ée]dions|\blivre)\s+(?:\w+\s+){0,3}?en\s+France\b" + _MORE
                           + r"|(?:enviamos|realizamos\s+env[ií]os)\s+(?:\w+\s+){0,4}?(?:a|en)\s+(?:toda\s+)?(?:Alemania|Francia|Italia)\b" + _MORE, re.I)
# C-211-24: la fórmula de protecció de dades («incorporados a un fichero automatizado», «tratamiento automatizado de datos») parla de les dades
# del client, no de l'accés a la web: no és una restricció. Es treu del text abans de buscar-hi una prohibició.
DATA_FILE = re.compile(r'\b(?:tratad|procesad|tractad|processad|trattat|tratad)\w+\s+(?:de\s+(?:forma|manera)|in\s+modo)\s+automati[tz]\w*|'
                       r'\b(?:ficheros?|fitxers?|ficheiros?|archivos?|arxius?|soportes?|bases?\s+de\s+datos|bases?\s+de\s+dades|bases?\s+de\s+dados|registros?)\s+(?:\w+\s+){0,2}?(?:no\s+)?'
                       r'(?:semi)?automati[tz]a\w*|\b(?:tratamientos?|tractaments?|tratamentos?|trattament[oi]|decisi(?:ones|ón|ons|ó)|decis(?:ões|ão)|decision[ei])\s+(?:\w+\s+){0,2}?(?:no\s+|não\s+)?'
                       r'(?:semi)?automati[tz]\w*(?:\s+(?:o|y|i|e|ou)\s+(?:no|não|non)\s+automati[tz]\w*)?', re.I)
CONTROLLER = re.compile(r'responsable|titular|verantwortlich|controller|titolare|respons[áa]vel|identi(?:dad|tat|t[ée])', re.I)  # C-211-45
PROHIBIT = re.compile(r'crawl\w*|scrap\w*|data[- ]?mining|\bbots?\b|spider|automatisierte?n?\s+(?:Abfrage|Zugriff|Programm|System)\w*|automated\s+(?:access|means|queries|systems)|extraction automatis\w*|acceso automatizado|accesso automatizzato|'
                     r'\brobot\w*|geautomatiseerd\w*|automatyczn\w*|automatick\w*|automatiser\w*\s+(?:åtkomst|adgang|insamling)|automaattis\w*|'
                     r'automatizad\w*|automatizat\w*|automatikus\w*|αυτοματοποιημ\w*', re.I)
CARD = re.compile(r'\bvisa\b|mastercard|kreditkarte|credit card|carte bancaire|carte de cr[ée]dit|cb\b|tarjeta|carta di credito|american express|maestro|'
                  r'creditcard|betaalkaart|karta płatnicza|kartą|platební kart\w*|platobn\w* kart\w*|kortbetalning|betalkort|betalingskort|dankort|'
                  r'maksukortti|luottokortti|pangakaart|maksājumu kart\w*|mokėjimo kortel\w*|cart[ãa]o|card bancar|bankkártya|kartic\w*|'
                  r'банкова карта|κάρτα', re.I)
# D-111-02 (N-09): pagament amb protecció del comprador. Targeta (CARD), PayPal i els moneders que carreguen una targeta (Apple Pay,
# Google Pay). Qualsevol altre mitjà (transferència, contra reemborsament, domiciliació, ajornament) no prova protecció: no dona PASS.
PROTECTED = re.compile(r'\bpay\s?pal\b|apple\s?pay|google\s?pay', re.I)
CART = re.compile(r'cart|warenkorb|panier|carrito|carrello|checkout|kasse', re.I)

# C-189-02 (lot 189): quan la botiga no té pàgina d'enviament o de desistiment pròpia, les condicions generals (AGB/CGV) solen
# portar-ne l'article. Només compta l'article amb capçalera numerada («ARTICLE 6 – LIVRAISON», «§ 4 Lieferung», «5. Envío»), fins a
# la capçalera següent: mai el text sencer de les condicions (hi ha clàusules genèriques de la UE que no són àrea de lliurament).
_HEAD = r'(?:\barticle|\bart\.|\bartikel|\bart[íi]culo|\barticolo|§|\b\d{1,2}[.)])\s*\d{0,2}[.)]?\s*[-–—:.]?\s*'
SECTION_HEAD = {
    'versand': re.compile(_HEAD + r'(?:livraisons?|exp[ée]dition|lieferung\w*|versand\w*|shipping|delivery|env[ií]os?|entregas?|'
                          r'spedizion[ei]|consegna|verzending|levering|bezorging|wysy[łl]ka|dostawa)\b', re.I),
    'widerruf': re.compile(_HEAD + r'(?:droit\s+de\s+)?(?:r[ée]tractation|widerruf\w*|desistimiento|recesso|withdrawal|right\s+of\s+withdrawal|'
                           r'herroeping\w*|odst[ąa]pieni\w*|returns?|'
                           r'devoluci[óo]n(?:es)?|devolu[çc][õo]es|devolu[çc][ãa]o|resi\b)\b', re.I),  # C-211-31: «8. DEVOLUCIONES»
}
NEXT_HEAD = re.compile(r'(?:\bARTICLE|\bArticle|\bArt\.|\bArtikel|\bArt[íi]culo|\bArticolo|§)\s*\d{1,2}\b|\b\d{1,2}[.)]\s+[A-ZÀ-ÝÄÖÜ][a-zà-ÿäöüß]')


# C-194-04 (lot 194): condicions amb capçaleres en majúscules i sense número («LIVRAISON a) …», «DROIT DE RETRACTATION - …»).
# Sense i: la capçalera ha d'anar en majúscules i seguida d'un separador o d'un apartat; «RETURNS» sol no compta (menú).
CAPS_HEAD = {
    'versand': re.compile(r'(?<![A-ZÀ-Ý])(?:LIVRAISONS?|EXP[ÉE]DITIONS?|LIEFERUNG(?:EN)?|VERSAND|SHIPPING|DELIVERY|ENV[ÍI]OS?|ENTREGAS?|'
                          r'SPEDIZION[EI]|CONSEGNA|VERZENDING|LEVERING|BEZORGING|WYSY[ŁL]KA|DOSTAWA)(?:\s+[A-ZÀ-Ý\'’]{2,}){0,3}'
                          r'\s*(?:[-–—:]\s|\s[a-z1-9]\)\s)'),
    'widerruf': re.compile(r'(?<![A-ZÀ-Ý])(?:DROIT\s+DE\s+)?(?:R[ÉE]TRACTATION|WIDERRUF\w*|DESISTIMIENTO|RECESSO|WITHDRAWAL|'
                           r'HERROEPING\w*|ODST[ĄA]PIENI\w*)\s*(?:[-–—:]\s|\s[a-z1-9]\)\s)'),
}
CAPS_NEXT = re.compile(r'(?<![A-ZÀ-Ý])[A-ZÀ-Ý]{4,}(?:\s+[A-ZÀ-Ý\'’]{2,}){0,5}\s*[-–—:]\s')


def terms_section(text: str, kind: str, limit: int = 4000) -> str:
    """C-189-02. Args: text de les condicions i tipus ('versand' o 'widerruf'). Returns: l'article amb capçalera d'aquest tipus fins a
    la capçalera següent (com a molt `limit` caràcters), o '' si les condicions no en tenen. C-194-04: si no hi ha cap article
    numerat, la capçalera en majúscules fins a la capçalera en majúscules següent."""
    m = SECTION_HEAD[kind].search(text)
    if not m:
        c = CAPS_HEAD[kind].search(text)
        if not c:
            return ''
        nxt = CAPS_NEXT.search(text, c.end())
        return text[c.start():min(nxt.start() if nxt else len(text), c.start() + limit)]
    nxt = NEXT_HEAD.search(text, m.end() + 1)
    end = min(nxt.start() if nxt else len(text), m.start() + limit)
    return text[m.start():end]

# C-189-03 (lot 189): fora de les pàgines de política, una menció d'Espanya (o de tota la UE/món) només compta si és a prop d'una
# paraula d'enviament («Envío a toda España», «Worldwide shipping»); una adreça, una regió o una selecció de futbol no ho són.
SHIP_WORD = re.compile(r'env[ií]o\w*|enviamos|shipping|ship(?:s|ped)?\b|delivery|deliver\w*|versand\w*|versenden|liefer\w*|livraison\w*|'
                       r'livrons|exp[ée]di\w*|spedizion\w*|spediamo|consegna\w*|verzend\w*|verzonden|bezorg\w*|leveri\w*|wysy[łl]\w*|'
                       r'dostaw\w*|frakt\w*|toimitu\w*|entrega\w*|envio\w*', re.I)


def ships_near(text: str, span: int = 80) -> re.Match | None:
    """C-189-03. Returns: la primera menció d'Espanya o de tota la UE/món (ships_to_spain) amb una paraula d'enviament a `span`
    caràcters o menys; si no, None."""
    for m in SPAIN_EXPLICIT.finditer(text):
        if NEGATION.search(text[max(0, m.start() - 60):m.start()]) or _in_selector(text, m):
            continue
        if SHIP_WORD.search(text[max(0, m.start() - span):m.end() + span]):
            return m
    return None

# C-189-04 (lot 189, repesca): quan l'avís legal no hi és o no identifica, el bloc d'identitat legal de les condicions o del peu de
# l'inici; la forma jurídica (o identificador), el codi postal i el país o la ciutat han de ser a ≤200 caràcters els uns dels altres
# (un selector de països o una sigla soltera no ho són), i ha de casar un sol país UE-27.
# C-208-03 (lot 208): la forma jurídica d'un organisme de resolució de conflictes, mediació o arbitratge citat a les condicions
# («Universalschlichtungsstelle des Bundes am Zentrum für Schlichtung e.V., Straßburger Straße 8, 77694 Kehl») no és la identitat
# de la botiga: una forma jurídica amb un d'aquests noms a ≤60 caràcters al davant no compta.
DISPUTE_BODY = re.compile(r'schlichtung\w*|streitbeilegung\w*|streitschlichtung\w*|ombuds\w*|m[ée]diat(?:eur|ion|rice)\w*|'
                          r'mediador\w*|mediaci[oó]n|arbitra\w*|geschillencommissie|geschillen|tvisteløsning\w*|reklamationsnævn\w*|'
                          r'allmänna reklamationsnämnden|kuluttajariitalautakunta', re.I)


def legal_block(text: str, country: str | None = None, window: int = 200) -> tuple[str, re.Match] | None:
    """C-189-04 i C-190-01. Args: text d'una pàgina de la botiga i, si se sap, el país. Returns: (país, coincidència de la forma
    jurídica) si hi ha un bloc d'identitat legal d'un sol país UE-27: forma o identificador i, a ≤`window` caràcters, una adreça
    (`_addr_near`); None si cap o més d'un."""
    text = _strip_selectors(text)
    hits: dict[str, re.Match] = {}
    known = country in LEGAL
    for k in ([country] if known else sorted(LEGAL)):
        for m in re.finditer(LEGAL[k], text):
            win = text[max(0, m.start() - window):m.end() + window]
            if DISPUTE_BODY.search(text[max(0, m.start() - 60):m.end()]):  # C-208-03: el nom de l'organisme just davant de la forma
                continue
            if not NON_EU.search(win) and _addr_near(win, k, need_word=not known):
                hits[k] = m
                break
    if country == 'ES' and not hits and (m := _es_nif_and_street(text)):
        return 'ES', m
    return next(iter(hits.items())) if len(hits) == 1 else None


SITE_USE = re.compile(r'condiciones\s+(?:generales\s+)?de\s+(?:uso|acceso)|condicions\s+d[’\'](?:ús|accés)|Nutzungsbedingungen|condizioni\s+d[’\']uso|conditions\s+d[’\']utilisation|terms\s+of\s+use', re.I)
RETURN_DAYS = re.compile(r'\b(?:1[4-9]|[23]\d)\s+(?:d[ií]as|dies|jours|giorni|Tagen?|days|dagen)\b', re.I)
ES_NIF = re.compile(r'(?<!\w)(?:C\.?\s?I\.?\s?F|N\.?\s?I\.?\s?F|D\.?\s?N\.?\s?I)\.?\s?(?:n[ºo°]?\.?)?\s?:?\s?([A-Z0-9]-?\d{7}-?[A-Z0-9])(?!\w)', re.I)
ES_STREET = re.compile(r'(?<!\w)(?:calle|c/|carrer|avd?a?\.|avda|avenida|avinguda|pla[zç]a|paseo|passeig|ronda|camino|pol[íi]gono)\s?[^:;|]{2,60}?\d{1,4}\b[^:;|]{0,40}?(?<!\d)'
                       r'(?:0[1-9]|[1-4]\d|5[0-2])\d{3}\b,?\s+[A-ZÀ-Ú]\w+', re.I)


def visible_conditions(col: Any, pg: dict[str, Any]) -> bool:
    """C-215-35. Args: recollida i pàgines d'una botiga sense pàgina de condicions. Returns: si té igualment visibles les condicions, la devolució i el
    transport que demana §3.3.20 S11: l'avís legal en declara les d'ús, i les pàgines d'enviament i de devolució hi són i diuen el termini de devolució."""
    return bool(pg.get('versand') and pg.get('widerruf') and pg.get('impressum') and SITE_USE.search(col.text(pg['impressum']))
                and RETURN_DAYS.search(col.text(pg['widerruf'])))


def _es_nif_and_street(text: str) -> re.Match | None:
    """C-211-55. Args: text de l'avís legal d'una botiga del domini espanyol. Returns: la coincidència del NIF si el text en publica un amb la
    seva etiqueta i el caràcter de control oficial correcte, i també una adreça postal espanyola completa (via, número, codi postal i
    població) encara que sigui a un altre paràgraf de la mateixa pàgina (l'avís legal al cos i la botiga al peu); None si en falta cap."""
    nif = next((m for m in ES_NIF.finditer(text) if es_nif_ok(re.sub(r'\W', '', m[1]).upper())), None)
    return nif if nif and ES_STREET.search(text) else None


# C-189-04: declaració de segona mà a nivell de botiga (inici, condicions, preguntes freqüents). Només termes inequívocs: mai
# «used/usato/usado/gebruikt» (també són verbs: «kan worden gebruikt») ni «vintage» sol.
SECOND_SHOP = re.compile(r'second[\s-]?hand|pre[\s-]?owned|pre[\s-]?loved|seconde[\s-]main|d[\'’]occasion\b|de\s+segunda\s+mano|'
                         r'gebrauchte?[nrs]?\s+(?:Ware|Waren|Sachen|Artikel|Kleidung|Mode)|Gebrauchtwaren|tweedehands|begagnad\w*|'
                         r'genbrug(?:t|s(?:butik\w*|t[øo]j\w*|mode\w*|vare\w*))?\b|brugt\w*\s+t[øo]j|käytet(?:y|ty)\w*|z\s+drugiej\s+ręki|second[ăa]\s+m[âa]n[ăa]|di\s+seconda\s+mano|'
                         r'segunda\s+m[ãa]o|použit[ée]\s+(?:oblečení|zboží)|használt\s+ruh', re.I)

# C-208-01 (lot 208): una clàusula legal genèrica sobre articles usats («für gebrauchte Sachen wird die Gewährleistung
# ausgeschlossen», «bei gebrauchten Waren die Mängelrechte…», «1 año para productos de segunda mano», «Retur av begagnade varor»)
# no és una declaració de la botiga que ven segona mà: el terme ve just després d'una preposició o d'un verb condicional i hi ha
# una paraula de garantia, defectes o devolució a prop. «nunca/never/jamais… » també neguen. Els compostos «genbrugsspand»
# (cubell de reciclatge) i el verb «käytetään» (s'utilitza) no són segona mà.
SHOP_NEVER = re.compile(r'\b(?:nunca|jam[aá]s|jamais|never|niemals|nooit|aldrig|koskaan|mai)\b', re.I)
SHOP_CONDITIONAL = re.compile(r'\b(?:für|fuer|bei|beim|soweit|sofern|wenn|falls|von|Verkauf|Lieferung|para|por|pour|for|per|av|of|voor|op)'
                              r'\W+(?:\w+\W+){0,2}$', re.I)
SHOP_LEGAL = re.compile(r'gew[äa]hrleist\w*|m[äa]ngel\w*|verj[äa]hr\w*|haftung|garant\w*|warrant\w*|retur\w*|reklamation\w*|'
                        r'conformit\w*|defect\w*|d[ée]faut\w*|defekt\w*', re.I)


def shop_clause(text: str, m: re.Match) -> bool:
    """C-208-01. Args: text de la pàgina i coincidència de SECOND_SHOP. Returns: si és una clàusula legal genèrica (condicional amb garantia o
    devolució a prop) o una negació («nunca vendemos…»), i per tant no declara que la botiga ven segona mà."""
    before = text[max(0, m.start() - 40):m.start()]
    if SHOP_NEVER.search(before):
        return True
    return bool(SHOP_CONDITIONAL.search(before)) and bool(SHOP_LEGAL.search(text[max(0, m.start() - 200):m.end() + 200]))



# C-215-35: la negació ha de ser de la mateixa oració. «…no es fácil, y más aún una prenda de segunda mano» no nega res; una enumeració
# negada («we do not sell second hand, vintage or pre-owned») sí, perquè després de la coma no hi comença cap oració coordinada.
CLAUSE_END = re.compile(r'[.;:!?]\s|,\s+(?:y|i|e|and|und|et|pero|però|sino|sinó|but|aber|sondern|mais|ma|en|maar)\b', re.I)


def declares_second_hand(text: str) -> re.Match | None:
    """C-189-04 i C-215-35. Args: text d'una pàgina de la botiga. Returns: la primera declaració inequívoca que ven segona mà, sense negació a la
    mateixa oració, que no sigui «second hand works» ni una clàusula legal genèrica; o None."""
    for m in SECOND_SHOP.finditer(text):
        before = CLAUSE_END.split(text[max(0, m.start() - 40):m.start()])[-1]
        if not NEGATION.search(before) and not re.match(r'\s*works?\b', text[m.end():m.end() + 8], re.I) and not shop_clause(text, m):
            return m
    return vintage_worn(text)


# C-215-40: «vintage» sol pot ser un estil; una frase que diu que les peces vintage porten signes d'ús declara roba usada.
WORN = re.compile(r"(?:signos?|se[ñn]ales?|marcas?)\s+de\s+(?:uso|desgaste)|senyals?\s+d[’']ús|signs?\s+of\s+(?:wear|use|age)|Gebrauchsspuren|Tragespuren|(?:traces?|signes?)\s+d[’'](?:usure|usage)|segni\s+(?:di\s+|d[’'])(?:uso|usura)|"
                  r"gebruikssporen|(?:tekenen|sporen)\s+van\s+gebruik|[śs]lady\s+(?:u[żz]ytkowania|noszenia)|sinais\s+de\s+uso|brugsspor|spår\s+av\s+användning|bruksspår", re.I)
GIVE_BACK = re.compile(r'devol|devuel|return|r[üu]ck|retour|renvo|reso\b|resi\b|restitu|zwrot|cambi(?:o|ar)\b|umtausch|exchange|[ée]chang|terug|retur', re.I)


def vintage_worn(text: str) -> re.Match | None:
    """C-215-40. Args: text d'una pàgina de la botiga. Returns: la menció de signes d'ús dins d'una frase que parla de peces vintage, sense negació ni
    condicions de devolució a la mateixa frase; o None."""
    for m in WORN.finditer(text):
        start = max((x.end() for x in re.finditer(r'[.;:!?]\s', text[max(0, m.start() - 250):m.start()])), default=0) + max(0, m.start() - 250)
        end = re.search(r'[.;!?](?:\s|$)', text[m.end():m.end() + 250])
        phrase = text[start:m.end() + (end.start() if end else 250)]
        if re.search(r'\bvintage\b', phrase, re.I) and not GIVE_BACK.search(phrase) and not NEGATION.search(text[start:m.start()][-40:]) and not re.search(r'\b(?:sin|ohne|without|sans|senza|zonder|bez|sem|sense)\W+(?:\w+\W+){0,2}$', text[start:m.start()], re.I):
            return m
    return None


# C-215-36: P02 deixa fora els mercats entre particulars. Només compta la frase en què el lloc es declara mercat a si mateix, amb el seu nom.
MARKETPLACE = re.compile(r'\b(?:ist|is|es|est|è|é|jest)\s+(?:ein|an?|una?|une|een|um)?\s*(?:[\w-]+[-\s]){0,2}?(?:Marktplatz|marketplace|market[\s-]place|place\s+de\s+march[ée]|marktplaats|mercado\s+(?:en\s+l[ií]nea|online))\b', re.I)


def own_marketplace(text: str, host: str) -> re.Match | None:
    """C-215-36. Args: text de les condicions o de «qui som» i amfitrió. Returns: la frase en què el lloc diu que ell mateix és un mercat, o None."""
    name = re.sub(r'[^a-z0-9]', '', host.lower().removeprefix('www.').split('.')[0])
    fold = str.maketrans({'ä': 'ae', 'ö': 'oe', 'ü': 'ue', 'ß': 'ss', 'é': 'e', 'è': 'e'})
    return next((m for m in MARKETPLACE.finditer(text) if name and re.sub(r'[^a-z0-9]', '', re.split(r'[.!?]\s', text[max(0, m.start() - 60):m.start()])[-1].lower().translate(fold)).endswith((name, name + re.sub(r'[^a-z0-9]', '', host.lower().rsplit('.', 1)[-1])))), None)


# C-194-05 (lot 194): S03 és «activitat real de roba/complements usats» (§3.3.20) dins l'abast de D-111-05 (botigues que
# potencialment puguin tenir Fred Perry). Una botiga de segona mà sense cap paraula de roba, calçat o complements de moda a
# l'inici ni a les fitxes (p. ex. revenda de joies d'or d'una sola marca) queda S03 UNKNOWN, mai PASS. Termes amb límit de
# paraula; els curts i ambigus («haut», «ing», «rok», «pet», «mala», «mode»: «le mode de retour») no hi són. Només rebaixa un PASS; mai crea un PASS.
FASHION = re.compile(r'\b(?:cloth(?:es|ing)|apparel|fashion|\w*wear|jackets?|coats?|\w*shirts?|tees|polos?|sweaters?|jumpers?|hoodies?|'
                     r'cardigans?|knitwear|dress(?:es)?|skirts?|jeans|denim|trousers|pants|shorts|blazers?|suits?|parkas?|sneakers?|'
                     r'trainers|shoes|boots|handbags?|bags?|caps?|hats|scarf|scarves|belts?|outfits?|garments?|'
                     r'v[êe]tements?|vestes?|manteaux?|manteau|chemises?|pulls?|sweats?|robes?|jupes?|jeans?|pantalons?|blousons?|'
                     r'chaussures?|baskets|sacs?|casquettes?|[ée]charpes?|ceintures?|friperie|(?:damen|herren|kinder|vintage)mode|tenues?|'
                     r'\w*(?:kleidung|jacken?|m[äa]ntel|hemd(?:en)?|pullover|pullis?|kleid(?:er)?|hosen?|schuhe|taschen?|m[üu]tzen?)|'
                     r'schals?|g[üu]rtel|oberteile?|strick\w*|'
                     r'\w*(?:kleding|kleren|jas(?:sen|je)?|overhemden?|truien?|trui|jurken?|broeken?|schoenen|tassen?|sjaals?)|riemen?|vesten?|'
                     r'ropa|moda|chaquetas?|abrigos?|camisas?|camisetas?|jerseys?|sudaderas?|vestidos?|faldas?|pantal[oó]n(?:es)?|'
                     r'vaqueros|zapatos|zapatillas|bolsos?|gorras?|bufandas?|cintur[oó]n(?:es)?|prendas?|'
                     r'abbigliamento|giacc(?:a|he)|cappott[oi]|camici[ae]|magli(?:a|e|one|oni)|felp[ae]|vestit[oi]|gonn[ae]|'
                     r'pantaloni|scarpe|bors[ae]|cappell[oi]|sciarp[ae]|cintur[ae]|'
                     r'roupas?|casacos?|camisolas?|saias?|cal[çc]as|sapatos|t[ée]nis|bon[ée]s?|'
                     r'odzie[żz]\w*|ubra[nń]\w*|kurtk\w*|koszul\w*|swetr\w*|sweter|bluz\w*|sukien\w*|sp[óo]dnic\w*|spodni\w*|buty|torb\w*|czap\w*|'
                     r'oble[čc]en[íi]\w*|bund[ay]|ko[šs]il[ey]|ko[šs]e[ľl]\w*|svetr\w*|mikin\w*|[šs]aty|sukn[ěe]|kalhot\w*|nohavic\w*|boty|top[áa]nk\w*|kabelk\w*|m[óo]d[ay]|'
                     r'\w*(?:kl[äa]der|jack(?:a|or)|skjort\w*|tr[öo]j\w*|kl[äa]nning\w*|kjol\w*|byxor|skor|v[äa]sk\w*|m[öo]ss\w*)|'
                     r'\w*(?:t[øo]j|jakke\w*|tr[øo]je\w*|kjole\w*|nederdel\w*|bukser|sko|taske\w*)|'
                     r'\w*(?:vaatte\w*|vaate\w*|takk\w*|paita\w*|mekko\w*|hame\w*|housu\w*|keng[äa]\w*|laukku\w*|muoti\w*)|'
                     r'ruh[aá]\w*|kab[áa]t\w*|pul[óo]ver\w*|szokny\w*|nadr[áa]g\w*|cip[őo]\w*|t[áa]sk[aá]\w*|divat\w*|'
                     r'haine|[îi]mbr[ăa]c[ăa]minte|geac[ăa]|c[ăa]ma[șs][ăa]|pulover\w*|rochi[ie]\w*|fust[ăae]\w*|pantofi|geant[ăa]|mod[ăa]|'
                     r'odje[ćc]\w*|obla[čc]il\w*|jakn\w*|ko[šs]ulj\w*|srajc\w*|haljin\w*|obleke?|hla[čc]e|cipel\w*|[čc]evlj\w*|torb\w*|'
                     r'drabu[žz]\w*|r[ūu]bai|striuk\w*|marškin\w*|suknel\w*|ap[ģg][ēe]rb\w*|dr[ēe]bes|krekl\w*|kleit\w*|riided|jope|s[äa]rk\w*|'
                     r'дрехи|облекло|яке|ризи?|рокл\w*|ρούχα|μπουφάν|πουκάμισ\w*|φόρεμ\w*|παπούτσι\w*)\b', re.I)
# C-198-01: un nom genèric de bossa («Sac de rangement» d'un portàtil, «Laptoptasche», «torba») no és per si sol senyal de moda:
# cal algun altre terme de roba, calçat o complements (les bosses de mà sí que compten).
BAG_GENERIC = re.compile(r'(?:bags?|sacs?|\w*taschen?|\w*tassen?|bolsos?|bors[ae]|torb\w*|kabelk\w*|\w*v[äa]sk\w*|\w*taske\w*|\w*laukku\w*)', re.I)


# C-208-04 (lot 208): un terme de segona mà de la fitxa seguit d'un objecte que no és moda («Gebrauchte Bikes», «Begagnad iPad»,
# «Gebrauchte E-Bikes», «muebles de segunda mano» no: aquí el terme va darrere) no és senyal de roba usada; cal almenys una
# coincidència que no vagi seguida d'un d'aquests objectes. Només rebaixa un PASS; mai en crea cap.
NONFASHION_OBJ = re.compile(r'\s*(?:[\w-]*bikes?|fahrr[äa]d\w*|r[äa]der|bicicl\w*|v[ée]los?|fietsen?|autos?|cars?|m[öo]bel\w*|furniture|'
                            r'meubles?|muebles?|mobili|meubels?|teile|ersatzteile|parts|pi[eè]ces|recambios|ricambi|onderdelen|ger[äa]te|'
                            r'devices|appareils|i?phones?|ipads?|macs?|apple|smartphones?|handys?|telefon\w*|laptops?|notebooks?|computer\w*|'
                            r'b[üu]cher|books?|livres?|libros?|libri|boeken|maschinen|machines|werkzeug\w*|instrument\w*|kameras?|cameras?|'
                            r'objektive?|spielzeug\w*|toys?|jouets?|juguetes?|giocattoli|speelgoed|kinderw[äa]gen|reifen|felgen|'
                            r'\w*ausstattung\w*|\w*einrichtung\w*|ladenbau|gastro\w*|k[üu]chen\w*|sp[üu]lmaschinen?)\b', re.I)


# C-208-05 (lot 208): el participi com a verb no és estat de segona mà: «Kleidung, die direkt auf der Haut getragen wird» (es porta),
# «was Sie gebraucht haben» (necessitar), «kan worden gebruikt» (es pot fer servir), «es usado» (s'utilitza). Compta l'adjectiu
# («Gebrauchte Jacken», «getragene Kleidung», «zgn. gebruikt») o el terme sol a la fitxa, no el verb.
VERB_AFTER = re.compile(r'\s+(?:wird|werden|worden|wurde|wurden|haben|hat|hatte|ist|sind|war|kann|können|soll|sollte|muss|müssen|'
                        r'wordt|werd|zijn|is|es|son|fue|viene|è|sono)\b', re.I)
VERB_BEFORE = re.compile(r'\b(?:wordt|worden|werd|werden|kan|kunnen|wird|es|son|fue|viene|è|sono|venire|ser|essere)\s+(?:\w+\s+){0,2}$', re.I)
PARTICIPLE = re.compile(r'(?:getragen|gebraucht|gebruikt|usado|usata|usato)$', re.I)


def _verbal(text: str, m: re.Match) -> bool:
    """C-208-05. Returns: si la coincidència és un participi usat com a verb (auxiliar just abans o just després)."""
    if not PARTICIPLE.search(m.group(0)) or re.match(r'\w', text[m.end():m.end() + 1]):
        return False
    return bool(VERB_AFTER.match(text, m.end()) or VERB_BEFORE.search(text[max(0, m.start() - 40):m.start()]))


def second_hand_fashion_term(text: str) -> bool:
    """C-208-04, C-208-05 i C-209-03. Returns: si la fitxa té algun terme de segona mà (SECOND) que no vagi seguit d'un objecte que no
    és moda, ni en paraula pròpia ni com a segon element d'un compost («Gebrauchtgeräte»), i que no sigui un participi usat com a verb."""
    return any(not NONFASHION_OBJ.match(text, re.match(r'\w*', text[m.end():]).end() + m.end())
               and not NONFASHION_OBJ.match(text, m.end()) and not _verbal(text, m)
               for m in SECOND.finditer(text))


def fashion_signal(text: str) -> bool:
    """Args: text de l'inici, la fitxa i els noms de les fitxes. Returns: si hi ha algun terme de moda que no sigui només un nom genèric de bossa (C-198-01)."""
    return any(not BAG_GENERIC.fullmatch(m.group(0)) or m.group(0).lower().startswith('hand') for m in FASHION.finditer(text))

# C-189-04: mitjà de pagament declarat fora de la fitxa. Una icona del peu (alt/title/aria-label) compta tal qual; en el text cal
# una paraula de pagament a prop (una clàusula genèrica que esmenta «credit card» no és cap mitjà acceptat) i sense negació.
PAY_WORD = re.compile(r'pa(?:y|iement|go|gamento|gament)\w*|zahl\w*|betal\w*|p[łl]atno\w*|platb\w*|maks\w*|accept\w*|akzept\w*|acceptons|'
                      r'aceptamos|accettiamo|accepteren|wir\s+nehmen|regl\w*|r[èe]glement', re.I)


# C-198-04: una fitxa de Shopify sense «image» al JSON-LD però amb og:image d'un fitxer del producte de la mateixa botiga té foto
OG_IMAGE = re.compile(r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]+content=["\'](?:https?:)?//[^/"\']+(/[^"\'?]*/(?:products|files|uploads)/[^"\'?]+)', re.I)


LD_JSON = re.compile(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', re.I | re.S)


def group_description(page: str) -> str:
    """C-211-29. Args: HTML de la fitxa. Returns: la descripció del ProductGroup de la fitxa (a Shopify la variant no la repeteix), o ''."""
    for blob in LD_JSON.findall(page):
        try:
            o = json.loads(blob)
        except ValueError:
            continue
        for x in o if isinstance(o, list) else [o]:
            if isinstance(x, dict) and x.get('@type') == 'ProductGroup' and str(x.get('description') or '').strip():
                return str(x['description']).strip()
    return ''


def og_photo(page: str) -> str | None:
    """C-198-04: Args: HTML de la fitxa. Returns: el camí de l'og:image si és un fitxer de producte de la botiga que la fitxa
    també mostra fora de les metadades (galeria o imatge principal), o None (una imatge general de compartir no compta)."""
    m = OG_IMAGE.search(page)
    if not m:
        return None
    name = m.group(1).rsplit('/', 1)[-1]
    body = re.sub(r'<meta[^>]*>', ' ', page)
    if re.search(r'logo|favicon|placeholder|default|banner', name, re.I):
        return None
    if name and name in body:
        return m.group(1)
    # C-211-37: WordPress mostra la foto en mides retallades («foto-600x750.jpg») o en un altre format («foto.jpg.webp», «foto.webp»)
    stem = re.sub(r'(?:-\d{2,4}x\d{2,4}|-scaled)?\.[a-z]{3,4}(?:\?.*)?$', '', name, flags=re.I)
    return m.group(1) if len(stem) >= 8 and re.search(re.escape(stem) + r'(?:-\d{2,4}x\d{2,4}|-scaled)?\.(?:jpe?g|png|webp|avif)', body, re.I) else None


def domestic_over_six(texts: list[tuple[str, str]], home: re.Pattern[str] | None) -> dict[str, Any] | None:
    """C-198-03: Args: pàgines (sha, text) de la botiga i patró del seu país. Returns: el primer termini declarat per al propi
    país (no exprés, no de preparació) de més de 5 dies laborables (7 de naturals), o None. Si el lliurament dins del país ja el supera, el
    termini estàndard del transportista cap a Espanya (D-189-02) no és el cas pitjor de la botiga."""
    if home is None:
        return None
    for sha, txt in texts:
        for t in s11t.extract_terms(txt, home):
            if t['destination'] == 'DOMESTIC' and not t['express'] and not t['handling'] and t['days_max'] > s11t.LIMIT_DAYS:
                return {**t, 'sha256': sha}
    return None


def shop_payment(text: str, labels: str) -> re.Match | None:
    """C-189-04. Args: text i etiquetes d'icones d'una pàgina de la botiga. Returns: el primer mitjà amb protecció del comprador
    (targeta, PayPal, Apple Pay, Google Pay) a les icones, o al text amb una paraula de pagament a ≤80 caràcters i sense negació."""
    m = CARD.search(labels) or PROTECTED.search(labels)
    if m and m.group(0).lower() != 'cb':
        return m
    for rx in (CARD, PROTECTED):
        for m in rx.finditer(text):
            if m.group(0).lower() == 'cb' or NEGATION.search(text[max(0, m.start() - 40):m.start()]):
                continue
            if PAY_WORD.search(text[max(0, m.start() - 80):m.end() + 80]):
                return m
    return None


# C-215-43: la comanda més petita que accepta la botiga. Un terme, com a molt quatre paraules d'enllaç, i la quantitat amb la unitat
_MIN_UNITS = {'kg': r'kg|kilos?|kilogram\w*', 'EUR': r'€|eur(?:os?)?\b', 'peces': r'prendas?|piezas?|art[ií]culos?|productos?|unidades|peces?|pieces?|items?|garments?|st[üu]ck|teilen?|artikel\w*|'
              r'pi[èe]ces?|articles?|v[êe]tements?|capi|pezzi|articoli|stuks?|pe[çc]as?|artigos?|sztuk\w*'}
_MIN_WORDS = {'un': 1, 'uno': 1, 'una': 1, 'one': 1, 'a': 1, 'ein': 1, 'eine': 1, 'einem': 1, 'een': 1, 'um': 1, 'uma': 1, 'une': 1, 'dos': 2, 'two': 2, 'zwei': 2, 'deux': 2, 'due': 2, 'twee': 2, 'dois': 2,
              'tres': 3, 'three': 3, 'drei': 3, 'trois': 3, 'tre': 3, 'drie': 3, 'cinco': 5, 'five': 5, 'fünf': 5, 'cinq': 5, 'cinque': 5, 'vijf': 5, 'diez': 10, 'ten': 10, 'zehn': 10, 'dix': 10, 'dieci': 10, 'tien': 10}
_MIN_NUM = r'(?P<n{0}>\d+(?:[.,]\d{{1,2}})?|(?:' + '|'.join(sorted(_MIN_WORDS, key=len, reverse=True)) + r')\b)'
MIN_ORDER = re.compile(r"(?<!\w)(?:(?:compra|pedido|comanda|encomenda)\s+m[ií]nim[oa]|(?:importe|import|valor|cantidad|quantitat)\s+m[ií]nim[oa]?\s+de\s+(?:la\s+)?(?:compra|pedido|comanda|encomenda)|"
                       r"m[ií]nimo?\s+de\s+(?:compra|pedido|comanda|encomenda)|minimum\s+(?:order|purchase)(?:\s+(?:value|amount|quantity|size))?|mindest(?:bestell|einkaufs|auftrags|abnahme)\w*|"
                       r"(?:minimum|montant\s+minimum)\s+de\s+commande|commande\s+minim(?:um|ale)|(?:ordine|acquisto)\s+minimo|(?:quantit[àa]|importo)\s+minim[oa]\s+d[i'’]\s?(?:ordine|acquisto)|"
                       r"minim(?:ale|um)\s?bestel\w*|minimaln\w+\s+(?:warto\w+\s+)?zam[oó]wieni\w*)\s*(?:(?:es|is|est|è|é|ist|beträgt|liegt|bedraagt|wynosi|de|di|of|bei|von|para|per|at|least)\s+|[:=–-]\s*){0,4}"
                       r"(?:(?:€|EUR)\s*(?P<eur>\d+(?:[.,]\d{1,2})?)|" + _MIN_NUM.format('') + r'\s*(?P<u>' + '|'.join(_MIN_UNITS.values()) + r'))', re.I)
_MIN_PROMO = re.compile(r'gratis|gratuit\w*|\bfree\b|kostenlos\w*|versandkostenfrei\w*|cup[oó]n\w*|coupon\w*|c[oó]digo|gutschein\w*|voucher\w*|descuento\w*|descompte\w*|discount\w*|rabatt\w*|remise\w*|r[ée]duction\w*|sconto|korting\w*|darmow\w*|rabat\w*', re.I)


def min_order(text: str) -> tuple[float, str, re.Match] | None:
    """C-215-43. Args: text d'una pàgina de la botiga. Returns: (quantitat, 'kg' | 'peces' | 'EUR', coincidència) de la comanda mínima que declara, o None. Un llindar per a l'enviament
    gratis o per a un descompte a la mateixa frase no és cap mínim, ni ho és una sola peça."""
    for m in MIN_ORDER.finditer(text):
        around = re.split(r'[.!?]\s', text[max(0, m.start() - 70):m.start()])[-1] + ' | ' + re.split(r'[.!?](?:\s|$)', text[m.end():m.end() + 70])[0]
        if _MIN_PROMO.search(around):
            continue
        said = m['eur'] or m['n']
        amount = float(_MIN_WORDS.get(said.lower()) or said.replace(',', '.'))
        unit = 'EUR' if m['eur'] else next(k for k, p in _MIN_UNITS.items() if re.match(p, m['u'], re.I))
        if amount > 0 and not (unit == 'peces' and amount <= 1):
            return amount, unit, m
    return None


LONG_TOKEN = re.compile(r'\w{60,}')


class Collection:
    """Custòdia de recollida (tar): informe i pàgines adreçades per contingut, verificades en llegir-les."""

    def __init__(self, tar_path: Path) -> None:
        """Args: camí del tar dins l'arbre."""
        self.tar = tarfile.open(tar_path)
        self.names = {m.name.lstrip('./'): m for m in self.tar.getmembers() if m.isfile()}
        self.report = json.loads(self.tar.extractfile(self.names['collect_report.json']).read())
        self.bad_pages: list[str] = []

    def page(self, sha: str | None) -> bytes | None:
        """Returns: bytes de la pàgina o None; una pàgina el contingut de la qual no té el SHA del seu nom es descarta."""
        if not sha or f'pages/{sha}' not in self.names:
            return None
        raw = self.tar.extractfile(self.names[f'pages/{sha}']).read()
        if hashlib.sha256(raw).hexdigest() != sha:
            self.bad_pages.append(sha)
            return None
        return raw

    def text(self, sha: str | None) -> str:
        """Returns: text visible de la pàgina (sense scripts ni estils)."""
        raw = self.page(sha)
        if raw is None:
            return ''
        t = re.sub(r'(?is)<(script|style).*?</\1>', ' ', raw.decode('utf-8', 'replace'))
        # C-209-04: una tira de 60 o més caràcters de paraula seguits no és cap paraula (imatge en base64, hash); fora, perquè els
        # patrons que comencen amb \w* (ON_REQUEST, FASHION) hi feien una cerca quadràtica (2,5 MB: tanda s2 c19 penjada al runner).
        return re.sub(r'\s+', ' ', LONG_TOKEN.sub(' ', html.unescape(re.sub(r'(?s)<[^>]+>', ' ', t))))

    def labels(self, sha: str | None) -> str:
        """Returns: valors dels atributs alt, title i aria-label de la pàgina (icones de mitjans de pagament, lot 104)."""
        raw = self.page(sha)
        if raw is None:
            return ''
        return ' '.join(html.unescape(m.group(2)) for m in re.finditer(r'(?i)\b(alt|title|aria-label)\s*=\s*"([^"]{1,80})"', raw.decode('utf-8', 'replace')))

    def close(self) -> None:
        """Tanca el tar."""
        self.tar.close()


def _excerpt(text: str, m: re.Match, width: int = 160) -> str:
    """Returns: extracte al voltant de la coincidència (per al motiu del FAIL)."""
    return text[max(0, m.start() - width // 2): m.end() + width // 2].strip()


# C-104-01: una pàgina d'avís legal, condicions, enviament, devolució o pagament no compta si és la mateixa pàgina d'inici (redirecció a
# l'arrel) o si anuncia que no existeix (plantilla «no trobada» servida amb 200).
NOT_FOUND = re.compile(r'\b404\b|seite (?:wurde )?nicht gefunden|page (?:not found|introuvable)|pagina non trovata|p[áa]gina no encontrada|'
                       r'cette page n.existe pas|diese seite existiert nicht', re.I)


def countries_served(body: bytes | None) -> set[str] | None:
    """C-215-17. Args: resposta de `/meta.json`. Returns: països amb enviament configurat a una botiga Shopify, o None si no ho diu. La llista peca
    per excés (també hi surten mercats sense activar): que hi falti Espanya ho decideix, que hi sigui no n'hi ha prou (`sells_to_spain`)."""
    try:
        data = json.loads(body or b'')
    except ValueError:
        return None
    listed = data.get('ships_to_countries') if isinstance(data, dict) and data.get('myshopify_domain') else None
    return {str(c).upper() for c in listed} if isinstance(listed, list) and listed else None


def system_country(body: bytes | None) -> str | None:
    """C-215-18. Args: resposta de `/meta.json`. Returns: país (ISO-2) que el titular d'una botiga Shopify ha declarat al seu sistema, o None."""
    try:
        data = json.loads(body or b'')
    except ValueError:
        return None
    said = str(data.get('country') or '').upper() if isinstance(data, dict) and data.get('myshopify_domain') else ''
    return said if re.fullmatch('[A-Z]{2}', said) else None


def sells_to_spain(home: bytes | None) -> bool:
    """C-215-17. Args: HTML de l'inici. Returns: si el selector de país de la botiga (només països on ven) ofereix Espanya."""
    text = (home or b'').decode('utf-8', 'replace')
    return bool(re.search(r'name=["\'](?:country_code|locale_code)["\']', text) and re.search(r'\b(?:data-value|value|data-country(?:-code)?)=["\']ES["\']', text))


def _page_is_real(col: Collection, kind: str, sha: str, pages: dict[str, str]) -> bool:
    """Returns: False si la pàgina d'un tipus de política és la pàgina d'inici o una plantilla «no trobada»."""
    if kind == 'home':
        return True
    if sha == pages.get('home'):
        return False
    return not NOT_FOUND.search(col.text(sha)[:3000])


# TD-9 (§3.7.7): «Manca un punt concret → HOLD amb el camp exacte que falta + via de resolució»; NO_ACREDITAT no equival a FAIL.
# Per això una botiga sense cobertura queda HOLD (cap FAIL inventat) i porta la via de resolució de la seva causa (P-102-01).
RESOLUTION = {'DOMAIN_NOT_RESOLVING': 'descoberta d’un domini actual de la botiga (OSM/registre) i nova passada; sense domini, continua HOLD',
              'HTTPS_PORT_UNREACHABLE': 'nova passada en un altre torn; si persisteix, continua HOLD',
              'TLS_CERTIFICATE_INVALID': 'nova passada quan el certificat sigui vàlid (la verificació no es desactiva mai)',
              'TLS_HANDSHAKE_FAILED': 'nova passada en un altre torn; la verificació TLS no es relaxa',
              'ACCESS_REFUSED': 'cap: el refús del lloc es respecta; només per un canal autoritzat pel comerç',
              'UNREADABLE_OTHER': 'nova passada amb diagnòstic en un altre torn'}
for _c in ('ROBOTS_HTTP_301', 'ROBOTS_HTTP_405', 'ROBOTS_HTTP_500', 'ROBOTS_HTTP_503', 'ROBOTS_HTTP_530'):
    RESOLUTION[_c] = 'nova passada en un altre torn (robots.txt ha de respondre 200 o 404)'


def _cause(d: dict[str, Any]) -> tuple[str, str]:
    """Causa d'un diagnòstic de connexió (lot 102). Returns: (codi, detall)."""
    if d.get('dns_error'):
        return 'DOMAIN_NOT_RESOLVING', d['dns_error'].get('reason', '')
    if d.get('tcp443_error'):
        return 'HTTPS_PORT_UNREACHABLE', d['tcp443_error'].get('reason', '')
    t = d.get('tls_error') or {}
    if t.get('type') == 'SSLCertVerificationError':
        return 'TLS_CERTIFICATE_INVALID', t.get('reason', '')
    if t:
        return 'TLS_HANDSHAKE_FAILED', t.get('reason', '')
    h = (d.get('robots_https') or {}).get('http')
    return (f'ROBOTS_HTTP_{h}', '') if h else ('UNREADABLE_OTHER', str((d.get('robots_https_error') or {}).get('reason', '')))


def coverage(r: dict[str, Any]) -> dict[str, Any]:
    """Cobertura d'una botiga. Returns: COVERED si hi ha captura després de llegir robots; COVERAGE_GAP amb la causa i els intents
    si robots continua il·legible després de la represa amb diagnòstic (B-074-03); RETRY_PENDING si només hi ha la passada sense
    diagnòstic (lot 074)."""
    if r.get('robots') in ('ROBOTS_RULE', 'ROBOTS_ABSENT'):
        out = {'status': 'COVERED', 'host_used': r.get('host_used') or r['host']}
        if r.get('alias_of'):
            out['alias_of'] = r['alias_of']
        return out
    att = r.get('attempts') or []
    if not att and r.get('parked'):  # el lloc ha refusat (401/403/429): es respecta i no es torna a intentar
        return {'status': 'COVERAGE_GAP', 'cause': 'ACCESS_REFUSED_' + str(r['parked']), 'resolution': RESOLUTION['ACCESS_REFUSED'], 'attempts': 1, 'retried': False}
    if not att:
        return {'status': 'RETRY_PENDING', 'cause': r.get('robots') or 'NOT_CAPTURED'}
    last = att[-1]
    code, detail = _cause(last['primary'])
    out = {'status': 'COVERAGE_GAP', 'cause': code, 'resolution': RESOLUTION.get(code, RESOLUTION['UNREADABLE_OTHER']), 'detail': detail[:200], 'attempts': len(att),
           'attempts_at_utc': [a['primary'].get('at') for a in att],
           'same_cause_all_attempts': all(_cause(a['primary'])[0] == code for a in att),
           'http_probe': (last['primary'].get('robots_http') or {}).get('http')}
    if last.get('alias'):
        out['alias_checked'] = last['alias'].get('host')
        out['alias_cause'] = _cause(last['alias'])[0]
    return out


def infer_country(imp: str) -> str | None:
    """C-187-01: país d'una botiga amb TLD genèric a partir del seu avís legal. Args: text de l'avís legal. Returns: el país UE-27
    si és l'únic per al qual l'avís té alhora forma jurídica o identificador oficial, codi postal i nom del país o d'una ciutat
    (els mateixos patrons de S01/S02); None si cap o més d'un país hi casa (ambigu ⇒ continua UNKNOWN, mai PASS)."""
    lb = legal_block(imp)  # C-190-01: 1) forma, adreça i país dins d'un mateix bloc
    if lb:
        return lb[0]
    hits = [k for k in sorted(LEGAL) if address_block(imp, k, known=False)]  # 2) adreça amb el país al costat (empresari individual)
    if len(hits) == 1:
        return hits[0]
    stripped = _strip_selectors(imp)  # 3) forma i adreça juntes, i el nom del país en un sol país a tota la pàgina
    hits = [k for k in sorted(LEGAL) if legal_block(stripped, k) and re.search(COUNTRYWORD[k], stripped)]
    if len(hits) == 1:
        return hits[0]
    hits = [k for k in sorted(LEGAL) if _unique_id_block(stripped, k)]  # 4) identificador d'un sol país amb el seu codi postal
    if len(hits) == 1:
        return hits[0]
    return 'ES' if not hits and _es_owner_block(stripped) else None  # 5) C-215-39: NIF espanyol vàlid al costat d'una adreça completa


def _es_owner_block(text: str, window: int = 300) -> re.Match | None:
    """C-215-39. Args: text sense selectors. Returns: el NIF amb la seva etiqueta i el caràcter de control oficial correcte (un format que només té
    Espanya) si a ≤`window` caràcters hi ha una adreça postal espanyola completa i cap país de fora de la UE; None si no."""
    for m in ES_NIF.finditer(text):
        win = text[max(0, m.start() - window):m.end() + window]
        if es_nif_ok(re.sub(r'\W', '', m[1]).upper()) and ES_STREET.search(win) and not NON_EU.search(win):
            return m
    return None


def _unique_id_block(text: str, country: str, window: int = 200) -> re.Match | None:
    """C-190-01. Args: text sense selectors i país. Returns: un identificador oficial exclusiu del país (`UNIQUE_ID`) amb un codi
    postal del país a ≤`window` caràcters i cap país de fora de la UE; None si no n'hi ha."""
    for m in re.finditer(UNIQUE_ID[country], text):
        win = text[max(0, m.start() - window):m.end() + window]
        if not NON_EU.search(win) and _addr_near(win, country, need_word=False):
            return m
    return None


def dossier(col: Collection, r: dict[str, Any], country: str, carriers: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Construeix l'expedient d'una botiga. Args: custòdia, resultat de recollida, país i transportistes de D-189-02 (`s11_transportista.load`).
    Returns: expedient amb 12 criteris i decisió."""
    host = r['host']
    reqs = {q.get('sha256'): q for q in r.get('requests', []) if q.get('sha256')}
    raw_pages = r.get('pages') or {}
    pg = {k: v for k, v in raw_pages.items() if _page_is_real(col, k, v, raw_pages)}
    pages_rejected = sorted(set(raw_pages) - set(pg))  # C-104-01
    examined = sorted(s for s in reqs if col.page(s) is not None)

    def ev(sha: str, status: str, reason: str) -> dict[str, Any]:
        """Veredicte PASS/FAIL sostingut per una pàgina; si la pàgina no hi és o el seu hash no casa, UNKNOWN (C-101-02)."""
        if col.page(sha) is None:
            return {'status': 'UNKNOWN', 'reason': 'EVIDENCE_UNVERIFIABLE', 'examined_sha256': []}
        q = reqs.get(sha, {})
        return {'status': status, 'evidence_url': q.get('final_url') or q.get('url'), 'evidence_sha256': sha, 'observed_at_utc': q.get('at'), 'reason': reason}

    def unk(reason: str, pages: list[str] | None = None) -> dict[str, Any]:
        """Veredicte UNKNOWN amb les pàgines examinades (o NOT_CAPTURED si no n'hi ha cap)."""
        p = [s for s in (pages if pages is not None else examined) if s]
        return {'status': 'UNKNOWN', 'reason': reason if p else 'NOT_CAPTURED', 'examined_sha256': p}

    checks: dict[str, Any] = {}
    # C-109-04: una pàgina on els Product JSON-LD són elements d'un ItemList (llistat; p. ex. okkasiounsbuttik.lu/de/shop/article//,
    # 6 productes amb URL #item-N) o diversos Product independents no és la URL pròpia d'una peça. Les variants d'un ProductGroup
    # (hasVariant, p. ex. Shopify) sí ho són.
    # C-211-42: una fitxa recollida per una versió anterior, que no hi va trobar cap dada, es torna a llegir de la pàgina custodiada
    # i C-211-56: també la que hi va trobar un producte sense preu
    saved = [p if (p.get('jsonld_products') or p.get('html_card')) and p.get('price') or col.page(p.get('sha256')) is None
             else {**p, **frc.product_info(p['url'], p['sha256'], col.page(p['sha256']))} for p in r.get('products', [])]
    prods = [p for p in saved if (p.get('jsonld_products') or p.get('html_card')) and not GIFT.search(f"{p.get('url', '')} {p.get('name') or ''}")
             and not (p['jsonld_products'] > 1 and _is_listing(col.page(p.get('sha256'))))]
    prod = next((p for p in prods if 'InStock' in str(p.get('availability'))), prods[0] if prods else None)
    imp = col.text(pg.get('impressum'))
    inferred = infer_country(imp) if imp and country not in LEGAL else None
    inferred_src, inferred_rule = pg.get('impressum'), 'C-187-01'
    if inferred:  # C-187-01: país sense establir (TLD genèric) però l'avís legal el declara sense ambigüitat
        country = inferred
    system = system_country(col.page(pg['destins'])) if pg.get('destins') else None
    if system and country not in LEGAL:  # C-215-18: el sistema de la botiga diu el país; l'adreça ha de sortir igualment a l'avís legal
        inferred, country, inferred_src, inferred_rule = system, system, pg['destins'], 'C-215-18'
    if imp and country not in LEGAL:  # lot 107: país sense patrons ⇒ UNKNOWN, mai PASS ni error
        checks['S01_LEGAL_ID'] = unk(f'patrons d’avís legal no definits per a {country}', [pg['impressum']])
        checks['S02_EU'] = unk(f'patrons d’adreça no definits per a {country}', [pg['impressum']])
    elif imp:
        legal = legal_block(imp, country)  # C-190-01 (el país inferit ja ha passat la comprovació de país d'infer_country)
        addr = address_block(imp, country, known=not inferred or inferred_rule == 'C-215-18') or legal  # el bloc legal ja porta una adreça del país
        checks['S01_LEGAL_ID'] = ev(pg['impressum'], 'PASS', 'avís legal amb forma jurídica/identificador i adreça') if legal and addr else unk('avís legal sense identificador o adreça reconeguda', [pg['impressum']])
        checks['S02_EU'] = ev(pg['impressum'], 'PASS', f'adreça a {country} a l’avís legal') if addr else unk('adreça no reconeguda', [pg['impressum']])
    if (checks.get('S01_LEGAL_ID') or {}).get('status') != 'PASS':
        # C-189-04 (repesca): bloc d'identitat legal a les condicions o al peu de l'inici
        for kind in ('agb', 'home', 'privacy'):
            sha = pg.get(kind)
            lb = legal_block(col.text(sha), country if country in LEGAL else None) if sha else None
            if lb and kind == 'privacy' and not CONTROLLER.search(col.text(sha)[max(0, lb[1].start() - 300):lb[1].end()]):
                lb = None  # C-211-45: només el responsable del tractament és el titular; els encarregats que també hi surten no ho són
            if lb:
                if country not in LEGAL:
                    inferred, country, inferred_src, inferred_rule = lb[0], lb[0], sha, 'C-189-04'
                where = {'agb': 'a les condicions generals', 'home': 'al peu de l’inici', 'privacy': 'a la política de privadesa (responsable del tractament, C-211-45)'}[kind]
                checks['S01_LEGAL_ID'] = ev(sha, 'PASS', f'C-189-04: forma jurídica/identificador i adreça {where}: «{_excerpt(col.text(sha), lb[1])}»')
                checks['S02_EU'] = ev(sha, 'PASS', f'C-189-04: adreça a {country} {where}')
                break
    if system and system not in LEGAL:  # C-215-18: els 27 països de la UE tenen patrons, qualsevol altre n'és fora
        if (checks.get('S02_EU') or {}).get('status') == 'PASS':
            checks['S02_EU'] = {**unk(f'C-215-18: l’avís legal dona una adreça a {country} però el sistema de la botiga declara {system}: contradicció a revisar',
                                      [checks['S02_EU']['evidence_sha256'], pg['destins']]), 'rule': 'C-215-18'}
        else:
            country = system
            checks['S02_EU'] = {**ev(pg['destins'], 'FAIL', f'C-215-18: el sistema de la botiga declara que és a {system}, fora de la UE'), 'rule': 'C-215-18'}
    if prod:
        ptxt, paytxt = col.text(prod['sha256']), col.text(pg.get('zahlung'))
        checks['S03_SECOND_HAND'] = ev(prod['sha256'], 'PASS', 'fitxa amb senyal de segona mà') if ('Used' in str(prod.get('condition')) or second_hand_fashion_term(ptxt) or vintage_worn(ptxt)) else unk('fitxa sense senyal de segona mà', [prod['sha256']])
        if checks['S03_SECOND_HAND']['status'] != 'PASS':  # «second hand works» (drets d'autor) no és una botiga de segona mà
            # C-189-04 (repesca): la botiga declara que ven segona mà (inici, condicions o preguntes freqüents), amb terme inequívoc
            for kind in ('home', 'agb', 'faq', 'about'):  # C-211-25: també «Sobre nosotros»
                t3 = col.text(pg.get(kind)) if pg.get(kind) else ''
                m3 = declares_second_hand(t3)
                if m3:
                    checks['S03_SECOND_HAND'] = ev(pg[kind], 'PASS', f'C-189-04: la botiga declara segona mà: «{_excerpt(t3, m3)}»')
                    break
        if checks['S03_SECOND_HAND']['status'] == 'PASS':
            # C-194-05: la segona mà ha de ser de roba, calçat o complements de moda (inici, fitxes i noms de les fitxes)
            pool = ' '.join([col.text(pg.get('home')) if pg.get('home') else '', ptxt]
                            + [f"{p.get('name') or ''} {p.get('url') or ''}" for p in r.get('products', [])])
            if not fashion_signal(re.sub(r'[-_/]', ' ', pool)):
                checks['S03_SECOND_HAND'] = unk('C-194-05: segona mà sense cap senyal de roba, calçat o complements de moda a l’inici '
                                                'ni a les fitxes (§3.3.20 S03, abast D-111-05)', [s for s in (pg.get('home'), prod['sha256']) if s])
        if not any(p in host for p in EXCLUDED_PLATFORMS) and prod.get('cart_signals'):
            checks['S04_OWN_WEBSITE'] = ev(prod['sha256'], 'PASS', 'fitxa i enllaç de compra al domini propi')
        for kind in ('agb', 'about'):  # C-215-36: P02 exclou els mercats entre particulars
            tm = col.text(pg.get(kind)) if pg.get(kind) else ''
            if mm := own_marketplace(tm, host):
                checks['S04_OWN_WEBSITE'] = ev(pg[kind], 'FAIL', f'C-215-36: el lloc es declara mercat de tercers (P02): «{_excerpt(tm, mm)}»')
                break
        checks['S05_INDIVIDUAL_PRODUCT_URL'] = ev(prod['sha256'], 'PASS', f"C-211-14: fitxa de producte a URL pròpia ({prod['html_card']})" if prod.get('html_card') else 'JSON-LD Product a URL pròpia')
        og = None if prod.get('image') else og_photo((col.page(prod['sha256']) or b'').decode('utf-8', 'replace'))
        checks['S07_REAL_THIRD_PARTY_PHOTO'] = (ev(prod['sha256'], 'PASS', 'D-075-01: fotos de l’article a la fitxa pròpia') if prod.get('image') else
                                                ev(prod['sha256'], 'PASS', 'D-075-01 (C-198-04): foto de l’article a la fitxa pròpia (og:image, sense imatge al JSON-LD)')
                                                if og else unk('fitxa sense fotografia', [prod['sha256']]))
        described = prod.get('description_len', 0) > 0 or bool(group_description((col.page(prod['sha256']) or b'').decode('utf-8', 'replace')))
        checks['S08_TEXT_AND_ATTRIBUTES'] = (ev(prod['sha256'], 'PASS', 'D-075-01: nom, preu, moneda i descripció a la fitxa')
                                             if prod.get('price') and prod.get('currency') and described else unk('falta informació a la fitxa', [prod['sha256']]))
        has_cart = any(CART.search(s) and frc.buys_this(s) for s in prod.get('cart_signals', []))
        checks['S09_ADD_TO_CART'] = ev(prod['sha256'], 'PASS', 'enllaç/botó de compra a la fitxa (no activat)') if has_cart else unk('sense enllaç de compra reconegut', [prod['sha256']])
        # Lot 104: també les icones de pagament de la fitxa o de la pàgina de pagament (alt/title/aria-label «Visa», «Mastercard»…).
        # D-111-02 (N-09): targeta, PayPal o un moneder amb targeta; la compra immediata és l'enllaç de compra de la fitxa (has_cart):
        # una fitxa de «reserva» o «consulta» sense enllaç de compra no dona PASS.
        pay_src, method, pay_where = None, None, ''
        # C-189-04 (repesca): també l'article de pagament de les condicions, les preguntes freqüents i les icones del peu de l'inici
        for sha, txt in ((prod['sha256'], ptxt + ' ' + col.labels(prod['sha256'])), (pg.get('zahlung'), paytxt + ' ' + col.labels(pg.get('zahlung')))):
            m = CARD.search(txt) or PROTECTED.search(txt)
            if sha and m:
                pay_src, method = sha, m.group(0)
                break
        for kind in ('agb', 'faq', 'home'):
            if pay_src or not pg.get(kind):
                continue
            m = shop_payment(col.text(pg[kind]), col.labels(pg[kind]))
            if m:
                pay_src, method = pg[kind], m.group(0)
                pay_where = f" a {({'agb': 'les condicions', 'faq': 'les preguntes freqüents', 'home': 'l’inici'})[kind]} (C-189-04)"
        checks['S10_CARD_CHECKOUT'] = (ev(pay_src, 'PASS', f'D-111-02: pagament amb protecció del comprador («{method}»{pay_where}) i compra immediata amb l’enllaç de compra de la fitxa')
                                       if has_cart and pay_src
                                       else unk('pagament amb protecció del comprador no indicat a la fitxa ni a la pàgina de pagament' if has_cart
                                                else 'sense enllaç de compra immediata a la fitxa', [prod['sha256'], pg.get('zahlung')]))
        # C-215-43: RLF compra una sola peça per a cada client; una botiga que demana més d'una peça, o un pes, no li'n pot vendre cap
        for sha in dict.fromkeys(x for x in (*(pg.get(k) for k in ('faq', 'agb', 'versand', 'zahlung', 'home')), prod['sha256']) if x):
            txt = col.text(sha)
            least = min_order(txt)
            if least is None or checks['S10_CARD_CHECKOUT']['status'] != 'PASS':
                continue
            amount, unit, m = least
            said, price = f'C-215-43: comanda mínima de {amount:g} {unit}: «{_excerpt(txt, m)}»', re.sub(r'[^\d.]', '', str(prod.get('price') or '').replace(',', '.'))
            if unit != 'EUR':
                checks['S10_CARD_CHECKOUT'] = ev(sha, 'FAIL', said)
            elif price and float(price) >= amount:
                checks['S10_CARD_CHECKOUT']['reason'] += f'; {said}, que la peça de prova ja compleix'
            else:
                checks['S10_CARD_CHECKOUT'] = unk(said, [sha])
            break
    # D-111-03 (N-09): n'hi ha prou que la botiga tingui estoc actiu. Compta qualsevol fitxa o llistat de la botiga amb una peça
    # InStock (no un val regal); la disponibilitat de cada peça concreta es comprova abans de comprar-la (B07-04).
    stock = next((p for p in r.get('products', []) if 'InStock' in str(p.get('availability')) and p.get('sha256')
                  and not GIFT.search(f"{p.get('url', '')} {p.get('name') or ''}") and col.page(p['sha256']) is not None), None)
    if stock:
        checks['S06_STOCK'] = ev(stock['sha256'], 'PASS', 'D-111-03: estoc actiu a nivell de botiga (peça amb JSON-LD InStock)')
    elif r.get('products'):
        checks['S06_STOCK'] = unk('cap peça amb estoc actiu observada a la botiga', [p.get('sha256') for p in r['products']])
    ver = SELECTOR_COUNTRIES.sub(' ', SELECTOR_SYMBOL.sub(' ', SELECTOR.sub(' ', col.text(pg.get('versand')))))  # C-075-02 / C-107-01: el selector de països/moneda no és política d'enviament
    agb_text = col.text(pg.get('agb'))
    # C-189-02: sense pàgina d'enviament, l'article de lliurament de les condicions; sense pàgina de desistiment, el seu article
    ver_sha, ver_from = pg.get('versand'), 'política d’enviament'
    if not ver and pg.get('agb'):
        sec = terms_section(agb_text, 'versand')
        if sec:
            ver, ver_sha, ver_from = SELECTOR_COUNTRIES.sub(' ', SELECTOR_SYMBOL.sub(' ', SELECTOR.sub(' ', sec))), pg['agb'], 'article de lliurament de les condicions (C-189-02)'
    # C-211-32: la botiga pot dir en qualsevol pàgina de condicions que només entrega en dies laborables
    wd_only = any(s11t.WORKING_DAYS_ONLY.search(col.text(pg[k])) for k in ('versand', 'agb', 'faq', 'home', 'about') if pg.get(k) and col.page(pg[k]) is not None)
    has_withdrawal = bool(pg.get('widerruf')) or bool(pg.get('agb') and terms_section(agb_text, 'widerruf'))
    terms = bool(pg.get('agb')) or visible_conditions(col, pg)  # C-215-35
    if terms and has_withdrawal and ver:
        area = DELIVERY_AREA.search(ver)
        dom = DOMESTIC.search(ver) or DOMESTIC_EU.search(ver) or area
        es = ships_to_spain(ver)
        served = countries_served(col.page(pg['destins'])) if pg.get('destins') else None
        spanish = country == 'ES'  # C-189-05: una botiga establerta a Espanya hi envia amb el seu enviament domèstic
        if spanish:
            dom, es = None, es or s11t.DELIVERY.search(ver)
        # C-199-02: un enllaç («europa.eu/youreurope/garantier» de l'avís de garantia legal) no és un destí d'enviament
        plain = WEB_ADDRESS.sub(' ', ver)
        if dom and not NO_ABROAD.search(plain) and (FOREIGN.search(plain) or (not area and not DOMESTIC.search(plain) and ABROAD.search(plain))):
            checks['S11_TERMS_LOGISTICS'] = unk('enviament declarat limitat però també s’esmenta un destí estranger: contradicció a revisar', [ver_sha])
        elif dom:
            checks['S11_TERMS_LOGISTICS'] = ev(ver_sha, 'FAIL', f'àrea de lliurament declarada que no inclou Espanya: «{_excerpt(ver, dom)}»')
        elif es and not spanish and served is not None and 'ES' not in served:
            checks['S11_TERMS_LOGISTICS'] = {**unk('la política diu que envia a Espanya però el sistema de la botiga no l’inclou (C-215-17): contradicció a revisar', [ver_sha, pg['destins']]),
                                             'rule': 'C-215-17'}
        elif not es and served is not None and 'ES' not in served:
            pass  # ho decideix el sistema de la botiga, més avall
        elif not es and served is not None and not sells_to_spain(col.page(pg['home']) if pg.get('home') else None):
            checks['S11_TERMS_LOGISTICS'] = {**unk('C-215-17: la botiga té enviament a Espanya configurat però no consta que hi vengui (selector de país de l’inici)', [ver_sha, pg['destins']]),
                                             'missing_field': 'S11.espanya_pais_de_venda'}
        elif es or served is not None:
            # N-10 (D-111-01): a més del destí, el termini d'entrega a Espanya declarat ha de ser ≤5 dies laborables (cas pitjor, D-211-03)
            home = re.compile(COUNTRYWORD[country], re.I) if country in COUNTRYWORD else None
            term = s11t.evaluate(ver, home, domestic_is_spain=spanish, working_only=wd_only)
            where = (f'botiga establerta a Espanya, enviament domèstic (C-189-05): «{_excerpt(ver, es)}»' if spanish and es
                     else 'la botiga ven a Espanya (selector de país) i hi té enviament configurat (C-215-17)' if not es
                     else f'enviament a Espanya o a tota la UE: «{_excerpt(ver, es)}»')
            best = next((x for x in term['terms'] if x['destination'] == term['destination_level'] and not x['handling']), None)
            ship_src = [ver_sha] if es else [ver_sha, pg['destins']]
            if term['status'] in ('PASS', 'FAIL'):
                c = ev(ver_sha, term['status'], f"{term['reason']}; {where}")
                if c['status'] == term['status']:
                    c.update({'term_days_max': term['days_max'], 'express_required': term['express_required'],
                              'term_excerpt': best['excerpt'] if best else None, 'rule': s11t.RULE})
                checks['S11_TERMS_LOGISTICS'] = c
            else:
                checks['S11_TERMS_LOGISTICS'] = {**unk(f"{where}; {term['reason']}", ship_src), 'missing_field': term['missing_field'],
                                                 'rule': s11t.RULE, 'handling_days': term['handling_days']}
        else:
            checks['S11_TERMS_LOGISTICS'] = unk(f'enviament a Espanya no confirmat a la {ver_from}', [ver_sha, pg.get('agb')])
    s11 = checks.get('S11_TERMS_LOGISTICS')
    spain_ok = bool(s11 and s11['status'] == 'UNKNOWN' and s11.get('missing_field') == 'S11.termini_entrega_espanya')
    if terms and has_withdrawal and (s11 is None or spain_ok or (s11['status'] == 'UNKNOWN' and 'rule' not in s11 and 'contradicció' not in s11['reason'])):
        # C-189-03: sense declaració a la política, les preguntes freqüents, l'inici i les fitxes de la mateixa botiga (en aquest ordre);
        # C-211-63: amb el destí confirmat i sense termini, també les condicions («w Europie 3–10 dni roboczych»), abans del transportista
        others = [pg.get('faq'), pg.get('home')] + ([pg.get('agb')] if country == 'ES' or spain_ok else []) + [p.get('sha256') for p in r.get('products', [])]
        for sha in [x for x in dict.fromkeys(others) if x and col.page(x) is not None]:
            txt = SELECTOR_COUNTRIES.sub(' ', SELECTOR_SYMBOL.sub(' ', SELECTOR.sub(' ', col.text(sha))))
            m = ships_near(txt)
            home = re.compile(COUNTRYWORD[country], re.I) if country in COUNTRYWORD else None
            es_shop = country == 'ES'  # C-211-21: el termini d'una botiga d'Espanya pot ser només a l'inici o a les preguntes («Envíos 48/72h»)
            if not m and (spain_ok or es_shop):
                # C-194-04: Espanya ja confirmada a les condicions sense termini: el termini d'una taula d'una altra pàgina
                # (p. ex. «EUROPE ZONE 1 … 2 à 3 jours» amb Espagne a la definició de la zona 1) també compta
                term = s11t.evaluate(txt, home, domestic_is_spain=es_shop, working_only=wd_only)
                if term['status'] in ('PASS', 'FAIL') and term['destination_level'] in ('SPAIN', 'EU'):
                    best = next((x for x in term['terms'] if x['destination'] == term['destination_level'] and not x['handling']), None)
                    c = ev(sha, term['status'], f"{term['reason']}; termini en una altra pàgina de la botiga (C-194-04): «{best['excerpt'] if best else ''}»" + (f"; {s11['reason']}" if s11 else ''))
                    if c['status'] == term['status']:
                        c.update({'term_days_max': term['days_max'], 'express_required': term['express_required'], 'rule': s11t.RULE})
                        checks['S11_TERMS_LOGISTICS'] = c
                        break
                continue
            if not m:
                continue
            win = txt[max(0, m.start() - 600):m.end() + 600]
            term = s11t.evaluate(win, home, domestic_is_spain=es_shop, working_only=wd_only)
            where = f"enviament a Espanya o a tota la UE en una altra pàgina de la botiga (C-189-03): «{_excerpt(txt, m)}»"
            if term['status'] in ('PASS', 'FAIL'):
                c = ev(sha, term['status'], f"{term['reason']}; {where}")
                if c['status'] == term['status']:
                    c.update({'term_days_max': term['days_max'], 'express_required': term['express_required'], 'rule': s11t.RULE})
            else:
                c = {**unk(f"{where}; {term['reason']}", [sha]), 'missing_field': term['missing_field'], 'rule': s11t.RULE,
                     'handling_days': term['handling_days']}
            checks['S11_TERMS_LOGISTICS'] = c
            break
    s11 = checks.get('S11_TERMS_LOGISTICS')
    if (carriers and s11 and s11['status'] == 'UNKNOWN' and s11.get('missing_field') == 'S11.termini_entrega_espanya'
            and checks.get('S02_EU', {}).get('status') == 'PASS'):
        # D-189-02 (titular, 2026-12-14): Espanya confirmada sense termini declarat ⇒ termini públic del transportista declarat
        texts = [(pg[k], SELECTOR_COUNTRIES.sub(' ', SELECTOR_SYMBOL.sub(' ', SELECTOR.sub(' ', col.text(pg[k])))))
                 for k in ('versand', 'agb', 'faq', 'home', 'zahlung', 'privacy') if pg.get(k) and col.page(pg[k]) is not None]
        home = re.compile(COUNTRYWORD[country], re.I) if country in COUNTRYWORD else None
        slow = domestic_over_six(texts + [(p['sha256'], col.text(p['sha256'])) for p in r.get('products', [])
                                          if p.get('sha256') and col.page(p['sha256']) is not None], home)
        dd = None if slow else s11c.deduce(carriers, texts, country, s11.get('handling_days') or 0)
        if slow:
            checks['S11_TERMS_LOGISTICS'] = {**s11, 'reason': f"{s11['reason']}; C-198-03: la botiga declara per al seu país fins a "
                                             f"{slow['days_max']} dies naturals («{slow['excerpt']}»), més de {s11t.LIMIT_TEXT}: no s'aplica D-189-02",
                                             'domestic_term_sha256': slow['sha256']}
        if dd and dd['status'] == 'PASS':
            c = ev(dd['evidence_sha256'], 'PASS', f"{dd['reason']}; {s11['reason']}")
            if c['status'] == 'PASS':
                c.update({k: v for k, v in dd.items() if k not in ('status', 'reason', 'evidence_sha256')})
                c['spain_evidence_sha256'] = s11.get('examined_sha256')
            checks['S11_TERMS_LOGISTICS'] = c
        elif dd:
            checks['S11_TERMS_LOGISTICS'] = {**s11, 'reason': f"{s11['reason']}; {dd['reason']}", 'carrier_deduction': dd}
    s11 = checks.get('S11_TERMS_LOGISTICS')
    if country != 'ES' and pg.get('agb') and (s11 is None or (s11['status'] == 'UNKNOWN' and 'contradicció' not in s11['reason']
                                                               and s11.get('missing_field') != 'S11.termini_entrega_espanya')):
        for k in ('versand', 'agb', 'faq'):  # C-196-04: fora del país només a petició o amb pressupost previ
            if not pg.get(k) or col.page(pg[k]) is None:
                continue
            tq = SELECTOR_COUNTRIES.sub(' ', SELECTOR_SYMBOL.sub(' ', SELECTOR.sub(' ', col.text(pg[k]))))
            mq = ON_REQUEST.search(tq)
            if mq and not ships_to_spain(tq):
                checks['S11_TERMS_LOGISTICS'] = ev(pg[k], 'FAIL', f'C-196-04: l’enviament fora del país només es fa a petició o amb pressupost previ, sense compra immediata cap a Espanya: «{_excerpt(tq, mq)}»')
                break
    if 'S11_TERMS_LOGISTICS' not in checks and pg.get('agb'):  # C-191-01: sense secció d'enviament, «només dins del país» a les condicions
        at = col.text(pg['agb']) or ''
        dm = DOMESTIC.search(at) or DOMESTIC_EU.search(at)
        if dm and country != 'ES' and not FOREIGN.search(at) and not ABROAD.search(at):
            checks['S11_TERMS_LOGISTICS'] = ev(pg['agb'], 'FAIL', f'C-191-01: les condicions limiten el lliurament al país de la botiga: «{_excerpt(at, dm)}»')
    if country != 'ES':
        for k in ('versand', 'agb'):  # C-211-44: preval sobre el termini d'una fitxa o d'un transportista
            tc = SELECTOR_COUNTRIES.sub(' ', SELECTOR_SYMBOL.sub(' ', SELECTOR.sub(' ', col.text(pg.get(k)) or '')))
            if mc := closed_list_without_spain(tc):
                checks['S11_TERMS_LOGISTICS'] = ev(pg[k], 'FAIL', f'C-211-44: la política d’enviament té una llista tancada de països sense Espanya: «{_excerpt(tc, mc)}»')
                break
    s11, served = checks.get('S11_TERMS_LOGISTICS'), countries_served(col.page(pg['destins'])) if pg.get('destins') else None
    if country != 'ES' and served is not None and 'ES' not in served and (s11 is None or (s11['status'] == 'UNKNOWN' and 'contradicció' not in s11['reason'])):
        checks['S11_TERMS_LOGISTICS'] = {**ev(pg['destins'], 'FAIL', f'C-215-17: el sistema de la botiga envia a {len(served)} països i Espanya no hi és'), 'rule': 'C-215-17'}
    if not pg.get('agb') and pg.get('impressum') and SITE_USE.search(col.text(pg['impressum'])):
        pg = {**pg, 'agb': pg['impressum']}  # C-211-57: l'avís legal que conté les condicions d'ús del web és el text que regula l'accés
    agb = col.text(pg.get('agb'))
    if r.get('robots') in ('ROBOTS_RULE', 'ROBOTS_ABSENT') and agb and prod is not None:
        hit = PROHIBIT.search(DATA_FILE.sub(' ', agb))
        checks['S12_PUBLIC_MONITORING_ALLOWED'] = (unk('condicions amb restricció possible: «' + hit.group(0) + '» (a la segona passada d’auditoria interna de l’agent, D-111-11)', [pg['agb']]) if hit
                                                   else ev(pg['agb'], 'PASS', f"robots {r.get('robots')} permet la fitxa; condicions sense prohibició d’accés automatitzat"))
    else:
        checks['S12_PUBLIC_MONITORING_ALLOWED'] = unk(f"robots {r.get('robots')}; condicions no capturades o sense fitxa", [r.get('robots_sha256'), pg.get('agb')])
    for k in CHECKS:  # «12 evidències per botiga»: cap criteri sense rastre
        if k not in checks:
            checks[k] = unk('NOT_OBSERVED')
        c = checks[k]
        if c['status'] in ('PASS', 'FAIL') and (not c.get('observed_at_utc') or not c.get('evidence_sha256')):
            checks[k] = unk('EVIDENCE_INCOMPLETE')
    shop_type = shop_type_of(host, checks)
    brands = sorted({b for p in r.get('products', []) for b in p.get('brand_mentions', [])})
    d = {'is_test_fixture': False, 'shop_type': shop_type, 'domain': host, 'country_iso2': country, 'brands_observed': brands,
         'fred_perry_present_now': True if 'fred perry' in brands else None, 'checks': {k: v for k, v in checks.items()}, 'dedup_status': 'PENDING',
         'reviews': [], 'ships_to_spain': True if checks['S11_TERMS_LOGISTICS']['status'] == 'PASS' else (False if checks['S11_TERMS_LOGISTICS']['status'] == 'FAIL' else None)}
    e = evaluate_supplier(d)['data']
    traced = all(c.get('evidence_sha256') or c.get('examined_sha256') or c.get('reason') in ('NOT_CAPTURED', 'EVIDENCE_UNVERIFIABLE') for c in checks.values())
    return {'host': host, 'country': country, 'country_inferred': ({'country': inferred, 'evidence_sha256': inferred_src, 'rule': inferred_rule}
                                                                if inferred else None), 'osm': r.get('osm'), 'robots': r.get('robots'), 'coverage': coverage(r), 'pages_rejected': pages_rejected, 'decision': e['decision'], 'classification': e['classification'],
            'reasons': e.get('reasons'), 'pass_checks': sum(1 for c in checks.values() if c['status'] == 'PASS'),
            'fail_checks': sorted(k for k, c in checks.items() if c['status'] == 'FAIL'),
            'unknown_checks': sorted(k for k, c in checks.items() if c['status'] == 'UNKNOWN'), 'checks': checks, 'all_12_traced': traced and len(checks) == 12, 'brands': brands,
            'fitxa_block': fitxa_block(checks)}


def shop_type_of(host: str, checks: dict[str, Any]) -> str:
    """Args: host i criteris. Returns: tipus de botiga per a l'avaluador (MARKETPLACE, INFORMAL, OWN_SHOP amb S04 PASS, o
    UNKNOWN); el fa servir `dossier` i, al lot 203, `tools/p06_validacio.py` amb les mateixes entrades."""
    if any(p in host for p in EXCLUDED_PLATFORMS):
        return 'MARKETPLACE'
    if host.endswith(('blogspot.com', 'wordpress.com')):
        return 'INFORMAL'
    return 'OWN_SHOP' if checks['S04_OWN_WEBSITE']['status'] == 'PASS' else 'UNKNOWN'


def fitxa_block(checks: dict[str, Any]) -> dict[str, Any]:
    """D-111-04 (N-09): S04, S05, S07, S08 i S09 s'avaluen junts com a bloc de fitxa. Args: criteris. Returns: estat del bloc
    (FAIL si algun és FAIL; PASS si tots són PASS sobre la mateixa fitxa; UNKNOWN altrament), criteris i fitxa que el sosté. Cada
    criteri conserva el seu estat: la decisió és idèntica a avaluar-los per separat."""
    st = {k: checks[k]['status'] for k in BLOCK}
    pages = {checks[k].get('evidence_sha256') for k in BLOCK if st[k] == 'PASS'}
    status = 'FAIL' if 'FAIL' in st.values() else 'PASS' if set(st.values()) == {'PASS'} and len(pages) == 1 else 'UNKNOWN'
    return {'status': status, 'checks': st, 'evidence_sha256': next(iter(pages)) if status == 'PASS' else None, 'rule': 'D-111-04'}


class Pool(Collection):
    """Diverses custòdies alhora (lot 104): una pàgina es busca a totes; cadascuna es continua verificant pel seu hash."""

    def __init__(self, cols: list[Collection]) -> None:  # noqa: D107 — no obre cap tar propi
        self.cols = cols
        self.bad_pages: list[str] = []

    def page(self, sha: str | None) -> bytes | None:
        """Returns: la pàgina de la primera custòdia que la tingui amb el hash correcte; None si cap."""
        for c in self.cols:
            raw = c.page(sha)
            if raw is not None:
                return raw
        self.bad_pages = sorted({b for c in self.cols for b in c.bad_pages})
        return None

    def close(self) -> None:
        """Tanca totes les custòdies."""
        for c in self.cols:
            c.close()


def merge_records(old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    """Unió de dues recollides del mateix host (lot 104). La nova mana en robots, cobertura i diagnòstic; les pàgines s'uneixen per
    tipus (la nova substitueix la mateixa pàgina); les fitxes són les noves si n'hi ha, si no les anteriors; les peticions s'acumulen
    perquè cada evidència conservi URL i hora. Una recollida nova sense captura (robots il·legible) no esborra res: dona la cobertura."""
    if old is None:
        return new
    out = dict(old)
    for k in ('robots', 'robots_sha256', 'attempts', 'host_used', 'alias_of', 'parked', 'mode', 'finished'):
        if k in new:
            out[k] = new[k]
        elif k in ('parked', 'attempts'):
            out.pop(k, None)
    if new.get('robots') not in ('ROBOTS_RULE', 'ROBOTS_ABSENT') and old.get('robots') in ('ROBOTS_RULE', 'ROBOTS_ABSENT'):
        out['robots'], out['robots_sha256'] = old['robots'], old.get('robots_sha256')  # la captura anterior continua vàlida
    out['pages'] = {**(old.get('pages') or {}), **(new.get('pages') or {})}
    out['products'] = new.get('products') or old.get('products') or []
    out['requests'] = list(old.get('requests') or []) + list(new.get('requests') or [])
    out['merged_from'] = (old.get('merged_from') or 1) + 1
    return out


LDJSON = re.compile(r'<script[^>]*ld\+json[^>]*>(.*?)</script>', re.S | re.I)


def _is_listing(raw: bytes | None) -> bool:
    """C-109-04: True si els Product del JSON-LD de la pàgina són elements d'un ItemList, o si n'hi ha més d'un fora d'un
    ProductGroup.hasVariant; pàgina il·legible o sense JSON-LD llegible ⇒ True (fail-closed: no compta com a fitxa individual)."""
    if not raw:
        return True
    found: list[str] = []

    def walk(o: Any, ctx: str) -> None:
        """Recorre el JSON-LD i anota el context de cada Product (TOP, ITEMLIST o VARIANT)."""
        if isinstance(o, list):
            for x in o:
                walk(x, ctx)
        elif isinstance(o, dict):
            t = o.get('@type')
            ts = {t} if isinstance(t, str) else set(t) if isinstance(t, list) else set()
            if 'Product' in ts:
                found.append(ctx)
            for k, v in o.items():
                if isinstance(v, (dict, list)):
                    walk(v, 'ITEMLIST' if 'ItemList' in ts or ctx == 'ITEMLIST' else 'VARIANT' if ('ProductGroup' in ts and k == 'hasVariant') or ctx == 'VARIANT' else ctx)

    ok = False
    for m in LDJSON.finditer(raw.decode('utf-8', 'replace')):
        try:
            walk(json.loads(m.group(1)), 'TOP')
            ok = True
        except ValueError:
            continue
    if not ok or not found or 'ITEMLIST' in found:
        return True
    return sum(1 for c in found if c == 'TOP') > 1


def build(root: str | Path, collection_rel: str | list[str], *, run_id: str, units: dict[str, str] | None = None, default_country: str = 'DE') -> dict[str, Any]:
    """Expedients de totes les botigues d'una o més custòdies. Args: arrel, camí relatiu del tar (o llista en ordre cronològic:
    les recollides del mateix host s'uneixen amb `merge_records`), id de la recollida, unitats per host i país per defecte.
    Returns: SUCCESS amb resum i expedients; REJECT si algun tar no existeix."""
    rels = [collection_rel] if isinstance(collection_rel, str) else list(collection_rel)
    if not rels or any(not (Path(root) / c).is_file() for c in rels):
        return make_result('REJECT', reason='COLLECTION_MISSING')
    cols = [Collection(Path(root) / rel) for rel in rels]
    pool = Pool(list(reversed(cols)))  # la més recent primer
    try:
        recs: dict[str, dict[str, Any]] = {}
        src: dict[str, list[str]] = {}
        for rel, col in zip(rels, cols):
            for r in col.report['results']:
                recs[r['host']] = merge_records(recs.get(r['host']), r)
                src.setdefault(r['host'], []).append(rel)
        out = []
        carriers = s11c.load(root)  # D-189-02
        for host, r in recs.items():
            country = ((units or {}).get(host) or f'{default_country}|').split('|')[0] or default_country
            d = dossier(pool, r, country, carriers)
            d['source_collection'] = src[host][-1]
            d['source_collections'] = src[host]
            out.append(d)
        bad = sorted({b for c in cols for b in c.bad_pages})
    finally:
        pool.close()
    dec = collections.Counter(d['decision'] for d in out)
    dist = collections.Counter(d['pass_checks'] for d in out)
    cov = collections.Counter(d['coverage']['status'] + (':' + d['coverage']['cause'] if d['coverage'].get('cause') and d['coverage']['status'] == 'COVERAGE_GAP' else '') for d in out)
    return make_result('SUCCESS', data={'run': run_id, 'rule': RULE, 'collection': collection_rel, 'hosts': len(out), 'decisions': dict(dec),
                                        'coverage': dict(sorted(cov.items())),
                                        'validated': dec.get('ELEGIBLE', 0), 'pass_checks_distribution': dict(sorted(dist.items())),
                                        'all_shops_12_traced': all(d['all_12_traced'] for d in out), 'pages_with_bad_hash': bad,
                                        'top': sorted(((d['pass_checks'], d['host'], d['decision'], d['fail_checks'], d['unknown_checks']) for d in out), reverse=True)[:10],
                                        'dossiers': out})


def diff_dossiers(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """N-09: canvis entre dues avaluacions de les mateixes custòdies. Args: dades de build() anteriors i noves. Returns: per botiga,
    els criteris que canvien d'estat (amb el motiu nou), el canvi de decisió i l'estat del bloc de fitxa; i els totals."""
    o = {d['host']: d for d in old['dossiers']}
    n = {d['host']: d for d in new['dossiers']}
    rows, by_check = [], collections.Counter()
    for host in sorted(set(o) | set(n)):
        a, b = o.get(host), n.get(host)
        if a is None or b is None:
            rows.append({'host': host, 'only_in': 'new' if a is None else 'old'})
            continue
        ch = {k: {'from': a['checks'][k]['status'], 'to': b['checks'][k]['status'], 'reason': b['checks'][k].get('reason')}
              for k in CHECKS if a['checks'][k]['status'] != b['checks'][k]['status']}
        for k, v in ch.items():
            by_check[f"{k}:{v['from']}→{v['to']}"] += 1
        rows.append({'host': host, 'decision': [a['decision'], b['decision']], 'pass_checks': [a['pass_checks'], b['pass_checks']],
                     'changed_checks': ch, 'fitxa_block': (b.get('fitxa_block') or {}).get('status')})
    changed = [r for r in rows if r.get('changed_checks') or r.get('only_in') or (r.get('decision') and r['decision'][0] != r['decision'][1])]
    return {'hosts': len(rows), 'hosts_changed': len(changed), 'by_check': dict(sorted(by_check.items())),
            'decision_changes': [r for r in rows if r.get('decision') and r['decision'][0] != r['decision'][1]],
            'only_in_one': [r for r in rows if r.get('only_in')],
            'fitxa_block': dict(collections.Counter(r.get('fitxa_block') for r in rows if 'fitxa_block' in r)), 'rows': changed}


def main(argv: list[str] | None = None) -> int:
    """CLI: `python -m tools.s01_s12_dossiers --collection REL [--collection REL2] --run-id ID --out FITXER [--units REL]`. Returns: 0 si SUCCESS."""
    ap = argparse.ArgumentParser(prog='tools.s01_s12_dossiers')
    ap.add_argument('--root', default='.')
    ap.add_argument('--collection', required=True, action='append', help='repetible, en ordre cronològic')
    ap.add_argument('--run-id', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--units', help='llista d’entrada de la recollida (JSON amb host i unit «CC|LAU»), relativa a l’arrel')
    a = ap.parse_args(argv)
    units = {h['host']: h['unit'] for h in json.loads((Path(a.root) / a.units).read_text(encoding='utf-8'))} if a.units else None
    res = build(a.root, a.collection if len(a.collection) > 1 else a.collection[0], run_id=a.run_id, units=units)
    if res['status'] == 'SUCCESS':
        Path(a.out).write_text(json.dumps(res['data'], ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    sys.stdout.write(json.dumps({k: v for k, v in (res['data'] or {}).items() if k != 'dossiers'} or res, ensure_ascii=False, indent=1) + '\n')
    return 0 if res['status'] == 'SUCCESS' else 1


if __name__ == '__main__':
    raise SystemExit(main())
