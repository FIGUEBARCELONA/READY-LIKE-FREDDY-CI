"""Offline check of the reader. Usage: python3 test_wma.py"""
import gzip
import wma
B = 'https://ukdps.uwestminster-ro.tmp.accesstomemory.org/'
assert [wma.slug_of(B + p) for p in ('2018-54', 'index.php/2019-161-3', '2018-54;isad?sf_culture=en', '2022-105/', 'fred-perry', 'informationobject/browse?page=2', '2018-54/edit')] == ['2018-54', '2019-161-3', '2018-54', '2022-105', None, None, None]
page = '<h1>Fred  Perry track top é</h1>'.encode()
for enc, sent in ((b'', page), (b'Content-Encoding: gzip\r\n', gzip.compress(page))):
    assert wma.body_of(gzip.compress(b'WARC/1.0\r\nWARC-Type: response\r\n\r\nHTTP/1.1 200 OK\r\n' + enc + b'X: y\r\n\r\n' + sent + b'\r\n\r\n')) == page
assert wma.BRAND.search(page.decode()) and not wma.BRAND.search('Frederick Perryman')
print('ok')
