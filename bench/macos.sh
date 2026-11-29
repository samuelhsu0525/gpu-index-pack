#!/bin/bash
# CPU-only experiments on macOS / Apple silicon (no GPU): correctness, comparison with git, strong scaling.
# Expects: packs in $WORK/packs/{git,linux,llvm}.pack, Git builds in
# $WORK/inst/{dc,ossl,chacon,dscho}, pidx and pidx-rs in $BIN, and gitoxide at $GIX.
# (see README, "macOS"). Output format matches the Linux scripts, so parse_bench.py works on it.
set -eo pipefail
export LC_ALL=C
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
WORK=${WORK:-$HERE/../work}; BIN=${BIN:-$HERE/../build}; PY=${PY:-python3}
GIX=${GIX:-$WORK/src/gitoxide/target/release/gix}
NT=${THREADS:-$("$PY" -c 'import os; print(os.cpu_count() or 1)')}; REPS=${REPS:-3}
P() { echo "$WORK/packs/$1.pack"; }
for executable in "$BIN"/{pidx,pidx-rs} "$WORK"/inst/{dc,ossl,chacon,dscho}/bin/git "$GIX"; do
  if [ ! -x "$executable" ]; then echo "Missing executable: $executable" >&2; exit 1; fi
done
for r in git llvm linux; do
  if [ ! -r "$(P "$r")" ]; then echo "Missing pack: $(P "$r")" >&2; exit 1; fi
done
mkdir -p "$WORK/out"
OUT=$(mktemp -d "$WORK/out/macos.XXXXXX")
mkdir "$OUT/gix"
load() { "$PY" -c 'import os; print(os.getloadavg()[0])'; }
pidxrun() { local binary=$1 t=$2 p=$3 tag=$4; shift 4
  echo "## $binary T=$t $tag $* load=$(load)"; rm -f "$OUT/b.idx" "$OUT/b.rev"
  "$BIN/$binary" -t "$t" "$@" -o "$OUT/b.idx" --rev "$OUT/b.rev" "$p" 2>&1 | sed 's/^/  /'; }
gitrun() { local v=$1 t=$2 p=$3 tag=$4
  echo "## git $v T=$t $tag load=$(load)"; rm -f "$OUT/g.idx" "$OUT/g.rev"
  "$WORK/inst/$v/bin/git" index-pack --threads="$t" -v --rev-index -o "$OUT/g.idx" "$p" 2>&1 >/dev/null | "$PY" -u "$HERE/tsp.py" | sed 's/^\( *[0-9.]*\) end$/&\nTOTAL \1 s/'; }
gixrun() { local t=$1 p=$2 tag=$3 TIMEFORMAT='TOTAL %3R s'
  echo "## gix T=$t $tag load=$(load)"
  { time "$GIX" --threads "$t" free pack index create -p "$p" "$OUT/gix" >/dev/null; } 2>&1
  rm -f "$OUT/gix/"pack-*.{idx,pack,keep}; }

echo "#### machine"; sysctl -n machdep.cpu.brand_string hw.ncpu hw.perflevel0.physicalcpu hw.perflevel1.physicalcpu hw.memsize || true; sw_vers -productVersion
echo "#### correctness"
for r in git llvm linux; do
  rm -f "$OUT/r.idx" "$OUT/r.rev" "$OUT/c.idx" "$OUT/c.rev"
  "$WORK/inst/dc/bin/git" index-pack --threads=$NT --rev-index -o "$OUT/r.idx" "$(P $r)" > /dev/null 2>&1
  for m in --sha1=dc --sha1=plain; do rm -f "$OUT/c.idx" "$OUT/c.rev"
    "$BIN/pidx" -t $NT $m -o "$OUT/c.idx" --rev "$OUT/c.rev" "$(P $r)" > /dev/null 2>&1
    cmp -s "$OUT/c.idx" "$OUT/r.idx" && cmp -s "$OUT/c.rev" "$OUT/r.rev" && echo "$r [$m] SAME" || echo "$r [$m] DIFF"; done
done
echo "#### compare"
for i in $(seq $REPS); do for r in git llvm linux; do cat "$(P $r)" > /dev/null
  for v in dc chacon dscho ossl; do gitrun $v $NT "$(P $r)" "$r"; done
  gixrun $NT "$(P $r)" "$r"
  pidxrun pidx $NT "$(P $r)" "$r" --sha1=dc
  pidxrun pidx $NT "$(P $r)" "$r" --sha1=plain
  pidxrun pidx-rs $NT "$(P $r)" "$r" --sha1=dc-rs
done; done
echo "#### strong"
for t in 1 2 4 8; do pidxrun pidx $t "$(P git)" git --sha1=dc; pidxrun pidx $t "$(P llvm)" llvm --sha1=dc; done
for t in 1 4 8; do gitrun dc $t "$(P git)" git; gitrun dc $t "$(P llvm)" llvm; done
echo done-macos
