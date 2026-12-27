"""Offline checks. Usage: python3 test_oficials.py"""
import gzip
import json
import re
import tempfile

import arxiu
import cols
import fetch
import index

J = 'https://www.fredperry.jp/shop/g/gM12-4525626751991/'
assert index.key_of(J) == index.key_of('http://fredperry.jp/shop/g/gM12-4525626751991?utm_source=x') == 'fredperry.jp/shop/g/gM12-4525626751991'
assert index.key_of('https://fredperry.jp/goods?code=1&utm_medium=y') == 'fredperry.jp/goods?code=1' and index.key_of('https://www.fredperry.jp/') == 'fredperry.jp/'
row = lambda t: {'url': J, 'timestamp': t, 'filename': 'f' + t, 'offset': '1', 'length': '2', 'digest': 'D'}
rx = index.MAIN.removeprefix('!~url:')
assert [bool(re.match(rx, u)) for u in ('https://www.fredperry.com/x', 'http://fredperry.com:80/', 'https://australia.fredperry.com/x', 'https://help.fredperry.com/')] == [True, True, False, False]
seen = {}
index.keep(seen, 'C2', [row('2020')])
index.keep(seen, 'C1', [row('2014'), row('2022')])
(p,) = seen.values()
assert (p['timestamp'], p['first'], p['times'], p['crawl'], p['file']) == ('2022', '2014', 3, 'C1', 'f2022')
with tempfile.TemporaryDirectory() as d:
    other = {k: {**v, 'timestamp': '2024', 'first': '2023', 'times': 1, 'file': 'new'} for k, v in seen.items()} | {'fredperry.jp/shop/cart': p, 'fredperry.jp/shop/c/c10': p}
    for n, pages in enumerate((seen, other)):
        json.dump({'pages': pages}, open(f'{d}/{n}.json', 'w'))
    got = fetch.merge([f'{d}/0.json', f'{d}/1.json'])
    one = got['fredperry.jp/shop/g/gM12-4525626751991']
    assert (one['timestamp'], one['first'], one['times'], one['file']) == ('2024', '2014', 4, 'new')
    assert [k for k, _ in fetch.order(got)] == ['fredperry.jp/shop/g/gM12-4525626751991', 'fredperry.jp/shop/c/c10']
page = b'<h1>x</h1>'
assert arxiu.body_of(gzip.compress(b'WARC/1.0\r\n\r\nHTTP/1.1 200 OK\r\nA: b\r\n\r\n' + page + b'\r\n\r\n')) == page
files = [('a', 'c'), ('d', 'jp,f'), ('jp,fred', 'jp,fredperry)/m'), ('jp,fredperry)/n', 'jp,fredperry,shop)/z'), ('jp,g', 'z')]
asked = []
def bound(i): asked.append(i); return files[i]
assert cols.holders(5, bound, 'jp,fredperry)', 'jp,fredperry-') == [2, 3] and cols.holders(5, bound, 'jp,fredq', 'jp,fredr') == [] and cols.holders(5, bound, 'b', 'bb') == [0]
assert cols.holders(5, lambda i: None if i == 2 else files[i], 'b', 'c') is None and cols.holders(5, lambda i: files[::-1][i], 'b', 'c') is None
assert cols.surt('fredperry.co.jp') == 'jp,co,fredperry' and 'jp,fredperry)' < 'jp,fredperry,shop)' < 'jp,fredperry-' and not 'jp,fredperry)' <= 'jp,fredperry-x)' < 'jp,fredperry-'
print('ok')
