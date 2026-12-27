"""Checks of estoc.py without network."""
import io
import json
import tarfile

import estoc

XML = ('<urlset><url><loc>https://a.es/products/polo-fred-perry</loc></url><url><loc>https://a.es/products/x1</loc><image:title>Fred Perry jacket</image:title></url>'
       '<url><loc>https://a.es/products/nike</loc></url><url><loc>https://a.es/collections/fred-perry</loc></url></urlset>').encode()


def tar():
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode='w') as t:
        i = tarfile.TarInfo('pages/abc.xml')
        i.size = len(XML)
        t.addfile(i, io.BytesIO(XML))
    b.seek(0)
    return tarfile.open(fileobj=b)


urls, total = estoc.listings(tar(), {'requests': [{'kind': 'sitemap', 'http': 200, 'sha256': 'abc', 'url': 'https://a.es/sitemap_products_1.xml'}]})
assert urls == ['https://a.es/products/polo-fred-perry', 'https://a.es/products/x1'] and total == 4, (urls, total)
page = '<title>T</title><script type="application/ld+json">' + json.dumps({'@graph': [{'@type': 'Product', 'name': 'Polo', 'offers': [{'price': '20.00', 'priceCurrency': 'EUR', 'availability': 'https://schema.org/OutOfStock'}, {'price': '22', 'availability': 'https://schema.org/InStock'}]}]}) + '</script>'
assert estoc.facts(page) == {'price': '20.00', 'currency': 'EUR', 'availability': 'instock', 'title': 'Polo'}, estoc.facts(page)
sold = estoc.facts('<title>S</title><meta property="og:price:amount" content="9"><script type="application/ld+json">{"@type":"Product","offers":{"availability":"http://schema.org/OutOfStock"}}</script>')
assert sold == {'price': '9', 'currency': None, 'availability': 'outofstock', 'title': 'S'}, sold
assert estoc.order(['https://vintage.es/p/fred-perry-polo', 'https://a.es/p/fred-perry-polo-90s', 'https://a.es/p/fp-b721-102', 'https://a.es/p/polo-made-in-england']) == [
    'https://a.es/p/fred-perry-polo-90s', 'https://a.es/p/polo-made-in-england', 'https://vintage.es/p/fred-perry-polo', 'https://a.es/p/fp-b721-102']
print('ok')
