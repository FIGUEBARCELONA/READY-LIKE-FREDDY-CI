"""Plain copy of the candidates only (draft, awaits the owner's decision on the runner repo size).
usage: plain_subset.py COLLECT_TAR RESULTAT_JSON MIN_PASS OUT_TAR
Keeps collect_report.json whole and the pages of the hosts whose dossier has pass_checks >= MIN_PASS (every 64-hex value in the
host's report entry that names a stored page). The encrypted custody keeps the whole tar."""
import io, json, re, sys, tarfile
src, res, mn, out = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
keep_hosts = {d['host'] for d in json.load(open(res))['dossiers'] if (d.get('pass_checks') or 0) >= mn}
with tarfile.open(src) as t:
    names = {m.name.lstrip('./'): m for m in t.getmembers() if m.isfile()}
    rep_raw = t.extractfile(names['collect_report.json']).read()
    rep = json.loads(rep_raw)
    want = set()
    for q in rep['results']:
        if q.get('host') in keep_hosts:
            want |= {h for h in re.findall(r'\b[0-9a-f]{64}\b', json.dumps(q)) if f'pages/{h}' in names}
    with tarfile.open(out, 'w') as o:
        for n in ['collect_report.json'] + sorted(f'pages/{h}' for h in want):
            m = names[n]; i = tarfile.TarInfo(n); i.size = m.size; i.mtime = m.mtime; i.mode = 0o644
            o.addfile(i, t.extractfile(m))
print(json.dumps({'hosts_kept': sorted(keep_hosts), 'pages_kept': len(want), 'pages_total': sum(1 for n in names if n.startswith('pages/'))}))
