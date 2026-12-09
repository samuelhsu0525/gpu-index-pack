#!/bin/bash
# Small, binary-heavy, REF_DELTA and incremental packs (rebuttal): git vs pidx, 3 repetitions, checked against git.
source "$(dirname "$0")/env.sh"; cd "$WORK"
for P in ${DS:-data/extra/*.pack}; do n=$(basename $P .pack); cat $P > /dev/null
  rm -f $OUT/ref.idx $OUT/ref.rev; $GITREF index-pack --threads=$THREADS --rev-index -o $OUT/ref.idx $P > /dev/null 2>&1
  for r in 1 2 3; do
    gitrun dc $THREADS $P $n
    gixrun $THREADS $P $n
    pidxrun pidx $THREADS $P $n --sha1=dc
    pidxrun pidx-rs $THREADS $P $n --sha1=dc-rs
    pidxrun pidx-gpu-rs $THREADS $P $n --gpu --sha1=dc-rs
    pidxrun pidx-gpu-rs $THREADS $P $n --gpu --gpu-min 0 --sha1=dc-rs
    /usr/bin/time -f "  wall %e s" "$BIN/pidx-rs" -t $THREADS --sha1=dc-rs -o $OUT/c.idx --rev $OUT/c.rev $P 2>&1 | tail -1
  done
  cmp -s $OUT/c.idx $OUT/ref.idx && cmp -s $OUT/c.rev $OUT/ref.rev && echo "  check $n SAME" || echo "  check $n DIFF"
  for t in 1 4 16; do pidxrun pidx-rs $t $P $n --sha1=dc-rs; done
done
