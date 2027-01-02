"""Reading the public web archive (Common Crawl): its index server and its data store. Polite: waits longer after every refusal, never hammers."""
import gzip
import re
import time
import urllib.error
import urllib.request

INDEX, DATA = 'https://index.commoncrawl.org/', 'https://data.commoncrawl.org/'


def body_of(member):
    """Args: one gzip member of a WARC file. Returns: the page as the server sent it, without the archive and HTTP headers."""
    raw = gzip.decompress(member)
    _, _, rest = raw.partition(b'\r\n\r\n' if raw.startswith(b'WARC/') else b'\n')  # before 2013 the archive headed each page with one line only
    http, _, body = rest.partition(b'\r\n\r\n')
    body = body.removesuffix(b'\r\n\r\n')
    if re.search(rb'content-encoding:\s*gzip', http, re.I) and body[:2] == b'\x1f\x8b':
        body = gzip.decompress(body)
    return body


def get(url, span=None, tries=9):
    """Args: address and byte range. Returns: bytes; b'' for 404; None when the server does not answer after waiting longer each time."""
    for n in range(tries):
        try:
            q = urllib.request.Request(url, headers={'User-Agent': 'catalogue-research/1.0', **({'Range': f'bytes={span[0]}-{span[0] + span[1] - 1}'} if span else {})})
            with urllib.request.urlopen(q, timeout=180) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return b''
            wait = 20 * 2 ** n
        except Exception as e:
            print('retry', url[:90], str(e)[:90], flush=True)
            wait = min(30 * 2 ** n, 600)  # refused or cut: the server is busy, so give it time instead of insisting
        time.sleep(wait)
    return None
