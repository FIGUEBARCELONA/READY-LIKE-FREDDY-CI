#!/usr/bin/env bash
# N-29 daily cycle: fresh S01-S12 collection (GET only, robots fail-closed, 20 s per request, no cart, checkout or account) of the
# VALIDATED suppliers in hosts.json, persisted as encrypted custody plus a plain copy (D-187-01) on custody/n29-diari-<date>-<run id>.
# The RLF tree reads the product sitemap of each capture with tools/n29_ofertes.py (Fred Perry listings -> DISCOVERY/HOLD).
set -uo pipefail
KIT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$KIT"
mkdir -p out_data
(cd scripts/p06s && python3 -m tools.fitxes_recollida ../n29/${N29_HOSTS:-hosts.json} --out ../../out_data/collect_n29_c0.tar \
   --run-id "n29-diari-${GITHUB_RUN_ID}-c0" --workers 1 --min-gap 20 --brand-page "fred[-_]?perry" | tee ../../out_data/summary.json) || true
python3 scripts/n29/offers.py out_data/collect_n29_c0.tar out_data/ofertes out_fotos | tee out_data/ofertes_summary.json || true
(cd out_data && [ -d ofertes ] && tar -cf ofertes.tar ofertes && rm -r ofertes) || true
set -e
mkdir -p out/plain
# Photos never go plain to this public repository: encrypted to the photo custody key only.
if [ -d out_fotos ] && [ -n "$(ls -A out_fotos)" ]; then
  tar -cf fotos.tar out_fotos
  openssl cms -encrypt -binary -aes-256-gcm -in fotos.tar -outform DER -out out/fotos_ofertes.tar.cms scripts/n29/recipient_fotos.crt
  sha256sum fotos.tar > out/fotos_plain_sha256.txt; rm fotos.tar
fi
tar -C out_data -cf run.tar .
openssl cms -encrypt -binary -aes-256-gcm -in run.tar -outform DER -out run.tar.cms scripts/n29/recipient.crt
sha256sum run.tar | tee out/plain_sha256.txt
sha256sum run.tar.cms | tee out/cms_sha256.txt
split -b 90m -d -a 3 run.tar.cms out/run.tar.cms.part-
rm run.tar run.tar.cms
(cd out_data && find . -type f -exec sha256sum {} +) > out/PLAIN_WHOLE_SHA256.txt
for f in out_data/*; do [ -f "$f" ] || continue; n=$(basename "$f"); if [ "$(stat -c%s "$f")" -gt 94371840 ]; then split -b 90m -d -a 3 "$f" "out/plain/$n.part-"; else cp "$f" out/plain/; fi; done
(cd out && sha256sum *.part-* > SHA256SUMS.txt && (cd plain && find . -type f -exec sha256sum {} + > ../PLAIN_SHA256SUMS.txt))
B="refs/heads/custody/n29-diari-$(date -u +%Y%m%d)-${GITHUB_RUN_ID}"
U="https://x-access-token:${TOKEN}@github.com/${GITHUB_REPOSITORY}"
cd out && git init -q -b custody && git config user.name rlf-ci && git config user.email rlf-ci@users.noreply.github.com
git add -A && git commit -q -m "N-29 daily collection custody (VALIDATED suppliers), run ${GITHUB_RUN_ID}"
if ! git push -q "$U" HEAD:$B; then
  echo "plain copy refused: filtering secret-shaped pages (C-189-01)"
  cd "$KIT"
  for t in out_data/*.tar; do python3 scripts/p189/plain_filter.py "$t" "$t.f" out/plain_dropped.json && mv "$t.f" "$t"; done
  rm -rf out/plain && mkdir out/plain
  (cd out_data && find . -type f -exec sha256sum {} +) > out/PLAIN_WHOLE_SHA256.txt
  for f in out_data/*; do [ -f "$f" ] || continue; cp "$f" out/plain/; done
  (cd out/plain && find . -type f -exec sha256sum {} + > ../PLAIN_SHA256SUMS.txt)
  cd out && rm -rf .git && git init -q -b custody && git config user.name rlf-ci && git config user.email rlf-ci@users.noreply.github.com
  git add -A && git commit -q -m "N-29 daily collection custody (plain copy filtered C-189-01), run ${GITHUB_RUN_ID}"
  git push -q "$U" HEAD:$B
fi
