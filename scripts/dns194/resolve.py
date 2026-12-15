"""P-02 (lot 194): DNS screen before collection. For each host, resolve host and www.host (getaddrinfo, no HTTP request,
no contact with the shop). Output: resolve.json with per-host status RESOLVES / NXDOMAIN / DNS_ERROR (3 tries, 20 s apart
for transient errors). Only resolving hosts go on to the governed S01-S12 collection."""
import concurrent.futures as cf, json, socket, sys, time
socket.setdefaulttimeout(10)

def one(name):
    """Return (status, detail) for one DNS name."""
    last = None
    for attempt in range(3):
        try:
            infos = socket.getaddrinfo(name, 443, proto=socket.IPPROTO_TCP)
            return 'RESOLVES', sorted({i[4][0] for i in infos})[:4]
        except socket.gaierror as e:
            last = e
            if e.errno in (socket.EAI_NONAME, getattr(socket, 'EAI_NODATA', -5)):
                return 'NXDOMAIN', str(e)
            time.sleep(20)
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(20)
    return 'DNS_ERROR', str(last)

def host(h):
    """Resolve host and www.host; RESOLVES if either does."""
    a = one(h['host']); b = one('www.' + h['host']) if a[0] != 'RESOLVES' else ('SKIPPED', None)
    st = 'RESOLVES' if 'RESOLVES' in (a[0], b[0]) else ('DNS_ERROR' if 'DNS_ERROR' in (a[0], b[0]) else 'NXDOMAIN')
    return dict(h, dns=st, primary=a, www=b, at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))

hosts = json.load(open(sys.argv[1]))
with cf.ThreadPoolExecutor(128) as ex:
    out = list(ex.map(host, hosts))
json.dump(out, open(sys.argv[2], 'w'), indent=0)
from collections import Counter
print(Counter(o['dns'] for o in out), Counter((o['tranche'], o['dns']) for o in out))
