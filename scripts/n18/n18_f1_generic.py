"""N-18 (RLF, lot 136): F1 candidates on generic TLDs of the Common Crawl Host Index v2, crawl CC-MAIN-2025-18.

Uses an identical copy of the RLF tree code (scripts/n18/rlfmini, SHA-256 in rlfmini_sha256.txt, checked before running).
Read-only, sequential download from data.commoncrawl.org with back-off on 429/5xx. Arrow regex prefilter on the SURT
host name, then tools.f1_hosts.build() decides. Output: one candidates CSV.gz per generic TLD plus a manifest.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent
MINI = HERE / 'rlfmini'
sys.path.insert(0, str(MINI))
from tools import f1_hosts as f1  # noqa: E402

BASE = 'https://data.commoncrawl.org/'
PATHS = 'projects/host-index-testing/v2.paths.gz'
CRAWL = 'CC-MAIN-2025-18'
UA = 'rlf-ci/1.0 (+https://github.com/FIGUEBARCELONA/ready-like-freddy-ci; N-18 F1 generic TLDs, read-only)'
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else 'out_data')
TMP = Path('/tmp/n18_parquet')
LOG: list[dict] = []


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def fetch(url: str, dest: Path) -> dict:
    last = None
    for w in (0, 30, 90, 270):
        if w:
            time.sleep(w)
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA})
            with urllib.request.urlopen(req, timeout=300) as r, open(dest, 'wb') as f:
                while True:
                    b = r.read(1 << 20)
                    if not b:
                        break
                    f.write(b)
            rec = {'url': url, 'status': 200, 'bytes': dest.stat().st_size, 'sha256': sha_file(dest), 'at': now()}
            LOG.append(rec)
            return rec
        except urllib.error.HTTPError as e:
            last = {'url': url, 'status': e.code, 'at': now()}
            LOG.append(last)
            if e.code not in (429, 500, 502, 503, 504):
                break
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = {'url': url, 'error': type(e).__name__, 'at': now()}
            LOG.append(last)
    raise RuntimeError(f'download failed: {last}')


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    TMP.mkdir(parents=True, exist_ok=True)
    expected = dict(reversed(l.split(None, 1)) for l in (HERE / 'rlfmini_sha256.txt').read_text().splitlines())
    actual = {f'./{p.relative_to(MINI).as_posix()}': sha_file(p) for p in sorted(MINI.rglob('*')) if p.is_file() and '__pycache__' not in p.parts}
    assert {k: v for k, v in actual.items()} == {k.strip(): v for k, v in expected.items()}, 'rlfmini mismatch'
    forms = f1.forms_for_tld('com', MINI)
    pattern = f1.prefilter_pattern(forms)
    man = {'task': 'N-18', 'crawl': CRAWL, 'generic_tlds': list(f1.GENERIC_TLDS), 'forms': len(forms), 'rlfmini_sha256': actual,
           'started_at': now()}
    man['paths_listing'] = fetch(BASE + PATHS, OUT / 'v2.paths.gz')
    lines = [l.strip() for l in gzip.open(OUT / 'v2.paths.gz', 'rt') if l.strip()]
    sel = [l for l in lines if f'crawl={CRAWL}' in l and l.endswith('.parquet')]
    assert sel, 'crawl not listed'
    gset = pa.array(list(f1.GENERIC_TLDS))
    scanned = {t: 0 for t in f1.GENERIC_TLDS}
    surv: dict[str, list[dict]] = {t: [] for t in f1.GENERIC_TLDS}
    files = []
    for i, p in enumerate(sel, 1):
        dest = TMP / f'part_{i:05d}.parquet'
        rec = fetch(BASE + p, dest)
        pf = pq.ParquetFile(dest)
        cols = [c for c in ('surt_host_name', 'url_host_tld', 'fetch_200', 'hcrank10') if c in pf.schema_arrow.names]
        for b in pf.iter_batches(columns=cols, batch_size=500_000):
            t = pa.Table.from_batches([b])
            surt = pc.utf8_lower(t['surt_host_name'])
            tld = pc.utf8_lower(t['url_host_tld']) if 'url_host_tld' in cols else pc.list_element(pc.split_pattern(surt, ','), 0)
            ing = pc.fill_null(pc.is_in(tld, value_set=gset), False)
            if not pc.any(ing).as_py():
                continue
            t2 = t.filter(ing)
            tld2 = tld.filter(ing)
            for k, v in zip(*[x.to_pylist() for x in pc.value_counts(tld2).flatten()]):
                scanned[k] += v
            hit = pc.fill_null(pc.match_substring_regex(pc.replace_substring(pc.utf8_lower(t2['surt_host_name']), '-', ''), pattern), False)
            t3 = t2.filter(hit)
            tld3 = tld2.filter(hit).to_pylist()
            s3 = t3['surt_host_name'].to_pylist()
            f200 = t3['fetch_200'].to_pylist() if 'fetch_200' in cols else [None] * len(s3)
            hc = t3['hcrank10'].to_pylist() if 'hcrank10' in cols else [None] * len(s3)
            for s, tl, a, h in zip(s3, tld3, f200, hc):
                surv[tl].append({'host': '.'.join(reversed(s.split(','))), 'fetch_200': a or 0, 'hcrank10': h or 0.0})
        files.append({'path': p, 'bytes': rec['bytes'], 'sha256': rec['sha256']})
        dest.unlink()
        print(f'{i}/{len(sel)} survivors={sum(len(v) for v in surv.values())}', flush=True)
    man['files'] = files
    man['outputs'] = {}
    for tl in f1.GENERIC_TLDS:
        rows, counts = f1.build(surv[tl], tl, forms)
        counts['prefilter_survivors'] = counts.pop('hosts_scanned')
        counts['hosts_scanned'] = scanned[tl]
        name = f'candidates_GENERIC_{tl}.csv.gz'
        sha = f1.write_csv_gz(OUT / name, rows)
        man['outputs'][name] = {'tld': tl, **counts, 'sha256': sha}
        print(tl, counts, flush=True)
    man['finished_at'] = now()
    man['http_log'] = LOG
    (OUT / 'manifest_generic.json').write_text(json.dumps(man, indent=1), encoding='utf-8')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
