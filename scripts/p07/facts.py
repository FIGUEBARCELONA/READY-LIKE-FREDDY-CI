"""Lot 193 (RLF, B09-17 KB pilot): Level A fields from the official product pages of one crawl, with tools/kb_fitxa_oficial.py
(RLF-KB-FITXA-OFICIAL/1.0). Reads the records tar and CDX written by p07_cc_runner.py; writes facts_<crawl>.json with short
structured values and full provenance only (no page text, no HTML)."""
from __future__ import annotations

import gzip, hashlib, json, sys, tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / 'rlfmini'))
from tools import kb_cc_harvest as kh, kb_fitxa_oficial as kf  # noqa: E402


def main(crawl: str, out: str) -> int:
    """Args: crawl id and output dir. Returns: 0; facts file plus counts on stdout."""
    o = Path(out)
    rows = [json.loads(l) for l in gzip.open(o / f'cdx_{crawl}.jsonl.gz', 'rt', encoding='utf-8')]
    t = tarfile.open(o / f'records_{crawl}.tar')
    names = set(t.getnames())
    ok, rej, recs = 0, {}, []
    for r in rows:
        n = kh.record_member_name(r['filename'], r['offset'])
        if n not in names:
            continue
        res = kf.from_record(t.extractfile(n).read(), {**r, 'crawl': crawl})
        if res['status'] == 'SUCCESS':
            ok += 1
            recs.append(res['data'])
        else:
            rej[res['reason']] = rej.get(res['reason'], 0) + 1
    merged = kf.merge(recs)['data']
    doc = {'contract': kf.CONTRACT, 'crawl': crawl, 'records_ok': ok, 'rejected': rej, 'records': recs, 'merged': merged,
           'records_tar_sha256': hashlib.sha256((o / f'records_{crawl}.tar').read_bytes()).hexdigest()}
    (o / f'facts_{crawl}.json').write_text(json.dumps(doc, ensure_ascii=False, sort_keys=True) + '\n', encoding='utf-8')
    print({'crawl': crawl, 'records_ok': ok, 'rejected': rej, 'skus': merged['skus']})
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1], sys.argv[2]))
