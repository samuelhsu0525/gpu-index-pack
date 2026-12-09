#!/bin/bash
# Strong scaling with every configuration on every dataset (rebuttal: one dataset per panel, so the curves
# differ only in the configuration), REPS repetitions, repetition loop outermost to spread load drift.
source "$(dirname "$0")/env.sh"; cd "$WORK"
REPS=${REPS:-3}
for r in $(seq $REPS); do echo "#### rep $r"; for repo in git llvm linux; do P=$(pack_of $repo); cat "$P" > /dev/null
  [ $repo = git ] && GMIN="--gpu-min 0" || GMIN=
  for t in 1 2 4 8 16 32 64; do
    pidxrun pidx $t "$P" $repo --sha1=dc
    pidxrun pidx-rs $t "$P" $repo --sha1=dc-rs
    pidxrun pidx-gpu-rs $t "$P" $repo --gpu $GMIN --sha1=dc-rs
    gitrun dc $t "$P" $repo
  done
done; done
