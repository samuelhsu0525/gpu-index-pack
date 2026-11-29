#!/bin/bash
# Byte-for-byte comparison of .idx/.rev with git for every dataset and pidx configuration,
# plus the corrupted packs (must fail with exit 128 and leave no output).
source "$(dirname "$0")/env.sh"; cd "$WORK"
CFGS=("pidx --sha1=dc" "pidx --sha1=plain" "pidx-rs --sha1=dc-rs")
if [ "${SKIP_LEVEL:-0}" != 1 ]; then CFGS+=("pidx --sha1=dc --level"); fi
if [ "${CPU_ONLY:-0}" != 1 ]; then
  gpu_options="--gpu --gpu-min 0"
  if [ -n "${GPU_BUDGET:-}" ]; then gpu_options+=" --budget $GPU_BUDGET"; fi
  CFGS+=("pidx-gpu $gpu_options --sha1=dc" "pidx-gpu $gpu_options --sha1=dc --cpudc"
         "pidx-gpu $gpu_options --sha1=plain" "pidx-gpu-rs $gpu_options --sha1=dc-rs")
fi
PACKS="$(pack_of git) $(pack_of linux) $(pack_of llvm) $(ls data/d10/objects/pack/*.pack data/d50/objects/pack/*.pack data/d250/objects/pack/*.pack data/big/objects/pack/*.pack) data/ref.pack $(ls data/weak/w{1,2,4,8,16}.pack) data/special/dup.pack data/special/stitch.pack"
fail=0
for P in $PACKS; do
  rm -f "$OUT/ref.idx" "$OUT/ref.rev"; "$GITREF" index-pack --threads=$THREADS --rev-index -o "$OUT/ref.idx" "$P" > /dev/null 2>&1
  # stitch.pack only exercises the re-walk with exactly two pass-1 chunks
  case $P in *stitch.pack) TOPT="-t 2 --cpt 1";; *) TOPT="-t $THREADS";; esac
  for cfg in "${CFGS[@]}"; do set -- $cfg; b=$1; shift; [ -x "$BIN/$b" ] || continue
    rm -f "$OUT/c.idx" "$OUT/c.rev"; "$BIN/$b" $TOPT "$@" -o "$OUT/c.idx" --rev "$OUT/c.rev" "$P" > /dev/null 2>&1; ex=$?
    if [ $ex = 0 ] && cmp -s "$OUT/c.idx" "$OUT/ref.idx" && cmp -s "$OUT/c.rev" "$OUT/ref.rev"; then r=SAME; else r="DIFF(exit=$ex)"; fail=1; fi
    echo "$(basename "$P" | cut -c1-16) [$cfg] $r"; done
done
for f in data/corrupt/*.pack; do for cfg in "${CFGS[@]}"; do set -- $cfg; b=$1; shift; [ -x "$BIN/$b" ] || continue
  rm -f "$OUT/c.idx"; "$BIN/$b" -t $THREADS "$@" -o "$OUT/c.idx" "$f" > /dev/null 2>&1; e=$?
  [ -f "$OUT/c.idx" ] && { e="$e+FILE"; fail=1; }; [ "$e" = 128 ] || fail=1
  echo "corrupt $(basename "$f") [$cfg] exit=$e"; done; done
[ $fail = 0 ] && echo "ALL CORRECT" || { echo "FAILURES"; exit 1; }
