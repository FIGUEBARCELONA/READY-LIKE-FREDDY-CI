"""B02-16 / BP-01 (lot 107 v2; lot 109 v3): OSM discovery (Overpass, ODbL) for the next Layer A units of the work queue.

Area resolution is evidence based and fail-closed: inside the country boundary (ISO3166-1), look for administrative relations whose
official-code tags (any ref*, EHAK:code, dicofre, teryt:*) equal the LAU code (or its usual written forms), and accept a relation
only if exactly one candidate also has a name compatible with the official LAU name. Otherwise, try the exact LAU name; if that is
not exactly one relation either, the unit is AREA_NOT_RESOLVED with every candidate recorded. No tag or area is assumed.
The shop query is the one used in lot 074. Overpass is queried at most once every 10 s; 2 attempts per query.
v2 (lot 107): the exact official name is tried first (indexed, fast) and confirmed against the code tags; the code query (unindexed
key regex) is only a fallback, limited to municipal admin levels, with a 90 s server timeout and one attempt. The report is written
after every unit, so a job timeout never loses the units already done.
v3 (lot 109): if every candidate carries the same official code and a compatible name, they are nested representations of the same
unit (e.g. Tallinn municipality, admin_level 7, and city, admin_level 8, both EHAK 0784): the containing one (lowest admin_level)
is chosen, method *_NESTED. Different codes or names still give AREA_NOT_RESOLVED.
v3 (lot 109) also: in lot 108, 7 of 25 units were lost to Overpass HTTP 502/504. A query that fails with a transient error (HTTP 5xx,
timeout, network; from lot 110 also HTTP 429) is now tried 3 times (code query: 2) with a 30 s and then 90 s pause; every failed attempt is recorded. A
deterministic HTTP answer (4xx) is not retried. The 10 s minimum gap between queries is kept.
"""
import datetime
import hashlib
import json
import pathlib
import re
import ssl
import sys
import time
import unicodedata
import urllib.parse
import urllib.request

UA = 'RLF-CI/1.0 (READY LIKE FREDDY supplier discovery; github.com/FIGUEBARCELONA)'
API = 'https://overpass-api.de/api/interpreter'
CTX = ssl.create_default_context()
OUT = pathlib.Path('osm')
GAP_S = 10.0
KEYS = r'^(ref|ref:.+|EHAK:code|dicofre|teryt:terc|teryt:simc|nat_ref)$'
STOP = {'grad', 'municipiul', 'mestska', 'cast', 'miesto', 'miestas', 'savivaldybe', 'gmina', 'miasto', 'obec', 'mesto', 'kommune', 'kommun',
        'stad', 'gemeente', 'city', 'of', 'ψευδοδημοτικη', 'δημοτικη', 'κοινοτητα', 'δημος', 'commune', 'comune', 'municipality'}
_last = [0.0]


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def tokens(s):
    s = unicodedata.normalize('NFKD', s or '')
    s = ''.join(ch for ch in s if not unicodedata.combining(ch)).casefold()
    return {t for t in re.split(r'[^\w]+', s) if t and t not in STOP}


def name_ok(lau_name, tags):
    core = tokens(lau_name)
    names = [v for k, v in tags.items() if k in ('name', 'official_name', 'alt_name', 'short_name') or k.startswith('name:')]
    for n in names:
        t = tokens(n)
        if core and t and (core <= t or t <= core):
            return n
    return None


TRANSIENT = re.compile(r'HTTP Error (5\d\d|429)|timed out|[Tt]imeout|URLError|Connection(Reset|Refused|Aborted)|RemoteDisconnected|IncompleteRead')
TRIES = []  # v3: every failed attempt, for the report


def overpass(q, attempts=3):
    err = None
    for attempt in range(attempts):
        w = _last[0] + GAP_S - time.monotonic()
        if w > 0:
            time.sleep(w)
        try:
            req = urllib.request.Request(API, data=urllib.parse.urlencode({'data': q}).encode(), headers={'User-Agent': UA})
            with urllib.request.urlopen(req, timeout=240, context=CTX) as r:
                raw = r.read()
            _last[0] = time.monotonic()
            return raw, None
        except Exception as e:  # noqa: BLE001 — recorded, never swallowed
            err = f'{type(e).__name__}: {str(e)[:160]}'
            _last[0] = time.monotonic()
            TRIES.append({'at': now(), 'attempt': attempt + 1, 'error': err, 'query_sha256': hashlib.sha256(q.encode()).hexdigest()})
            if not TRANSIENT.search(err):
                break
            if attempt + 1 < attempts:
                time.sleep(30 if attempt == 0 else 90)
    return None, err


def code_forms(lau):
    code = lau.split('_', 1)[1]
    forms = {code, re.sub(r'^[A-Z]+', '', code)}
    if code.isdigit():
        forms |= {code.lstrip('0') or code, code.zfill(len(code) + 1)}
    return sorted(f for f in forms if f)


def save(name, raw):
    sha = hashlib.sha256(raw).hexdigest()
    (OUT / name).write_bytes(raw)
    return sha


def _cands(raw, u, forms):
    return [{'id': e['id'], 'tags': e.get('tags', {}), 'name_match': name_ok(u['name'], e.get('tags', {})),
             'code_tags': {k: v for k, v in e.get('tags', {}).items() if re.match(KEYS, k) and v in forms}} for e in json.loads(raw).get('elements', [])]


def _brief(cands):
    return [{k: c[k] for k in ('id', 'name_match', 'code_tags')} | {'name': c['tags'].get('name'), 'admin_level': c['tags'].get('admin_level')} for c in cands]


def _nested(cands):
    """v3: si tots els candidats tenen el mateix codi oficial i nom compatible, el que els conté (admin_level més baix)."""
    if len(cands) < 2 or not all(c['code_tags'] and c['name_match'] for c in cands):
        return None
    if len({tuple(sorted(set(c['code_tags'].values()))) for c in cands}) != 1:
        return None
    levels = [int(c['tags'].get('admin_level') or 99) for c in cands]
    if levels.count(min(levels)) != 1:
        return None
    return cands[levels.index(min(levels))]


def resolve(u):
    cc = u['country']
    forms = code_forms(u['lau'])
    rec = {'code_forms': forms, 'at': now()}
    q1 = (f'[out:json][timeout:120];area["ISO3166-1"="{cc}"]["admin_level"="2"]->.c;'
          f'rel(area.c)["boundary"="administrative"]["name"="{u["name"]}"];out tags;')
    raw, err = overpass(q1)
    rec['name_query'] = q1
    if raw is not None:
        rec['name_sha256'] = save(f"{u['country']}_{u['lau']}.resolve_name.json", raw)
        named = _cands(raw, u, forms)
        rec['name_candidates'] = _brief(named)
        coded = [c for c in named if c['code_tags']]
        nested = _nested(coded) if len(coded) > 1 else None
        if nested:
            rec.update(state='RESOLVED', method='EXACT_NAME+CODE_NESTED', relation=nested['id'], name=nested['tags'].get('name'), code_tags=nested['code_tags'])
            return rec
        if len(named) == 1 or len(coded) == 1:
            best = named[0] if len(named) == 1 else coded[0]
            rec.update(state='RESOLVED', method='EXACT_NAME+CODE' if best['code_tags'] else 'EXACT_NAME', relation=best['id'],
                       name=best['tags'].get('name'), code_tags=best['code_tags'])
            return rec
    else:
        rec['name_error'] = err
    rx = '^(' + '|'.join(re.escape(f) for f in forms) + ')$'
    q2 = (f'[out:json][timeout:90];area["ISO3166-1"="{cc}"]["admin_level"="2"]->.c;'
          f'rel(area.c)["boundary"="administrative"]["admin_level"~"^([4-9]|10)$"][~"{KEYS}"~"{rx}"];out tags;')
    raw2, err2 = overpass(q2, attempts=2)
    rec['code_query'] = q2
    if raw2 is None:
        rec.update(state='AREA_NOT_RESOLVED', reason=f'exact name: {len(rec.get("name_candidates") or [])} relations; code query error {err2}')
        return rec
    rec['code_sha256'] = save(f"{u['country']}_{u['lau']}.resolve_code.json", raw2)
    cands = _cands(raw2, u, forms)
    rec['code_candidates'] = _brief(cands)
    ok = [c for c in cands if c['name_match']]
    nested = _nested(ok) if len(ok) > 1 else None
    if nested:
        rec.update(state='RESOLVED', method='CODE+NAME_NESTED', relation=nested['id'], name=nested['tags'].get('name'), code_tags=nested['code_tags'])
        return rec
    if len(ok) == 1:
        rec.update(state='RESOLVED', method='CODE+NAME', relation=ok[0]['id'], name=ok[0]['tags'].get('name'), matched_name=ok[0]['name_match'],
                   code_tags=ok[0]['code_tags'])
    else:
        rec.update(state='AREA_NOT_RESOLVED', reason=f'exact name: {len(rec.get("name_candidates") or [])} relations; code: {len(ok)} candidates with compatible name')
    return rec


def shops(u, rel):
    q = (f'[out:json][timeout:180];area(id:{3600000000 + rel})->.a;'
         '(nwr["shop"="second_hand"](area.a);nwr["shop"="clothes"]["second_hand"~"^(yes|only)$"](area.a););out tags center;')
    raw, err = overpass(q)
    if raw is None:
        return {'query': q, 'state': 'ERROR', 'error': err, 'at': now()}
    return {'query': q, 'state': 'OK', 'at': now(), 'sha256': save(f"{u['country']}_{u['lau']}.json", raw), 'elements': len(json.loads(raw).get('elements', []))}


if __name__ == '__main__':
    units = json.loads(pathlib.Path(sys.argv[1]).read_text())
    OUT.mkdir()
    rep = []
    for u in units:
        TRIES.clear()
        row = dict(u, resolution=resolve(u))
        if row['resolution'].get('state') == 'RESOLVED':
            s = shops(u, row['resolution']['relation'])
            row.update(query=s['query'], at=s['at'], state=s['state'], elements=s.get('elements'), sha256=s.get('sha256'), error=s.get('error'))
        else:
            row.update(state=row['resolution']['state'], elements=None)
        row['failed_attempts'] = list(TRIES)
        rep.append(row)
        (OUT / 'osm_report.json').write_text(json.dumps(rep, ensure_ascii=False, indent=1))  # v2: després de cada unitat
        print(u['unit_key'], row['resolution'].get('state'), row['resolution'].get('method'), row['resolution'].get('name'), row.get('state'), row.get('elements'))
    (OUT / 'osm_report.json').write_text(json.dumps(rep, ensure_ascii=False, indent=1))
