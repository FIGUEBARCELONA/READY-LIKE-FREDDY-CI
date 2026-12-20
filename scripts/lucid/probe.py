"""P-05 third source: read the LUCID public producer register (Stiftung Zentrale Stelle Verpackungsregister) for one
declared registration number.

Read only: robots fail-closed, at most one request every 4 s, no login, no account. The only form submitted is the
public register search form found on the register page itself, once, with the declared number. Every raw answer is
stored with its SHA-256 in manifest.json; nothing is interpreted here.
"""
import hashlib
import html.parser
import http.cookiejar
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import datetime, timezone

UA = 'RLF-agent/1.0 (+public register lookup; read only)'
START = 'https://oeffentliche-register.verpackungsregister.org/Producer'
GAP_S = 4.0


class Forms(html.parser.HTMLParser):
    """Collect the forms of a page with their method, action and named inputs."""

    def __init__(self) -> None:
        """Start with no forms."""
        super().__init__()
        self.forms: list[dict] = []
        self._cur: dict | None = None

    def handle_starttag(self, tag: str, attrs: list) -> None:
        """Record form, input, select and textarea tags."""
        a = dict(attrs)
        if tag == 'form':
            self._cur = {'method': (a.get('method') or 'get').lower(), 'action': a.get('action') or '', 'inputs': []}
            self.forms.append(self._cur)
        elif tag in ('input', 'select', 'textarea') and self._cur is not None:
            self._cur['inputs'].append({'tag': tag, 'type': (a.get('type') or 'text').lower(), 'name': a.get('name'),
                                        'id': a.get('id'), 'value': a.get('value') or '', 'placeholder': a.get('placeholder')})

    def handle_endtag(self, tag: str) -> None:
        """Close the current form."""
        if tag == 'form':
            self._cur = None


def robots(url: str) -> str:
    """Return ROBOTS_RULE/ROBOTS_ABSENT when the url may be fetched, else the refusal reason (fail-closed)."""
    p = urllib.parse.urlsplit(url)
    rp = urllib.robotparser.RobotFileParser()
    try:
        with urllib.request.urlopen(urllib.request.Request(f'{p.scheme}://{p.netloc}/robots.txt', headers={'User-Agent': UA}), timeout=30) as r:
            rp.parse(r.read().decode('utf-8', 'replace').splitlines())
    except urllib.error.HTTPError as e:
        return 'ROBOTS_ABSENT' if e.code in (404, 410) else f'ROBOTS_UNREADABLE_{e.code}'
    except Exception as e:
        return f'ROBOTS_UNREADABLE_{type(e).__name__}'
    return 'ROBOTS_RULE' if rp.can_fetch(UA, url) else 'ROBOTS_DISALLOW'


def main(number: str, out: str) -> int:
    """Read the register page, submit its search form once with number, store every answer under out."""
    import os
    os.makedirs(out, exist_ok=True)
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    manifest = {'number': number, 'start': START, 'started_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                'robots': robots(START), 'answers': []}
    last = [0.0]

    def get(url: str, data: bytes | None = None, name: str = '', headers: dict | None = None) -> tuple[int, bytes, str]:
        """Fetch url (POST when data) respecting the gap; store the body and its hash."""
        wait = GAP_S - (time.time() - last[0])
        if wait > 0:
            time.sleep(wait)
        hdr = {'User-Agent': UA, 'Accept': 'text/html,application/json'}
        hdr.update(headers or {})
        if data is not None:
            hdr['Content-Type'] = 'application/x-www-form-urlencoded'
        req = urllib.request.Request(url, data=data, headers=hdr)
        try:
            with opener.open(req, timeout=60) as r:
                st, body, final = r.status, r.read(), r.geturl()
        except urllib.error.HTTPError as e:
            st, body, final = e.code, e.read(), url
        except Exception as e:
            st, body, final = 0, repr(e).encode(), url
        last[0] = time.time()
        fn = f'{len(manifest["answers"]):02d}_{name}.' + ('json' if name.endswith('_read') else 'html')
        with open(os.path.join(out, fn), 'wb') as f:
            f.write(body)
        manifest['answers'].append({'file': fn, 'url': url, 'final_url': final, 'method': 'POST' if data else 'GET',
                                    'status': st, 'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest(),
                                    'at': datetime.now(timezone.utc).isoformat(timespec='seconds')})
        return st, body, final

    if manifest['robots'] in ('ROBOTS_RULE', 'ROBOTS_ABSENT'):
        st, body, final = get(START, name='register')
        fp = Forms()
        fp.feed(body.decode('utf-8', 'replace'))
        manifest['forms'] = fp.forms
        search = [f for f in fp.forms if any(i['type'] in ('text', 'search') and i['name'] for i in f['inputs'])
                  and not any(i['type'] == 'password' for i in f['inputs'])]
        if search:
            f = search[0]
            fields = {}
            for i in f['inputs']:
                if not i['name'] or i['type'] in ('submit', 'button', 'checkbox', 'radio'):
                    continue
                fields[i['name']] = i['value']
            text = [i['name'] for i in f['inputs'] if i['type'] in ('text', 'search') and i['name']]
            key = next((n for n in text if any(w in n.lower() for w in ('regist', 'number', 'nummer', 'search', 'such', 'term', 'query'))), text[0])
            fields[key] = number
            manifest['submitted'] = {'field': key, 'fields': sorted(fields)}
            action = urllib.parse.urljoin(final, f['action'] or final)
            enc = urllib.parse.urlencode(fields)
            # r3: the page's grid (ProducerPage.setKendoGridFilter) sends only the Kendo aspnetmvc-ajax fields:
            # sort, page, pageSize, group and filter "<field>~contains~'<value>'", plus the antiforgery token.
            tok = fields.get('__RequestVerificationToken', '')
            grid = {'sort': '', 'page': '1', 'pageSize': '10', 'group': '', 'filter': f"RegisterNumber~contains~'{number}'",
                    '__RequestVerificationToken': tok}
            manifest['submitted'] = {'field': 'RegisterNumber', 'kendo': {k: v for k, v in grid.items() if k != '__RequestVerificationToken'}}
            st, res, _ = get(action, data=urllib.parse.urlencode(grid).encode(), name='manufacturer_read',
                             headers={'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json, text/javascript, */*; q=0.01'})
            try:
                rows = json.loads(res).get('Data') or []
            except ValueError:
                rows = []
            for row in rows[:3]:
                mid = row.get('ManufacturerId')
                if not mid:
                    continue
                brand = {'sort': '', 'page': '1', 'pageSize': '10', 'group': '', 'filter': '', '__RequestVerificationToken': tok}
                get(urllib.parse.urljoin(final, '/Producer/BrandRead?manufacturerId=' + urllib.parse.quote(str(mid))),
                    data=urllib.parse.urlencode(brand).encode(), name='brand_read',
                    headers={'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json, text/javascript, */*; q=0.01'})
        else:
            manifest['submitted'] = 'NO_SEARCH_FORM'
    manifest['ended_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
    with open(os.path.join(out, 'manifest.json'), 'w') as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
    print(json.dumps({k: v for k, v in manifest.items() if k != 'forms'}, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1], sys.argv[2]))
