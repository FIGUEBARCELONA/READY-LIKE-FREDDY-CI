"""Run on the runner before the collection: only the page of one product is a piece."""
import collections
import tempfile
from pathlib import Path

import collect as k
import collect_arxiu as a
import collect_segona as s

LD = '<script type="application/ld+json">{"@type":"Product","name":"%s","image":"https://cdn.example/a.jpg"}</script>'


def piece(page, body):
    return s.is_piece(page, body, k.products(body))


assert piece('https://x.example/products/fred-perry-90s', LD % 'Fred Perry 90s polo')
assert piece('https://x.example/collections/men/products/fred-perry-90s', LD % 'Fred Perry 90s polo')
assert not piece('https://x.example/collections/fred-perry', LD % 'Fred Perry 90s polo')
assert not piece('https://x.example/fred-perry', LD % 'A' + LD % 'B')
assert piece('https://x.example/product/polo-fred-perry/', '<button class="single_add_to_cart_button">')
assert not piece('https://x.example/blogs/news/fred-perry-history', '<p>history</p>')
assert not piece('https://x.example/2014/09/fred-perry-soho-neon/', '<p>news</p>')
for text, want in (('/products/fred-perry-90s', True), ('/products/fred-perry-polo-m', False), ('/products/fred-perry-80-s-polo', True), ('/products/fred-perry-size-90', False)):
    assert s.states_period('https://x.example' + text, 'Fred Perry polo', []) is want, text
assert s.states_period('https://x.example/p', 'Polo Fred Perry anni 80', []) and s.states_period('https://x.example/p', 'Fred Perry polo', [{'description': 'From the 1970s'}])
with tempfile.TemporaryDirectory() as d:
    bodies = {'w1': (LD % 'Fred Perry 90s polo').encode(), 'w2': b'<title>Lonsdale</title>'}
    a.member = lambda it: (bodies[it['file']], True)
    it = collections.defaultdict(str)
    row = s.read_piece({'page': 'https://x.example/products/fred-perry-90s', 'at': '', 'file': 'w1', 'offset': 0, 'length': 0, 'digest': ''}, Path(d))
    assert row['status'] == 'NO_PHOTO' and row['images'] == [{'url': 'https://cdn.example/a.jpg'}] and len(list(Path(d).iterdir())) == 1, row
    row = s.read_piece({'page': 'https://x.example/products/polo', 'at': '', 'file': 'w2', 'offset': 0, 'length': 0, 'digest': ''}, Path(d))
    assert row['status'] == 'NOT_FRED_PERRY' and len(list(Path(d).iterdir())) == 1
    class Shop:
        def get(self, url, pause):
            assert pause >= 3.0
            if url.endswith('/closed'):
                raise k.Parked('ROBOTS')
            return url, bodies['w1'], 'text/html'
    row = s.read_piece({'page': 'https://x.example/products/fred-perry-90s'}, Path(d), Shop())
    assert row['status'] == 'NO_PHOTO' and row['archive'] is None, row
    assert s.read_piece({'page': 'https://x.example/products/closed'}, Path(d), Shop())['status'] == 'PARKED:ROBOTS'
GALLERY = ('<media-gallery id="g"><li><img src="//x.example/cdn/shop/files/A.jpg?v=1&amp;width=1100" srcset="//x.example/cdn/shop/files/A.jpg?v=1&amp;width=246 246w"></li>'
           '<li><img src="//x.example/cdn/shop/files/B.jpg?v=1&amp;width=1100"></li></media-gallery><product-recommendations><img src="//x.example/cdn/shop/files/OTHER.jpg?v=1"></product-recommendations>')
one = [{'name': 'Fred Perry 80s polo', 'image': 'https://x.example/cdn/shop/files/A.jpg?v=1&width=1920'}]
got = a.urls('https://x.example/products/fred-perry-80s-polo', GALLERY, one)
assert [u.split('/')[-1].split('?')[0] for u in got] == ['A.jpg', 'B.jpg'] and all(u.startswith('https://x.example/') and 'width=246' not in u and '&amp;' not in u for u in got), got
print('segona ok')
