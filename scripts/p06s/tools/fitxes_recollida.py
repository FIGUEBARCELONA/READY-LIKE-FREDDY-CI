"""Recollida governada de fitxes de botiga S01–S12 (B13-16 nano 2, EP-14; RLF-FITXA-COLLECT/1.0).

Port a l'arbre del recol·lector del repositori CI (scripts/p02x/b02_16_retry.py, b02_16_targeted.py i b02_16_collect.py, lots
074–167), amb custòdia del codi a l'arbre. Regles (sense canvis de fons respecte del CI):
  · només GET; cap formulari, POST, cistella, compte ni pagament (D-075-01, E-08 de §3.3.12): una URL la ruta de la qual és de
    cistella, checkout, compte o inici de sessió no es demana mai i queda registrada com a `E08_NO_CART_ACCOUNT_PAYMENT`;
  · robots.txt fail-closed: res més enllà de robots.txt si no s'ha llegit (200) o no existeix (404/410);
  · ≥ `min_gap_s` (6 s per defecte) entre dues peticions al mateix domini;
  · HTTP 401/403/429 atura tota la feina sobre el host (`parked`); una pàgina de control antirobot servida amb HTTP 200 val el mateix
    (`BOT_CHALLENGE`, C-212-17): s'atura a la primera, no s'evita i no es llegeix com si fos la botiga;
  · verificació del certificat sempre activa; només HTTPS. L'única excepció és el bucle local (127.0.0.1, ::1, localhost) quan
    la política ho permet explícitament (`allow_loopback_http`): la botiga de prova de l'EP-14, mai un host d'Internet;
  · tres intents de diagnosi per host (0 s / ≥60 s / ≥180 s des del primer intent d'aquell host, C-103-01) i àlies www/apex.
Sortida: un tar de custòdia amb `collect_report.json` i `pages/<sha256>` (adreçament per contingut), el mateix format que llegeix
`tools/s01_s12_dossiers.Collection`, de manera que l'avaluació S01–S12 és la governada de sempre.
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime
import hashlib
import html
import http.client
import io
import json
import random
import re
import socket
import ssl
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable
from xml.etree import ElementTree as ET

from shared.rlf_core.exit_contract import make_result

CONTRACT = 'RLF-FITXA-COLLECT/1.0'
UA = 'RLF-CI/1.0 (READY LIKE FREDDY supplier verification; read-only; github.com/FIGUEBARCELONA)'
MAXB = 4 * 1024 * 1024
LOOPBACK = ('127.0.0.1', '::1', 'localhost')
PRODUCT_HINT = re.compile(r'/(products?|product-page|produkt(?:er|y)?|produits?|productos?|prodott[oi]|produtos?|tuote|termek|vare|artikel|item|p|shop|vintage)'
                          r'/[^/?#]+', re.I)  # C-211-14: també en les altres llengües de la UE i les fitxes de Wix
SHOP_FRONT = re.compile(r'/?(?:(?:[a-z]{2}/)?(?:shop|tienda|botiga|boutique|store|negozio|loja|productos?|productes?|products?|catalog\w*)?/?)', re.I)  # C-211-33
PRESTA_PRODUCT = re.compile(r'/\d{1,7}-[a-z0-9][a-z0-9-]*\.html$', re.I)  # C-211-33: fitxa de PrestaShop («/faldas/123-falda-roja.html»)
ASSET = re.compile(r'\.(?:jpe?g|png|webp|gif|svg|ico|css|js|pdf|zip|mp4)$', re.I)
GIFT_HINT = re.compile(r'm[iy]ster[iy]o?s?[\s_-]?(?:box|pack)|caja[\s_-]?misteri|gift[\s_-]?card|gift[\s_-]?voucher|voucher|gutschein|geschenk|cadeau|carte[\s_-]?cadeau|tarjeta[\s_-]?regalo|lahjakortti|presentkort|gavekort', re.I)  # C-194-07
# E-08 (§3.3.12 esmenat, D-075-01, D-111-02): la prova de compra pública és a la fitxa; cap ruta de cistella, compte ni pagament.
FORBIDDEN_PATH = re.compile(r'/(?:cart|basket|warenkorb|panier|carrito|carrello|winkelwagen|kosz\w*|ko[sš]ik|checkout|kasse|caisse|'
                            r'account|konto|login|log-in|signin|sign-in|register|anmelden|registrier\w*|mon-compte|mi-cuenta|'
                            r'my-account|customer/account|wishlist)(?:[/?#.]|$)', re.I)
_TERMS_BASE = {
    'impressum': r'impressum|imprint|legal[-_ ]?notice|mentions[-_ ]?l[ée]gales|note[-_ ]?legali|informazioni[-_ ]?legali|av[ií]s(?:o)?[-_ ]?legal|legal',
    'agb': r'agb|terms|conditions|geschaeftsbedingungen|geschäftsbedingungen|\bcgv\b|cgv|cgu|condizioni|t[ée]rminos|condiciones|condicions|termes[-_ ]i[-_ ]condicions',  # C-211-20: castellà i català
    'versand': r'versand|shipping|lieferung|delivery|livraison|exp[ée]dition|spedizion|consegna|env[ií]o|enviament',
    'widerruf': r'widerruf|returns?|rueckgabe|rückgabe|retoure|retour|r[ée]tractation|recesso|\bresi\b|\breso\b|devoluci|desist[ie]mi?ent|\bcambios\b',
    'zahlung': r'zahlung|payment|paiement|pagament|pago|modalit[àa]|gu[íi]a[-_ ]de[-_ ]compra|c[óo]mo[-_ ]comprar',  # C-211-56: la guia de compra diu com es paga
    # C-189-03 (lot 189): les preguntes freqüents sovint declaren destins i terminis d'enviament que la botiga no posa enlloc més
    'faq': r'\bfaq\b|preguntas[-_ ]?frecuentes|questions[-_ ]?fr[ée]quentes|h[äa]ufige[-_ ]?fragen|domande[-_ ]?frequenti|\bhelp\b|\baide\b|ayuda|hilfe',
    # C-211-25: moltes botigues vintage només diuen que venen segona mà a «Sobre nosotros»; és l'última pàgina que es busca
    'about': r'sobre[-_ ]?(?:nosotr|n[óo]s\b|vintage|la[-_ ]tienda)|qui[ée]nes[-_ ]?somos|qui[-_ ]?som\b|quem[-_ ]?somos|\babout(?:[-_ ]?us)?\b|(?:ueber|über|uber)[-_ ]?uns|[àa][-_ ]?propos|chi[-_ ]?siamo|qui[-_ ]?sommes[-_ ]?nous|over[-_ ]?ons',
    # C-211-45: la política de privadesa identifica el titular i sol anomenar el transportista («Packlink y Correos: envíos»)
    'privacy': r'privac|datenschutz|confidentialit|riservatezza|prywatno|soukrom|adatv[ée]d|integritet|privatliv|tietosuoja|privaatsus|priv[āa]tum|privatum|zasebnost|privatnost',
}
_TERMS_EU = {
    'impressum': (r'colofon|juridische|tiedot|yhteystiedot|om oss|om os|kontakt|impresum|nota legal|informa[cç][õo]es legais|'
                  r'informa[cț]ii legale|jogi nyilatkozat|impresszum|stopka|o firmie|pr[áa]vn[ií] informace|pr[áa]vne inform[áa]cie|teave|'
                  r'rekvizīti|rekvizitai|πληροφορ'),
    'agb': (r'voorwaarden|algemene|villkor|k[öo]pvillkor|handelsbetingelser|betingelser|ehdot|termos|condi[cç][õo]es|termeni|condi[țt]ii|'
            r'[áa]szf|felt[ée]telek|regulamin|obchodn[ií] podm[ií]nky|podm[ií]nky|tingimused|noteikumi|taisykl[ėe]s|uvjeti|pogoji|όροι'),
    'versand': (r'verzend|bezorg|levering|frakt|leverans|toimitus|envio|entrega|livrare|sz[áa]ll[íi]t|dostawa|wysy[łl]ka|doprava|doru[cč]en|'
                r'tarne|pieg[āa]d|pristatym|dostava|αποστολ'),
    'widerruf': (r'retourneren|herroep|[åa]ngerr[äa]tt|retur|fortrydelse|palautus|peruutus|devolu[cç][ãa]o|returnare|el[áa]ll|visszak[üu]ld|'
                 r'zwrot|odst[áa]pen|vr[áa]cen|tagastus|atteik|gr[ąa][žz]in|povrat|vra[čc]ilo|επιστροφ'),
    'zahlung': r'betaling|betalning|maksu|pagamento|plat[ăa]|plat[íi]|fizet[ée]s|p[łl]atno[śs]|platba|makse|apmaks|mok[ėe]jim|pla[ćc]anj|pla[čc]il|πληρωμ',
    'faq': (r'veelgestelde|vanliga[-_ ]?fr[åa]gor|ofte[-_ ]?stillede|usein[-_ ]?kysy|perguntas[-_ ]?frequentes|cz[ęe]sto[-_ ]?zadawane|'
            r'[čc]ast[ée][-_ ]?dotazy|gyakori[-_ ]?k[ée]rd|întreb[ăa]ri[-_ ]?frecvente|korduma|συχνές'),
}
TERMS = {k: re.compile('|'.join(x[k] for x in (_TERMS_BASE, _TERMS_EU) if k in x), re.I) for k in _TERMS_BASE}
EXTRA = {'impressum': ('/policies/legal-notice', '/impressum'), 'agb': ('/policies/terms-of-service', '/agb'),
         'versand': ('/policies/shipping-policy', '/versand'), 'widerruf': ('/policies/refund-policy', '/widerruf'),
         'zahlung': ('/pages/zahlungsarten', '/zahlungsarten'), 'faq': ('/pages/faq', '/faq')}
GERMAN_PATHS = frozenset({'/impressum', '/agb', '/versand', '/widerruf', '/pages/zahlungsarten', '/zahlungsarten'})
_LANG = re.compile(rb'<html[^>]*\blang=["\']?([a-z]{2})', re.I)
SITEMAP_PAGE_KINDS = ('versand', 'widerruf', 'faq', 'agb', 'impressum', 'about', 'privacy')  # C-189-03: si l'inici no hi enllaça, es busquen al sitemap de pàgines (C-211-20: també condicions i avís legal)
BRANDS = ('fred perry', 'stone island', 'lacoste', 'ben sherman', 'lonsdale', 'sergio tacchini', 'fila', 'diadora', 'lyle & scott',
          'c.p. company', 'cp company')
HOME_SIGNALS = ('second hand', 'secondhand', 'gebraucht', 'vintage', 'pre-loved', 'preloved', 'fred perry', 'warenkorb', 'cart', 'kasse',
                'checkout', 'paypal', 'visa', 'mastercard', 'kreditkarte')


@dataclass(frozen=True)
class Policy:
    """Política de recollida. `allow_loopback_http` només s'activa per a la botiga de prova local de l'EP-14."""
    min_gap_s: float = 6.0
    attempt_offsets_s: tuple[float, ...] = (0.0, 60.0, 180.0)
    max_products: int = 6
    max_home_products: int = 6
    allow_loopback_http: bool = False
    timeout_s: float = 25.0
    jitter_s: float = 1.0
    brand_page: str = ''  # C-215-56: marca (regex de l'adreça) de què es llegeix la pàgina si la botiga no publica cap mapa de fitxes


# C-192-01 (lot 192): errors de xarxa o de protocol d'una sola petició. http.client.InvalidURL (Sitemap de robots.txt amb espais)
# i LineTooLong (capçalera > 64 KiB) no són OSError ni ValueError: abans tombaven el tram sencer sense desar cap custòdia.
NET_ERRORS: tuple[type[BaseException], ...] = (OSError, ValueError, http.client.HTTPException)


def now() -> str:
    """Returns: hora UTC ISO-8601."""
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


# C-194-06 (lot 194): errors de getaddrinfo que són una resposta definitiva (nom inexistent o sense adreça).
NXDOMAIN_ERRNOS = tuple(x for x in (getattr(socket, 'EAI_NONAME', None), getattr(socket, 'EAI_NODATA', None)) if x is not None)

def err(e: BaseException) -> dict[str, str]:
    """Returns: tipus i motiu més concret d'una excepció de xarxa (inclosa la verificació del certificat)."""
    reason: Any = getattr(e, 'reason', None)
    if isinstance(e, ssl.SSLCertVerificationError):
        reason = f'{e.verify_code}:{e.verify_message}'
    inner = reason if isinstance(reason, BaseException) else None
    if isinstance(inner, ssl.SSLCertVerificationError):
        reason = f'CERT {inner.verify_code}:{inner.verify_message}'
    elif inner is not None:
        reason = f'{type(inner).__name__}: {inner}'
    return {'type': type(e).__name__, 'reason': str(reason if reason is not None else e)[:300]}


def is_loopback(netloc: str) -> bool:
    """Returns: True si el host (sense port) és el bucle local."""
    host = urllib.parse.urlsplit('//' + netloc).hostname or ''
    return host.lower() in LOOPBACK


def scheme_for(netloc: str, policy: Policy) -> str:
    """Returns: 'http' només per al bucle local amb permís explícit; 'https' en tots els altres casos."""
    return 'http' if policy.allow_loopback_http and is_loopback(netloc) else 'https'


def _own_scheme(url: str, netloc: str, scheme: str) -> str:
    """C-211-20: un enllaç antic «http://» al mateix domini es demana amb l'esquema permès. Returns: l'adreça corregida o la mateixa."""
    u = urllib.parse.urlsplit(url)
    return u._replace(scheme=scheme).geturl() if u.scheme == 'http' and u.netloc.lower() == netloc.lower() else url


def url_allowed(url: str, netloc: str, policy: Policy) -> str | None:
    """Comprova una URL abans de demanar-la. Returns: None si es pot demanar, o el motiu del refús."""
    u = urllib.parse.urlsplit(url)
    if u.netloc.lower() != netloc.lower():
        return 'OFF_HOST'
    if u.scheme != scheme_for(netloc, policy):
        return 'SCHEME_NOT_ALLOWED'
    if FORBIDDEN_PATH.search(u.path or '/'):
        return 'E08_NO_CART_ACCOUNT_PAYMENT'
    return None


class Links(HTMLParser):
    """Enllaços, JSON-LD, formularis/botons de compra (només llegits, mai enviats) i text visible d'una pàgina."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self.jsonld: list[str] = []
        self.forms: list[str] = []
        self.text: list[str] = []
        self.props: dict[str, str] = {}
        self.h1: list[int] = []
        self.title: int | None = None  # on comença el text de <title>
        self.code: set[int] = set()  # fragments de `text` que són <script> o <style>, no text visible
        self._code = False
        self.woo: dict[str, Any] = {}  # C-211-42: la fitxa de WooCommerce llegida de les seves classes
        self._ld = False
        self._buf: list[str] = []
        self._a = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Registra enllaços, l'inici d'un bloc JSON-LD i els formularis o botons de compra (mai s'envien)."""
        a = dict(attrs)
        if tag == 'a' and a.get('href'):
            self.links.append((str(a['href']), a.get('title') or ''))
            self._a = True
        if tag == 'script' and (a.get('type') or '').lower() == 'application/ld+json':
            self._ld, self._buf = True, []
        # C-211-14: fets de la fitxa escrits a l'HTML (Open Graph, product:* i microdades), el primer valor de cada propietat
        prop = (a.get('property') or a.get('itemprop') or (a.get('name') if tag == 'meta' else '') or '').lower()
        if prop:
            self.props.setdefault(prop, (a.get('content') or a.get('href') or a.get('src') or '').strip())
        if (a.get('itemtype') or '').lower().endswith('schema.org/product'):
            self.props['itemtype:product'] = '1'
        if tag == 'h1':
            self.h1.append(len(self.text))
        self._code = tag in ('script', 'style')
        if tag == 'title' and self.title is None:
            self.title = len(self.text)
        self._woocommerce(tag, a)
        if tag == 'form':
            self.forms.append(a.get('action') or '')
        values = ' '.join(str(v) for v in a.values() if v)
        if tag in ('button', 'input') and re.search(r'warenkorb|cart|kaufen|add', values, re.I):
            self.forms.append('BUTTON:' + values[:120])

    def _woocommerce(self, tag: str, a: dict[str, str | None]) -> None:
        """C-211-42: WooCommerce marca la fitxa amb la classe `single-product` al <body>; el preu de la peça és l'últim
        `woocommerce-Price-amount` abans de l'estoc o del botó de compra (els d'abans són del cistell i els de després, d'altres peces)."""
        cl = set((a.get('class') or '').split())
        if tag == 'body' and 'single-product' in cl:
            self.woo['product'] = True
        if not self.woo:
            return
        if 'woocommerce-Tabs-panel--description' in cl:
            self.woo['tab'] = len(self.text)
        if 'single_add_to_cart_button' in cl:
            self.woo['button'] = True
        elif 'stock' in cl and cl & {'in-stock', 'out-of-stock'}:
            self.woo.setdefault('stock', 'InStock' if 'in-stock' in cl else 'OutOfStock')
        elif 'end' not in self.woo:
            if 'woocommerce-Price-amount' in cl:
                self.woo['price'] = len(self.text)
            elif tag == 'img' and (src := a.get('data-large_image') or a.get('src') or '') and '/wp-content/uploads/' in src and not re.search(
                    r'logo|favicon|placeholder|banner', src, re.I) and (a.get('data-large_image') or 'wp-post-image' in cl or min(
                        int(a.get(k) or 0) if (a.get(k) or '').isdigit() else 0 for k in ('width', 'height')) >= 500):
                self.woo['image'] = src
            return
        self.woo.setdefault('end', len(self.text))

    def handle_endtag(self, tag: str) -> None:
        """Tanca el bloc JSON-LD o l'enllaç en curs."""
        if tag == 'a':
            self._a = False
        if tag in ('script', 'style'):
            self._code = False
        if tag == 'script' and self._ld:
            self._ld = False
            self.jsonld.append(''.join(self._buf))

    def handle_data(self, data: str) -> None:
        """Acumula el JSON-LD o el text visible (fins a 4.000 fragments)."""
        if self._ld:
            self._buf.append(data)
            return
        if self._a and data.strip():  # C-211-20: el text visible de l'enllaç també diu quina pàgina és («Condiciones de compra»)
            href, seen = self.links[-1]
            if len(seen) < 80:
                self.links[-1] = (href, f'{seen} {data.strip()}'.strip()[:120])
        if len(self.text) < 4000:
            if self._code:
                self.code.add(len(self.text))
            self.text.append(data)

    def visible(self, start: int, end: int) -> str:
        """Args: posicions de `text`. Returns: el text visible entre totes dues, sense codi ni espais repetits."""
        return ' '.join(' '.join(t for i, t in enumerate(self.text[start:end], start) if i not in self.code).split())


def ld_products(blobs: list[str]) -> list[dict[str, Any]]:
    """Returns: objectes JSON-LD de tipus Product (a qualsevol nivell) de la pàgina. C-211-29: la variant d'un ProductGroup que no porta
    descripció pren la del grup (a Shopify la descripció i la marca són al grup i les talles, a les variants)."""
    out: list[dict[str, Any]] = []

    def walk(o: Any) -> None:
        """Recorre l'objecte JSON i afegeix cada Product trobat."""
        if isinstance(o, dict):
            t = o.get('@type')
            if 'Product' in (t if isinstance(t, list) else [t]):
                out.append(o)
            if 'ProductGroup' in (t if isinstance(t, list) else [t]) and isinstance(o.get('hasVariant'), list):
                shared = {k: o[k] for k in ('description', 'brand') if o.get(k)}
                o = {**o, 'hasVariant': [{**shared, **v} if isinstance(v, dict) else v for v in o['hasVariant']]}
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    for b in blobs:
        try:
            walk(json.loads(b))
        except ValueError:
            continue
    return out


def http_get(url: str, policy: Policy) -> tuple[int, str, str | None, bytes]:
    """GET amb verificació de certificat. Returns: (estat, URL final, content-type, cos ≤4 MiB). Una resposta HTTP d'error no és excepció."""
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'de,en;q=0.8'}, method='GET')
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=policy.timeout_s, context=ctx) as r:
            body = r.read(MAXB + 1)
            return r.status, r.geturl(), r.headers.get_content_type(), body[:MAXB]
    except urllib.error.HTTPError as e:
        return e.code, url, None, b''


class Pacer:
    """≥ min_gap_s (+ soroll) entre dues peticions al mateix domini; compartit per diagnosi i recollida."""

    def __init__(self, policy: Policy, sleep: Callable[[float], None] | None = None) -> None:
        self.policy, self.sleep, self.last = policy, sleep or time.sleep, float('-inf')

    def wait(self) -> None:
        """Espera fins que hagi passat la separació mínima des de l'última petició."""
        w = self.last + self.policy.min_gap_s + random.random() * self.policy.jitter_s - time.monotonic()
        if w > 0:
            self.sleep(w)

    def done(self) -> None:
        """Marca el final d'una petició."""
        self.last = time.monotonic()


def diagnose(netloc: str, pacer: Pacer, policy: Policy, getter: Callable[..., tuple[int, str, str | None, bytes]] = http_get) -> dict[str, Any]:
    """Diagnosi d'un intent: DNS, TCP 443 i TLS verificat (només HTTPS) i robots.txt. Returns: registre de la diagnosi."""
    d: dict[str, Any] = {'host': netloc, 'at': now(), 'scheme': scheme_for(netloc, policy)}
    if d['scheme'] == 'https':
        host = urllib.parse.urlsplit('//' + netloc).hostname or netloc
        try:
            d['dns'] = sorted({ai[4][0] for ai in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)})
        except OSError as e:
            d['dns_error'] = err(e)
            # C-194-06: resposta definitiva del DNS (el nom no existeix o no té adreça), no una fallada transitòria (EAI_AGAIN)
            d['dns_definitive'] = isinstance(e, socket.gaierror) and e.errno in NXDOMAIN_ERRNOS
            return d
        pacer.wait()
        try:
            with socket.create_connection((host, 443), timeout=15) as s:
                d['tcp443'] = 'OPEN'
                try:
                    with ssl.create_default_context().wrap_socket(s, server_hostname=host) as t:
                        c = t.getpeercert() or {}
                        d['tls'] = {'version': t.version(), 'not_after': c.get('notAfter'),
                                    'issuer': dict(x[0] for x in c.get('issuer', ())).get('organizationName')}
                except (ssl.SSLError, OSError) as e:
                    d['tls_error'] = err(e)
        except OSError as e:
            d['tcp443_error'] = err(e)
        pacer.done()
    pacer.wait()
    url = f"{d['scheme']}://{netloc}/robots.txt"
    try:
        st, final, _, body = getter(url, policy)
        d['robots'] = {'http': st, 'final_url': final, 'sha256': hashlib.sha256(body).hexdigest() if body else None, 'bytes': len(body)}
    except NET_ERRORS as e:
        d['robots_error'] = err(e)
    pacer.done()
    return d


def robots_ok(d: dict[str, Any]) -> bool:
    """Returns: True si robots.txt s'ha llegit (200) o no existeix (404/410): l'única condició per continuar (fail-closed)."""
    return (d.get('robots') or {}).get('http') in (200, 404, 410)


def alias_of(netloc: str) -> str:
    """Returns: el mateix host amb o sense 'www.'."""
    return netloc[4:] if netloc.startswith('www.') else 'www.' + netloc



RETRY_429_WAIT_S = 60  # C-203-01: espera abans de l'únic reintent després d'un HTTP 429

# C-212-17: títols de les pàgines de control antirobot (en els idiomes vistos); són pàgines curtes, mai la botiga
CHALLENGE_TITLE = re.compile(r"^\s*(?:just a moment|one moment,? please|einen moment,? bitte|un moment,? s'il vous pla[iî]t|un momento,? por favor"
                             r"|attention required!|checking your browser|ddos[- ]guard|verifying you are human|un momento\s*(?:…|\.{3}|$))", re.I)
CHALLENGE_MAX_BYTES = 60_000


def is_challenge(body: bytes) -> bool:
    """Args: cos d'una resposta HTTP 200. Returns: True si és una pàgina de control antirobot i no el contingut demanat."""
    if not body or len(body) > CHALLENGE_MAX_BYTES:
        return False
    m = re.search(rb'<title[^>]*>(.{0,200}?)</title>', body[:8192], re.I | re.S)
    return bool(m and CHALLENGE_TITLE.match(m[1].decode('utf-8', 'replace').replace('\u2019', "'").replace('&#39;', "'")))


class _Stop(Exception):
    """El host ha respost 401/403/429 o amb un control antirobot: s'atura tota la feina sobre aquest host."""


def collect(h: dict[str, Any], netloc: str, pacer: Pacer, rec: dict[str, Any], pages: dict[str, bytes], policy: Policy,
            getter: Callable[..., tuple[int, str, str | None, bytes]] = http_get) -> None:
    """Recull robots, inici, les pàgines de política i les preguntes freqüents (C-189-03) i fins a `max_products` fitxes del sitemap (més `max_home_products` de l'inici si cap no és InStock, C-194-07) d'un host que ha passat la diagnosi.
    Escriu a `rec` (registre de peticions, pàgines, productes, senyals) i a `pages` (sha256 → bytes)."""
    scheme = scheme_for(netloc, policy)
    rp = urllib.robotparser.RobotFileParser()

    fetched: dict[str, tuple[dict[str, Any], bytes]] = {}

    def get(url: str, kind: str) -> tuple[dict[str, Any], bytes] | None:
        """Una petició GET governada (host, esquema, E-08, robots, separació, 401/403/429). Returns: (registre, cos) o None."""
        url = same_site(ascii_url(url), netloc)
        why = url_allowed(url, netloc, policy)
        if why is not None:
            rec['requests'].append({'url': url, 'kind': kind, 'skipped': why})
            return None
        if kind != 'robots' and not rp.can_fetch('RLF-CI', url):
            rec['requests'].append({'url': url, 'kind': kind, 'skipped': 'ROBOTS_DISALLOW'})
            return None
        if url in fetched:  # C-211-28: el sitemap o una pàgina que serveix per a dos usos es demana una sola vegada
            return {**fetched[url][0], 'kind': kind}, fetched[url][1]
        for attempt in (1, 2):
            pacer.wait()
            try:
                st, fu, ct, body = getter(url, policy)
            except NET_ERRORS as e:
                pacer.done()
                rec['requests'].append({'url': url, 'kind': kind, 'error': type(e).__name__, 'detail': err(e)})
                return None
            pacer.done()
            if st != 429 or attempt == 2:
                break
            # C-203-01: un sol HTTP 429 a una botiga Shopify era transitori (lot 203); s'espera RETRY_429_WAIT_S i es
            # torna a provar una sola vegada; un segon 429 atura el host com sempre.
            rec['requests'].append({'url': url, 'kind': kind, 'throttled': 429, 'retry_after_s': RETRY_429_WAIT_S, 'at': now()})
            time.sleep(RETRY_429_WAIT_S)
        sha = hashlib.sha256(body).hexdigest() if body else None
        if body and sha:
            pages[sha] = body
        item = {'url': url, 'final_url': fu, 'kind': kind, 'http': st, 'content_type': ct, 'sha256': sha, 'bytes': len(body), 'at': now()}
        rec['requests'].append(item)
        if st in (401, 403, 429):
            rec['parked'] = f'HTTP_{st}'
            raise _Stop
        if st == 200 and is_challenge(body):
            item['challenge'], rec['parked'] = True, 'BOT_CHALLENGE'
            raise _Stop
        if st == 200:
            fetched[url] = (item, body)
        return item, body

    try:
        r = get(f'{scheme}://{netloc}/robots.txt', 'robots')
        if r is None:
            rec['robots'] = 'ROBOTS_NETWORK_ERROR'
            return
        item, body = r
        if item['http'] in (404, 410):
            rp.parse([])
            rec['robots'] = 'ROBOTS_ABSENT'
        elif item['http'] == 200:
            rp.parse(body.decode('utf-8', 'replace').splitlines())
            rec['robots'], rec['robots_sha256'] = 'ROBOTS_RULE', item['sha256']
        else:
            rec['robots'] = f"ROBOTS_HTTP_{item['http']}"
            return
        home_url = h.get('home') or ''
        if url_allowed(home_url, netloc, policy) is not None:
            home_url = f'{scheme}://{netloc}/'
        home = get(home_url, 'home')
        if home is None or home[0]['http'] != 200:
            rec['home'] = 'UNAVAILABLE'
            return
        p = Links()
        p.feed(home[1].decode('utf-8', 'replace'))
        rec['pages']['home'] = home[0]['sha256']
        base = home[0]['final_url']
        final = urllib.parse.urlsplit(base).netloc.lower()
        if final != netloc.lower() and final.removeprefix('www.') == netloc.lower().removeprefix('www.'):
            # C-211-17: la botiga respon al mateix domini amb o sense «www.» i els seus enllaços i sitemap hi apunten; es continua al
            # domini que ella fa servir, amb els robots d'aquell domini (si no es poden llegir, s'atura)
            netloc = final
            if urllib.parse.urlsplit(item['final_url']).netloc.lower() != final:
                r = get(f'{scheme}://{netloc}/robots.txt', 'robots')
                rp = urllib.robotparser.RobotFileParser()
                if r is None or r[0]['http'] not in (200, 404, 410):
                    rec['robots'] = 'ROBOTS_NETWORK_ERROR' if r is None else f"ROBOTS_HTTP_{r[0]['http']}"
                    return
                rp.parse(r[1].decode('utf-8', 'replace').splitlines() if r[0]['http'] == 200 else [])
            rec['host_final'] = final
        links = [(_own_scheme(urllib.parse.urljoin(base, href).split('#')[0], netloc, scheme), t) for href, t in p.links]
        links = [(u, t) for u, t in links if urllib.parse.urlsplit(u).netloc.lower() == netloc.lower() and not ASSET.search(urllib.parse.urlsplit(u).path)]
        def products() -> None:
            """Baixa la mostra de fitxes de la botiga (sitemap i, si cal, inici) i en desa les dades."""
            prods = _sitemap_products(rp, scheme, netloc, get) or [u for u, _ in links if is_product_path(urllib.parse.urlsplit(u).path)]
            prods = list(dict.fromkeys(prods))
            rec['product_candidates'] = len(prods)
            # C-194-07 (lot 194): en una botiga de segona mà les fitxes modificades més recentment al sitemap són sovint les que
            # s'acaben de vendre (esgotades). Si la mostra del sitemap no troba cap peça InStock, es proven les fitxes que l'inici
            # enllaça (novetats a l'aparador), sense repetir les ja vistes ni els vals regal, fins a `max_home_products`.
            home_prods = [u for u, t in links if is_product_path(urllib.parse.urlsplit(u).path) and not GIFT_HINT.search(f'{u} {t}')]
            seen: set[str] = set()

            def fetch(urls: list[str], limit: int) -> bool:
                """Baixa fins a `limit` fitxes noves de `urls`. Returns: True si alguna és InStock."""
                for u in urls:
                    key = urllib.parse.urlsplit(u)._replace(query='', fragment='').geturl().rstrip('/')
                    if key in seen:
                        continue
                    if limit <= 0:
                        return False
                    seen.add(key)
                    limit -= 1
                    g = get(u, 'product')
                    if not g or g[0]['http'] != 200:
                        continue
                    info = product_info(u, g[0]['sha256'], g[1])
                    rec.setdefault('products', []).append(info)
                    if 'InStock' in str(info.get('availability')):
                        return True
                return False
            if not fetch(prods, policy.max_products):
                fetch(home_prods, policy.max_home_products)
            if policy.brand_page:
                _brand_pages(rp, scheme, netloc, get, policy.brand_page, [u for u, _ in links])

        site_pages: list[str] | None = None
        for name, rx in TERMS.items():
            # C-211-20: primer les adreces que ho diuen; després el text curt d'un enllaç que no és cap fitxa
            matched = [u for u, _ in links if rx.search(u)] or [u for u, t in links if len(t) <= 60 and rx.search(t) and not is_product_path(urllib.parse.urlsplit(u).path)]
            for u in dict.fromkeys(u for u, t in links if rx.search(u) or rx.search(t)):  # C-211-53: un enllaç de política que porta a la cistella, al checkout o al compte es refusa i queda registrat, tingui o no una altra adreça bona
                if FORBIDDEN_PATH.search(urllib.parse.urlsplit(u).path or '/'):
                    rec['requests'].append({'url': u, 'kind': name, 'skipped': 'E08_NO_CART_ACCOUNT_PAYMENT'})
            matched = [u for u in matched if not FORBIDDEN_PATH.search(urllib.parse.urlsplit(u).path or '/')]
            if not matched and name in SITEMAP_PAGE_KINDS:
                if site_pages is None:
                    site_pages = _sitemap_pages(rp, scheme, netloc, get)
                matched = [u for u in site_pages if rx.search(urllib.parse.urlsplit(u).path) and not FORBIDDEN_PATH.search(urllib.parse.urlsplit(u).path or '/')]
            cands = matched[:1] or [f'{scheme}://{netloc}{x}' for x in guess_paths(name, home[1], netloc)]
            for cand in cands:
                g = get(cand, name)
                if g and g[0]['http'] == 200:
                    rec['pages'][name], rec[name + '_url'] = g[0]['sha256'], cand
                    break
        products()
        hometxt = ' '.join(p.text).lower()
        rec['home_signals'] = {k: (k in hometxt) for k in HOME_SIGNALS}
    except _Stop:
        return


def ascii_url(url: str) -> str:
    """C-211-35. Args: adreça tal com la publica la botiga («/diseño-nº5»). Returns: la mateixa amb els caràcters no ASCII codificats (RFC 3986);
    el que ja venia codificat no es toca."""
    return re.sub(r'[^\x00-\x7f]+', lambda m: urllib.parse.quote(m.group(0)), url)


def same_site(url: str, netloc: str) -> str:
    """C-211-36. Args: adreça i domini de la recollida. Returns: la mateixa adreça al domini de la recollida si només en difereix pel «www.»
    (robots.txt i sitemaps que anuncien «www.botiga.pt» quan la botiga respon a «botiga.pt»); si no, sense canvis."""
    u = urllib.parse.urlsplit(url)
    same = u.netloc.lower() != netloc.lower() and u.netloc.lower().removeprefix('www.') == netloc.lower().removeprefix('www.')
    return u._replace(netloc=netloc).geturl() if same else url


def is_product_path(path: str) -> bool:
    """Args: camí d'una URL. Returns: True si l'adreça és la d'una fitxa de producte (paraula de fitxa o forma de PrestaShop)."""
    return bool(PRODUCT_HINT.search(path) or PRESTA_PRODUCT.search(path))


def guess_paths(kind: str, home: bytes, netloc: str) -> tuple[str, ...]:
    """C-211-28. Args: tipus de pàgina, bytes de l'inici i domini. Returns: adreces habituals que val la pena provar si la botiga no hi enllaça.
    `/policies/…` i `/pages/…` només existeixen a Shopify, i les paraules alemanyes només en una botiga en alemany o sense llengua declarada:
    en 109 botigues, 6,6 de cada 14 peticions per botiga eren 404 previsibles i acostaven el 429 de les fitxes."""
    m = _LANG.search(home[:20000])
    german = netloc.lower().rsplit('.', 1)[-1] in ('de', 'at', 'ch') or not m or m.group(1).lower() == b'de'
    shopify = b'cdn.shopify.com' in home or b'/cdn/shop/' in home
    return tuple(x for x in EXTRA.get(kind, ()) if (german or x not in GERMAN_PATHS) and (shopify or not x.startswith(('/policies/', '/pages/'))))


def _sitemap_products(rp: urllib.robotparser.RobotFileParser, scheme: str, netloc: str,
                      get: Callable[[str, str], tuple[dict[str, Any], bytes] | None]) -> list[str]:
    """Returns: URL de fitxa trobades al sitemap (o al sub-sitemap de productes): les més recents primer si hi ha <lastmod>,
    si no en l'ordre del sitemap; [] si no n'hi ha."""
    for s in (list(rp.site_maps() or []) or [f'{scheme}://{netloc}/sitemap.xml'])[:2]:
        g = get(s, 'sitemap')
        if not g or g[0]['http'] != 200:
            continue
        body = g[1]
        locs = _locs(body)
        listed = False
        subs = [x for x in locs if x.endswith('.xml') or 'sitemap' in x.lower()]
        if subs and len(subs) == len(locs):
            # C-211-33: «product_cat-sitemap.xml» llista categories; el de fitxes és «product-sitemap.xml»
            own = _product_maps(subs)
            psub = own or [x for x in subs if re.search(r'product', x, re.I)] or subs
            listed = bool(own)
            g2 = get(psub[0], 'sitemap')
            body = g2[1] if g2 and g2[0]['http'] == 200 else b''
            locs = _locs(body)
        prods = [x for x in locs if is_product_path(urllib.parse.urlsplit(x).path) and not x.endswith('.xml')]
        if not prods and listed:
            # C-211-33: el sitemap de productes de la botiga ja diu què és fitxa encara que l'adreça no ho digui («/polo-verd-clar-lacoste/»);
            # s'hi salten l'inici i la portada de la botiga
            # (WooCommerce hi posa sempre primer la pàgina de la botiga, amb qualsevol nom: «/tots-els-productes/»)
            prods = [x for x in (locs[1:] if len(locs) > 1 else locs) if not x.endswith('.xml') and not SHOP_FRONT.fullmatch(urllib.parse.urlsplit(x).path)]
        prods = [x for x in prods if not GIFT_HINT.search(x)] or prods
        if prods:
            # C-194-03: el sitemap de Shopify llista primer les fitxes més antigues (sovint esgotades) i la mostra de
            # max_products no veia mai l'estoc actiu (S06 UNKNOWN). Amb <lastmod>, primer les modificades més recentment.
            dated = dict(_lastmods(body))
            if any(dated.get(x) for x in prods):
                prods = sorted(prods, key=lambda x: dated.get(x) or '', reverse=True)
            return prods
    return []


def _product_maps(subs: list[str]) -> list[str]:
    """Args: mapes que llista un índex. Returns: els de fitxes de producte, no els de categories, etiquetes ni marques."""
    return [x for x in subs if re.search(r'product', x, re.I) and not re.search(r'product[_-]?(?:cat|tag|brand)|categor', x, re.I)]


BRAND_MAP = re.compile(r'(?:^|[/_-])(?:marcas?|brands?|marques?|marken?|merk(?:en)?|marche|marki|znacky)[_-]?sitemap\d*\.xml', re.I)
BRAND_INDEX = re.compile(r'/(?:marcas|brands|marques|marken|merken|marche|marki|znacky|designers?)/?$', re.I)
NEXT_PAGE = re.compile(rb'<(?:link|a)\b(?=[^>]*(?:\brel=["\']next["\']|\bclass=["\'][^"\']*\bnext\b))[^>]*?\bhref=["\']([^"\']+)["\']', re.I)
MAX_BRAND_PAGES = 10


def next_page(body: bytes) -> str:
    """Args: pàgina d'una llista de fitxes. Returns: adreça de la pàgina següent, tal com la publica la botiga, o '' si és l'última."""
    m = NEXT_PAGE.search(body)
    return html.unescape(m.group(1).decode('utf-8', 'replace')) if m else ''


def _brand_pages(rp: urllib.robotparser.RobotFileParser, scheme: str, netloc: str, get: Callable[[str, str], tuple[dict[str, Any], bytes] | None], brand: str, links: list[str]) -> None:
    """C-215-56: una botiga que no publica cap mapa de fitxes però sí el de les seves marques («pa_marca-sitemap.xml») diu què ven d'una marca a la pàgina d'aquella marca. L'adreça surt del mapa de marques o,
    si no la hi posa, de la pàgina «Marcas» que la botiga enllaça (`links`); no s'inventa mai. La baixa sencera, amb les
    pàgines següents (com a màxim MAX_BRAND_PAGES); el que en quedi per llegir ho diu l'enllaç de l'última pàgina desada."""
    def read(url: str, kind: str) -> bytes:
        g = get(url, kind)
        return g[1] if g and g[0]['http'] == 200 else b''

    def named(urls: list[str]) -> list[str]:
        paths = [(u, urllib.parse.urlsplit(u)) for u in dict.fromkeys(urls)]
        return [u for u, p in paths if p.netloc.lower() == netloc.lower() and re.search(brand, p.path, re.I) and not is_product_path(p.path)]

    found: list[str] = []
    for s in (list(rp.site_maps() or []) or [f'{scheme}://{netloc}/sitemap.xml'])[:2]:
        subs = _locs(read(s, 'sitemap'))
        if _product_maps(subs):
            return
        for m in [x for x in subs if BRAND_MAP.search(x)][:2]:
            found += named(_locs(read(m, 'sitemap')))
    for index in [u for u in dict.fromkeys(links) if BRAND_INDEX.search(urllib.parse.urlsplit(u).path)][:2] if not found else []:
        page = Links()
        page.feed(read(index, 'brand_index').decode('utf-8', 'replace'))
        found += named([_own_scheme(urllib.parse.urljoin(index, href).split('#')[0], netloc, scheme) for href, _ in page.links])
    for url in dict.fromkeys(found):
        for _ in range(MAX_BRAND_PAGES):
            follow = next_page(read(url, 'brand_list'))
            if not follow:
                break
            url = urllib.parse.urljoin(url, follow)


def _sitemap_pages(rp: urllib.robotparser.RobotFileParser, scheme: str, netloc: str,
                   get: Callable[[str, str], tuple[dict[str, Any], bytes] | None]) -> list[str]:
    """C-189-03. Returns: URL del sub-sitemap de pàgines (p. ex. sitemap_pages_1.xml de Shopify) o del sitemap pla; [] si no n'hi ha."""
    for s in (list(rp.site_maps() or []) or [f'{scheme}://{netloc}/sitemap.xml'])[:1]:
        g = get(s, 'sitemap')
        if not g or g[0]['http'] != 200:
            continue
        locs = _locs(g[1])
        subs = [x for x in locs if x.endswith('.xml') or 'sitemap' in x.lower()]
        if subs and len(subs) == len(locs):
            psub = [x for x in subs if re.search(r'pages?[_-]', x, re.I)]
            if not psub:
                return []
            g2 = get(psub[0], 'sitemap')
            locs = _locs(g2[1]) if g2 and g2[0]['http'] == 200 else []
        return [x for x in locs if not x.endswith('.xml')]
    return []

def _lastmods(body: bytes) -> list[tuple[str, str]]:
    """Returns: parells (<loc>, <lastmod>) de cada <url> d'un sitemap XML (lastmod '' si no n'hi ha); [] si no és XML vàlid."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return []
    out = []
    for u in root.iter():
        if not u.tag.endswith('url'):
            continue
        loc = next((e.text.strip() for e in u if e.tag.endswith('loc') and e.text), '')
        mod = next((e.text.strip() for e in u if e.tag.endswith('lastmod') and e.text), '')
        if loc:
            out.append((loc, mod))
    return out


def _locs(body: bytes) -> list[str]:
    """Returns: valors <loc> d'un sitemap XML; [] si no és XML vàlid."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return []
    # C-211-56: <image:loc> és una fotografia, no una pàgina («Envios-gratuitos-1.png» no és la política d'enviament)
    return [e.text.strip() for e in root.iter() if e.tag.endswith('loc') and e.text and not ASSET.search(urllib.parse.urlsplit(e.text.strip()).path)]


# C-211-39: obrir, tancar o editar la cistella de la capçalera («cart-drawer», «navbar-cart», «mini-cart») no és comprar aquesta peça
CART_CHROME = re.compile(r'drawer|toggle|navbar|notification|mini-?cart|header|delete|remove|close|/cart/?$|/cart/change|/cart/update|/(?:carrito|cistella|panier|carrello|warenkorb)/?$', re.I)
ADD_TO_CART = re.compile(r'add[-_ ]?to[-_ ]?(?:cart|basket|bag)|cart/add|\baddtocart|cart_button|ajouter|a[ñn]adir|afegi|aggiungi|hinzuf|in\s+den\s+warenkorb|comprar|buy', re.I)


def buys_this(signal: str) -> bool:
    """Args: acció d'un formulari o text d'un botó. Returns: True si serveix per comprar la peça de la pàgina."""
    return bool(ADD_TO_CART.search(signal)) or not CART_CHROME.search(signal)


PRICE_TEXT = re.compile(r'(?P<c1>€|EUR|£|PLN|DKK|SEK|CZK|RON|HUF)\s?(?P<p1>\d[\d.,\u00a0]*)|(?P<p2>\d[\d.,\u00a0]*)\s?(?P<c2>€|EUR|PLN|zł|DKK|SEK|kr\b|Kč|lei\b|RON|Ft\b|HUF)')


def woo_card(p: Links) -> dict[str, Any] | None:
    """C-211-42: fitxa de WooCommerce sense JSON-LD ni Open Graph (temes fets amb un maquetador). Returns: els camps de la fitxa, o None si
    la pàgina no és `single-product`, no té preu amb moneda o no té ni botó de compra ni estoc declarat."""
    w = p.woo
    if not w or 'price' not in w or 'end' not in w:
        return None
    m = PRICE_TEXT.search(p.visible(w['price'], min(w['price'] + 6, w['end'])))
    name = re.split(r'\s+[–—|-]\s+', p.visible(p.title, p.title + 1))[0] if p.title is not None else ''
    if not m or not name:
        return None
    text = p.visible(w['price'], w['end'])[m.end():] + (p.visible(w['tab'], w['tab'] + 40) if 'tab' in w else '')
    return {'html_card': 'WOOCOMMERCE', 'name': name[:200], 'price': m['p1'] or m['p2'], 'currency': m['c1'] or m['c2'], 'image': w.get('image'),
            'description_len': len(text.strip()) if len(text.strip()) >= 40 else 0,
            'availability': w.get('stock') or ('InStock' if w.get('button') else None)}


def html_card(p: Links) -> dict[str, Any] | None:
    """C-211-14: fitxa d'una peça sense JSON-LD (botigues fetes amb eines petites). Returns: els mateixos camps que el JSON-LD llegits de
    l'HTML, amb `html_card` = la prova usada, o None si la pàgina no es presenta com a producte. Prova: `og:type` product, microdades de
    producte, o un sol <h1> amb botó de compra i un preu a continuació."""
    get = p.props.get
    basis = ('OG_PRODUCT' if get('og:type', '').lower().startswith('product') else 'MICRODATA' if get('itemtype:product')
             else 'CART_AND_PRICE' if len(p.h1) == 1 and any(buys_this(f) for f in p.forms) else None)
    if basis is None:
        return woo_card(p)
    price = get('product:price:amount') or get('og:price:amount') or get('price')
    currency = get('product:price:currency') or get('og:price:currency') or get('pricecurrency')
    if not (price and currency):
        m = PRICE_TEXT.search(' '.join(p.text[p.h1[0]:p.h1[0] + 400])) if len(p.h1) == 1 else None
        price, currency = (m['p1'] or m['p2'], m['c1'] or m['c2']) if m else (None, None)
    if basis == 'CART_AND_PRICE' and not price:
        return woo_card(p)
    name = get('og:title') or (next((t.strip() for t in p.text[p.h1[0]:] if t.strip()), '') if p.h1 else '')
    stock = f"{get('product:availability', '')} {get('og:availability', '')} {get('availability', '')}".lower().replace(' ', '')
    return {'html_card': basis, 'name': name[:200] or None, 'price': price, 'currency': currency, 'image': get('og:image') or get('image') or None,
            'description_len': len(get('og:description') or get('description') or ''),
            'availability': 'InStock' if 'instock' in stock else 'OutOfStock' if 'outofstock' in stock or 'oos' in stock else None}


def product_info(url: str, sha: str | None, body: bytes) -> dict[str, Any]:
    """Returns: dades de la fitxa (JSON-LD Product, senyals de compra llegits —mai activats— i marques esmentades)."""
    pp = Links()
    pp.feed(body.decode('utf-8', 'replace'))
    lp = ld_products(pp.jsonld)
    info: dict[str, Any] = {'url': url, 'sha256': sha, 'jsonld_products': len(lp),
                            'cart_signals': sorted((f for f in pp.forms if re.search(r'cart|warenkorb|basket|checkout|kasse', f, re.I)), key=lambda f: not buys_this(f))[:5]}
    if lp:
        o = lp[0]
        off = o.get('offers')
        off = off[0] if isinstance(off, list) and off else off if isinstance(off, dict) else {}
        spec = off.get('priceSpecification')
        spec = spec[0] if isinstance(spec, list) and spec else spec if isinstance(spec, dict) else {}
        off = {**off, 'price': off.get('price') or spec.get('price'), 'priceCurrency': off.get('priceCurrency') or spec.get('priceCurrency')}  # C-211-56: WooCommerce
        img = o.get('image')
        img = img[0] if isinstance(img, list) and img else img
        brand = o.get('brand')
        info.update(name=o.get('name'), brand=brand.get('name') if isinstance(brand, dict) else brand, price=off.get('price'),
                    currency=off.get('priceCurrency'), availability=off.get('availability'), image=img if isinstance(img, str) else None,
                    description_len=len(str(o.get('description') or '')), condition=off.get('itemCondition'))
    elif card := html_card(pp):
        info.update(card)
    txt = ' '.join(pp.text).lower()
    info['brand_mentions'] = sorted({b for b in BRANDS if b in txt})
    return info


def work(h: dict[str, Any], pages: dict[str, bytes], policy: Policy, *, sleep: Callable[[float], None] | None = None,
         getter: Callable[..., tuple[int, str, str | None, bytes]] = http_get, edge_pacer: Pacer | None = None) -> dict[str, Any]:
    """Un host: fins a tres intents de diagnosi (amb l'àlies www/apex si cal) i, si robots.txt és llegible, la recollida.
    Amb `edge_pacer` (C-187-03), totes les peticions del host i del seu àlies comparteixen la separació de la seva vora de xarxa."""
    netloc = h['host']
    sleep = sleep or time.sleep
    rec: dict[str, Any] = {'host': netloc, 'osm': h.get('osm'), 'name': h.get('name'), 'unit': h.get('unit'), 'requests': [], 'pages': {},
                           'attempts': [], 'host_used': None, 'mode': CONTRACT}
    pacers = ({netloc: edge_pacer, alias_of(netloc): edge_pacer} if edge_pacer is not None
              else {netloc: Pacer(policy, sleep), alias_of(netloc): Pacer(policy, sleep)})
    t_host = time.monotonic()
    for i, off in enumerate(policy.attempt_offsets_s, 1):
        w = t_host + off - time.monotonic()
        if w > 0:
            sleep(w)
        a: dict[str, Any] = {'attempt': i, 'primary': diagnose(netloc, pacers[netloc], policy, getter)}
        if not robots_ok(a['primary']) and not is_loopback(netloc):
            a['alias'] = diagnose(alias_of(netloc), pacers[alias_of(netloc)], policy, getter)
        rec['attempts'].append(a)
        if a['primary'].get('dns_definitive') and (a.get('alias') or {}).get('dns_definitive'):
            break  # C-194-06: el host i el seu àlies no existeixen al DNS; repetir l'intent no canvia res
        if robots_ok(a['primary']):
            rec['host_used'] = netloc
            break
        if robots_ok(a.get('alias') or {}):
            rec['host_used'], rec['alias_of'] = alias_of(netloc), netloc
            break
    if rec['host_used'] is None:
        last = rec['attempts'][-1] if rec['attempts'] else {}
        rec['robots'] = ('DNS_NXDOMAIN' if last.get('primary', {}).get('dns_definitive') and (last.get('alias') or {}).get('dns_definitive')
                         else 'ROBOTS_UNREADABLE_AFTER_RETRY')
    else:
        collect(h, rec['host_used'], pacers[rec['host_used']], rec, pages, policy, getter)
    rec['finished'] = now()
    return rec


def write_custody(path: Path, report: dict[str, Any], pages: dict[str, bytes]) -> str:
    """Escriu el tar de custòdia (informe + pàgines adreçades pel seu SHA-256, ordre i dates fixos). Returns: SHA-256 del tar."""
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w', format=tarfile.PAX_FORMAT) as tar:
        entries = [('collect_report.json', json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True).encode('utf-8'))]
        entries += [(f'pages/{sha}', pages[sha]) for sha in sorted(pages)]
        for name, data in entries:
            ti = tarfile.TarInfo(name)
            ti.size, ti.mtime, ti.mode = len(data), 0, 0o600
            tar.addfile(ti, io.BytesIO(data))
    raw = buf.getvalue()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def edge_key(netloc: str, resolver: Callable[[str], list[str]] | None = None) -> str:
    """C-187-03. Args: host i resolució DNS (per defecte, IPv4 del sistema). Returns: la vora de xarxa del host (xarxa /24
    de la primera IPv4, p. ex. totes les botigues d'una mateixa plataforma allotjada) o el mateix host si no resol."""
    def system(n: str) -> list[str]:
        """Returns: adreces IPv4 del host (buit si no resol)."""
        try:
            return sorted({ai[4][0] for ai in socket.getaddrinfo(n, 443, type=socket.SOCK_STREAM) if '.' in ai[4][0] and ':' not in ai[4][0]})
        except OSError:
            return []
    ips = (resolver or system)(netloc)
    return 'edge:' + '.'.join(ips[0].split('.')[:3]) + '.0/24' if ips else 'host:' + netloc


def lanes(hosts: list[dict[str, Any]], resolver: Callable[[str], list[str]] | None = None) -> list[list[dict[str, Any]]]:
    """C-187-03. Returns: els hosts agrupats per vora de xarxa, en l'ordre d'entrada. Una vora compartida (plataforma
    allotjada) respon amb HTTP 429 si rep peticions de diverses botigues alhora: cada carril es recorre en sèrie."""
    out: dict[str, list[dict[str, Any]]] = {}
    for h in hosts:
        out.setdefault(edge_key(h['host'], resolver), []).append(h)
    return list(out.values())


def run(hosts: list[dict[str, Any]], out_tar: str | Path, *, policy: Policy = Policy(), workers: int = 12, run_id: str = '',
        sleep: Callable[[float], None] | None = None, getter: Callable[..., tuple[int, str, str | None, bytes]] = http_get,
        resolver: Callable[[str], list[str]] | None = None) -> dict[str, Any]:
    """Recull tots els hosts i desa la custòdia. Un fil per carril de vora de xarxa (C-187-03): dins un carril, els hosts van
    en sèrie i comparteixen la separació mínima; els carrils van en paral·lel.
    Returns: SUCCESS amb el resum i el SHA-256 del tar; REJECT si la llista és buida o algun host no és vàlid."""
    if not hosts:
        return make_result('REJECT', reason='NO_HOSTS')
    bad = sorted(str(h.get('host')) for h in hosts if not isinstance(h.get('host'), str) or not h['host'] or '/' in h['host'])
    if bad:
        return make_result('REJECT', reason='INVALID_HOST', meta={'hosts': bad})
    if policy.allow_loopback_http and any(not is_loopback(h['host']) for h in hosts):
        return make_result('REJECT', reason='LOOPBACK_POLICY_ON_PUBLIC_HOST')
    pages: dict[str, bytes] = {}
    groups = lanes(hosts, resolver)

    def lane(group: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Returns: els registres dels hosts del carril, recollits en sèrie amb una sola separació compartida."""
        p = Pacer(policy, sleep)
        return [safe_work(h, p) for h in group]

    def safe_work(h: dict[str, Any], p: Pacer) -> dict[str, Any]:
        """C-192-01: un error inesperat d'un host queda al seu registre (COLLECTOR_ERROR) i no atura el carril ni el tram.
        Returns: el registre del host."""
        try:
            return work(h, pages, policy, sleep=sleep, getter=getter, edge_pacer=p)
        except Exception as e:  # noqa: BLE001 - aïllament per host, l'error queda registrat
            return {'host': h['host'], 'osm': h.get('osm'), 'name': h.get('name'), 'unit': h.get('unit'), 'requests': [], 'pages': {},
                    'attempts': [], 'host_used': None, 'mode': CONTRACT, 'robots': 'COLLECTOR_ERROR', 'error': err(e), 'finished': now()}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        done = {r['host']: r for g in ex.map(lane, groups) for r in g}
    res = [done[h['host']] for h in hosts]
    forbidden = [q for r in res for q in r['requests'] if q.get('skipped') == 'E08_NO_CART_ACCOUNT_PAYMENT']
    report = {'hosts': len(hosts), 'results': res, 'at': now(), 'complete': True, 'collector': CONTRACT, 'run': run_id,
              'min_gap_s': policy.min_gap_s, 'attempt_offsets_s': list(policy.attempt_offsets_s), 'methods': ['GET'],
              'pacing': 'C-187-03: un carril per vora de xarxa /24, separació compartida'}
    sha = write_custody(Path(out_tar), report, pages)
    summary = {'run': run_id, 'hosts': len(res), 'custody': str(out_tar), 'custody_sha256': sha, 'pages': len(pages),
               'robots': {k: sum(1 for r in res if r.get('robots') == k) for k in sorted({str(r.get('robots')) for r in res})},
               'with_product': sum(1 for r in res if r.get('products')), 'parked': sum(1 for r in res if r.get('parked')),
               'requests': sum(1 for r in res for q in r['requests'] if 'http' in q), 'refused_e08': len(forbidden),
               'lanes': len(groups), 'largest_lane': max(len(g) for g in groups),
               'collector_errors': sum(1 for r in res if r.get('robots') == 'COLLECTOR_ERROR')}
    return make_result('SUCCESS', data=summary)


def main(argv: list[str] | None = None) -> int:
    """CLI: `python -m tools.fitxes_recollida hosts.json --out custodia.tar [--run-id ID]`. Només hosts HTTPS públics."""
    ap = argparse.ArgumentParser(prog='tools.fitxes_recollida', description=__doc__.splitlines()[0])
    ap.add_argument('hosts', help='JSON amb una llista de {host, home?, osm?, name?, unit?}')
    ap.add_argument('--out', required=True, help='tar de custòdia de sortida')
    ap.add_argument('--run-id', default='')
    ap.add_argument('--workers', type=int, default=12)
    ap.add_argument('--min-gap', type=float, default=Policy.min_gap_s, help='C-203-02: separació mínima entre peticions al mateix domini (s)')
    ap.add_argument('--brand-page', default='', help='C-215-56: marca de què es llegeix la pàgina si la botiga no publica cap mapa de fitxes')
    a = ap.parse_args(argv)
    r = run(json.loads(Path(a.hosts).read_text(encoding='utf-8')), a.out, run_id=a.run_id, workers=a.workers,
            policy=dataclasses.replace(Policy(), min_gap_s=a.min_gap, brand_page=a.brand_page))
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0 if r['status'] == 'SUCCESS' else 1


if __name__ == '__main__':  # pragma: no cover
    sys.exit(main())
