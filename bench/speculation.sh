#!/bin/bash
# Speculative pass 1 under the microscope (rebuttal): per-dataset statistics of the boundary guesses
# (chunks whose guess was right / resynced / discarded, objects and time thrown away, re-walked objects),
# their dependence on the number of chunks, and the sensitivity to the probe parameters
# (objects that must decode, early-accept output size). pidx prints the statistics on its "spec" line.
source "$(dirname "$0")/env.sh"; cd "$WORK"
for repo in git linux llvm; do P=$(pack_of $repo); cat "$P" > /dev/null
  echo "#### chunks per thread"; for c in 1 4 16 64; do pidxrun pidx $THREADS "$P" $repo --sha1=dc --cpt $c; done
  echo "#### probe objects";     for k in 1 2 3 5 8; do pidxrun pidx $THREADS "$P" $repo --sha1=dc --probe-objs $k; done
  echo "#### probe accept MB";   for a in 0.25 1 4 16 0; do pidxrun pidx $THREADS "$P" $repo --sha1=dc --probe-accept $a; done
  echo "#### probe objects 1, no early accept"; pidxrun pidx $THREADS "$P" $repo --sha1=dc --probe-objs 1 --probe-accept 0
done
