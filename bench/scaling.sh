#!/bin/bash
# Strong scaling (fixed pack, 1..64 threads) and weak scaling (~206 MB of pack per thread).
set -eo pipefail
source "$(dirname "$0")/env.sh"; cd "$WORK"
echo "#### strong"
for t in ${SCALING_THREADS:-1 2 4 8 16 32 64}; do pidxrun pidx $t "$(pack_of git)" git --sha1=dc; done
for t in ${SCALING_THREADS:-1 2 4 8 16 32}; do pidxrun pidx $t "$(pack_of linux)" linux --sha1=dc; done
for t in ${SCALING_THREADS:-1 8 16 32}; do pidxrun pidx-rs $t "$(pack_of llvm)" llvm --sha1=dc-rs; done
for t in ${SCALING_THREADS:-1 8 32}; do gitrun dc $t "$(pack_of llvm)" llvm; done
for t in ${SCALING_THREADS:-8 16 32 64}; do gitrun dc $t "$(pack_of linux)" linux; done
echo "#### weak"
for r in 1 2 3; do for t in ${WEAK_THREADS:-1 2 4 8 16 32}; do
  pidxrun pidx-rs $t data/weak/w$t.pack weak$t --sha1=dc-rs; pidxrun pidx $t data/weak/w$t.pack weak$t --sha1=dc; done; done
