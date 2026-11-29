#!/bin/bash
# Ablations and sensitivity (see the report's Experiments section).
set -eo pipefail
source "$(dirname "$0")/env.sh"; cd "$WORK"
L=$(pack_of linux); M=$(pack_of llvm)
echo "#### pass-1 chunks per thread";      for c in 1 4 16 64; do pidxrun pidx $THREADS $L linux --sha1=dc --cpt $c; done
echo "#### CPU pass 2: tasks vs levels";   for s in dc plain; do pidxrun pidx $THREADS "$L" linux --sha1=$s; if [ "${SKIP_LEVEL:-0}" != 1 ]; then pidxrun pidx $THREADS "$L" linux --sha1=$s --level; fi; done
if [ "${CPU_ONLY:-0}" != 1 ]; then
echo "#### block-per-delta threshold (KB)"; for b in 4 8 16 64 256 100000000; do for P in $L $M; do pidxrun pidx-gpu $THREADS $P blk$b --gpu --sha1=plain --blk $b; done; done
echo "#### CPU hand-off for sha1dc (MB)";  for h in 2 8 32; do for P in $L $M; do pidxrun pidx-gpu-rs $THREADS $P bigh$h --gpu --sha1=dc-rs --bigh $h; done; done
echo "#### where sha1dc runs";             pidxrun pidx-gpu $THREADS $L linux --gpu --sha1=dc --cpudc; pidxrun pidx-gpu $THREADS $L linux --gpu --sha1=dc
echo "#### GPU memory budget / split";     for g in ${GPU_BUDGETS-12 24 36}; do pidxrun pidx-gpu $THREADS $L budget$g --gpu --sha1=plain --budget $g; done
                                           pidxrun pidx-gpu-rs $THREADS $L split --gpu --sha1=dc-rs --split; pidxrun pidx-gpu-rs $THREADS $L nosplit --gpu --sha1=dc-rs --nosplit
echo "#### staging and ordering";          pidxrun pidx-gpu $THREADS $L pageable --gpu --sha1=plain --pageable; pidxrun pidx-gpu $THREADS $L nosort --gpu --sha1=plain --nosort
fi
echo "#### delta depth";                   for d in 10 50 250; do P=$(ls data/d$d/objects/pack/*.pack); gitrun dc $THREADS "$P" d$d; pidxrun pidx-rs $THREADS "$P" d$d --sha1=dc-rs; if [ "${CPU_ONLY:-0}" != 1 ]; then pidxrun pidx-gpu-rs $THREADS "$P" d$d --gpu --gpu-min 0 --sha1=dc-rs; fi; done
echo "#### large blobs";                   P=$(ls data/big/objects/pack/*.pack); gitrun dc $THREADS $P big; pidxrun pidx $THREADS $P big --sha1=dc; pidxrun pidx-rs $THREADS $P big --sha1=dc-rs
echo "#### REF_DELTA";                     gitrun dc $THREADS data/ref.pack ref; pidxrun pidx $THREADS data/ref.pack ref --sha1=dc
