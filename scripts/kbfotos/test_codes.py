"""Run on the runner before the collection: the code must come from the page's own product data."""
import collect_arxiu as a

a.CODES.update({'M3600': {'102', 'C73'}, 'L6277': {'102'}, 'K7211': {'644'}})


def codes(body, images=(), colour=''):
    return sorted(a.page_codes(body, a.k.products(body), list(images), colour)[0])


LD = '<script type="application/ld+json">{"@type":"Product","name":"Fred Perry polo","sku":"%s"}</script>'
assert codes(LD % 'M3600-102') == ['M3600-102']
assert codes(LD % 'x' + '<div class="related">Fred Perry M3600 C73</div>') == []  # a related product is not this product
assert codes(LD % 'L6277102') == ['L6277-102']
assert codes(LD % 'M3600', colour='C73 Racing Red') == ['M3600-C73']
assert codes(LD % 'M3600', colour='Racing Red') == []
assert codes('<h1>Fred Perry jumper</h1><p>Style code: <b>K7211 644</b></p>') == ['K7211-644']
assert codes('<h1>Fred Perry</h1>', ['https://x.example/img/fred_perry_m3600_102_1.jpg']) == ['M3600-102']
assert codes(LD % 'M3600-102' + '<h1>M3600-C73</h1>') == ['M3600-102', 'M3600-C73']  # contradictory: no photo is asked for
assert codes(LD % 'M36001029') == []
a.NAMES.update({'M3600': {'racing red': 'C73', 'navy white white': '238'}})
assert codes(LD % 'M3600', colour='Racing Red') == ['M3600-C73']
assert codes(LD % 'M3600', colour='Navy / White / White') == ['M3600-238']
assert codes(LD % 'M3600', colour='Racing Red / Navy') == []  # part of a name is not the name
assert codes('<h1>Fred Perry M3600 Polo - Racing Red</h1>') == ['M3600-C73']
assert codes('<h1>Fred Perry M3600 Polo Racing Red Navy</h1>') == []
assert codes(LD % 'M3600-102', colour='Racing Red') == ['M3600-102']  # a written code always wins
print('codes ok')
