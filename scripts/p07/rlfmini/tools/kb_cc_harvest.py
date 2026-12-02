"""P-07: fitxes de producte oficials de Fred Perry a partir de les còpies públiques de Common Crawl (contracte
RLF-KB-CC-HARVEST/1.0, §3.6, §3.6.9, D-148-01).

Canal: l'índex CDX i els fitxers WARC públics de Common Crawl (dades obertes, sense registre ni cost, ús massiu permès per
les condicions de Common Crawl). Mai s'accedeix als servidors de fredperry.com (§5 dels cànons). Cada fitxa porta la
procedència completa (rastreig, fitxer WARC, posició, longitud i digest SHA-1 del contingut que publica Common Crawl), de
manera que qualsevol pot tornar a obtenir exactament els mateixos bytes de Common Crawl i comprovar-los.

L'analitzador només llegeix fets estructurats de la pàgina (JSON-LD `Product`, metadades `og:` i `product:`): nom, codi
(`sku`/`mpn`), color, material, categoria, preu i moneda, i les URL d'imatge declarades. No copia textos descriptius. Les
imatges de la marca no es baixen (P08 i D-111-08/09/10: només fotos reals amb drets regularitzats).
"""
from __future__ import annotations

import html
import json
import re
from typing import Any
from urllib.parse import urlsplit

CONTRACT = 'RLF-KB-CC-HARVEST/1.0'
CRAWLS = ('CC-MAIN-2025-18', 'CC-MAIN-2024-33', 'CC-MAIN-2023-50', 'CC-MAIN-2022-49', 'CC-MAIN-2021-49', 'CC-MAIN-2020-50',
          'CC-MAIN-2019-51', 'CC-MAIN-2018-51')
URL_PATTERNS = ('www.fredperry.com/*',)
MAX_FETCH_PER_CRAWL = 8000
_JSONLD = re.compile(r'(?is)<script[^>]+type\s*=\s*["\']application/ld\+json["\'][^>]*>(.*?)</script>')
_META = re.compile(r'(?is)<meta[^>]+(?:property|name)\s*=\s*["\']([^"\']+)["\'][^>]+content\s*=\s*["\']([^"\']*)["\']')
_CODE = re.compile(r'\b([A-Z]{1,3}\d{2,5})(?:[-_ ]([A-Z0-9]{2,4}))?\b')


def candidate_url(url: str) -> bool:
    """Args: URL d'un registre CDX. Returns: si és una pàgina HTML que pot ser una fitxa de producte (camí acabat en .html,
    sense paràmetres de cerca, de compte ni de cistella)."""
    p = urlsplit(url)
    path = p.path.lower()
    if not path.endswith('.html') or p.query:
        return False
    return not any(x in path for x in ('/checkout', '/customer', '/cart', '/search', '/catalogsearch', '/account', '/wishlist'))


def _walk(obj: Any) -> list[dict[str, Any]]:
    out = []
    if isinstance(obj, dict):
        if str(obj.get('@type', '')).lower() in ('product', 'productgroup'):
            out.append(obj)
        for v in obj.values():
            out += _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            out += _walk(v)
    return out


def _text(v: Any) -> str:
    if isinstance(v, dict):
        v = v.get('name') or v.get('@id') or ''
    if isinstance(v, list):
        v = ', '.join(_text(x) for x in v)
    return html.unescape(str(v or '')).strip()


def parse_product(raw: bytes, url: str) -> dict[str, Any] | None:
    """Args: bytes HTML i URL. Returns: fets estructurats de la fitxa (o None si la pàgina no declara cap producte)."""
    s = raw[:4_000_000].decode('utf-8', 'replace')
    prods: list[dict[str, Any]] = []
    for block in _JSONLD.findall(s):
        try:
            prods += _walk(json.loads(html.unescape(block.strip())))
        except (json.JSONDecodeError, ValueError):
            continue
    meta = {k.lower(): html.unescape(v) for k, v in _META.findall(s)}
    if not prods and meta.get('og:type', '').lower() not in ('product', 'og:product'):
        return None
    p = prods[0] if prods else {}
    offers = p.get('offers') or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    images = p.get('image') or meta.get('og:image') or []
    if isinstance(images, str):
        images = [images]
    sku = _text(p.get('sku')) or _text(p.get('mpn')) or meta.get('product:retailer_item_id', '')
    name = _text(p.get('name')) or meta.get('og:title', '')
    code = _CODE.search(sku.upper()) or _CODE.search(urlsplit(url).path.upper().replace('/', ' '))
    return {'url': url, 'name': name[:200], 'sku': sku[:80], 'style_code': code.group(1) if code else '',
            'colour_code': (code.group(2) or '') if code else '', 'colour': _text(p.get('color'))[:80] or meta.get('product:color', '')[:80],
            'material': _text(p.get('material'))[:120], 'category': _text(p.get('category'))[:120],
            'brand': _text(p.get('brand')) or meta.get('product:brand', ''), 'gtin': _text(p.get('gtin13') or p.get('gtin'))[:20],
            'price': _text(offers.get('price') if isinstance(offers, dict) else '') or meta.get('product:price:amount', ''),
            'currency': _text(offers.get('priceCurrency') if isinstance(offers, dict) else '') or meta.get('product:price:currency', ''),
            'image_urls': ';'.join(str(i) for i in images[:6] if isinstance(i, str)), 'jsonld': bool(prods)}
