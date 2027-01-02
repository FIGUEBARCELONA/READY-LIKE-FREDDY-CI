import os
import tempfile

import duckdb

import official_index as oi

con = duckdb.connect()
d = tempfile.mkdtemp()
con.execute('CREATE TABLE p(url_surtkey VARCHAR, url_host_name VARCHAR, url_host_registered_domain VARCHAR, url_path VARCHAR, url_query VARCHAR, url_protocol VARCHAR, fetch_status SMALLINT, '
            'fetch_time TIMESTAMP, warc_filename VARCHAR, warc_record_offset INTEGER, warc_record_length INTEGER, content_digest VARCHAR)')
ROWS = [('com,aaa)/x', 'aaa.com', 'aaa.com', '/x', 200), ('com,fredperry)/m12.html', 'www.fredperry.com', 'fredperry.com', '/m12.html', 200), ('com,fredperry,eu)/old', 'eu.fredperry.com', 'fredperry.com', '/old', 404),
        ('com,fredperrysubculture)/a', 'www.fredperrysubculture.com', 'fredperrysubculture.com', '/a', 200), ('com,fredperryfake)/a', 'fredperryfake.com', 'fredperryfake.com', '/a', 200),
        ('com,zzz)/x', 'zzz.com', 'zzz.com', '/x', 200), ('jp,fredperry)/b', 'www.fredperry.jp', 'fredperry.jp', '/b', 200), ('org,x)/', 'x.org', 'x.org', '/', 200)]
files = []
for n, part in enumerate((ROWS[:2], ROWS[2:5], ROWS[5:7], ROWS[7:])):
    con.execute('DELETE FROM p')
    for k, h, g, u, s in part:
        con.execute("INSERT INTO p VALUES (?,?,?,?,NULL,'https',?,TIMESTAMP '2014-01-02 03:04:05','w',1,2,'d')", [k, h, g, u, s])
    f = os.path.join(d, f'{n}.parquet')
    con.execute(f"COPY p TO '{f}' (FORMAT parquet)")
    files.append(f)
got, opened = oi.listing(lambda q: con.execute(q).fetchall(), files)
assert sorted((r[0], r[1], r[4]) for r in got) == [('eu.fredperry.com', '/old', 404), ('www.fredperry.com', '/m12.html', 200), ('www.fredperry.jp', '/b', 200), ('www.fredperrysubculture.com', '/a', 200)], got
assert got[0][5] == '2014-01-02T03:04:05Z' and opened <= 4


def blind(columns):
    """A query function that answers as a snapshot whose footers keep no range for these columns."""
    def ask(q):
        rows = con.execute(q).fetchall()
        return [(c, *((None, None) if c in columns else (a, b))) for c, a, b in rows] if 'parquet_metadata' in q else rows
    return ask


again, _ = oi.listing(blind({'url_surtkey'}), files)  # no range at all in these test files: the first rows are read
assert again == got, again
for f in files:  # the same files with the reversed host name, as the newer snapshots have
    con.execute(f"COPY (SELECT *, array_to_string(list_reverse(string_split(url_host_name, '.')), '.') AS url_host_name_reversed FROM read_parquet('{f}')) TO '{f}.new' (FORMAT parquet)")
new = [f + '.new' for f in files]
third, _ = oi.listing(blind({'url_surtkey'}), new)
assert third == got and oi.Spans(blind({'url_surtkey'}), new)(1) == ('com,fredperry,eu', 'com,fredperrysubculture,www'), (third, oi.Spans(blind({'url_surtkey'}), new)(1))
print('ok')
