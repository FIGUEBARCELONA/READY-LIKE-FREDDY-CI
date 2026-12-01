"""N-16 (RLF, lot 134): extract EU ccTLD hosts from the Common Crawl Host Index v2 (public test dataset).

Read-only download from data.commoncrawl.org (no credentials, sequential, retries with back-off on 429/5xx).
Output directory: one gzip TSV per TLD (surt_host_name, host, fetch_200, fetch_200_lote_pct, hcrank10), the paths
listing, the Terms of Use page and a manifest with SHA-256, sizes and row counts of every file read.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pyarrow.parquet as pq

BASE = 'https://data.commoncrawl.org/'
PATHS = 'projects/host-index-testing/v2.paths.gz'
TOU = 'https://commoncrawl.org/terms-of-use'
UA = 'rlf-ci/1.0 (+https://github.com/FIGUEBARCELONA/ready-like-freddy-ci; N-16 host index, read-only)'
EU = ('at', 'be', 'bg', 'cy', 'cz', 'de', 'dk', 'ee', 'es', 'fi', 'fr', 'gr', 'hr', 'hu', 'ie', 'it', 'lt', 'lu', 'lv', 'mt',
      'nl', 'pl', 'pt', 'ro', 'se', 'si', 'sk', 'eu')
COLS = ('surt_host_name', 'url_host_tld', 'fetch_200', 'fetch_200_lote_pct', 'hcrank10')
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else 'out_data')
TMP = Path(os.environ.get('RUNNER_TEMP', '/tmp')) / 'n16_parquet'
LOG: list[dict] = []


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def fetch(url: str, dest: Path) -> dict:
    """Download url to dest with retries (0, 30, 90, 270 s) on 429/5xx and network errors; never parallel."""
    waits = [0, 30, 90, 270]
    last = None
    for w in waits:
        if w:
            time.sleep(w)
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA})
            h = hashlib.sha256()
            n = 0
            with urllib.request.urlopen(req, timeout=300) as r, open(dest, 'wb') as f:
                status = r.status
                while True:
                    b = r.read(1 << 20)
                    if not b:
                        break
                    f.write(b)
                    h.update(b)
                    n += len(b)
            rec = {'url': url, 'status': status, 'bytes': n, 'sha256': h.hexdigest(), 'at': now()}
            LOG.append(rec)
            return rec
        except urllib.error.HTTPError as e:
            last = {'url': url, 'status': e.code, 'at': now()}
            LOG.append(last)
            if e.code not in (429, 500, 502, 503, 504):
                break
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = {'url': url, 'error': type(e).__name__, 'detail': str(e)[:200], 'at': now()}
            LOG.append(last)
    raise RuntimeError(f'download failed: {last}')


def tld_of(surt: str) -> str:
    return surt.split(',', 1)[0].lower()


def host_of(surt: str) -> str:
    return '.'.join(reversed(surt.split(',')))


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    TMP.mkdir(parents=True, exist_ok=True)
    manifest: dict = {'task': 'N-16', 'source': BASE + PATHS, 'started_at': now(), 'eu_tlds': list(EU), 'columns': list(COLS)}
    manifest['terms_of_use'] = fetch(TOU, OUT / 'commoncrawl_terms_of_use.html')
    manifest['paths_listing'] = fetch(BASE + PATHS, OUT / 'v2.paths.gz')
    lines = [l.strip() for l in gzip.open(OUT / 'v2.paths.gz', 'rt', encoding='utf-8') if l.strip()]
    crawls = sorted({m.group(1) for l in lines for m in [re.search(r'crawl=(CC-MAIN-\d{4}-\d{2})', l)] if m})
    manifest['paths_total'] = len(lines)
    manifest['crawls_listed'] = crawls
    if not crawls:
        manifest['error'] = 'NO_CRAWL_PARTITION_IN_PATHS'
        manifest['paths_sample'] = lines[:20]
        (OUT / 'manifest.json').write_text(json.dumps(manifest, indent=1), encoding='utf-8')
        return 2
    crawl = crawls[-1]
    sel = [l for l in lines if f'crawl={crawl}' in l and l.endswith('.parquet')]
    if any('url_host_tld=' in l for l in sel):
        sel = [l for l in sel if re.search(r'url_host_tld=([a-z0-9-]+)', l).group(1) in EU]
        manifest['selection'] = 'TLD_PARTITIONS'
    else:
        manifest['selection'] = 'ALL_FILES_OF_CRAWL_FILTERED_BY_TLD'
    manifest['crawl'] = crawl
    manifest['files_selected'] = len(sel)
    writers = {t: gzip.open(OUT / f'hosts_{t}.tsv.gz', 'wt', encoding='utf-8', compresslevel=9) for t in EU}
    for w in writers.values():
        w.write('surt_host_name\thost\tfetch_200\tfetch_200_lote_pct\thcrank10\n')
    rows_all: dict[str, int] = {}
    rows_eu = {t: 0 for t in EU}
    rows_eu_live = {t: 0 for t in EU}
    files = []
    for i, p in enumerate(sel, 1):
        dest = TMP / f'part_{i:05d}.parquet'
        rec = fetch(BASE + p, dest)
        pf = pq.ParquetFile(dest)
        have = [c for c in COLS if c in pf.schema_arrow.names]
        nrows = 0
        for batch in pf.iter_batches(columns=have, batch_size=200_000):
            d = batch.to_pydict()
            for j, s in enumerate(d['surt_host_name']):
                nrows += 1
                if not s:
                    continue
                t = (d['url_host_tld'][j] if 'url_host_tld' in d and d['url_host_tld'][j] else tld_of(s)).lower()
                rows_all[t] = rows_all.get(t, 0) + 1
                if t in writers:
                    f2 = d.get('fetch_200', [None])[j] if 'fetch_200' in d else None
                    lp = d.get('fetch_200_lote_pct', [None])[j] if 'fetch_200_lote_pct' in d else None
                    hr = d.get('hcrank10', [None])[j] if 'hcrank10' in d else None
                    writers[t].write(f"{s}\t{host_of(s)}\t{'' if f2 is None else f2}\t{'' if lp is None else lp}\t{'' if hr is None else hr}\n")
                    rows_eu[t] += 1
                    if f2:
                        rows_eu_live[t] += 1
        files.append({'path': p, 'bytes': rec['bytes'], 'sha256': rec['sha256'], 'rows': nrows, 'columns_read': have})
        dest.unlink()
        print(f'{i}/{len(sel)} {p} rows={nrows}', flush=True)
    for w in writers.values():
        w.close()
    manifest['files'] = files
    manifest['rows_by_tld_all'] = dict(sorted(rows_all.items(), key=lambda kv: -kv[1])[:60])
    manifest['rows_total'] = sum(rows_all.values())
    manifest['rows_eu'] = rows_eu
    manifest['rows_eu_fetch_200_gt_0'] = rows_eu_live
    manifest['outputs'] = {}
    for t in EU:
        f = OUT / f'hosts_{t}.tsv.gz'
        manifest['outputs'][f.name] = {'bytes': f.stat().st_size, 'sha256': hashlib.sha256(f.read_bytes()).hexdigest()}
    manifest['finished_at'] = now()
    manifest['http_log'] = LOG
    (OUT / 'manifest.json').write_text(json.dumps(manifest, indent=1), encoding='utf-8')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
