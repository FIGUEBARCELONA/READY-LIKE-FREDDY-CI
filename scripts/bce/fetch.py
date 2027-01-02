"""Official euro reference rates of the European Central Bank (public data, source: ECB). Saves the history file as published, with its address, time and hash."""
import datetime as dt, hashlib, io, json, sys, urllib.request, zipfile
from pathlib import Path
URL = 'https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip'
out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
with urllib.request.urlopen(urllib.request.Request(URL, headers={'User-Agent': 'Mozilla/5.0 (compatible; research-archive)'}), timeout=60) as r:
    body, status, modified = r.read(), r.status, r.headers.get('Last-Modified')
z = zipfile.ZipFile(io.BytesIO(body)); name = z.namelist()[0]; text = z.read(name)
assert text.startswith(b'Date,USD') and text.count(b'\n') > 6000
(out / 'eurofxref-hist.zip').write_bytes(body)
(out / 'index.json').write_text(json.dumps({'url': URL, 'status': status, 'last_modified': modified, 'fetched_at_utc': dt.datetime.now(dt.UTC).isoformat(timespec='seconds'),
    'zip_sha256': hashlib.sha256(body).hexdigest(), 'csv': name, 'csv_sha256': hashlib.sha256(text).hexdigest(), 'days': text.count(b'\n') - 1}, indent=1) + '\n')
print((out / 'index.json').read_text())
