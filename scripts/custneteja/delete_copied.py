"""Delete the custody branches that the owner approved, only while a verified copy exists. For every bundle the release asset must have the
SHA-256 and size of its manifest, and every branch must still point to the copied commit (the lease makes the server check it again).
Usage: delete_copied.py REFS_JSON TAG [--apply]"""
import json
import os
import subprocess
import sys

REPO = os.environ['GITHUB_REPOSITORY']
PREFIX = 'refs/heads/custody/p02-'


def gh(path, *args):
    return subprocess.run(['gh', 'api', *args, f'repos/{REPO}/{path}'], check=True, capture_output=True, text=True).stdout


def main(refs_json, tag, apply):
    with open(refs_json) as fh:
        approved = json.load(fh)
    release, found = json.loads(gh(f'releases/tags/{tag}'))['id'], []
    for page in range(1, 11):
        rows = json.loads(gh(f'releases/{release}/assets?per_page=100&page={page}'))
        found += rows
        if len(rows) < 100:
            break
    assets = {a['name']: (str(a.get('digest') or '').removeprefix('sha256:'), a['size']) for a in found if a['state'] == 'uploaded'}
    copied = {}
    for a in found:
        if a['name'].endswith('.json'):
            m = json.loads(gh(f"releases/assets/{a['id']}", '-H', 'Accept: application/octet-stream'))
            if assets.get(m['bundle']) != (m['sha256'], m['size']):
                sys.exit(f"ASSET_DIFFERS {m['bundle']}")
            copied.update(m['refs'])
    if copied != approved or not all(r.startswith(PREFIX) for r in approved):
        sys.exit('APPROVED_LIST_DIFFERS')
    out = subprocess.run(['git', 'ls-remote', 'origin', PREFIX + '*'], check=True, capture_output=True, text=True).stdout
    heads = dict(reversed(line.split('\t')) for line in out.splitlines())
    moved = [r for r, c in approved.items() if r in heads and heads[r] != c]
    if moved:
        sys.exit(f'REF_MOVED {moved[:5]}')
    todo = sorted(r for r in approved if r in heads)
    print(json.dumps({'approved': len(approved), 'present': len(todo), 'apply': apply}))
    for i in range(0, len(todo) if apply else 0, 50):
        part = todo[i:i + 50]
        subprocess.run(['git', 'push', '-q', *[f'--force-with-lease={r}:{approved[r]}' for r in part], 'origin', *[f':{r}' for r in part]], check=True)
        print('deleted', i + len(part), flush=True)


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2], '--apply' in sys.argv[3:])
