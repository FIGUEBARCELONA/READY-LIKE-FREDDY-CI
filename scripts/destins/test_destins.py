"""Self-check run before the collection."""
import json
import tempfile
from pathlib import Path
from unittest import mock

import destins as d

META = {'myshopify_domain': 'x.myshopify.com', 'country': 'AT', 'currency': 'EUR', 'ships_to_countries': ['ES', 'AT'], 'published_products_count': 3, 'name': 'X'}
assert d.parse(json.dumps(META)) == {'country': 'AT', 'currency': 'EUR', 'ships_to': ['AT', 'ES'], 'products': 3}
assert d.parse('<html>') is None and d.parse('{"a": 1}') is None and d.parse('[]') is None


def run(robots, meta):
    asked = []

    def get(url, out):
        asked.append(url)
        code, body = robots if url.endswith('robots.txt') else meta
        return {'http': code}, body
    with mock.patch.object(d, 'get', get), mock.patch.object(d.time, 'sleep'):
        return d.shop('x.test', Path(tempfile.gettempdir()))['state'], len(asked)


assert run((200, b'User-agent: *\nDisallow: /cart'), (200, json.dumps(META).encode())) == ('READ', 2)
assert run((200, b'User-agent: *\nDisallow: /'), (200, b'')) == ('ROBOTS_DISALLOW', 1)
assert run((403, None), (200, b'')) == ('ROBOTS_403', 1)
assert run((404, None), (429, None)) == ('STOP_429', 2)
assert run((404, None), (404, None)) == ('NOT_SHOPIFY', 2)
print('self-check ok')
