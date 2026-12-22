"""Capture public carrier transit-time pages for D-189-02 (S11 deduced from the carrier). GET only, robots fail-closed."""
import hashlib
import json
import sys
import time
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import datetime, timezone

UA = 'RLF-agent/1.0 (+public transit-time capture; GET only)'


def allowed(url: str) -> str:
    """Return ROBOTS_RULE/ROBOTS_ABSENT when the url may be fetched, else the refusal reason."""
    p = urllib.parse.urlsplit(url)
    rp = urllib.robotparser.RobotFileParser()
    try:
        req = urllib.request.Request(f'{p.scheme}://{p.netloc}/robots.txt', headers={'User-Agent': UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            rp.parse(r.read().decode('utf-8', 'replace').splitlines())
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            return 'ROBOTS_ABSENT'
        return f'ROBOTS_UNREADABLE_{e.code}'
    except Exception as e:  # fail-closed
        return f'ROBOTS_UNREADABLE_{type(e).__name__}'
    return 'ROBOTS_RULE' if rp.can_fetch(UA, url) else 'ROBOTS_DISALLOW'


def main(src: str, out: str) -> None:
    """Fetch every url in src (JSON list of {id, url}) into out/ with a manifest of SHA-256 hashes."""
    items, manifest = json.load(open(src)), []
    for it in items:
        rec = {'id': it['id'], 'url': it['url'], 'at_utc': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
        rec['robots'] = allowed(it['url'])
        if rec['robots'] in ('ROBOTS_RULE', 'ROBOTS_ABSENT'):
            try:
                req = urllib.request.Request(it['url'], headers={'User-Agent': UA, 'Accept-Language': 'es,en;q=0.8'})
                with urllib.request.urlopen(req, timeout=60) as r:
                    body = r.read()
                    rec.update(status=r.status, final_url=r.geturl(), content_type=r.headers.get('Content-Type'))
                rec['sha256'] = hashlib.sha256(body).hexdigest()
                rec['file'] = f"{it['id']}.bin"
                open(f"{out}/{rec['file']}", 'wb').write(body)
            except Exception as e:
                rec['error'] = f'{type(e).__name__}: {e}'
        manifest.append(rec)
        time.sleep(6)
    json.dump(manifest, open(f'{out}/manifest.json', 'w'), indent=1, ensure_ascii=False)
    print(json.dumps([{k: m.get(k) for k in ('id', 'robots', 'status', 'sha256', 'error')} for m in manifest], indent=1))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
