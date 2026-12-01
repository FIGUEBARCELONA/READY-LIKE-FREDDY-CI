"""Eina F2 de la descoberta v2: directoris i guies (N-20, contracte RLF-F2-CANDIDATES/1.0, D-111-06).

Llegeix les pàgines llavor de `data/sources/f2_seeds/seeds_vN.json` amb un GET de només lectura per pàgina, després de
robots.txt fail-closed (`projects/rlf_suppliers_eu27/robots.py`) i amb el ritme per host de `DomainThrottle`; 401/403/429
atura el domini. De cada pàgina en treu els enllaços cap a altres dominis, descarta xarxes socials, mapes, plataformes de
reserva i mercats (P02), i dona candidats deduplicats pel domini registrable, cadascun amb la pàgina d'origen (URL i SHA-256)
i el text de l'enllaç. La comprovació (`check`) torna a extreure els enllaços de la pàgina custodiada.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import html
import io
import json
import re
import sys
import tarfile
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared.rlf_core.exit_contract import make_result  # noqa: E402
from projects.rlf_suppliers_eu27 import robots  # noqa: E402
from tools import f1_hosts as f1  # noqa: E402

CONTRACT = 'RLF-F2-CANDIDATES/1.0'
SEEDS_DIR = Path('data/sources/f2_seeds')
BASE_DIR = Path('data/sources/f2_candidates')
CUSTODY_RECORD = Path('data/custody/ingest_lot138_f2_candidates.json')
STOP_STATUSES = (401, 403, 429)
MAX_BYTES = 3 * 1024 * 1024
Fetcher = Callable[[str], tuple[int, bytes]]
# Etiqueta registrable (sense TLD) de llocs que no són botigues candidates: xarxes, mapes, reserves, enllaços curts i mercats
# o plataformes P2P (P02 ho prohibeix com a canal de compra).
EXCLUDED_LABELS = frozenset({
    'facebook', 'fb', 'instagram', 'twitter', 'x', 'tiktok', 'youtube', 'youtu', 'pinterest', 'linkedin', 'google', 'goo',
    'apple', 'tripadvisor', 'yelp', 'wikipedia', 'wikimedia', 'booking', 'airbnb', 'whatsapp', 't', 'spotify', 'flickr', 'vimeo',
    'threads', 'snapchat', 'bit', 'linktr', 'tinyurl', 'vinted', 'ebay', 'wallapop', 'etsy', 'amazon', 'depop', 'vestiairecollective',
    'kleinanzeigen', 'leboncoin', 'marktplaats', 'subito', 'milanuncios', 'dba', 'tise', 'sellpy', 'momox', 'zalando',
    'openstreetmap', 'bing', 'here', 'waze', 'telegram', 'mastodon', 'bsky', 'reddit', 'tumblr', 'medium', 'substack',
    'wordpress', 'blogspot', 'jimdo', 'wix', 'squarespace', 'gstatic', 'googleapis', 'doubleclick', 'cloudflare', 'w3'})
_A = re.compile(r'(?is)<a\b[^>]*?\bhref\s*=\s*["\']([^"\']+)["\'][^>]*>(.*?)</a>')
_TAG = re.compile(r'(?s)<[^>]+>')
FIELDS = ('domain_key', 'host', 'tld', 'country_hint', 'example_url', 'anchor_text', 'links_n', 'seed_id', 'seed_country',
          'seed_city', 'source_url', 'source_sha256')


def latest_seeds(root: str | Path = '.') -> Path | None:
    """Args: arrel. Returns: el fitxer de llavors amb la versió major més alta, o None."""
    files = sorted((Path(root) / SEEDS_DIR).glob('seeds_v*.json'), key=lambda p: int(re.sub(r'\D', '', p.stem) or 0))
    return files[-1] if files else None


def registrable(host: str) -> tuple[str, str]:
    """Args: host. Returns: (domini registrable, etiqueta registrable) segons `f1_hosts.split_host`; ('', '') si no n'hi ha."""
    _, reg, suffix = f1.split_host(host)
    return (f'{reg}.{suffix}', reg) if reg else ('', '')


def extract_links(raw: bytes, base_url: str) -> list[tuple[str, str]]:
    """Args: bytes HTML i URL base. Returns: [(URL absoluta http/https, text de l'enllaç)] en l'ordre de la pàgina."""
    s = raw[:MAX_BYTES].decode('utf-8', 'replace')
    out = []
    for href, inner in _A.findall(s):
        url = urljoin(base_url, html.unescape(href.strip()))
        if urlsplit(url).scheme in ('http', 'https'):
            out.append((url, re.sub(r'\s+', ' ', html.unescape(_TAG.sub(' ', inner))).strip()[:120]))
    return out


def candidates_from_page(raw: bytes, seed: dict[str, Any], source_url: str, source_sha256: str) -> list[dict[str, Any]]:
    """Args: pàgina, llavor, URL i SHA-256 de la pàgina. Returns: candidats (un per domini registrable extern i no exclòs)."""
    seed_domain, _ = registrable(urlsplit(source_url).hostname or '')
    acc: dict[str, dict[str, Any]] = {}
    for url, text in extract_links(raw, source_url):
        host = (urlsplit(url).hostname or '').lower().rstrip('.')
        domain, label = registrable(host)
        if not domain or domain == seed_domain or label in EXCLUDED_LABELS:
            continue
        c = acc.get(domain)
        if c is None:
            tld = domain.rsplit('.', 1)[-1]
            acc[domain] = {'domain_key': domain, 'host': host, 'tld': tld, 'country_hint': f1.CC_OF_TLD.get(tld, 'EU' if tld == 'eu' else 'GENERIC'),
                           'example_url': url, 'anchor_text': text, 'links_n': 1, 'seed_id': seed['id'], 'seed_country': seed['country'],
                           'seed_city': seed['city'], 'source_url': source_url, 'source_sha256': source_sha256}
        else:
            c['links_n'] += 1
            if not c['anchor_text'] and text:
                c['anchor_text'] = text
    return [acc[k] for k in sorted(acc)]


def collect(seeds: list[dict[str, Any]], fetcher: Fetcher, *, throttle: Any = None, guard: Any = None) -> dict[str, Any]:
    """Args: llavors, fetcher (URL → (codi, bytes); OSError en error de xarxa), ritme i registre d'aturades opcionals. Returns:
    {'requests': registre de cada petició, 'pages': {sha256: bytes}, 'candidates': candidats deduplicats entre llavors}."""
    requests: list[dict[str, Any]] = []
    pages: dict[str, bytes] = {}
    merged: dict[str, dict[str, Any]] = {}
    for seed in seeds:
        url = seed['url']
        host = (urlsplit(url).hostname or '').lower()
        rec: dict[str, Any] = {'seed_id': seed['id'], 'url': url}
        if guard is not None and guard.is_parked(host):
            requests.append({**rec, 'outcome': 'DOMINI_ATURAT'})
            continue
        if throttle is not None:
            throttle.wait(host)
        rb = robots.check_allowed(url, fetcher)
        if rb['status'] != 'SUCCESS' or not rb['data']['allowed']:
            requests.append({**rec, 'outcome': 'ACCES_NO_PERMES', 'robots': (rb['data'] or {}).get('reason', rb['reason'])})
            continue
        if throttle is not None:
            throttle.wait(host)
        try:
            status, body = fetcher(url)
        except (OSError, ValueError) as error:
            requests.append({**rec, 'outcome': 'ERROR_XARXA', 'error': type(error).__name__})
            continue
        if status in STOP_STATUSES:
            if guard is not None:
                guard.observe(host, status)
            requests.append({**rec, 'outcome': 'DOMINI_ATURAT', 'http_status': status})
            continue
        if status != 200 or b'<html' not in body[:4096].lower() and b'<!doctype html' not in body[:4096].lower():
            requests.append({**rec, 'outcome': 'SENSE_PAGINA_HTML', 'http_status': status, 'bytes': len(body)})
            continue
        body = body[:MAX_BYTES]
        sha = hashlib.sha256(body).hexdigest()
        pages[sha] = body
        found = candidates_from_page(body, seed, url, sha)
        requests.append({**rec, 'outcome': 'LLEGIDA', 'http_status': status, 'bytes': len(body), 'sha256': sha, 'candidates': len(found)})
        for c in found:
            if c['domain_key'] not in merged:
                merged[c['domain_key']] = c
            else:
                merged[c['domain_key']]['links_n'] += c['links_n']
    return {'requests': requests, 'pages': pages, 'candidates': [merged[k] for k in sorted(merged)]}


def write_outputs(out_dir: Path, result: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
    """Args: carpeta, resultat de `collect` i metadades. Returns: manifest escrit amb els SHA-256 de `pages.tar` (pàgines
    adreçades pel seu SHA-256, tar reproduïble) i de `candidates.csv.gz`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w', format=tarfile.PAX_FORMAT) as t:
        for sha in sorted(result['pages']):
            info = tarfile.TarInfo(f'pages/{sha}')
            info.size, info.mtime, info.mode = len(result['pages'][sha]), 0, 0o644
            t.addfile(info, io.BytesIO(result['pages'][sha]))
    (out_dir / 'pages.tar').write_bytes(buf.getvalue())
    sbuf = io.StringIO()
    w = csv.DictWriter(sbuf, fieldnames=FIELDS, lineterminator='\n')
    w.writeheader()
    w.writerows(result['candidates'])
    gz = io.BytesIO()
    with gzip.GzipFile(filename='', mode='wb', fileobj=gz, mtime=0, compresslevel=9) as g:
        g.write(sbuf.getvalue().encode('utf-8'))
    (out_dir / 'candidates.csv.gz').write_bytes(gz.getvalue())
    man = {'contract': CONTRACT, **meta, 'requests': result['requests'], 'pages': len(result['pages']),
           'candidates': len(result['candidates']),
           'files': {'pages.tar': hashlib.sha256(buf.getvalue()).hexdigest(), 'candidates.csv.gz': hashlib.sha256(gz.getvalue()).hexdigest()}}
    (out_dir / 'manifest.json').write_text(json.dumps(man, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    return man


def check(root: str | Path = '.', run: str | None = None) -> dict[str, Any]:
    """Args: arrel i execució (per defecte, la darrera). Returns: SUCCESS si `pages.tar` i `candidates.csv.gz` casen amb el
    manifest i el registre de custòdia, cada candidat té la pàgina d'origen al tar amb el seu SHA-256 i la reextracció
    d'aquella pàgina dona el mateix domini; HOLD si no hi ha cap execució; REJECT amb les troballes altrament."""
    root = Path(root)
    base = root / BASE_DIR
    runs = sorted(p.name for p in base.iterdir() if p.is_dir()) if base.is_dir() else []
    if not runs:
        return make_result('HOLD', reason='NO_F2_RUN_YET')
    d = base / (run or runs[-1])
    try:
        man = json.loads((d / 'manifest.json').read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return make_result('REJECT', reason='MANIFEST_UNREADABLE', meta={'error': type(exc).__name__})
    findings: list[str] = []
    for name, sha in (man.get('files') or {}).items():
        if not (d / name).is_file() or hashlib.sha256((d / name).read_bytes()).hexdigest() != sha:
            findings.append(f'SHA_{name}')
    rec_path = root / CUSTODY_RECORD
    if rec_path.is_file():
        rec = {i['dest']: i['sha256'] for i in json.loads(rec_path.read_text(encoding='utf-8'))['items']}
        for f in sorted(d.iterdir()):
            if rec.get(f.relative_to(root).as_posix()) != hashlib.sha256(f.read_bytes()).hexdigest():
                findings.append(f'FORA_DE_CUSTODIA_{f.name}')
    else:
        findings.append('SENSE_REGISTRE_DE_CUSTODIA')
    if findings:
        return make_result('REJECT', reason='F2_CUSTODY_INVALID', meta={'findings': findings})
    with tarfile.open(d / 'pages.tar') as t:
        pages = {m.name.removeprefix('pages/'): t.extractfile(m).read() for m in t.getmembers() if m.isfile()}
    with gzip.open(d / 'candidates.csv.gz', 'rt', encoding='utf-8', newline='') as f:
        rows = list(csv.DictReader(f))
    if len(rows) != man.get('candidates'):
        findings.append('RECOMPTE_CANDIDATS')
    rebuilt: dict[str, set[str]] = {}
    for sha, raw in pages.items():
        if hashlib.sha256(raw).hexdigest() != sha:
            findings.append(f'PAGINA_SHA_{sha[:12]}')
    for r in rows:
        raw = pages.get(r['source_sha256'])
        if raw is None:
            findings.append(f'SENSE_PAGINA_ORIGEN:{r["domain_key"]}')
            continue
        key = (r['source_sha256'], r['source_url'])
        if key not in rebuilt:
            seed = {'id': r['seed_id'], 'country': r['seed_country'], 'city': r['seed_city']}
            rebuilt[key] = {c['domain_key'] for c in candidates_from_page(raw, seed, r['source_url'], r['source_sha256'])}
        if r['domain_key'] not in rebuilt[key]:
            findings.append(f'NO_ES_A_LA_PAGINA:{r["domain_key"]}')
    data = {'run': d.name, 'seeds': len(man.get('requests') or []), 'pages': len(pages), 'candidates': len(rows),
            'outcomes': {o: sum(1 for q in man.get('requests') or [] if q.get('outcome') == o)
                         for o in sorted({q.get('outcome') for q in man.get('requests') or []})}}
    if findings:
        return make_result('REJECT', reason='F2_CANDIDATES_INVALID', meta={'findings': findings[:50], **data})
    return make_result('SUCCESS', data=data)
