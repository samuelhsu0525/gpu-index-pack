#!/bin/bash
# CPU-only experiments on macOS / Apple silicon (no GPU): correctness, comparison with git, strong scaling.
# Expects: packs in $WORK/packs/{git,linux,llvm}.pack and git builds in $WORK/inst/{dc,ossl,chacon}
# (see README, "macOS"); optional: build/pidx-rs (make rs) and gitoxide in $WORK/src/gitoxide (see setup.sh),
# both skipped when missing. Output format matches the Linux scripts, so parse_bench.py works on it.
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
WORK=${WORK:-$HERE/../work}; BIN=${BIN:-$HERE/../build}; PY=${PY:-python3}
NT=${THREADS:-$(sysctl -n hw.ncpu)}; REPS=${REPS:-3}
OUT=$WORK/out; mkdir -p "$OUT"
load() { sysctl -n vm.loadavg | awk '{print $2}'; }
GIX=${GIX:-$WORK/src/gitoxide/target/release/gix}
# binrun <binary> <threads> <pack> <tag> <pidx options...>; pidxrun = binrun pidx
binrun() { local b=$1 t=$2 p=$3 tag=$4; shift 4
  echo "## $b T=$t $tag $* load=$(load)"; rm -f "$OUT/b.idx" "$OUT/b.rev"
  "$BIN/$b" -t "$t" "$@" -o "$OUT/b.idx" --rev "$OUT/b.rev" "$p" 2>&1 | sed 's/^/  /'; }
pidxrun() { binrun pidx "$@"; }
rsrun() { [ -x "$BIN/pidx-rs" ] && binrun pidx-rs "$@"; }
gixrun() { [ -x "$GIX" ] || return 0; echo "## gix T=$1 $3 load=$(load)"; rm -rf "$OUT/gx"; mkdir -p "$OUT/gx"
  local TIMEFORMAT='TOTAL %R s'; { time "$GIX" --threads "$1" free pack index create -p "$2" "$OUT/gx" > /dev/null 2>&1; } 2>&1; }
gitrun() { local v=$1 t=$2 p=$3 tag=$4
  echo "## git $v T=$t $tag load=$(load)"; rm -f "$OUT/g.idx" "$OUT/g.rev"
  "$WORK/inst/$v/bin/git" index-pack --threads="$t" -v --rev-index -o "$OUT/g.idx" "$p" 2>&1 >/dev/null | $PY -u "$HERE/tsp.py" | sed 's/^\( *[0-9.]*\) end$/&\nTOTAL \1 s/'; }
P() { echo "$WORK/packs/$1.pack"; }

echo "#### machine"; sysctl -n machdep.cpu.brand_string hw.ncpu hw.perflevel0.physicalcpu hw.perflevel1.physicalcpu hw.memsize; sw_vers -productVersion
echo "#### correctness"
for r in git llvm linux; do
  rm -f "$OUT/r.idx" "$OUT/r.rev" "$OUT/c.idx" "$OUT/c.rev"
  "$WORK/inst/dc/bin/git" index-pack --threads=$NT --rev-index -o "$OUT/r.idx" "$(P $r)" > /dev/null 2>&1
  for bm in "pidx --sha1=dc" "pidx --sha1=plain" "pidx-rs --sha1=dc-rs"; do set -- $bm; [ -x "$BIN/$1" ] || continue
    rm -f "$OUT/c.idx" "$OUT/c.rev"
    "$BIN/$1" -t $NT $2 -o "$OUT/c.idx" --rev "$OUT/c.rev" "$(P $r)" > /dev/null 2>&1
    cmp -s "$OUT/c.idx" "$OUT/r.idx" && cmp -s "$OUT/c.rev" "$OUT/r.rev" && echo "$r [$bm] SAME" || echo "$r [$bm] DIFF"; done
done
echo "#### compare"
for i in $(seq $REPS); do for r in git llvm linux; do cat "$(P $r)" > /dev/null
  for v in dc chacon ossl; do gitrun $v $NT "$(P $r)" $r; done
  gixrun $NT "$(P $r)" $r
  pidxrun $NT "$(P $r)" $r --sha1=dc
  pidxrun $NT "$(P $r)" $r --sha1=plain
  rsrun $NT "$(P $r)" $r --sha1=dc-rs
done; done
echo "#### strong"
# llvm-project: the Rust sha1dc build when present (as on the other machines), else the C one
for t in 1 2 4 8; do pidxrun $t "$(P git)" git --sha1=dc
  if [ -x "$BIN/pidx-rs" ]; then rsrun $t "$(P llvm)" llvm --sha1=dc-rs; else pidxrun $t "$(P llvm)" llvm --sha1=dc; fi; done
for t in 1 4 8; do gitrun dc $t "$(P git)" git; gitrun dc $t "$(P llvm)" llvm; done
echo done-macos
