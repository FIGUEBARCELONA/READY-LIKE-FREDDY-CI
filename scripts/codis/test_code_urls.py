"""The query keeps addresses with an official code and without the brand's name. Run: python3 test_code_urls.py (needs duckdb)."""
import os
import tempfile

import duckdb

import code_urls as cu

con = duckdb.connect()
cu.tables(con, {'skus': ['M3600-100', 'SM1150-608', 'M12-102'], 'styles': ['M3600', 'J7320', 'SM1150'], 'hosts': ['known.example']})
PAGES = [
    ('www.shop.example', '/en/polo-M3600-100-white.html', 200), ('www.shop.example', '/p/sm1150608', 200), ('www.shop.example', '/p/m3600_100', 200),  # S
    ('www.known.example', '/harrington-jacket-j7320', 200),  # T: the shop sold the brand before
    ('www.shop.example', '/harrington-jacket-j7320', 200),  # a style alone in an unknown shop: out
    ('www.known.example', '/printer-j7320', 200),  # no garment: out
    ('www.known.example', '/fred-perry-polo-m3600-100', 200),  # already read by the earlier searches: out
    ('www.fredperry.com', '/m3600-100.html', 200), ('www.vinted.es', '/items/m3600-100', 200),  # never
    ('www.shop.example', '/polo-m3600-999', 200),  # not an official colour: out
    ('www.shop.example', '/polo-xm3600-100', 200), ('www.shop.example', '/polo-m3600-1000', 200),  # part of a longer word: out
    ('www.shop.example', '/gone-m3600-100', 404)]
f = os.path.join(tempfile.mkdtemp(), 'x.parquet')
con.execute('CREATE TABLE pages(url_host_name VARCHAR, url_path VARCHAR, fetch_status SMALLINT)')
con.executemany('INSERT INTO pages VALUES (?,?,?)', PAGES)
con.execute(f"COPY pages TO '{f}' (FORMAT parquet)")
got = sorted((h, u, k, c) for h, u, k, c in con.execute(cu.sql(f"read_parquet('{f}')")).fetchall())
assert got == [('www.known.example', '/harrington-jacket-j7320', 'T', 'j7320'), ('www.shop.example', '/en/polo-M3600-100-white.html', 'S', 'm3600100'),
               ('www.shop.example', '/p/m3600_100', 'S', 'm3600100'), ('www.shop.example', '/p/sm1150608', 'S', 'sm1150608')], got
print('ok')
