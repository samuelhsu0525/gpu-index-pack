#!/bin/bash
# End-to-end comparison (Table: speedup), 3 repetitions, 32 threads. Summarize with: python3 parse_bench.py log
source "$(dirname "$0")/env.sh"; cd "$WORK"
REPS=${REPS:-3}
for r in $(seq $REPS); do for repo in git linux llvm; do P=$(pack_of $repo); cat "$P" > /dev/null
  for v in dc chacon dscho; do gitrun $v $THREADS "$P" $repo; done
  gixrun $THREADS "$P" $repo
  pidxrun pidx $THREADS "$P" $repo --sha1=dc
  pidxrun pidx $THREADS "$P" $repo --sha1=plain
  pidxrun pidx-rs $THREADS "$P" $repo --sha1=dc-rs
  pidxrun pidx-gpu $THREADS "$P" $repo --gpu --sha1=dc
  pidxrun pidx-gpu $THREADS "$P" $repo --gpu --sha1=plain
  pidxrun pidx-gpu-rs $THREADS "$P" $repo --gpu --sha1=dc-rs
done; done
# cost of collision detection inside git (analysis only)
for repo in git linux; do gitrun ossl $THREADS "$(pack_of $repo)" $repo; done
gitrun dc 1 "$(pack_of git)" git; gitrun ossl 1 "$(pack_of git)" git
