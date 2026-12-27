#!/usr/bin/env bash
# Live count of Fred Perry second-hand pieces (lot 215): one part of the shop list. Facts go plain; every page goes encrypted to the custody key.
set -uo pipefail
P=$1; KIT="$(cd "$(dirname "$0")/../.." && pwd)"; cd "$KIT"; mkdir -p out_data
(cd scripts/p06s && python3 -m tools.fitxes_recollida ../oferta/hosts_$P.json --out ../../out_data/collect_oferta_c$P.tar --run-id "oferta-${GITHUB_RUN_ID}-c$P" --workers 4 --min-gap 20 \
  | tee ../../out_data/summary.json) || true
(cd scripts/oferta && python3 estoc.py ../../out_data/collect_oferta_c$P.tar ../../out_data/pages ../../out_data/estoc_$P.json | tee ../../out_data/estoc_summary.json) || true
set -e
mkdir -p out; cp out_data/estoc_$P.json out_data/estoc_summary.json out_data/summary.json out/ 2>/dev/null || true
tar -C out_data -cf run.tar .
openssl cms -encrypt -binary -aes-256-gcm -in run.tar -outform DER -out run.tar.cms scripts/n29/recipient.crt
sha256sum run.tar > out/plain_sha256.txt
split -b 45m -d -a 3 run.tar.cms out/run.tar.cms.part-
cd out && sha256sum * > SHA256SUMS.txt
git init -q -b custody && git config user.name rlf-ci && git config user.email rlf-ci@users.noreply.github.com
git add -A && git commit -q -m "Live count of Fred Perry pieces, part $P, run ${GITHUB_RUN_ID}"
git push -q "https://x-access-token:${TOKEN}@github.com/${GITHUB_REPOSITORY}" HEAD:refs/heads/custody/oferta-215-r${GITHUB_RUN_NUMBER}-c$P
