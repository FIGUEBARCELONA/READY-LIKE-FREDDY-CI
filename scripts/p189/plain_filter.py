"""Lot 189 (C-189-01): plain copy of a collection tar without the pages that carry a secret-shaped string.

GitHub push protection refuses a push whose files contain a string shaped like a provider secret, even when it is a
public third-party page. The plain copy (D-187-01) drops those members; the encrypted CMS custody keeps them all.
Usage: python3 plain_filter.py IN.tar OUT.tar REPORT.json. Exit 0.
"""
import hashlib
import json
import re
import sys
import tarfile

PATTERNS = {
    'stripe_secret': rb'\b(?:sk|rk)_live_[0-9A-Za-z]{16,}',
    'stripe_webhook': rb'\bwhsec_[0-9A-Za-z]{24,}',
    'aws_key_id': rb'\b(?:AKIA|ASIA)[0-9A-Z]{16}\b',
    'google_api_key': rb'\bAIza[0-9A-Za-z_\-]{35}',
    'github_token': rb'\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{40,})',
    'slack_token': rb'\bxox[abposr]-[0-9A-Za-z\-]{10,}',
    'slack_webhook': rb'hooks\.slack\.com/services/[A-Z0-9]+/[A-Z0-9]+/[A-Za-z0-9]+',
    'shopify_token': rb'\bshp(?:at|ss|ca|pa)_[a-fA-F0-9]{32}',
    'private_key': rb'-----BEGIN [A-Z ]*PRIVATE KEY-----',
    'sendgrid': rb'\bSG\.[\w\-]{22}\.[\w\-]{43}',
    'mailchimp': rb'\b[0-9a-f]{32}-us[0-9]{1,2}\b',
    'twilio': rb'\b(?:SK|AC)[0-9a-f]{32}\b',
    'openai': rb'\bsk-(?:proj-)?[A-Za-z0-9_\-]{20,}T3BlbkFJ',
    'anthropic': rb'\bsk-ant-[A-Za-z0-9_\-]{20,}',
    'azure_storage': rb'AccountKey=[A-Za-z0-9+/=]{60,}',
    'npm_token': rb'\bnpm_[A-Za-z0-9]{36}',
    'gitlab_token': rb'\bglpat-[A-Za-z0-9_\-]{20}',
    'square': rb'\bsq0(?:atp|csp)-[0-9A-Za-z_\-]{22,}',
    'paypal_braintree': rb'access_token\$production\$[0-9a-z]{16}\$[0-9a-f]{32}',
    'facebook_token': rb'\bEAA[0-9A-Za-z]{90,}',
    'mapbox_token': rb'\b[ps]k\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}',
    'hubspot_pat': rb'\bpat-(?:na|eu)1-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b',
    'doppler_or_pulumi': rb'\b(?:dp\.pt\.|pul-)[A-Za-z0-9]{40,}',
}
RX = {k: re.compile(v) for k, v in PATTERNS.items()}


def main(src: str, dst: str, report: str) -> int:
    """Copy src to dst member by member, skipping members whose bytes match a secret pattern; write the report."""
    dropped = []
    with tarfile.open(src) as tin, tarfile.open(dst, 'w') as tout:
        for m in tin.getmembers():
            if not m.isfile():
                tout.addfile(m)
                continue
            data = tin.extractfile(m).read()
            hits = sorted(k for k, r in RX.items() if r.search(data))
            if hits and m.name.lstrip('./') != 'collect_report.json':
                dropped.append({'member': m.name, 'sha256': hashlib.sha256(data).hexdigest(), 'patterns': hits})
                continue
            f = tarfile.TarInfo(m.name)
            f.size, f.mtime, f.mode = len(data), m.mtime, m.mode
            import io
            tout.addfile(f, io.BytesIO(data))
    json.dump({'rule': 'C-189-01', 'source': src, 'dropped': dropped}, open(report, 'w'), indent=1)
    print(json.dumps({'dropped': len(dropped)}))
    return 0


if __name__ == '__main__':
    sys.exit(main(*sys.argv[1:4]))
