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

import base64
import gzip
import hashlib
import html
import json
import re
import tarfile
from pathlib import Path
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


def _b32sha1(data: bytes) -> str:
    """Args: bytes. Returns: SHA-1 en base32, el format dels digests de Common Crawl."""
    return base64.b32encode(hashlib.sha1(data).digest()).decode()


def warc_digests(member: bytes) -> dict[str, Any]:
    """Args: un registre WARC comprimit (gzip) tal com el retorna la lectura per rang. Returns: URI, digests declarats a la
    capçalera WARC i digests calculats sobre el bloc exacte (`Content-Length`) i sobre el contingut (bloc sense capçaleres HTTP).

    El bloc acaba on diu `Content-Length`; els dos CRLF finals separen registres i no formen part del bloc (C-148-02)."""
    raw = gzip.decompress(member)
    head, _, rest = raw.partition(b'\r\n\r\n')
    fields = {}
    for line in head.decode('utf-8', 'replace').split('\r\n')[1:]:
        k, _, v = line.partition(':')
        fields[k.strip().lower()] = v.strip()
    length = int(fields.get('content-length', '-1'))
    if length < 0 or len(rest) < length:
        raise ValueError('WARC_BLOCK_TRUNCATED')
    block = rest[:length]
    _, sep, payload = block.partition(b'\r\n\r\n')
    return {'target_uri': fields.get('warc-target-uri', ''),
            'payload_digest_header': fields.get('warc-payload-digest', '').removeprefix('sha1:'),
            'block_digest_header': fields.get('warc-block-digest', '').removeprefix('sha1:'),
            'block_sha1_b32': _b32sha1(block), 'payload_sha1_b32': _b32sha1(payload if sep else b'')}


def record_member_name(filename: str, offset: str | int) -> str:
    """Args: fitxer WARC i posició del CDX. Returns: nom del membre al tar de registres custodiat pel runner."""
    return f"records/{filename.replace('/', '_')}@{int(offset)}.warc.gz"


def verify_records(records_tar: str | Path, rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Args: tar de registres WARC custodiat i files de fitxes (amb filename, offset, url i digest del CDX). Returns: una fila
    per fitxa amb els digests recalculats; `digest_ok` = 1 només si el contingut coincideix amb el digest del CDX i amb el de la
    capçalera WARC, el bloc coincideix amb el seu digest declarat i la URI és la de la fitxa."""
    out = []
    with tarfile.open(records_tar) as tf:
        names = set(tf.getnames())
        for r in rows:
            name = record_member_name(r['filename'], r['offset'])
            base = {k: r.get(k, '') for k in ('url', 'timestamp', 'filename', 'offset', 'digest')}
            if name not in names:
                out.append({**base, 'payload_sha1_b32': '', 'block_sha1_b32': '', 'digest_ok': 0, 'error': 'RECORD_ABSENT'})
                continue
            try:
                d = warc_digests(tf.extractfile(name).read())
            except (OSError, EOFError, ValueError) as exc:
                out.append({**base, 'payload_sha1_b32': '', 'block_sha1_b32': '', 'digest_ok': 0, 'error': type(exc).__name__})
                continue
            ok = (d['payload_sha1_b32'] == r.get('digest') == d['payload_digest_header']
                  and d['block_sha1_b32'] == d['block_digest_header'] and d['target_uri'] == r.get('url'))
            out.append({**base, 'payload_sha1_b32': d['payload_sha1_b32'], 'block_sha1_b32': d['block_sha1_b32'],
                        'digest_ok': int(ok), 'error': ''})
    return out
