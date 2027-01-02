"""What does a shop's server say when a photo answers 400? The same client, now saying which image formats it reads (standard Accept header, that the collector left out), once per address; only status, headers and the start of the error text are printed."""
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser

UA = 'RLF-CI/1.0 (READY LIKE FREDDY knowledge base; read-only; github.com/FIGUEBARCELONA)'


def ask(url):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'image/webp,image/jpeg,image/png,*/*;q=0.8'}), timeout=25) as r:
            return r.status, dict(r.headers), r.read(200000)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read(3000)


for url in sys.argv[1:]:
    p = urllib.parse.urlsplit(url)
    s, h, b = ask(f'{p.scheme}://{p.netloc}/robots.txt')
    rp = urllib.robotparser.RobotFileParser()
    rp.parse(b.decode('utf-8', 'replace').splitlines())
    print('ROBOTS', s, rp.can_fetch(UA, url) if s == 200 else '-')
    if s in (401, 403, 429) or (s == 200 and not rp.can_fetch(UA, url)):
        continue
    time.sleep(6)
    s, h, b = ask(url)
    print(url, s, {k: v for k, v in h.items() if k.lower() in ('server', 'content-type', 'content-length', 'x-powered-by', 'via', 'cf-ray', 'x-cache', 'location', 'x-litespeed-cache')}, b[:600] if s >= 400 else len(b))
    time.sleep(6)
