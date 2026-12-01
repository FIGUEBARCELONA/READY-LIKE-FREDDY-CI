"""Eina F4 de la descoberta v2: bola de neu d'enllaços (N-22, contracte RLF-F4-SNOWBALL/1.0, D-111-06, D-140-01).

Parteix de botigues confirmades i en segueix els enllaços sortints cap a altres llocs. Una botiga és confirmada si el
prefiltre N-19 dona PASSA sobre la seva pàgina d'inici real (custodiada a les recollides S01–S12 o llegida en aquesta
execució); no és una validació S01–S12. De cada host es llegeix la pàgina d'inici i, com a màxim, dues pàgines del mateix
lloc que l'enllaç o el text presenten com a socis o enllaços (partners, links, liens, enlaces…). Cada domini extern nou és
un candidat amb l'enllaç i la pàgina d'origen (URL i SHA-256). Després es llegeix la pàgina d'inici de cada candidat nou
i es passa pel prefiltre; els que donen PASSA alimenten la ronda següent, fins a la ronda 3 o el pressupost de hosts.

Accés (§3.3.19, §5.4): robots.txt fail-closed a cada host, ritme per host, 401/403/429 atura el domini (`DomainGuard`).
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import re
import sys
import tarfile
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from projects.rlf_suppliers_eu27 import robots  # noqa: E402
from shared.rlf_core.exit_contract import make_result  # noqa: E402
from tools import f1_hosts as f1, f2_directories as f2, prefilter as pf  # noqa: E402

CONTRACT = 'RLF-F4-SNOWBALL/1.0'
BASE_DIR = Path('data/sources/f4_snowball')
CUSTODY_RECORD = Path('data/custody/ingest_lot140_f4_snowball.json')
COLLECTIONS = ('lot107_collect', 'lot108_collect', 'lot109_collect', 'lot110_collect')
S01_S12_DIR = Path('data/sources/s01_s12')
STOP_STATUSES = (401, 403, 429)
MAX_ROUND = 3
MAX_HOSTS = 800
MAX_PARTNER_PAGES = 2
# Etiquetes de plataformes i serveis tècnics que no són botigues (s'afegeixen a les exclusions de F2).
PLATFORM_LABELS = frozenset({
    'shopify', 'myshopify', 'typeform', 'calendly', 'wa', 'codepen', 'eepurl', 'mailchimp', 'list-manage', 'teamtailor',
    'googleusercontent', 'share', 'trustpilot', 'paytrail', 'klarna', 'stripe', 'paypal', 'mycashflow', 'norce', 'webnode',
    'gls-group', 'dhl', 'postnord', 'ups', 'dpd', 'iubenda', 'cookiebot', 'cookiedatabase', 'onetrust', 'hotjar', 'cdn',
    'jsdelivr', 'unpkg', 'fontawesome', 'fonts', 'gravatar', 'recaptcha', 'hcaptcha', 'zendesk', 'intercom', 'tawk',
    'woocommerce', 'prestashop', 'magento', 'shoptet', 'wisecode', 'deboeck', 'floydworx'})
PARTNER = re.compile(r'(?i)partner|blogroll|webring|link-?tips|links?\b|freunde|friends|liens|enlaces|amigos|collega|kumppan|'
                     r'yhteisty|samarbe|samenwerk|empfehl|recommend|aanbevol|consigli|zaprzyja|spolupr|partnerid')
FIELDS = ('domain_key', 'host', 'tld', 'country_hint', 'round', 'source_host', 'source_url', 'source_sha256', 'example_url',
          'anchor_text', 'links_n', 'verdict', 'missing', 'home_sha256')
Fetcher = Callable[[str], tuple[int, bytes]]


def confirmed_seeds(root: str | Path = '.') -> list[dict[str, Any]]:
    """Args: arrel. Returns: botigues confirmades (prefiltre PASSA sobre la pàgina d'inici custodiada), ordenades pel host,
    amb la recollida, l'URL i el SHA-256 de la pàgina."""
    from tools import s01_s12_dossiers as sd  # import tardà: el runner no el necessita
    terms = pf._terms(root)
    seeds: dict[str, dict[str, Any]] = {}
    for name in COLLECTIONS:
        col = sd.Collection(Path(root) / S01_S12_DIR / name / 'collect.tar')
        for r in col.report['results']:
            sha = (r.get('pages') or {}).get('home')
            raw = col.page(sha) if sha else None
            if raw is None or r['host'] in seeds:
                continue
            if pf.decide(pf.analyze(raw, r['host'], terms))['verdict'] == 'PASSA':
                url = next((q.get('final_url') or q['url'] for q in r['requests'] if q.get('kind') == 'home'), f"https://{r['host']}/")
                seeds[r['host']] = {'host': r['host'], 'url': url, 'home_sha256': sha, 'collection': name,
                                    'country': (r.get('unit') or '|').split('|')[0]}
    return [seeds[h] for h in sorted(seeds)]


def known_domains(root: str | Path = '.') -> list[str]:
    """Args: arrel. Returns: dominis registrables ja coneguts per F1, F2, F3 (enllaços) i les recollides S01–S12, ordenats."""
    root = Path(root)
    known: set[str] = set()
    for p in sorted((root / f1.BASE_DIR).glob('*/candidates_*.csv.gz')) + sorted((root / f1.BASE_DIR).glob('*/generic/*.csv.gz')):
        known.update(r['domain_key'] for r in f1.read_candidates(p))
    for p in sorted((root / f2.BASE_DIR).glob('*/candidates.csv.gz')) + sorted((root / 'data/sources/f3_registers').glob('*/links.csv.gz')):
        known.update(r['domain_key'] for r in f1.read_candidates(p))
    from tools import s01_s12_dossiers as sd  # import tardà: el runner no el necessita
    for name in COLLECTIONS:
        for r in sd.Collection(root / S01_S12_DIR / name / 'collect.tar').report['results']:
            d, _ = f2.registrable(r['host'])
            if d:
                known.add(d)
    return sorted(known)


def partner_pages(raw: bytes, page_url: str) -> list[str]:
    """Args: pàgina i URL. Returns: fins a dues URL del mateix domini registrable que l'enllaç o el text presenten com a
    pàgina de socis o d'enllaços, en ordre d'aparició."""
    own, _ = f2.registrable(urlsplit(page_url).hostname or '')
    out: list[str] = []
    for url, text in f2.extract_links(raw, page_url):
        d, _ = f2.registrable((urlsplit(url).hostname or '').lower())
        path = urlsplit(url).path
        if d == own and url.startswith('https://') and (PARTNER.search(path) or PARTNER.search(text or '')) and url not in out:
            out.append(url.split('#')[0])
        if len(out) >= MAX_PARTNER_PAGES:
            break
    return out


def outbound(raw: bytes, page_url: str, page_sha: str, source_host: str, rnd: int) -> list[dict[str, Any]]:
    """Args: pàgina, URL, SHA-256, host d'origen i ronda del candidat. Returns: candidats externs (extracció de F2 sense
    xarxes, mercats ni plataformes tècniques), amb l'enllaç i la pàgina d'origen."""
    out = []
    for c in f2.candidates_from_page(raw, {'id': f'F4:{source_host}', 'country': '', 'city': ''}, page_url, page_sha):
        _, label = f2.registrable(c['host'])
        if label in PLATFORM_LABELS:
            continue
        out.append({'domain_key': c['domain_key'], 'host': c['host'], 'tld': c['tld'], 'country_hint': c['country_hint'], 'round': rnd,
                    'source_host': source_host, 'source_url': page_url, 'source_sha256': page_sha, 'example_url': c['example_url'],
                    'anchor_text': c['anchor_text'], 'links_n': c['links_n']})
    return out


def _get(url: str, fetcher: Fetcher, throttle: Any, guard: Any) -> dict[str, Any]:
    """Args: URL, fetcher, ritme i registre d'aturades. Returns: resultat de la petició (robots fail-closed, aturada en
    401/403/429) amb la pàgina si és HTML."""
    host = (urlsplit(url).hostname or '').lower()
    if guard is not None and guard.is_parked(host):
        return {'url': url, 'outcome': 'DOMINI_ATURAT'}
    if throttle is not None:
        throttle.wait(host)
    rb = robots.check_allowed(url, fetcher)
    if rb['status'] != 'SUCCESS' or not rb['data']['allowed']:
        return {'url': url, 'outcome': 'ACCES_NO_PERMES', 'robots': (rb['data'] or {}).get('reason', rb['reason'])}
    if throttle is not None:
        throttle.wait(host)
    try:
        status, body = fetcher(url)
    except (OSError, ValueError) as error:
        return {'url': url, 'outcome': 'ERROR_XARXA', 'error': type(error).__name__}
    if status in STOP_STATUSES:
        if guard is not None:
            guard.observe(host, status)
        return {'url': url, 'outcome': 'DOMINI_ATURAT', 'http_status': status}
    head = body[:4096].lower()
    if status != 200 or (b'<html' not in head and b'<!doctype html' not in head):
        return {'url': url, 'outcome': 'SENSE_PAGINA_HTML', 'http_status': status, 'bytes': len(body)}
    body = body[:pf.MAX_BYTES]
    return {'url': url, 'outcome': 'LLEGIDA', 'http_status': status, 'sha256': hashlib.sha256(body).hexdigest(), 'body': body}


def snowball(seeds: list[dict[str, Any]], known: set[str], fetcher: Fetcher, terms: list[tuple[str, str]], *, throttle: Any = None,
             guard: Any = None, max_round: int = MAX_ROUND, max_hosts: int = MAX_HOSTS) -> dict[str, Any]:
    """Args: botigues confirmades, dominis ja coneguts, fetcher (URL → (codi, bytes)), termes del prefiltre, ritme, registre
    d'aturades, ronda màxima i pressupost de hosts. Returns: {'hosts': registre per host, 'pages': {sha: bytes},
    'candidates': candidats nous amb origen i veredicte, 'skipped_known': recompte de dominis ja coneguts}."""
    pages: dict[str, bytes] = {}
    hosts: list[dict[str, Any]] = []
    cands: dict[str, dict[str, Any]] = {}
    skipped = 0
    queue: list[tuple[int, str, str]] = [(0, s['host'], f"https://{s['host']}/") for s in seeds]
    seen = {f2.registrable(s['host'])[0] for s in seeds}
    i = 0
    while i < len(queue) and len(hosts) < max_hosts:
        rnd, host, url = queue[i]
        i += 1
        rec: dict[str, Any] = {'host': host, 'round': rnd, 'requests': []}
        home = _get(url, fetcher, throttle, guard)
        rec['requests'].append({k: v for k, v in home.items() if k != 'body'})
        verdict = {'verdict': home['outcome'], 'missing': []}
        if home['outcome'] == 'LLEGIDA':
            pages[home['sha256']] = home['body']
            verdict = pf.decide(pf.analyze(home['body'], host, terms))
            rec['home_sha256'] = home['sha256']
        rec['verdict'], rec['missing'] = verdict['verdict'], verdict['missing']
        if rnd > 0 and f2.registrable(host)[0] in cands:
            c = cands[f2.registrable(host)[0]]
            c['verdict'], c['missing'], c['home_sha256'] = rec['verdict'], ';'.join(rec['missing']), rec.get('home_sha256', '')
        hosts.append(rec)
        if verdict['verdict'] != 'PASSA' or rnd >= max_round or home['outcome'] != 'LLEGIDA':
            continue
        sources = [(home['url'], home['sha256'], home['body'])]
        for purl in partner_pages(home['body'], home['url']):
            p = _get(purl, fetcher, throttle, guard)
            rec['requests'].append({k: v for k, v in p.items() if k != 'body'})
            if p['outcome'] == 'LLEGIDA':
                pages[p['sha256']] = p['body']
                sources.append((purl, p['sha256'], p['body']))
        for purl, sha, body in sources:
            for c in outbound(body, purl, sha, host, rnd + 1):
                d = c['domain_key']
                if d in known:
                    skipped += 1
                    continue
                if d in cands:
                    cands[d]['links_n'] += c['links_n']
                    continue
                if d in seen:
                    continue
                seen.add(d)
                cands[d] = {**c, 'verdict': 'NO_LLEGIT', 'missing': '', 'home_sha256': ''}
                queue.append((rnd + 1, c['host'], f"https://{c['host']}/"))
    return {'hosts': hosts, 'pages': pages, 'candidates': [cands[k] for k in sorted(cands)], 'skipped_known': skipped,
            'budget_exhausted': i < len(queue)}


def write_inputs(root: str | Path, dest: str | Path) -> dict[str, Any]:
    """Args: arrel i carpeta de destí. Returns: resum de l'entrada escrita (`seeds.json`, botigues confirmades). La llista de
    dominis coneguts no surt de l'arbre: es fa servir després, a `split_new`."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    seeds = confirmed_seeds(root)
    (dest / 'seeds.json').write_text(json.dumps({'contract': CONTRACT, 'rule': 'prefiltre PASSA sobre la pàgina d’inici custodiada',
                                                  'seeds': seeds}, ensure_ascii=False, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    return {'seeds': len(seeds)}


def read_seeds(d: str | Path) -> list[dict[str, Any]]:
    """Args: carpeta d'entrades. Returns: llavors (botigues confirmades)."""
    return json.loads((Path(d) / 'seeds.json').read_text(encoding='utf-8'))['seeds']


def _gz_lines(path: Path) -> list[str]:
    """Args: fitxer de text gzip. Returns: línies no buides."""
    return gzip.decompress(path.read_bytes()).decode('utf-8').split()


def split_new(root: str | Path, run: str) -> dict[str, Any]:
    """Args: arrel i execució. Returns: resum de `known/`: dominis coneguts a l'arbre en aquest moment (F1, F2, F3 i
    recollides S01–S12) i `new_candidates.csv.gz`, els candidats de l'execució que no hi són."""
    d = Path(root) / BASE_DIR / run
    k = d / 'known'
    k.mkdir(parents=True, exist_ok=True)
    known = known_domains(root)
    with open(k / 'known_domains.txt.gz', 'wb') as raw, gzip.GzipFile(filename='', fileobj=raw, mode='wb', mtime=0) as gz:
        gz.write(('\n'.join(known) + '\n').encode('utf-8'))
    ks = set(known)
    rows = f1.read_candidates(d / 'candidates.csv.gz')
    new = [r for r in rows if r['domain_key'] not in ks]
    sha = _write_rows(k / 'new_candidates.csv.gz', new)
    verdicts: dict[str, int] = {}
    for r in new:
        verdicts[r['verdict']] = verdicts.get(r['verdict'], 0) + 1
    km = {'contract': CONTRACT, 'run': run, 'known_domains': len(known), 'candidates': len(rows), 'new_candidates': len(new),
          'new_verdicts': dict(sorted(verdicts.items())), 'files': {'known_domains.txt.gz': hashlib.sha256((k / 'known_domains.txt.gz').read_bytes()).hexdigest(),
                                                                       'new_candidates.csv.gz': sha}}
    (k / 'known_manifest.json').write_text(json.dumps(km, ensure_ascii=False, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    return km


def _write_rows(path: Path, rows: list[dict[str, Any]]) -> str:
    """Args: destí i files de candidats. Returns: SHA-256 del CSV.gz reproduïble escrit."""
    sbuf = io.StringIO()
    w = csv.DictWriter(sbuf, fieldnames=FIELDS, lineterminator='\n')
    w.writeheader()
    w.writerows(rows)
    gz = io.BytesIO()
    with gzip.GzipFile(filename='', mode='wb', fileobj=gz, mtime=0, compresslevel=9) as g:
        g.write(sbuf.getvalue().encode('utf-8'))
    path.write_bytes(gz.getvalue())
    return hashlib.sha256(gz.getvalue()).hexdigest()


def write_outputs(out_dir: str | Path, result: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
    """Args: carpeta, resultat de `snowball` i metadades. Returns: manifest amb els SHA-256 de `pages.tar` (reproduïble) i de
    `candidates.csv.gz`, el registre de hosts i els recomptes."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w', format=tarfile.PAX_FORMAT) as t:
        for sha in sorted(result['pages']):
            info = tarfile.TarInfo(f'pages/{sha}')
            info.size, info.mtime, info.mode = len(result['pages'][sha]), 0, 0o644
            t.addfile(info, io.BytesIO(result['pages'][sha]))
    (out / 'pages.tar').write_bytes(buf.getvalue())
    cand_sha = _write_rows(out / 'candidates.csv.gz', result['candidates'])
    verdicts: dict[str, int] = {}
    for c in result['candidates']:
        verdicts[c['verdict']] = verdicts.get(c['verdict'], 0) + 1
    man = {'contract': CONTRACT, **meta, 'hosts': result['hosts'], 'pages': len(result['pages']), 'candidates': len(result['candidates']),
           'skipped_known': result['skipped_known'], 'budget_exhausted': result['budget_exhausted'],
           'candidate_verdicts': dict(sorted(verdicts.items())),
           'by_round': {str(r): sum(1 for c in result['candidates'] if c['round'] == r) for r in range(1, MAX_ROUND + 1)},
           'files': {'pages.tar': hashlib.sha256(buf.getvalue()).hexdigest(), 'candidates.csv.gz': cand_sha}}
    (out / 'manifest.json').write_text(json.dumps(man, ensure_ascii=False, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    return man


def check(root: str | Path = '.', run: str | None = None) -> dict[str, Any]:
    """Args: arrel i execució (per defecte, la darrera `run_*`). Returns: SUCCESS si els fitxers casen amb el manifest i la
    custòdia, cada candidat surt de la seva pàgina d'origen custodiada i el seu veredicte es torna a calcular igual sobre la
    seva pàgina d'inici, i la separació entre candidats nous i coneguts (`known/`) es refà igual; HOLD sense execució; REJECT
    amb les troballes."""
    root = Path(root)
    base = root / BASE_DIR
    runs = sorted(p.name for p in base.iterdir() if p.is_dir() and p.name.startswith('run_')) if base.is_dir() else []
    if not runs:
        return make_result('HOLD', reason='NO_F4_RUN_YET')
    d = base / (run or runs[-1])
    try:
        man = json.loads((d / 'manifest.json').read_text(encoding='utf-8'))
        seeds = read_seeds(d / 'inputs')
        km = json.loads((d / 'known' / 'known_manifest.json').read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError) as exc:
        return make_result('REJECT', reason='MANIFEST_UNREADABLE', meta={'error': type(exc).__name__})
    findings: list[str] = []
    for name, sha in man.get('files', {}).items():
        if not (d / name).is_file() or hashlib.sha256((d / name).read_bytes()).hexdigest() != sha:
            findings.append(f'SHA_{name}')
    rec_path = root / CUSTODY_RECORD
    if rec_path.is_file():
        rec = {i['dest']: i['sha256'] for i in json.loads(rec_path.read_text(encoding='utf-8'))['items']}
        for f in sorted(p for p in d.rglob('*') if p.is_file() and p.parent.name != 'known'):
            if rec.get(f.relative_to(root).as_posix()) != hashlib.sha256(f.read_bytes()).hexdigest():
                findings.append(f'FORA_DE_CUSTODIA_{f.relative_to(d).as_posix()}')
    else:
        findings.append('SENSE_REGISTRE_DE_CUSTODIA')
    if findings:
        return make_result('REJECT', reason='F4_CUSTODY_INVALID', meta={'findings': findings})
    with tarfile.open(d / 'pages.tar') as t:
        pages = {m.name.removeprefix('pages/'): t.extractfile(m).read() for m in t.getmembers() if m.isfile()}
    for sha, raw in pages.items():
        if hashlib.sha256(raw).hexdigest() != sha:
            findings.append(f'PAGINA_SHA_{sha[:12]}')
    rows = f1.read_candidates(d / 'candidates.csv.gz')
    if len(rows) != man.get('candidates'):
        findings.append('RECOMPTE_CANDIDATS')
    terms = [tuple(t) for t in man['terms']] if man.get('terms') else pf._terms(root)  # termes desats per l'execució
    extracted: dict[tuple[str, str], set[str]] = {}
    for r in rows:
        key = (r['source_sha256'], r['source_url'])
        raw = pages.get(r['source_sha256'])
        if raw is None:
            findings.append(f'SENSE_PAGINA_ORIGEN:{r["domain_key"]}')
            continue
        if key not in extracted:
            extracted[key] = {c['domain_key'] for c in outbound(raw, r['source_url'], r['source_sha256'], r['source_host'], 0)}
        if r['domain_key'] not in extracted[key]:
            findings.append(f'NO_ES_A_LA_PAGINA:{r["domain_key"]}')
        if r['home_sha256']:
            home = pages.get(r['home_sha256'])
            if home is None or pf.decide(pf.analyze(home, r['host'], terms))['verdict'] != r['verdict']:
                findings.append(f'VEREDICTE:{r["domain_key"]}')
    for name, sha in km.get('files', {}).items():
        if hashlib.sha256((d / 'known' / name).read_bytes()).hexdigest() != sha:
            findings.append(f'SHA_known_{name}')
    known = set(_gz_lines(d / 'known' / 'known_domains.txt.gz'))
    if [r for r in rows if r['domain_key'] not in known] != f1.read_candidates(d / 'known' / 'new_candidates.csv.gz'):
        findings.append('NOUS_DIFERENTS')
    data = {'run': d.name, 'seeds': len(seeds), 'new_candidates': km.get('new_candidates'), 'new_verdicts': km.get('new_verdicts'), 'hosts': len(man.get('hosts') or []), 'pages': len(pages), 'candidates': len(rows),
            'candidate_verdicts': man.get('candidate_verdicts'), 'by_round': man.get('by_round'), 'skipped_known': man.get('skipped_known')}
    if findings:
        return make_result('REJECT', reason='F4_SNOWBALL_INVALID', meta={'findings': findings[:50], **data})
    return make_result('SUCCESS', data=data)
