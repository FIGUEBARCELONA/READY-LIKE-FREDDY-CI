"""Product videos of Fred Perry items that shops list in their public Shopify catalogue (lot 210, B14-15, D-210-02).
Same access rules as collect.py. One video per shop, smallest source of 480 px or more. Facts in inventory.json, files in videos/ (encrypted
before custody). Usage: video.py items.json out_dir"""
import concurrent.futures as cf
import hashlib
import json
import sys
import time
import urllib.error
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'kbfotos'))
import collect  # noqa: E402

collect.MAX_BYTES = 40 * 1024 * 1024
BUDGET, MAX_VIDEOS = 25 * 60, 12


def lane(host, paths, out, t0):
    c, rows = collect.Client(), []
    for path in paths:
        page = f'https://{host}{path}'
        row = {'host': host, 'page': page, 'at_utc': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
        if time.monotonic() - t0 > BUDGET:
            break
        try:
            js = json.loads(c.get(urllib.parse.quote(page.split('?')[0].rstrip('/'), safe=":/%") + '.js')[1])
            media = [m for m in js.get('media') or [] if m.get('media_type') == 'video']
            row.update(title=str(js.get('title'))[:200], vendor=str(js.get('vendor'))[:80], videos=len(media), status='NO_VIDEO')
            sources = sorted((s for m in media for s in m.get('sources') or [] if s.get('format') == 'mp4' and min(s.get('width') or 0, s.get('height') or 0) >= 480),
                             key=lambda s: s['width'] * s['height'])
            if sources and len(list(out.iterdir())) < MAX_VIDEOS:
                url = urllib.parse.urljoin(page, sources[0]['url'])
                at = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
                data = c.get(url, 1.5)[1]
                sha = hashlib.sha256(data).hexdigest()
                row.update(status='TOO_LARGE' if len(data) > collect.MAX_BYTES else 'OK', video={'url': url, 'at_utc': at, 'sha256': sha, 'bytes': len(data),
                                                                                              'width': sources[0]['width'], 'height': sources[0]['height']})
                if row['status'] == 'OK':
                    (out / sha).write_bytes(data)
        except collect.Parked as e:
            row['status'] = f'PARKED:{e}'
        except urllib.error.HTTPError as e:
            row['status'] = f'HTTP_{e.code}'
        except Exception as e:
            row['status'] = f'ERROR:{type(e).__name__}'
        rows.append(row)
        if row['status'].startswith('PARKED') or row['status'] == 'OK':
            break
    return rows


if __name__ == '__main__':
    items, dest = json.load(open(sys.argv[1])), Path(sys.argv[2])
    videos = dest / 'videos'
    videos.mkdir(parents=True, exist_ok=True)
    t0, rows = time.monotonic(), []
    with cf.ThreadPoolExecutor(32) as ex:
        for r in ex.map(lambda kv: lane(kv[0], kv[1], videos, t0), sorted(items.items())):
            rows += r
    (dest / 'inventory.json').write_text(json.dumps({'contract': 'RLF-KB-VIDEO/1.0', 'user_agent': collect.UA, 'items': rows}, ensure_ascii=False, indent=1))
    print(json.dumps({'pages': len(rows), 'videos': len(list(videos.iterdir())), 'with_video': sum(bool(r.get('videos')) for r in rows)}))
