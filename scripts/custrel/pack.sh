#!/bin/bash
# Copy custody branches, bit for bit, to a git bundle kept as a release asset (lot 212). Nothing is deleted here.
# Usage: pack.sh BATCH TAG. Restore: git fetch FILE.bundle 'refs/heads/custody/*:refs/heads/custody/*'
set -euo pipefail
N=$1; TAG=$2; HERE=$(cd "$(dirname "$0")" && pwd); W=$(mktemp -d); cd "$W"
F=custody-p02-$N.bundle
if gh release view "$TAG" --json assets -q '.assets[].name' | grep -qx "custody-p02-$N.json"; then echo "already stored"; exit 0; fi
python3 -c "import json,sys;[print(b,s) for b,s,_ in json.load(open('$HERE/batches.json'))['$N']]" > want.txt
git init -q --bare r; cd r
git remote add origin "https://x-access-token:${GH_TOKEN}@github.com/${GH_REPO}"
awk '{print $1":"$1}' ../want.txt | xargs git fetch -q --depth 1 --no-tags origin
while read -r b s; do [ "$(git rev-parse "$b")" = "$s" ] || { echo "ref moved: $b"; exit 1; }; done < ../want.txt
awk '{print $1}' ../want.txt | xargs git bundle create -q "../$F"
cd ..; git init -q --bare t
git -C t fetch -q "../$F" 'refs/heads/*:refs/heads/*'   # round trip: the bundle alone must give back every commit
git -C t fsck --full --strict --no-dangling > /dev/null
while read -r b s; do [ "$(git -C t rev-parse "$b")" = "$s" ] || { echo "round trip failed: $b"; exit 1; }; done < want.txt
sha=$(sha256sum "$F" | cut -d' ' -f1); size=$(stat -c %s "$F")
gh release upload "$TAG" "$F" --clobber
remote=$(gh api "repos/$GH_REPO/releases/tags/$TAG" -q .id | xargs -I{} gh api --paginate "repos/$GH_REPO/releases/{}/assets?per_page=100" -q ".[]|select(.name==\"$F\")|[.digest,.size,.state]|@tsv")
[ "$remote" = "$(printf 'sha256:%s\t%s\tuploaded' "$sha" "$size")" ] || { echo "asset differs: $remote"; exit 1; }
python3 - "$N" "$F" "$sha" "$size" "$HERE/batches.json" > "custody-p02-$N.json" <<'P'
import json,sys
n,f,s,z,b=sys.argv[1:]
print(json.dumps({'contract':'RLF-CUSTODY-RELEASE/1.0','batch':n,'bundle':f,'sha256':s,'size':int(z),'refs':{r:c for r,c,_ in json.load(open(b))[n]}},indent=1))
P
gh release upload "$TAG" "custody-p02-$N.json" --clobber
echo "stored $F $size bytes, $(wc -l < want.txt) branches"
