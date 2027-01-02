"""List public shop pages whose address carries an official style code of the brand WITHOUT naming the brand (/polo-m3600-navy), from the Common Crawl columnar index.
All earlier searches asked for the brand's name in the address, so these pages were never seen. Two kinds are kept:
 S  the address holds a whole official code, style and colour (m3600-100), of a list of public codes;
 T  the shop is known to have sold the brand and the address holds an official style together with the word of a garment.
Facts only (host, path, archive coordinates of one good capture). Nothing is asked to any shop. The brand's own sites and marketplaces are left out.
Usage: code_urls.py CRAWL-ID codes.json OUT_JSON [PART/PARTS [PREVIOUS_JSON]]  (a previous unfinished result of the same part is continued, never read again)"""
import gzip
import json
import sys
import time
import urllib.request

BASE = 'https://data.commoncrawl.org/'
TLDS = ('at be bg cy cz de dk ee es fi fr gr hr hu ie it lt lu lv mt nl pl pt ro se si sk eu com net org shop store info online biz co fashion clothing boutique style vintage '
        'uk jp us ca au ch no nz kr hk tw sg').split()
DENY = r'(^|\.)(vinted|wallapop|ebay|fredperry|fred-perry|fredperrysubculture|depop|grailed|poshmark|amazon|aliexpress|etsy)\.'
FULL = '(?:^|[^a-z0-9])([a-z]{1,2}[0-9]{4,5}[a-z]?[-_/.]?[0-9a-z]{3})(?:[^a-z0-9]|$)'
STYLE = '(?:^|[^a-z0-9])([a-z]{1,2}[0-9]{4,5}[a-z]?)(?:[^a-z0-9]|$)'
GARMENT = (r'(^|[^a-z])(polos?|polo-?shirts?|shirts?|t-?shirts?|tees?|camisa|camiseta|camicia|chemise|maglia|maglietta|maglione|felpa|sudadera|sweat(er|shirt)?s?|jumper|pullover|pull|jersey|'
           r'cardigan|knit(ted|wear)?|hoodie|hoody|jacket|jacke|veste|giacca|giubbotto|chaqueta|cazadora|parka|harrington|bomber|track-?(top|jacket|pants?)|trousers|pants|hose|shorts?|bermuda|'
           r'dress|kleid|robe|vestido|vestito|skirt|rock|jupe|gonna|falda|cap|hat|beanie|scarf|socks|bag|backpack|sneakers?|trainers?|shoes?|schuhe|scarpe|zapatillas?|baskets|hemd|poloshirt|'
           r'strickjacke|kurtka|koszulka|bluza|mikina|skjorte|troja|trui|vest)([^a-z]|$)')


def sql(source, files_where=''):
    """Args: a parquet source and an extra condition. Returns: the query for the pages of both kinds (tables sku, style and host hold the lists)."""
    return f"""
WITH p AS (SELECT url_host_name AS h, url_path AS u, lower(url_path) AS l FROM {source}
           WHERE fetch_status = 200 {files_where} AND regexp_matches(lower(url_path), '(^|[^a-z0-9])[a-z]{{1,2}}[0-9]{{4,5}}')),
q AS (SELECT * FROM p WHERE NOT regexp_matches(l, 'fred[-_ ]?perry') AND NOT regexp_matches(h, '{DENY}')),
s AS (SELECT h, u, unnest(regexp_extract_all(l, '{FULL}', 1)) AS c FROM q),
t AS (SELECT h, u, unnest(regexp_extract_all(l, '{STYLE}', 1)) AS c FROM q WHERE regexp_replace(h, '^www\\.', '') IN (SELECT k FROM host) AND regexp_matches(l, '{GARMENT}'))
SELECT h, u, 'S', regexp_replace(c, '[-_/.]', '', 'g') AS k FROM s WHERE k IN (SELECT k FROM sku)
UNION ALL SELECT h, u, 'T', c FROM t WHERE c IN (SELECT k FROM style)"""


def tables(con, codes):
    """Args: connection and lists {skus, styles, hosts}. Creates the three tables of the query."""
    for name, key in (('sku', 'skus'), ('style', 'styles'), ('host', 'hosts')):
        con.execute(f'CREATE TABLE {name}(k VARCHAR)')
        con.execute(f'INSERT INTO {name} SELECT unnest(?)', [sorted({c.lower().replace('-', '') if name != 'host' else c.lower() for c in codes[key]})])


def get(url, tries=6):
    for i in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                return r.read()
        except OSError as e:
            print('retry', url, e, flush=True)
            time.sleep(10 * (i + 1))
    raise SystemExit('unreachable ' + url)


def resume(paths, prev):
    """Args: index files of the part, in order, and an earlier unfinished result or None. Returns: the files still to read, the pages found and how many files were read."""
    if not prev or prev.get('finished') or prev['files'] != len(paths):
        return list(paths), {}, 0
    done = set(prev['done']) if 'done' in prev else set(paths[:prev['files_read']]) if not prev['failed'] else set()
    return [p for p in paths if p not in done], {(h, u): v for h, u, *v in prev['urls']} if done else {}, len(done)


def main(crawl, codes_path, out, part='0/1', previous=''):
    import os
    import duckdb
    k, n = map(int, part.split('/'))
    paths = [p for p in gzip.decompress(get(f'{BASE}crawl-data/{crawl}/cc-index-table.paths.gz')).decode().split() if '/subset=warc/' in p]
    con = duckdb.connect()
    con.execute('INSTALL httpfs; LOAD httpfs; SET http_retries=8; SET http_retry_wait_ms=5000;')
    codes = json.load(open(codes_path))
    tables(con, codes)
    tl = ','.join(f"'{t}'" for t in TLDS)

    def ask(text, args=None):  # throttled answers: back off and retry, never hammer
        for i in range(8):
            try:
                return con.execute(text, args).fetchall()
            except Exception as e:
                w = min(600, 30 * 2 ** i)
                print('throttled', i, str(e)[:160], 'wait', w, flush=True)
                time.sleep(w)
        return None

    prev = json.load(open(previous)) if previous and os.path.exists(previous) else None
    todo, found, read = resume(paths[k::n], prev if prev and prev['crawl'] == crawl and prev['part'] == part else None)
    done_files, failed, t0 = [p for p in paths[k::n] if p not in set(todo)], [], time.time()
    print('files', len(paths[k::n]), 'to read', len(todo), 'found before', len(found), flush=True)

    def save(done):
        with open(out, 'w') as fh:
            json.dump({'contract': 'RLF-CC-CODIS/1.0', 'crawl': crawl, 'part': part, 'files': len(paths[k::n]), 'files_read': read, 'finished': done, 'failed': failed, 'done': done_files,
                       'urls': sorted([*key, *v] for key, v in found.items())}, fh)

    for p in todo:
        span = ask(f"SELECT min(stats_min_value), max(stats_max_value) FROM parquet_metadata('{BASE + p}') WHERE path_in_schema='url_host_tld'")
        if span and span[0][0] is not None and not any(span[0][0] <= t <= span[0][1] for t in TLDS):
            read += 1
            done_files.append(p)
            continue
        rows = span and ask(sql(f"read_parquet('{BASE + p}')", f'AND url_host_tld IN ({tl})'))
        if rows is None:
            failed.append(p)
            continue
        kind = {}
        for h, u, what, code in rows:
            if kind.get((h, u), ('T',))[0] != 'S':
                kind[h, u] = (what, code)
        for host in sorted({h for h, _ in kind}):  # coordinates of the few matches, one host at a time: only its row groups are read
            wanted = [u for h, u in kind if h == host]
            full = ask(f"SELECT url_path, url_query, url_protocol, strftime(fetch_time, '%Y-%m-%dT%H:%M:%SZ'), warc_filename, warc_record_offset, warc_record_length, content_digest "
                       f"FROM read_parquet('{BASE + p}') WHERE url_host_name = ? AND fetch_status = 200 AND list_contains(?, url_path)", [host, wanted])
            if full is None:
                failed.append(f'{p}#{host}')
                continue
            for u, query, *rest in full:
                found[host, u[:400]] = [*kind[host, u], query, *rest]
        read += 1
        if not any(x.startswith(p) for x in failed):
            done_files.append(p)
        print(read, len(rows), len(kind), len(found), round(time.time() - t0), flush=True)
        if read % 5 == 0:  # what is found so far survives a job that runs out of time
            save(False)
    save(True)
    print(json.dumps({'crawl': crawl, 'part': part, 'urls': len(found), 'hosts': len({h for h, _ in found}), 'failed': len(failed), 'seconds': round(time.time() - t0)}))


if __name__ == '__main__':
    main(*sys.argv[1:])
