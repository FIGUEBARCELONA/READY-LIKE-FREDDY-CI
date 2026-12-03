"""Prefiltre automàtic de la descoberta v2 (N-19, contracte RLF-PREFILTER/1.0, D-111-06, §3.3.19).

Abans de la recollida completa S01–S12, comprova a la pàgina d'inici d'un candidat si hi ha senyals de botiga en línia:
fitxes de producte (schema.org Product/Offer, og:type product, preus amb moneda), carretó (enllaços o botons de cistella,
plataformes de comerç electrònic) i senyals de segona mà (termes del diccionari N-17 al text o al nom del host).

Accés: un sol GET de només lectura a `https://host/`, després de llegir robots.txt amb la regla fail-closed de
`projects/rlf_suppliers_eu27/robots.py`; un 401, 403 o 429 atura el domini sense cap evasió. El fetcher és injectable.
El veredicte no és cap decisió de proveïdor: DESCARTAT_PREFILTRE només vol dir que ara no es fa la recollida S01–S12.
"""
from __future__ import annotations

import functools
import html
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared.rlf_core.exit_contract import make_result  # noqa: E402
from projects.rlf_suppliers_eu27 import robots  # noqa: E402
from tools import second_hand_terms as sht  # noqa: E402

CONTRACT = 'RLF-PREFILTER/1.0'
VERDICTS = ('PASSA', 'PARCIAL', 'DESCARTAT_PREFILTRE', 'ACCES_NO_PERMES', 'DOMINI_ATURAT', 'HOLD_XARXA', 'HOLD_CONTINGUT')
STOP_STATUSES = (401, 403, 429)
MIN_TEXT_CHARS = 300  # per sota, la pàgina no es pot jutjar (aplicació JavaScript o pàgina buida): HOLD, mai descart
MAX_BYTES = 3 * 1024 * 1024
Fetcher = Callable[[str], tuple[int, bytes]]

PRODUCT_PATTERNS = {
    'jsonld_product': r'"@type"\s*:\s*"(?:product|offer|aggregateoffer|productgroup)"',
    'microdata_product': r'itemtype\s*=\s*["\']https?://schema\.org/(?:product|offer)["\']',
    'og_product': r'<meta[^>]+(?:property|name)\s*=\s*["\']og:type["\'][^>]+content\s*=\s*["\'](?:product|og:product)["\']',
    'meta_price': r'(?:product:price:amount|itemprop\s*=\s*["\']price["\'])',
    'price_text': r'(?:€|eur|zł|pln|kč|czk|kr\.?|sek|dkk|lei|ron|ft|huf|лв\.?|bgn)\s?\d{1,5}(?:[.,]\d{2})?\b|\b\d{1,5}[.,]\d{2}\s?(?:€|eur|zł|pln|kč|czk|kr\.?|sek|dkk|lei|ron|ft|huf|лв\.?|bgn)',
    'product_url': r'href\s*=\s*["\'][^"\']*/(?:products?|produkt[ey]?|produits?|prodotti|productos|producten|produkty|tuotteet|tooted|artikel|article|item)/[^"\'#?]+["\']',
    'shop_path_product': r'href\s*=\s*["\'][^"\']*/(?:shop|webshop|eshop|e-shop|boutique|tienda|negozio|sklep|obchod|butik|kauppa|pood|loja|magazin)/[^"\'#?/]+/[^"\'#?]+["\']',
    'json_price': r'"(?:price|lowprice|saleprice|pricevalue)"\s*:\s*(?:\{|\d|"\d)',
}
CART_PATTERNS = {
    'cart_url': r'href\s*=\s*["\'][^"\']*/(?:cart|basket|bag|checkout|warenkorb|kasse|panier|carrello|carrito|cesta|winkelwagen|'
                r'winkelmand|koszyk|kosik|košík|kurv|indkobskurv|varukorg|kassa|ostoskori|ostukorv|grozs|krepselis|krepšelis|kosar|kosár|'
                r'cos|coș|cosul|carrinho|kosarica|košarica|kosarica|kosik)(?:[/?#.][^"\']*)?["\']',
    'add_to_cart_text': r'add[\s-]to[\s-](?:cart|bag|basket)|in den warenkorb|ajouter au panier|aggiungi al carrello|añadir al carrito|'
                        r'in (?:de )?winkel(?:wagen|mand)|dodaj do koszyka|do košíku|do kosiku|læg i kurv|lägg i varukorg|lisää ostoskoriin|'
                        r'lisa ostukorvi|adicionar ao carrinho|adaugă în coș|adauga in cos|kosárba|kosarba|v košarico|u košaricu|'
                        r'pievienot grozam|į krepšelį|i krepseli|στο καλάθι|в количката',
    'platform': r'cdn\.shopify\.com|shopify\.theme|woocommerce|wc-ajax|prestashop|mage/cookies|magento|shopware|cdn\.myshoptet\.com|'
                r'shoptet|ecwid|lightspeed|seoshop|bigcommerce|squarespace-commerce|jtl-shop|gambio|route=checkout/cart|'
                r'opencart|oxid|upgates|unas\.hu|shopify-payment|jetshop|storeapi\.jetshop',
}
WEBSHOP_MENTION = (r'(?<![\w])(?:e-shop|eshop|webshop|web shop|online[ -]?shop|verkkokauppa\w*|nettbutikk|netbutik|webbutik|webbshop|onlinebutik|e-butik|'
                   r'boutique en ligne|e-boutique|negozio online|shop online|tienda online|tienda en l[ií]nea|loja online|sklep internetowy|'
                   r'sklep online|webwinkel|internetov[ýy] obchod|e-pood|internetin[eė] parduotuv[eė]|web[aá]ruh[aá]z|magazin online|'
                   r'spletna trgovina|internetska trgovina|интернет магазин|ηλεκτρονικό κατάστημα)(?![\w])')
_WEBSHOP = re.compile(WEBSHOP_MENTION)  # s'aplica sobre text en minúscules
# Els patrons són en minúscules i s'apliquen sobre la pàgina en minúscules (més ràpid que re.I).
_PRODUCT = {k: re.compile(v) for k, v in PRODUCT_PATTERNS.items()}
_CART = {k: re.compile(v) for k, v in CART_PATTERNS.items()}
_SCRIPT = re.compile(r'(?is)<(script|style|noscript)\b.*?</\1>')
_TAG = re.compile(r'(?s)<[^>]+>')
_TITLE = re.compile(r'(?is)<title[^>]*>(.*?)</title>')


def _terms(root: str | Path) -> list[tuple[str, str]]:
    """Args: arrel. Returns: [(terme nadiu en minúscules, llengua)] del diccionari vigent amb precisió ALTA o MITJANA."""
    p = sht.latest(root)
    if p is None:
        raise FileNotFoundError('diccionari absent')
    d = json.loads(p.read_text(encoding='utf-8'))
    out = []
    for lang, e in sorted(d['languages'].items()):
        for t in e['terms']:
            if t['precision'] in ('ALTA', 'MITJANA') and len(t['term']) >= 4:
                out.append((t['term'].lower(), lang))
    return sorted(set(out))


@functools.lru_cache(maxsize=8)
def _term_regex(terms: tuple[str, ...]) -> re.Pattern[str]:
    """Args: termes en minúscules. Returns: una sola expressió que troba qualsevol terme sencer (no dins d'una altra paraula)."""
    alts = '|'.join(re.escape(t) for t in sorted(set(terms), key=lambda x: (-len(x), x)))
    return re.compile(r'(?<![\w])(' + alts + r')(?![\w])')


def visible_text(raw: bytes) -> tuple[str, str]:
    """Args: bytes HTML. Returns: (títol, text visible) en minúscules, sense scripts, estils ni etiquetes."""
    s = raw[:MAX_BYTES].decode('utf-8', 'replace')
    m = _TITLE.search(s)
    title = html.unescape(_TAG.sub(' ', m.group(1))).strip().lower() if m else ''
    text = html.unescape(_TAG.sub(' ', _SCRIPT.sub(' ', s)))
    return title, re.sub(r'\s+', ' ', text).lower()


def analyze(raw: bytes, host: str, terms: list[tuple[str, str]], *, host_terms: list[str] | None = None) -> dict[str, Any]:
    """Args: bytes de la pàgina d'inici, host, termes del diccionari i formes trobades al host (F1). Returns: senyals de
    producte, de carretó i de segona mà, cadascun amb el nom del patró i un extracte curt com a evidència."""
    s = raw[:MAX_BYTES].decode('utf-8', 'replace').lower()
    title, text = visible_text(raw)

    def hits(patterns: dict[str, re.Pattern[str]], src: str) -> dict[str, str]:
        """Args: patrons i font. Returns: {patró: extracte de fins a 160 caràcters al voltant de la primera coincidència}."""
        out = {}
        for k, rx in patterns.items():
            m = rx.search(src)
            if m:
                out[k] = src[max(0, m.start() - 40):m.end() + 40].replace('\n', ' ')[:160]
        return out
    product = hits(_PRODUCT, s)
    cart = hits(_CART, s)
    sh_text = sorted(set(_term_regex(tuple(t for t, _ in terms)).findall(title + ' ' + text)))
    wm = _WEBSHOP.search(title + ' ' + text) or _WEBSHOP.search(' '.join(re.findall(r'href\s*=\s*["\']([^"\']+)', s)))
    return {'host': host, 'title': title[:200], 'product': product, 'cart': cart, 'webshop_mention': wm.group(0) if wm else '',
            'second_hand_text': sh_text[:20], 'second_hand_host': sorted(host_terms or []), 'text_chars': len(text)}


def decide(signals: dict[str, Any]) -> dict[str, Any]:
    """Args: senyals d'`analyze`. Returns: veredicte PASSA (producte, carretó i segona mà), PARCIAL (algun senyal de comerç
    o una menció de botiga en línia, però no tots), HOLD_CONTINGUT (sense senyals però amb massa poc text per jutjar) o
    DESCARTAT_PREFILTRE (cap senyal de producte, de carretó ni cap menció de botiga en línia en una pàgina HTML amb text),
    amb els motius."""
    has_p, has_c = bool(signals['product']), bool(signals['cart'])
    has_s = bool(signals['second_hand_text'] or signals['second_hand_host'])
    missing = [n for n, ok in (('FITXES_DE_PRODUCTE', has_p), ('CARRETO', has_c), ('SENYALS_SEGONA_MA', has_s)) if not ok]
    if not has_p and not has_c and not signals.get('webshop_mention'):
        if signals.get('text_chars', 0) < MIN_TEXT_CHARS:
            return {'verdict': 'HOLD_CONTINGUT', 'missing': missing + ['TEXT_INSUFICIENT']}
        return {'verdict': 'DESCARTAT_PREFILTRE', 'missing': missing}
    return {'verdict': 'PASSA' if not missing else 'PARCIAL', 'missing': missing}


def prefilter_host(host: str, fetcher: Fetcher, root: str | Path = '.', *, host_terms: list[str] | None = None,
                   guard: Any = None, terms: list[tuple[str, str]] | None = None) -> dict[str, Any]:
    """Args: host, fetcher (URL → (codi HTTP, bytes); llança OSError en error de xarxa), arrel, formes F1 del host, registre
    d'aturades opcional (`DomainGuard`) i termes. Returns: SUCCESS amb el veredicte, les peticions fetes i els senyals; cap
    petició si el domini està aturat o si robots.txt no la permet (fail-closed)."""
    if guard is not None and guard.is_parked(host):
        return make_result('SUCCESS', data={'host': host, 'verdict': 'DOMINI_ATURAT', 'requests': [], 'reason': 'JA_ATURAT'})
    url = f'https://{host}/'
    requests: list[dict[str, Any]] = []
    rb = robots.check_allowed(url, fetcher)
    requests.append({'url': robots.robots_url(url), 'kind': 'robots', **{k: rb['data'].get(k) for k in ('reason', 'http_status')}} if rb['data'] else {'kind': 'robots', 'reason': rb['reason']})
    if rb['status'] != 'SUCCESS' or not rb['data']['allowed']:
        return make_result('SUCCESS', data={'host': host, 'verdict': 'ACCES_NO_PERMES', 'requests': requests,
                                            'reason': (rb['data'] or {}).get('reason', rb['reason'])})
    try:
        status, body = fetcher(url)
    except (OSError, ValueError) as error:
        requests.append({'url': url, 'kind': 'home', 'error': type(error).__name__})
        return make_result('SUCCESS', data={'host': host, 'verdict': 'HOLD_XARXA', 'requests': requests, 'reason': type(error).__name__})
    requests.append({'url': url, 'kind': 'home', 'http_status': status, 'bytes': len(body)})
    if status in STOP_STATUSES:
        if guard is not None:
            guard.observe(host, status)
        return make_result('SUCCESS', data={'host': host, 'verdict': 'DOMINI_ATURAT', 'requests': requests, 'reason': f'HTTP_{status}'})
    if status != 200:
        return make_result('SUCCESS', data={'host': host, 'verdict': 'HOLD_XARXA', 'requests': requests, 'reason': f'HTTP_{status}'})
    head = body[:2048].lower()
    if b'<html' not in head and b'<!doctype html' not in head:
        return make_result('SUCCESS', data={'host': host, 'verdict': 'HOLD_CONTINGUT', 'requests': requests, 'reason': 'NO_HTML'})
    sig = analyze(body, host, terms if terms is not None else _terms(root), host_terms=host_terms)
    dec = decide(sig)
    return make_result('SUCCESS', data={'host': host, 'verdict': dec['verdict'], 'missing': dec['missing'], 'requests': requests,
                                        'signals': sig})
