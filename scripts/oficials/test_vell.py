"""Halving the sorted block list finds every block that can hold a site, and the page of an old ARC record is read too."""
import gzip

import arxiu
import vell

keys = sorted([f'com,aaa{i:05d})/' for i in range(4000)] + [f'com,fredperry)/p{i:03d}' for i in range(30)] + [f'com,fredperrysubculture)/{i}' for i in range(5)] + [f'com,zzz{i:05d})/' for i in range(4000)] + ['jp,fredperry)/'])
text = ''.join(f'{k} 2012\tcdx-00000.gz\t{i}\t10\t{i}\n' for i, k in enumerate(keys)).encode()
read = lambda o, n: text[o:o + n]
for site in ('com,fredperry', 'com,fredperrysubculture', 'jp,fredperry', 'us,fredperry', 'com,aaa00000'):
    got = [b[1] for b in vell.blocks(read, len(text), site)]
    want = [i for i, k in enumerate(keys) if vell.belongs(k, site)]
    assert set(want) <= set(got) and (not want or got[0] == max(want[0] - 1, 0)), (site, got[:3], want[:3])
    assert len(got) <= len(want) + 40, (site, len(got))
arc = gzip.compress(b'http://x.com/ 1.2.3.4 20100101 text/html 99\nHTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n<html>\r\n\r\nbody</html>\n')
assert arxiu.body_of(arc).startswith(b'<html>'), arxiu.body_of(arc)
print('ok')
